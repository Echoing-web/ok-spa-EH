"""Offline tests for the hotel's measured door-search sweep (no real input)."""
from __future__ import annotations

import unittest
from unittest.mock import patch

import cv2
import numpy as np

import src.hotel.engine as hotel_engine
from src.hotel.engine import HotelAction, HotelEngine
from src.hotel.sweep import SweepTracker
from tests.TestHotel import FakeSession, room_view

ROOM = (3, 12)
CIRCLE_PIXELS = 5600


class Camera:
    """A synthetic round room: gain is this player's pixels per count."""

    CIRCUMFERENCE = CIRCLE_PIXELS

    def __init__(self, gain):
        rng = np.random.default_rng(7)
        noise = rng.integers(
            0, 256, (45, self.CIRCUMFERENCE // 24 + 1), np.uint8)
        self.wall = cv2.resize(
            noise, (self.CIRCUMFERENCE, 1080), interpolation=cv2.INTER_CUBIC)
        self.gain = gain
        self.x = 0.0
        self.turned = 0.0

    def turn(self, counts):
        self.x += counts * self.gain
        self.turned += counts * self.gain

    def frame(self):
        columns = (np.arange(1920) + round(self.x)) % self.CIRCUMFERENCE
        return cv2.cvtColor(self.wall[:, columns], cv2.COLOR_GRAY2BGR)


class CameraSession(FakeSession):
    def __init__(self, camera):
        super().__init__()
        self.camera = camera

    def screen(self):
        return self.camera.frame()


class TestSweepTracker(unittest.TestCase):
    def test_a_full_circle_is_detected_only_after_closing_it(self):
        camera = Camera(0.1)
        tracker = SweepTracker()
        self.assertFalse(tracker.readable)
        self.assertTrue(tracker.observe(camera.frame()))
        self.assertTrue(tracker.readable)
        closed_at = None
        for index in range(1, 80):
            camera.x += 180
            self.assertTrue(tracker.observe(camera.frame(), turned=1800))
            if tracker.complete:
                closed_at = index
                break
        self.assertIsNotNone(closed_at)
        self.assertGreaterEqual(camera.x, CIRCLE_PIXELS - 1000)
        self.assertLessEqual(camera.x, CIRCLE_PIXELS + 600)

    def test_turning_back_to_the_start_is_not_a_circle(self):
        camera = Camera(0.1)
        tracker = SweepTracker()
        tracker.observe(camera.frame())
        for _ in range(12):
            camera.x += 180
            self.assertTrue(tracker.observe(camera.frame(), turned=1800))
        for _ in range(12):
            camera.x -= 180
            self.assertTrue(tracker.observe(camera.frame(), turned=-1800))
        self.assertFalse(tracker.complete)
        self.assertLess(abs(tracker.travel), 200)

    def test_a_skipped_part_of_the_room_restarts_the_circle(self):
        camera = Camera(0.1)
        tracker = SweepTracker()
        tracker.observe(camera.frame())
        for _ in range(13):
            camera.x += 180
            self.assertTrue(tracker.observe(camera.frame(), turned=1800))
        camera.x += 3000
        self.assertFalse(tracker.observe(camera.frame(), turned=1800))
        self.assertEqual(tracker.travel, 0)
        self.assertTrue(tracker.readable)
        for _ in range(13):
            camera.x += 180
            self.assertTrue(tracker.observe(camera.frame(), turned=1800))
        self.assertFalse(tracker.complete)

    def test_one_unreadable_frame_can_be_retried_without_losing_the_circle(self):
        camera = Camera(0.1)
        tracker = SweepTracker()
        for _ in range(3):
            self.assertTrue(tracker.observe(camera.frame()))
            camera.x += 180
        travel = tracker.travel
        blank = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertFalse(tracker.observe(blank, final=False))
        self.assertTrue(tracker.observe(camera.frame()))
        self.assertGreater(tracker.travel, travel)

    def test_an_unreadable_picture_marks_the_tracker_unreadable(self):
        tracker = SweepTracker()
        blank = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertFalse(tracker.observe(blank))
        self.assertFalse(tracker.readable)
        self.assertFalse(tracker.tracking)


class TestHotelSweep(unittest.TestCase):
    def _engine(self, session, view=None):
        engine = HotelEngine(
            session, mode="lowest",
            reader=lambda frame: view or room_view(3, 12, "I"),
            hit_factory=lambda f: None, resume=True,
        )
        engine.last_progress = ROOM
        return engine

    def _sweep_until_recovery(self, engine, turn, limit=80):
        looks = 0
        with patch.object(hotel_engine, "turn_view", side_effect=turn):
            while looks < limit:
                action = engine._search_turn_action(
                    ROOM, "寻找战斗门", engine.clock())
                if action.kind != "turn":
                    return looks, action
                looks += 1
                engine._execute(action)
                engine.session.time += 2.9  # reading the labels
        self.fail("the sweep never ended")

    def test_every_sensitivity_turns_one_full_circle(self):
        for gain in (0.06, 1.5):
            with self.subTest(gain=gain):
                camera = Camera(gain)
                engine = self._engine(CameraSession(camera))

                def turn(task, session, guard, direction, feature, step):
                    camera.turn(step)

                _looks, action = self._sweep_until_recovery(engine, turn)
                self.assertEqual(action.key, "esc")
                self.assertGreaterEqual(camera.turned, CIRCLE_PIXELS - 1000)
                self.assertLess(camera.turned, CIRCLE_PIXELS * 1.6)
                self.assertTrue(any("已转满一圈" in m for m in engine.session.logs))

    def test_low_sensitivity_gets_the_tracked_deadline_to_close_the_circle(self):
        camera = Camera(0.02)
        engine = self._engine(CameraSession(camera))

        def turn(task, session, guard, direction, feature, step):
            camera.turn(step)

        _looks, action = self._sweep_until_recovery(engine, turn)
        self.assertEqual(action.key, "esc")
        self.assertGreater(engine.clock(), 45.0)
        self.assertGreaterEqual(camera.turned, CIRCLE_PIXELS - 1000)
        self.assertLess(camera.turned, CIRCLE_PIXELS * 1.6)
        self.assertTrue(any("已转满一圈" in m for m in engine.session.logs))

    def test_thirty_seconds_without_a_circle_does_not_leave_the_room(self):
        camera = Camera(0.02)
        engine = self._engine(CameraSession(camera))

        def turn(task, session, guard, direction, feature, step):
            camera.turn(step)

        with patch.object(hotel_engine, "turn_view", side_effect=turn):
            while engine.clock() < 40:
                action = engine._search_turn_action(
                    ROOM, "寻找战斗门", engine.clock())
                self.assertEqual(action.kind, "turn")
                engine._execute(action)
                engine.session.time += 2.9
        self.assertLess(camera.turned, CIRCLE_PIXELS)
        self.assertTrue(
            engine._sweep is not None
            and engine._sweep.readable
            and engine._sweep.tracking
            and not engine._sweep.complete
        )

    def test_unreadable_picture_still_ends_at_the_safety_limit(self):
        engine = self._engine(FakeSession())
        with patch.object(
            hotel_engine, "SEARCH_RECOVERY_TIMEOUT_SECONDS", 20.0,
        ):
            _looks, action = self._sweep_until_recovery(
                engine, lambda *args, **kwargs: None)
        self.assertEqual(action.key, "esc")
        self.assertGreaterEqual(engine.clock(), 20.0)
        self.assertTrue(any("无法确认转满一圈" in m for m in engine.session.logs))

    def test_finding_a_target_forgets_the_sweep(self):
        camera = Camera(0.1)
        engine = self._engine(CameraSession(camera))
        with patch.object(
            hotel_engine, "turn_view",
            side_effect=lambda *a, step, **k: camera.turn(step),
        ):
            engine._execute(
                engine._search_turn_action(ROOM, "寻找战斗门", 0.0))
            self.assertIsNotNone(engine._sweep)
            engine._execute(
                HotelAction("turn", "对准战斗门", key="right", step=100))
        self.assertIsNone(engine._sweep)

    def test_a_known_step_does_not_use_the_blind_sweep(self):
        camera = Camera(0.1)
        engine = self._engine(CameraSession(camera))
        with patch.object(
            hotel_engine, "turn_view",
            side_effect=lambda *a, step, **k: camera.turn(step),
        ) as turn:
            engine._execute(
                HotelAction("turn", "对准战斗门", key="right", step=100))
        turn.assert_called_once()
        self.assertIsNone(engine._sweep)


if __name__ == "__main__":
    unittest.main()
