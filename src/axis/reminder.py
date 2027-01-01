"""Runtime reminder for the axis feature.

This module is the bridge between the stored axis data, the pure step follower
in :mod:`src.axis.hint` and the overlay.  It answers two questions:

* Which axis is active, and is it safe to guide the player through it?
* Given the current combat state and the keys the player is pressing, which
  step should the strip show right now?

Nothing in here sends input.  Key presses are only observed so that the manual
reminder advances when the player follows it.  Program-driven input belongs
to N2b and is not part of this module.
"""
from __future__ import annotations

from . import model
from .hint import Follow
from .model import EMPTY, AxisError
from .overlay import View
from .roster import lineup_check
from .team_wheel import TeamReading


NO_AXIS = 'no-axis'
UNKNOWN_FRAME = '看不清战斗画面，先别照着按'
UNREADABLE_KEYS = '读不到按键状态，先别照着按'
LOST_AFTER = 2.0          # a confirmed non-combat gap longer than this ends the session
TEAM_LOST_AFTER = 6.0     # missing/unreadable team wheel (e.g. ultimate animation) keeps guiding this long
WORDS_SHOWN = 1.8         # how long a slip message stays visible
KEY_ORDER = ('1', '2', '3', '4', 'e', 'q', 'shift', 'lmb')

__all__ = [
    'ManualFollow', 'Reminder', 'active', 'team_mismatch', 'NO_AXIS',
    'UNKNOWN_FRAME', 'UNREADABLE_KEYS', 'LOST_AFTER', 'TEAM_LOST_AFTER', 'WORDS_SHOWN',
]


class ManualFollow(Follow):
    """Manual helper that advances time-based steps, including the gauge.

    The gauge could only be completed with disc vision, which is not wired
    here yet, so in manual mode the gauge step runs
    on its configured duration just like attack and hold steps.  This is a
    conservative timer, not a claim that the disc was recognised.
    """

    def tick(self, now):
        step = self.step
        if (step.kind == 'gauge' and self.began is not None and step.seconds
                and now - self.began >= step.seconds):
            self._done(now)
            return 0.
        return super().tick(now)


