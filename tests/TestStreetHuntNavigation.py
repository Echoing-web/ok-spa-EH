"""Navigation and foreground-session tests for the real N1 port.

The session is exercised with a fake foreground task (no real keyboard or
mouse), the navigator with scripted screen tokens and a fake vision adapter.
"""
from __future__ import annotations

import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from src.click_timing import CLICK_AFTER_SLEEP, CLICK_HOLD_SECONDS, CLICK_HOVER_SECONDS
from src.input_guard import GuardDecision
from src.runtime_clock import ActiveClock
from src.street_hunt import navigation as nav_module
from src.street_hunt import street_ui
from src.street_hunt.navigation import (
    StreetNavigator,
    StreetSession,
    TRAVEL_AREA,
    TRAVEL_LABELS,
)
from src.street_hunt.model import HuntExit
from src.street_hunt.street_ui import SPOTS
from src.street_hunt.vision import StreetVision


class SessionClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class FakeForegroundTask:
    """Stand-in for a running ok-script BaseTask (no real input)."""

    def __init__(self, frame=None):
        self.clock = SessionClock()
        self.enabled = True
        self.paused = False
        self.foreground = True
        self.frame = frame
        self.exit_requested = False
        self.interaction = object()
        self.executor = SimpleNamespace(
            paused=False,
            interaction=self.interaction,
            _automation_clock=ActiveClock(lambda: self.clock.now),
        )
        self.events = []
        self.guard_decision = None
        self.on_sleep = None
        self.hwnd = SimpleNamespace(hwnd=0x200)

    def exit_is_set(self):
        return self.exit_requested

    def _is_foreground(self):
        return self.foreground and not self.paused and not self.executor.paused

    def _input_guard_check(self):
        self.events.append(("guard",))
        return self.guard_decision or GuardDecision.allow()

    def sleep(self, seconds):
        seconds = float(seconds)
        self.events.append(("sleep", round(seconds, 4)))
        self.clock.now += seconds
        if callable(self.on_sleep):
            self.on_sleep(seconds)

    def next_frame(self):
        return self.frame

    def move_relative(self, rx, ry):
        self.events.append(("move", round(float(rx), 4), round(float(ry), 4)))

    def click_relative(self, rx, ry, *, down_time, after_sleep):
        self.events.append(("click", round(float(rx), 4), round(float(ry), 4),
                            down_time, after_sleep))

    def send_key(self, name, *, down_time, after_sleep):
        self.events.append(("key", name, down_time, after_sleep))

    def send_key_down(self, name):
        self.events.append(("key_down", name))

    def send_key_up(self, name):
        self.events.append(("key_up", name))

    def mouse_down(self, x=-1, y=-1, name=None, key="left"):
        if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
            raise TypeError("mouse_down x/y must be numeric")
        self.events.append(("mouse_down", key))

    def mouse_up(self, name=None, key="left"):
        self.events.append(("mouse_up", key))

    def swipe_relative(self, from_x, from_y, to_x, to_y, duration=0.5, settle_time=0):
        self.events.append((
            "swipe", round(float(from_x), 4), round(float(from_y), 4),
            round(float(to_x), 4), round(float(to_y), 4),
            float(duration), float(settle_time),
        ))


def make_frame(width=1920, height=1080):
    return np.zeros((height, width, 3), dtype=np.uint8)


SCREEN = (100, 50)
GAME_HWND = 0x200
OTHER_HWND = 0x999


def new_fake_desktop(*, occluded=False):
    """Desktop state for the shared camera wrapper's fake win32 modules."""
    return {"cursor": (1000, 500), "moves": [], "occluded": occluded}


def make_fake_win32(state):
    """Fake win32 modules so the shared wrapper runs without real input."""

    class Win32api:
        @staticmethod
        def SetCursorPos(point):
            state["cursor"] = (int(point[0]), int(point[1]))

        @staticmethod
        def mouse_event(flag, dx, dy, data, extra):
            state["moves"].append((flag, dx, dy))
            x, y = state["cursor"]
            state["cursor"] = (x + dx, y + dy)

    class Win32gui:
        @staticmethod
        def GetClientRect(hwnd):
            return 0, 0, 1920, 1080

        @staticmethod
        def GetCursorPos():
            return state["cursor"]

        @staticmethod
        def ScreenToClient(hwnd, point):
            return point[0] - SCREEN[0], point[1] - SCREEN[1]

        @staticmethod
        def ClientToScreen(hwnd, point):
            return point[0] + SCREEN[0], point[1] + SCREEN[1]

        @staticmethod
        def WindowFromPoint(point):
            if state["occluded"]:
                return OTHER_HWND
            x, y = point
            if SCREEN[0] <= x < SCREEN[0] + 1920 and SCREEN[1] <= y < SCREEN[1] + 1080:
                return GAME_HWND
            return OTHER_HWND

    return {
        "win32api": Win32api,
        "win32gui": Win32gui,
        "win32con": SimpleNamespace(MOUSEEVENTF_MOVE=1),
    }


