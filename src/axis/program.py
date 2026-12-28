"""脚本轴运行时：按 DSL 程序逐个 tick 决定下一步输入（不发输入）。

适配自上游 Els00Qan/ok-sp 的 ``combo_engine`` + ``combo_axis`` 思路，改为每帧
可恢复的状态机：条件跳过、``until`` 有界循环、资源槽下降观察、切人、移动和
原始键鼠指令都在这里判定。所有时间由调用方传入（任务用 ``active_monotonic``），
所以暂停不计时、测试可注入时钟。看不清的状态永远按“条件不成立 / 技能未亮”
处理，绝不盲按；资源条缺失绝不当作 0。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .dsl import Program, compile_script

PRESS_GAP = .45
SWITCH_APART = .4
SWITCH_WAIT = 4.
LIT_WAIT = 3.0
UNTIL_TRIES = 40
UNTIL_GAP = .4
HISTORY_WINDOW = 8.0
HISTORY_KEEP = 10.0


@dataclass(frozen=True)
class FrameView:
    """One tick's observable state; unknown fields stay None/False."""

    slot: int | None = None
    skill_lit: bool = False
    skill_dark: bool = False
    ultimate_lit: bool = False
    ultimate_dark: bool = False
    reactor: str | None = None  # 'full' / 'empty' / 'partial' / None
    resources: tuple = ()       # ((bar_name, percent_or_None), ...) primary first

    def resource(self, name=None):
        if not self.resources:
            return None
        if name is None:
            return self.resources[0][1]
        for key, value in self.resources:
            if key == name:
                return value
        return None

    def value(self, name=None):
        return self.resource(name)


@dataclass
class _Block:
    items: tuple
    idx: int = 0
    loop: bool = False


