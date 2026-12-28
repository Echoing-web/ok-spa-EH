"""打轴（只提醒）常驻触发任务。

按「打轴」页里选中的轴，在进入战斗后显示现在该按什么、后面几步是什么。
只提醒、不按键：本任务不发送任何键鼠输入，只读取当前是否处于战斗和玩家按住了哪些键
来让提示条跟着走。缺轴、坏轴、读不到按键画面、读不出队伍轮盘、或队伍不符都会停下提示
并说明原因；队伍由只读的 ``team_wheel`` 适配器从当前战斗帧识别，不需要测试覆盖探针。

框架复用：ok-script 3.0.31 的 ``TriggerTask`` 提供触发周期与暂停/停止，
``FreshFrameMixin`` 取新帧，``ForegroundGuard`` 负责前台/暂停门槛，
``active_monotonic`` 在暂停时冻结计时，提示条由项目级 ``axis.overlay`` 绘制。
配置由框架的 ``default_config`` 提供；本任务只新增一个 ``_enabled`` 开关，
没有另起配置或调度机制。
"""
from __future__ import annotations

import logging

from src.battle_vision import find_combat_hud
from src.runtime_clock import active_monotonic
from src.tasks.GameTriggerTask import GameTriggerTask
from src.tasks.foreground import ForegroundGuard
from src.tasks.fresh_frame import FreshFrameMixin

from . import overlay
from .keys import held_keys
from .reminder import UNKNOWN_FRAME, Reminder, active
from .team_wheel import read_team

logger = logging.getLogger(__name__)

UNREADABLE_KEYS = '读不到按键状态，先别照着按'


class AxisReminderTask(FreshFrameMixin, ForegroundGuard, GameTriggerTask):
    """Axis reminder trigger task (manual mode only, never sends input)."""

    def __init__(self, *args, **kwargs):
        from ok.ui.qt.kit import icon
        super().__init__(*args, **kwargs)
        self.icon = icon('timer')
        self.name = 'Axis Reminder'
        self.description = (
            'Shows what to press next and the following steps of the axis selected '
            'on the Axis page while a fight is on. Manual only: it never sends keys '
            'or clicks. Missing or broken axes, unreadable combat frames/keys, an '
            'unreadable team wheel and a mismatched team stop the hint and explain why.'
        )
        self.instructions = (
            'First pick or create an axis on the left Axis page. The strip appears '
            'when combat starts and hides after it ends. It only follows the keys '
            'you press and never presses anything for you.'
        )
        self.trigger_interval = 0.08
        self.default_config.update({'_enabled': False})
        self._reminder = None
        self._logged = ''

    # ------------------------------------------------------------- overrides
    def _now(self):
        return active_monotonic(self)

    def _read_frame(self):
        return self.frame

    def _read_keys(self):
        return held_keys()

    def _read_team(self, frame):
        """Read the real combat-frame wheel; failures come back as explained readings.

        The adapter is read-only and uses the measured upstream coordinates,
        templates and thresholds.  Its :class:`TeamReading` always stops
        guidance with a reason when the wheel/templates/frame cannot confirm
        the declared slots, so the default task never skips the lineup check.
        """
        return read_team(frame)

    def _gate_open(self):
        try:
            return bool(self._is_foreground())
        except Exception:
            return False

    def _log_reason(self, reason):
        text = reason or ''
        if text == self._logged:
            return
        self._logged = text
        try:
            if text:
                self.log_warning(text, notify=False)
                self.info_set('Axis', text)
            else:
                self.info_set('Axis', 'Reminder on')
        except Exception:
            pass

    # --------------------------------------------------------------- lifecycle
    def finish(self):
        """Drop the session and remove the strip (safe to call repeatedly)."""
        self._reminder = None
        self._logged = ''
        try:
            overlay.hide()
        except Exception:
            logger.debug('axis overlay hide failed', exc_info=True)

    def disable(self):
        super().disable()
        self.finish()

    def run(self):
        if not self._gate_open():
            self.finish()
            return False
        now = self._now()
        try:
            frame = self._read_frame()
        except Exception:
            frame = None
        state, keys = 'unknown', None
        if frame is not None:
            try:
                state = 'combat' if find_combat_hud(frame) is not None else 'away'
            except Exception:
                state = 'unknown'
        if state == 'combat':
            if self._reminder is None or not self._reminder.fighting:
                axis, reason = active()
                if axis is not None and getattr(axis, 'is_script', False):
                    axis, reason = None, '这套脚本轴只支持自动打轴；提醒条只支持普通步骤轴'
                self._reminder = Reminder(axis, reason)
                self._log_reason(reason)
                # Enter the combat session first so the lineup check and key
                # observation below apply before any step is shown as usable.
                self._reminder.observe('combat', now, None)
            team_failed = False
            try:
                team = self._read_team(frame)
            except Exception:
                team, team_failed = None, True
            if team_failed:
                self._reminder.bind_team(None)
            elif team is not None:
                self._reminder.bind_team(team)
            try:
                keys = self._read_keys()
            except Exception:
                state, keys = 'unknown', None
        if self._reminder is None:
            self._hide()
            return False
        self._reminder.observe(state, now, keys)
        if not self._reminder.fighting:
            self._reminder = None
            self._logged = ''
            self._hide()
            return False
        self._present()
        return False

    def _present(self):
        reminder = self._reminder
        try:
            view = reminder.view() if reminder is not None and reminder.fighting else None
        except Exception:
            logger.debug('axis reminder view failed', exc_info=True)
            view = None
        if view is None:
            self._hide()
            return
        try:
            overlay.show(reminder)
        except Exception:
            logger.debug('axis overlay show failed', exc_info=True)

    @staticmethod
    def _hide():
        try:
            overlay.hide()
        except Exception:
            logger.debug('axis overlay hide failed', exc_info=True)


__all__ = ['AxisReminderTask', 'UNREADABLE_KEYS']
