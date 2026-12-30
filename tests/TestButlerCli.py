import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src import butler_cli as cli
from src import daily_queue
from src import schedule_snapshots as snapshots


ONETIME = [
    ["src.tasks.AutoDailyTask", "AutoDailyTask"],
    ["src.tasks.AutoTrainingTask", "AutoTrainingTask"],
    ["src.tasks.AutoEstateTask", "AutoEstateTask"],
    ["src.tasks.AutoRedeemCodeTask", "AutoRedeemCodeTask"],
    ["src.tasks.AutoCardGameTask", "AutoCardGameTask"],
    ["src.tasks.AutoCoffeeTask", "AutoCoffeeTask"],
    ["src.tasks.AutoCoffeeIdleTask", "AutoCoffeeIdleTask"],
    ["src.tasks.AutoHotelTask", "AutoHotelTask"],
    ["src.tasks.AutoBountyTask", "AutoBountyTask"],
    ["src.tasks.AutoStreetHuntTask", "AutoStreetHuntTask"],
    ["src.tasks.TaskProfileTask", "TaskProfileTask"],
    ["src.tasks.DailyAssistanceTask", "DailyAssistanceTask"],
    ["src.tasks.AutoInspectTask", "AutoInspectTask"],
    ["src.tasks.AutoNewspaperTask", "AutoNewspaperTask"],
    ["src.tasks.AutoTradePortTask", "AutoTradePortTask"],
]


class ParserAndResolutionTests(unittest.TestCase):
    def test_extended_detection_keeps_plain_gui_command_untouched(self):
        self.assertFalse(cli.is_extended_cli(["-t", "1", "-e"]))
        self.assertFalse(cli.is_extended_cli(["-t", "daily", "-e", "-r", "1920x1080"]))
        self.assertTrue(cli.is_extended_cli(["-t", "daily", "--budget", "60"]))
        self.assertTrue(cli.is_extended_cli(["--coffee", "--headless"]))
        self.assertTrue(cli.is_extended_cli(["-t", "1", "--schedule-snapshot=abcdef12"]))

    def test_parse_requires_task_and_rejects_conflicts(self):
        for args in (
            [],
            ["--budget", "60"],
            ["-t", "daily", "--daily"],
            ["--daily", "--coffee"],
            ["-t", "coffee", "--budget", "5", "--coffee-budget", "5"],
            ["-t", "daily", "--resize", "1920*1080"],
            ["-t", "daily", "--unknown"],
            ["-t", "daily", "--budget", "abc"],
        ):
            with self.subTest(args=args):
                with self.assertRaises(cli.CliError) as caught:
                    cli.parse_cli_args(args)
                self.assertEqual(caught.exception.code, cli.EXIT_USAGE)

    def test_parse_accepts_new_options(self):
        options = cli.parse_cli_args([
            "--daily", "-e", "--headless", "--budget", "60", "--dispatch",
            "--close-game", "--check-config", "--schedule-snapshot", "abcdef12",
        ])
        self.assertTrue(options.check_config)
        self.assertEqual(options.task, "daily")
        self.assertEqual(options.budget, 60)
        self.assertTrue(options.dispatch)
        self.assertTrue(options.close_game)
        self.assertEqual(options.schedule_snapshot, "abcdef12")

    def test_resolve_index_class_alias_and_full_id(self):
        self.assertEqual(cli.resolve_task("1", ONETIME).class_name, "AutoDailyTask")
        self.assertEqual(cli.resolve_task("AutoCoffeeTask", ONETIME).index, 6)
        self.assertEqual(
            cli.resolve_task("src.tasks.AutoCardGameTask.AutoCardGameTask", ONETIME).class_name,
            "AutoCardGameTask",
        )
        self.assertEqual(cli.resolve_task("redvine", ONETIME).class_name, "AutoCardGameTask")
        for bad in ("0", "99", "no-such-task", "src.missing.Thing"):
            with self.subTest(bad=bad):
                with self.assertRaises(cli.CliError) as caught:
                    cli.resolve_task(bad, ONETIME)
                self.assertEqual(caught.exception.code, cli.EXIT_USAGE)

    def test_resolve_rejects_ambiguous_class_names(self):
        tasks = [
            ["src.a.FooTask", "FooTask"],
            ["src.b.FooTask", "FooTask"],
        ]
        with self.assertRaises(cli.CliError) as caught:
            cli.resolve_task("FooTask", tasks)
        self.assertEqual(caught.exception.code, cli.EXIT_USAGE)


