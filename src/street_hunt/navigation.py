"""Foreground session and real map navigation for the street hunt.

``StreetSession`` adds only the street-specific input ownership on top of the
shared :class:`src.foreground_session.ForegroundSession`: UI clicks keep the
standard hover/re-check/hold/settle timing, key and mouse holds always release
on stop, focus loss, user takeover or any exception, and camera turns go
through the shared :func:`src.camera_control.turn_view` wrapper (foreground /
window / cursor-occlusion checks and guard re-checks live there; this module
never talks to the mouse device directly).

``StreetNavigator`` walks the real pages with ``street_ui``: Esc back to the
street, main menu -> 城中动向 -> 万能事务 -> 侦破高危人员 map, drag/select a
patrol spot, click the travel button, confirm the observed quick-travel dialog
and wait for the open world again. Every click is read back before the next
input; an unknown page or dialog receives no input at all.
"""
from __future__ import annotations

import time
from contextlib import contextmanager

import numpy as np

from src.click_timing import CLICK_AFTER_SLEEP, CLICK_HOLD_SECONDS, click_sequence
from src.camera_control import turn_view
from src.combat_input import send_lock_click
from src.compat.ok_script.navigation import (
    ensure_navigation_foreground,
    press_navigation_key,
    release_navigation_key,
    uses_foreground_navigation,
)
from src.frame_geometry import (
    FrameGeometryError,
    attach_geometry,
    client_area,
    map_reference_point,
)
from src.foreground_session import ForegroundSession
from src.held_inputs import mark_held, mark_released
from src.task_control import task_stopped

from . import street_ui, turn_rate
from .model import HuntExit, PAGE_UNKNOWN, PAGE_WORLD, REFERENCE_HEIGHT, REFERENCE_WIDTH

STOPPED_MESSAGE = "自动刷狼人任务已停止"
NOT_FOREGROUND_MESSAGE = "游戏不在前台，自动刷狼人已停止并松开按键"
UNKNOWN_PAGE_MESSAGE = "当前画面无法识别为已确认的页面，未发送输入，自动刷狼人已停止。"
TRAVEL_LABELS = ("快速移动", "前往")
TRAVEL_AREA = (1380, 820, 1900, 1040)
TURN_CHUNK = 120
KEY_WHITELIST = ("w", "a", "s", "d")
FOREGROUND_NAVIGATION_MESSAGE = "未能将游戏切回前台，未发送自动刷狼人移动按键"