class TestStreetSession(unittest.TestCase):
    def setUp(self):
        self.task = FakeForegroundTask(make_frame())
        self.session = StreetSession(self.task)
        self.frame = self.session.screen()
        self.task.events.clear()

    def test_click_uses_standard_hover_recheck_hold_settle_sequence(self):
        self.session.click(1000, 700)
        names = [e[0] for e in self.task.events]
        self.assertEqual(names, ["move", "sleep", "guard", "click", "guard"])
        self.assertEqual(self.task.events[1][1], CLICK_HOVER_SECONDS)
        click = self.task.events[3]
        self.assertEqual(click[3], CLICK_HOLD_SECONDS)
        self.assertEqual(click[4], CLICK_AFTER_SLEEP)
        self.assertAlmostEqual(click[1], 1000 / 1920, places=3)
        self.assertAlmostEqual(click[2], 700 / 1080, places=3)

    def test_not_foreground_fails_before_any_input(self):
        self.task.foreground = False
        with self.assertRaises(HuntExit) as ctx:
            self.session.click(1000, 700)
        self.assertEqual(str(ctx.exception), nav_module.NOT_FOREGROUND_MESSAGE)
        self.assertEqual(self.task.events, [])

    def test_stopped_task_fails_before_any_input(self):
        self.task.exit_requested = True
        with self.assertRaises(HuntExit):
            self.session.press("esc")
        self.assertEqual([e for e in self.task.events if e[0] in ("key", "key_down", "click")], [])

    def test_user_occupation_denies_click_and_press(self):
        self.task.guard_decision = GuardDecision.deny("user", "用户正在操作")
        with self.assertRaises(HuntExit) as ctx:
            self.session.click(1000, 700)
        self.assertIn("用户正在操作", str(ctx.exception))
        self.assertNotIn("click", [e[0] for e in self.task.events])
        with self.assertRaises(HuntExit):
            self.session.press("esc")
        self.assertNotIn("key", [e[0] for e in self.task.events])

    def test_user_occupation_after_hover_aborts_press(self):
        # The pointer moves and hovers first; the recheck after the hover pause
        # sees the user taking over and must not press.
        self.task._input_guard_check = lambda: GuardDecision.deny("user", "用户占用")
        with self.assertRaises(HuntExit):
            self.session.click(1000, 700)
        names = [e[0] for e in self.task.events]
        self.assertIn("move", names)
        self.assertIn("sleep", names)
        self.assertNotIn("click", names)

    def test_hold_keys_rejects_unknown_key(self):
        with self.assertRaises(HuntExit):
            self.session.hold_keys(("q",), 0.2, self.session.check_input)
        self.assertEqual(self.task.events, [])

    def test_hold_keys_always_releases_when_stop_arrives_mid_hold(self):
        calls = {"n": 0}

        def decide():
            calls["n"] += 1
            if calls["n"] >= 3:
                return GuardDecision.deny("stopped", "任务已停止")
            return GuardDecision.allow()

        self.task._input_guard_check = decide
        with self.assertRaises(HuntExit):
            self.session.hold_keys(("w",), 2.0, self.session.check_input)
        names = [e[0] for e in self.task.events]
        self.assertEqual(names.count("key_down"), 1)
        self.assertEqual(names.count("key_up"), 1)
        self.assertLess(names.index("key_down"), names.index("key_up"))

    def test_cursor_sync_hold_uses_real_foreground_navigation_keys(self):
        with patch.object(nav_module, "uses_foreground_navigation", return_value=True), \
                patch.object(nav_module, "press_navigation_key") as press, \
                patch.object(nav_module, "release_navigation_key") as release:
            self.session.hold_keys(("w",), 0.06, self.session.check_input)
        press.assert_called_once_with(
            self.task, "w", nav_module.FOREGROUND_NAVIGATION_MESSAGE,
        )
        release.assert_called_once_with("w", owner=self.task)
        names = [e[0] for e in self.task.events]
        self.assertNotIn("key_down", names)
        self.assertNotIn("key_up", names)

    def test_cursor_sync_navigation_failure_stops_before_input(self):
        with patch.object(nav_module, "uses_foreground_navigation", return_value=True), \
                patch.object(
                    nav_module, "press_navigation_key",
                    side_effect=RuntimeError(nav_module.FOREGROUND_NAVIGATION_MESSAGE),
                ), patch.object(nav_module, "release_navigation_key") as release:
            with self.assertRaises(HuntExit) as ctx:
                self.session.hold_keys(("w",), 0.2, self.session.check_input)
        self.assertEqual(str(ctx.exception), nav_module.FOREGROUND_NAVIGATION_MESSAGE)
        release.assert_not_called()
        self.assertEqual([e for e in self.task.events if e[0] in ("key_down", "key_up")], [])

    def test_foreground_recovery_releases_real_navigation_keys(self):
        self.session._down_keys.add("w")
        self.task.foreground = False
        with self.assertRaises(HuntExit):
            self.session._ensure_running()
        self.task.foreground = True
        with patch.object(nav_module, "uses_foreground_navigation", return_value=True), \
                patch.object(nav_module, "release_navigation_key") as release:
            self.session._ensure_running()
        release.assert_called_once_with("w", owner=self.task)
        self.assertEqual(self.session._down_keys, set())

    def test_activity_keys_clamps_walk_durations_and_rejects_combos(self):
        self.task.on_sleep = None
        self.session.activity_keys(("w",), 99.0, self.session.check_input)
        self.assertEqual(self.task.clock.now, 6.0)
        self.task.clock.now = 0.0
        self.task.events.clear()
        self.session.activity_keys(("a",), 5.0, self.session.check_input)
        self.assertAlmostEqual(self.task.clock.now, 0.12, places=3)
        self.task.clock.now = 0.0
        self.task.events.clear()
        self.session.activity_keys(("s",), 5.0, self.session.check_input)
        self.assertAlmostEqual(self.task.clock.now, 1.2, places=3)
        self.task.events.clear()
        with self.assertRaises(HuntExit):
            self.session.activity_keys(("w", "a"), 1.0, self.session.check_input)
        self.assertEqual(self.task.events, [])

    def test_hold_keys_runs_while_held_until_it_asks_to_stop_and_releases(self):
        seen = []

        def steer_and_watch():
            seen.append((self.task.clock.now, "w" in self.session._down_keys))
            return len(seen) >= 3

        self.session.hold_keys(
            ("w",), 2.0, self.session.check_input, while_held=steer_and_watch,
        )
        self.assertEqual(len(seen), 3)
        self.assertTrue(all(down for _, down in seen))
        self.assertLess(self.task.clock.now, 1.0)
        names = [event[0] for event in self.task.events]
        self.assertLess(names.index("key_down"), names.index("key_up"))
        self.assertEqual(self.session._down_keys, set())

    def test_steer_turn_uses_one_short_shared_wrapper_step(self):
        calls = []

        def fake_turn(task, session, guard, direction, *, feature, step):
            calls.append((task, session, guard, direction, feature, step))

        with patch.object(nav_module, "turn_view", side_effect=fake_turn):
            self.session.steer_turn(484, self.session.check_input)
        self.assertEqual(len(calls), 1)
        task, session, guard, direction, feature, step = calls[0]
        self.assertIs(task, self.task)
        self.assertIs(session, self.session)
        self.assertEqual(guard, self.session.check_input)
        self.assertEqual((direction, feature, step), ("right", "自动刷狼人", 484))

    def test_view_turn_splits_into_bounded_shared_wrapper_chunks(self):
        calls = []
        guard = self.session.check_input

        def fake_turn(task, session, passed_guard, direction, *, feature, step):
            calls.append((task, session, passed_guard, direction, feature, step))

        with patch.object(nav_module, "turn_view", side_effect=fake_turn):
            self.session.view_turn(300, guard)
            self.session.view_turn(-130, guard)
            self.session.view_turn(0, guard)
        self.assertEqual(
            [(c[3], c[5]) for c in calls],
            [("right", 120), ("right", 120), ("right", 60), ("left", -120), ("left", -10)],
        )
        for task, session, passed_guard, direction, feature, step in calls:
            self.assertIs(task, self.task)
            self.assertIs(session, self.session)
            self.assertIs(passed_guard, guard)
            self.assertEqual(feature, "自动刷狼人")
            self.assertLessEqual(abs(step), nav_module.TURN_CHUNK)
            self.assertEqual(direction == "right", step > 0)
        # No direct device input happened in the fake task and no test-only
        # native hook is consulted anymore.
        names = [e[0] for e in self.task.events]
        self.assertNotIn("move", names)
        self.assertFalse(hasattr(self.session, "_mouse_move"))
        self.assertFalse(hasattr(self.task, "_street_fake_mouse"))

    def test_view_turn_converts_shared_wrapper_refusal_to_hunt_exit(self):
        def refuse(*args, **kwargs):
            raise RuntimeError("鼠标位置或目标被遮挡，未调整自动刷狼人视角")

        with patch.object(nav_module, "turn_view", side_effect=refuse):
            with self.assertRaises(HuntExit) as ctx:
                self.session.view_turn(120, self.session.check_input)
        self.assertIn("遮挡", str(ctx.exception))
        self.assertNotIn("mouse_down", [e[0] for e in self.task.events])

    def test_view_turn_uses_real_shared_wrapper_release_and_midturn_guards(self):
        state = new_fake_desktop()
        with patch.dict(sys.modules, make_fake_win32(state)):
            self.session.view_turn(300, self.session.check_input)
        self.assertEqual(state["moves"], [(1, 120, 0), (1, 120, 0), (1, 60, 0)])
        # Entry + shared wrapper entry/exit guards are all the session guard.
        self.assertGreaterEqual([e[0] for e in self.task.events].count("guard"), 5)

        state = new_fake_desktop()
        calls = {"n": 0}

        def guard():
            calls["n"] += 1
            if calls["n"] >= 4:
                raise HuntExit("用户正在操作，自动刷狼人已停止")

        with patch.dict(sys.modules, make_fake_win32(state)):
            with self.assertRaises(HuntExit):
                self.session.view_turn(300, guard)
        # The first chunk went through the shared wrapper; the guard before the
        # second chunk denied, so nothing more was moved.
        self.assertEqual(state["moves"], [(1, 120, 0)])

    def test_view_turn_stops_before_shared_wrapper_on_stop_or_user_occupation(self):
        with patch.object(nav_module, "turn_view") as shared:
            self.task.exit_requested = True
            with self.assertRaises(HuntExit):
                self.session.view_turn(120, self.session.check_input)
            self.task.exit_requested = False
            self.task.guard_decision = GuardDecision.deny("user", "用户正在操作")
            with self.assertRaises(HuntExit) as ctx:
                self.session.view_turn(120, self.session.check_input)
            self.assertIn("用户正在操作", str(ctx.exception))
        shared.assert_not_called()

    def test_view_turn_shared_wrapper_refuses_focus_loss_and_occlusion(self):
        state = new_fake_desktop()
        self.task.foreground = False
        with patch.dict(sys.modules, make_fake_win32(state)):
            with self.assertRaises(HuntExit) as ctx:
                self.session.view_turn(120, lambda: None)
        self.assertIn("失去焦点", str(ctx.exception))
        self.assertEqual(state["moves"], [])

        self.task.foreground = True
        state = new_fake_desktop(occluded=True)
        with patch.dict(sys.modules, make_fake_win32(state)):
            with self.assertRaises(HuntExit) as ctx:
                self.session.view_turn(120, self.session.check_input)
        self.assertIn("遮挡", str(ctx.exception))
        self.assertEqual(state["moves"], [])

    def test_source_guard_no_direct_device_mouse_turn_in_production(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        files = [*sorted((root / "src" / "street_hunt").glob("*.py")),
                 root / "src" / "tasks" / "AutoStreetHuntTask.py"]
        forbidden = (
            "win32api", "win32con", "win32gui", "mouse_event", "SendInput",
            "ctypes", "pynput", "pyautogui", "_street_fake_mouse",
        )
        for path in files:
            source = path.read_text(encoding="utf-8")
            for token in forbidden:
                self.assertNotIn(token, source, f"{path.name}: {token}")
        nav_source = (root / "src" / "street_hunt" / "navigation.py").read_text(encoding="utf-8")
        self.assertIn("from src.camera_control import turn_view", nav_source)
        self.assertNotIn("def _mouse_move", nav_source)

    def test_release_held_releases_mouse_and_keys(self):
        self.session.mouse_down("left")
        self.session.mouse_down("right")
        self.session._down_keys.add("w")
        self.session.release_held()
        names = [e[0] for e in self.task.events]
        self.assertEqual(names.count("mouse_up"), 2)
        self.assertIn(("key_up", "w"), self.task.events)
        self.assertEqual(self.session._down_buttons, set())
        self.assertEqual(self.session._down_keys, set())

    def test_foreground_recovery_releases_stale_held_keys(self):
        self.session._down_keys.add("a")
        self.task.foreground = False
        with self.assertRaises(HuntExit):
            self.session._ensure_running()
        self.task.foreground = True
        self.session._ensure_running()
        self.assertIn(("key_up", "a"), self.task.events)
        self.assertEqual(self.session._down_keys, set())

    def test_normal_guard_does_not_release_freshly_held_key(self):
        self.session._down_keys.add("w")
        self.session._ensure_running()
        self.assertNotIn(("key_up", "w"), self.task.events)
        self.assertEqual(self.session._down_keys, {"w"})

    def test_unusable_frame_geometry_stops_session(self):
        self.task.frame = np.zeros((300, 400, 3), dtype=np.uint8)
        with self.assertRaises(HuntExit):
            self.session.screen()

    def test_lock_target_uses_shared_click_and_refuses_when_stopped(self):
        self.task.exit_requested = True
        with self.assertRaises(HuntExit):
            self.session.lock_target()
        self.task.exit_requested = False
        with patch.object(nav_module, "send_lock_click") as send:
            self.session.lock_target()
        send.assert_called_once()
        args, kwargs = send.call_args
        self.assertEqual(args[0], "middle")
        self.assertIs(kwargs["interaction"], self.task.interaction)
        self.assertTrue(callable(kwargs["stopped"]))

    def test_drag_uses_framework_swipe_then_rechecks_guard(self):
        calls = {"n": 0}

        def decide():
            calls["n"] += 1
            if calls["n"] >= 3:
                return GuardDecision.deny("stopped", "任务已停止")
            return GuardDecision.allow()

        self.task._input_guard_check = decide
        with self.assertRaises(HuntExit):
            self.session.drag(500, 400, 600, 500, self.session.check_input)
        events = [e for e in self.task.events if e[0] == "swipe"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0][5:], (0.6, 0.2))
        names = [e[0] for e in self.task.events]
        self.assertNotIn("mouse_down", names)
        self.assertNotIn("mouse_up", names)
        self.assertEqual(self.session._down_buttons, set())

    def test_drag_sends_no_input_when_guard_denies_before_swipe(self):
        self.task._input_guard_check = lambda: GuardDecision.deny("stopped", "任务已停止")
        with self.assertRaises(HuntExit):
            self.session.drag(500, 400, 600, 500, self.session.check_input)
        self.assertNotIn("swipe", [e[0] for e in self.task.events])

    def test_drag_activates_game_before_cursor_sync_swipe(self):
        with patch.object(nav_module, "uses_foreground_navigation", return_value=True), \
                patch.object(nav_module, "ensure_navigation_foreground") as activate:
            self.session.drag(500, 400, 600, 500, self.session.check_input)
        activate.assert_called_once_with(self.task, "未能将游戏切回前台，地图未滑动。")
        self.assertIn("swipe", [event[0] for event in self.task.events])


