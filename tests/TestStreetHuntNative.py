"""Native-frame evidence gate for the street hunt task.

The shipped calibration ships only *cropped* 1920x1080 glyph/combat
templates.  No native full-frame 16:9 game capture has been collected yet, so
every profile must stay ``verified: false``.  Packaged releases and source/dev
builds alike may trial the registered unverified profiles on 2304x1296,
1920x1080 and 1280x720 with an explicit warning; the trial never marks them
verified.  Unknown aspects, templates and unreadable frames still fail closed.
Rescaled or composited synthetic frames are never accepted as native evidence.
"""
from __future__ import annotations

import unittest
from unittest import mock

import cv2
import numpy as np

from src.input_guard import GuardDecision
from src.street_hunt.calibration import (
    CALIBRATION_FILE,
    STREET_TEMPLATES,
    TEMPLATE_ROOT,
    load_calibration,
    resolve_profile,
)
from src.street_hunt.model import HuntExit
from src.tasks.AutoStreetHuntTask import AutoStreetHuntTask

REGISTERED = ("2304x1296", "1920x1080", "1280x720")
NATIVE_REASON = "原生 16:9 实机整帧样本"


class StubStreetTask:
    """Only the BaseTask surface touched by the fail-closed run path.

    Any input attempt is recorded and fails the test; nothing may reach the
    game when the captured frame's profile is unverified.
    """

    def __init__(self, frame):
        self.config = {}
        self.enabled = True
        self.paused = False
        self.frame = frame
        self.last_error = None
        self.failures = []
        self.infos = []
        self.warnings = []
        self.logs = []
        self.input_calls = []

    # ForegroundSession / ForegroundTask surface
    def exit_is_set(self):
        return False

    def _is_foreground(self):
        return True

    def _input_guard_check(self):
        return GuardDecision.allow()

    def next_frame(self):
        return self.frame

    def sleep(self, seconds):
        pass

    # BaseTask logging surface
    def info_set(self, key, value):
        self.infos.append((key, value))

    def log_warning(self, message, notify=False):
        self.warnings.append(message)

    def log_info(self, message, notify=False):
        self.logs.append(message)

    def capture_failure(self, *args, **kwargs):
        pass

    def screenshot(self, *args, **kwargs):
        pass

    # Input surface: must never be touched on the fail-closed path
    def move_relative(self, *args, **kwargs):
        self.input_calls.append(("move", args, kwargs))

    def click_relative(self, *args, **kwargs):
        self.input_calls.append(("click", args, kwargs))

    def scroll_relative(self, *args, **kwargs):
        self.input_calls.append(("scroll", args, kwargs))

    def send_key(self, *args, **kwargs):
        self.input_calls.append(("key", args, kwargs))

    def send_key_down(self, *args, **kwargs):
        self.input_calls.append(("key_down", args, kwargs))

    def send_key_up(self, *args, **kwargs):
        self.input_calls.append(("key_up", args, kwargs))

    def mouse_down(self, *args, **kwargs):
        self.input_calls.append(("mouse_down", args, kwargs))

    def mouse_up(self, *args, **kwargs):
        self.input_calls.append(("mouse_up", args, kwargs))

    def _fail(self, message, code):
        self.last_error = message
        self.failures.append((code, message))
        return False


class _CaptureLogger:
    """ok.util.Logger.warning(self, message) accepts exactly one argument."""

    def __init__(self):
        self.warnings = []
        self.exceptions = []

    def warning(self, message):
        self.warnings.append(message)

    def exception(self, exc):
        self.exceptions.append(exc)


def _run_task(frame, *, flow=None):
    task = StubStreetTask(frame)
    # The unit suite runs from a source checkout (config.version == "dev").
    # Pin the packaged-release version here so these tests keep guarding the
    # released task's startup path.
    with mock.patch("src.config.version", "1.0.30"):
        if flow is None:
            result = AutoStreetHuntTask.run(task)
        else:
            import src.tasks.AutoStreetHuntTask as task_module

            logger = _CaptureLogger()
            task.logger_warnings = logger.warnings
            task.logger_exceptions = logger.exceptions
            with (
                mock.patch.object(task_module, "logger", logger),
                mock.patch.object(task_module, "StreetVision", return_value=object()),
                mock.patch.object(task_module, "StreetNavigator", return_value=object()),
                mock.patch.object(task_module, "StreetCombat", return_value=object()),
                mock.patch.object(task_module, "StreetHuntFlow", flow),
            ):
                result = task_module.AutoStreetHuntTask.run(task)
    return task, result


class _StopInFlow:
    def __init__(self, *args, **kwargs):
        self.entered = True

    def run(self):
        raise HuntExit("测试在进入流程后停止。")