class ProgramPlay:
    """Stateful interpreter for one fight. Reset by creating a new instance."""

    def __init__(self, axis=None, *, program=None, opening=None, classic=False):
        if axis is not None:
            program = compile_script(getattr(axis, 'script', '') or '', label='循环脚本')
            opening_text = getattr(axis, 'opening_script', '') or ''
            opening = compile_script(opening_text, label='启动脚本') if opening_text.strip() else None
        if program is None:
            program = Program(())
        self.program = program
        self.classic = bool(classic)
        self.frames: list[_Block] = [_Block(program.nodes, 0, True)]
        if opening is not None and opening.nodes:
            self.frames.append(_Block(opening.nodes, 0, False))
        self.notes: list[str] = []
        self.state_key = None
        self.state: dict = {}
        self.history: dict[str, list[tuple[float, float]]] = {}
        self.manual_holds: set[tuple[str, str]] = set()
        self.last_switch = -1e9
        self.last = None
        self.last_view = None

    # ---------------------------------------------------------------- notes
    def _note(self, text):
        self.notes.append(text)
        del self.notes[:-20]

    def _idle(self):
        return 'keep' if self.manual_holds else 'idle'

    # ----------------------------------------------------------- observation
    def _observe(self, view, now):
        self.last_view = view
        gap = 0. if self.last is None else max(0., now - self.last)
        self.last = now
        values = {}
        if view.resources:
            values['#'] = view.resource(None)
            for name, value in view.resources:
                values[name] = value
        for key in list(self.history):
            if key not in values:
                self.history.pop(key, None)
        for key, value in values.items():
            points = self.history.setdefault(key, [])
            if value is None:
                points.clear()
                continue
            points.append((now, float(value)))
            cutoff = now - HISTORY_KEEP
            while points and points[0][0] < cutoff:
                points.pop(0)
        _ = gap

    def _condition(self, cond, now):
        kind = cond[0]
        view = self.last_view or FrameView()
        if kind == 'lit':
            return view.skill_lit if cond[1] == 'E' else view.ultimate_lit
        if kind == 'full':
            return view.reactor == 'full'
        if kind == 'empty':
            return view.reactor == 'empty'
        if kind == 'slot':
            value = view.resource(cond[2])
            return value is not None and value <= cond[1]
        if kind == 'spend':
            window, drop, name = cond[1], cond[2], cond[3]
            key = '#' if name is None else name
            points = [point for point in self.history.get(key, ()) if now - point[0] <= window + 1e-6]
            current = view.resource(name)
            if current is None or not points:
                return False
            peak = max(value for _, value in points)
            return peak - current >= drop
        return False

    # -------------------------------------------------------------- commands
    def _tap_or_hold_key(self, key, seconds, now, state):
        if seconds <= .05:
            if key == 'e' and self.last_view and not self.last_view.skill_lit:
                return None, False
            if key == 'q' and self.last_view and not self.last_view.ultimate_lit:
                return None, False
            return key, True
        started = state.get('started')
        if started is None:
            state['started'] = now
            started = now
        if now - started >= seconds:
            return None, True
        return f'hold:key:{key}', False

    def _step_action(self, node, view, now, state):
        """Run one action node; returns (move_or_None, done)."""
        kind = node[0]
        if kind == 'skill':
            upper, seconds = node[1], node[2]
            key = upper.lower()
            lit = view.skill_lit if upper == 'E' else view.ultimate_lit
            if not lit:
                if state.get('started') is None:
                    state['started'] = now
                if now - state['started'] >= LIT_WAIT:
                    self._note(f'{upper} 一直没亮，跳过')
                    return None, True
                return self._idle(), False
            if state.get('pressed_ok'):
                if seconds <= .05:
                    return None, True
                if now - state.get('press_at', now) >= seconds:
                    return None, True
                return f'hold:key:{key}', False
            if seconds <= .05:
                state['pressed_ok'] = True
                return (key if upper in ('E', 'Q') else key), True
            state['pressed_ok'] = True
            state['press_at'] = now
            return f'hold:key:{key}', False
        if kind == 'hold_skill':
            seconds = node[1]
            if not view.skill_lit and state.get('press_at') is None:
                if state.get('started') is None:
                    state['started'] = now
                if now - state['started'] >= LIT_WAIT:
                    self._note('长按技能一直没亮，跳过')
                    return None, True
                return self._idle(), False
            if state.get('press_at') is None:
                state['press_at'] = now
            if now - state['press_at'] >= seconds:
                return None, True
            return 'hold_skill', False
        if kind == 'attack':
            seconds = node[1]
            if state.get('started') is None:
                state['started'] = now
            if now - state['started'] >= seconds:
                return None, True
            return ('click:left' if self.classic else 'attack'), False
        if kind == 'wait':
            seconds = node[1]
            if state.get('started') is None:
                state['started'] = now
            if now - state['started'] >= seconds:
                return None, True
            return self._idle(), False
        if kind == 'click':
            button, seconds = node[1], node[2]
            if seconds <= .05 and state.get('started') is None:
                state['started'] = now
                return f'click:{button}', True
            if state.get('started') is None:
                state['started'] = now
            if now - state['started'] >= seconds:
                return None, True
            return f'hold:mouse:{button}', False
        if kind == 'hold_mouse':
            button, seconds = node[1], node[2]
            if state.get('started') is None:
                state['started'] = now
            if now - state['started'] >= seconds:
                return None, True
            return f'hold:mouse:{button}', False
        if kind == 'walk':
            direction, seconds = node[1], node[2]
            if state.get('started') is None:
                state['started'] = now
            if now - state['started'] >= seconds:
                return None, True
            return f'hold:key:{direction}', False
        if kind == 'jump':
            return 'space', True
        if kind == 'arc':
            return 'e', True
        return None, True

    def _step_switch(self, node, view, now, state):
        slot = node[1]
        if view.slot == slot:
            return None, True
        if state.get('pressed'):
            if now - state.get('pressed_at', now) >= SWITCH_WAIT:
                self._note(f'没能切到 {slot} 号位，先跳过')
                return None, True
            return self._idle(), False
        if now - self.last_switch < SWITCH_APART + .02:
            return self._idle(), False
        state['pressed'] = True
        state['pressed_at'] = now
        self.last_switch = now
        return str(slot), False

    def _step_until(self, node, view, now, state):
        cond, action = node[1], node[2]
        if self._condition(cond, now):
            return None, True
        attempts = state.get('attempts', 0)
        if attempts >= UNTIL_TRIES:
            self._note('until 达到次数上限，跳过')
            return None, True
        if now < state.get('next_try', -1e9):
            return self._idle(), False
        substate = state.setdefault('action', {})
        move, done = self._step_action(action, view, now, substate)
        if not done:
            return move, False
        state['attempts'] = attempts + 1
        state['action'] = {}
        state['next_try'] = now + UNTIL_GAP
        return move, False

    # ---------------------------------------------------------------- driver
    def _top(self):
        while self.frames:
            block = self.frames[-1]
            if block.idx < len(block.items):
                return block
            if block.loop:
                block.idx = 0
                if not block.items:
                    return None
            else:
                self.frames.pop()
        return None

    def current_node(self):
        block = self.frames[-1] if self.frames else None
        if block is None or not block.items or block.idx >= len(block.items):
            return None
        return block.items[block.idx]

    def next(self, view, now):
        """Decide one tick's move from a :class:`FrameView`; never sends input."""
        self._observe(view, now)
        for _ in range(256):
            block = self._top()
            if block is None:
                return self._idle()
            node = block.items[block.idx]
            key = (id(block), block.idx)
            if self.state_key != key:
                self.state_key = key
                self.state = {}
            kind = node[0]
            if kind == 'if':
                condition = node[1]
                if condition[0] == 'spend' and not self._condition(condition, now):
                    if self.state.get('armed_at') is None:
                        self.state['armed_at'] = now
                    if now - self.state['armed_at'] < condition[1] + 1e-6:
                        return self._idle()
                block.idx += 1
                if condition[0] != 'spend' and self._condition(condition, now):
                    self.frames.append(_Block(node[2], 0, False))
                elif condition[0] == 'spend' and self._condition(condition, now):
                    self.frames.append(_Block(node[2], 0, False))
                continue
            if kind == 'switch':
                move, done = self._step_switch(node, view, now, self.state)
            elif kind == 'until':
                move, done = self._step_until(node, view, now, self.state)
            elif kind == 'keydown':
                self.manual_holds.add(('key', node[1].lower()))
                move, done = f'down:key:{node[1].lower()}', True
            elif kind == 'keyup':
                self.manual_holds.discard(('key', node[1].lower()))
                move, done = f'up:key:{node[1].lower()}', True
            elif kind == 'mousedown':
                self.manual_holds.add(('mouse', 'left'))
                move, done = 'down:mouse:left', True
            elif kind == 'mouseup':
                self.manual_holds.discard(('mouse', 'left'))
                move, done = 'up:mouse:left', True
            else:
                move, done = self._step_action(node, view, now, self.state)
            if done:
                block.idx += 1
            if move is not None:
                return move
            if done:
                continue
            return self._idle()
        return self._idle()

    def describe(self):
        node = self.current_node()
        if node is None:
            return '脚本'
        names = {
            'skill': lambda n: n[1] + (f'({n[2]:g})' if n[2] else ''),
            'hold_skill': lambda n: f'holdE({n[1]:g})',
            'attack': lambda n: f'attack({n[1]:g})',
            'wait': lambda n: f'wait({n[1]:g})',
            'switch': lambda n: f'switch({n[1]})',
            'if': lambda n: 'if_(...)',
            'until': lambda n: 'until(...)',
            'jump': lambda n: 'jump', 'arc': lambda n: 'arc',
            'keydown': lambda n: f'keydown({n[1]})', 'keyup': lambda n: f'keyup({n[1]})',
            'mousedown': lambda n: 'mousedown', 'mouseup': lambda n: 'mouseup',
            'click': lambda n: f'{n[1]}_click',
            'hold_mouse': lambda n: f'{n[1]}_hold',
            'walk': lambda n: f'walk({n[1].upper()}, {n[2]:g})',
        }
        return names.get(node[0], lambda n: node[0])(node)


__all__ = ['FrameView', 'ProgramPlay', 'LIT_WAIT', 'UNTIL_TRIES', 'UNTIL_GAP']
