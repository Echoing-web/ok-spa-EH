"""Offline tests for daily queue extensions, handoff policy and named profiles."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src import daily_queue, queue_policy
from src.daily import ModuleResult
from src.daily_plan import VERSION_KEY
from src.daily_queue import builtin_row, task_row
from src.daily_queue_runtime import QueueRuntime
from src.pending_charges import PendingChargeLedger
from src.profile_ledger import ProfileLedger
from src.queue_journal import QueueJournal, QueueJournalError
from src.queue_policy import QueueHandoff
from src.task_profiles import ProfileError


class _Manual:
    def __init__(self, executor=None, app=None):
        self.executor = executor
        self._app = app
        self.config = {}
        self._enabled = False
        self.running = False
        self.info = {}

    @property
    def enabled(self):
        return self._enabled


def manual_class(name, run):
    return type(name, (_Manual,), {"run": run})


class _Host:
    def __init__(self, config=None):
        self.enabled = True
        self.config = {"Read Only (No Claim)": False}
        if config:
            self.config.update(config)
        self.info = {}
        self.executor = SimpleNamespace(
            method=object(),
            interaction=SimpleNamespace(on_run=lambda: None),
            onetime_tasks=[],
        )
        self.builtin_calls = []
        self.cleanup_calls = []
        self.contexts = []
        self.recovery = SimpleNamespace(returned_home=True, reason="")
        self.published = {}

    def info_set(self, key, value):
        self.info[key] = value

    def _publish_plan_step(self, step_id, state, reason=""):
        self.published[step_id] = (state, reason)

    def _run_plan_group(self, kind, members):
        self.builtin_calls.append((kind, tuple(members)))
        from src.daily_plan import GROUP_BY_ID

        module = GROUP_BY_ID[kind].module
        return ModuleResult(
            module=module, status="completed", success=True, returned_home=True,
            steps={member: "completed" for member in members},
            report=f"{module} done.",
        )

    def _stopped_group_result(self, module, label, members):
        return ModuleResult(
            module=module, status="stopped", success=False, outcome="stopped",
            report=f"{label} stopped.", reasons={member: "stopped by user" for member in members},
        )

    def capture_failure(self, *args, **kwargs):
        pass

    def _queue_leave_page(self, target):
        self.cleanup_calls.append(target)
        self.contexts.append(getattr(self, "_queue_handoff_context", None))
        return self.recovery

    def add_manual(self, name, run, config=None):
        original = manual_class(name, run)(self.executor, None)
        original.config = dict(config or {})
        self.executor.onetime_tasks.append(original)
        return original


class TestQueueOptionsAndPolicy(unittest.TestCase):
    def test_task_options_cover_all_eight_manual_tasks_and_rows_validate(self):
        expected = {
            "AutoCoffeeTask", "AutoCoffeeIdleTask", "AutoTrainingTask",
            "AutoCardGameTask", "AutoHotelTask", "AutoBountyTask",
            "AutoStreetHuntTask", "AutoEstateTask",
        }
        self.assertEqual({option.task_id for option in daily_queue.TASK_OPTIONS}, expected)
        rows = [task_row(task_id) for task_id in sorted(expected)]
        clean = daily_queue.normalize_rows(rows)
        self.assertEqual([row["target"] for row in clean], sorted(expected))

    def test_queue_option_defaults_are_all_off(self):
        self.assertEqual(queue_policy.QUEUE_OPTION_DEFAULTS, {
            "Allow Task Spending": False,
            "Skip Coffee Reward on Handoff": False,
            "Abandon Red Vine Loss Reward on Handoff": False,
        })

    def test_unauthorized_spending_plans_force_zero_spend_or_skip(self):
        card = queue_policy.task_spending_plan("AutoCardGameTask", {
            "Claim Rewards": True, "Reward Claim Limit": 5,
            "Shop Enabled": True, "Refresh Shop": True,
        })
        self.assertTrue(card.runnable)
        self.assertTrue(card.would_spend)
        self.assertEqual(card.overrides, {
            "Claim Rewards": False, "Reward Claim Limit": 0,
            "Shop Enabled": False, "Refresh Shop": False, "Finale Mode": "Tally",
        })
        coffee = queue_policy.task_spending_plan("AutoCoffeeTask", {
            "Reward Claim Limit": 3, "Allow Travel Plan Refill": True,
        })
        self.assertTrue(coffee.runnable and coffee.would_spend)
        self.assertEqual(coffee.overrides, {
            "Reward Claim Limit": 0, "Allow Travel Plan Refill": False,
        })
        street = queue_policy.task_spending_plan("AutoStreetHuntTask", {
            "Claim Rewards": True, "Claim Limit": 2,
        })
        self.assertTrue(street.runnable and street.would_spend)
        self.assertEqual(street.overrides, {"Claim Rewards": False, "Claim Limit": 0})
        for task_id in ("AutoTrainingTask", "AutoHotelTask", "AutoCoffeeIdleTask"):
            plan = queue_policy.task_spending_plan(task_id, {})
            self.assertFalse(plan.runnable, task_id)
            self.assertTrue(plan.reason)
        for task_id in ("AutoBountyTask", "AutoEstateTask"):
            plan = queue_policy.task_spending_plan(task_id, {})
            self.assertTrue(plan.runnable)
            self.assertEqual(dict(plan.overrides), {})
        daily = queue_policy.task_spending_plan("AutoDailyTask", {
            "Run Auto Training": True,
        })
        self.assertTrue(daily.runnable and daily.would_spend)
        self.assertIs(daily.overrides["Allow Task Spending"], False)

    def test_builtin_spending_plans_skip_consuming_steps_and_override_gift_buy(self):
        for step in ("training", "coffee_topup", "consumable_topup"):
            plan = queue_policy.builtin_spending_plan(step, {})
            self.assertFalse(plan.runnable, step)
        gifts = queue_policy.builtin_spending_plan("gifts", {"Buy Missing Gifts": True})
        self.assertTrue(gifts.runnable and gifts.would_spend)
        self.assertEqual(dict(gifts.overrides), {"Buy Missing Gifts": False})
        self.assertTrue(queue_policy.builtin_spending_plan("estate", {}).runnable)
        self.assertTrue(queue_policy.builtin_spending_plan("roam", {}).runnable)

    def test_safe_spending_overrides_only_keep_declared_keys(self):
        self.assertEqual(
            queue_policy.safe_spending_overrides("AutoCardGameTask", {"Claim Rewards": True}),
            {"Claim Rewards": False},
        )
        self.assertEqual(
            queue_policy.safe_spending_overrides("TaskProfileTask", {"Allow Task Spending": True}),
            {"Allow Task Spending": False},
        )

    def test_coffee_reward_skip_requires_all_conditions(self):
        base = dict(
            target="AutoCoffeeTask", has_later=True, allow_spending=False,
            skip_coffee_reward=True, child_succeeded=True,
            child_config={"Reward Claim Limit": 0, "Allow Travel Plan Refill": False},
            child_rounds_confirmed=True,
        )
        self.assertTrue(queue_policy.coffee_reward_skip_allowed(QueueHandoff(**base)))
        for change in (
            {"skip_coffee_reward": False},
            {"has_later": False},
            {"child_succeeded": False},
            {"child_rounds_confirmed": None},
            {"child_rounds_confirmed": False},
            {"target": "AutoCoffeeIdleTask"},
            {"child_config": {"Reward Claim Limit": 1, "Allow Travel Plan Refill": False}},
            {"child_config": {"Reward Claim Limit": 0, "Allow Travel Plan Refill": True}},
        ):
            context = QueueHandoff(**{**base, **change})
            self.assertFalse(queue_policy.coffee_reward_skip_allowed(context), change)
        self.assertFalse(queue_policy.coffee_reward_skip_allowed(None))

    def test_red_vine_loss_skip_requires_verified_loss_and_no_claim(self):
        base = dict(
            target="AutoCardGameTask", has_later=True, allow_spending=False,
            skip_red_vine_loss=True, child_succeeded=False, loss_confirmed=True,
            child_config={"Claim Rewards": False, "Reward Claim Limit": 0},
        )
        self.assertTrue(queue_policy.red_vine_loss_skip_allowed(QueueHandoff(**base)))
        for change in (
            {"skip_red_vine_loss": False},
            {"has_later": False},
            {"child_succeeded": True},
            {"loss_confirmed": False},
            {"target": "AutoCoffeeTask"},
            {"child_config": {"Claim Rewards": True, "Reward Claim Limit": 5}},
        ):
            context = QueueHandoff(**{**base, **change})
            self.assertFalse(queue_policy.red_vine_loss_skip_allowed(context), change)
        self.assertTrue(queue_policy.red_vine_loss_skip_allowed(QueueHandoff(**{
            **base, "child_config": {"Claim Rewards": True, "Reward Claim Limit": 0},
        })))


class TestQueueRuntimeSpendingAndHandoff(unittest.TestCase):
    def test_unauthorized_queue_forces_zero_spend_and_skips_unrunnable_tasks(self):
        host = _Host()
        seen = {}

        def coffee(self):
            seen["coffee"] = dict(self.config)
            return True

        def card(self):
            seen["card"] = dict(self.config)
            return True

        def street(self):
            seen["street"] = dict(self.config)
            return True

        host.add_manual("AutoCoffeeTask", coffee, {
            "Reward Claim Limit": 5, "Allow Travel Plan Refill": True,
        })
        host.add_manual("AutoCardGameTask", card, {
            "Claim Rewards": True, "Reward Claim Limit": 5,
            "Shop Enabled": True, "Refresh Shop": True,
        })
        host.add_manual("AutoStreetHuntTask", street, {
            "Claim Rewards": True, "Claim Limit": 2,
        })
        host.add_manual("AutoTrainingTask", lambda self: self.fail("must be skipped"), {})
        host.add_manual("AutoHotelTask", lambda self: self.fail("must be skipped"), {})
        host.add_manual("AutoCoffeeIdleTask", lambda self: self.fail("must be skipped"), {})
        rows = [
            builtin_row("training"), task_row("AutoCoffeeTask"),
            task_row("AutoTrainingTask"), task_row("AutoCardGameTask"),
            task_row("AutoHotelTask"), task_row("AutoCoffeeIdleTask"),
            task_row("AutoStreetHuntTask"), builtin_row("estate"),
        ]
        outcome = QueueRuntime(host).run(rows)
        statuses = [record["status"] for record in outcome.records]
        self.assertEqual(statuses, [
            "skipped", "completed", "skipped", "completed",
            "skipped", "skipped", "completed", "completed",
        ])
        self.assertNotIn(("topup", ("training",)), host.builtin_calls)
        self.assertEqual(host.builtin_calls, [("estate", ("estate",))])
        self.assertEqual(seen["coffee"]["Reward Claim Limit"], 0)
        self.assertIs(seen["coffee"]["Allow Travel Plan Refill"], False)
        self.assertIs(seen["card"]["Claim Rewards"], False)
        self.assertEqual(seen["card"]["Reward Claim Limit"], 0)
        self.assertIs(seen["card"]["Shop Enabled"], False)
        self.assertIs(seen["card"]["Refresh Shop"], False)
        self.assertIs(seen["street"]["Claim Rewards"], False)
        self.assertEqual(seen["street"]["Claim Limit"], 0)
        # Disabled/unrunnable tasks did not reach cleanup; zero-spend tasks did.
        self.assertEqual(host.cleanup_calls, [
            "AutoCoffeeTask", "AutoCardGameTask", "AutoStreetHuntTask",
        ])
        # The original delegated configs stay untouched.
        originals = {type(task).__name__: task for task in host.executor.onetime_tasks}
        self.assertEqual(originals["AutoCardGameTask"].config["Reward Claim Limit"], 5)
        self.assertEqual(originals["AutoCoffeeTask"].config["Reward Claim Limit"], 5)
        self.assertTrue(any("forced off" in notice for notice in outcome.notices))
        self.assertTrue(any("skipped" in notice.lower() for notice in outcome.notices))

    def test_authorized_queue_keeps_task_spending_config_untouched(self):
        host = _Host({"Allow Task Spending": True})
        seen = {}

        def coffee(self):
            seen["coffee"] = dict(self.config)
            return True

        host.add_manual("AutoCoffeeTask", coffee, {
            "Reward Claim Limit": 5, "Allow Travel Plan Refill": True,
        })
        outcome = QueueRuntime(host).run([
            builtin_row("training"), task_row("AutoCoffeeTask"),
        ])
        self.assertEqual([r["status"] for r in outcome.records], ["completed", "completed"])
        self.assertEqual(host.builtin_calls, [("training", ("training",))])
        self.assertEqual(seen["coffee"]["Reward Claim Limit"], 5)
        self.assertIs(seen["coffee"]["Allow Travel Plan Refill"], True)

    def test_handoff_context_carries_flags_child_result_and_later_rows(self):
        host = _Host({
            "Allow Task Spending": False,
            "Skip Coffee Reward on Handoff": True,
            "Abandon Red Vine Loss Reward on Handoff": True,
        })
        host.add_manual("AutoCoffeeTask", lambda self: True, {
            "Reward Claim Limit": 4, "Allow Travel Plan Refill": True,
        })
        outcome = QueueRuntime(host).run([
            task_row("AutoCoffeeTask"), builtin_row("estate"),
        ])
        self.assertEqual(outcome.records[0]["status"], "completed")
        context = host.contexts[0]
        self.assertIsInstance(context, QueueHandoff)
        self.assertEqual(context.target, "AutoCoffeeTask")
        self.assertTrue(context.has_later)
        self.assertIs(context.allow_spending, False)
        self.assertIs(context.skip_coffee_reward, True)
        self.assertIs(context.skip_red_vine_loss, True)
        self.assertTrue(context.child_succeeded)
        self.assertIs(context.child_rounds_confirmed, True)
        self.assertEqual(context.child_config["Reward Claim Limit"], 0)
        self.assertIs(context.child_config["Allow Travel Plan Refill"], False)

    def test_last_row_handoff_has_no_later_context(self):
        host = _Host({"Skip Coffee Reward on Handoff": True})
        host.add_manual("AutoCoffeeTask", lambda self: True, {"Reward Claim Limit": 0})
        QueueRuntime(host).run([task_row("AutoCoffeeTask")])
        self.assertIs(host.contexts[0].has_later, False)


class TestQueueJournal(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "recovery" / "daily_queue_state.json"

    def test_begin_record_failure_confirm_skip_and_clear(self):
        journal = QueueJournal(self.path)
        rows = [task_row("AutoCoffeeTask"), task_row("AutoBountyTask"), builtin_row("estate")]
        state = journal.begin(
            rows, allow_spending=True, skip_coffee_reward=True,
            skip_red_vine_loss=True, now=100,
        )
        self.assertTrue(self.path.exists())
        self.assertEqual(state["pending"], [
            "task:AutoCoffeeTask", "task:AutoBountyTask", "builtin:estate",
        ])
        self.assertIs(state["Allow Task Spending"], True)
        loaded, error = journal.load()
        self.assertEqual(error, "")
        self.assertEqual(loaded, state)
        records = [
            {"key": "task:AutoCoffeeTask", "status": "failed", "reason": "coffee failed"},
            {"key": "task:AutoBountyTask", "status": "blocked", "reason": "blocked after cleanup"},
            {"key": "builtin:estate", "status": "blocked", "reason": "blocked after cleanup"},
        ]
        updated = journal.record_run(
            loaded, records, cancelled=False, cleanup_failed=True,
            cleanup_reason="unknown page",
        )
        self.assertTrue(QueueJournal.active_unresolved(updated))
        self.assertEqual(updated["active"], "task:AutoCoffeeTask")
        self.assertEqual(updated["active_status"], "failed")
        self.assertIn("coffee failed", updated["reason"])
        self.assertEqual(updated["pending"], [
            "task:AutoCoffeeTask", "task:AutoBountyTask", "builtin:estate",
        ])
        skipped = journal.confirm_and_skip_current()
        self.assertEqual(skipped[1], "task:AutoCoffeeTask")
        remaining = skipped[0]
        self.assertEqual(remaining["pending"], ["task:AutoBountyTask", "builtin:estate"])
        self.assertFalse(QueueJournal.active_unresolved(remaining))
        self.assertEqual(
            [row["key"] for row in QueueJournal.resume_rows(remaining)],
            ["task:AutoBountyTask", "builtin:estate"],
        )
        # Resuming never reuses the original spending/handoff authorization.
        flags = QueueJournal.resume_flags(remaining)
        self.assertIs(flags["Allow Task Spending"], False)
        self.assertIs(flags["Skip Coffee Reward on Handoff"], False)
        self.assertIs(flags["Abandon Red Vine Loss Reward on Handoff"], False)
        finished = journal.record_run(remaining, [
            {"key": "task:AutoBountyTask", "status": "completed", "reason": ""},
            {"key": "builtin:estate", "status": "completed", "reason": ""},
        ])
        self.assertIsNone(finished)
        self.assertFalse(self.path.exists())

    def test_corrupt_journal_fails_closed_and_stops_are_resumable(self):
        journal = QueueJournal(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{", encoding="utf-8")
        state, error = journal.load()
        self.assertIsNone(state)
        self.assertTrue(error)
        with self.assertRaises(QueueJournalError):
            journal.save({"version": 1})
        self.path.unlink()
        rows = [task_row("AutoCoffeeTask"), builtin_row("estate")]
        state = journal.begin(rows)
        stopped = journal.record_run(state, [
            {"key": "task:AutoCoffeeTask", "status": "stopped",
             "reason": "The task was stopped before this step started."},
            {"key": "builtin:estate", "status": "stopped",
             "reason": "The task was stopped before this step started."},
        ], cancelled=True)
        self.assertFalse(QueueJournal.active_unresolved(stopped))
        self.assertEqual(stopped["pending"], ["task:AutoCoffeeTask", "builtin:estate"])
        # A stopped current row (not just rows never started) stays pending too.
        stopped_current = journal.record_run(state, [
            {"key": "task:AutoCoffeeTask", "status": "stopped",
             "reason": "The task was stopped; no further input was sent."},
            {"key": "builtin:estate", "status": "stopped",
             "reason": "The task was stopped before this step started."},
        ], cancelled=True)
        self.assertFalse(QueueJournal.active_unresolved(stopped_current))
        self.assertEqual(stopped_current["pending"], ["task:AutoCoffeeTask", "builtin:estate"])


class TestTaskProfileLibrary(unittest.TestCase):
    def make_env(self):
        from src.tasks.AutoBountyTask import AutoBountyTask
        from src.tasks.AutoCardGameTask import AutoCardGameTask
        from src.tasks.AutoCoffeeTask import AutoCoffeeTask
        from src.tasks.AutoDailyTask import AutoDailyTask
        from src.tasks.AutoEstateTask import AutoEstateTask
        from src.tasks.AutoTrainingTask import AutoTrainingTask
        from src.tasks.TaskProfileTask import TaskProfileTask

        executor = Mock()
        tasks = [
            AutoEstateTask(executor, None),
            AutoDailyTask(executor, None),
            AutoCoffeeTask(executor, None),
            AutoCardGameTask(executor, None),
            AutoBountyTask(executor, None),
            AutoTrainingTask(executor, None),
        ]
        class TaskProfileTaskWithMock(TaskProfileTask):
            pass
        profile = TaskProfileTaskWithMock(executor, None)
        executor.onetime_tasks = [*tasks, profile]
        for task in [*tasks, profile]:
            task.config = dict(task.default_config)
        daily = tasks[1]
        daily.config.update({
            daily_queue.QUEUE_KEY: [builtin_row("estate"), task_row("AutoBountyTask")],
            daily_queue.QUEUE_VERSION_KEY: daily_queue.QUEUE_VERSION,
            "Allow Task Spending": True,
            "Skip Coffee Reward on Handoff": True,
            "Abandon Red Vine Loss Reward on Handoff": True,
            "Run Auto Training": True,
        })
        profile.config.update({
            "Selected Profile": "A",
            "Plan A": "estate,daily",
            "Profile Repeat": 2,
            "Profile Interval (s)": 5,
            "Profile Cooldown (s)": 1,
            "Profile Weekdays": "1,3,5",
        })
        profile._enabled = True
        return executor, {
            "profile": profile,
            "estate": tasks[0], "daily": daily, "coffee": tasks[2],
            "card": tasks[3], "bounty": tasks[4], "training": tasks[5],
        }

    def test_save_rename_apply_and_restore_spending_defaults(self):
        executor, env = self.make_env()
        profile = env["profile"]
        env["card"].config.update({
            "Claim Rewards": True, "Reward Claim Limit": 5,
            "Shop Enabled": True, "Refresh Shop": True,
        })
        env["coffee"].config.update({
            "Reward Claim Limit": 4, "Allow Travel Plan Refill": True,
        })
        saved = profile.save_named_profile("Night", plan_text="estate,daily,coffee")
        self.assertEqual(saved["steps"], ["estate", "daily", "coffee"])
        self.assertEqual(saved["cycles"]["repeat"], 2)
        self.assertEqual(saved["cycles"]["weekdays"], [1, 3, 5])
        self.assertEqual(
            saved["daily_queue"]["rows"],
            [builtin_row("estate"), task_row("AutoBountyTask")],
        )
        self.assertIn("AutoCardGameTask", saved["task_settings"])
        self.assertEqual(
            saved["task_settings"]["AutoCardGameTask"]["Claim Rewards"], True,
        )
        self.assertEqual(profile.named_profile_names(), ["Night"])
        with self.assertRaises(ProfileError):
            profile.save_named_profile("Night", plan_text="estate")
        profile.save_named_profile("Night", plan_text="estate,daily", overwrite=True)
        self.assertEqual(profile.named_profile_entry("Night")["steps"], ["estate", "daily"])
        profile.save_named_profile("Night", plan_text="estate,daily,coffee", overwrite=True)

        # Change live state to unsafe/changed values, then apply safely.
        env["card"].config.update({
            "Claim Rewards": True, "Reward Claim Limit": 3,
            "Shop Enabled": True, "Refresh Shop": True,
        })
        env["coffee"].config.update({
            "Reward Claim Limit": 9, "Allow Travel Plan Refill": True,
        })
        env["daily"].config.update({
            daily_queue.QUEUE_KEY: [builtin_row("roam")],
            "Allow Task Spending": True,
            "Skip Coffee Reward on Handoff": True,
            "Abandon Red Vine Loss Reward on Handoff": True,
        })
        profile.config["Allow Task Spending"] = True
        with patch("src.tasks.TaskProfileTask.default_ledger") as ledger_factory:
            ledger = Mock()
            ledger.path = Path(tempfile.gettempdir()) / "ok-spa-no-ledger"
            ledger.snapshot.return_value = SimpleNamespace(blocked=False)
            ledger_factory.return_value = ledger
            env["profile"].config.update({
                "Profile Repeat": 1, "Profile Interval (s)": 0,
                "Profile Cooldown (s)": 0, "Profile Weekdays": "",
            })
            self.assertTrue(profile.apply_named_profile("Night"))
        self.assertEqual(profile.config["Selected Named Profile"], "Night")
        self.assertIs(profile.config["Allow Task Spending"], False)
        self.assertEqual(profile.config["Profile Repeat"], 2)
        self.assertEqual(profile.config["Profile Weekdays"], "1,3,5")
        self.assertIs(env["card"].config["Claim Rewards"], False)
        self.assertEqual(env["card"].config["Reward Claim Limit"], 0)
        self.assertIs(env["card"].config["Shop Enabled"], False)
        self.assertIs(env["card"].config["Refresh Shop"], False)
        self.assertEqual(env["coffee"].config["Reward Claim Limit"], 0)
        self.assertIs(env["coffee"].config["Allow Travel Plan Refill"], False)
        self.assertEqual(
            env["daily"].config[daily_queue.QUEUE_KEY],
            [builtin_row("estate"), task_row("AutoBountyTask")],
        )
        self.assertIs(env["daily"].config["Allow Task Spending"], False)
        self.assertIs(env["daily"].config["Skip Coffee Reward on Handoff"], False)
        self.assertIs(env["daily"].config["Abandon Red Vine Loss Reward on Handoff"], False)

        # restore_spending restores the saved switches but never queue auth.
        with patch("src.tasks.TaskProfileTask.default_ledger") as ledger_factory:
            ledger = Mock()
            ledger.path = Path(tempfile.gettempdir()) / "ok-spa-no-ledger"
            ledger.snapshot.return_value = SimpleNamespace(blocked=False)
            ledger_factory.return_value = ledger
            env["profile"].config["Allow Task Spending"] = True
            profile.apply_named_profile("Night", restore_spending=True)
        self.assertIs(env["card"].config["Claim Rewards"], True)
        self.assertEqual(env["card"].config["Reward Claim Limit"], 5)
        self.assertIs(env["coffee"].config["Allow Travel Plan Refill"], True)
        self.assertIs(env["profile"].config["Allow Task Spending"], False)
        self.assertIs(env["daily"].config["Allow Task Spending"], False)

        profile.rename_named_profile("Night", "Evening")
        self.assertEqual(profile.named_profile_names(), ["Evening"])
        self.assertEqual(profile.config["Selected Named Profile"], "Evening")
        profile.delete_named_profile("Evening")
        self.assertEqual(profile.named_profile_names(), [])
        self.assertEqual(profile.config["Selected Named Profile"], "")

    def test_apply_is_atomic_and_checks_pending_charge_ledger(self):
        executor, env = self.make_env()
        profile = env["profile"]
        profile.save_named_profile("Strict", plan_text="estate,coffee")

        class RejectingConfig(dict):
            def __setitem__(self, key, value):
                if key == "Reward Claim Limit":
                    raise ValueError("refused")
                super().__setitem__(key, value)

        real_coffee_config = env["coffee"].config
        env["coffee"].config = RejectingConfig(real_coffee_config)
        before_profile = dict(profile.config)
        before_estate = dict(env["estate"].config)
        with patch("src.tasks.TaskProfileTask.default_ledger") as ledger_factory:
            ledger = Mock()
            ledger.path = Path(tempfile.gettempdir()) / "ok-spa-no-ledger"
            ledger.snapshot.return_value = SimpleNamespace(blocked=False)
            ledger_factory.return_value = ledger
            with self.assertRaises(ProfileError):
                profile.apply_named_profile("Strict")
        self.assertEqual(profile.config, before_profile)
        self.assertEqual(env["estate"].config, before_estate)
        env["coffee"].config = real_coffee_config

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        charges = PendingChargeLedger(Path(temp.name) / "pending_charges.json")
        record = charges.begin("energy")
        with patch("src.tasks.TaskProfileTask.default_ledger", return_value=charges):
            with self.assertRaisesRegex(ProfileError, "pending charge"):
                profile.apply_named_profile("Strict")
        charges.settle(record["id"])
        with patch("src.tasks.TaskProfileTask.default_ledger", return_value=charges):
            self.assertTrue(profile.apply_named_profile("Strict"))

    def test_export_import_roundtrip_library_daily_queue_and_reject_sensitive(self):
        executor, env = self.make_env()
        profile = env["profile"]
        profile.save_named_profile("Morning", plan_text="estate,daily")
        data = json.loads(profile.export_profiles_text())
        self.assertEqual(data["format"], "ok-spa-task-profiles")
        self.assertEqual(data["version"], 1)
        self.assertIn("Morning", data["library"]["profiles"])
        self.assertEqual(
            data["daily_queue"]["rows"],
            [builtin_row("estate"), task_row("AutoBountyTask")],
        )
        self.assertEqual(data["task_settings"]["AutoDailyTask"]["Allow Task Spending"], True)
        self.assertNotIn(daily_queue.QUEUE_KEY, data["task_settings"]["AutoDailyTask"])
        text = json.dumps(data, ensure_ascii=False)
        for forbidden in ("/", "\\\\", "@", "token"):
            self.assertNotIn(forbidden, text)

        # Import into a fresh environment with differing live values.
        executor2, env2 = self.make_env()
        profile2 = env2["profile"]
        profile2.config["Profile Repeat"] = 1
        env2["daily"].config[daily_queue.QUEUE_KEY] = [builtin_row("roam")]
        env2["daily"].config["Allow Task Spending"] = True
        profile2.apply_import(text)
        self.assertEqual(profile2.named_profile_names(), ["Morning"])
        self.assertEqual(
            env2["daily"].config[daily_queue.QUEUE_KEY],
            [builtin_row("estate"), task_row("AutoBountyTask")],
        )
        self.assertIs(env2["daily"].config["Allow Task Spending"], False)
        self.assertIs(env2["profile"].config["Allow Task Spending"], False)
        # Imported snapshot still has the user's saved switch; applying defaults safe.
        self.assertIs(
            profile2.named_profile_entry("Morning")["task_settings"]
            ["AutoDailyTask"]["Allow Task Spending"], True,
        )
        profile2.apply_named_profile("Morning", restore_spending=False)

        # Sensitive or malformed additions are rejected before any write.
        before = json.loads(json.dumps(profile2.config, default=str))
        broken_docs = []
        bad = json.loads(text)
        bad["library"]["profiles"]["Morning"]["task_settings"]["AutoEstateTask"]["Path"] = "C:/secret"
        broken_docs.append(json.dumps(bad))
        bad = json.loads(text)
        bad["task_settings"]["AutoEstateTask"]["Account UID"] = "123456789"
        broken_docs.append(json.dumps(bad))
        bad = json.loads(text)
        bad["library"]["profiles"]["x" * 33] = bad["library"]["profiles"].pop("Morning")
        broken_docs.append(json.dumps(bad))
        bad = json.loads(text)
        bad["library"]["profiles"]["Morning"]["steps"] = ["coffee", "estate"]
        broken_docs.append(json.dumps(bad))
        bad = json.loads(text)
        bad["daily_queue"]["rows"] = [{"key": "bad"}]
        broken_docs.append(json.dumps(bad))
        bad = json.loads(text)
        bad["unexpected"] = True
        broken_docs.append(json.dumps(bad))
        for broken in broken_docs:
            with self.subTest(broken=broken[:80]):
                with self.assertRaises(ProfileError):
                    profile2.apply_import(broken)
        self.assertEqual(profile2.config["Profile Repeat"], 2)
        self.assertEqual(profile2.config["_Profile Library"], before["_Profile Library"])

    def test_old_document_without_library_or_daily_queue_still_imports(self):
        executor, env = self.make_env()
        profile = env["profile"]
        old = json.dumps({
            "format": "ok-spa-task-profiles", "version": 1, "selected": "A",
            "plans": {"Plan A": "estate", "Plan B": "training,redvine"},
            "cycles": {"repeat": 3, "interval": 0, "cooldown": 1, "weekdays": []},
            "task_settings": {"AutoEstateTask": {"OCR Threshold": 0.8}},
        })
        profile.apply_import(old)
        self.assertEqual(profile.config["Profile Repeat"], 3)
        self.assertEqual(env["estate"].config["OCR Threshold"], 0.8)
        self.assertEqual(profile.named_profile_names(), [])

    def test_named_profile_execution_uses_snapshot_and_forces_zero_spend(self):
        executor, env = self.make_env()
        profile = env["profile"]
        env["coffee"].config.update({
            "Reward Claim Limit": 4, "Allow Travel Plan Refill": True,
        })
        profile.save_named_profile("CoffeeOnly", plan_text="coffee")
        env["coffee"].config.update({
            "Reward Claim Limit": 9, "Allow Travel Plan Refill": True,
        })
        profile.config.update({
            "Selected Named Profile": "CoffeeOnly",
            "Profile Action": "Start",
            "Allow Task Spending": False,
        })
        captured = {}

        def fake_execute(path, name, steps, settings, action, ready, run_step, **kwargs):
            captured["steps"] = steps
            captured["settings"] = settings
            captured["cycles"] = kwargs.get("cycles")
            child_result = run_step("coffee")
            captured["child_result"] = child_result
            captured["child_config"] = seen_child["config"]
            return "The plan is complete."

        seen_child = {}
        with patch("src.tasks.TaskProfileTask.execute", side_effect=fake_execute), \
                patch("src.tasks.TaskProfileTask.default_ledger") as ledger_factory, \
                patch("src.tasks.TaskProfileTask.TaskRewardsSession"), \
                patch("src.tasks.TaskProfileTask.RewardsReader"), \
                patch("src.tasks.TaskProfileTask.prepare_foreground"), \
                patch("src.tasks.TaskProfileTask.app_of", return_value=None):
            ledger = Mock()
            ledger.path = Path(tempfile.gettempdir()) / "ok-spa-profile-test.json"
            ledger.snapshot.return_value = SimpleNamespace(blocked=False)
            ledger_factory.return_value = ledger

            def fake_child_run(self):
                seen_child["config"] = dict(self.config)
                return True

            with patch.object(type(env["coffee"]), "run", fake_child_run):
                message = profile._run_plan()
        self.assertEqual(message, "The plan is complete.")
        self.assertEqual(captured["steps"], ("coffee",))
        self.assertEqual(captured["settings"]["coffee"]["Reward Claim Limit"], 4)
        self.assertEqual(seen_child["config"]["Reward Claim Limit"], 0)
        self.assertIs(seen_child["config"]["Allow Travel Plan Refill"], False)

        # Training cannot be forced to zero spend: fail before running anything.
        profile.save_named_profile("Training", plan_text="training")
        profile.config["Selected Named Profile"] = "Training"
        with patch("src.tasks.TaskProfileTask.execute") as execute_mock:
            with self.assertRaisesRegex(ProfileError, "requires resource spending"):
                profile._run_plan()
        execute_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class TestQueueJournalIntegration(unittest.TestCase):
    def make_task(self, rows, config=None):
        from src.tasks.AutoDailyTask import AutoDailyTask

        task = AutoDailyTask(Mock(), None)
        task._enabled = True
        task.config = dict(task.default_config)
        task.next_frame = Mock(return_value=np.zeros((1080, 1920, 3), dtype=np.uint8))
        task.config.update({
            daily_queue.QUEUE_VERSION_KEY: daily_queue.QUEUE_VERSION,
            daily_queue.QUEUE_KEY: rows,
            "Read Only (No Claim)": False,
        })
        if config:
            task.config.update(config)
        task.executor.onetime_tasks = []
        task.log_info = Mock()
        task.log_warning = Mock()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        task._reports_dir = lambda: Path(temporary.name) / "reports"
        task._queue_journal_override = QueueJournal(None)
        return task

    def add_manual(self, task, name, func):
        original = manual_class(name, func)(task.executor, None)
        original.config = {}
        task.executor.onetime_tasks.append(original)
        return original

    def test_unresolved_item_blocks_next_run_until_confirmed_then_resumes_with_spending_off(self):
        from src.tasks import AutoDailyTask as module

        rows = [
            task_row("AutoCoffeeTask"),
            task_row("AutoCardGameTask"),
        ]
        task = self.make_task(rows, {
            "Allow Task Spending": True,
            "Skip Coffee Reward on Handoff": True,
            "Abandon Red Vine Loss Reward on Handoff": True,
        })
        calls = []

        def coffee(self):
            calls.append("coffee")
            return False

        coffee_original = self.add_manual(task, "AutoCoffeeTask", coffee)

        card_configs = []
        def card(self):
            card_configs.append(dict(self.config))
            calls.append("card")
            self.info["Task Result"] = "Card finished."
            return True

        self.add_manual(task, "AutoCardGameTask", card)
        cleanup = Mock(side_effect=[
            SimpleNamespace(returned_home=False, reason="coffee cleanup failed"),
            SimpleNamespace(returned_home=True, reason=""),
        ])
        task._queue_leave_page = cleanup
        ledger = SimpleNamespace(blocked=False)

        with patch.object(module, "close_game_after_daily", return_value=None), \
                patch.object(module, "record_event"), \
                patch.object(module, "record_diagnostic"), \
                patch("src.pending_charges.default_ledger",
                      side_effect=lambda: SimpleNamespace(snapshot=lambda: ledger)):
            self.assertFalse(task.run())
            self.assertEqual(calls, ["coffee"])
            state, error = task.queue_recovery_state()
            self.assertEqual(error, "")
            self.assertTrue(task.queue_has_unresolved_item())
            self.assertTrue(task.has_pending_queue_progress())
            self.assertEqual(state["pending"], ["task:AutoCoffeeTask", "task:AutoCardGameTask"])
            self.assertEqual(state["active"], "task:AutoCoffeeTask")
            self.assertTrue(state["active_unresolved"])
            self.assertIn("coffee cleanup failed", state["reason"])
            self.assertTrue(state["Allow Task Spending"])
            self.assertTrue(state["Skip Coffee Reward on Handoff"])
            self.assertTrue(state["Abandon Red Vine Loss Reward on Handoff"])

            # The unresolved journal blocks a second run before any task or cleanup input.
            self.assertFalse(task.run())
            self.assertEqual(calls, ["coffee"])
            self.assertEqual(cleanup.call_count, 1)

            # A blocked pending-charge ledger also blocks confirm-and-skip.
            ledger.blocked = True
            with self.assertRaisesRegex(QueueJournalError, "pending charge"):
                task.confirm_and_skip_current()
            ledger.blocked = False
            self.assertTrue(task.confirm_and_skip_current())
            self.assertFalse(task.queue_has_unresolved_item())
            saved, error = task.queue_recovery_state()
            self.assertEqual(error, "")
            self.assertEqual(saved["pending"], ["task:AutoCardGameTask"])
            self.assertEqual(saved["done"][-1], "task:AutoCoffeeTask")
            self.assertFalse(saved["active_unresolved"])

            # Resuming the remaining row never reuses the original spending/skip flags.
            self.assertTrue(task.run())
            self.assertEqual(calls, ["coffee", "card"])
            self.assertEqual(card_configs[0]["Claim Rewards"], False)
            self.assertEqual(card_configs[0]["Reward Claim Limit"], 0)
            self.assertEqual(card_configs[0]["Shop Enabled"], False)
            self.assertEqual(card_configs[0]["Refresh Shop"], False)
            self.assertFalse(task.has_pending_queue_progress())
            self.assertIsNone(task.queue_recovery_state()[0])

            # The original task config was not rewritten by the forced overrides.
            self.assertTrue(task.config["Allow Task Spending"])
            self.assertTrue(task.config["Skip Coffee Reward on Handoff"])
            self.assertFalse(coffee_original.enabled)

    def test_pending_ledger_blocks_authorized_start_and_corrupt_journal_fails_closed(self):
        from src.tasks import AutoDailyTask as module

        task = self.make_task([task_row("AutoCardGameTask")], {
            "Allow Task Spending": True,
        })
        original = self.add_manual(task, "AutoCardGameTask", lambda self: True)
        task._queue_leave_page = Mock(return_value=SimpleNamespace(returned_home=True, reason=""))
        blocked = SimpleNamespace(blocked=True)
        with patch.object(module, "close_game_after_daily", return_value=None), \
                patch.object(module, "record_event"), \
                patch.object(module, "record_diagnostic"), \
                patch("src.pending_charges.default_ledger",
                      return_value=SimpleNamespace(snapshot=lambda: blocked)):
            self.assertFalse(task.run())
            self.assertFalse(task.has_pending_queue_progress())
            self.assertIn("pending charge", str(task.info.get("Task Result", "")))
            task._queue_leave_page.assert_not_called()
            self.assertFalse(original.enabled)

        corrupt = QueueJournal(None)
        corrupt._memory = {"version": 999}
        task2 = self.make_task([task_row("AutoCardGameTask")])
        task2.add_manual_call = self.add_manual(task2, "AutoCardGameTask", lambda self: True)
        task2._queue_journal_override = corrupt
        task2._queue_leave_page = Mock()
        with patch.object(module, "close_game_after_daily", return_value=None), \
                patch.object(module, "record_event"), \
                patch.object(module, "record_diagnostic"):
            self.assertFalse(task2.run())
            self.assertTrue(task2.has_pending_queue_progress())
            task2._queue_leave_page.assert_not_called()


class TestQueueExitAdapters(unittest.TestCase):
    @staticmethod
    def _handoff(**overrides):
        values = dict(
            target="AutoCoffeeTask", has_later=True, allow_spending=False,
            skip_coffee_reward=True, skip_red_vine_loss=True,
            child_succeeded=True, child_reason="", child_config={
                "Reward Claim Limit": 0, "Allow Travel Plan Refill": False,
            },
            child_rounds_confirmed=True, loss_confirmed=True,
        )
        values.update(overrides)
        return QueueHandoff(**values)

    def test_coffee_adapter_preserves_or_clicks_once_only_when_eligible(self):
        from src.daily_queue_exit import _leave_coffee

        task = SimpleNamespace(enabled=True)
        ok = SimpleNamespace(returned_home=True, reason="", start_page="coffee", end_page="world")
        with patch("src.daily_queue_exit._coffee_is_reward", return_value=(False, "")), \
                patch("src.coffee.navigation.leave_workshop", return_value=ok) as leave:
            self.assertIs(_leave_coffee(task, self._handoff()), ok)
            leave.assert_called_once_with(task)

        with patch("src.daily_queue_exit._coffee_is_reward", return_value=(True, "")), \
                patch("src.coffee.navigation.leave_workshop") as leave:
            blocked = _leave_coffee(task, self._handoff(skip_coffee_reward=False))
            self.assertFalse(blocked.returned_home)
            self.assertEqual(blocked.reason, "coffee_reward_preserved")
            leave.assert_not_called()
            no_later = _leave_coffee(task, self._handoff(has_later=False))
            self.assertEqual(no_later.reason, "coffee_reward_preserved")
            unconfirmed = _leave_coffee(task, self._handoff(child_rounds_confirmed=False))
            self.assertEqual(unconfirmed.reason, "coffee_reward_preserved")

        created = []

        class FakeCoffeeSession:
            def __init__(self, owner):
                self.owner = owner
                self.clicks = []
                self.closed = False
                created.append(self)

            def screen(self):
                return "frame"

            def click(self, *args, **kwargs):
                self.clicks.append((args, kwargs))

            def close(self):
                self.closed = True

        with patch("src.daily_queue_exit._coffee_is_reward", return_value=(True, "")), \
                patch("src.daily_queue_exit._coffee_reward_image",
                      side_effect=[True, False]), \
                patch("src.coffee.adapter.CoffeeSession", FakeCoffeeSession), \
                patch("src.coffee.navigation.leave_workshop", return_value=ok) as leave:
            self.assertIs(_leave_coffee(task, self._handoff()), ok)
            session = created[-1]
            self.assertEqual(session.clicks, [((621, 988), {"delay": 0.8})])
            self.assertTrue(session.closed)
            leave.assert_called_once_with(task)

        # An unchanged reward page is not retried and gets no second click.
        created.clear()
        with patch("src.daily_queue_exit._coffee_is_reward", return_value=(True, "")), \
                patch("src.daily_queue_exit._coffee_reward_image",
                      side_effect=[True, True]), \
                patch("src.coffee.adapter.CoffeeSession", FakeCoffeeSession), \
                patch("src.coffee.navigation.leave_workshop") as leave:
            result = _leave_coffee(task, self._handoff())
            self.assertEqual(result.reason, "coffee_skip_unconfirmed")
            self.assertEqual(len(created[-1].clicks), 1)
            self.assertTrue(created[-1].closed)
            leave.assert_not_called()

        # Changed before clicking: no input at all.
        created.clear()
        with patch("src.daily_queue_exit._coffee_is_reward", return_value=(True, "")), \
                patch("src.daily_queue_exit._coffee_reward_image", return_value=False), \
                patch("src.coffee.adapter.CoffeeSession", FakeCoffeeSession), \
                patch("src.coffee.navigation.leave_workshop") as leave:
            result = _leave_coffee(task, self._handoff())
            self.assertEqual(result.reason, "coffee_page_changed")
            self.assertEqual(created[-1].clicks, [])
            leave.assert_not_called()

    @staticmethod
    def _loss_lines(exit_cx=630, exit_cy=990):
        return [
            {"t": "挑战失败", "cx": 300, "cy": 400},
            {"t": "领取奖励", "cx": 300, "cy": 800},
            {"t": "退出", "cx": exit_cx, "cy": exit_cy},
        ]

    def test_card_loss_exit_requires_unambiguous_label_and_verified_page(self):
        from src.daily_queue_exit import _card_loss_exit

        self.assertIsNotNone(_card_loss_exit(self._loss_lines()))
        self.assertIsNone(_card_loss_exit(self._loss_lines(exit_cx=200)))
        self.assertIsNone(_card_loss_exit(self._loss_lines() + [
            {"t": "退出", "cx": 640, "cy": 1000},
        ]))
        self.assertIsNone(_card_loss_exit([
            {"t": "挑战失败", "cx": 300, "cy": 400},
            {"t": "退出", "cx": 630, "cy": 990},
        ]))

    def test_cardgame_adapter_preserves_ambiguous_or_unchanged_loss_and_exits_once(self):
        from src.daily_queue_exit import _leave_cardgame

        task = SimpleNamespace(enabled=True, next_frame=lambda: "raw", ocr=lambda frame: [])
        card_handoff = lambda **kw: self._handoff(
            target="AutoCardGameTask", child_succeeded=False,
            child_config={"Claim Rewards": False, "Reward Claim Limit": 0},
            **kw,
        )

        with patch("src.cardgame.adapter.reference_frame", return_value="image"), \
                patch("src.daily_queue_exit._card_ocr",
                      return_value=self._loss_lines()), \
                patch("src.cardgame.adapter.CardSession") as session_cls, \
                patch("src.daily_queue_exit._leave_cardgame_after") as after:
            result = _leave_cardgame(task, card_handoff(skip_red_vine_loss=False))
            self.assertEqual(result.reason, "red_vine_loss_preserved")
            session_cls.assert_not_called()
            after.assert_not_called()

            with patch("src.daily_queue_exit._card_loss_exit", return_value=None):
                ambiguous = _leave_cardgame(task, card_handoff())
            self.assertEqual(ambiguous.reason, "red_vine_exit_unconfirmed")
            session_cls.assert_not_called()
            after.assert_not_called()

        created = []

        class FakeCardSession:
            fresh_lines = self._loss_lines()
            after_lines = [{"t": "结算完成", "cx": 300, "cy": 400}]

            def __init__(self, owner):
                self.owner = owner
                self.clicks = []
                self.screen_calls = 0
                created.append(self)

            def screen(self):
                self.screen_calls += 1
                return "fresh" if self.screen_calls == 1 else "after"

            def ocr(self, frame):
                return self.fresh_lines if frame == "fresh" else self.after_lines

            def click(self, *args, **kwargs):
                self.clicks.append((args, kwargs))

        success = SimpleNamespace(returned_home=True, reason="", start_page="card_result", end_page="home")
        with patch("src.cardgame.adapter.reference_frame", return_value="image"), \
                patch("src.daily_queue_exit._card_ocr",
                      return_value=self._loss_lines()), \
                patch("src.cardgame.adapter.CardSession", FakeCardSession), \
                patch("src.daily_queue_exit._leave_cardgame_after",
                      return_value=success) as after:
            self.assertIs(_leave_cardgame(task, card_handoff()), success)
            self.assertEqual(created[-1].clicks, [((630, 990), {"delay": 0.8})])
            after.assert_called_once_with(task, session=created[-1])

        # The same loss + exit label after one click is not retried.
        created.clear()
        FakeCardSession.after_lines = self._loss_lines()
        with patch("src.cardgame.adapter.reference_frame", return_value="image"), \
                patch("src.daily_queue_exit._card_ocr",
                      return_value=self._loss_lines()), \
                patch("src.cardgame.adapter.CardSession", FakeCardSession), \
                patch("src.daily_queue_exit._leave_cardgame_after") as after:
            result = _leave_cardgame(task, card_handoff())
            self.assertEqual(result.reason, "red_vine_exit_unconfirmed")
            self.assertEqual(len(created[-1].clicks), 1)
            after.assert_not_called()

        # Non-loss pages delegate to the bounded home navigation.
        with patch("src.cardgame.adapter.reference_frame", return_value="image"), \
                patch("src.daily_queue_exit._card_ocr", return_value=[]), \
                patch("src.daily_queue_exit._leave_cardgame_after",
                      return_value=success) as after:
            self.assertIs(_leave_cardgame(task, card_handoff()), success)
            after.assert_called_once_with(task, session=None)

    def test_hotel_adapter_uses_verified_actions_or_sends_nothing(self):
        from src.daily_queue_exit import _leave_hotel

        created = []

        class FakeHotelSession:
            def __init__(self, owner):
                self.clicks = []
                self.released = 0
                created.append(self)
                self.screen_calls = 0

            def screen(self):
                self.screen_calls += 1
                return "hotel-frame"

            def click(self, x, y, delay=0):
                self.clicks.append((x, y, delay))

            def release_held(self):
                self.released += 1

        task = SimpleNamespace(enabled=True)
        no_action = lambda view: None
        with patch("src.hotel.adapter.HotelSession", FakeHotelSession), \
                patch("src.hotel.vision.FrameView", side_effect=lambda image, t: image), \
                patch("src.hotel.vision.returned_home", return_value=False), \
                patch("src.hotel.vision.settlement_exit_action", no_action), \
                patch("src.hotel.vision.abort_settlement_action", no_action), \
                patch("src.hotel.vision.early_settlement_exit_action", no_action), \
                patch("src.hotel.vision.abort_confirm_action", no_action), \
                patch("src.hotel.vision.early_settle_confirm_action", no_action), \
                patch("src.hotel.vision.pause_quit_action", no_action):
            result = _leave_hotel(task)
            self.assertFalse(result.returned_home)
            self.assertEqual(result.reason, "unsupported_page")
            self.assertEqual(created[-1].clicks, [])
            self.assertEqual(created[-1].released, 1)

        created.clear()
        action = SimpleNamespace(kind="click", point=(100, 200), label="退出")
        with patch("src.hotel.adapter.HotelSession", FakeHotelSession), \
                patch("src.hotel.vision.FrameView", side_effect=lambda image, t: image), \
                patch("src.hotel.vision.returned_home", side_effect=[False, True]), \
                patch("src.hotel.vision.settlement_exit_action", return_value=action), \
                patch("src.hotel.vision.abort_settlement_action", no_action), \
                patch("src.hotel.vision.early_settlement_exit_action", no_action), \
                patch("src.hotel.vision.abort_confirm_action", no_action), \
                patch("src.hotel.vision.early_settle_confirm_action", no_action), \
                patch("src.hotel.vision.pause_quit_action", no_action):
            result = _leave_hotel(task)
            self.assertTrue(result.returned_home)
            self.assertEqual(created[-1].clicks, [(100, 200, 0.6)])
            self.assertEqual(len(result.steps), 1)
            self.assertEqual(created[-1].released, 1)

        created.clear()
        with patch("src.hotel.adapter.HotelSession", FakeHotelSession), \
                patch("src.hotel.vision.FrameView", side_effect=lambda image, t: image), \
                patch("src.hotel.vision.returned_home", return_value=True):
            result = _leave_hotel(task)
            self.assertTrue(result.returned_home)
            self.assertEqual(created[-1].clicks, [])
            self.assertEqual(created[-1].released, 1)

    def test_bounty_adapter_only_presses_esc_on_safe_back_pages_and_stops_on_unknown(self):
        from src.bounty.model import Page
        from src.daily_queue_exit import _leave_bounty

        created = []
        pages = []

        class FakeBountySession:
            def __init__(self, owner):
                self.keys = []
                self.sleeps = []
                created.append(self)

            def press_key(self, *args, **kwargs):
                self.keys.append((args, kwargs))

            def sleep(self, seconds):
                self.sleeps.append(seconds)

        class FakeBountyVision:
            def __init__(self, owner):
                pass

            def observe(self, frame):
                return SimpleNamespace(page=pages.pop(0))

        frames = ["a", "b", "c"]
        task = SimpleNamespace(enabled=True, next_frame=lambda: frames.pop(0))
        pages.extend([Page.MENU_ENTRY, Page.BOARD, Page.WORLD])
        with patch("src.bounty.frames.normalize_frame", side_effect=lambda raw: raw), \
                patch("src.bounty.navigation.BountySession", FakeBountySession), \
                patch("src.bounty.vision.BountyVision", FakeBountyVision):
            result = _leave_bounty(task)
            self.assertTrue(result.returned_home)
            self.assertEqual(len(created[-1].keys), 2)
            self.assertTrue(all(args[0] == "esc" for args, _ in created[-1].keys))
            self.assertEqual(len(result.steps), 2)

        created.clear()
        pages.extend([Page.CONFIRM])
        task = SimpleNamespace(enabled=True, next_frame=lambda: "a")
        with patch("src.bounty.frames.normalize_frame", side_effect=lambda raw: raw), \
                patch("src.bounty.navigation.BountySession", FakeBountySession), \
                patch("src.bounty.vision.BountyVision", FakeBountyVision):
            result = _leave_bounty(task)
            self.assertFalse(result.returned_home)
            self.assertEqual(result.reason, "unsupported_page")
            self.assertEqual(created[-1].keys, [])
            self.assertEqual(result.steps, ())

    def test_street_adapter_returns_home_and_reports_unconfirmed_exit(self):
        from src.daily_queue_exit import _leave_street
        from src.street_hunt.model import HuntExit

        created = []
        home_error = [None]

        class FakeStreetSession:
            def __init__(self, owner):
                created.append(self)

            def screen(self):
                return SimpleNamespace(shape=(1080, 1920, 3))

        class FakeNavigator:
            def __init__(self, session, vision, actions):
                self.session = session
                self.vision = vision
                self.actions = actions

            def home(self):
                if home_error[0] is not None:
                    raise home_error[0]

        task = SimpleNamespace(enabled=True)
        with patch("src.street_hunt.calibration.load_calibration", return_value={}), \
                patch("src.street_hunt.calibration.unverified_attempts_allowed",
                      return_value=True), \
                patch("src.street_hunt.calibration.resolve_profile",
                      return_value=SimpleNamespace(actions="actions")), \
                patch("src.street_hunt.navigation.StreetSession", FakeStreetSession), \
                patch("src.street_hunt.navigation.StreetNavigator", FakeNavigator), \
                patch("src.street_hunt.vision.StreetVision", return_value="vision"):
            result = _leave_street(task)
            self.assertTrue(result.returned_home)
            self.assertEqual(result.start_page, "street")
            self.assertEqual(result.end_page, "world")

            home_error[0] = HuntExit("未能确认回到大世界")
            result = _leave_street(task)
            self.assertFalse(result.returned_home)
            self.assertEqual(result.reason, "street_exit_unconfirmed")

            home_error[0] = OSError("no calibration")
            result = _leave_street(task)
            self.assertEqual(result.reason, "calibration_unavailable")
