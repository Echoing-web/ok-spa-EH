"""打轴的判断：只决定这一步该「按住左键／按住 E／点一下几号位」。

不发送任何输入。时间全部由调用方传入（任务用 active_monotonic），所以暂停不计时、
测试可注入时钟。这里只按轴步骤和画面看到的状态推断；看不清时由任务在调用前停手。
"""
from __future__ import annotations

from dataclasses import dataclass

from .advice import OTHER, USES
from .model import KINDS, SWITCH_APART, Track, describe

PRESS_GAP = .45     # 同一技能两次按之间至少隔这么久
SWITCH_GAP = .25    # 按完切人键最少隔这么久再看有没有换过去
SWITCH_WAIT = 4.     # 按了切人键最多等这么久；还没换过去就跳过这个人
ABSENT = 20.        # 跳过一个没在场的人后，这么久以内不再试
BLIND = 1.5         # 按了切人键后一直看不清是谁，就不补按
LANDED = .15        # 切完人后先等这么久，新上场的人技能图标才可信
SETTLE = .3         # 按完技能后等这么久再看图标有没有暗
JOINED = .15        # 合轴：上一步刚按完多久内按都算连着
TRIES = 2           # 同一个亮着的技能最多补按几次
PAUSE = .25         # 两次判断之间最多算这么久的战斗时间
CUTSCENE = 1.        # 两次判断隔了这么久，当作过场／暂停，不算战斗时间
LIT_WAIT = 12.      # 必须放的技能一直不亮，最多等这么久就跳过
SKIP_DARK = .25     # 选「没亮就跳过」的技能，要先暗满这么久
RECOVER = 1.        # 且这期间没有暂停或换人
STRAY = .6          # 在场的人不看轴自己放了技能，这么久后退回该他上场的那一步
ULTIMATE_GRACE = 1.5  # 自己刚按绝技，演出/特写期间轮盘可能误读或缺失，不据此判定跑偏


@dataclass(frozen=True)
class Seen:
    """这一帧看到的：谁在场（多人的轴才需要），技能/绝技亮不亮、是不是刚亮完还亮着。"""

    slot: int | None = None
    skill: bool = False
    skill_dark: bool = False
    ultimate: bool = False
    ultimate_dark: bool = False
    full: bool = False