# ---------------------------------------------------------------- navigator

def _make_vision():
    vision = SimpleNamespace()

    def page(token):
        if token.startswith("world"):
            return "world"
        if token == "menu":
            return street_ui.MENU
        if token.startswith("city"):
            return street_ui.CITY
        if token == "affairs":
            return street_ui.AFFAIRS
        if token.startswith("map"):
            return street_ui.MAP
        return None

    def spot(token):
        if not token.startswith("map"):
            return None
        parts = token.split(":")
        if len(parts) < 2 or not parts[1].isdigit():
            return None
        return SPOTS[int(parts[1]) - 1]

    def ready(token, shown):
        if "locked" in token:
            return False
        if shown is None:
            return token.startswith("map") and "closed" in token
        return spot(token) is shown

    def onward(token, here):
        return (321, 654) if here == street_ui.MENU and token == "menu" else None

    def balance(token, area=None):
        parts = token.split(":")
        if parts[0] != "city" or len(parts) < 2:
            return None
        return int(parts[1]) if parts[1].isdigit() else None

    def travel_dialog(token):
        prompt = street_ui.TRAVEL_CONFIRM_PROMPTS[1]
        if token == "map:5:confirm":
            return prompt, (1132, 641)
        if token == "map:5:confirm-text-lost":
            return prompt, None
        return None

    def words(token, area):
        if area == TRAVEL_AREA and "twotravel" in token:
            return [("快速移动", (1500, 900)), ("前往", (1560, 930))]
        if area == TRAVEL_AREA and "travel" in token:
            return [("快速移动", (1500, 900))]
        return []

    vision.page = page
    vision.spot = spot
    vision.ready = ready
    vision.onward = onward
    vision.balance = balance
    vision.words = words
    vision.travel_dialog = travel_dialog
    return vision


