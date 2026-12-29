"""Foreground patrol session layered on the shared street-hunt session.

``PatrolSession`` reuses ``StreetSession``'s guarded WASD holds, input guard
and unconditional release, adding route-patrol messages, event-ledger marks
for every held key/button, pause release/restore and a conservative stop on
focus-loss pause.  It never sends input while recording.
"""
from __future__ import annotations

import threading

from src.compat.ok_script.forced_release import force_release_input
from src.compat.ok_script.run_registry import run_coordinator_for
from src.held_inputs import mark_held, mark_released, register_pause_listener
from src.runtime_clock import timing_paused, wait_while_paused
from src.street_hunt.navigation import StreetSession
from src.task_control import task_is_disabled


class PatrolExit(RuntimeError):
    """Stop the patrol task with a user-facing reason."""

    def __init__(self, message, code=""):
        super().__init__(message)
        self.code = code


class PatrolSession(StreetSession):
    """Foreground-only session for experimental route patrol."""

    EXIT_ERROR = PatrolExit
    STOPPED_MESSAGE = "自动采集路线巡游任务已停止"
    NOT_FOREGROUND_MESSAGE = "游戏不在前台，自动采集路线巡游已停止并松开按键"
    SCREENSHOT_PREFIX = "patrol"
    FOREGROUND_NAVIGATION_MESSAGE = "未能将游戏切回前台，未发送自动采集路线巡游移动按键"

    def __init__(self, task):
        super().__init__(task)
        self._hold_lock = threading.RLock()
        self._logical_keys = []
        self._logical_buttons = []
        self._focus_lost = False
        self._pause_unregister = register_pause_listener(task, self._on_pause_release)

    def _fail(self, message, code=""):
        if not code:
            if message == self.NOT_FOREGROUND_MESSAGE:
                code = "not_foreground"
            elif message == self.STOPPED_MESSAGE:
                code = "stopped"
        raise PatrolExit(message, code=code)

    # -- input ownership --------------------------------------------------
    def _input_guard(self):
        check = getattr(self.task, "_input_guard_check", None)
        if callable(check):
            decision = check()
            if decision is not None and getattr(decision, "ok", True) is False:
                detail = getattr(decision, "detail", "") or ""
                code = getattr(decision, "code", "") or ""
                if code == "not_foreground" or "not in the foreground" in detail:
                    detail = self.NOT_FOREGROUND_MESSAGE
                elif code == "stopped":
                    detail = self.STOPPED_MESSAGE
                elif not detail:
                    detail = "用户正在操作，自动采集路线巡游已停止"
                self._fail(detail, code=code)
        self._ensure_running()

    def _ensure_running(self):
        if self._focus_lost:
            self._fail(self.NOT_FOREGROUND_MESSAGE)
        try:
            super()._ensure_running()
        except PatrolExit:
            if self._down_keys:
                self._release_keys_on_ready = True
            raise
        if self._focus_lost:
            self._fail(self.NOT_FOREGROUND_MESSAGE)
        if self._release_keys_on_ready:
            self._release_keys_on_ready = False
            self.release_keys()

    def _press_key(self, key):
        with self._hold_lock:
            return super()._press_key(key)

    def _release_key(self, key):
        with self._hold_lock:
            return super()._release_key(key)

    def hold_keys(self, keys, seconds, guard, release_when=None, while_held=None):
        return super().hold_keys(
            keys, seconds, guard,
            release_when=release_when, while_held=while_held,
        )

    # -- pause/focus ------------------------------------------------------
    def _on_pause_release(self):
        with self._hold_lock:
            logical_keys = list(self._down_keys)
            logical_buttons = list(self._down_buttons)
            self._logical_keys = logical_keys
            self._logical_buttons = logical_buttons
            try:
                coordinator = run_coordinator_for(getattr(self.task, "executor", None))
                if coordinator is not None and bool(getattr(coordinator, "auto_paused", False)):
                    self._focus_lost = True
                    self._logical_keys = []
                    self._logical_buttons = []
            except Exception:
                pass
            interaction = getattr(getattr(self.task, "executor", None), "interaction", None)
            for key in logical_keys:
                try:
                    force_release_input(
                        interaction, "key", key, owner=self.task, notify=False,
                    )
                except Exception:
                    pass
                mark_released(self.task, "key", key)
            for button in logical_buttons:
                try:
                    force_release_input(
                        interaction, "mouse", button, owner=self.task, notify=False,
                    )
                except Exception:
                    pass
                mark_released(self.task, "mouse", button)
            self._down_keys.clear()
            self._down_buttons.clear()

    def _restore_physical(self):
        with self._hold_lock:
            keys = list(self._logical_keys)
            buttons = list(self._logical_buttons)
            self._logical_keys = []
            self._logical_buttons = []
            for key in keys:
                if key in self._down_keys:
                    continue
                try:
                    self._press_key(key)
                except Exception as exc:
                    raise self.EXIT_ERROR(str(exc)) from exc
            for button in buttons:
                if button in self._down_buttons:
                    continue
                try:
                    self.task.mouse_down(key=button)
                except Exception as exc:
                    raise self.EXIT_ERROR(str(exc)) from exc
                self._down_buttons.add(button)
                mark_held(self.task, "mouse", button)

    def _on_foreground_ready(self):
        if self._focus_lost:
            return
        self._restore_physical()

    # -- recording/playback helpers --------------------------------------
    def recording_gate(self):
        """Check stop/focus/pause for passive recording without user-busy guard."""
        if task_is_disabled(self.task) or self.task.exit_is_set():
            raise PatrolExit(self.STOPPED_MESSAGE, code="stopped")
        if timing_paused(self.task):
            if not wait_while_paused(self.task):
                raise PatrolExit(self.STOPPED_MESSAGE, code="stopped")
            if task_is_disabled(self.task) or self.task.exit_is_set():
                raise PatrolExit(self.STOPPED_MESSAGE, code="stopped")
            if self._focus_lost:
                raise PatrolExit(self.NOT_FOREGROUND_MESSAGE, code="not_foreground")
            if not self.task._is_foreground():
                raise PatrolExit(self.NOT_FOREGROUND_MESSAGE, code="not_foreground")
            return "resumed"
        if not self.task._is_foreground():
            raise PatrolExit(self.NOT_FOREGROUND_MESSAGE, code="not_foreground")
        return "ok"

    def close(self):
        unregister = getattr(self, "_pause_unregister", None)
        if unregister is not None:
            unregister()
            self._pause_unregister = None
        try:
            self.release_held()
        except Exception:
            pass
        self._logical_keys = []
        self._logical_buttons = []


__all__ = ["PatrolExit", "PatrolSession"]
