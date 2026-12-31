"""Foreground session adapter for the Hilbert Hotel task."""
from __future__ import annotations

import time

from src.compat.ok_script.navigation import (
    press_navigation_key,
    release_navigation_key,
    uses_foreground_navigation,
)
from src.foreground_session import ForegroundSession
from src.frame_geometry import (
    FrameGeometryError,
    client_area,
    geometry_of,
    resize_reference,
)
from src.task_control import task_stopped


class HotelSession(ForegroundSession):
    """A 16:9 foreground-only session with explicit key down/up tracking."""

    STOPPED_MESSAGE = "任务已停止"
    NOT_FOREGROUND_MESSAGE = "游戏不在前台或任务已暂停，已停止"
    SCREENSHOT_PREFIX = "hotel"
    FOREGROUND_NAVIGATION_MESSAGE = "未能将游戏切回前台，未在旅馆中移动"
    FRAME_RETRY_SECONDS = 1.5
    FRAME_RETRY_INTERVAL = 0.12
    FRAME_RETRY_ATTEMPTS = 12

    def __init__(self, task):
        super().__init__(task)
        self._down_keys: set[str] = set()
        # 由真实键盘（切回前台后的导航）按住的键；释放时不检查前台。
        self._real_keys: set[str] = set()
        self._down_buttons: set[str] = set()

    @staticmethod
    def _normalize_frame(frame):
        try:
            return resize_reference(client_area(frame))
        except FrameGeometryError as exc:
            raise RuntimeError(f"游戏画面不是 16:9，未继续旅馆操作：{exc}") from exc

    def screen(self):
        """Capture one normalized frame with bounded retries for transient Nones."""
        deadline = time.monotonic() + self.FRAME_RETRY_SECONDS
        for attempt in range(1, self.FRAME_RETRY_ATTEMPTS + 1):
            self._ensure_running()
            frame = self.task.next_frame()
            if frame is not None:
                normalized = self._normalize_frame(frame)
                self._frame_geometry = geometry_of(normalized)
                return normalized
            if task_stopped(self.task):
                self._fail(self.STOPPED_MESSAGE)
            remaining = deadline - time.monotonic()
            if attempt >= self.FRAME_RETRY_ATTEMPTS or remaining <= 0.0:
                break
            self.sleep(min(self.FRAME_RETRY_INTERVAL, remaining))
        if task_stopped(self.task):
            self._fail(self.STOPPED_MESSAGE)
        self._fail("未捕获到游戏画面，已停止")

    def key_down(self, name):
        self._ensure_running()
        normalized = str(name).strip().lower()
        if uses_foreground_navigation(self.task):
            # 后台窗口消息无法让角色走动：按住移动键前先切回
            # 真实前台，再用真实键盘按下。
            press_navigation_key(self.task, name, self.FOREGROUND_NAVIGATION_MESSAGE)
            self._real_keys.add(normalized)
        else:
            self.task.send_key_down(name)
        self._down_keys.add(normalized)

    def key_up(self, name):
        # Release must work even after focus loss, pause or cancellation; the
        # key was already pressed and leaving it held would affect the user.
        normalized = str(name).strip().lower()
        try:
            if normalized in self._real_keys:
                release_navigation_key(name, owner=self.task)
            else:
                self.task.send_key_up(name)
        finally:
            self._real_keys.discard(normalized)
            self._down_keys.discard(normalized)

    def mouse_down(self, key="left"):
        self._ensure_running()
        normalized = str(key).strip().lower()
        self.task.mouse_down(key=normalized)
        self._down_buttons.add(normalized)

    def mouse_up(self, key="left"):
        # Like key_up, releasing must work after focus loss, pause or cancel.
        normalized = str(key).strip().lower()
        try:
            self.task.mouse_up(key=normalized)
        finally:
            self._down_buttons.discard(normalized)

    def lock_target(self):
        self._ensure_running()
        from src.combat_input import send_lock_click
        from src.task_control import task_stopped

        interaction = getattr(getattr(self.task, "executor", None), "interaction", None)
        send_lock_click("middle", interaction=interaction, stopped=lambda: task_stopped(self.task))
        self._ensure_running()

    def release_held(self):
        for name in list(self._down_keys):
            try:
                self.key_up(name)
            except Exception:
                pass
        for button in list(self._down_buttons):
            try:
                self.mouse_up(button)
            except Exception:
                pass

    def close(self):
        self.release_held()
