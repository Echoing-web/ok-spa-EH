"""Offline recording/playback engine tests with synthetic session, vision and combat."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from src.patrol import engine
from src.patrol.engine import (
    PlaybackResult,
    RecordResult,
    play_message,
    play_routes,
    record_message,
    record_route,
)
from src.patrol.routes import (
    RecordingAccumulator,
    load_route,
    route_exists,
    write_route,
)
from src.patrol.session import PatrolExit
from src.patrol.settings import PatrolSettings, parse_settings
from src.patrol.vision import (
    MOTION_SIZE,
    Observation,
    PatrolVision,
    STATE_COMBAT,
    STATE_UNKNOWN,
    STATE_WORLD,
    motion_signature,
    scene_changed,
)
from src.street_hunt.model import HuntExit


class FakeSession:
    """Synthetic session; no real keyboard, mouse, capture or sleep."""

    def __init__(self, frames=None):
        self.clock = 0.0
        self.frames = list(frames) if frames is not None else ["frame"]
        self.screen_calls = 0
        self.guard_checks = 0
        self.gate_calls = 0
        self.holds = []
        self.events = []
        self.gate_callback = None
        self.check_error = None
        self.screen_callback = None
        self.release_calls = 0

    def now(self):
        return self.clock

    def sleep(self, seconds):
        seconds = max(0.0, float(seconds))
        self.events.append(("sleep", round(seconds, 4)))
        if callable(getattr(self, "on_sleep", None)):
            self.on_sleep(seconds)
        self.clock += seconds

    def screen(self):
        self.screen_calls += 1
        if callable(self.screen_callback):
            result = self.screen_callback(self)
            if result is not None:
                return result
        frame = self.frames[min(self.screen_calls - 1, len(self.frames) - 1)]
        self.events.append(("screen", self.screen_calls))
        return frame

    def check_input(self):
        self.guard_checks += 1
        error = self.check_error(self) if callable(self.check_error) else self.check_error
        if error is not None:
            raise error

    def hold_keys(self, keys, seconds, guard, release_when=None, while_held=None):
        keys = tuple(keys)
        seconds = float(seconds)
        self.holds.append((keys, seconds))
        self.events.append(("hold_start", keys, seconds))
        guard()
        started = self.clock
        try:
            while self.clock - started < seconds - 1e-12:
                guard()
                if callable(release_when) and release_when():
                    break
                if callable(while_held) and while_held():
                    break
                remaining = seconds - (self.clock - started)
                if remaining <= 0:
                    break
                self.clock += min(0.02, remaining)
        finally:
            self.events.append(("hold_end", keys))

    def release_held(self):
        self.release_calls += 1
        self.events.append(("release_held",))

    def recording_gate(self):
        self.gate_calls += 1
        if callable(self.gate_callback):
            result = self.gate_callback(self)
            if result:
                return result
        return "ok"


class SequenceVision:
    def __init__(self, observations):
        self.observations = list(observations)
        self.calls = 0

    def inspect(self, frame):
        item = self.observations[min(self.calls, len(self.observations) - 1)]
        self.calls += 1
        if callable(item):
            item = item(self.calls, frame)
        return item


def world(motion=0):
    return Observation(STATE_WORLD, None, motion)


def world_moving():
    return lambda number, frame: world(number)


class FakeCombat:
    def __init__(self, events=None, failure=None, result="ok"):
        self.calls = []
        self.events = events if events is not None else []
        self.failure = failure
        self.result = result

    def fight(self, timeout):
        self.calls.append(float(timeout))
        self.events.append(("fight", float(timeout)))
        if self.failure is not None:
            raise self.failure
        return self.result


class EngineTestBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name) / "routes"

    def tearDown(self):
        self.temp.cleanup()

    def route(self, name="Loop", steps=None, start=""):
        steps = steps or [{"keys": ["W"], "ms": 500}, {"keys": ["D"], "ms": 300}]
        return write_route(self.folder, name, steps, start=start)

    def playback_settings(self, names=("Loop",), **kwargs):
        values = {"Mode": "Playback", "Routes": list(names)}
        values.update(kwargs)
        return parse_settings(values)


class TestPatrolPlayback(EngineTestBase):
    def test_playback_replays_keys_in_order_and_records_completion(self):
        self.route(start="at fountain")
        session = FakeSession(["frame"])
        vision = SequenceVision([world_moving()])
        combat = FakeCombat(session.events)
        result = play_routes(
            session, vision, self.playback_settings(), self.folder,
            combat=combat, wall_now=lambda: "2026-03-04 05:06:07",
        )
        self.assertEqual(
            result,
            PlaybackResult("completed", 1, 1, 0, "2026-03-04 05:06:07"),
        )
        self.assertEqual(session.holds, [(("w",), 0.5), (("d",), 0.3)])
        self.assertEqual(combat.calls, [])
        names = [event[0] for event in session.events]
        self.assertLess(names.index("hold_end"), names.index("release_held"))
        self.assertGreater(session.guard_checks, 0)
        stored = load_route(self.folder, "Loop")
        self.assertEqual(stored["last_completed"], "2026-03-04 05:06:07")
        self.assertEqual(stored["start"], "at fountain")
        self.assertIn("Patrol completed", play_message(result))

    def test_default_combat_uses_shared_street_combat_wiring(self):
        self.route(steps=[{"keys": ["W"], "ms": 500}])
        session = FakeSession(["frame"])
        vision = SequenceVision([world_moving()])
        fake = FakeCombat()
        with patch.object(engine, "StreetCombat", return_value=fake) as factory:
            result = play_routes(
                session, vision, self.playback_settings(), self.folder,
            )
        factory.assert_called_once()
        self.assertEqual(result.outcome, "completed")
        self.assertEqual(fake.calls, [])

    def test_multi_route_multi_round_and_start_segment_only_first_route_first_round(self):
        self.route("A", [
            {"keys": ["W"], "ms": 200},
            {"keys": ["D"], "ms": 200},
        ])
        self.route("B", [{"keys": ["S"], "ms": 200}])
        session = FakeSession(["frame"])
        vision = SequenceVision([world_moving()])
        settings = self.playback_settings(
            ["A", "B"], Rounds=2, **{"Start Segment": 2},
        )
        result = play_routes(
            session, vision, settings, self.folder, combat=FakeCombat(session.events),
            wall_now=lambda: "2026-04-05 06:07:08",
        )
        self.assertEqual(result.outcome, "completed")
        self.assertEqual(result.completed_routes, 4)
        self.assertEqual(result.completed_rounds, 2)
        self.assertEqual(
            [keys for keys, _ in session.holds],
            [("d",), ("s",), ("w",), ("d",), ("s",)],
        )
        self.assertEqual(load_route(self.folder, "A")["last_completed"], "2026-04-05 06:07:08")
        self.assertEqual(load_route(self.folder, "B")["last_completed"], "2026-04-05 06:07:08")

    def test_start_segment_out_of_range_stops_before_any_screen_or_input(self):
        self.route("A", [{"keys": ["W"], "ms": 200}])
        session = FakeSession(["frame"])
        vision = SequenceVision([world_moving()])
        settings = self.playback_settings(["A"], **{"Start Segment": 2})
        with self.assertRaises(PatrolExit) as ctx:
            play_routes(session, vision, settings, self.folder, combat=FakeCombat())
        self.assertIn("Start Segment", str(ctx.exception))
        self.assertEqual(session.holds, [])
        self.assertEqual(session.screen_calls, 0)
        self.assertEqual(load_route(self.folder, "A").get("last_completed", ""), "")

    def test_missing_or_corrupt_route_fails_before_screen_or_input(self):
        session = FakeSession(["frame"])
        vision = SequenceVision([world_moving()])
        with self.assertRaises(PatrolExit):
            play_routes(
                session, vision, self.playback_settings(["Missing"]), self.folder,
                combat=FakeCombat(),
            )
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "Broken.json").write_text("{broken", encoding="utf-8")
        with self.assertRaises(PatrolExit):
            play_routes(
                session, vision, self.playback_settings(["Broken"]), self.folder,
                combat=FakeCombat(),
            )
        self.assertEqual(session.screen_calls, 0)
        self.assertEqual(session.holds, [])

    def test_no_routes_selected_fails_before_screen_or_input(self):
        session = FakeSession(["frame"])
        vision = SequenceVision([world_moving()])
        with self.assertRaises(PatrolExit):
            play_routes(
                session, vision, self.playback_settings([]), self.folder,
                combat=FakeCombat(),
            )
        self.assertEqual(session.screen_calls, 0)
        self.assertEqual(session.holds, [])

    def test_preflight_unknown_or_combat_sends_no_movement_input(self):
        self.route()
        for observation in (Observation(STATE_UNKNOWN), Observation(STATE_COMBAT)):
            with self.subTest(observation=observation.state):
                session = FakeSession(["frame"])
                vision = SequenceVision([observation])
                combat = FakeCombat(session.events)
                with self.assertRaises(PatrolExit):
                    play_routes(
                        session, vision, self.playback_settings(), self.folder,
                        combat=combat,
                    )
                self.assertEqual(session.holds, [])
                self.assertEqual(combat.calls, [])
                self.assertEqual(load_route(self.folder, "Loop").get("last_completed", ""), "")

    def test_internal_idle_step_waits_without_holding_keys(self):
        self.route(steps=[
            {"keys": ["W"], "ms": 200},
            {"keys": [], "ms": 300},
            {"keys": ["D"], "ms": 200},
        ])
        session = FakeSession(["frame"])
        vision = SequenceVision([world_moving()])
        result = play_routes(
            session, vision, self.playback_settings(), self.folder,
            combat=FakeCombat(session.events),
        )
        self.assertEqual(result.outcome, "completed")
        self.assertEqual(session.holds, [(("w",), 0.2), (("d",), 0.2)])
        self.assertAlmostEqual(session.clock, 0.7, delta=0.06)

    def test_encounter_hands_shared_combat_and_stops_route_without_completion(self):
        self.route(steps=[
            {"keys": ["W"], "ms": 2000},
            {"keys": ["D"], "ms": 500},
        ])
        session = FakeSession(["frame"])
        vision = SequenceVision([
            world(), world(1), Observation(STATE_COMBAT),
        ])
        combat = FakeCombat(session.events)
        result = play_routes(
            session, vision, self.playback_settings(**{"Combat Timeout (seconds)": 30}),
            self.folder, combat=combat,
        )
        self.assertEqual(result.outcome, "encounter")
        self.assertEqual(result.fights, 1)
        self.assertEqual(result.completed_routes, 0)
        self.assertEqual(result.completed_rounds, 0)
        self.assertEqual(combat.calls, [30.0])
        self.assertEqual(len(session.holds), 1)
        names = [event[0] for event in session.events]
        self.assertLess(names.index("hold_end"), names.index("fight"))
        self.assertLess(names.index("fight"), names.index("release_held"))
        self.assertEqual(load_route(self.folder, "Loop").get("last_completed", ""), "")
        self.assertIn("Encountered combat", play_message(result))

    def test_encounter_with_fight_disabled_stops_releases_and_sends_no_combat(self):
        self.route(steps=[{"keys": ["W"], "ms": 2000}])
        session = FakeSession(["frame"])
        vision = SequenceVision([
            world(), world(1), Observation(STATE_COMBAT),
        ])
        combat = FakeCombat(session.events)
        settings = self.playback_settings(**{"Fight When Attacked": False})
        with self.assertRaises(PatrolExit) as ctx:
            play_routes(session, vision, settings, self.folder, combat=combat)
        self.assertIn("Fight When Attacked", str(ctx.exception))
        self.assertEqual(combat.calls, [])
        self.assertEqual(session.events[-2][0], "hold_end")
        self.assertEqual(load_route(self.folder, "Loop").get("last_completed", ""), "")

    def test_combat_failure_is_reported_as_patrol_exit_after_release(self):
        self.route(steps=[{"keys": ["W"], "ms": 2000}])
        session = FakeSession(["frame"])
        vision = SequenceVision([
            world(), world(1), Observation(STATE_COMBAT),
        ])
        combat = FakeCombat(session.events, failure=HuntExit("combat failed"))
        with self.assertRaises(PatrolExit) as ctx:
            play_routes(
                session, vision, self.playback_settings(), self.folder, combat=combat,
            )
        self.assertIn("combat failed", str(ctx.exception))
        names = [event[0] for event in session.events]
        self.assertIn("hold_end", names)
        self.assertIn("fight", names)
        self.assertIn("release_held", names)
        self.assertGreater(names.index("release_held"), names.index("hold_end"))

    def test_unknown_scene_during_move_stops_releases_and_does_not_complete(self):
        self.route(steps=[{"keys": ["W"], "ms": 2000}])
        session = FakeSession(["frame"])
        vision = SequenceVision([
            world(), world(1), Observation(STATE_UNKNOWN),
        ])
        with self.assertRaises(PatrolExit) as ctx:
            play_routes(
                session, vision, self.playback_settings(), self.folder,
                combat=FakeCombat(session.events),
            )
        self.assertIn("open world", str(ctx.exception))
        self.assertEqual([event[0] for event in session.events].count("hold_end"), 1)
        self.assertEqual(session.events[-1][0], "release_held")
        self.assertEqual(load_route(self.folder, "Loop").get("last_completed", ""), "")

    def test_stuck_scene_stops_releases_and_does_not_complete(self):
        self.route(steps=[{"keys": ["W"], "ms": 5000}])
        session = FakeSession(["frame"])
        vision = SequenceVision([world(), world(1)])
        with self.assertRaises(PatrolExit) as ctx:
            play_routes(
                session, vision, self.playback_settings(), self.folder,
                combat=FakeCombat(session.events),
            )
        self.assertIn("scene did not change", str(ctx.exception))
        self.assertLess(session.clock, 4.0)
        self.assertGreaterEqual(session.clock, 2.4)
        self.assertEqual(session.events[-2][0], "hold_end")
        self.assertEqual(load_route(self.folder, "Loop").get("last_completed", ""), "")

    def test_moving_scene_long_step_is_not_treated_as_stuck(self):
        self.route(steps=[{"keys": ["W"], "ms": 3000}])
        session = FakeSession(["frame"])
        vision = SequenceVision([world_moving()])
        result = play_routes(
            session, vision, self.playback_settings(), self.folder,
            combat=FakeCombat(session.events),
        )
        self.assertEqual(result.outcome, "completed")
        self.assertEqual(len(session.holds), 1)
        self.assertAlmostEqual(session.clock, 3.0, delta=0.05)

    def test_user_takeover_or_stop_mid_hold_releases_keys(self):
        self.route(steps=[{"keys": ["W"], "ms": 1000}])
        session = FakeSession(["frame"])
        session.check_error = (
            lambda s: PatrolExit("user busy", code="user_busy")
            if s.clock >= 0.25 else None
        )
        vision = SequenceVision([world_moving()])
        with self.assertRaises(PatrolExit) as ctx:
            play_routes(
                session, vision, self.playback_settings(), self.folder,
                combat=FakeCombat(session.events),
            )
        self.assertEqual(ctx.exception.code, "user_busy")
        self.assertEqual(session.events[-2][0], "hold_end")
        self.assertEqual(session.events[-1][0], "release_held")
        self.assertEqual(load_route(self.folder, "Loop").get("last_completed", ""), "")

    def test_focus_loss_during_screen_probe_releases_keys(self):
        self.route(steps=[{"keys": ["W"], "ms": 1000}])

        def vision_factory(number, frame):
            if number >= 3:
                raise PatrolExit("not foreground", code="not_foreground")
            return world(number)

        session = FakeSession(["frame"])
        vision = SequenceVision([vision_factory])
        with self.assertRaises(PatrolExit) as ctx:
            play_routes(
                session, vision, self.playback_settings(), self.folder,
                combat=FakeCombat(session.events),
            )
        self.assertEqual(ctx.exception.code, "not_foreground")
        self.assertEqual(session.events[-2][0], "hold_end")
        self.assertEqual(session.events[-1][0], "release_held")

    def test_windowed_16_9_route_file_without_local_timestamp_is_not_exported_here(self):
        # A shared document imported locally contains no completion timestamp.
        self.route()
        result = play_routes(
            FakeSession(["frame"]), SequenceVision([world_moving()]),
            self.playback_settings(), self.folder,
            combat=FakeCombat(), wall_now=lambda: "2026-03-04 05:06:07",
        )
        self.assertEqual(result.last_completed, "2026-03-04 05:06:07")


class TestPatrolRecording(EngineTestBase):
    def record_session(self, stop_at=None, gate_callback=None):
        session = FakeSession(["frame"])
        if stop_at is not None:
            def gate(s):
                if s.clock >= stop_at - 1e-6:
                    raise PatrolExit("stopped", code="stopped")
                return "ok"
            session.gate_callback = gate
        elif gate_callback is not None:
            session.gate_callback = gate_callback
        return session

    def test_passive_recording_saves_steps_without_sending_input(self):
        session = self.record_session(stop_at=2.0)

        def keys():
            t = session.clock
            if t < 1.0 - 1e-6:
                return ("W",)
            if t < 1.5 - 1e-6:
                return ()
            return ("W", "D")

        vision = SequenceVision([world()])
        settings = parse_settings({
            "Mode": "Record",
            "Record Name": "Morning",
            "Start Note": "  gate   north ",
        })
        result = record_route(
            session, vision, settings, self.folder,
            key_reader=keys, poll_seconds=0.1, inspect_interval=0.25,
        )
        self.assertTrue(result.saved)
        self.assertEqual(result.name, "Morning")
        self.assertEqual(result.reason, "stopped")
        self.assertEqual(session.holds, [])
        self.assertEqual(session.guard_checks, 0)
        stored = load_route(self.folder, "Morning")
        self.assertEqual(stored["start"], "gate north")
        self.assertEqual(len(stored["steps"]), 3)
        self.assertEqual([step["keys"] for step in stored["steps"]],
                         [["W"], [], ["W", "D"]])
        self.assertAlmostEqual(stored["duration_ms"], 2000, delta=2)
        self.assertIn("Recording stopped; saved route", record_message(result))
        self.assertEqual(session.holds, [])
        self.assertTrue(all(event[0] in ("screen", "sleep") for event in session.events))
        # Only passive screen/clock reads happened; no send methods exist here.
        self.assertFalse(hasattr(session, "send_key_down"))
        self.assertFalse(hasattr(session, "mouse_down"))

    def test_recording_stops_on_focus_loss_and_saves_partial_route(self):
        session = FakeSession(["frame"])
        session.on_sleep = None

        def gate(s):
            if s.clock >= 0.5 - 1e-6:
                raise PatrolExit("not foreground", code="not_foreground")
            return "ok"

        session.gate_callback = gate
        vision = SequenceVision([world()])
        settings = parse_settings({"Mode": "Record", "Record Name": "Partial"})
        result = record_route(
            session, vision, settings, self.folder,
            key_reader=lambda: ("W",), poll_seconds=0.1, inspect_interval=0.25,
        )
        self.assertTrue(result.saved)
        self.assertEqual(result.reason, "not_foreground")
        stored = load_route(self.folder, "Partial")
        self.assertEqual(stored["steps"][0]["keys"], ["W"])
        self.assertAlmostEqual(stored["duration_ms"], 500, delta=2)
        self.assertIn("lost foreground focus", record_message(result))

    def test_recording_stops_on_combat_or_unknown_and_saves_partial(self):
        for state, expected in ((STATE_COMBAT, "combat"), (STATE_UNKNOWN, "unknown")):
            with self.subTest(state=state):
                folder = Path(self.temp.name) / f"routes-{state}"
                session = self.record_session(stop_at=5.0)
                vision = SequenceVision([
                    world(), world(1), Observation(state),
                ])
                settings = parse_settings({
                    "Mode": "Record", "Record Name": f"Part {state}",
                })
                result = record_route(
                    session, vision, settings, folder,
                    key_reader=lambda: ("W",), poll_seconds=0.1,
                    inspect_interval=0.1,
                )
                self.assertTrue(result.saved)
                self.assertEqual(result.reason, expected)
                stored = load_route(folder, f"Part {state}")
                self.assertEqual(stored["steps"][0]["keys"], ["W"])
                self.assertEqual(session.holds, [])
                self.assertIn(
                    "Combat detected" if expected == "combat" else "Could not confirm",
                    record_message(result),
                )

    def test_recording_refuses_to_start_in_combat_or_unknown_before_any_file(self):
        for state in (STATE_COMBAT, STATE_UNKNOWN):
            with self.subTest(state=state):
                folder = Path(self.temp.name) / f"start-{state}"
                session = self.record_session(stop_at=5.0)
                vision = SequenceVision([Observation(state)])
                settings = parse_settings({
                    "Mode": "Record", "Record Name": "Never",
                })
                with self.assertRaises(PatrolExit):
                    record_route(session, vision, settings, folder, key_reader=lambda: ("W",))
                self.assertEqual(session.gate_calls, 1)
                self.assertFalse(route_exists(folder, "Never"))
                self.assertEqual(session.holds, [])

    def test_recording_duplicate_explicit_name_refused_without_reading_screen(self):
        write_route(self.folder, "Dup", [{"keys": ["W"], "ms": 100}], start="keep")
        original = (self.folder / "Dup.json").read_bytes()
        session = self.record_session(stop_at=2.0)
        vision = SequenceVision([world()])
        settings = parse_settings({"Mode": "Record", "Record Name": "Dup"})
        with self.assertRaises(PatrolExit) as ctx:
            record_route(session, vision, settings, self.folder, key_reader=lambda: ("W",))
        self.assertIn("already exists", str(ctx.exception))
        self.assertEqual(session.screen_calls, 0)
        self.assertEqual(session.gate_calls, 0)
        self.assertEqual((self.folder / "Dup.json").read_bytes(), original)

    def test_recording_auto_name_uses_timestamp_and_avoids_collisions(self):
        base = "Route 20261228-094324"
        write_route(self.folder, base, [{"keys": ["W"], "ms": 100}])
        session = self.record_session(stop_at=0.5)
        vision = SequenceVision([world()])
        settings = parse_settings({"Mode": "Record"})
        result = record_route(
            session, vision, settings, self.folder,
            key_reader=lambda: ("D",), poll_seconds=0.1, inspect_interval=0.25,
            name_now=lambda: datetime(2026, 12, 28, 9, 43, 24),
        )
        self.assertTrue(result.saved)
        self.assertEqual(result.name, base + "-2")
        self.assertEqual(load_route(self.folder, result.name)["steps"][0]["keys"], ["D"])
        self.assertEqual(load_route(self.folder, base)["steps"][0]["keys"], ["W"])

    def test_recording_limit_stops_and_saves_partial_via_accumulator(self):
        session = self.record_session(stop_at=10.0)
        vision = SequenceVision([world()])
        settings = parse_settings({"Mode": "Record", "Record Name": "Limited"})
        accumulator = RecordingAccumulator(max_total_ms=300)
        result = record_route(
            session, vision, settings, self.folder,
            key_reader=lambda: ("W",), accumulator=accumulator,
            poll_seconds=0.1, inspect_interval=0.25,
        )
        self.assertTrue(result.saved)
        self.assertEqual(result.reason, "limit")
        self.assertEqual(result.duration_ms, 300)
        self.assertIn("limit reached", record_message(result))

    def test_recording_key_probe_failure_saves_partial_or_reports_no_steps(self):
        session = self.record_session(stop_at=5.0)

        def reader():
            if session.clock >= 0.2 - 1e-6:
                raise OSError("probe unavailable")
            return ("W",)

        settings = parse_settings({"Mode": "Record", "Record Name": "Probe Failed"})
        result = record_route(
            session, SequenceVision([world()]), settings, self.folder,
            key_reader=reader, poll_seconds=0.1, inspect_interval=0.25,
        )
        self.assertTrue(result.saved)
        self.assertEqual(result.reason, "input_unavailable")
        self.assertEqual(result.duration_ms, 200)
        # No movement yet still saves no file.
        session2 = self.record_session(stop_at=0.5)
        settings2 = parse_settings({"Mode": "Record", "Record Name": "Empty"})
        result2 = record_route(
            session2, SequenceVision([world()]), settings2, self.folder,
            key_reader=lambda: (), poll_seconds=0.1, inspect_interval=0.25,
        )
        self.assertFalse(result2.saved)
        self.assertEqual(result2.reason, "stopped")
        self.assertFalse(route_exists(self.folder, "Empty"))
        self.assertIn("no route was saved", record_message(result2))

    def test_recording_task_cancel_saves_partial_route(self):
        from ok.task.exceptions import TaskDisabledException

        session = self.record_session(stop_at=5.0)

        def cancel_after_progress(_seconds):
            if session.clock >= 0.2 - 1e-6:
                raise TaskDisabledException("disabled")

        session.on_sleep = cancel_after_progress
        settings = parse_settings({"Mode": "Record", "Record Name": "Cancelled"})
        result = record_route(
            session, SequenceVision([world()]), settings, self.folder,
            key_reader=lambda: ("W",), poll_seconds=0.1, inspect_interval=0.25,
        )
        self.assertTrue(result.saved)
        self.assertEqual(result.reason, "stopped")
        self.assertEqual(result.duration_ms, 200)


class TestPatrolVisionAndMessages(unittest.TestCase):
    def test_patrol_vision_classifies_world_combat_and_unknown_fail_closed(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        reference = frame.copy()
        with patch("src.patrol.vision.StreetVision.reference", return_value=reference), \
                patch("src.patrol.vision.battle_vision.find_combat_hud", return_value=None), \
                patch("src.patrol.vision.fight_icon.visible", return_value=False), \
                patch("src.patrol.vision.street_vision.read_ring", return_value=object()):
            observation = PatrolVision().inspect(frame)
        self.assertEqual(observation.state, STATE_WORLD)
        self.assertIsNotNone(observation.motion)
        self.assertEqual(observation.motion.shape, (MOTION_SIZE[1], MOTION_SIZE[0]))
        with patch("src.patrol.vision.StreetVision.reference", return_value=reference), \
                patch("src.patrol.vision.battle_vision.find_combat_hud", return_value=object()), \
                patch("src.patrol.vision.fight_icon.visible", return_value=False), \
                patch("src.patrol.vision.street_vision.read_ring", return_value=object()):
            self.assertEqual(PatrolVision().inspect(frame).state, STATE_COMBAT)
        with patch("src.patrol.vision.StreetVision.reference", return_value=reference), \
                patch("src.patrol.vision.battle_vision.find_combat_hud", return_value=None), \
                patch("src.patrol.vision.fight_icon.visible", return_value=True), \
                patch("src.patrol.vision.street_vision.read_ring", return_value=object()):
            self.assertEqual(PatrolVision().inspect(frame).state, STATE_COMBAT)
        with patch("src.patrol.vision.StreetVision.reference", return_value=reference), \
                patch("src.patrol.vision.battle_vision.find_combat_hud", return_value=None), \
                patch("src.patrol.vision.fight_icon.visible", return_value=False), \
                patch("src.patrol.vision.street_vision.read_ring", return_value=None):
            self.assertEqual(PatrolVision().inspect(frame).state, STATE_UNKNOWN)
        with patch("src.patrol.vision.StreetVision.reference", return_value=None):
            self.assertEqual(PatrolVision().inspect(frame).state, STATE_UNKNOWN)
        with patch("src.patrol.vision.StreetVision.reference", return_value=reference), \
                patch("src.patrol.vision.battle_vision.find_combat_hud", side_effect=RuntimeError("bad")), \
                patch("src.patrol.vision.fight_icon.visible", return_value=False):
            self.assertEqual(PatrolVision().inspect(frame).state, STATE_UNKNOWN)

    def test_motion_signature_and_scene_changed(self):
        black = np.zeros((1080, 1920, 3), dtype=np.uint8)
        white = np.full((1080, 1920, 3), 255, dtype=np.uint8)
        black_sig = motion_signature(black)
        white_sig = motion_signature(white)
        self.assertFalse(scene_changed(black_sig, motion_signature(black.copy())))
        self.assertTrue(scene_changed(black_sig, white_sig))
        self.assertTrue(scene_changed(None, black_sig))
        self.assertFalse(scene_changed(0, 0))
        self.assertTrue(scene_changed(0, 1))
        self.assertEqual(motion_signature(None), None)

    def test_messages_cover_saved_unsaved_recording_and_playback(self):
        saved = RecordResult(True, "Route", "limit", 1500, ())
        self.assertIn("Recording limit reached", record_message(saved))
        for reason, phrase in (
            ("stopped", "Recording stopped; saved route"),
            ("not_foreground", "lost foreground focus"),
            ("combat", "Combat detected"),
            ("unknown", "Could not confirm"),
            ("input_unavailable", "Could not read keyboard state"),
        ):
            with self.subTest(reason=reason):
                self.assertIn(
                    phrase,
                    record_message(RecordResult(True, "R", reason, 100, ())),
                )
        self.assertIn(
            "no route was saved",
            record_message(RecordResult(False, "R", "stopped")),
        )
        self.assertIn(
            "Encountered combat",
            play_message(PlaybackResult("encounter", 1, 0, 2)),
        )
        self.assertIn(
            "Patrol completed",
            play_message(PlaybackResult("completed", 2, 1, 0)),
        )


if __name__ == "__main__":
    unittest.main()
