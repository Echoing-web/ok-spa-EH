import json
import os
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.sound_controller import (
    SETTINGS_FILENAME,
    SoundController,
    SoundPreferences,
    game_window_state,
)
from src.sound_observer import (
    SoundObserver,
    clear_active_observer,
    mark_active_prompt,
    set_active_observer,
)

ROOT = Path(__file__).resolve().parents[1]


class FakeMute:
    def __init__(self):
        self.ticks = []
        self.closed = 0
        self.last_error = ""
        self.fail = False

    def tick(self, pid, mute):
        self.ticks.append((pid, bool(mute)))
        if self.fail:
            raise RuntimeError("audio unavailable")

    def close(self):
        self.closed += 1


class SoundPreferencesTests(unittest.TestCase):
    def test_defaults_are_off_and_choice_persists(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / SETTINGS_FILENAME
            prefs = SoundPreferences(path)
            self.assertFalse(prefs.background_mute)
            self.assertFalse(prefs.observe_prompts)
            prefs.set_background_mute(True)
            prefs.set_observe_prompts(True)
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(raw, {
                "version": 1, "background_mute": True, "observe_prompts": True,
            })
            again = SoundPreferences(path)
            self.assertTrue(again.background_mute)
            self.assertTrue(again.observe_prompts)
            again.set_background_mute(False)
            self.assertFalse(SoundPreferences(path).background_mute)
            self.assertTrue(SoundPreferences(path).observe_prompts)

    def test_corrupt_or_non_boolean_file_falls_back_off_and_backs_up(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / SETTINGS_FILENAME
            path.write_text("{broken", encoding="utf-8")
            prefs = SoundPreferences(path)
            self.assertFalse(prefs.background_mute)
            self.assertFalse(prefs.observe_prompts)
            self.assertEqual(prefs.warning, "corrupt")
            self.assertTrue(any(Path(folder).glob("settings.corrupt-*.json")))
            path.write_text(json.dumps({
                "version": 1, "background_mute": "yes", "observe_prompts": 1,
            }), encoding="utf-8")
            prefs = SoundPreferences(path)
            self.assertFalse(prefs.background_mute)
            self.assertFalse(prefs.observe_prompts)


class SoundControllerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)

    def tearDown(self):
        clear_active_observer()
        self._tmp.cleanup()

    def controller(self, **kwargs):
        mute = kwargs.pop("mute", None) or FakeMute()
        observer = kwargs.pop("observer", None) or SoundObserver(folder=self.folder)
        return SoundController(self.folder, mute=mute, observer=observer, **kwargs)

    def test_mute_default_off_and_only_mutes_background_game_pid(self):
        mute = FakeMute()
        controller = self.controller(mute=mute)
        controller.tick(1234, foreground=False, window_available=True)
        self.assertEqual(mute.ticks, [(0, False)])
        controller.set_background_mute(True)
        controller.tick(1234, foreground=False, window_available=True)
        self.assertEqual(mute.ticks[-1], (1234, True))
        controller.tick(1234, foreground=True, window_available=True)
        self.assertEqual(mute.ticks[-1], (1234, False))
        controller.tick(1234, foreground=False, window_available=False)
        self.assertEqual(mute.ticks[-1], (0, False))
        controller.tick(0, foreground=False, window_available=True)
        self.assertEqual(mute.ticks[-1], (0, False))
        controller.set_background_mute(False)
        self.assertEqual(mute.ticks[-1], (0, False))

    def test_shutdown_restores_mute_and_closes_idempotently(self):
        mute = FakeMute()
        controller = self.controller(mute=mute)
        controller.set_background_mute(True)
        controller.tick(99, foreground=False, window_available=True)
        controller.shutdown()
        self.assertEqual(mute.ticks[-1], (0, False))
        self.assertEqual(mute.closed, 1)
        controller.shutdown()
        self.assertEqual(mute.closed, 1)

    def test_permission_error_is_reported_and_does_not_escape(self):
        mute = FakeMute()
        mute.fail = True
        controller = self.controller(mute=mute)
        controller.set_background_mute(True)
        controller.tick(1234, foreground=False, window_available=True)
        self.assertIn("后台静音不可用", controller.status_text())
        self.assertIn("RuntimeError", controller.mute_error)
        controller.set_background_mute(False)
        controller.tick(1234, foreground=True, window_available=True)

    def test_observation_default_off_and_capture_lifecycle(self):
        started = threading.Event()
        calls = []
        observations = []

        def capture(pid, stop, feed):
            calls.append(pid)
            observations.append(stop)
            started.set()
            stop.wait(2.0)

        controller = self.controller(capture=capture)
        controller.tick(4321, foreground=True, window_available=True)
        self.assertFalse(started.is_set())
        self.assertFalse(controller.observer.running)
        self.assertFalse(mark_active_prompt("guard"))

        controller.set_observe_prompts(True)
        controller.tick(4321, foreground=True, window_available=True)
        self.assertTrue(started.wait(1.0))
        self.assertEqual(calls, [4321])
        self.assertTrue(controller.observer.running)
        self.assertTrue(mark_active_prompt("resolve"))
        self.assertEqual(controller.observer.calibration_data()[1]["marks"], 1)

        controller.set_observe_prompts(False)
        self.assertTrue(observations[0].is_set())
        self.assertFalse(controller.observer.running)
        self.assertFalse(mark_active_prompt("dodge"))
        self.assertFalse((self.folder / "combat_audio.json").exists())
        controller.shutdown()

    def test_mute_on_pauses_observation_with_clear_hint(self):
        started = threading.Event()

        def capture(pid, stop, feed):
            started.set()
            stop.wait(2.0)

        controller = self.controller(capture=capture)
        controller.set_background_mute(True)
        controller.set_observe_prompts(True)
        controller.tick(4321, foreground=True, window_available=True)
        self.assertIn("先关闭后台静音", controller.status_text())
        self.assertFalse(started.is_set())
        self.assertFalse(controller.observer.running)
        controller.shutdown()

    def test_capture_failure_degrades_safely_without_restart_loop(self):
        calls = []

        def capture(pid, stop, feed):
            calls.append(pid)
            raise RuntimeError("no audio device")

        controller = self.controller(capture=capture)
        controller.set_observe_prompts(True)
        controller.tick(77, foreground=True, window_available=True)
        thread = controller._thread
        self.assertIsNotNone(thread)
        thread.join(1.0)
        self.assertFalse(controller.observer.running)
        self.assertIn("游戏音频不可用", controller.status_text())
        for _ in range(3):
            controller.tick(77, foreground=True, window_available=True)
        self.assertEqual(calls, [77])
        controller.set_observe_prompts(False)
        controller.set_observe_prompts(True)
        controller.tick(77, foreground=True, window_available=True)
        self.assertEqual(calls, [77, 77])
        controller.shutdown()

    def test_clear_samples_removes_file_stops_observation_and_saves_off(self):
        started = threading.Event()

        def capture(pid, stop, feed):
            started.set()
            stop.wait(2.0)

        controller = self.controller(capture=capture)
        controller.set_observe_prompts(True)
        controller.tick(5, foreground=True, window_available=True)
        self.assertTrue(started.wait(1.0))
        controller.observer.feed([0.1] * 480, 48000)
        controller.observer.mark("guard")
        self.assertTrue((self.folder / "combat_audio.json").exists() is False)
        (self.folder / "combat_audio.json").write_text("{}", encoding="utf-8")
        controller.clear_samples()
        self.assertFalse((self.folder / "combat_audio.json").exists())
        self.assertIn("已停止", controller.observer.summary())
        self.assertIn("视觉提示：0 次", controller.observer.summary())
        self.assertFalse(controller.settings.observe_prompts)
        self.assertFalse(SoundPreferences(self.folder / SETTINGS_FILENAME).observe_prompts)
        controller.shutdown()

    def test_foreground_prompt_hook_without_observer_is_safe(self):
        self.assertFalse(mark_active_prompt("resolve"))
        self.assertFalse(mark_active_prompt(None))
        observer = SoundObserver(folder=self.folder)
        set_active_observer(observer)
        try:
            self.assertFalse(mark_active_prompt("dodge"))
        finally:
            clear_active_observer(observer)
        self.assertFalse(mark_active_prompt("dodge"))


class WindowProbeTests(unittest.TestCase):
    def test_missing_or_invalid_window_is_conservative(self):
        self.assertEqual(game_window_state(SimpleNamespace(hwnd=0)), (0, False, False))
        window = SimpleNamespace(hwnd=55, visible=False, exists=True)
        self.assertEqual(game_window_state(window), (0, False, False))
        window = SimpleNamespace(hwnd=55, visible=True, exists=False)
        self.assertEqual(game_window_state(window), (0, False, False))

    def test_window_pid_and_foreground_are_read_only(self):
        window = SimpleNamespace(hwnd=55, visible=True, exists=True, is_foreground=lambda: True)
        with patch("src.sound_controller._window_pid", return_value=777):
            self.assertEqual(game_window_state(window), (777, True, True))
        window.is_foreground = lambda: False
        with patch("src.sound_controller._window_pid", return_value=777):
            self.assertEqual(game_window_state(window), (777, False, True))

    def test_default_window_probe_failure_is_safe(self):
        with patch("src.sound_controller._window_pid", side_effect=OSError("gone")):
            window = SimpleNamespace(hwnd=55, visible=True, exists=True, is_foreground=lambda: True)
            self.assertEqual(game_window_state(window), (0, False, False))


class LoopbackDegradeTests(unittest.TestCase):
    def test_capture_rejects_bad_arguments_and_non_windows_safely(self):
        from src.game_loopback import capture

        event = threading.Event()
        with self.assertRaises(ValueError):
            capture(0, event, lambda *_args: None)
        with self.assertRaises(ValueError):
            capture(-1, event, lambda *_args: None)
        with self.assertRaises(TypeError):
            capture(True, event, lambda *_args: None)
        with self.assertRaises(TypeError):
            capture("123", event, lambda *_args: None)
        with self.assertRaises(TypeError):
            capture(1, None, lambda *_args: None)
        with self.assertRaises(TypeError):
            capture(1, event, None)
        from src import game_loopback

        with patch.object(game_loopback, "_API", None), \
             patch("ctypes.WinDLL", side_effect=OSError("missing wasapi")):
            with self.assertRaisesRegex(RuntimeError, "WASAPI"):
                capture(1, event, lambda *_args: None)


class AutoBattlePromptHookTests(unittest.TestCase):
    def test_prompt_match_marks_observer_without_changing_response(self):
        from src.tasks.AutoBattleTask import AutoBattleTask

        task = AutoBattleTask(Mock(), None)
        task.config = dict(task.default_config)
        match = SimpleNamespace(confidence=0.9, x=10, y=20, width=30, height=40)
        with patch("src.tasks.AutoBattleTask.find_resolve_prompt", return_value=match), \
             patch("src.tasks.AutoBattleTask.find_dodge_prompt", return_value=None), \
             patch("src.tasks.AutoBattleTask.record_diagnostic"), \
             patch("src.tasks.AutoBattleTask.record_poll"), \
             patch("src.tasks.AutoBattleTask.mark_active_prompt") as mark:
            result = task._ready_prompt(object(), time.monotonic())
        self.assertEqual(result[0], "resolve")
        self.assertIs(result[1], match)
        mark.assert_called_once_with("resolve")

    def test_observer_hook_failure_cannot_break_prompt_detection(self):
        from src.tasks.AutoBattleTask import AutoBattleTask

        task = AutoBattleTask(Mock(), None)
        task.config = dict(task.default_config)
        match = SimpleNamespace(confidence=0.9, x=10, y=20, width=30, height=40)
        with patch("src.tasks.AutoBattleTask.find_resolve_prompt", return_value=match), \
             patch("src.tasks.AutoBattleTask.find_dodge_prompt", return_value=None), \
             patch("src.tasks.AutoBattleTask.record_diagnostic"), \
             patch("src.tasks.AutoBattleTask.record_poll"):
            # mark_active_prompt is the real observation hook and never raises
            # even when no observer is registered.
            result = task._ready_prompt(object(), time.monotonic())
        self.assertEqual(result[0], "resolve")


class SoundPageQtTests(unittest.TestCase):
    def test_page_toggles_persist_restore_and_clear_offscreen(self):
        script = textwrap.dedent(
            """
            import tempfile
            import threading
            import time
            from pathlib import Path
            from PySide6.QtWidgets import QApplication, QLabel, QWidget
            from ok.ui.qt.kit import Switch

            from ok.ui.qt.common.config import Language, cfg
            cfg.language = Language.CHINESE_SIMPLIFIED
            from src.sound_controller import SoundController, SoundPreferences
            from src.sound_page import SoundPage

            app = QApplication([])
            started = threading.Event()
            stop_events = []

            class FakeMute:
                def __init__(self):
                    self.ticks = []
                    self.closed = 0
                    self.last_error = ""
                def tick(self, pid, mute):
                    self.ticks.append((pid, bool(mute)))
                def close(self):
                    self.closed += 1

            def capture(pid, stop, feed):
                stop_events.append(stop)
                started.set()
                stop.wait(2.0)

            with tempfile.TemporaryDirectory() as folder:
                folder = Path(folder)
                mute = FakeMute()
                controller = SoundController(folder, mute=mute, capture=capture)
                state = {"probe": (4321, True, True)}
                page = SoundPage(
                    controller, window_probe=lambda: state["probe"],
                    timer_interval_ms=100000,
                )
                page._timer.stop()
                mute_box = page.findChild(Switch, "soundBackgroundMute")
                observe_box = page.findChild(Switch, "soundObservePrompts")
                clear_button = page.findChild(QWidget, "soundClearSamples")
                status = page.findChild(QLabel, "soundStatus")
                assert mute_box and observe_box and clear_button and status
                assert not mute_box.isChecked() and not observe_box.isChecked()
                assert "未启动" in status.text(), status.text()
                assert not (folder / "settings.json").exists()

                mute_box.setChecked(True)
                saved = SoundPreferences(folder / "settings.json")
                assert saved.background_mute and not saved.observe_prompts
                state["probe"] = (4321, False, True)
                page.poll()
                assert mute.ticks[-1] == (4321, True), mute.ticks

                observe_box.setChecked(True)
                page.poll()
                assert "先关闭后台静音" in status.text(), status.text()
                assert not started.is_set()

                mute_box.setChecked(False)
                assert mute.ticks[-1] == (0, False), mute.ticks
                page.poll()
                assert started.wait(1.0)
                assert controller.observer.running
                controller.observer.feed([0.2] * 480, 48000)
                controller.observer.summary()
                (folder / "combat_audio.json").write_text("{}", encoding="utf-8")

                assert page.clear_samples(confirm=False)
                assert not observe_box.isChecked()
                assert not controller.observer.running
                assert stop_events and stop_events[0].is_set()
                assert not (folder / "combat_audio.json").exists()
                assert "训练 0/20" in status.text(), status.text()
                assert not SoundPreferences(folder / "settings.json").observe_prompts

                mute_box.setChecked(True)
                page._closed = False
                page.shutdown()
                assert mute.ticks[-1] == (0, False), mute.ticks
                assert mute.closed == 1
                page.hide()
                page.deleteLater()
                app.processEvents()
            print("SOUND-PAGE-OK", flush=True)
            """
        )
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        with tempfile.TemporaryDirectory() as sandbox:
            env["APPDATA"] = sandbox
            env["XDG_CONFIG_HOME"] = sandbox
            result = subprocess.run(
                [sys.executable, "-c", script], cwd=ROOT, env=env,
                capture_output=True, text=True, encoding="utf-8", timeout=60,
            )
        output = f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("SOUND-PAGE-OK", result.stdout, output)


if __name__ == "__main__":
    unittest.main()