class OverridePlanTests(unittest.TestCase):
    def _plan(self, argv, *, selector=None, base=None):
        options = cli.parse_cli_args(argv)
        spec = cli.resolve_task(selector or options.task, ONETIME)
        return options, spec, cli.build_override_plan(options, spec, base or {})

    def test_coffee_options_and_safety(self):
        _, spec, plan = self._plan([
            "--coffee", "--coffee-mode", "peak", "--coffee-budget", "5",
            "--coffee-rounds", "3",
        ])
        self.assertEqual(spec.class_name, "AutoCoffeeTask")
        self.assertEqual(plan.overrides, {
            "Reward Claim Limit": 5, "Mode": "Peak", "Max Runs": 3,
        })
        self.assertNotIn("Allow Travel Plan Refill", plan.overrides)
        _, _, budget_alias = self._plan(["--coffee", "--budget", "0"])
        self.assertEqual(budget_alias.overrides, {"Reward Claim Limit": 0})
        for value in ("0", "100", "-1"):
            with self.subTest(rounds=value), self.assertRaises(cli.CliError) as caught:
                self._plan(["--coffee", "--coffee-budget", "4", "--coffee-rounds", value])
            self.assertEqual(caught.exception.code, cli.EXIT_USAGE)
        with self.assertRaises(cli.CliError):
            self._plan(["--coffee", "--coffee-budget", "0", "--coffee-rounds", "16"])
        self.assertEqual(
            self._plan(["--coffee", "--coffee-budget", "0", "--coffee-rounds", "15"])[2]
            .overrides["Max Runs"], 15)
        with self.assertRaises(cli.CliError):
            self._plan(["--coffee", "--coffee-mode", "weekend"])
        with self.assertRaises(cli.CliError):
            self._plan(["-t", "daily", "--coffee-budget", "5"])
        with self.assertRaises(cli.CliError):
            self._plan(["-t", "coffee_idle", "--coffee-mode", "peak"])

    def test_daily_budget_zero_disables_training_without_touching_authorization(self):
        from src.daily_plan import DEFAULT_PLAN_ORDER

        base = {
            "Read Only (No Claim)": False,
            "Allow Stamina Item Use": True,
            "Daily Plan Order": list(DEFAULT_PLAN_ORDER),
            "Claim Daily Rewards": True,
            "Run Auto Training": True,
            "Claim Roam Rewards": True,
            "Run Estate Assistance": False,
        }
        options, spec, plan = self._plan(["--daily", "--budget", "0"], base=base)
        self.assertEqual(spec.class_name, "AutoDailyTask")
        self.assertIs(plan.overrides["Run Auto Training"], False)
        self.assertEqual(plan.overrides["Training Total Stamina Budget"], 0)
        self.assertEqual(plan.overrides["Daily Task Queue Version"], daily_queue.QUEUE_VERSION)
        rows = plan.overrides["Daily Task Queue"]
        training = [row for row in rows if row["key"] == "builtin:training"]
        self.assertTrue(training and training[0]["enabled"] is False)
        self.assertIs(plan.overrides.get("Allow Stamina Item Use", True), True)
        self.assertIs(plan.overrides.get("Read Only (No Claim)", False), False)

    def test_daily_dispatch_preserves_zero_budget_for_both_training_rows(self):
        builtin, manual = daily_queue.builtin_row, daily_queue.task_row
        for assist in ([], [builtin("estate_assist", False)], [builtin("estate_assist")]):
            with self.subTest(assist=assist):
                rows = [builtin("training"), *assist, builtin("mail", False),
                        manual("AutoTrainingTask")]
                base = {daily_queue.QUEUE_KEY: rows, daily_queue.QUEUE_VERSION_KEY: 1,
                        "Read Only (No Claim)": False, "Allow Task Spending": True}
                _, _, plan = self._plan(["--daily", "-e", "--budget", "0", "--dispatch"], base=base)
                expected = [builtin("training", False), builtin("mail", False),
                            manual("AutoTrainingTask", False)]
                expected.insert(1 if assist else len(expected), builtin("estate_assist"))
                self.assertEqual(plan.overrides[daily_queue.QUEUE_KEY], expected)
                self.assertIs(plan.overrides["Run Auto Training"], False)
                self.assertIs(plan.overrides["Run Estate Assistance"], True)
                self.assertNotIn("Read Only (No Claim)", plan.overrides)
                self.assertNotIn("Allow Task Spending", plan.overrides)
                self.assertTrue(rows[0]["enabled"] and rows[-1]["enabled"])

    def test_daily_single_flag_preserves_the_other_queue_selection(self):
        builtin, manual = daily_queue.builtin_row, daily_queue.task_row
        rows = [builtin("training"), builtin("mail", False),
                manual("AutoTrainingTask"), builtin("estate_assist")]
        base = {daily_queue.QUEUE_KEY: rows, daily_queue.QUEUE_VERSION_KEY: 1}
        _, _, budget = self._plan(["--daily", "--budget", "0"], base=base)
        self.assertEqual(budget.overrides[daily_queue.QUEUE_KEY], [
            builtin("training", False), builtin("mail", False),
            manual("AutoTrainingTask", False), builtin("estate_assist"),
        ])

        rows[3] = builtin("estate_assist", False)
        _, _, dispatch = self._plan(["--daily", "-e", "--dispatch"], base=base)
        self.assertEqual(dispatch.overrides[daily_queue.QUEUE_KEY], [
            builtin("training"), builtin("mail", False), manual("AutoTrainingTask"), builtin("estate_assist"),
        ])

    def test_daily_dispatch_and_close_game(self):
        from src.daily_plan import DEFAULT_PLAN_ORDER

        base = {"Daily Plan Order": list(DEFAULT_PLAN_ORDER), "Run Estate Assistance": False}
        options, spec, plan = self._plan(
            ["--daily", "-e", "--dispatch", "--close-game", "--budget", "60"], base=base)
        self.assertIs(plan.overrides["Run Estate Assistance"], True)
        self.assertIs(plan.overrides["Close Game After Daily Tasks"], True)
        self.assertEqual(plan.overrides["Training Total Stamina Budget"], 60)
        rows = plan.overrides["Daily Task Queue"]
        assist = [row for row in rows if row["key"] == "builtin:estate_assist"]
        self.assertTrue(assist and assist[0]["enabled"] is True)
        _, _, headless_plan = self._plan(["-t", "daily", "--dispatch", "--headless"])
        self.assertIs(headless_plan.overrides["Run Estate Assistance"], True)
        for argv in (
            ["--daily", "--dispatch"],
            ["--daily", "--close-game"],
            ["-t", "coffee", "-e", "--close-game"],
            ["-t", "hotel", "--dispatch", "--headless"],
        ):
            with self.subTest(argv=argv):
                with self.assertRaises(cli.CliError) as caught:
                    self._plan(argv)
                self.assertEqual(caught.exception.code, cli.EXIT_USAGE)
        for value in ("-1", "481"):
            with self.subTest(value=value), self.assertRaises(cli.CliError):
                self._plan(["--daily", "--budget", value])

    def test_redvine_no_shop_only_disables_spending(self):
        _, spec, plan = self._plan(["-t", "redvine", "--no-shop", "--budget", "0"])
        self.assertEqual(spec.class_name, "AutoCardGameTask")
        self.assertIs(plan.overrides["Shop Enabled"], False)
        self.assertIs(plan.overrides["Refresh Shop"], False)
        self.assertEqual(plan.overrides["Reward Claim Limit"], 0)
        self.assertNotIn("Claim Rewards", plan.overrides)
        _, _, plan = self._plan(["-t", "redvine", "--budget", "12"])
        self.assertEqual(plan.overrides, {"Reward Claim Limit": 12})
        with self.assertRaises(cli.CliError):
            self._plan(["-t", "redvine", "--budget", "100"])
        with self.assertRaises(cli.CliError):
            self._plan(["-t", "hotel", "--no-shop"])

    def test_hotel_budget_mapping_and_validation(self):
        for value, expected in (
            ("60", {"Stamina Budget": "60"}),
            ("120", {"Stamina Budget": "120"}),
            ("240", {"Stamina Budget": "240"}),
            ("0", {"Stamina Budget": "60", "Final Reward": "Decline (Free)"}),
        ):
            with self.subTest(value=value):
                _, _, plan = self._plan(["-t", "hotel", "--budget", value])
                self.assertEqual(plan.overrides, expected)
        for value in ("-60", "180", "300"):
            with self.subTest(value=value), self.assertRaises(cli.CliError):
                self._plan(["-t", "hotel", "--budget", value])

    def test_training_zero_budget_skips_and_other_tasks_reject_budget(self):
        _, spec, plan = self._plan(["-t", "training", "--budget", "0"])
        self.assertEqual(spec.class_name, "AutoTrainingTask")
        self.assertTrue(plan.skip)
        self.assertEqual(plan.overrides, {})
        _, _, plan = self._plan(["-t", "training", "--budget", "90"])
        self.assertEqual(plan.overrides, {"Training Total Stamina Budget": 90})
        with self.assertRaises(cli.CliError) as caught:
            self._plan(["-t", "estate", "--budget", "60"])
        self.assertEqual(caught.exception.code, cli.EXIT_USAGE)
        with self.assertRaises(cli.CliError):
            self._plan(["-t", "bounty", "--budget", "60"])


class CheckConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name) / "configs"
        self.folder.mkdir()
        self.ledger = Path(self._tmp.name) / "pending_charges.json"

    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(
            argv + ["--check-config"] if "--check-config" not in argv else argv,
            stdout=out, stderr=err, onetime_tasks=ONETIME,
            config_folder=self.folder, ledger_path=self.ledger,
        )
        return code, out.getvalue(), err.getvalue()

    def test_check_config_is_read_only_and_reports_mapping(self):
        saved = self.folder / "AutoCoffeeTask.json"
        saved.write_text(json.dumps({
            "Mode": "Peak", "Reward Claim Limit": 4, "Max Runs": 2,
        }), encoding="utf-8")
        before = {path.name: path.read_bytes() for path in self.folder.iterdir()}
        code, out, err = self._run([
            "--coffee", "--coffee-budget", "7", "--coffee-mode", "fast",
            "--coffee-rounds", "3",
        ])
        self.assertEqual(code, cli.EXIT_OK, err)
        self.assertIn("src.tasks.AutoCoffeeTask.AutoCoffeeTask", out)
        self.assertIn("Reward Claim Limit=7", out)
        self.assertIn("Mode='Fast'", out)
        after = {path.name: path.read_bytes() for path in self.folder.iterdir()}
        self.assertEqual(before, after)
        self.assertEqual(json.loads(saved.read_text("utf-8"))["Mode"], "Peak")

    def test_check_config_missing_file_does_not_create_it(self):
        code, out, err = self._run(["-t", "daily"])
        self.assertEqual(code, cli.EXIT_OK, err)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_check_config_corrupt_json_fails_without_writing_or_backup(self):
        path = self.folder / "AutoHotelTask.json"
        path.write_text("{broken", encoding="utf-8")
        before = path.read_bytes()
        code, out, err = self._run(["-t", "hotel"])
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("有效 JSON", err)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual([p.name for p in self.folder.iterdir()], ["AutoHotelTask.json"])

    def test_check_config_invalid_saved_value_fails(self):
        (self.folder / "AutoCardGameTask.json").write_text(
            json.dumps({"Reward Claim Limit": 100}), encoding="utf-8")
        code, _, err = self._run(["-t", "redvine"])
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("Reward Claim Limit", err)

    def test_check_config_bad_override_is_usage_error(self):
        code, _, err = self._run(["-t", "coffee", "--coffee-mode", "weekend"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("--coffee-mode", err)

    def test_check_config_pending_ledger_blocks_matching_spend(self):
        self.ledger.write_text(json.dumps({
            "version": 1, "next_id": 2,
            "pending": [{
                "id": "charge-0001", "kind": "activity_reward", "group": "coffee",
                "task": "Coffee Workshop", "created_at": "2026-01-01T00:00:00+00:00",
                "created_ts": 1.0, "phase": "dispatched", "dispatched_at": None,
                "detail": {}, "expected": {},
            }],
            "archives": [],
        }), encoding="utf-8")
        code, _, err = self._run(["--coffee", "--coffee-budget", "5"])
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("待核账本阻塞", err)
        code, out, err = self._run(["--coffee", "--coffee-budget", "0"])
        self.assertEqual(code, cli.EXIT_OK, err)
        # A corrupt ledger always fails closed and is never rewritten or backed up.
        self.ledger.write_text("{bad", encoding="utf-8")
        before = self.ledger.read_bytes()
        code, _, err = self._run(["-t", "bounty"])
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertEqual(self.ledger.read_bytes(), before)

    def test_check_config_snapshot_token_is_applied_and_validated(self):
        token = snapshots.save_snapshot(
            "src.tasks.AutoCoffeeTask.AutoCoffeeTask", "Coffee Night", {
                "Mode": "Peak", "Reward Claim Limit": 3, "Reserve Idle Stamina": 20,
            }, config_folder=self.folder,
        )
        code, out, err = self._run(["--coffee", "--schedule-snapshot", token])
        self.assertEqual(code, cli.EXIT_OK, err)
        self.assertIn("计划快照", out)
        code, _, err = self._run(["--coffee", "--schedule-snapshot", "missing123"])
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("不存在", err)
        code, _, err = self._run(["--daily", "--schedule-snapshot", token])
        self.assertEqual(code, cli.EXIT_FAILED)
        self.assertIn("不一致", err)


class MainFlowTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name) / "configs"
        self.folder.mkdir()
        self.ledger = Path(self._tmp.name) / "pending.json"
        patcher = patch("src.butler_cli.existing_instance_pid", return_value=None)
        self.pid = patcher.start()
        self.addCleanup(patcher.stop)

    def _daily_with_overrides(self):
        from ok.util.config import Config
        from src.daily import ModuleResult
        from src.tasks.AutoDailyTask import AutoDailyTask

        self.enterContext(patch.object(Config, "config_folder", str(self.folder)))
        self.enterContext(patch("src.compat.ok_script.install"))
        self.enterContext(patch("src.tasks.AutoDailyTask.record_event"))
        self.enterContext(patch("src.tasks.AutoDailyTask.record_diagnostic"))
        runtime = self.enterContext(patch("ok.OK")).return_value
        task = AutoDailyTask(Mock(exclusive_owner=None), None)
        task.after_init()
        task.enable()
        # Headless CLI tests mock the runner below; give the real task a normal
        # 16:9 frame so its queue preflight reaches the mocked plan step.
        task.next_frame = Mock(return_value=np.zeros((1080, 1920, 3), dtype=np.uint8))
        task.log_info = task.log_warning = Mock()
        task._reports_dir = lambda: self.folder / "reports"
        task._run_plan_group = Mock(return_value=ModuleResult(
            module="daily_extras", status="completed", success=True,
            returned_home=True, steps={"mail": "completed"},
        ))
        runtime.get_onetime_task.return_value = task
        runtime.run_task.side_effect = lambda child, **kwargs: child.run()
        config = task.config
        before = Path(config.config_file).read_bytes()
        spec = cli.resolve_task("daily", ONETIME)
        overrides = {"Read Only (No Claim)": False, daily_queue.QUEUE_VERSION_KEY: 1,
                     daily_queue.QUEUE_KEY: [daily_queue.builtin_row("mail")]}

        def run():
            try:
                return cli.run_headless_task(
                    spec, overrides, cli.CliOptions("daily"), config_folder=self.folder,
                )
            finally:
                runtime.quit.assert_called_once()
                self.assertIs(task.config, config)
                self.assertEqual(Path(config.config_file).read_bytes(), before)

        return task, run

    def test_daily_overrides_still_block_on_unresolved_disk_journal(self):
        task, run = self._daily_with_overrides()
        journal = task._queue_journal()
        state = journal.begin([daily_queue.builtin_row("roam")])
        journal.record_run(state, [{"key": "builtin:roam", "status": "failed"}])
        before = journal.path.read_bytes()
        self.assertEqual(run(), cli.EXIT_FAILED)
        task._run_plan_group.assert_not_called()
        self.assertEqual(journal.path.read_bytes(), before)

    def test_daily_overrides_retain_pending_progress_after_interruption(self):
        task, run = self._daily_with_overrides()
        task._run_plan_group.side_effect = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            run()
        state, error = task.queue_recovery_state()
        self.assertFalse(error)
        self.assertIsNotNone(state)
        self.assertEqual(state["pending"], ["builtin:mail"])

    def test_daily_overrides_clear_finished_progress_only(self):
        task, run = self._daily_with_overrides()
        journal = task._queue_journal()
        journal.begin([daily_queue.builtin_row("mail")])
        self.assertEqual(run(), cli.EXIT_OK)
        task._run_plan_group.assert_called_once_with("extras", ("mail",))
        self.assertFalse(journal.path.exists())

    def test_skip_zero_budget_training_never_calls_runtime(self):
        called = []
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(
            ["-t", "training", "--budget", "0"], stdout=out, stderr=err,
            onetime_tasks=ONETIME, config_folder=self.folder, ledger_path=self.ledger,
            runtime_factory=lambda *a, **k: called.append(a) or 0,
        )
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(called, [])
        self.assertIn("跳过独立历练", out.getvalue())

    def test_runtime_receives_combined_snapshot_and_cli_overrides(self):
        token = snapshots.save_snapshot(
            "src.tasks.AutoCoffeeTask.AutoCoffeeTask", "Night", {
                "Mode": "Peak", "Reward Claim Limit": 3, "Reserve Idle Stamina": 20,
            }, config_folder=self.folder,
        )
        captured = {}

        def runtime(spec, overrides, options, config_folder):
            captured.update(spec=spec, overrides=overrides, options=options)
            return cli.EXIT_OK

        out, err = io.StringIO(), io.StringIO()
        code = cli.main(
            ["--coffee", "--coffee-budget", "2", "--coffee-rounds", "4",
             "--schedule-snapshot", token],
            stdout=out, stderr=err, onetime_tasks=ONETIME,
            config_folder=self.folder, ledger_path=self.ledger, runtime_factory=runtime,
        )
        self.assertEqual(code, cli.EXIT_OK, err)
        self.assertEqual(captured["spec"].class_name, "AutoCoffeeTask")
        self.assertEqual(captured["overrides"], {
            "Mode": "Peak", "Reward Claim Limit": 2, "Reserve Idle Stamina": 20,
            "Max Runs": 4,
        })

    def test_daily_dispatch_keeps_zero_budget_over_schedule_snapshot(self):
        rows = [daily_queue.task_row("AutoTrainingTask"), daily_queue.builtin_row("training")]
        settings = {daily_queue.QUEUE_KEY: rows, daily_queue.QUEUE_VERSION_KEY: 1,
                    "Training Total Stamina Budget": 120, "Run Auto Training": True}
        token = snapshots.save_snapshot(
            "src.tasks.AutoDailyTask.AutoDailyTask", "Daily", settings, config_folder=self.folder,
        )
        captured = {}
        code = cli.main(
            ["-t", "daily", "--dispatch", "--headless", "--budget", "0",
             "--schedule-snapshot", token],
            stdout=io.StringIO(), stderr=io.StringIO(), onetime_tasks=ONETIME,
            config_folder=self.folder, ledger_path=self.ledger,
            runtime_factory=lambda spec, overrides, *_: captured.update(overrides) or cli.EXIT_OK,
        )
        self.assertEqual(code, cli.EXIT_OK)
        self.assertEqual(captured["Training Total Stamina Budget"], 0)
        self.assertEqual(captured[daily_queue.QUEUE_KEY], [
            daily_queue.task_row("AutoTrainingTask", False), daily_queue.builtin_row("training", False),
            daily_queue.builtin_row("estate_assist"),
        ])
        self.assertEqual(snapshots.load_snapshot(token, config_folder=self.folder).settings, settings)

    def test_existing_instance_returns_two(self):
        self.pid.return_value = 4242
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(
            ["--coffee", "--budget", "2"], stdout=out, stderr=err,
            onetime_tasks=ONETIME, config_folder=self.folder, ledger_path=self.ledger,
            runtime_factory=lambda *a, **k: 0,
        )
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("已有 ok-spa 实例", err.getvalue())

    def test_runtime_failure_exit_code_passthrough(self):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(
            ["--coffee", "--budget", "2"], stdout=out, stderr=err,
            onetime_tasks=ONETIME, config_folder=self.folder, ledger_path=self.ledger,
            runtime_factory=lambda *a, **k: cli.EXIT_FAILED,
        )
        self.assertEqual(code, cli.EXIT_FAILED)


if __name__ == "__main__":
    unittest.main()
