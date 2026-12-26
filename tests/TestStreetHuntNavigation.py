"""Navigation and foreground-session tests for the real N1 port.

The session is exercised with a fake foreground task (no real keyboard or
mouse), the navigator with scripted screen tokens and a fake vision adapter.
"""
from __future__ import annotations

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
        self.turn_moves = []
        self._street_fake_mouse = self.turn_moves.append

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

    def mouse_down(self, key="left"):
        self.events.append(("mouse_down", key))

    def mouse_up(self, key="left"):
        self.events.append(("mouse_up", key))


def make_frame(width=1920, height=1080):
    return np.zeros((height, width, 3), dtype=np.uint8)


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

    def test_view_turn_splits_into_bounded_mouse_chunks(self):
        self.session.view_turn(300, self.session.check_input)
        self.assertEqual(self.task.turn_moves, [120, 120, 60])
        self.task.turn_moves.clear()
        self.session.view_turn(-130, self.session.check_input)
        self.assertEqual(self.task.turn_moves, [-120, -10])
        self.task.turn_moves.clear()
        self.session.view_turn(0, self.session.check_input)
        self.assertEqual(self.task.turn_moves, [])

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

    def test_foreground_ready_releases_stale_held_keys(self):
        self.session._down_keys.add("a")
        self.session._on_foreground_ready()
        self.assertIn(("key_up", "a"), self.task.events)
        self.assertEqual(self.session._down_keys, set())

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

    def test_drag_releases_mouse_when_guard_denies(self):
        calls = {"n": 0}

        def decide():
            calls["n"] += 1
            if calls["n"] >= 4:
                return GuardDecision.deny("stopped", "任务已停止")
            return GuardDecision.allow()

        self.task._input_guard_check = decide
        with self.assertRaises(HuntExit):
            self.session.drag(500, 400, 600, 500, self.session.check_input)
        names = [e[0] for e in self.task.events]
        self.assertIn("mouse_down", names)
        self.assertIn("mouse_up", names)
        self.assertEqual(self.session._down_buttons, set())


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
        return "locked" not in token and spot(token) is shown

    def onward(token, here):
        return (321, 654) if here == street_ui.MENU and token == "menu" else None

    def balance(token, area=None):
        parts = token.split(":")
        if parts[0] != "city" or len(parts) < 2:
            return None
        return int(parts[1]) if parts[1].isdigit() else None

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
        gx, gy = street_ui.GRIP
        self.assertEqual(clicks[0][1:], (gx + 50, gy - 30))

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

    def test_select_drags_then_clicks(self):
        frames = ["map:1", "map:1", "map:1", "map:5"]
        nav, session = self._nav(frames)
        with patch.object(street_ui, "offset", return_value=(-200, 0)), \
                patch.object(street_ui, "DRAG", (100, 100)), \
                patch.object(street_ui, "clear", side_effect=[False, True, True]):
            result = nav.select(SPOTS[0], SPOTS[4])
        self.assertIs(result, SPOTS[4])
        gx, gy = street_ui.GRIP
        drags = [e for e in session.events if e[0] == "drag"]
        self.assertEqual(drags, [("drag", gx, gy, gx - 100, gy)])
        clicks = [e for e in session.events if e[0] == "click"]
        self.assertEqual(clicks, [("click", gx - 100, gy)])

    def test_depart_clicks_unique_travel_button_and_waits_for_world(self):
        nav, session = self._nav(["map:5:travel", "world"])
        nav.depart(SPOTS[4])
        self.assertIn(("click", 1500, 900), session.events)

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
