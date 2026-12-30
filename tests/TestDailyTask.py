"""Daily-task regression entry point and queue report aggregation tests.

The original task suite lives in ``tests.TestDaily``.  This module keeps
``run_tests.py DailyTask`` as a valid selector and adds end-to-end
``AutoDailyTask.run`` regressions for externally blocked queue rows.
"""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from tests.TestDaily import *  # noqa: F401,F403

from src.daily_plan import (
    ACTIVITY_CONFIG_KEY, LEGACY_MASTER_KEY, ORDER_KEY, STEP_BY_ID, VERSION_KEY, migrate_plan,
)
from src.daily_queue import (
    QUEUE_KEY, QUEUE_VERSION, QUEUE_VERSION_KEY, TASK_OPTIONS, builtin_row, task_row,
    load_rows, save_rows,
)
from src.daily_rewards import RewardsReport
from src.tasks.AutoDailyTask import AutoDailyTask


class TestDailyQueuePersistence(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("ok.util.config.Config.config_folder", self.folder))

    def load_task(self):
        task = AutoDailyTask(Mock(), None)
        task.after_init()
        return task

    def test_queue_replacement_publishes_both_fields_together(self):
        from src.config_guard import atomic_write_json
        from src.tasks.TaskProfileTask import TaskProfileTask

        daily = self.load_task()
        config = daily.config
        profile = TaskProfileTask(daily.executor, None)
        profile.config = dict(profile.default_config)
        daily.executor.onetime_tasks = [daily, profile]
        self.assertIsNone(save_rows(config, []))
        profile.save_named_profile("Empty", plan_text="daily")
        text = profile.export_profiles_text()
        training = [builtin_row("training")]
        for route in ("first", "clear", "import", "named"):
            with self.subTest(route=route):
                config[QUEUE_VERSION_KEY] = 0
                # A partial first save from an older release left unconfirmed rows.
                config[QUEUE_KEY] = [] if route == "first" else training
                expected = training if route == "first" else []
                writes = []

                def observe_write(path, data):
                    atomic_write_json(path, data)
                    saved = json.loads(Path(path).read_text("utf-8"))
                    writes.append((saved[QUEUE_VERSION_KEY], saved[QUEUE_KEY]))
                    return True

                with patch("ok.util.config.write_json_file", observe_write), \
                        patch("src.config_guard.atomic_write_json", observe_write), \
                        patch.object(profile, "_ensure_ledgers_clear"):
                    if route == "import":
                        profile.apply_import(text)
                    elif route == "named":
                        profile.apply_named_profile("Empty")
                    else:
                        self.assertIsNone(save_rows(config, expected))
                self.assertEqual(writes, [(QUEUE_VERSION, expected)])
                self.assertEqual(load_rows(self.load_task().config), (expected, ""))

    def test_failed_queue_writes_leave_memory_and_disk_unchanged_for_retry(self):
        config = self.load_task().config
        for version in (0, QUEUE_VERSION):
            config[QUEUE_VERSION_KEY] = version
            config[QUEUE_KEY] = [builtin_row("training")]
            for failure in (patch("src.config_guard.os.replace", side_effect=OSError("busy")),
                            patch.object(config, "validate", return_value=False)):
                before = Path(config.config_file).read_bytes()
                with failure:
                    self.assertTrue(save_rows(config, []))
                self.assertEqual(Path(config.config_file).read_bytes(), before)
                self.assertEqual(dict(config), json.loads(before))
            self.assertIsNone(save_rows(config, []))
            self.assertEqual(load_rows(self.load_task().config), ([], ""))

    def test_refused_profile_cannot_publish_unconfirmed_rows_on_rollback(self):
        from src.task_profiles import ProfileError
        from src.tasks.TaskProfileTask import TaskProfileTask

        daily = self.load_task()
        profile = TaskProfileTask(daily.executor, None)
        profile.after_init()
        daily.executor.onetime_tasks = [daily, profile]
        self.assertIsNone(save_rows(daily.config, []))
        profile.config["Plan A"] = "daily"
        text = profile.export_profiles_text()
        profile.config["Plan A"] = "estate,daily"
        daily.config[QUEUE_VERSION_KEY] = 0
        daily.config[QUEUE_KEY] = [builtin_row("training")]
        before = Path(daily.config.config_file).read_bytes()
        with patch.object(profile.config, "validate", return_value=False), \
                patch.object(profile, "_ensure_ledgers_clear"), \
                patch.object(daily.config, "save_file", wraps=daily.config.save_file) as save, \
                patch("src.config_guard.atomic_write_json") as commit:
            with self.assertRaisesRegex(ProfileError, "Plan A"):
                profile.apply_import(text)
        save.assert_not_called()
        commit.assert_not_called()
        self.assertEqual(Path(daily.config.config_file).read_bytes(), before)
        self.assertTrue(load_rows(daily.config)[1])

    def test_explicit_queue_survives_task_reload_including_an_empty_queue(self):
        task = self.load_task()
        rows = [builtin_row("signin"), task_row("AutoCoffeeTask"), builtin_row("roam", False)]
        for queue in (rows, []):
            with self.subTest(queue=queue):
                self.assertIsNone(save_rows(task.config, queue))
                task = self.load_task()
                self.assertEqual(load_rows(task.config), (queue, ""))
                self.assertEqual(task.config[QUEUE_VERSION_KEY], QUEUE_VERSION)
                for key in (QUEUE_VERSION_KEY, QUEUE_KEY):
                    self.assertTrue(task.config_type[key]["hidden"])

    def test_legacy_switches_still_apply_before_the_first_queue_edit(self):
        path = Path(self.folder) / "AutoDailyTask.json"
        path.write_text(json.dumps({STEP_BY_ID["signin"].config_key: True}), encoding="utf-8")
        task = self.load_task()
        rows, error = load_rows(task.config)
        self.assertFalse(error)
        self.assertIn(builtin_row("signin"), rows)
        self.assertEqual(task.config.get(QUEUE_VERSION_KEY, 0), 0)

    def test_saved_activity_row_splits_in_place_only_when_reading_old_queues(self):
        path = Path(self.folder) / "AutoDailyTask.json"
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                merged = {"key": "builtin:activity", "kind": "builtin",
                          "target": "activity", "enabled": enabled}
                before, after = task_row("AutoCoffeeTask", False), builtin_row("mail")
                old = [before, merged, after]
                path.write_text(json.dumps({QUEUE_VERSION_KEY: 1, QUEUE_KEY: old}), encoding="utf-8")
                task = self.load_task()
                expected = [before, builtin_row("signin", enabled),
                            builtin_row("forecast", enabled), after]
                self.assertEqual(load_rows(task.config), (expected, ""))
                self.assertEqual(task.config[QUEUE_KEY], old)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8"))[QUEUE_KEY], old)
                self.assertIsNone(save_rows(task.config, expected))
                self.assertEqual(load_rows(self.load_task().config), (expected, ""))

    def test_saved_activity_row_rejects_invalid_or_ambiguous_input(self):
        merged = {"key": "builtin:activity", "kind": "builtin", "target": "activity", "enabled": True}
        for rows in ([merged, merged], [merged, builtin_row("signin")],
                     [builtin_row("forecast", False), merged], [dict(merged, enabled=1)],
                     [dict(merged, extra=True)], [dict(merged, kind="task")],
                     [dict(merged, key="builtin:signin")]):
            with self.subTest(rows=rows):
                loaded, error = load_rows({QUEUE_VERSION_KEY: 1, QUEUE_KEY: rows})
                self.assertEqual(loaded, [])
                self.assertTrue(error)

    def test_legacy_activity_preview_matches_execution_before_an_unrelated_edit(self):
        old_order = ["training", "estate", "gifts", "roam", "pass", "plan", "activity", "mail"]
        for version, enabled in ((0, True), (8, True), (8, False)):
            with self.subTest(version=version, enabled=enabled):
                config = {VERSION_KEY: version, ORDER_KEY: old_order, ACTIVITY_CONFIG_KEY: enabled,
                          STEP_BY_ID["signin"].config_key: False, STEP_BY_ID["forecast"].config_key: False}
                before = json.dumps(config)
                rows, error = load_rows(config)
                self.assertFalse(error)
                self.assertEqual(json.dumps(config), before)
                runtime = dict(config)
                migrate_plan(runtime)
                self.assertEqual(load_rows(runtime), (rows, ""))
                for target in ("signin", "forecast"):
                    self.assertIn(builtin_row(target, enabled), rows)
                for row in rows:
                    if row["target"] == "mail":
                        row["enabled"] = True
                self.assertIsNone(save_rows(config, rows))
                self.assertEqual(load_rows(config), (rows, ""))

    def test_disabled_legacy_master_still_disables_activity(self):
        task = self.load_task()
        config = dict(task.default_config)
        config.update({VERSION_KEY: 0, ACTIVITY_CONFIG_KEY: True, LEGACY_MASTER_KEY: False})
        preview = load_rows(config)
        migrate_plan(config)
        self.assertEqual(load_rows(config), preview)
        for target in ("signin", "forecast"):
            self.assertIn(builtin_row(target, False), preview[0])

    def test_invalid_version_or_incomplete_save_cannot_fall_back_to_defaults(self):
        for version, saved in ((-1, []), (0, [builtin_row("mail", False)])):
            with self.subTest(version=version):
                config = {QUEUE_VERSION_KEY: version, QUEUE_KEY: saved}
                before = json.dumps(config)
                rows, error = load_rows(config)
                self.assertTrue(error)
                self.assertEqual(rows, [])
                self.assertEqual(json.dumps(config), before)

    def test_raw_false_switches_cannot_enable_split_activity_rows(self):
        for merged, master, version in (("false", True, 8), (True, "false", 0)):
            with self.subTest(merged=merged, master=master, version=version):
                config = {VERSION_KEY: version, ACTIVITY_CONFIG_KEY: merged,
                          LEGACY_MASTER_KEY: master}
                rows, error = load_rows(config)
                self.assertFalse(error)
                for target in ("signin", "forecast"):
                    self.assertIn(builtin_row(target, False), rows)