class Play:
    """跟着一场战斗走的判断。同一场里一直用同一个对象；换场新建。"""

    def __init__(self, axis, track=None, classic=False):
        self.axis = axis
        self.classic = bool(classic)
        self.track = track or Track(axis)
        self.notes: list[str] = []   # 最近跳过了什么，给人和日志看
        self.last = None
        self.slot = None
        self.here = 0.        # 现在这个人在场多久了（只算战斗时间）
        self.switched = -1e9  # 上一个按切人键或换手成功的时间
        self.dark = {'skill': 0., 'ultimate': 0.}
        self.calm = 0.        # 没暂停也没换人的时间
        self.absent = {}
        self.ultimate_at = -1e9
        self.fresh()

    def fresh(self, spent=0.):
        self.spent = spent
        self.pressed = None
        self.tries = 0
        self.stray = 0.
        self.away = False

    def _go(self, to):
        self.track.n = to
        self.fresh()

    def _note(self, text):
        self.notes.append(text)
        del self.notes[:-20]

    def _look(self, seen, gap, now):
        away = gap >= CUTSCENE
        if away:
            gap = 0.
            self.away = self.pressed is not None
        self.spent += min(gap, PAUSE)
        self.calm = 0. if away or gap > PAUSE else self.calm + gap
        changed = seen.slot is not None and seen.slot != self.slot
        for kind, dark in (('skill', seen.skill_dark), ('ultimate', seen.ultimate_dark)):
            self.dark[kind] = (self.dark[kind] + gap
                               if dark and not away and not changed else 0.)
        self.here = 0. if changed else self.here + gap
        if changed:
            self.slot = seen.slot
        # 换人了：新上场的技能不可能刚亮完，也不欠之前那个人的技能
        if (now - self.ultimate_at < ULTIMATE_GRACE
                or self.axis.at(self.track.n).kind == 'switch'
                or seen.slot in (None, self.axis.slot(self.track.n))):
            self.stray = 0.
        else:
            self.stray += gap
            if self.stray >= STRAY:
                self._go(self.axis.entry(self.track.n))

    def _hurry(self):
        return self.axis.at(self.track.n + 1).joined

    def _switch(self, step, seen, now):
        if seen.slot == step.slot:
            self.absent.pop(step.slot, None)
            self.switched = self.switched if self.pressed is None else self.pressed
            return None
        if self.away:
            self.spent = 0.
            self.away = False
        if self.absent.get(step.slot, 0) > now or (self.pressed is not None
                                                   and self.spent >= SWITCH_WAIT):
            if self.pressed is not None:
                self.absent[step.slot] = now + ABSENT
                self._note(f'没能{describe(step, self.axis.team)}，先跳过')
            self._go(next(i for i in self.track.ahead()
                          if self.axis.at(i).kind == 'switch') - 1)
            return None
        if self.pressed is not None:
            waited = now - self.pressed
            if seen.slot is None and self.spent >= BLIND:
                return None
            if waited < JOINED:
                return 'idle'
            if waited < SWITCH_GAP or seen.slot is None:
                return 'attack'
        elif now - self.switched < SWITCH_APART + .02:
            return 'idle'
        self.pressed = now
        return str(step.slot)

    def _act(self, step, seen, now):
        info = KINDS.get(step.kind)
        if info is None:
            return None
        if not info.lit:
            if step.kind == 'dodge':
                if self.pressed is None:
                    self.pressed = now
                    return 'shift'
                return 'idle' if now - self.pressed < (JOINED if self._hurry() else SETTLE) else None
            if step.kind == 'click_attack':
                if self.pressed is None:
                    self.pressed = now
                    return 'click:left'
                return 'idle' if now - self.pressed < (JOINED if self._hurry() else SETTLE) else None
            if self.spent >= step.seconds or (step.kind == 'gauge' and seen.full):
                return None
            if step.kind == 'wait':
                return 'idle'
            if step.kind == 'charge':
                return 'charge'
            # 经典模式下按住左键只出重击，普攻需要连点。
            return 'click:left' if self.classic else 'attack'

        kind = 'ultimate' if step.kind == 'ultimate' else 'skill'
        lit = getattr(seen, kind)
        slot = self.axis.slot(self.track.n)
        who = self.axis.team[slot - 1] if 0 < slot <= len(self.axis.team) else ''
        once = kind in USES.get(who, OTHER).once
        if self.pressed is not None:
            waited = now - self.pressed
            if step.kind == 'hold_skill':
                return 'hold_skill' if self.spent < step.seconds else None
            if self.away or (waited >= JOINED and self._hurry()) or (
                    waited >= SETTLE and (once or not lit)):
                return None
            if waited < PRESS_GAP:
                return 'idle' if waited < SETTLE else 'attack'
            if self.tries >= TRIES:
                return None
        elif self.here < LANDED:
            return 'idle'
        elif not lit:
            if step.optional and self.dark[kind] >= SKIP_DARK and self.calm >= RECOVER:
                return None
            if self.spent >= LIT_WAIT:
                self._note(f'{describe(step)}一直没亮，跳过')
                return None
            return 'attack'

        self.pressed = now
        self.tries += 1
        if step.kind == 'ultimate':
            self.ultimate_at = now
        if step.kind == 'hold_skill':
            self.spent = 0.
            return 'hold_skill'
        return info.key

    def next(self, seen, now):
        """喂这一帧看到的状态和当前时间，返回 'attack'/'charge'/'hold_skill'/键位/'shift'/'idle'。"""
        gap = now - self.last if self.last is not None else 0.
        self.last = now
        if len(self.axis.team) == 1 and seen.slot != 1:
            seen = Seen(slot=1, skill=seen.skill, skill_dark=seen.skill_dark,
                        ultimate=seen.ultimate, ultimate_dark=seen.ultimate_dark,
                        full=seen.full)
        self._look(seen, gap, now)
        for _ in range(len(self.axis.steps) + 1):
            step = self.track.step
            move = self._switch(step, seen, now) if step.kind == 'switch' else self._act(step, seen, now)
            if move is not None:
                return move
            self._go(self.track.n + 1)
        return 'attack'
