"""Offline task-level tests for AutoGatherRouteTask."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from ok.task.exceptions import TaskDisabledException

from src.patrol.engine import PlaybackResult, RecordResult
from src.patrol.routes import write_route
from src.patrol.session import PatrolExit
from src.patrol.vision import Observation, STATE_WORLD
from src.task_icons import task_icon
from src.tasks.AutoGatherRouteTask import AutoGatherRouteTask


class TestAutoGatherRouteTaskMetadata(unittest.TestCase):
    def test_metadata_defaults_validation_types_and_icon(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            write_route(folder, "My Route", [{"keys": ["W"], "ms": 1000}])
            with patch(
                "src.tasks.AutoGatherRouteTask.default_route_folder",
                return_value=folder,
            ):
                task = AutoGatherRouteTask(Mock(), None)
        self.assertEqual(task.icon, task_icon("gather_route"))
        self.assertEqual(
            task.name, "Gather Route Patrol (Experimental)",
        )
        self.assertIn("duration-only", task.description)
        self.assertIn("F10", task.description)
        self.assertEqual(task.default_config, {
            "Mode": "Playback",
            "Routes": [],
            "Rounds": 1,
            "Start Segment": 0,
            "Record Name": "",
            "Start Note": "",
            "Fight When Attacked": True,
            "Combat Timeout (seconds)": 180,
        })
        self.assertEqual(set(task.config_description), set(task.default_config))
        for description in task.config_description.values():
            self.assertTrue(description and description.endswith("."), description)
        self.assertEqual(task.config_type["Mode"], {"options": ["Playback", "Record"]})
        self.assertEqual(task.config_type["Routes"], {"options_available": ["My Route"]})
        self.assertEqual(task.config_type["Rounds"], {"min": 1, "max": 99})
        self.assertEqual(task.config_type["Start Segment"], {"min": 0, "max": 999})
        self.assertEqual(
            task.config_type["Combat Timeout (seconds)"], {"min": 10, "max": 900},
        )
        self.assertIsNone(task.validate_config("Mode", "Record"))
        self.assertIsNotNone(task.validate_config("Mode", "Bad"))
        self.assertIsNone(task.validate_config("Routes", ["My Route"]))
        self.assertIsNotNone(task.validate_config("Routes", ["bad/name"]))
        self.assertIsNone(task.validate_config("Rounds", 99))
        self.assertIsNotNone(task.validate_config("Rounds", 0))
        self.assertIsNone(task.validate_config("Record Name", "Route 1"))
        self.assertIsNotNone(task.validate_config("Record Name", "CON"))
        self.assertIsNone(task.validate_config("Start Note", "north"))
        self.assertIsNotNone(task.validate_config("Start Note", "a\nb"))
        self.assertIsNone(task.validate_config("Fight When Attacked", False))
        self.assertIsNotNone(task.validate_config("Fight When Attacked", 1))
        self.assertIsNone(task.validate_config("Combat Timeout (seconds)", 10))
        self.assertIsNotNone(task.validate_config("Combat Timeout (seconds)", 9))
        self.assertIsNone(task.validate_config("Unknown", object()))

    def test_refresh_route_options_reads_local_routes(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            with patch(
                "src.tasks.AutoGatherRouteTask.default_route_folder",
                return_value=folder,
            ):
                task = AutoGatherRouteTask(Mock(), None)
                self.assertEqual(task.config_type["Routes"]["options_available"], [])
                write_route(folder, "B Route", [{"keys": ["D"], "ms": 100}])
                write_route(folder, "A Route", [{"keys": ["W"], "ms": 100}])
                (folder / "Broken.json").write_text("{", encoding="utf-8")
                task.refresh_route_options()
                self.assertEqual(
                    task.config_type["Routes"]["options_available"],
                    ["A Route", "B Route"],
                )


class TestAutoGatherRouteTaskRun(unittest.TestCase):
    def make_task(self, config=None):
        task = AutoGatherRouteTask(Mock(), None)
        task.config = dict(task.default_config)
        if config:
            task.config.update(config)
        task.info = {}
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        task.capture_failure = Mock()
        return task

    def test_invalid_config_fails_before_session_or_runner(self):
        task = self.make_task({"Mode": "Bad"})
        with patch("src.tasks.AutoGatherRouteTask.PatrolSession") as session_cls, \
                patch("src.tasks.AutoGatherRouteTask.record_diagnostic"), \
                patch("src.tasks.AutoGatherRouteTask.play_routes") as play:
            self.assertFalse(task.run())
        self.assertEqual(task.last_error, "Mode must be Playback or Record.")
        session_cls.assert_not_called()
        play.assert_not_called()
        task.log_warning.assert_called_once()
        task.capture_failure.assert_called_once()

    def test_playback_blocked_background_input_does_not_create_session(self):
        task = self.make_task({"Mode": "Playback", "Routes": ["Loop"]})
        with patch(
            "src.tasks.AutoGatherRouteTask.is_background_interaction", return_value=True,
        ), patch(
            "src.tasks.AutoGatherRouteTask.is_child_session_interaction", return_value=False,
        ), patch("src.tasks.AutoGatherRouteTask.PatrolSession") as session_cls, \
                patch("src.tasks.AutoGatherRouteTask.record_diagnostic"), \
                patch("src.tasks.AutoGatherRouteTask.play_routes") as play:
            self.assertFalse(task.run())
        self.assertIn("foreground", task.last_error)
        session_cls.assert_not_called()
        play.assert_not_called()

    def test_playback_blocked_by_other_combat_flow(self):
        task = self.make_task({"Mode": "Playback", "Routes": ["Loop"]})
        with patch.object(
            __import__("src.tasks.AutoGatherRouteTask", fromlist=["combat_input"]).combat_input,
            "can_drive", return_value=False,
        ), patch("src.tasks.AutoGatherRouteTask.PatrolSession") as session_cls, \
                patch("src.tasks.AutoGatherRouteTask.record_diagnostic"), \
                patch("src.tasks.AutoGatherRouteTask.play_routes") as play:
            self.assertFalse(task.run())
        self.assertIn("combat flow", task.last_error)
        session_cls.assert_not_called()
        play.assert_not_called()

    def test_playback_success_reports_result_and_closes_session(self):
        task = self.make_task({"Mode": "Playback", "Routes": ["Loop"]})
        session = Mock()
        session.now.return_value = 0.0
        result = PlaybackResult("completed", 2, 1, 0, "2026-01-02 03:04:05")
        with patch("src.tasks.AutoGatherRouteTask.PatrolSession", return_value=session), \
                patch("src.tasks.AutoGatherRouteTask.PatrolVision"), \
                patch(
                    "src.tasks.AutoGatherRouteTask.combat_input.can_drive",
                    return_value=True,
                ), \
                patch(
                    "src.tasks.AutoGatherRouteTask.play_routes", return_value=result,
                ) as play, \
                patch("src.tasks.AutoGatherRouteTask.record_diagnostic") as diagnostic, \
                patch(
                    "src.tasks.AutoGatherRouteTask.default_route_folder",
                    return_value=Path("routes"),
                ):
            self.assertTrue(task.run())
        self.assertIs(task.last_result, result)
        play.assert_called_once()
        args, kwargs = play.call_args
        self.assertIs(args[0], session)
        self.assertEqual(args[3], Path("routes"))
        session.close.assert_called_once()
        task.info_set.assert_called_once()
        self.assertIn("Patrol completed", task.info_set.call_args.args[1])
        task.log_info.assert_called_once()
        task.log_warning.assert_not_called()
        task.capture_failure.assert_not_called()
        self.assertEqual(diagnostic.call_count, 1)

    def test_playback_encounter_result_is_reported_as_success(self):
        task = self.make_task({"Mode": "Playback", "Routes": ["Loop"]})
        session = Mock()
        result = PlaybackResult("encounter", 1, 1, 1)
        with patch("src.tasks.AutoGatherRouteTask.PatrolSession", return_value=session), \
                patch("src.tasks.AutoGatherRouteTask.PatrolVision"), \
                patch("src.tasks.AutoGatherRouteTask.combat_input.can_drive", return_value=True), \
                patch("src.tasks.AutoGatherRouteTask.play_routes", return_value=result), \
                patch("src.tasks.AutoGatherRouteTask.record_diagnostic"):
            self.assertTrue(task.run())
        self.assertIn("Encountered combat", task.info_set.call_args.args[1])
        session.close.assert_called_once()

    def test_recording_saved_and_unsaved_paths(self):
        task = self.make_task({"Mode": "Record", "Record Name": "R"})
        session = Mock()
        saved = RecordResult(True, "R", "stopped", 1200, ())
        with patch("src.tasks.AutoGatherRouteTask.PatrolSession", return_value=session), \
                patch("src.tasks.AutoGatherRouteTask.PatrolVision"), \
                patch(
                    "src.tasks.AutoGatherRouteTask.record_route", return_value=saved,
                ) as record, \
                patch("src.tasks.AutoGatherRouteTask.record_diagnostic"), \
                patch("src.tasks.AutoGatherRouteTask.default_route_folder",
                      return_value=Path("routes")):
            task._refresh_route_options = Mock()
            self.assertTrue(task.run())
        task._refresh_route_options.assert_called_once()
        self.assertIn("saved route", task.info_set.call_args.args[1])
        session.close.assert_called_once()
        self.assertEqual(record.call_args.kwargs["key_reader"].__name__, "held_movement")

        task = self.make_task({"Mode": "Record", "Record Name": "R"})
        session = Mock()
        empty = RecordResult(False, "R", "stopped")
        with patch("src.tasks.AutoGatherRouteTask.PatrolSession", return_value=session), \
                patch("src.tasks.AutoGatherRouteTask.PatrolVision"), \
                patch(
                    "src.tasks.AutoGatherRouteTask.record_route", return_value=empty,
                ), \
                patch("src.tasks.AutoGatherRouteTask.record_diagnostic"), \
                patch("src.tasks.AutoGatherRouteTask.default_route_folder",
                      return_value=Path("routes")):
            self.assertFalse(task.run())
        self.assertIn("no route was saved", task.last_error)
        session.close.assert_called_once()
        task.capture_failure.assert_called_once()

    def test_recording_path_does_not_check_combat_coordinator_or_background(self):
        # Passive recording sends no input and still needs foreground frames;
        # it must not be rejected merely because auto-battle owns combat input.
        task = self.make_task({"Mode": "Record"})
        session = Mock()
        saved = RecordResult(True, "R", "stopped", 100, ())
        with patch("src.tasks.AutoGatherRouteTask.PatrolSession", return_value=session), \
                patch("src.tasks.AutoGatherRouteTask.PatrolVision"), \
                patch("src.tasks.AutoGatherRouteTask.record_route", return_value=saved), \
                patch("src.tasks.AutoGatherRouteTask.record_diagnostic"), \
                patch(
                    "src.tasks.AutoGatherRouteTask.combat_input.can_drive",
                    side_effect=AssertionError("must not be called"),
                ), \
                patch(
                    "src.tasks.AutoGatherRouteTask.is_background_interaction",
                    side_effect=AssertionError("must not be called"),
                ), \
                patch("src.tasks.AutoGatherRouteTask.default_route_folder",
                      return_value=Path("routes")):
            task._refresh_route_options = Mock()
            self.assertTrue(task.run())

    def test_patrol_exit_and_unexpected_errors_fail_safely_and_close_session(self):
        task = self.make_task({"Mode": "Playback", "Routes": ["Loop"]})
        session = Mock()
        with patch("src.tasks.AutoGatherRouteTask.PatrolSession", return_value=session), \
                patch("src.tasks.AutoGatherRouteTask.PatrolVision"), \
                patch("src.tasks.AutoGatherRouteTask.combat_input.can_drive", return_value=True), \
                patch(
                    "src.tasks.AutoGatherRouteTask.play_routes",
                    side_effect=PatrolExit("stuck", code="stuck"),
                ), \
                patch("src.tasks.AutoGatherRouteTask.record_diagnostic"):
            self.assertFalse(task.run())
        self.assertEqual(task.last_error, "stuck")
        session.close.assert_called_once()

        task = self.make_task({"Mode": "Playback", "Routes": ["Loop"]})
        session = Mock()
        with patch("src.tasks.AutoGatherRouteTask.PatrolSession", return_value=session), \
                patch("src.tasks.AutoGatherRouteTask.PatrolVision"), \
                patch("src.tasks.AutoGatherRouteTask.combat_input.can_drive", return_value=True), \
                patch(
                    "src.tasks.AutoGatherRouteTask.play_routes",
                    side_effect=RuntimeError("boom"),
                ), \
                patch("src.tasks.AutoGatherRouteTask.record_diagnostic"):
            self.assertFalse(task.run())
        self.assertIn("RuntimeError", task.last_error)
        session.close.assert_called_once()
        task.capture_failure.assert_called_once()

    def test_task_cancel_is_re_raised_after_closing_session(self):
        task = self.make_task({"Mode": "Playback", "Routes": ["Loop"]})
        session = Mock()
        with patch("src.tasks.AutoGatherRouteTask.PatrolSession", return_value=session), \
                patch("src.tasks.AutoGatherRouteTask.PatrolVision"), \
                patch("src.tasks.AutoGatherRouteTask.combat_input.can_drive", return_value=True), \
                patch(
                    "src.tasks.AutoGatherRouteTask.play_routes",
                    side_effect=TaskDisabledException("disabled"),
                ):
            with self.assertRaises(TaskDisabledException):
                task.run()
        session.close.assert_called_once()

    def test_fight_when_attacked_off_skips_combat_coordinator_conflict_check(self):
        task = self.make_task({
            "Mode": "Playback", "Routes": ["Loop"], "Fight When Attacked": False,
        })
        session = Mock()
        result = PlaybackResult("completed", 1, 1, 0)
        with patch("src.tasks.AutoGatherRouteTask.PatrolSession", return_value=session), \
                patch("src.tasks.AutoGatherRouteTask.PatrolVision"), \
                patch(
                    "src.tasks.AutoGatherRouteTask.combat_input.can_drive",
                    side_effect=AssertionError("must not be called"),
                ), \
                patch("src.tasks.AutoGatherRouteTask.play_routes", return_value=result), \
                patch("src.tasks.AutoGatherRouteTask.record_diagnostic"), \
                patch("src.tasks.AutoGatherRouteTask.default_route_folder",
                      return_value=Path("routes")):
            self.assertTrue(task.run())
        session.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