class _RegisteredManualTask:
    """Idle manual-task shape used only by the blocked-row integration checks."""

    _run_calls = []

    def __init__(self, executor=None, app=None):
        self.executor = executor
        self._app = app
        self.config = {"manual": ["original"]}
        self._enabled = False
        self.running = False
        self.info = {}

    @property
    def enabled(self):
        return self._enabled


class TestBlockedExternalQueueReportIntegration(unittest.TestCase):
    """A blocked external row must aggregate as failure, not disappear."""

    def make_task(self, rows):
        task = AutoDailyTask(Mock(), None)
        task._enabled = True
        task.config = dict(task.default_config)
        task.next_frame = Mock(return_value=np.zeros((1080, 1920, 3), dtype=np.uint8))
        task.config.update({
            QUEUE_VERSION_KEY: QUEUE_VERSION,
            QUEUE_KEY: rows,
            "Read Only (No Claim)": False,
        })
        task.executor.onetime_tasks = []
        task.log_info = Mock()
        task.log_warning = Mock()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        task._reports_dir = lambda: self.temp / "reports" / "daily"
        return task

    def saved_report(self, task):
        files = list(task._reports_dir().glob("*.json"))
        self.assertEqual(len(files), 1)
        return json.loads(files[0].read_text(encoding="utf-8"))

    def add_manual(self, task, *, enabled=False, running=False):
        calls = []

        class AutoCoffeeTask(_RegisteredManualTask):
            def run(self):
                calls.append("coffee")
                self.info["Task Result"] = "Coffee finished; receipt verified."
                return True

        original = AutoCoffeeTask(task.executor, None)
        original._enabled = enabled
        original.running = running
        original.test_calls = calls
        task.executor.onetime_tasks.append(original)
        return original

    @staticmethod
    def completed_roam():
        return RewardsReport(
            outcome="completed", returned_home=True, claim_confirmed=True,
            sections={"roam": "claimed"}, notes=[],
        )

    def test_blocked_external_rows_remain_in_modules_and_force_unsuccessful_report(self):
        self.assertIn("AutoCoffeeTask", {option.task_id for option in TASK_OPTIONS})
        rows = [task_row("AutoCoffeeTask"), builtin_row("roam")]
        for condition in ("missing", "enabled", "running"):
            with self.subTest(condition=condition):
                task = self.make_task(rows)
                original = None
                if condition != "missing":
                    original = self.add_manual(
                        task, enabled=condition == "enabled",
                        running=condition == "running",
                    )
                with patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as runner, \
                        patch("src.tasks.AutoDailyTask.record_event"), \
                        patch("src.tasks.AutoDailyTask.record_diagnostic"), \
                        patch("src.tasks.AutoDailyTask.close_game_after_daily",
                              return_value=None) as close:
                    runner.return_value.run.return_value = self.completed_roam()
                    self.assertFalse(task.run())
                    close.assert_not_called()
                if original is not None:
                    self.assertEqual(original.test_calls, [])
                runner.return_value.run.assert_called_once()
                self.assertEqual(runner.call_args.kwargs["sections"], ["roam"])
                report = self.saved_report(task)
                self.assertIs(report["success"], False)
                self.assertNotEqual(report["status"], "completed")
                self.assertEqual(report["status"], "blocked")
                self.assertEqual(
                    [(item["key"], item["target"], item["status"])
                     for item in report["queue"]],
                    [("task:AutoCoffeeTask", "AutoCoffeeTask", "blocked"),
                     ("builtin:roam", "roam", "completed")],
                )
                self.assertEqual(len(report["modules"]), 2)
                blocked, completed = report["modules"]
                self.assertEqual(blocked["module"], "task:AutoCoffeeTask")
                self.assertEqual(blocked["status"], "blocked")
                self.assertIs(blocked["success"], False)
                self.assertEqual(blocked["outcome"], "not_started")
                self.assertIsNone(blocked["returned_home"])
                self.assertIn("AutoCoffeeTask", report["message"])
                self.assertEqual(completed["module"], "daily_rewards")
                self.assertEqual(completed["status"], "completed")
                self.assertIs(completed["success"], True)
                self.assertIs(completed["returned_home"], True)
                self.assertIn("roam=claimed", completed["outcome"])

    def test_all_completed_external_and_builtin_rows_still_report_success(self):
        task = self.make_task([task_row("AutoCoffeeTask"), builtin_row("roam")])
        original = self.add_manual(task)
        recovery = SimpleNamespace(returned_home=True, reason="")
        with patch("src.tasks.AutoDailyTask.DailyRewardsRunner") as runner, \
                patch("src.tasks.AutoDailyTask.record_event"), \
                patch("src.tasks.AutoDailyTask.record_diagnostic"), \
                patch("src.tasks.AutoDailyTask.close_game_after_daily",
                      return_value=None), \
                patch.object(task, "_queue_leave_page", return_value=recovery) as cleanup:
            runner.return_value.run.return_value = self.completed_roam()
            self.assertTrue(task.run())
            cleanup.assert_called_once_with("AutoCoffeeTask")
        self.assertEqual(original.test_calls, ["coffee"])
        self.assertFalse(original.enabled)
        self.assertFalse(original.running)
        self.assertEqual(original.config, {"manual": ["original"]})
        report = self.saved_report(task)
        self.assertEqual(report["status"], "completed")
        self.assertIs(report["success"], True)
        self.assertEqual([record["status"] for record in report["queue"]],
                         ["completed", "completed"])
        self.assertEqual([record["returned_home"] for record in report["queue"]],
                         [True, True])
        self.assertEqual([module["status"] for module in report["modules"]],
                         ["completed", "completed"])
        self.assertTrue(all(module["success"] for module in report["modules"]))
        self.assertEqual(report["modules"][0]["module"], "task:AutoCoffeeTask")
        self.assertEqual(report["modules"][1]["module"], "daily_rewards")
        # The child's text was captured for the row report, while the parent's
        # final info belongs to the completed daily run itself.
        self.assertIn("Coffee finished; receipt verified.",
                      report["modules"][0]["report"])
        self.assertTrue(str(task.info["Task Result"]).startswith("Daily Automation"))


if __name__ == "__main__":
    unittest.main()
