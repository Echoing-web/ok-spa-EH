"""自动打轴触发任务：按选中的轴发键，并在看不见状态或失去输入权时立即停手。

本地适配：判断逻辑在 :mod:`src.axis.play`（不碰输入），这里只负责把判断结果
变成键鼠输入，并统一经过项目已有的公共保护：

* ``ForegroundGuard`` / ``InputGuard``（任务停止、前台/暂停、用户占用，含自己正按住的左键/键盘侦测豁免）；
* ``combat_input.can_drive``（训练/日常独占战斗输入时本任务不抢）；
* ``held_inputs`` 持有账本与后台强制松开（``force_release_input``）；
* ``ok-script`` 的 trigger 生命周期、暂停事件和 ``FreshFrameMixin``。

不另起调度或输入框架。默认配置明确关闭、手动开启；开启时关闭会抢输入的
自动战斗（本地已合并自动化解/自动闪避）。默认生产路径用
:func:`src.axis.combat_vision.read_state` 读当前帧：队伍轮盘/头像、当前上场
编号、E 技能与 Q 绝技亮暗、轮盘圆盘是否攒满；任何一项看不清、队伍或轴对
不上、素材缺失都停手并解释。确定性测试用真实标定截图/合成帧走默认识别路线。
"""
from __future__ import annotations

import logging
import threading

from ok import communicate

from src.battle_vision import find_combat_hud
from src.combat_input import combat_input
from src.compat.ok_script.forced_release import force_release_input
from src.held_inputs import (
    mark_held, mark_released, register_pause_listener,
)
from src.input_guard import GuardDecision
from src.runtime_clock import active_monotonic
from src.tasks.GameTriggerTask import GameTriggerTask
from src.tasks.foreground import ForegroundGuard
from src.tasks.fresh_frame import FreshFrameMixin

from . import keys, resources, roster
from .combat_vision import read_state
from .program import FrameView, ProgramPlay
from .model import describe
from .play import Play, Seen
from .reminder import active, team_mismatch
from .team_wheel import TeamReading

logger = logging.getLogger(__name__)

__all__ = [
    'AxisAutoTask', 'AxisDrive', 'DriveResult', 'CONFLICT_TASK_NAMES',
    'NO_TEAM', 'NO_SEEN', 'NO_SLOT', 'NO_FRAME', 'NO_COMBAT_EVIDENCE',
    'CONFLICT_MSG', 'PAUSED_MSG', 'OWNED_MSG', 'TAP_DOWN', 'LOST_AFTER',
]

TAP_DOWN = .05
TAP_KEYS = frozenset({'1', '2', '3', '4', 'e', 'q', 'shift', 'space', 'f'})
LOST_AFTER = 2.0
YIELD_SECONDS = 1.0
YIELD_MSG = '玩家接管中，已让开并松开按键'
CONFLICT_TASK_NAMES = frozenset({'AutoBattleTask', 'AutoResolveTask', 'AutoDodgeTask'})

NO_TEAM = '确认不了当前队伍，已停止自动打轴，先核对队伍或改用只提醒'
NO_SEEN = '看不清目前的上场角色和技能图标，已停止自动打轴，先改用只提醒'
NO_SLOT = '认不出现在是谁在场，已停止自动打轴'
NO_FRAME = '读不到战斗画面，已停止自动打轴并松开按键'
NO_COMBAT_EVIDENCE = '认不出是否在战斗，已停止自动打轴并松开按键'
CONFLICT_MSG = '自动战斗还开着（{name}），已停止自动打轴并松开按键'
PAUSED_MSG = '游戏不在前台或任务已暂停，已停止自动打轴并松开按键'
OWNED_MSG = '训练/日常正在使用战斗输入，已停止自动打轴并松开按键'
STEP_MSG = '自动打轴：{step}'
_MOUSE_NAMES = {'left': 'lmb', 'right': 'rmb', 'middle': 'mmb'}
_MOUSE_CONTROLS = {'lmb': 'Left mouse button', 'rmb': 'Right mouse button', 'mmb': 'Middle mouse button'}