class TestStreetHuntDevTrial(unittest.TestCase):
    """Dev opt-in must not turn the task's own unverified-profile warning into a crash."""

    def test_single_arg_warning_path_reaches_the_flow(self):
        import src.tasks.AutoStreetHuntTask as task_module

        class SingleArgLogger:
            # ok.util.Logger.warning(self, message) accepts exactly one argument.
            def warning(self, message):
                self.warnings.append(message)

            def exception(self, exc):
                self.exceptions.append(exc)

        logger = SingleArgLogger()
        logger.warnings = []
        logger.exceptions = []
        task = StubStreetTask(np.zeros((1080, 1920, 3), dtype=np.uint8))
        task.config = {"Claim Rewards": False}
        entered = []

        class DummyFlow:
            def __init__(self, *args, **kwargs):
                pass

            def run(self):
                entered.append(True)
                raise HuntExit("测试在进入流程后停止。")

        with (
            mock.patch("src.config.version", "dev"),
            mock.patch.object(task_module, "logger", logger),
            mock.patch.object(task_module, "StreetVision", return_value=object()),
            mock.patch.object(task_module, "StreetNavigator", return_value=object()),
            mock.patch.object(task_module, "StreetCombat", return_value=object()),
            mock.patch.object(task_module, "StreetHuntFlow", DummyFlow),
        ):
            result = task_module.AutoStreetHuntTask.run(task)

        self.assertFalse(result)
        self.assertEqual(entered, [True])
        self.assertEqual(logger.exceptions, [])
        self.assertEqual(len(logger.warnings), 1)
        self.assertIn("1920x1080", logger.warnings[0])
        self.assertIn("未验证", logger.warnings[0])
        self.assertNotIn("TypeError", task.last_error or "")
        self.assertIn("测试在进入流程后停止", task.last_error)


class TestStreetHuntNativeGate(unittest.TestCase):
    def test_shipped_assets_are_cropped_templates_with_no_native_full_frame(self):
        cal = load_calibration()
        self.assertEqual([p.name for p in cal.profiles], list(REGISTERED))
        self.assertEqual({p.name for p in cal.profiles if p.verified}, set())
        raw = CALIBRATION_FILE.read_text(encoding="utf-8")
        self.assertIn("No native full-frame", raw)
        self.assertNotIn('"verified": true', raw)
        for key, name in STREET_TEMPLATES.items():
            path = TEMPLATE_ROOT / name
            self.assertTrue(path.is_file(), path)
            image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_UNCHANGED)
            self.assertIsNotNone(image, key)
            # Native 16:9 full frames are at least 1280x720; these are crops.
            self.assertLess(max(image.shape[:2]), 200, f"{name}: {image.shape}")
        images = sorted(p for p in (TEMPLATE_ROOT.parent).rglob("*") if p.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp"})
        # Four glyph crops (STREET_TEMPLATES) + four combat icon crops read by
        # src.street_hunt.fight_icon; none is a native full-frame capture.
        self.assertEqual(len(images), 8)
        for path in images:
            image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_UNCHANGED)
            self.assertLess(max(image.shape[:2]), 200, path.name)

    def test_every_shipped_profile_and_16_10_fails_closed(self):
        cal = load_calibration()
        for w, h in ((2304, 1296), (1920, 1080), (1280, 720)):
            with self.assertRaises(HuntExit, msg=f"{w}x{h}") as ctx:
                resolve_profile(w, h, cal)
            message = str(ctx.exception)
            self.assertIn(NATIVE_REASON, message)
            self.assertIn("未发送任何输入", message)
            self.assertIn("未验证", message)
        for w, h in ((2304, 1440), (1920, 1200), (1280, 800), (1920, 1080 * 2)):
            with self.assertRaises(HuntExit, msg=f"{w}x{h}"):
                resolve_profile(w, h, cal)

    def test_native_sized_frames_start_unverified_release_trial_with_warning(self):
        for w, h in ((2304, 1296), (1920, 1080), (1280, 720)):
            frame = np.zeros((h, w, 3), np.uint8)
            task, result = _run_task(frame, flow=_StopInFlow)
            self.assertFalse(result, f"{w}x{h}")
            self.assertEqual(task.input_calls, [], f"{w}x{h}")
            self.assertEqual(len(task.failures), 1)
            code, message = task.failures[0]
            self.assertEqual(code, "street_hunt_exit")
            self.assertIn("测试在进入流程后停止", message)
            self.assertTrue(
                any("未验证" in warning and f"{w}x{h}" in warning
                    for warning in task.logger_warnings),
                task.logger_warnings,
            )

    def test_16_10_and_unknown_frames_fail_closed_without_input(self):
        for w, h in ((2304, 1440), (1920, 1200), (1728, 1080)):
            task, result = _run_task(np.zeros((h, w, 3), np.uint8))
            self.assertFalse(result, f"{w}x{h}")
            self.assertEqual(task.input_calls, [], f"{w}x{h}")
            self.assertTrue(task.failures)
            self.assertNotIn(NATIVE_REASON, task.failures[0][1])

    def test_blank_unknown_or_missing_capture_fails_closed(self):
        # No capture at all.
        task, result = _run_task(None)
        self.assertFalse(result)
        self.assertEqual(task.input_calls, [])
        self.assertTrue(task.failures)
        # An object that is not a frame is rejected by the session normaliser.
        task, result = _run_task(object())
        self.assertFalse(result)
        self.assertEqual(task.input_calls, [])
        code, message = task.failures[0]
        self.assertEqual(code, "street_hunt_exit")
        self.assertTrue(message)
        # A black frame on a registered profile enters the unverified trial
        # instead of being refused for missing native evidence; stopping on
        # unreadable screens is covered by the flow tests.
        task, result = _run_task(np.zeros((1080, 1920, 3), np.uint8), flow=_StopInFlow)
        self.assertFalse(result)
        self.assertEqual(task.input_calls, [])
        self.assertTrue(task.failures)
        self.assertTrue(any("未验证" in warning for warning in task.logger_warnings))


if __name__ == "__main__":
    unittest.main()
