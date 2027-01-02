"""Offline tests for letterbox detection and coordinate mapping."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from src import frame_geometry
from src.frame_geometry import (
    ClientFrame,
    FrameGeometry,
    client_area,
    detect_letterbox,
    geometry_of,
    infer_title_bar_rect,
    map_reference_point,
    resize_reference,
    window_chrome_insets,
)
from src.daily_rewards import TaskRewardsSession
from src.foreground_session import ForegroundSession


def frame_with_bars(width=1280, height=800, top=40, bottom=40, left=0, right=0, value=80):
    frame = np.zeros((height, width, 3), dtype=np.uint8)
    frame[top:height - bottom, left:width - right] = value
    return frame


class TestLetterbox(unittest.TestCase):
    def test_detect_and_crop_top_bottom_bars(self):
        frame = frame_with_bars()
        self.assertEqual(detect_letterbox(frame), (0, 40, 1280, 760))
        cropped = client_area(frame)
        self.assertEqual(cropped.shape, (720, 1280, 3))
        geometry = geometry_of(cropped)
        self.assertEqual(geometry, FrameGeometry((1280, 800), (0, 40, 1280, 760)))

    def test_detect_side_and_combined_bars(self):
        side = frame_with_bars(1600, 720, top=0, bottom=0, left=160, right=160)
        self.assertEqual(detect_letterbox(side), (160, 0, 1440, 720))
        self.assertEqual(client_area(side).shape, (720, 1280, 3))
        both = frame_with_bars(1440, 840, top=60, bottom=60, left=80, right=80)
        self.assertEqual(client_area(both).shape, (720, 1280, 3))
        self.assertEqual(geometry_of(client_area(both)).content_rect, (80, 60, 1360, 780))

    def test_rejects_all_dark_or_non_16_9_content(self):
        for frame in (
            np.zeros((800, 1280, 3), dtype=np.uint8),
            frame_with_bars(1280, 800, top=0, bottom=0),
            frame_with_bars(1280, 800, top=40, bottom=40, left=100, right=100),
        ):
            with self.subTest(shape=frame.shape):
                with self.assertRaises(ValueError):
                    client_area(frame)

    def test_resize_reference_preserves_geometry(self):
        cropped = client_area(frame_with_bars())
        resized = resize_reference(cropped, (1920, 1080))
        self.assertIsInstance(resized, ClientFrame)
        self.assertEqual(geometry_of(resized), geometry_of(cropped))

    def test_map_reference_point(self):
        self.assertEqual(map_reference_point(960, 540, (1920, 1080), None), (0.5, 0.5))
        geometry = FrameGeometry((1280, 800), (0, 40, 1280, 760))
        rx, ry = map_reference_point(640, 0, (1280, 720), geometry)
        self.assertAlmostEqual(rx, 0.5)
        self.assertAlmostEqual(ry, 0.05)
        rx, ry = map_reference_point(640, 720, (1280, 720), geometry)
        self.assertAlmostEqual(ry, 0.95)


class TestGeometryAwareClicks(unittest.TestCase):
    def test_foreground_session_maps_click_into_letterbox_content(self):
        class Session(ForegroundSession):
            EXIT_ERROR = RuntimeError

            def _normalize_frame(self, frame):
                return resize_reference(client_area(frame), (1920, 1080))

        task = Mock()
        task.exit_is_set.return_value = False
        task._is_foreground.return_value = True
        task.next_frame.return_value = frame_with_bars()
        session = Session(task)
        session.screen()
        session.click(960, 0)
        rx, ry = task.click_relative.call_args.args
        self.assertAlmostEqual(rx, 0.5)
        self.assertAlmostEqual(ry, 40 / 800)

    def test_task_rewards_session_maps_click_and_scroll(self):
        task = Mock()
        task.exit_is_set.return_value = False
        task._is_foreground.return_value = True
        session = TaskRewardsSession(task)
        session.set_frame_geometry(FrameGeometry((1280, 800), (0, 40, 1280, 760)))
        session.click(640, 0)
        task.move_relative.assert_called_once()
        rx, ry = task.move_relative.call_args.args
        self.assertAlmostEqual(rx, 0.5)
        self.assertAlmostEqual(ry, 0.05)
        task.click_relative.assert_called_once()
        self.assertAlmostEqual(task.click_relative.call_args.args[1], 0.05)
        session.scroll(640, 720, 3)
        sx, sy = task.scroll_relative.call_args.args[:2]
        self.assertAlmostEqual(sy, 0.95)

    def test_training_raw_point_respects_letterbox_geometry(self):
        from src.foreground_click import normalized_to_raw_point
        geometry = FrameGeometry((1280, 800), (0, 40, 1280, 760))
        x, y = normalized_to_raw_point((960, 0), (800, 1280), geometry)
        self.assertAlmostEqual(x, 640)
        self.assertAlmostEqual(y, 40)
        x, y = normalized_to_raw_point((960, 1080), (800, 1280), geometry)
        self.assertAlmostEqual(y, 760)


class TestDynamicTitleBarGeometry(unittest.TestCase):
    def test_legacy_1924x1134_preserved(self):
        frame = np.full((1134, 1924, 3), 100, dtype=np.uint8)
        cropped = client_area(frame, inset_sides=True)
        self.assertEqual(cropped.shape, (1080, 1920, 3))
        self.assertEqual(geometry_of(cropped), FrameGeometry((1920, 1080), (0, 0, 1920, 1080)))
        cropped_full = client_area(frame, inset_sides=False)
        self.assertEqual(cropped_full.shape, (1080, 1924, 3))
        self.assertEqual(geometry_of(cropped_full), FrameGeometry((1924, 1080), (0, 0, 1924, 1080)))

    def test_2560x1440_125pct_dpi_full_window_capture_cropped(self):
        # 2560x1440 client + 65px title bar + 2px left/right/bottom border
        frame = np.full((1509, 2564, 3), 120, dtype=np.uint8)
        cropped = client_area(frame, inset_sides=True)
        h, w = cropped.shape[:2]
        self.assertAlmostEqual(w / h, 16 / 9, delta=0.015)
        geo = geometry_of(cropped)
        self.assertEqual(geo.client_size, (2564, 1509))
        self.assertGreater(geo.content_rect[1], 0)

        # Borderless-sides title bar at 2560x1440: 2560x1490
        no_border = np.full((1490, 2560, 3), 120, dtype=np.uint8)
        cropped2 = client_area(no_border)
        self.assertEqual(cropped2.shape, (1440, 2560, 3))
        self.assertEqual(geometry_of(cropped2), FrameGeometry((2560, 1490), (0, 50, 2560, 1490)))

    def test_explicit_chrome_insets_take_priority(self):
        frame = np.full((1500, 2576, 3), 100, dtype=np.uint8)
        rect = infer_title_bar_rect(2576, 1500, chrome_insets=(8, 52, 8, 8), inset_sides=True)
        self.assertEqual(rect, (8, 52, 2568, 1492))
        cropped = client_area(frame, inset_sides=True, chrome_insets=(8, 52, 8, 8))
        self.assertEqual(cropped.shape, (1440, 2560, 3))
        self.assertEqual(geometry_of(cropped), FrameGeometry((2576, 1500), (8, 52, 2568, 1492)))

    def test_observed_live_767x1298_window_frame_cropped_to_720x1280(self):
        # Observed SilverPalace window at 2560x1440 @ 125% DPI: client 1280x720,
        # window 1298x767, insets (L=9, T=38, R=9, B=9).
        frame = np.full((767, 1298, 3), 110, dtype=np.uint8)
        cropped_exact = client_area(frame, inset_sides=True, chrome_insets=(9, 38, 9, 9))
        self.assertEqual(cropped_exact.shape, (720, 1280, 3))
        self.assertEqual(geometry_of(cropped_exact), FrameGeometry((1298, 767), (9, 38, 1289, 758)))

        # Even without hwnd/chrome_insets, heuristic fallback handles 767x1298 without raising.
        cropped_auto = client_area(frame, inset_sides=True)
        h, w = cropped_auto.shape[:2]
        self.assertAlmostEqual(w / h, 16 / 9, delta=0.015)

    def test_inset_sides_false_rejects_out_of_tolerance_wide_side_insets(self):
        # 1298x767 with L=9, R=9 -> keeping full width 1298 over height 720 gives
        # aspect 1.8028 (diff 0.025 > 0.015), so inset_sides=False must skip it.
        self.assertIsNone(
            infer_title_bar_rect(1298, 767, chrome_insets=(9, 38, 9, 9), inset_sides=False)
        )
        frame = np.full((767, 1298, 3), 110, dtype=np.uint8)
        with self.assertRaises(ValueError):
            client_area(frame, inset_sides=False, chrome_insets=(9, 38, 9, 9))

    def test_16x10_frame_is_still_rejected_as_non_16x9(self):
        for shape in ((800, 1280, 3), (1440, 2304, 3)):
            with self.subTest(shape=shape):
                with self.assertRaises(ValueError):
                    client_area(np.full(shape, 80, dtype=np.uint8))

    def test_window_chrome_insets_mocked_win32_and_non_windows(self):
        class FakeGui:
            @staticmethod
            def IsWindow(hwnd):
                return hwnd == 123

            @staticmethod
            def GetWindowRect(hwnd):
                return (100, 50, 2676, 1550)

            @staticmethod
            def GetClientRect(hwnd):
                return (0, 0, 2560, 1440)

            @staticmethod
            def ClientToScreen(hwnd, pt):
                return (108, 102)

        with (
            patch.object(frame_geometry, "os", SimpleNamespace(name="nt")),
            patch.dict("sys.modules", {"win32gui": FakeGui}),
        ):
            self.assertEqual(window_chrome_insets(123), (8, 52, 8, 8))
            self.assertIsNone(window_chrome_insets(0))

        with (
            patch.object(frame_geometry, "os", SimpleNamespace(name="posix")),
            patch.dict("sys.modules", {"win32gui": FakeGui}),
        ):
            self.assertIsNone(window_chrome_insets(123))


if __name__ == "__main__":
    unittest.main()
