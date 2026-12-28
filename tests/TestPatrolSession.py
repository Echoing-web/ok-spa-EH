"""Offline tests for PatrolSession input ownership, pause/focus and recording gate."""
from __future__ import annotations

import unittest
from unittest.mock import patch

import numpy as np

from src.held_inputs import held_controls, release_held_inputs
from src.input_guard import GuardDecision
from src.patrol.session import PatrolExit, PatrolSession
from src.runtime_clock import ActiveClock
from src.street_hunt import navigation as nav_module


class SessionClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class StubExecutor:
    def __init__(self, clock):
        self.paused = False
        self.interaction = object()
        self.current_task = None
        self._automation_clock = ActiveClock(lambda: clock.now)


class FakePatrolTask:
    def __init__(self):
        self.clock = SessionClock()
        self.enabled = True
        self.paused = False
        self.foreground = True
        self.exit_requested = False
        self.executor = StubExecutor(self.clock)
        self.events = []
        self.guard_decision = GuardDecision.allow()
        self.guard_calls = 0
        self.on_sleep = None
        self.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

    def exit_is_set(self):
        return self.exit_requested

    def _is_foreground(self):
        return (
            self.foreground
            and not self.paused
            and not self.executor.paused
        )

    def _input_guard_check(self):
        self.guard_calls += 1
        self.events.append(("guard",))
        return self.guard_decision

    def sleep(self, seconds):
        seconds = float(seconds)
        self.events.append(("sleep", round(seconds, 4)))
        if callable(self.on_sleep):
            self.on_sleep(seconds)
        self.clock.now += seconds

    def next_frame(self):
        return self.frame

    def send_key_down(self, name):
        self.events.append(("key_down", name))

    def send_key_up(self, name):
        self.events.append(("key_up", name))

    def mouse_down(self, *args, key="left", **kwargs):
        self.events.append(("mouse_down", key))

    def mouse_up(self, *args, key="left", **kwargs):
        self.events.append(("mouse_up", key))

    def move_relative(self, *args, **kwargs):
        self.events.append(("move_relative",))

    def click_relative(self, *args, **kwargs):
        self.events.append(("click_relative",))


class TestPatrolSessionHolds(unittest.TestCase):
    def setUp(self):
        self.task = FakePatrolTask()
        self.session = PatrolSession(self.task)

    def tearDown(self):
        self.session.close()

    def test_hold_keys_marks_held_releases_on_guard_failure_and_cleans_ledger(self):
        seen = []

        def guard():
            if self.session.now() >= 0.1:
                raise PatrolExit("stopped", code="stopped")
            seen.append(held_controls(self.task))

        with self.assertRaises(PatrolExit):
            self.session.hold_keys(("w", "a"), 1.0, guard)
        self.assertIn(frozenset({("key", "w"), ("key", "a")}), seen)
        names = [event[0] for event in self.task.events]
        self.assertEqual(names.count("key_down"), 2)
        self.assertEqual(names.count("key_up"), 2)
        self.assertLess(max(i for i, n in enumerate(names) if n == "key_down"),
                        min(i for i, n in enumerate(names) if n == "key_up"))
        self.assertEqual(held_controls(self.task), frozenset())
        self.assertEqual(self.session._down_keys, set())

    def test_while_held_releases_all_keys_and_ledger(self):
        snapshots = []

        def stop_soon():
            snapshots.append(tuple(held_controls(self.task)))
            return len(snapshots) >= 2

        self.session.hold_keys(("w",), 5.0, self.session.check_input, while_held=stop_soon)
        self.assertEqual(len(snapshots), 2)
        self.assertIn(("key", "w"), snapshots[0])
        self.assertEqual(held_controls(self.task), frozenset())
        self.assertLess(self.task.clock.now, 0.2)

    def test_hold_keys_rejects_non_wasd_and_commands_no_input(self):
        for key in ("q", "W", "space"):
            with self.subTest(key=key):
                with self.assertRaises(PatrolExit):
                    self.session.hold_keys((key,), 1.0, self.session.check_input)
        self.assertEqual(self.task.events, [])

    def test_mouse_holds_mark_and_release_ledger(self):
        self.session.mouse_down("left")
        self.assertEqual(held_controls(self.task), frozenset({("mouse", "left")}))
        self.session.mouse_up("left")
        self.assertEqual(held_controls(self.task), frozenset())
        self.assertEqual(
            [event for event in self.task.events if event[0].startswith("mouse")],
            [("mouse_down", "left"), ("mouse_up", "left")],
        )

    def test_cursor_sync_navigation_failure_uses_patrol_exit_message(self):
        with patch.object(nav_module, "uses_foreground_navigation", return_value=True), \
                patch.object(
                    nav_module, "press_navigation_key",
                    side_effect=RuntimeError(PatrolSession.FOREGROUND_NAVIGATION_MESSAGE),
                ):
            with self.assertRaises(PatrolExit) as ctx:
                self.session.hold_keys(("w",), 0.2, self.session.check_input)
        self.assertIn("自动采集路线巡游", str(ctx.exception))
        self.assertEqual(
            [event for event in self.task.events if event[0].startswith("key_")], [],
        )