class FakeNavigatorSession:
    def __init__(self, frames, stop_after=None):
        self.frames = list(frames)
        self.index = 0
        self.clock = 0.0
        self.events = []
        self.checks = 0
        self.stop_after = stop_after

    def now(self):
        return self.clock

    def sleep(self, seconds):
        self.clock += float(seconds)
        self.events.append(("sleep", round(float(seconds), 3)))

    def check_input(self):
        self.checks += 1
        if self.stop_after is not None and self.checks > self.stop_after:
            raise HuntExit("任务已停止")

    def screen(self):
        if not self.frames:
            return "unknown"
        if self.index < len(self.frames) - 1:
            token = self.frames[self.index]
            self.index += 1
            return token
        return self.frames[-1]

    def press(self, name):
        self.events.append(("press", name))

    def click(self, x, y):
        self.events.append(("click", x, y))

    def drag(self, x1, y1, x2, y2, guard):
        guard()
        self.events.append(("drag", x1, y1, x2, y2))


ACTIONS = SimpleNamespace(back="esc")


class TestStreetNavigator(unittest.TestCase):
    def _nav(self, frames, **kwargs):
        session = FakeNavigatorSession(frames, **kwargs)
        navigator = StreetNavigator(session, _make_vision(), ACTIONS, poll_seconds=0.1)
        return navigator, session

    def test_home_presses_back_from_menu_and_city_until_world(self):
        nav, session = self._nav(["menu", "city:50", "world"])
        nav.home()
        presses = [e for e in session.events if e[0] == "press"]
        self.assertEqual(presses, [("press", "esc"), ("press", "esc")])
        clicks = [e for e in session.events if e[0] == "click"]
        self.assertEqual(clicks, [])

    def test_home_from_world_does_nothing(self):
        nav, session = self._nav(["world"])
        nav.home()
        self.assertEqual(session.events, [])

    def test_home_on_unknown_frames_sends_no_input(self):
        nav, session = self._nav(["unknown"])
        with self.assertRaises(HuntExit):
            nav.home()
        kinds = {e[0] for e in session.events}
        self.assertEqual(kinds, {"sleep"})

    def test_home_stops_on_user_denial_without_input(self):
        nav, session = self._nav(["menu"], stop_after=0)
        with self.assertRaises(HuntExit):
            nav.home()
        self.assertFalse([e for e in session.events if e[0] != "sleep"])

    def test_ensure_balance_reads_city_value(self):
        nav, session = self._nav(["world", "menu", "city:50"])
        self.assertEqual(nav.ensure_balance(), 50)
        self.assertIn(("press", "esc"), session.events)
        self.assertIn(("click", 321, 654), session.events)

    def test_ensure_balance_invalid_value_raises(self):
        nav, session = self._nav(["city:bad"])
        with self.assertRaises(HuntExit) as ctx:
            nav.ensure_balance()
        self.assertIn("城中动向", str(ctx.exception))
        self.assertFalse([e for e in session.events if e[0] in ("click", "press")])

    def test_open_map_returns_spot_and_balance(self):
        nav, session = self._nav(["menu", "city:50", "map:5"])
        spot, balance = nav.open_map(read_balance=True)
        self.assertIs(spot, SPOTS[4])
        self.assertEqual(balance, 50)
        self.assertIn(("click", 321, 654), session.events)

    def test_open_map_unknown_waits_without_input_until_timeout(self):
        nav, session = self._nav(["unknown"])
        with self.assertRaises(HuntExit):
            nav.open_map()
        self.assertEqual({e[0] for e in session.events}, {"sleep"})

    def test_select_same_spot_returns_without_input(self):
        nav, session = self._nav(["map:1"])
        nav.select(SPOTS[0], SPOTS[0])
        self.assertEqual(session.events, [])

    def test_select_clicks_goal_after_readback(self):
        nav, session = self._nav(["map:1", "map:1", "map:5"])
        with patch.object(street_ui, "offset", return_value=(50, -30)), \
                patch.object(street_ui, "clear", return_value=True):
            result = nav.select(SPOTS[0], SPOTS[4])
        self.assertIs(result, SPOTS[4])
        clicks = [e for e in session.events if e[0] == "click"]
        self.assertEqual(len(clicks), 1)
        cx, cy = street_ui.CENTRE
        self.assertEqual(clicks[0][1:], (cx + 50, cy - 30))

    def test_select_wrong_spot_after_click_stops_without_retry(self):
        nav, session = self._nav(["map:1", "map:1", "map:7"])
        with patch.object(street_ui, "offset", return_value=(50, 0)), \
                patch.object(street_ui, "clear", return_value=True):
            with self.assertRaises(HuntExit) as ctx:
                nav.select(SPOTS[0], SPOTS[4])
        self.assertIn("而不是", str(ctx.exception))
        clicks = [e for e in session.events if e[0] == "click"]
        self.assertEqual(len(clicks), 1)

    def test_select_retries_swallowed_clicks_up_to_limit(self):
        nav, session = self._nav(["map:1"])
        with patch.object(street_ui, "offset", return_value=(50, 0)), \
                patch.object(street_ui, "clear", return_value=True):
            with self.assertRaises(HuntExit):
                nav.select(SPOTS[0], SPOTS[4])
        clicks = [e for e in session.events if e[0] == "click"]
        self.assertEqual(len(clicks), StreetNavigator.CLICK_ATTEMPTS)

    def test_select_reads_goal_panel_after_transient_unknown_page(self):
        nav, session = self._nav(["map:1", "map:1", "unknown", "map:5"])
        with patch.object(street_ui, "offset", return_value=(50, 0)), \
                patch.object(street_ui, "clear", return_value=True):
            result = nav.select(SPOTS[0], SPOTS[4])
        self.assertIs(result, SPOTS[4])
        clicks = [e for e in session.events if e[0] == "click"]
        self.assertEqual(len(clicks), 1)

    def test_select_accepts_goal_panel_that_opens_on_retry(self):
        # The click succeeded, but the panel appeared after the read-back
        # window.  The retry must accept the already-selected goal, not wait
        # forever for the old closed-panel state.
        nav, session = self._nav(["map:1", "map:1"])
        initial_screen = session.screen
        calls = []

        def delayed_panel():
            calls.append(session.clock)
            if len(calls) <= 2:
                return initial_screen()
            return "map:5" if session.clock >= 2.2 else "map:closed"

        session.screen = delayed_panel
        with patch.object(street_ui, "offset", return_value=(50, 0)), \
                patch.object(street_ui, "clear", return_value=True):
            result = nav.select(SPOTS[0], SPOTS[4])
        self.assertIs(result, SPOTS[4])
        clicks = [e for e in session.events if e[0] == "click"]
        self.assertEqual(len(clicks), 1)

    def test_select_does_not_click_wrong_panel_after_transient_unknown_page(self):
        nav, session = self._nav(["map:1", "map:1", "unknown", "map:7"])
        with patch.object(street_ui, "offset", return_value=(50, 0)), \
                patch.object(street_ui, "clear", return_value=True):
            with self.assertRaises(HuntExit) as ctx:
                nav.select(SPOTS[0], SPOTS[4])
        self.assertIn("而不是", str(ctx.exception))
        clicks = [e for e in session.events if e[0] == "click"]
        self.assertEqual(len(clicks), 1)

    def test_select_drags_then_clicks(self):
        frames = ["map:1", "map:closed", "map:closed", "map:5"]
        nav, session = self._nav(frames)
        with patch.object(street_ui, "offset", return_value=(-200, 0)), \
                patch.object(street_ui, "DRAG", (100, 100)), \
                patch.object(street_ui, "clear", side_effect=[False, True, True]):
            result = nav.select(SPOTS[0], SPOTS[4])
        self.assertIs(result, SPOTS[4])
        gx, gy = street_ui.GRIP
        drags = [e for e in session.events if e[0] == "drag"]
        self.assertEqual(drags, [("drag", gx - 50, gy, gx + 50, gy)])
        clicks = [e for e in session.events if e[0] == "click"]
        cx, cy = street_ui.CENTRE
        self.assertEqual(clicks, [("click", cx - 100, cy)])

    def test_select_uses_real_map_offsets_for_drag_and_click(self):
        frames = ["map:1", "map:closed", "map:closed", "map:5"]
        nav, session = self._nav(frames)
        result = nav.select(SPOTS[0], SPOTS[4])
        self.assertIs(result, SPOTS[4])
        drags = [e for e in session.events if e[0] == "drag"]
        self.assertEqual(drags, [("drag", 120, 915, 1220, 215)])
        clicks = [e for e in session.events if e[0] == "click"]
        cx, cy = street_ui.CENTRE
        self.assertEqual(clicks, [("click", cx - 755, cy + 274)])

    def test_depart_clicks_unique_travel_button_and_waits_for_world(self):
        nav, session = self._nav(["map:5:travel", "world"])
        nav.depart(SPOTS[4])
        self.assertIn(("click", 1500, 900), session.events)

    def test_depart_confirms_observed_travel_dialog_then_waits_for_world(self):
        nav, session = self._nav(["map:5:travel", "map:5:confirm", "world"])
        nav.depart(SPOTS[4])
        clicks = [e for e in session.events if e[0] == "click"]
        self.assertEqual(clicks, [("click", 1500, 900), ("click", 1132, 641)])

    def test_depart_retries_unacknowledged_confirmation_a_bounded_number_of_times(self):
        nav, session = self._nav(["map:5:travel", "map:5:confirm"])
        with self.assertRaises(HuntExit) as ctx:
            nav.depart(SPOTS[4])
        self.assertIn("未能确认抵达目的地", str(ctx.exception))
        clicks = [e for e in session.events if e[0] == "click"]
        confirms = [e for e in clicks if e[1:] == (1132, 641)]
        self.assertEqual(len(confirms), StreetNavigator.CLICK_ATTEMPTS)

    def test_depart_retries_remembered_confirmation_when_button_text_drops(self):
        frames = ["map:5:travel", "map:5:confirm", "map:5:confirm-text-lost"]
        nav, session = self._nav(frames)
        with self.assertRaises(HuntExit) as ctx:
            nav.depart(SPOTS[4])
        self.assertIn("未能确认抵达目的地", str(ctx.exception))
        clicks = [e for e in session.events if e[0] == "click"]
        confirms = [e for e in clicks if e[1:] == (1132, 641)]
        self.assertEqual(len(confirms), StreetNavigator.CLICK_ATTEMPTS)

    def test_depart_stops_retrying_once_a_different_dialog_is_shown(self):
        frames = ["map:5:travel", "map:5:confirm", "map:5:unrecognized-dialog"]
        nav, session = self._nav(frames)
        with self.assertRaises(HuntExit):
            nav.depart(SPOTS[4])
        clicks = [e for e in session.events if e[0] == "click"]
        self.assertEqual(clicks, [("click", 1500, 900), ("click", 1132, 641)])

    def test_depart_stops_before_confirmation_when_user_denies_input(self):
        nav, session = self._nav(["map:5:travel", "map:5:confirm", "world"], stop_after=1)
        with self.assertRaises(HuntExit):
            nav.depart(SPOTS[4])
        clicks = [e for e in session.events if e[0] == "click"]
        self.assertEqual(clicks, [("click", 1500, 900)])

    def test_depart_returns_immediately_when_world_visible(self):
        nav, session = self._nav(["world"])
        nav.depart(SPOTS[4])
        self.assertEqual(session.events, [])

    def test_depart_without_travel_button_times_out_without_click(self):
        nav, session = self._nav(["map:5"])
        with self.assertRaises(HuntExit) as ctx:
            nav.depart(SPOTS[4])
        self.assertIn("未能确认抵达目的地", str(ctx.exception))
        self.assertFalse([e for e in session.events if e[0] in ("click", "press")])

    def test_depart_ignores_ambiguous_travel_buttons(self):
        nav, session = self._nav(["map:5:twotravel"])
        with self.assertRaises(HuntExit):
            nav.depart(SPOTS[4])
        clicks = [e for e in session.events if e[0] == "click"]
        self.assertEqual(clicks, [])

    def test_travel_labels_cover_both_upstream_buttons(self):
        self.assertEqual(TRAVEL_LABELS, ("快速移动", "前往"))

    def test_stop_during_navigation_sends_no_input(self):
        nav, session = self._nav(["menu", "city:50", "map:5"], stop_after=0)
        with self.assertRaises(HuntExit):
            nav.open_map()
        self.assertFalse([e for e in session.events if e[0] in ("click", "press", "drag")])