def _clickable(task):
    interaction = getattr(getattr(task, 'executor', None), 'interaction', None)
    clickable = getattr(interaction, 'clickable', None) if interaction is not None else None
    if clickable is None:
        return True
    try:
        return bool(clickable())
    except Exception:
        return False


class DriveResult:
    """Outcome of trying to drive one controller move; ``ok=False`` must stop."""

    __slots__ = ('ok', 'code', 'detail')

    def __init__(self, ok=True, code='', detail=''):
        self.ok = bool(ok)
        self.code = code
        self.detail = detail

    def __repr__(self):
        return f'DriveResult(ok={self.ok!r}, code={self.code!r})'


class AxisDrive:
    """Turn controller moves into foreground input, holding at most one control.

    ``attack``/``charge`` hold the left mouse button, ``hold_skill`` holds E,
    and every other non-idle move taps one key.  A tap or a switch between
    holds releases the old control first.  Every press/release goes through the
    task's public ``send_key``/``mouse_down`` helpers and the shared
    ``held_inputs`` ledger.  Any guard denial or error releases held input
    immediately; a failed release stays in the ledger so a later pass retries it.
    """

    def __init__(self, task, guard=None):
        self.task = task
        self._guard = guard or task._allow_input
        self._held = set()
        self._lock = threading.RLock()
        self.last_block = ''

    @property
    def held(self):
        with self._lock:
            return frozenset(self._held)

    def owned_probe_keys(self):
        with self._lock:
            held = set(self._held)
        found = set()
        for kind, name in held:
            if kind == 'mouse':
                found.add(_MOUSE_NAMES.get(str(name).lower(), str(name).lower()))
            else:
                found.add(str(name).lower())
        return frozenset(found)

    def forget(self):
        """The pause controller released raw input itself; drop local state."""
        with self._lock:
            for kind, name in list(self._held):
                mark_released(self.task, kind, name)
            self._held.clear()

    def _guard_now(self):
        try:
            verdict = self._guard(self.owned_probe_keys())
        except Exception as exc:
            return GuardDecision.deny('guard_error', f'输入保护检查失败（{type(exc).__name__}），已停止自动打轴并松开按键')
        if verdict.ok:
            return verdict
        if verdict.detail:
            return verdict
        return GuardDecision.deny(verdict.code or 'blocked', '输入保护未通过，已停止自动打轴并松开按键')

    def _denied(self, verdict):
        self.release_all(verdict.code or 'blocked')
        self.last_block = verdict.code or 'blocked'
        return DriveResult(False, verdict.code or 'blocked', verdict.detail or '输入保护未通过，已停止自动打轴并松开按键')

    def _release_one_locked(self, kind, name):
        key = (kind, name)
        try:
            self.task._release_control(kind, name)
        except Exception:
            logger.debug('axis release failed for %s %s', kind, name, exc_info=True)
            return False
        self._held.discard(key)
        return True

    def release_all(self, reason=''):
        with self._lock:
            failed = False
            for kind, name in sorted(list(self._held), key=lambda item: (item[0] != 'mouse', item[1])):
                if not self._release_one_locked(kind, name):
                    failed = True
            if failed:
                self.last_block = 'release_failed'
            return not failed

    def _press_locked(self, kind, name):
        with self._lock:
            key = (kind, name)
            if key in self._held:
                return DriveResult()
            self._held.add(key)
            mark_held(self.task, kind, name)
            try:
                ok = self.task._press_control(kind, name)
            except Exception:
                logger.warning('axis press failed for %s %s', kind, name, exc_info=True)
                self._release_one_locked(kind, name)
                return DriveResult(False, 'press_error', '按键没有确认发出，已停止自动打轴并松开按键')
            if ok is False:
                logger.warning('axis press was not confirmed for %s %s', kind, name)
                self._release_one_locked(kind, name)
                return DriveResult(False, 'press_error', '按键没有确认发出，已停止自动打轴并松开按键')
            return DriveResult()

    @staticmethod
    def _parse_move(move):
        if move is None or move == 'idle':
            return ('idle', None, None)
        if move == 'keep':
            return ('keep', None, None)
        if move in TAP_KEYS:
            return ('tap', None, move)
        if move in ('attack', 'charge'):
            return ('hold', 'mouse', 'left')
        if move == 'hold_skill':
            return ('hold', 'key', 'e')
        if isinstance(move, str):
            parts = move.split(':')
            if len(parts) == 3 and parts[0] in ('hold', 'down', 'up'):
                kind, name = parts[1], parts[2]
                if kind in ('key', 'mouse') and name:
                    return (parts[0], kind, name.lower())
            if len(parts) == 2 and parts[0] == 'click':
                button = parts[1]
                if button.startswith('mouse:'):
                    button = button.split(':', 1)[1]
                if button in ('left', 'right'):
                    return ('click', 'mouse', button)
        return ('unknown', None, move)

    def _tap_mouse_locked(self, button):
        verdict = self._guard_now()
        if not verdict.ok:
            return self._denied(verdict)
        pressed = self._press_locked('mouse', button)
        if not pressed.ok:
            return pressed
        if not self._release_one_locked('mouse', button):
            return DriveResult(False, 'release_failed', '松开按键没有确认，先不继续自动打轴')
        return DriveResult()

    def execute(self, move):
        """Apply one controller move; never raise toward the trigger loop."""
        with self._lock:
            self.last_block = ''
            action, kind, name = self._parse_move(move)
            if action == 'keep':
                verdict = self._guard_now()
                if not verdict.ok:
                    return self._denied(verdict)
                return DriveResult()
            if action == 'up':
                target = (kind, name)
                if target in self._held and not self._release_one_locked(kind, name):
                    return DriveResult(False, 'release_failed', '松开按键没有确认，先不继续自动打轴')
                return DriveResult()
            if action in ('hold', 'down'):
                target = (kind, name)
                if self._held and set(self._held) == {target}:
                    if action == 'down':
                        verdict = self._guard_now()
                        if not verdict.ok:
                            return self._denied(verdict)
                    return DriveResult()
                self.release_all('switch_hold')
                if self._held:
                    return DriveResult(False, 'release_failed', '松开按键没有确认，先不继续自动打轴')
                verdict = self._guard_now()
                if not verdict.ok:
                    return self._denied(verdict)
                return self._press_locked(kind, name)
            if action == 'tap':
                self.release_all('tap')
                if self._held:
                    return DriveResult(False, 'release_failed', '松开按键没有确认，先不继续自动打轴')
                verdict = self._guard_now()
                if not verdict.ok:
                    return self._denied(verdict)
                try:
                    ok = self.task._send_key(name)
                except Exception:
                    logger.warning('axis tap failed for %s', name, exc_info=True)
                    return DriveResult(False, 'send_error', '按键没有确认发出，已停止自动打轴并松开按键')
                if ok is False:
                    return DriveResult(False, 'send_error', '按键没有确认发出，已停止自动打轴并松开按键')
                return DriveResult()
            if action == 'click':
                self.release_all('click')
                if self._held:
                    return DriveResult(False, 'release_failed', '松开按键没有确认，先不继续自动打轴')
                return self._tap_mouse_locked(name)
            if action == 'unknown':
                self.release_all('unknown')
                return DriveResult(False, 'unknown_move', '打轴判断返回了未知动作，已停止自动打轴并松开按键')
            # idle: release everything, never press.
            self.release_all('idle')
            if self._held:
                return DriveResult(False, 'release_failed', '松开按键没有确认，先不继续自动打轴')
            return DriveResult()