class StreetSession(ForegroundSession):
    """Foreground-only input session for the street hunt."""

    EXIT_ERROR = HuntExit
    STOPPED_MESSAGE = STOPPED_MESSAGE
    NOT_FOREGROUND_MESSAGE = NOT_FOREGROUND_MESSAGE
    FOREGROUND_NAVIGATION_MESSAGE = FOREGROUND_NAVIGATION_MESSAGE
    SCREENSHOT_PREFIX = "street_hunt"
    KEY_DOWN_TIME = 0.08

    def __init__(self, task):
        super().__init__(task)
        self._down_buttons = set()
        self._down_keys = set()
        self._release_keys_on_ready = False

    def _normalize_frame(self, frame):
        try:
            area = client_area(frame)
        except FrameGeometryError as exc:
            self._fail(str(exc))
        return area

    def ensure_running(self):
        self._ensure_running()

    def _input_guard(self):
        check = getattr(self.task, "_input_guard_check", None)
        if callable(check):
            decision = check()
            if decision is not None and getattr(decision, "ok", True) is False:
                self._fail(getattr(decision, "detail", "") or "用户正在操作，自动刷狼人已停止")
        self._ensure_running()

    def check_input(self):
        """Public input guard used by flow and combat before each input/frame."""
        self._input_guard()

    def _ensure_running(self):
        try:
            super()._ensure_running()
        except self.EXIT_ERROR:
            # Pause/focus loss may release held keys outside this session while
            # _down_keys still remembers them. Clean them only after the task
            # is genuinely ready again, not on every normal guard check.
            if self._down_keys:
                self._release_keys_on_ready = True
            raise
        if self._release_keys_on_ready:
            self._release_keys_on_ready = False
            self.release_keys()

    def _drag_point(self, x, y):
        fx, fy = map_reference_point(
            float(x), float(y), (REFERENCE_WIDTH, REFERENCE_HEIGHT), self._frame_geometry,
        )
        return fx, fy

    def click(self, x, y, delay=None):
        self._ensure_running()
        rel_x, rel_y = map_reference_point(
            float(x), float(y), (REFERENCE_WIDTH, REFERENCE_HEIGHT), self._frame_geometry,
        )
        click_sequence(
            lambda: self.task.move_relative(rel_x, rel_y),
            self.sleep,
            self.check_input,
            lambda **timing: self.task.click_relative(rel_x, rel_y, **timing),
        )
        self.check_input()
        if delay is not None:
            self.sleep(max(0.0, float(delay)))

    def press_key(self, name, *, after_sleep=None, down_time=None):
        self.check_input()
        self.task.send_key(
            name,
            down_time=self.KEY_DOWN_TIME if down_time is None else float(down_time),
            after_sleep=self.KEY_DOWN_TIME if after_sleep is None else float(after_sleep),
        )
        self.check_input()

    def press(self, name):
        self.check_input()
        self.task.send_key(name, down_time=self.KEY_DOWN_TIME, after_sleep=0.08)
        self.check_input()

    def release_keys(self):
        for key in list(self._down_keys):
            try:
                self._release_key(key)
            finally:
                self._down_keys.discard(key)

    def _press_key(self, key):
        if uses_foreground_navigation(self.task):
            # CursorSyncBackground 的键盘仍走后台 PostMessage，游戏会
            # 忽略移动键；行走必须切回真实前台并使用真实键盘按下。
            try:
                press_navigation_key(
                    self.task, key, self.FOREGROUND_NAVIGATION_MESSAGE,
                )
            except RuntimeError as exc:
                raise self.EXIT_ERROR(str(exc)) from exc
        else:
            self.task.send_key_down(key)
            mark_held(self.task, "key", key)
        self._down_keys.add(key)

    def _release_key(self, key):
        try:
            if uses_foreground_navigation(self.task):
                release_navigation_key(key, owner=self.task)
            else:
                self.task.send_key_up(key)
        finally:
            mark_released(self.task, "key", key)

    def release_held(self):
        for key in list(self._down_buttons):
            try:
                self.task.mouse_up(key=key)
            finally:
                self._down_buttons.discard(key)
                mark_released(self.task, "mouse", key)
        self.release_keys()

    def mouse_down(self, key="left"):
        self._input_guard()
        self.task.mouse_down(key=key)
        self._down_buttons.add(key)
        mark_held(self.task, "mouse", key)

    def mouse_up(self, key="left"):
        try:
            self.task.mouse_up(key=key)
        finally:
            self._down_buttons.discard(key)
            mark_released(self.task, "mouse", key)

    @contextmanager
    def mouse_held(self, key, guard):
        guard()
        self.mouse_down(key)
        try:
            yield
        finally:
            try:
                self.mouse_up(key)
            except Exception:
                pass

    def click_mouse(self, key, guard, seconds=CLICK_HOLD_SECONDS):
        """Short guarded button press for quick-time actions (not a UI click)."""
        guard()
        self.task.mouse_down(key=key)
        try:
            self.sleep(seconds)
        finally:
            self.mouse_up(key)
        guard()

    def hold_keys(self, keys, seconds, guard, release_when=None, while_held=None):
        """Hold whitelisted keys for at most ``seconds``, always releasing.

        ``while_held`` runs while the keys are still down; returning a truthy
        value releases the keys at once (used for steering and red-ring watch).
        """
        keys = tuple(keys)
        for key in keys:
            if key not in KEY_WHITELIST:
                raise self.EXIT_ERROR(f"不允许的长按按键：{key}")
        if seconds <= 0:
            return
        guard()
        started = self.now()
        pressed = []
        try:
            for key in keys:
                guard()
                self._press_key(key)
                pressed.append(key)
            while self.now() - started < float(seconds):
                guard()
                if callable(release_when) and release_when():
                    break
                if callable(while_held) and while_held():
                    break
                self.sleep(min(0.02, max(0.0, float(seconds) - (self.now() - started))))
        finally:
            for key in reversed(pressed):
                if key not in self._down_keys:
                    continue
                try:
                    self._release_key(key)
                finally:
                    self._down_keys.discard(key)

    def activity_keys(self, keys, seconds, guard, release_when=None, while_held=None):
        """Adapter used by ``marker_walk`` (same whitelist as activity moves)."""
        keys = tuple(keys)
        if keys == ("w",):
            seconds = min(float(seconds), 6.0)
        elif keys in (("a",), ("d",)):
            seconds = 0.12
        elif keys == ("s",):
            seconds = min(float(seconds), 1.2)
        else:
            raise HuntExit(f"不支持的行走按键组合：{keys}")
        self.hold_keys(
            keys, seconds, guard, release_when=release_when, while_held=while_held,
        )

    def _turn_once(self, units, guard):
        units = int(units)
        if units == 0:
            return
        direction = "right" if units > 0 else "left"
        try:
            turn_view(
                self.task, self, guard, direction,
                feature="自动刷狼人", step=units,
            )
        except HuntExit:
            raise
        except RuntimeError as exc:
            # Shared wrapper refusals (focus loss, occlusion, cursor out of
            # bounds, invalid window) stop the hunt with their reason.
            raise HuntExit(str(exc)) from exc

    def steer_turn(self, units, guard):
        """One short real-mouse camera step while a movement key stays held."""
        units = int(units)
        if units == 0:
            return
        guard()
        self._turn_once(units, guard)

    def calibrate_turn(self, picture, guard):
        """Measure real camera response before aiming; returns False when it cannot be measured."""
        return turn_rate.ready(self, picture, guard, self.sleep)

    def view_turn(self, units, guard, observing=False):
        """Turn the camera by reference mouse units (right is positive).

        The transport, foreground/window check, cursor-occlusion check and
        guard re-checks are owned by the shared ``camera_control.turn_view``
        wrapper.  This method only splits a request into bounded chunks so a
        stop or user takeover can interrupt between them.
        """
        units = int(units)
        if units == 0:
            return
        guard()
        remaining = units
        step = TURN_CHUNK if units > 0 else -TURN_CHUNK
        while remaining != 0:
            chunk = step if abs(remaining) > TURN_CHUNK else remaining
            self._turn_once(chunk, guard)
            remaining -= chunk
            if abs(remaining) > 0:
                self.sleep(0.016)
                guard()

    def hotel_turn_step(self, step, guard):
        self.view_turn(int(step), guard)

    def hotel_steer(self, step, guard):
        self.view_turn(int(step), guard)

    def drag(self, x1, y1, x2, y2, guard, duration=0.6, settle_time=0.2):
        """Swipe the map with the framework's foreground pointer gesture.

        A hand-rolled press/move/release sequence leaves CursorSyncBackground
        holding the real cursor at the screen centre while its moves only post
        window messages, so the map appears not to move.  ``swipe_relative`` is
        the framework's single gesture implementation and reliably releases
        the button in ``perform_drag`` even when the gesture raises.
        """
        guard()
        sx, sy = map_reference_point(
            float(x1), float(y1), (REFERENCE_WIDTH, REFERENCE_HEIGHT), self._frame_geometry,
        )
        ex, ey = map_reference_point(
            float(x2), float(y2), (REFERENCE_WIDTH, REFERENCE_HEIGHT), self._frame_geometry,
        )
        # Re-check immediately before the press; the task can stop while the
        # start point is being moved into place.
        if uses_foreground_navigation(self.task):
            ensure_navigation_foreground(self.task, "未能将游戏切回前台，地图未滑动。")
        guard()
        self.task.swipe_relative(
            sx, sy, ex, ey, duration=float(duration), settle_time=float(settle_time),
        )
        guard()
        self.sleep(CLICK_AFTER_SLEEP)

    def lock_target(self):
        self.check_input()
        interaction = getattr(getattr(self.task, "executor", None), "interaction", None)
        send_lock_click(
            "middle",
            interaction=interaction,
            stopped=lambda: task_stopped(self.task),
        )