class TestStreetRealPageAndDialogRecognition(unittest.TestCase):
    """Responses measured from the real error captures; no full frame is committed."""

    def test_main_menu_is_recognised_from_its_actual_city_trends_label(self):
        seen = []

        def fake_read(frame, task, area, **options):
            seen.append(area)
            return [("城中动向", (457, 587))] if area == street_ui.WAY[street_ui.MENU][1] else []

        with patch.object(street_ui, "read", side_effect=fake_read):
            self.assertEqual(street_ui.page(make_frame(), object()), street_ui.MENU)
        self.assertIn(street_ui.WAY[street_ui.MENU][1], seen)

    def test_title_area_still_takes_priority_over_menu_probe(self):
        def fake_read(frame, task, area, **options):
            if area == street_ui.TITLE_AREA:
                return [("万能事务", (380, 60))]
            return [("城中动向", (457, 587))]

        with patch.object(street_ui, "read", side_effect=fake_read):
            self.assertEqual(street_ui.page(make_frame(), object()), street_ui.AFFAIRS)

    def test_confirm_requires_measured_prompt_two_real_buttons_and_unique_confirm(self):
        words = [("是否快速移动到距离最近的思维图钉处并追踪目标?", (958, 538)),
                 ("取消", (787, 641)), ("确认", (1132, 641))]
        for prompt in ("是否快速移动到距离最近的思维图钉处并追踪目标?",
                       "是否快速移动到距离最近的思维图钉处并追踪目标？",
                       "当前位置更接近目标点,是否确认使用快速移动？",
                       "当前位置更接近目标点,是否确认使用快速移动?"):
            with self.subTest(prompt=prompt), \
                    patch.object(street_ui, "read", return_value=[(prompt, (958, 538)), *words[1:]]):
                self.assertEqual(street_ui.travel_confirm(make_frame(), object()), (1132, 641))

    def test_travel_dialog_keeps_prompt_identity_when_confirm_label_is_missed(self):
        prompt = "当前位置更接近目标点,是否确认使用快速移动?"
        words = [(prompt, (958, 538)), ("取消", (787, 641))]
        with patch.object(street_ui, "read", return_value=words):
            self.assertEqual(street_ui.travel_dialog(make_frame(), object()), (prompt, None))
            self.assertIsNone(street_ui.travel_confirm(make_frame(), object()))
        with patch.object(street_ui, "read", return_value=words[:1]):
            self.assertIsNone(street_ui.travel_dialog(make_frame(), object()))

    def test_confirm_fails_closed_on_partial_or_ambiguous_dialog(self):
        base = [("是否快速移动到距离最近的思维图钉处并追踪目标?", (958, 538)),
                ("取消", (787, 641)), ("确认", (1132, 641))]
        cases = {
            "no prompt": base[1:],
            "different prompt": [("是否传送？", (958, 538)), *base[1:]],
            "closer prompt without question": [("当前位置更接近目标点，是否确认使用快速移动", (958, 538)), *base[1:]],
            "closer prompt truncated": [("当前位置更接近目标点", (958, 538)), *base[1:]],
            "no cancel": base[:1] + base[2:],
            "no confirm": base[:2],
            "two confirms": [*base, ("确认", (900, 641))],
            "unmeasured label": [*base[:2], ("确定", (1132, 641))],
            "empty": [],
        }
        for label, words in cases.items():
            with self.subTest(label=label), patch.object(street_ui, "read", return_value=words):
                self.assertIsNone(street_ui.travel_confirm(make_frame(), object()))