class AxisAutoTask(FreshFrameMixin, ForegroundGuard, GameTriggerTask):
    """Auto driving trigger task (default off); manual reminder stays separate."""

    def __init__(self, *args, **kwargs):
        from ok.ui.qt.kit import icon
        super().__init__(*args, **kwargs)
        self.icon = icon('timer')
        self.name = 'Axis Auto'
        self.description = (
            'Drives the axis selected on the Axis page while a fight is on: holds the '
            'left button for attacks, holds E for long-skill steps and taps switch/skill '
            'keys as shown. Off by default. Only sends while the game is in the foreground, '
            'the task is running, no other task owns the input and the current team/state '
            'is visible; anything unknown or unsafe stops and releases held keys.'
        )
        self.instructions = (
            'Create or select an axis on the left Axis page, then enable Axis Auto. '
            'Automatic combat is turned off on enable because both drive the same keys. '
            'Pausing, stopping, losing focus or touching the keyboard/mouse stops input '
            'and releases held buttons. Use Axis Reminder for manual guidance only.'
        )
        self.trigger_interval = 0.08
        self.default_config.update({'_enabled': False})
        self._drive = AxisDrive(self)
        self._play = None
        self._axis = None
        self._last_combat = None
        self._logged = ''
        self._pause_listener_unregister = None
        self._obs_cache = None
        self._last_vision_problem = ''
        self._classic_mode = None
        self._yield_until = 0.0

    # ------------------------------------------------------------- hooks
    def _now(self):
        return active_monotonic(self)

    def _read_frame(self):
        return self.frame

    def _read_keys(self):
        return keys.held_keys()

    def _resolve_axis(self, frame):
        """Return ``(axis, reason)`` for the active fight (subclass hook)."""
        return active()

    def _priority_move(self, frame, now):
        """Optional one-shot move that preempts the axis this tick (subclass hook)."""
        return None

    def _lineup_problem(self, axis, team):
        if isinstance(team, TeamReading):
            return roster.lineup_problem(axis, team)
        return team_mismatch(axis, team)

    def _detect_combat(self, frame):
        """Return ``'simple'``, ``'classic'`` or ``None``; vision exceptions propagate."""
        if find_combat_hud(frame) is not None:
            return 'simple'
        try:
            observation = self._observe(frame)
        except Exception:
            return None
        if observation is not None and observation.fight_icon:
            return 'classic'
        return None

    def _read_team(self, frame):
        """Read the real team wheel for ``frame`` (returns a :class:`TeamReading`).

        Problems are carried in ``TeamReading.problem`` so the task can stop
        with the visual adapter's explanation instead of a generic message.
        """
        observation = self._observe(frame)
        if observation.problem and not observation.team.problem:
            return TeamReading(members=observation.team.members, active=observation.team.active,
                               problem=observation.problem)
        return observation.team

    def _read_seen(self, frame, axis):
        """Observed in-combat state from real vision; None means cannot tell.

        Unknown E/Q state is represented as not-lit with both ``*_dark`` false:
        the driver then never presses that key without confirmed lit state.
        """
        observation = self._observe(frame)
        if observation.problem and (not observation.readable or len(axis.team) > 1):
            # A single-member axis never asks about the team wheel: a hidden
            # wheel does not block its skill reading.  A frame that cannot be
            # read at all fails closed with the role/skill wording instead of
            # blaming the (irrelevant) team wheel.
            if len(axis.team) == 1 and not observation.readable and observation.problem.startswith('看不清战斗画面'):
                self._last_vision_problem = NO_SEEN
            else:
                self._last_vision_problem = observation.problem
            return None
        self._last_vision_problem = ''
        slot = observation.active
        if (len(axis.team) > 1 and (isinstance(slot, bool) or not isinstance(slot, int)
                                    or not 1 <= slot <= len(axis.team))):
            slot = None
        return Seen(
            slot=slot, skill=observation.skill_lit, skill_dark=observation.skill_dark,
            ultimate=observation.ultimate_lit, ultimate_dark=observation.ultimate_dark,
            full=observation.charged)

    def _observe(self, frame):
        """Read one frame's full combat state, cached for the current run only."""
        cache = self._obs_cache
        if cache is not None and cache[0] is frame:
            return cache[1]
        observation = read_state(frame)
        self._obs_cache = (frame, observation)
        return observation

    def _read_view(self, frame, axis, observation, slot):
        """Build one DSL tick view from the same frame's calibrated readings.

        Resource bars use the calibrated 720p readers; unreadable bars stay
        ``None`` so conditions fail closed instead of reading as zero.
        """
        slot = 1 if len(axis.team) == 1 else slot
        role = axis.team[slot - 1] if slot and 0 < slot <= len(axis.team) else ''
        small = resources.prepare(frame)
        reactor, bars = resources.read_small(small, role)
        return FrameView(
            slot=slot,
            skill_lit=observation.skill_lit, skill_dark=observation.skill_dark,
            ultimate_lit=observation.ultimate_lit, ultimate_dark=observation.ultimate_dark,
            reactor=reactor, resources=bars)

    # ------------------------------------------------------------- lifecycle
    def on_create(self):
        super().on_create()
        self._pause_listener_unregister = register_pause_listener(
            self, self._on_held_inputs_released)
        try:
            communicate.executor_paused.connect(self._on_executor_paused)
        except Exception:
            logger.debug('axis executor_paused connect failed', exc_info=True)

    def on_destroy(self):
        if self._pause_listener_unregister is not None:
            try:
                self._pause_listener_unregister()
            except Exception:
                logger.debug('axis pause listener unregister failed', exc_info=True)
            self._pause_listener_unregister = None
        self.finish()
        try:
            communicate.executor_paused.disconnect(self._on_executor_paused)
        except Exception:
            pass
        super().on_destroy()

    def _clear_play(self):
        self._play = None
        self._axis = None
        self._last_combat = None
        self._obs_cache = None
        self._last_vision_problem = ''
        self._classic_mode = None

    def _on_executor_paused(self, paused=False):
        if paused:
            self._drive.release_all('executor_paused')
            self._clear_play()

    def _on_held_inputs_released(self):
        """Pause controller already released the raw input; drop local holds."""
        self._drive.forget()
        self._clear_play()

    def finish(self):
        """Release every held control and drop the session (safe to repeat)."""
        self._drive.release_all('finish')
        self._clear_play()
        self._yield_until = 0.0
        self._logged = ''

    def disable(self):
        self._drive.release_all('disable')
        self._clear_play()
        self._yield_until = 0.0
        self._logged = ''
        super().disable()

    # ------------------------------------------------------------- conflicts
    def _trigger_tasks(self):
        try:
            tasks = self.executor.trigger_tasks
        except Exception:
            return ()
        return tuple(tasks or ())

    @staticmethod
    def _is_conflict(other):
        if other is None:
            return False
        try:
            return any(base.__name__ in CONFLICT_TASK_NAMES for base in type(other).__mro__)
        except Exception:
            return False

    def _conflict_enabled(self):
        for other in self._trigger_tasks():
            if other is self:
                continue
            try:
                if self._is_conflict(other) and bool(getattr(other, 'enabled', False)):
                    return str(getattr(other, 'name', '') or type(other).__name__)
            except Exception:
                continue
        return ''

    def _disable_conflicts(self):
        disabled = []
        for other in self._trigger_tasks():
            if other is self or not self._is_conflict(other):
                continue
            try:
                if not bool(getattr(other, 'enabled', False)):
                    continue
                other.disable()
                disabled.append(str(getattr(other, 'name', '') or type(other).__name__))
            except Exception:
                logger.warning('axis could not disable conflicting task', exc_info=True)
        return disabled

    def enable(self):
        disabled = self._disable_conflicts()
        super().enable()
        if disabled:
            text = '已关闭同时抢占输入的：' + '、'.join(disabled)
            try:
                self.log_info(text)
                self.info_set('Axis', text)
            except Exception:
                pass

    # ------------------------------------------------------------- safety gate
    def _allow_input(self, owned_probe_keys=()):
        """Foreground/stop, conflict, training owner and user occupancy, fail closed."""
        owned_probe = frozenset(owned_probe_keys or ())
        try:
            if not self._is_foreground():
                return GuardDecision.deny('not_foreground', PAUSED_MSG)
        except Exception:
            return GuardDecision.deny('not_foreground', PAUSED_MSG)
        conflict = self._conflict_enabled()
        if conflict:
            return GuardDecision.deny('conflict', CONFLICT_MSG.format(name=conflict))
        try:
            if not combat_input.can_drive(self):
                return GuardDecision.deny('training_owns_combat', OWNED_MSG)
        except Exception:
            return GuardDecision.deny('training_owns_combat', OWNED_MSG)
        owned_controls = tuple(name for key, name in _MOUSE_CONTROLS.items() if key in owned_probe)
        try:
            # This task may already hold synthetic controls from the previous
            # frame; do not wait inside the guard while keeping them down.
            # The run loop releases first and retries after its yield window.
            verdict = self._input_guard_check(owned_controls=owned_controls, wait=False)
        except Exception as exc:
            return GuardDecision.deny(
                'guard_error', f'输入保护检查失败（{type(exc).__name__}），已停止自动打轴并松开按键')
        if not verdict.ok:
            if verdict.code == 'stopped':
                detail = '任务已停止，已松开按键'
            elif verdict.code == 'not_foreground':
                detail = PAUSED_MSG
            elif verdict.code == 'user_busy':
                detail = f'玩家正在操作（{verdict.detail}），已停止自动打轴并松开按键'
            else:
                detail = '输入保护未通过，已停止自动打轴并松开按键'
            return GuardDecision.deny(verdict.code or 'blocked', detail)
        try:
            held = self._read_keys()
            extra = sorted(set(held) - set(owned_probe))
        except Exception:
            return GuardDecision.deny('guard_error', '读不到按键状态，已停止自动打轴并松开按键')
        if extra:
            return GuardDecision.deny(
                'user_busy', f"玩家正在操作（{'、'.join(str(key) for key in extra)}），已停止自动打轴并松开按键")
        return GuardDecision.allow()

    # ------------------------------------------------------------- public input
    def _send_key(self, key):
        return self.send_key(key, down_time=TAP_DOWN, after_sleep=0)

    def _press_control(self, kind, name):
        if kind == 'mouse':
            return self.mouse_down(key=name)
        return self.send_key_down(name, after_sleep=0)

    def _release_control(self, kind, name):
        """Release through the public helper, with forced fallback; raise if unconfirmed."""
        interaction = getattr(getattr(self, 'executor', None), 'interaction', None)
        clickable = getattr(interaction, 'clickable', None) if interaction is not None else None

        def can():
            if clickable is None:
                return True
            try:
                return bool(clickable())
            except Exception:
                return False

        error = None
        if can():
            try:
                if kind == 'mouse':
                    ok = self.mouse_up(key=name)
                else:
                    ok = self.send_key_up(name, after_sleep=0)
                if ok is False:
                    raise RuntimeError(f'{kind} {name} release was not confirmed')
                if clickable is None or can():
                    mark_released(self, kind, name)
                    return
                raise RuntimeError(f'{kind} {name} is still held')
            except Exception as exc:
                error = exc
        try:
            forced = force_release_input(
                interaction, kind, name, owner=getattr(self, 'executor', None) or self)
        except Exception as exc:
            forced = False
            if error is None:
                error = exc
        if forced:
            mark_released(self, kind, name)
            return
        if error is not None:
            raise error
        raise RuntimeError(f'could not release {kind} {name}')

    # ------------------------------------------------------------- run
    def _say(self, text):
        text = str(text or '')
        if not text or text == self._logged:
            return
        self._logged = text
        try:
            self.info_set('Axis', text)
            if not text.startswith('自动打轴：'):
                self.log_warning(text, notify=False)
        except Exception:
            pass

    def _abort(self, text):
        self._drive.release_all('stop')
        self._clear_play()
        self._say(text)
        return False

    def _yield(self, now):
        self._yield_until = now + YIELD_SECONDS

    def run(self):
        # Release before touching the frame source: a foreground loss or capture
        # stall must not keep a held control down while we wait for a frame.
        try:
            foreground = self._is_foreground()
        except Exception:
            foreground = False
        if not foreground:
            self._drive.release_all('not_foreground')
            self._clear_play()
            self._say(PAUSED_MSG)
            return False
        try:
            now = self._now()
        except Exception:
            return self._abort(NO_FRAME)
        if now < self._yield_until:
            self._drive.release_all('yield')
            self._say(YIELD_MSG)
            return False
        try:
            frame = self._read_frame()
        except Exception:
            frame = None
        if frame is None:
            return self._abort(NO_FRAME)
        try:
            mode = self._detect_combat(frame)
        except Exception:
            return self._abort(NO_COMBAT_EVIDENCE)
        if mode is None:
            self._drive.release_all('waiting_combat')
            if self._last_combat is not None and now - self._last_combat > LOST_AFTER:
                self._clear_play()
            self._say('等待进入战斗画面')
            return False
        classic = mode == 'classic'

        try:
            axis, reason = self._resolve_axis(frame)
        except Exception:
            axis, reason = None, '读取当前轴失败，先核对轴数据'
        if axis is None:
            return self._abort(reason or '没有选中的轴，先到打轴页选一套')
        if self._axis is not None and self._axis != axis:
            self._clear_play()
        self._obs_cache = None  # every run reads its fresh frame afresh

        if len(axis.team) > 1:
            try:
                team = self._read_team(frame)
            except Exception:
                team = None
            if team is None:
                return self._abort(NO_TEAM)
            problem = self._lineup_problem(axis, team)
            if problem:
                return self._abort(problem + '；已停止自动打轴并松开按键')

        observation = self._observe(frame)
        if getattr(axis, 'is_script', False):
            if observation.problem and (not observation.readable or len(axis.team) > 1):
                if (len(axis.team) == 1 and not observation.readable
                        and observation.problem.startswith('看不清战斗画面')):
                    return self._abort(NO_SEEN)
                return self._abort(observation.problem)
            slot = observation.active
            if len(axis.team) > 1 and (isinstance(slot, bool) or not isinstance(slot, int)
                                       or not 1 <= slot <= len(axis.team)):
                return self._abort(NO_SLOT)
            if len(axis.team) == 1:
                slot = 1
            view = self._read_view(frame, axis, observation, slot)
            seen = None
        else:
            try:
                seen = self._read_seen(frame, axis)
            except Exception:
                seen = None
            if seen is None:
                return self._abort(getattr(self, '_last_vision_problem', '') or NO_SEEN)
            if len(axis.team) > 1:
                slot = seen.slot
                if (isinstance(slot, bool) or not isinstance(slot, int)
                        or not 1 <= slot <= len(axis.team)):
                    return self._abort(NO_SLOT)
            view = None

        if (self._play is None or self._axis != axis
                or self._classic_mode != classic
                or isinstance(self._play, ProgramPlay) != bool(getattr(axis, 'is_script', False))):
            if getattr(axis, 'is_script', False):
                self._play = ProgramPlay(axis, classic=classic)
            else:
                self._play = Play(axis, classic=classic)
            self._axis = axis
            self._classic_mode = classic
        self._last_combat = now

        verdict = self._allow_input(self._drive.owned_probe_keys())
        if not verdict.ok:
            self._drive.release_all(verdict.code or 'blocked')
            self._clear_play()
            if verdict.code == 'user_busy':
                self._yield(now)
            self._say(verdict.detail or '输入保护未通过，已停止自动打轴并松开按键')
            return False
        try:
            priority = self._priority_move(frame, now)
            if priority is not None:
                move = priority
            elif isinstance(self._play, ProgramPlay):
                move = self._play.next(view, now)
            else:
                move = self._play.next(seen, now)
        except Exception:
            logger.warning('axis play judgement failed', exc_info=True)
            return self._abort('打轴判断出错，已停止自动打轴并松开按键')
        result = self._drive.execute(move)
        if not result.ok:
            self._clear_play()
            self._say(result.detail or '输入没有确认发出，已停止自动打轴并松开按键')
            return False
        if isinstance(self._play, ProgramPlay):
            shown = self._play.describe()
        else:
            shown = describe(self._play.track.step, axis.team)
        if observation.warning:
            shown = f'{shown}（{observation.warning}）'
        if classic:
            shown = f'{shown}（经典模式）'
        self._say(STEP_MSG.format(step=shown))
        return False
