"""Targeted tests for transient frame retry and returned_home header guard."""
from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np

from src.hotel.adapter import HotelSession
from src.hotel import vision as hotel_vision


class HotelSessionFrameRetryTests(unittest.TestCase):
    def _make_session(self, frames, *, stopped_after=None):
        calls = {"count": 0}
        def next_frame():
            idx = calls["count"]
            calls["count"] += 1
            return frames[idx] if idx < len(frames) else None
        task = SimpleNamespace(
            next_frame=next_frame,
            enabled=True,
            exit_is_set=lambda: stopped_after is not None and calls["count"] >= stopped_after,
            _is_foreground=lambda: True,
            _input_guard_check=lambda: (True, "", ""),
            sleep=Mock(),
        )
        session = HotelSession(task)
        session._ensure_running = Mock()
        session.sleep = Mock()
        return session, calls

    def test_retries_transient_none_then_returns_normalized_frame(self):
        good = np.zeros((1080, 1920, 3), dtype=np.uint8)
        session, calls = self._make_session([None, None, good])
        out = session.screen()
        self.assertEqual(out.shape[:2], (1080, 1920))
        self.assertEqual(calls["count"], 3)
        self.assertIsNotNone(session._frame_geometry)
        self.assertEqual(session.sleep.call_count, 2)

    def test_exhausts_bounded_retries_on_persistent_none(self):
        session, calls = self._make_session([])
        with self.assertRaisesRegex(RuntimeError, "未捕获到游戏画面"):
            session.screen()
        self.assertEqual(calls["count"], HotelSession.FRAME_RETRY_ATTEMPTS)

    def test_stops_immediately_without_sleeping_when_cancelled(self):
        session, calls = self._make_session([None, None], stopped_after=1)
        with self.assertRaisesRegex(RuntimeError, "停止"):
            session.screen()
        self.assertEqual(calls["count"], 1)
        session.sleep.assert_not_called()

    def test_rejects_non_16_9_immediately_without_retry(self):
        bad = np.zeros((1200, 1920, 3), dtype=np.uint8)
        session, calls = self._make_session([bad])
        with self.assertRaisesRegex(RuntimeError, "16:9"):
            session.screen()
        self.assertEqual(calls["count"], 1)
        session.sleep.assert_not_called()


class HotelReturnedHomeHeaderTests(unittest.TestCase):
    def test_excludes_training_panel_header(self):
        view = Mock(text_scale=1.0)
        view.text.side_effect = lambda region, scale=1.0: (
            "待办事项希尔伯特旅馆" if region == hotel_vision.HEADER else ""
        )
        self.assertFalse(hotel_vision.returned_home(view))

    def test_header_whitespace_split_handles_todo_and_hotel_titles(self):
        for header, expected in (
            ("待 办 事 项\n希尔伯特 旅馆", False),
            ("希尔伯特 旅馆", True),
            ("希尔伯特\n旅馆", True),
        ):
            with self.subTest(header=header):
                view = Mock(text_scale=1.0)
                view.text.side_effect = lambda region, scale=1.0, h=header: (
                    h if region == hotel_vision.HEADER else ""
                )
                self.assertIs(hotel_vision.returned_home(view), expected)


if __name__ == "__main__":
    unittest.main()