class StreetNavigator:
    """Walk the real pages to a chosen patrol spot with read-back checks."""

    MAX_STEPS = 14
    PAGE_CHANGE_SECONDS = 3.5
    SETTLE_SECONDS = 0.35
    MAP_TIMEOUT = 8.0
    TRAVEL_TIMEOUT = 12.0
    CLICK_ATTEMPTS = 3

    def __init__(self, session, vision, actions, *, poll_seconds=0.1, clock=None):
        self.session = session
        self.vision = vision
        self.actions = actions
        self.poll_seconds = float(poll_seconds)
        self.clock = clock or session.now

    # -- primitives -----------------------------------------------------
    def _sleep(self, seconds=None):
        self.session.sleep(self.poll_seconds if seconds is None else seconds)

    def _guard(self):
        self.session.check_input()

    def _wait(self, predicate, timeout, message):
        deadline = self.clock() + float(timeout)
        last = None
        while self.clock() <= deadline:
            self._guard()
            frame = self.session.screen()
            last = predicate(frame)
            if last:
                return last
            self._sleep()
        raise HuntExit(message)

    def page(self):
        self._guard()
        return self.vision.page(self.session.screen())

    def home(self):
        """Return to the open world; unknown pages receive no input."""
        deadline = self.clock() + self.MAP_TIMEOUT
        while self.clock() <= deadline:
            self._guard()
            here = self.vision.page(self.session.screen())
            if here == PAGE_WORLD:
                return
            if here in (street_ui.MENU, street_ui.CITY, street_ui.AFFAIRS, street_ui.MAP):
                self.session.press(self.actions.back)
                self._sleep(self.SETTLE_SECONDS)
                continue
            # Unknown page: no input, just wait for a recognised page.
            self._sleep()
        raise HuntExit("未能确认回到大世界，未继续发送输入，自动刷狼人已停止。")

    def _toward_map_once(self, frame, here, points):
        """One recognised step toward the map page."""
        if here == PAGE_WORLD:
            self.session.press(self.actions.back)
            return
        if here in (street_ui.MENU, street_ui.CITY, street_ui.AFFAIRS):
            point = self.vision.onward(frame, here)
            if point is None:
                return
            if here == street_ui.MENU:
                points["menu_to_city"] = point
            self.session.click(point[0], point[1])
            return

    def ensure_balance(self):
        """Open 城中动向 through the menu and read the idle-stamina balance."""
        deadline = self.clock() + self.MAP_TIMEOUT * 1.5
        actions = self.actions
        while self.clock() <= deadline:
            self._guard()
            frame = self.session.screen()
            here = self.vision.page(frame)
            if here == street_ui.CITY:
                value = self.vision.balance(frame)
                if isinstance(value, int) and 0 <= value <= 300:
                    return value
                raise HuntExit("未能从城中动向页读到空闲行程，未开始领奖也不会发送任何领奖点击。")
            if here == PAGE_WORLD:
                self.session.press(actions.back)
            elif here == street_ui.MENU:
                point = self.vision.onward(frame, street_ui.MENU)
                if point is not None:
                    self.session.click(point[0], point[1])
            elif here in (street_ui.AFFAIRS, street_ui.MAP):
                self.session.press(actions.back)
            self._sleep(self.SETTLE_SECONDS)
        raise HuntExit("未能打开城中动向页读取空闲行程，未开始任务。")

    def open_map(self, read_balance=False):
        """Open the dangerous-person map and return the patrol spot shown there."""
        balance = None
        deadline = self.clock() + self.MAP_TIMEOUT * 2.0
        while self.clock() <= deadline:
            self._guard()
            frame = self.session.screen()
            here = self.vision.page(frame)
            if here == street_ui.MAP:
                spot = self.vision.spot(frame)
                if spot is not None:
                    if read_balance and balance is None:
                        balance = self._balance_before_map()
                    return spot, balance
                self._sleep()
                continue
            if here == street_ui.CITY and read_balance and balance is None:
                balance = self.vision.balance(frame)
                if not (isinstance(balance, int) and 0 <= balance <= 300):
                    raise HuntExit("未能从城中动向页读到空闲行程，未开始领奖也不会发送任何领奖点击。")
            if here == PAGE_UNKNOWN or here is None:
                self._sleep()
                continue
            self._toward_map_once(frame, here, {})
            self._sleep(self.SETTLE_SECONDS)
        raise HuntExit("未能打开高危人员地图并识别当前巡逻点，未继续发送输入。")

    def _balance_before_map(self):
        """Read the balance via the city page if the route skipped it."""
        self.home()
        deadline = self.clock() + self.MAP_TIMEOUT * 1.5
        while self.clock() <= deadline:
            self._guard()
            frame = self.session.screen()
            here = self.vision.page(frame)
            if here == street_ui.CITY:
                value = self.vision.balance(frame)
                if isinstance(value, int) and 0 <= value <= 300:
                    return value
                raise HuntExit("未能从城中动向页读到空闲行程，未开始领奖也不会发送任何领奖点击。")
            if here == PAGE_WORLD:
                self.session.press(self.actions.back)
            elif here == street_ui.MENU:
                point = self.vision.onward(frame, street_ui.MENU)
                if point is not None:
                    self.session.click(point[0], point[1])
            elif here in (street_ui.AFFAIRS, street_ui.MAP):
                self.session.press(self.actions.back)
            self._sleep(self.SETTLE_SECONDS)
        raise HuntExit("未能打开城中动向页读取空闲行程，未开始任务。")

    def select(self, here, goal):
        """Drag the map and click ``goal``'s patrol icon, reading the panel back."""
        if here == goal:
            return here
        right, down = street_ui.offset(here, goal)
        shown = here
        x, y = street_ui.CENTRE
        self._panel_ready(shown)
        for _ in range(self.MAX_STEPS):
            # The panel is open before the first drag and closes once the map
            # moves, which widens the area that can be clicked on the right.
            if (right, down) == (0, 0) or street_ui.clear(x + right, y + down, bool(shown)):
                break
            dx, dy = street_ui.DRAG
            step_right = max(-dx, min(dx, right))
            step_down = max(-dy, min(dy, down))
            if step_right == 0 and step_down == 0:
                raise HuntExit(f"前往巡逻点「{goal}」需要超出地图可拖动范围，未继续拖动。")
            # A positive offset means the icon lies right/below the centre, so
            # the finger travels the opposite way to pull it toward the centre.
            self._drag(step_right, step_down)
            right -= step_right
            down -= step_down
            shown = None
            self._panel_ready(shown)
        else:
            raise HuntExit(f"多次拖动地图后仍未到达巡逻点「{goal}」，未再点击。")
        if (right, down) == (0, 0):
            return here
        if not street_ui.clear(x + right, y + down, bool(shown)):
            raise HuntExit(f"巡逻点「{goal}」的图标不在可点击区域内，未点击。")
        return self._click_spot((x + right, y + down), shown, goal)

    def _drag(self, right, down):
        """Drag the map to pull an icon offset right/down by ``right``/``down`` toward the centre."""
        gx, gy = street_ui.GRIP
        start = (gx + right // 2, gy + down // 2)
        end = (gx + (-right) // 2, gy + (-down) // 2)
        self.session.drag(start[0], start[1], end[0], end[1], self._guard)

    def _panel_ready(self, shown):
        self._wait(
            lambda frame: self.vision.ready(frame, shown),
            self.MAP_TIMEOUT,
            "高危人员地图被弹窗遮挡或未确认当前巡逻点说明，未拖动也未点击。",
        )
        return True

    def _click_spot(self, target, shown, goal):
        """Click the target icon, retry swallowed clicks, stop on wrong spot."""
        for _ in range(self.CLICK_ATTEMPTS):
            state = self._wait(
                lambda frame: (
                    goal
                    if (
                        self.vision.page(frame) == street_ui.MAP
                        and self.vision.spot(frame) == goal
                    )
                    else self.vision.ready(frame, shown)
                ),
                self.MAP_TIMEOUT,
                "高危人员地图未确认，未点击巡逻点。",
            )
            if state == goal:
                # The icon was already selected (possibly the panel finished
                # opening just after the read-back window).  Do not click it
                # again while the panel is open.
                return goal
            self.session.click(target[0], target[1])
            result = self._observe_spot_change(shown)
            if result == goal:
                return goal
            if result is None or result == shown:
                # click swallowed; re-read and try again
                continue
            raise HuntExit(
                f"地图点选得到的是「{result}」而不是「{goal}」，未再次点击，已停止。"
            )
        raise HuntExit(f"地图点击未能选中巡逻点「{goal}」，已停止且未继续点击。")

    def _observe_spot_change(self, previous):
        deadline = self.clock() + self.PAGE_CHANGE_SECONDS * 0.6
        last = previous
        while self.clock() <= deadline:
            self._guard()
            frame = self.session.screen()
            if self.vision.page(frame) == street_ui.MAP:
                spot = self.vision.spot(frame)
                if spot is not None:
                    if spot != previous:
                        return spot
                    last = spot
            self._sleep(0.12)
        return last

    def depart(self, goal, frame=None):
        """Click travel, confirm the whitelisted travel dialog and wait for the world."""
        deadline = self.clock() + self.TRAVEL_TIMEOUT
        travel_clicks = confirm_clicks = 0
        seen_prompt = seen_confirmation = None
        while self.clock() <= deadline:
            self._guard()
            current = self.session.screen()
            here = self.vision.page(current)
            if here == PAGE_WORLD:
                return
            # The dialog dims and covers the map panel, so page() may be None.
            # Its complete prompt and two real buttons are the confirmation.
            dialog = self.vision.travel_dialog(current)
            if dialog is not None:
                prompt, confirmation = dialog
                if confirmation is None and prompt == seen_prompt:
                    # The confirm click was not acknowledged and OCR lost the
                    # button text, but the same full prompt and Cancel are
                    # still on screen: retry the button measured earlier.
                    confirmation = seen_confirmation
                elif confirmation is not None:
                    seen_prompt, seen_confirmation = prompt, confirmation
            else:
                confirmation = None
            if confirmation is not None:
                if confirm_clicks >= self.CLICK_ATTEMPTS:
                    break
                self.session.click(confirmation[0], confirmation[1])
                confirm_clicks += 1
                self._sleep(self.SETTLE_SECONDS)
                continue
            if here == street_ui.MAP and self.vision.spot(current) == goal:
                point = self._travel_point(current)
                if point is not None:
                    if travel_clicks >= self.CLICK_ATTEMPTS:
                        break
                    self.session.click(point[0], point[1])
                    travel_clicks += 1
                    self._sleep(self.SETTLE_SECONDS)
                    continue
            self._sleep()
        raise HuntExit(f"选择巡逻点「{goal}」后未能确认抵达目的地，未继续发送输入。")

    def _travel_point(self, frame):
        words = self.vision.words(frame, TRAVEL_AREA)
        points = [point for text, point in words if any(label in text for label in TRAVEL_LABELS)]
        return points[0] if len(points) == 1 else None


__all__ = [
    "StreetSession",
    "StreetNavigator",
    "STOPPED_MESSAGE",
    "NOT_FOREGROUND_MESSAGE",
    "UNKNOWN_PAGE_MESSAGE",
    "TRAVEL_LABELS",
    "TRAVEL_AREA",
]
