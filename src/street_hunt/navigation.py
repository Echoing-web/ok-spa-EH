"""Foreground session adapter and map navigation for the street hunt."""
from __future__ import annotations

from typing import Any, Callable, Optional, Tuple

from src import map_travel
from src import combat_input
from src.click_timing import CLICK_AFTER_SLEEP, CLICK_HOLD_SECONDS, click_sequence
from src.foreground_session import ForegroundSession
from src.frame_geometry import (
    CAPTURE_WITH_TITLE_BAR,
    CLIENT_BOTTOM,
    CLIENT_TOP,
    FrameGeometry,
    FrameGeometryError,
    REF_HEIGHT,
    REF_WIDTH,
    attach_geometry,
    client_area,
    map_reference_point,
)
from src.task_control import task_stopped

from .calibration import ActionBindings
from .model import HuntExit, Observation, SCREEN_WORLD


class StreetSession(ForegroundSession):
    """16:9-only foreground session with input-ownership checks and release."""

    EXIT_ERROR = HuntExit
    STOPPED_MESSAGE = "自动刷狼人任务已停止"
    NOT_FOREGROUND_MESSAGE = "游戏不在前台或任务已暂停，已停止刷狼人并释放按键"
    SCREENSHOT_PREFIX = "street_hunt"

    def __init__(self, task):
        super().__init__(task)
        self._down_buttons: set[str] = set()

    @staticmethod
    def _normalize_frame(frame):
        try:
            normalized = client_area(frame)
        except FrameGeometryError as exc:
            if exc.reason == "missing":
                raise HuntExit("未捕获到游戏画面，已停止自动刷狼人。") from exc
            raise HuntExit(
                f"游戏画面不是 16:9，已停止自动刷狼人且未发送任何输入：{exc}"
            ) from exc
        if tuple(frame.shape[:2]) == CAPTURE_WITH_TITLE_BAR:
            # client_area() reports the cropped 1080-row view; for relative
            # clicks the content rect must stay anchored in the full captured
            # window (52 px title bar), exactly like normalized_to_raw_point().
            height, width = frame.shape[:2]
            normalized = attach_geometry(
                normalized,
                FrameGeometry((width, height), (0, CLIENT_TOP, width, CLIENT_BOTTOM)),
            )
        return normalized

    # ---- lifecycle / ownership -------------------------------------------
    def ensure_running(self):
        self._ensure_running()

    def _check_input(self):
        check = getattr(self.task, "_input_guard_check", None)
        if not callable(check):
            raise HuntExit("无法确认键鼠输入所有权，已停止自动刷狼人。")
        decision = check()
        if not getattr(decision, "ok", False):
            detail = getattr(decision, "detail", None) or "当前不能发送键鼠输入"
            raise HuntExit(f"{detail}，已停止自动刷狼人并释放按键。")

    def check_input(self):
        """Raise unless the task may currently send foreground input."""
        self._check_input()
        self._ensure_running()

    # ---- input ------------------------------------------------------------
    def click(self, x, y, delay=None):
        self._ensure_running()
        if self._frame_geometry is None:
            raise HuntExit("尚未取得有效的 16:9 游戏画面，未发送任何输入。")
        self._check_input()
        relative_x, relative_y = map_reference_point(
            x, y, (REF_WIDTH, REF_HEIGHT), self._frame_geometry,
        )
        click_sequence(
            lambda: self.task.move_relative(relative_x, relative_y),
            self.sleep,
            self.check_input,
            lambda **timing: self.task.click_relative(relative_x, relative_y, **timing),
        )
        self._ensure_running()
        if delay is not None:
            self.sleep(max(0.0, float(delay)))

    def press_key(self, name, after_sleep=None, down_time=None):
        self._check_input()
        self._ensure_running()
        self.task.send_key(
            name,
            down_time=CLICK_HOLD_SECONDS if down_time is None else float(down_time),
            after_sleep=CLICK_AFTER_SLEEP if after_sleep is None else float(after_sleep),
        )
        self._ensure_running()

    def press(self, name):
        """Short press used by the combat driver for prompt responses."""
        self._check_input()
        self._ensure_running()
        self.task.send_key(name, down_time=self.KEY_DOWN_TIME, after_sleep=CLICK_AFTER_SLEEP)
        self._ensure_running()

    def mouse_down(self, key="left"):
        self._check_input()
        self._ensure_running()
        normalized = str(key).strip().lower()
        self.task.mouse_down(key=normalized)
        self._down_buttons.add(normalized)

    def mouse_up(self, key="left"):
        # Releasing must work even after focus loss, pause, stop or user
        # takeover: the button was already pressed and must not stay held.
        normalized = str(key).strip().lower()
        try:
            self.task.mouse_up(key=normalized)
        finally:
            self._down_buttons.discard(normalized)

    def release_held(self):
        """Release every button this session still holds; never raises."""
        for key in list(self._down_buttons):
            try:
                self.mouse_up(key)
            except Exception:
                pass

    def lock_target(self):
        self._check_input()
        self._ensure_running()
        combat_input.send_lock_click(
            "middle",
            interaction=self.task.executor.interaction,
            stopped=lambda: task_stopped(self.task),
        )
        self._ensure_running()