class Reminder:
    """State of one combat's reminder.

    ``observe(state, now, keys=None)`` is the only input the task feeds:

    * ``'combat'`` — a valid combat frame (simplified-combat HUD seen);
    * ``'away'`` — a valid non-combat frame; hide at once;
    * ``'unknown'`` — no trustworthy frame; show an explanation, do not guide.

    A readable non-combat state lasting longer than ``LOST_AFTER`` ends the
    session, so the next combat starts from the first opening step again.
    An unconfirmed lineup (hidden wheel during ultimate animations, unreadable
    avatars) keeps the current steps and progress for ``TEAM_LOST_AFTER``
    before stopping guidance; a readable mismatch stops at once.
    """

    def __init__(self, axis, problem=''):
        self.axis = axis
        self.problem = problem
        self.unknown_words = UNKNOWN_FRAME
        self.follow = None
        self.fighting = False
        self.shown = False
        self.unknown = False
        self.lost_since = None
        self.unconfirmed_since = None
        self.now = 0.
        self.known = frozenset()
        self.team = ''

    # session -----------------------------------------------------------
    def _start(self, now):
        self.fighting = True
        self.shown = True
        self.unknown = False
        self.lost_since = None
        self.unconfirmed_since = None
        self.known = frozenset()
        self.team = ''
        self.follow = None if self.problem else ManualFollow(self.axis)
        self.now = now

    def stop(self):
        self.fighting = False
        self.shown = False
        self.unknown = False
        self.lost_since = None
        self.unconfirmed_since = None
        self.known = frozenset()
        self.follow = None

    def bind_team(self, names, now=None):
        """Compare the observed in-game lineup with the axis team.

        ``names`` is the lineup in slot order.  A :class:`TeamReading` from the
        real wheel adapter is compared by :func:`lineup_check`, which fails
        closed on unrecognized slots and characters without a template.  Plain
        name sequences stay accepted for injected probes and legacy tests.

        A readable different character stops guidance at once.  A temporarily
        unreadable lineup (hidden wheel during ultimate animations, blurred
        avatars or a failed probe) keeps the current axis and progress for up
        to ``TEAM_LOST_AFTER`` seconds, then stops guidance with the reason.
        """
        if not self.fighting:
            return ''
        now = self.now if now is None else now
        if isinstance(names, TeamReading):
            status, message = lineup_check(self.axis, names)
        elif names is None:
            status, message = 'unconfirmed', team_mismatch(self.axis, names)
        else:
            message = team_mismatch(self.axis, names)
            status = 'mismatch' if message else 'ok'
        if status == 'ok':
            self.unconfirmed_since = None
            self.team = ''
            return ''
        if status == 'mismatch':
            self.unconfirmed_since = None
            self.team = message
            return message
        if self.team:
            return self.team
        if self.unconfirmed_since is None:
            self.unconfirmed_since = now
        if now - self.unconfirmed_since >= TEAM_LOST_AFTER:
            self.team = message
            return message
        return ''

    # observation -------------------------------------------------------
    def observe(self, state, now, keys=None, presses=None):
        self.now = max(self.now, now)
        if state == 'combat':
            if not self.fighting:
                self._start(now)
            elif not self.shown:
                self.shown = True
                self.unknown = False
                self.lost_since = None
                # Keys already held while away are not fresh presses.
                self.known = frozenset(keys or ())
            if keys is not None:
                if self.team:
                    # A mismatched/unknown lineup stops guidance: remember what
                    # is held, but never move the arrow while it is stopped.
                    self.known = frozenset(keys)
                else:
                    self._keys(keys, now, presses)
            if self.follow is not None and self.shown and not self.problem and not self.team:
                self.follow.tick(now)
            return
        if not self.fighting:
            return
        if not self.shown:
            if self.lost_since is None:
                self.lost_since = now
            if now - self.lost_since >= LOST_AFTER:
                self.stop()
            return
        self.shown = False
        self.lost_since = now
        self.unknown = state == 'unknown'
        self.known = frozenset()

    def _keys(self, keys, now, presses=None):
        keys = frozenset(keys)
        previous = self.known
        if self.follow is None:
            self.known = keys
            return
        if presses is None:
            pressed = [key for key in KEY_ORDER if key in keys and key not in previous]
        else:
            pressed = [key for key in presses if key in KEY_ORDER]
        released = [key for key in KEY_ORDER if key not in keys and key in previous]
        self.known = keys
        for key in pressed:
            self.follow.press(key, now)
            if presses is not None and key not in keys:
                # The key was tapped and released between two reminder ticks.
                self.follow.release(key, now)
        for key in released:
            self.follow.release(key, now)

    # view --------------------------------------------------------------
    def view(self):
        if not self.fighting:
            return None
        if not self.shown:
            if self.unknown:
                return View(None, words=self.unknown_words, off=True)
            return None
        if self.problem:
            return View(None, words=self.problem, off=True)
        if self.team:
            return View(None, words=self.team, off=True)
        follow = self.follow
        if follow is None:
            return View(None, words=self.problem or '这套轴现在不能用，先别照着按', off=True)
        share = follow.tick(self.now)
        words, wrong, missed = '', None, None
        slip = follow.slip
        if slip is not None and self.now - slip.time <= WORDS_SHOWN:
            words = slip.words
            if slip.missed is None:
                wrong = slip.time
            else:
                missed = slip.missed
        return View(self.axis, follow.track.n, share, False, words, wrong, missed, False)


def team_mismatch(axis, names):
    """Explain why the observed lineup does not match; empty when it does."""
    if names is None:
        return '确认不了游戏里当前的队伍，先别照着按'
    names = tuple(names)
    declared = [(i, name) for i, name in enumerate(axis.team, 1) if name != EMPTY]
    if not declared:
        return ''
    wrong = [(i, name) for i, name in declared if i > len(names) or names[i - 1] != name]
    if not wrong:
        return ''
    shown = '、'.join(name or '空' for name in names) or '看不清'
    return f'游戏里当前队伍（{shown}）和这套轴不一样，先核对队伍，别照着按'


def active(store=None):
    """Return ``(axis, reason)`` for the axis currently selected by the player."""
    store = store or model.Store()
    name = store.using()
    if not name:
        return None, '还没有可用的轴：先在「打轴」页新建或导入一套轴'
    try:
        axis = store.load(name)
    except FileNotFoundError:
        return None, f'找不到轴「{name}」，先到「打轴」页检查文件或重新选择'
    except AxisError as error:
        return None, f'轴「{name}」有问题：{error}'
    except (OSError, UnicodeError) as error:
        return None, f'读不出轴「{name}」（{type(error).__name__}），先到「打轴」页检查'
    problems = model.check(axis)
    if problems:
        return None, f'轴「{name}」还不能用：' + '；'.join(problems)
    return axis, ''