class TestPatrolSessionPauseAndGates(unittest.TestCase):
    def setUp(self):
        self.task = FakePatrolTask()
        self.session = PatrolSession(self.task)

    def tearDown(self):
        self.session.close()

    def test_manual_pause_releases_physical_keys_and_restores_logical_hold(self):
        self.session._press_key("w")
        self.assertEqual(self.session._down_keys, {"w"})
        self.assertIn(("key", "w"), held_controls(self.task))
        release_held_inputs(self.task.executor)
        self.assertEqual(self.session._down_keys, set())
        self.assertEqual(self.session._logical_keys, ["w"])
        self.assertEqual(held_controls(self.task), frozenset())
        self.assertEqual(self.task.events.count(("key_down", "w")), 1)
        self.session._ensure_running()
        self.assertEqual(self.session._down_keys, {"w"})
        self.assertEqual(self.session._logical_keys, [])
        self.assertEqual(self.task.events.count(("key_down", "w")), 2)
        self.assertIn(("key", "w"), held_controls(self.task))
        # The listener stays registered so a later pause also releases safely.
        release_held_inputs(self.task.executor)
        self.assertEqual(self.session._down_keys, set())
        self.assertEqual(self.session._logical_keys, ["w"])
        self.assertEqual(held_controls(self.task), frozenset())

    def test_focus_pause_stops_conservatively_without_restoring_keys(self):
        self.session._press_key("d")
        self.session.mouse_down("left")
        coordinator = type("Coordinator", (), {"auto_paused": True})()
        with patch("src.patrol.session.run_coordinator_for", return_value=coordinator):
            release_held_inputs(self.task.executor)
        self.assertTrue(self.session._focus_lost)
        self.assertEqual(self.session._down_keys, set())
        self.assertEqual(self.session._down_buttons, set())
        self.assertEqual(self.session._logical_keys, [])
        self.assertEqual(self.session._logical_buttons, [])
        self.assertEqual(held_controls(self.task), frozenset())
        before = len(self.task.events)
        with self.assertRaises(PatrolExit) as ctx:
            self.session._ensure_running()
        self.assertEqual(ctx.exception.code, "not_foreground")
        self.assertEqual(len(self.task.events), before)

    def test_recording_gate_ignores_user_busy_but_checks_stop_and_focus(self):
        self.task.guard_decision = GuardDecision.deny(
            "user_busy", "The user is holding Shift; no input was sent.",
        )
        self.assertEqual(self.session.recording_gate(), "ok")
        self.assertEqual(self.task.guard_calls, 0)
        self.task.enabled = False
        with self.assertRaises(PatrolExit) as ctx:
            self.session.recording_gate()
        self.assertEqual(ctx.exception.code, "stopped")
        self.task.enabled = True
        self.task.exit_requested = True
        with self.assertRaises(PatrolExit) as ctx:
            self.session.recording_gate()
        self.assertEqual(ctx.exception.code, "stopped")
        self.task.exit_requested = False
        self.task.foreground = False
        with self.assertRaises(PatrolExit) as ctx:
            self.session.recording_gate()
        self.assertEqual(ctx.exception.code, "not_foreground")

    def test_recording_gate_waits_for_pause_and_reports_resumed(self):
        self.task.executor.paused = True
        self.task.on_sleep = lambda _seconds: setattr(self.task.executor, "paused", False)
        self.assertEqual(self.session.recording_gate(), "resumed")
        self.assertTrue(any(event[0] == "sleep" for event in self.task.events))
        self.assertEqual(self.task.guard_calls, 0)

    def test_recording_gate_pause_then_focus_lost_fails_conservatively(self):
        self.session._focus_lost = True
        self.task.executor.paused = True
        self.task.on_sleep = lambda _seconds: setattr(self.task.executor, "paused", False)
        with self.assertRaises(PatrolExit) as ctx:
            self.session.recording_gate()
        self.assertEqual(ctx.exception.code, "not_foreground")

    def test_guard_decision_messages_and_codes_map_to_patrol(self):
        self.task.guard_decision = GuardDecision.deny(
            "not_foreground", "The game window is not in the foreground; no input was sent.",
        )
        with self.assertRaises(PatrolExit) as ctx:
            self.session.check_input()
        self.assertEqual(ctx.exception.code, "not_foreground")
        self.assertEqual(str(ctx.exception), PatrolSession.NOT_FOREGROUND_MESSAGE)
        self.task.guard_decision = GuardDecision.deny("stopped", "stopped")
        with self.assertRaises(PatrolExit) as ctx:
            self.session.check_input()
        self.assertEqual(ctx.exception.code, "stopped")
        self.assertEqual(str(ctx.exception), PatrolSession.STOPPED_MESSAGE)
        self.task.guard_decision = GuardDecision.deny(
            "user_busy", "The user is holding Shift; no input was sent.",
        )
        with self.assertRaises(PatrolExit) as ctx:
            self.session.check_input()
        self.assertEqual(ctx.exception.code, "user_busy")
        self.assertIn("Shift", str(ctx.exception))

    def test_close_releases_held_inputs_and_unregisters_pause_listener(self):
        self.session._press_key("a")
        self.session.close()
        self.assertEqual(self.session._down_keys, set())
        self.assertEqual(self.session._logical_keys, [])
        self.assertEqual(held_controls(self.task), frozenset())
        self.assertTrue(any(event == ("key_up", "a") for event in self.task.events))
        before = len(self.task.events)
        release_held_inputs(self.task.executor)
        self.assertEqual(len(self.task.events), before)

    def test_screen_uses_normalized_foreground_frame(self):
        frame = self.session.screen()
        self.assertEqual(frame.shape[:2], (1080, 1920))
        self.task.foreground = False
        with self.assertRaises(PatrolExit) as ctx:
            self.session.screen()
        self.assertEqual(ctx.exception.code, "not_foreground")


if __name__ == "__main__":
    unittest.main()