class _SharedMapTravelOps:
    """Adapter over the repository's shared map-travel recognition helpers."""

    def panel_button(self, frame):
        return map_travel.panel_button(frame)

    def confirm_button(self, frame):
        return map_travel.confirm_button(frame)


def _button_point(result: Any) -> Optional[Tuple[int, int]]:
    if result is None:
        return None
    _name, point = result
    return int(point[0]), int(point[1])


class StreetNavigator:
    """Open the map, pick one patrol point and travel there.

    It reuses the local shared map-travel recognition (``panel_button`` /
    ``confirm_button``) instead of a second map-movement implementation.  Only
    when the street world is positively recognised does it press the map key
    (or the caller passes ``map_open=True`` when the map is known to be open).
    """

    MAP_OPEN_MESSAGE = "打开地图"
    PANEL_MISSING_MESSAGE = "未识别到「快速移动/前往」按钮"
    CONFIRM_MISSING_MESSAGE = "未识别到传送确认按钮"

    def __init__(
        self,
        session,
        vision,
        actions: ActionBindings,
        *,
        map_ops: Any = None,
        poll_seconds: float = 0.25,
        map_timeout: float = 12.0,
        panel_timeout: float = 6.0,
        confirm_timeout: float = 3.0,
        arrive_timeout: float = 20.0,
        clock: Optional[Callable[[], float]] = None,
    ):
        self.session = session
        self.vision = vision
        self.actions = actions
        self.map_ops = map_ops if map_ops is not None else _SharedMapTravelOps()
        self.poll_seconds = float(poll_seconds)
        self.map_timeout = float(map_timeout)
        self.panel_timeout = float(panel_timeout)
        self.confirm_timeout = float(confirm_timeout)
        self.arrive_timeout = float(arrive_timeout)
        self.clock = clock or session.now

    def _guard(self):
        guard = getattr(self.session, "ensure_running", None)
        if callable(guard):
            guard()
        else:
            self.session._ensure_running()

    def observe(self) -> Observation:
        self._guard()
        return self.vision.observe(self.session.screen())

    def _wait_frame(self, extract: Callable[[Any], Any], timeout: float):
        deadline = self.clock() + float(timeout)
        while self.clock() <= deadline:
            self._guard()
            frame = self.session.screen()
            result = extract(frame)
            if result is not None:
                return result
            self.session.sleep(self.poll_seconds)
        return None

    def travel_to(self, point: int, *, map_open: bool = False) -> None:
        point = int(point)
        self._guard()
        if not map_open:
            observation = self.observe()
            if observation.screen == SCREEN_WORLD:
                self.session.log(f"打开地图，准备前往巡逻点 {point}。")
                self.session.press_key(self.actions.open_map)

        pins = self._wait_frame(
            lambda frame: self.vision.find_patrol(frame, (point,)) or None,
            self.map_timeout,
        )
        if not pins:
            raise HuntExit(
                f"打开地图后未识别到巡逻点 {point} 的标记，未点击地图，已停止。"
            )
        pin = pins[0]
        self._guard()
        self.session.log(f"选择巡逻点 {point} 的标记。")
        self.session.click(pin.x, pin.y)

        panel = self._wait_frame(
            lambda frame: _button_point(self.map_ops.panel_button(frame)),
            self.panel_timeout,
        )
        if panel is None:
            raise HuntExit(
                f"选择巡逻点 {point} 后{self.PANEL_MISSING_MESSAGE}，未点击移动按钮，已停止。"
            )
        self._guard()
        self.session.log(f"点击巡逻点 {point} 的「快速移动/前往」按钮。")
        self.session.click(panel[0], panel[1])

        confirm = self._wait_frame(
            lambda frame: _button_point(self.map_ops.confirm_button(frame)),
            self.confirm_timeout,
        )
        if confirm is not None:
            self._guard()
            self.session.log(f"确认传送到巡逻点 {point}。")
            self.session.click(confirm[0], confirm[1])

        deadline = self.clock() + self.arrive_timeout
        while self.clock() <= deadline:
            self._guard()
            if self.vision.observe(self.session.screen()).screen == SCREEN_WORLD:
                self.session.log(f"已到达巡逻点 {point}。")
                return
            self.session.sleep(self.poll_seconds)
        raise HuntExit(f"传送到巡逻点 {point} 后未回到街巷场景，已停止。")