class TestStreetVisionFailClosed(unittest.TestCase):
    def test_unusable_frames_return_no_signals_without_raising(self):
        vision = StreetVision(None, task=None)
        for frame in (None, make_frame(640, 480), make_frame(1728, 1080), make_frame(2304, 1440)):
            self.assertIsNone(vision.reference(frame))
            self.assertIsNone(vision.page(frame))
            self.assertIsNone(vision.ring(frame))
            self.assertFalse(vision.alarmed(frame))
            self.assertFalse(vision.can_expose(frame))
            self.assertFalse(vision.targeted(frame))
            self.assertFalse(vision.fight_visible(frame))
            self.assertIsNone(vision.marker(frame))
            self.assertIsNone(vision.spot(frame))
            self.assertFalse(vision.ready(frame, SPOTS[0]))
            self.assertIsNone(vision.balance(frame))
            self.assertFalse(vision.loot(frame))
            self.assertIsNone(vision.offer(frame))
            self.assertIsNone(vision.give_up(frame))
            self.assertFalse(vision.receipt(frame, 20000))
            self.assertEqual(vision.words(frame, TRAVEL_AREA), [])

    def test_blank_16_9_frame_is_not_world_and_has_no_alarm(self):
        vision = StreetVision(None, task=None)
        frame = make_frame()
        self.assertIsNotNone(vision.reference(frame))
        self.assertFalse(vision.alarmed(frame))
        self.assertFalse(vision.can_expose(frame))
        self.assertIsNone(vision.ring(frame))
        self.assertIsNone(vision.marker(frame))


if __name__ == "__main__":
    unittest.main()
