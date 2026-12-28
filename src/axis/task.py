"""打轴常驻触发任务：同一套轴可选「提醒打轴」或「自动打轴」。

* 提醒打轴（默认）：只读提示条，按「打轴」页选中的轴显示下一步和后续步骤，
  只跟随玩家实际按下的键推进，从不发送输入。按键由后台 :class:`KeyMonitor`
  高频采样，避免完整画面/阵容识别的耗时让快速点按落在两次任务轮询之间。
* 自动打轴：在确认战斗界面、队伍与技能状态后由 :class:`AxisDrive` 发送键鼠，
  失去前台、暂停、用户占用、状态看不清或队伍不符时停手并松开全部按住的键。

两种模式共用 `ok-script` 的触发任务生命周期、`ForegroundGuard`、
``FreshFrameMixin``、``held_inputs`` 持有账本与 ``combat_input`` 互斥；
本模块只负责在两种模式间切换与提醒条会话，不另起调度或输入框架。
"""
from __future__ import annotations

import logging

from src.battle_vision import find_combat_hud
from src.runtime_clock import active_monotonic
from src.tasks.GameTriggerTask import GameTriggerTask

from . import overlay
from .auto import AxisAutoTask
from .keys import KeyMonitor
from .reminder import UNKNOWN_FRAME, Reminder, active
from .roster import read_enhanced_team

logger = logging.getLogger(__name__)

UNREADABLE_KEYS = '读不到按键状态，先别照着按'
REMINDER_MODE = '提醒打轴'
AUTO_MODE = '自动打轴'
MODES = (REMINDER_MODE, AUTO_MODE)


