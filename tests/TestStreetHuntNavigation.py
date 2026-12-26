"""Navigation and foreground-session tests for the N1 street hunt."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from src.click_timing import CLICK_AFTER_SLEEP, CLICK_HOLD_SECONDS
from src.input_guard import GuardDecision
from src.input_timing import KEY_HOLD_SECONDS
from src.street_hunt.calibration import load_calibration
from src.street_hunt.model import (
    HuntExit,
    Observation,
    PatrolPin,
    SCREEN_UNKNOWN,
    SCREEN_WORLD,
)
from src.street_hunt.navigation import StreetNavigator, StreetSession, _button_point


class FakeTask:
    """Foreground task double: records input events and fakes guard state."""

    def __init__(self, frame=None):
        self.enabled = True
        self.paused = False
        self.executor = SimpleNamespace(paused=False, current_task=None, interaction=object())
        self.foreground = True
        self._exit = False
        self.next_decision = None
        self.frame = frame
        self.frame_calls = 0
        self.events = []
        self.logs = []
        self.on_sleep = None
        self.mouse_up_error = None

    def exit_is_set(self):
        return self._exit

    def _is_foreground(self):
        return self.foreground and not self.paused and not self.executor.paused

    def _input_guard_check(self):
        self.events.append(("guard",))
        if self.next_decision is not None:
            return self.next_decision
        if self.exit_is_set() or not self._is_foreground():
            return GuardDecision.deny("stopped", "任务已停止或不在前台")
        return GuardDecision.allow()

    def sleep(self, seconds):
        self.events.append(("sleep", round(float(seconds), 4)))
        if callable(self.on_sleep):
            self.on_sleep(seconds)

    def next_frame(self):
        self.frame_calls += 1
        return self.frame

    def move_relative(self, rx, ry):
        self.events.append(("move", rx, ry))

    def click_relative(self, rx, ry, *, down_time, after_sleep):
        self.events.append(("click", rx, ry, down_time, after_sleep))

    def send_key(self, name, *, down_time, after_sleep):
        self.events.append(("key", name, down_time, after_sleep))

    def mouse_down(self, key="left"):
        self.events.append(("down", key))

    def mouse_up(self, key="left"):
        self.events.append(("up", key))
        if self.mouse_up_error is not None:
            raise self.mouse_up_error

    def scroll_relative(self, rx, ry, count):
        self.events.append(("scroll", rx, ry, count))

    def log_info(self, message):
        self.logs.append(message)

    def screenshot(self, **kwargs):
        self.logs.append(("screenshot", kwargs))

    def names(self):
        return [event[0] for event in self.events]


def _frame(width, height, channels=3):
    return np.zeros((height, width, channels), dtype=np.uint8)


class TestStreetSession(unittest.TestCase):
    def _session(self, frame=None):
        task = FakeTask(frame if frame is not None else _frame(1920, 1080))
        return task, StreetSession(task)

    def test_screen_accepts_three_16_9_sizes_and_title_bar_window_shape(self):
        for width, height in ((2304, 1296), (1920, 1080), (1280, 720)):
            task, session = self._session(_frame(width, height))
            normalized = session.screen()
            self.assertEqual(normalized.shape, (height, width, 3))
            self.assertEqual(task.events, [])  # frame acquisition sends no input
        task, session = self._session(_frame(1924, 1134))
        normalized = session.screen()
        # Shared frame_geometry crops the 52 px title bar row band only; the
        # two-pixel side frames stay part of the client area and are mapped
        # back by content_rect when clicking.
        self.assertEqual(normalized.shape, (1080, 1924, 3))

    def test_screen_rejects_non_16_9_frames_without_input(self):
        for width, height in ((2304, 1440), (1920, 1200), (1280, 800), (800, 600)):
            task, session = self._session(_frame(width, height))
            with self.assertRaises(HuntExit, msg=f"{width}x{height}") as caught:
                session.screen()
            self.assertIn("16:9", str(caught.exception))
            self.assertIn("未发送任何输入", str(caught.exception))
            self.assertEqual(task.events, [])

    def test_screen_requires_foreground_running_task(self):
        task, session = self._session()
        task.foreground = False
        with self.assertRaises(HuntExit) as caught:
            session.screen()
        self.assertIn("不在前台", str(caught.exception))
        self.assertEqual(task.frame_calls, 0)
        task.foreground = True
        task._exit = True
        with self.assertRaises(HuntExit):
            session.screen()
        self.assertEqual(task.frame_calls, 0)
        task._exit = False
        task.enabled = False
        with self.assertRaises(HuntExit):
            session.screen()
        self.assertEqual(task.frame_calls, 0)

    def test_screen_missing_frame_fails_closed(self):
        task, session = self._session()
        task.frame = None
        with self.assertRaises(HuntExit) as caught:
            session.screen()
        self.assertIn("未捕获到游戏画面", str(caught.exception))

    def test_click_hovers_rechecks_holds_and_settles(self):
        task, session = self._session(_frame(1920, 1080))
        session.screen()
        task.events.clear()
        session.click(960, 540)
        clicks = [e for e in task.events if e[0] == "click"]
        self.assertEqual(len(clicks), 1)
        self.assertEqual(clicks[0][1:], (0.5, 0.5, CLICK_HOLD_SECONDS, CLICK_AFTER_SLEEP))
        moves = [e for e in task.events if e[0] == "move"]
        self.assertEqual(moves[0][1:], (0.5, 0.5))
        sleeps = [e for e in task.events if e[0] == "sleep"]
        self.assertEqual(sleeps[0], ("sleep", 0.03))
        # Guard check, move, hover sleep, guard recheck, then press+stable sleep.
        self.assertEqual(
            task.names(),
            ["guard", "move", "sleep", "guard", "click"],
        )

        task.events.clear()
        session.sleep = lambda seconds: task.events.append(("sleep", round(float(seconds), 4)))
        session.click(192, 108, delay=0.2)
        self.assertEqual(task.events[-1], ("sleep", 0.2))
        self.assertEqual([e for e in task.events if e[0] == "click"][0][1:3], (0.1, 0.1))

    def test_click_maps_reference_point_through_title_bar_geometry(self):
        task, session = self._session(_frame(1924, 1134))
        session.screen()
        task.events.clear()
        session.click(960, 540)
        click = [e for e in task.events if e[0] == "click"][0]
        # Reference coordinates (1920x1080) are mapped into the content rect
        # (0, 52, 1924, 1132) inside the 1924x1134 captured window.
        self.assertAlmostEqual(click[1], (960 / 1920) * 1924 / 1924, places=6)
        self.assertAlmostEqual(click[2], (52 + (540 / 1080) * 1080) / 1134, places=6)
        task.events.clear()
        session.click(192, 108)
        click = [e for e in task.events if e[0] == "click"][0]
        self.assertAlmostEqual(click[1], 0.1, places=6)
        self.assertAlmostEqual(click[2], (52 + 0.1 * 1080) / 1134, places=6)

    def test_click_requires_frame_geometry_and_guard(self):
        task, session = self._session()
        with self.assertRaises(HuntExit) as caught:
            session.click(10, 10)
        self.assertEqual(task.events, [])
        self.assertIn("未发送任何输入", str(caught.exception))

        session.screen()
        task.events.clear()
        task.next_decision = GuardDecision.deny("user_busy", "用户正在操作")
        with self.assertRaises(HuntExit) as caught:
            session.click(960, 540)
        self.assertIn("用户正在操作", str(caught.exception))
        self.assertEqual([e for e in task.events if e[0] in ("move", "click")], [])

    def test_user_takeover_after_hover_prevents_press(self):
        task, session = self._session()
        session.screen()
        task.events.clear()

        def takeover(seconds):
            if seconds == 0.03:
                task.next_decision = GuardDecision.deny("user_busy", "用户在按鼠标")

        task.on_sleep = takeover
        with self.assertRaises(HuntExit) as caught:
            session.click(960, 540)
        self.assertIn("用户在按鼠标", str(caught.exception))
        self.assertEqual([e[0] for e in task.events if e[0] in ("click",)], [])
        self.assertEqual(len([e for e in task.events if e[0] == "move"]), 1)

    def test_focus_loss_after_hover_prevents_press(self):
        task, session = self._session()
        session.screen()
        task.events.clear()
        task.on_sleep = lambda seconds: setattr(task, "foreground", False) if seconds == 0.03 else None
        with self.assertRaises(HuntExit):
            session.click(960, 540)
        self.assertEqual([e for e in task.events if e[0] in ("click", "move")], [
            ("move", 0.5, 0.5),
        ])

    def test_press_key_and_press_use_shared_timing(self):
        task, session = self._session()
        session.screen()
        task.events.clear()
        session.press_key("m")
        self.assertEqual(task.events[-1], ("key", "m", CLICK_HOLD_SECONDS, CLICK_AFTER_SLEEP))
        task.events.clear()
        session.press("f")
        self.assertEqual(task.events[-1], ("key", "f", KEY_HOLD_SECONDS, CLICK_AFTER_SLEEP))
        task.events.clear()
        session.press_key("esc", after_sleep=0.0, down_time=0.5)
        self.assertEqual(task.events[-1], ("key", "esc", 0.5, 0.0))
        task.events.clear()
        task.next_decision = GuardDecision.deny("user_busy", "用户占用")
        with self.assertRaises(HuntExit):
            session.press_key("m")
        with self.assertRaises(HuntExit):
            session.press("m")
        self.assertEqual(task.events, [("guard",), ("guard",)])

    def test_mouse_buttons_tracked_and_always_released(self):
        task, session = self._session()
        session.screen()
        task.events.clear()
        session.mouse_down("Left")
        self.assertEqual([e for e in task.events if e[0] == "down"], [("down", "left")])
        self.assertEqual(session._down_buttons, {"left"})
        task.foreground = False  # focus loss: release must still work
        session.mouse_up("left")
        self.assertEqual([e for e in task.events if e[0] == "up"], [("up", "left")])
        self.assertEqual(session._down_buttons, set())

        task.foreground = True
        task.events.clear()
        task.next_decision = GuardDecision.deny("user_busy", "用户占用")
        with self.assertRaises(HuntExit):
            session.mouse_down("left")
        self.assertEqual([e for e in task.events if e[0] == "down"], [])
        self.assertEqual(session._down_buttons, set())

    def test_release_held_releases_every_button_and_never_raises(self):
        task, session = self._session()
        session.screen()
        task.events.clear()
        session.mouse_down("left")
        session.mouse_down("right")
        task.mouse_up_error = RuntimeError("device gone")
        session.release_held()
        ups = [e for e in task.events if e[0] == "up"]
        self.assertEqual(sorted(e[1] for e in ups), ["left", "right"])
        self.assertEqual(session._down_buttons, set())
        # Already released: nothing left to do.
        task.events.clear()
        session.release_held()
        self.assertEqual([e for e in task.events if e[0] == "up"], [])

    def test_stop_blocks_every_input_kind(self):
        task, session = self._session()
        session.screen()
        session.mouse_down("left")
        task.events.clear()
        task._exit = True
        for call in (
            lambda: session.click(960, 540),
            lambda: session.press_key("m"),
            lambda: session.press("f"),
            lambda: session.mouse_down("left"),
            session.ensure_running,
        ):
            with self.assertRaises(HuntExit):
                call()
        self.assertEqual([e for e in task.events if e[0] in ("move", "click", "key", "down")], [])

    def test_missing_input_guard_interface_fails_closed(self):
        task, session = self._session()
        session.screen()
        task._input_guard_check = None
        task.events.clear()
        with self.assertRaises(HuntExit) as caught:
            session.press_key("m")
        self.assertIn("所有权", str(caught.exception))
        self.assertEqual([e for e in task.events if e[0] == "key"], [])

    def test_lock_target_uses_shared_combat_input_lock_click(self):
        task, session = self._session()
        session.screen()
        with patch("src.street_hunt.navigation.combat_input.send_lock_click") as send:
            session.lock_target()
        self.assertEqual(send.call_count, 1)
        args, kwargs = send.call_args
        self.assertEqual(args, ("middle",))
        self.assertIs(kwargs["interaction"], task.executor.interaction)
        self.assertTrue(callable(kwargs["stopped"]))

        task.next_decision = GuardDecision.deny("user_busy", "用户占用")
        with patch("src.street_hunt.navigation.combat_input.send_lock_click") as send:
            with self.assertRaises(HuntExit):
                session.lock_target()
        send.assert_not_called()


class FakeClock:
    def __init__(self):
        self.value = 0.0

    def now(self):
        return self.value


class FakeNavigatorSession:
    def __init__(self, clock, frames):
        self.clock = clock
        self.frames = list(frames)
        self.last_frame = self.frames[-1]
        self.frames_served = 0
        self.pressed_keys = []
        self.clicks = []
        self.logs = []
        self.ensure_calls = 0
        self.stop_on_guard = None

    def ensure_running(self):
        self.ensure_calls += 1
        if self.stop_on_guard is not None and self.ensure_calls >= self.stop_on_guard:
            raise HuntExit("停止中")

    def screen(self):
        self.frames_served += 1
        if self.frames:
            self.last_frame = self.frames.pop(0)
        return self.last_frame

    def press_key(self, name):
        self.pressed_keys.append(name)
        self.logs.append(("press", name))

    def click(self, x, y):
        self.clicks.append((x, y))
        self.logs.append(("click", x, y))

    def sleep(self, seconds):
        self.clock.value += float(seconds)

    def now(self):
        return self.clock.value

    def log(self, message):
        self.logs.append(message)


class FakeNavigatorVision:
    def __init__(self):
        self.observations = {}
        self.pins = {}

    def observe(self, frame):
        return self.observations.get(frame, Observation(screen=SCREEN_UNKNOWN))

    def find_patrol(self, frame, points):
        wanted = set(points)
        return tuple(pin for pin in self.pins.get(frame, ()) if pin.point in wanted)


class FakeMapOps:
    def __init__(self):
        self.panel = {}
        self.confirm = {}

    def panel_button(self, frame):
        return self.panel.get(frame)

    def confirm_button(self, frame):
        return self.confirm.get(frame)


class TestStreetNavigator(unittest.TestCase):
    def _make(self, frames, actions=None, **kwargs):
        clock = FakeClock()
        session = FakeNavigatorSession(clock, frames)
        vision = FakeNavigatorVision()
        ops = FakeMapOps()
        vision.observations["world"] = Observation(screen=SCREEN_WORLD)
        vision.observations["arrive"] = Observation(screen=SCREEN_WORLD)
        vision.pins["map"] = (PatrolPin(point=7, x=1200, y=600, score=0.95),)
        ops.panel["selected"] = ("前往", (1500, 900))
        ops.confirm["confirm"] = ("确认", (1100, 800))
        actions = actions if actions is not None else load_calibration().profile_for(1920, 1080).actions
        navigator = StreetNavigator(
            session, vision, actions, map_ops=ops, clock=clock.now, poll_seconds=0.25,
            map_timeout=3.0, panel_timeout=1.0, confirm_timeout=0.5, arrive_timeout=1.0,
            **kwargs,
        )
        return session, vision, ops, navigator

    def test_travel_to_full_flow_from_world(self):
        session, vision, ops, navigator = self._make(
            ["world", "map", "selected", "confirm", "arrive"],
        )
        navigator.travel_to(7)
        self.assertEqual(session.pressed_keys, ["m"])
        self.assertEqual(session.clicks, [(1200, 600), (1500, 900), (1100, 800)])
        self.assertTrue(any("巡逻点 7" in str(entry) for entry in session.logs))
        self.assertTrue(any("已到达巡逻点 7" in str(entry) for entry in session.logs))

    def test_travel_to_map_already_open_does_not_press_map_key(self):
        session, vision, ops, navigator = self._make(["map", "selected", "confirm", "arrive"])
        navigator.travel_to(7, map_open=True)
        self.assertEqual(session.pressed_keys, [])
        self.assertEqual(session.clicks, [(1200, 600), (1500, 900), (1100, 800)])

    def test_travel_to_unknown_start_screen_does_not_press_map_key(self):
        session, vision, ops, navigator = self._make(["splash", "map", "selected", "arrive"])
        navigator.travel_to(7)
        self.assertEqual(session.pressed_keys, [])
        self.assertEqual(session.clicks, [(1200, 600), (1500, 900)])

    def test_travel_to_skips_confirm_when_not_offered(self):
        session, vision, ops, navigator = self._make(["world", "map", "selected", "arrive"])
        navigator.travel_to(7)
        self.assertEqual(session.clicks, [(1200, 600), (1500, 900)])
        self.assertNotIn("esc", session.pressed_keys)

    def test_missing_patrol_pin_stops_without_clicking_map(self):
        session, vision, ops, navigator = self._make(["world", "emptymap"])
        with self.assertRaises(HuntExit) as caught:
            navigator.travel_to(7)
        self.assertIn("未识别到巡逻点 7 的标记", str(caught.exception))
        self.assertEqual(session.pressed_keys, ["m"])
        self.assertEqual(session.clicks, [])
        self.assertLessEqual(clock_of(session), 3.0 + 0.25)

    def test_missing_panel_button_stops_without_clicking_it(self):
        session, vision, ops, navigator = self._make(["world", "map", "blank"])
        with self.assertRaises(HuntExit) as caught:
            navigator.travel_to(7)
        self.assertIn("快速移动/前往", str(caught.exception))
        self.assertEqual(session.clicks, [(1200, 600)])

    def test_missing_arrival_world_times_out_and_stops(self):
        session, vision, ops, navigator = self._make(
            ["world", "map", "selected", "confirm", "loading"],
        )
        with self.assertRaises(HuntExit) as caught:
            navigator.travel_to(7)
        self.assertIn("未回到街巷场景", str(caught.exception))
        self.assertEqual(session.clicks, [(1200, 600), (1500, 900), (1100, 800)])

    def test_stop_during_navigation_propagates_and_blocks_further_input(self):
        session, vision, ops, navigator = self._make(["world", "map", "selected", "arrive"])
        session.stop_on_guard = 3
        with self.assertRaises(HuntExit):
            navigator.travel_to(7)
        self.assertEqual(session.clicks, [])

    def test_action_bindings_drive_map_key(self):
        profile = load_calibration().profile_for(1920, 1080)
        from dataclasses import replace

        actions = replace(profile.actions, open_map="tab")
        session, vision, ops, navigator = self._make(
            ["world", "map", "selected", "confirm", "arrive"], actions=actions,
        )
        navigator.travel_to(7)
        self.assertEqual(session.pressed_keys, ["tab"])

    def test_button_point_adapter(self):
        self.assertIsNone(_button_point(None))
        self.assertEqual(_button_point(("前往", (1500, 900))), (1500, 900))
        self.assertEqual(_button_point(("确认", [1100, 800])), (1100, 800))


def clock_of(session):
    return session.now()


if __name__ == "__main__":
    unittest.main()