class AxisTask(AxisAutoTask):
    """Unified axis trigger task: read-only reminder or automatic driving."""

    def __init__(self, *args, **kwargs):
        from ok.ui.qt.kit import icon
        super().__init__(*args, **kwargs)
        self.icon = icon('timer')
        self.name = 'Axis'
        self.description = (
            'Uses the axis selected on the Axis page in one of two modes. '
            '提醒打轴 (Reminder, default) shows the next step and following steps in combat '
            'and advances only when you press the shown keys; it never sends input. '
            '自动打轴 (Auto) drives the axis with foreground input after the team and skill '
            'state are confirmed, turns off conflicting Auto Battle, and releases every held '
            'control whenever state is unknown or unsafe. Off by default.'
        )
        self.instructions = (
            'First pick or create an axis on the left Axis page, then choose Mode in the task '
            'settings: 提醒打轴 is the read-only manual strip, 自动打轴 sends the keys for you. '
            'In reminder mode just press the keys shown on the strip. In auto mode automatic '
            'combat is turned off on enable; pausing, stopping, losing focus or touching the '
            'keyboard/mouse stops input and releases held buttons.'
        )
        self.trigger_interval = 0.08
        self.default_config.update({'Mode': '提醒打轴'})
        self.config_type.update({
            'Mode': {'options': ['提醒打轴', '自动打轴']},
        })
        self.config_description.update({
            'Mode': '提醒打轴：只读提示条，只跟随你按下的键推进，不发送输入；'
                    '自动打轴：确认队伍和技能状态后由程序发键，开启时关闭冲突的自动战斗。',
        })
        self._reminder = None
        self._reminder_logged = ''
        self._active_mode = None
        self._key_monitor = None
        self._monitor_armed = False

    # ------------------------------------------------------------- mode
    def _mode(self):
        config = self.config if self.config is not None else {}
        try:
            value = config.get('Mode', REMINDER_MODE)
        except Exception:
            value = REMINDER_MODE
        return AUTO_MODE if value == AUTO_MODE else REMINDER_MODE

    def validate_config(self, key, value):
        if key == 'Mode':
            if value not in MODES:
                return 'Mode must be 提醒打轴 or 自动打轴.'
            return None
        return super().validate_config(key, value)

    def _stop_key_monitor(self):
        monitor, self._key_monitor = self._key_monitor, None
        if monitor is not None:
            try:
                monitor.stop()
            except Exception:
                logger.debug('axis key monitor stop failed', exc_info=True)

    def _ensure_key_monitor(self):
        if self._key_monitor is not None:
            return self._key_monitor
        try:
            monitor = KeyMonitor()
        except OSError:
            return None
        monitor.start()
        self._key_monitor = monitor
        return monitor

    def _poll_reminder_keys(self):
        monitor = self._key_monitor
        if monitor is not None:
            return monitor.take()
        return self._read_keys(), None

    def _finish_reminder(self):
        self._reminder = None
        self._reminder_logged = ''
        try:
            overlay.hide()
        except Exception:
            logger.debug('axis overlay hide failed', exc_info=True)

    # ---------------------------------------------------------- lifecycle
    def enable(self):
        if self._mode() == AUTO_MODE:
            self._monitor_armed = False
            self._stop_key_monitor()
            super().enable()
            return
        self._monitor_armed = True
        GameTriggerTask.enable(self)
        self._ensure_key_monitor()

    def disable(self):
        self._monitor_armed = False
        self._stop_key_monitor()
        self._finish_reminder()
        super().disable()

    def finish(self):
        self._finish_reminder()
        self._stop_key_monitor()
        super().finish()

    def on_destroy(self):
        self._finish_reminder()
        self._stop_key_monitor()
        super().on_destroy()

    def _on_executor_paused(self, paused=False):
        super()._on_executor_paused(paused)
        if paused:
            self._finish_reminder()

    def _on_held_inputs_released(self):
        super()._on_held_inputs_released()
        self._finish_reminder()

    def _read_team(self, frame):
        """Reminder mode uses the lightweight enhanced wheel/portrait reader."""
        if self._mode() == REMINDER_MODE or self._active_mode == REMINDER_MODE:
            return read_enhanced_team(frame)
        return super()._read_team(frame)

    # ------------------------------------------------------------- dispatch
    def run(self):
        mode = self._mode()
        if mode != self._active_mode:
            if self._active_mode == AUTO_MODE:
                self._drive.release_all('mode_changed')
                self._clear_play()
                self._logged = ''
            elif self._active_mode == REMINDER_MODE:
                self._finish_reminder()
            self._active_mode = mode
            self._logged = ''
            self._reminder_logged = ''
            if mode == REMINDER_MODE and self._monitor_armed:
                self._ensure_key_monitor()
            elif mode == AUTO_MODE:
                self._stop_key_monitor()
        if mode == AUTO_MODE:
            return super().run()
        return self._run_reminder()

    # -------------------------------------------------------------- reminder
    def _gate_open(self):
        try:
            return bool(self._is_foreground())
        except Exception:
            return False

    def _log_reminder_reason(self, reason):
        text = reason or ''
        if text == self._reminder_logged:
            return
        self._reminder_logged = text
        try:
            if text:
                self.log_warning(text, notify=False)
                self.info_set('Axis', text)
            else:
                self.info_set('Axis', 'Reminder on')
        except Exception:
            pass

    def _now(self):
        return active_monotonic(self)

    def _read_frame(self):
        return self.frame

    def _run_reminder(self):
        if not self._gate_open():
            self._finish_reminder()
            return False
        if self._key_monitor is None and self._enabled:
            # The task may have started enabled straight from the saved config
            # without going through enable(); start the monitor lazily.
            self._ensure_key_monitor()
        now = self._now()
        try:
            frame = self._read_frame()
        except Exception:
            frame = None
        state, keys, presses = 'unknown', None, ()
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
                self._log_reminder_reason(reason)
                # Enter the combat session first so the lineup check and key
                # observation below apply before any step is shown as usable.
                self._reminder.observe('combat', now, None)
            team_failed = False
            try:
                team = self._read_team(frame)
            except Exception:
                team, team_failed = None, True
            if team_failed:
                self._reminder.bind_team(None, now)
            elif team is not None:
                self._reminder.bind_team(team, now)
            try:
                keys, presses = self._poll_reminder_keys()
            except Exception:
                state, keys, presses = 'unknown', None, ()
        elif self._key_monitor is not None:
            try:
                self._key_monitor.take()
            except Exception:
                pass
        if self._reminder is None:
            self._hide_reminder()
            return False
        self._reminder.observe(state, now, keys, presses)
        if not self._reminder.fighting:
            self._reminder = None
            self._reminder_logged = ''
            self._hide_reminder()
            return False
        self._present_reminder()
        return False

    def _present_reminder(self):
        reminder = self._reminder
        try:
            view = reminder.view() if reminder is not None and reminder.fighting else None
        except Exception:
            logger.debug('axis reminder view failed', exc_info=True)
            view = None
        if view is None:
            self._hide_reminder()
            return
        try:
            overlay.show(reminder)
        except Exception:
            logger.debug('axis overlay show failed', exc_info=True)

    @staticmethod
    def _hide_reminder():
        try:
            overlay.hide()
        except Exception:
            logger.debug('axis overlay hide failed', exc_info=True)


__all__ = [
    'AxisTask', 'AUTO_MODE', 'REMINDER_MODE', 'MODES', 'UNKNOWN_FRAME', 'UNREADABLE_KEYS',
]