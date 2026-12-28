"""No live input: fixed daily targets, bottle accounting and a real training list."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src import training_options as options
from src.daily import ModuleResult
from src.daily_queue import builtin_row
from src.daily_queue_runtime import QueueRuntime
from src.daily_rewards import RewardsError, TaskRewardsSession
from src.daily_rewards_reader import normalize_frame
from src.daily_stabilizer import Offer, _offer, _single_digit, daily_remaining, refill_button
from src.pending_charges import PendingChargeError, PendingChargeLedger
from src.runtime_clock import ActiveClock
from src.tasks.AutoDailyTask import AutoDailyTask
from src.tasks.AutoTrainingTask import AutoTrainingTask
from src.training import TrainingRunner
from src.training_energy import StabilizerReceipt, TrainingEnergy, TrainingEnergyError
from tests.TestAutoTraining import _FakeTrainingFlow
from tests.TestDailyQueueRuntime import Host
from tests.TestDailyRewards import FakeSession, blank, world


class TestDailyStabilizer(TestCase):
    def test_default_is_disabled_and_standalone_cannot_inherit_permission(self):
        task = AutoDailyTask(Mock(), None)
        key = options.DAILY_STABILIZER_LIMIT
        self.assertEqual(task.default_config[key], 0)
        self.assertNotIn(key, AutoTrainingTask(Mock(), None).default_config)
        for value in (0, 1, 2, 3):
            self.assertIsNone(task.validate_config(key, value))
        for value in (True, None, "1", 1.5, -1, 4):
            self.assertIsNotNone(task.validate_config(key, value))

    def test_exact_pending_objective_has_its_own_counter_and_points(self):
        row = [("累计消耗150点精力", 448, 224),
               ("进度120/150", 426, 272), ("+60", 890, 244)]
        self.assertEqual(daily_remaining(row), 30)
        for bad in [[], row[:-1], row + row, row + [("进度30/150", 423, 271)],
                    [row[0], ("进度60/150", 426, 383), row[2]],
                    [row[0], ("进度150/150", 426, 271), row[2]],
                    [row[0], ("进度0/150", 426, 271), ("+20", 890, 244)]]:
            self.assertIsNone(daily_remaining(bad))

    def test_real_training_list_has_a_visible_plus_not_just_a_balance(self):
        file = Path(__file__).parent / "images/training_overview_16x9.png"
        frame = normalize_frame(cv2.imread(str(file)))
        self.assertTrue(refill_button(frame))
        frame[27:56, 1106:1137] = 0
        self.assertFalse(refill_button(frame))
        self.assertFalse(refill_button(np.full_like(frame, 255)))

    def test_safe_entry_guards(self):
        session = Mock()
        for kwargs, eligible in [
            ({}, False),
            ({"daily_stabilizer_limit": 1}, True),
            ({"daily_stabilizer_limit": 1, "reserve": 90}, False),
            ({"daily_stabilizer_limit": 1, "total_budget": 29}, False),
            ({"daily_stabilizer_limit": 1, "skip_unavailable": True}, False),
            ({"daily_stabilizer_limit": 1, "dungeon": "永恒与瞬息"}, False),
            ({"daily_stabilizer_limit": 1, "dungeon": None, "goal_material": None}, False),
        ]:
            runner = TrainingRunner(session, journal=PendingChargeLedger(),
                                    **{"dungeon": "实战锻炼", **kwargs})
            self.assertEqual(runner._needs_stabilizer_check(0), eligible, kwargs)
            self.assertEqual(runner._needs_stabilizer_check(30), eligible, kwargs)
            self.assertEqual(runner._needs_stabilizer_check(240),
                             bool(runner.stabilizer and runner.budget.can_afford_next(240)))

    def test_bottle_is_not_a_boolean_inventory_or_floating_point_receipt(self):
        for bad in [StabilizerReceipt(False, 60), StabilizerReceipt(0, 60.0),
                    StabilizerReceipt(0, 61.25), StabilizerReceipt(0, None)]:
            policy = TrainingEnergy(allow_energy_use=True, stabilizer_max=1)
            policy.next_step(0, 1, entered=True)
            with self.assertRaises(TrainingEnergyError):
                policy.confirm_stabilizer(bad)
            self.assertIsNotNone(policy.pending_use)

    def test_only_writable_builtin_daily_passes_the_limit(self):
        for task_type, read_only, expected in [(AutoDailyTask, False, 2),
                                                (AutoDailyTask, True, 0),
                                                (AutoTrainingTask, False, 0)]:
            task = task_type(Mock(), None)
            task.config = dict(task.default_config)
            task.config.update({options.DAILY_STABILIZER_LIMIT: 2, "Read Only (No Claim)": read_only,
                                options.TRAINING_DUNGEON_CATEGORY: "日常筹备", "日常筹备": "实战锻炼"})
            with patch("src.tasks.AutoDailyTask.TrainingRunner") as runner:
                runner.return_value.run.return_value.outcome = "skipped"
                task._run_training()
                self.assertEqual(runner.call_args.kwargs.get("daily_stabilizer_limit", 0), expected)

    def test_modal_requires_item_name_amount_selection_and_enabled_confirm(self):
        # OCR contract, not a screenshot of a usable dialog.
        def read(label="消耗1瓶稳定剂,恢复60点精力", count="3", selected=True, enabled=True):
            reader = Mock()
            reader.words.side_effect = [
                [("补充精力", 196, 116)], [("取消", 453, 580), ("确认", 794, 580)],
                [(count, 557, 345)], [(label, 591, 411)],
            ]
            values = np.full((27, 55), 230, np.uint8)
            if enabled:
                values[4:11] = 30
            with patch("src.daily_stabilizer._selected", return_value=selected), \
                    patch("src.daily_stabilizer.gray", return_value=values):
                return _offer(reader, blank())

        self.assertEqual(read(), Offer(3, (794, 580)))
        for title in ("消耗60反应釜晶体,恢复60点精力", "使用1瓶限时稳定剂恢复60点精力",
                      "消耗1瓶稳定剂恢复30点精力", "消耗2瓶稳定剂恢复60点精力",
                      "使用1瓶稳定剂恢复60点精力购买", "+60"):
            self.assertIsNone(read(title).confirm)
        for kwargs in [dict(selected=False), dict(enabled=False), dict(count="0"),
                       dict(count="6/8"), dict(count="1.0"), dict(count="3O")]:
            self.assertIsNone(read(**kwargs).confirm)

    def test_compact_quote_keeps_timer_and_currency_separate(self):
        # OCR geometry only. No game image, actor data or input.
        def read(*, label="消耗1稳定剂补充60精力", selected=True, stock="7", balance="12/240",
                 title=(364, 194), confirm=(754, 508), extra=()):
            terms = [(balance, 1121, 41), ("精力补充", *title), ("选择精力补充方式", 427, 232),
                     (stock, 590, 346), ("2500", 690, 346),
                     (label, 639, 392), ("下次恢复00:03:21|完全恢复00:45:21", 626, 463),
                     ("取消", 525, 508), ("确认", *confirm), *extra]

            def words(image, x, y, right, bottom, *args):
                return [(s, u, v) for s, u, v in terms if x <= u < right and y <= v < bottom]

            reader = Mock()
            reader.words.side_effect = words
            shade = np.full((27, 55), 230, np.uint8)
            shade[4:11] = 30
            with patch("src.daily_stabilizer._selected", return_value=selected), \
                    patch("src.daily_stabilizer.gray", return_value=shade):
                return _offer(reader, blank())

        item = read()
        self.assertIsNotNone(item)
        self.assertEqual((item.bottles, item.confirm), (7, (754, 508)))
        self.assertEqual((item.cancel, item.balance), ((525, 508), 12))
        for kwargs in (dict(balance="12/24"), dict(balance="12/240+"), dict(balance="241/240"),
                       dict(label="消耗60反应釜晶体补充60精力"), dict(label="消耗2稳定剂补充60精力"),
                       dict(label="消耗1限时稳定剂补充30精力"), dict(label="下次恢复00:01:00"),
                       dict(stock="0"), dict(selected=False), dict(confirm=(794, 580)),
                       dict(title=(196, 116)), dict(extra=[("精力补充", 196, 116)]),
                       dict(extra=[("已达上限", 638, 422)]), dict(extra=[("购买", 639, 405)])):
            denied = read(**kwargs)
            self.assertFalse(denied and denied.confirm, kwargs)

    def test_cancel_rechecks_its_own_anchor_without_creating_a_charge(self):
        from src.click_timing import CLICK_AFTER_SLEEP, CLICK_HOLD_SECONDS, CLICK_HOVER_SECONDS

        for changed in (True, False):
            item = self.make_refill()
            del item._close
            offer = Offer(6, cancel=(525, 508))
            actions = []
            task = item.session.task
            task.move_relative.side_effect = lambda x, y: actions.append(("move", x, y))
            task.sleep.side_effect = lambda delay: actions.append(("sleep", delay))
            task.click_relative.side_effect = lambda x, y, **kw: actions.append(("press", x, y, kw))

            def verify(frame):
                actions.append(("read",))
                return Offer(6) if changed else offer

            item._dialog = verify
            item._stable = Mock(return_value=(item.role, 9))
            xy = (525 / 1280, 508 / 720)
            expected = [("move", *xy), ("sleep", CLICK_HOVER_SECONDS), ("read",)]
            if changed:
                with self.assertRaises(RewardsError):
                    item._close(offer)
                task.click_relative.assert_not_called()
            else:
                self.assertEqual(item._close(offer), 9)
                expected.append(("press", *xy, dict(down_time=CLICK_HOLD_SECONDS, after_sleep=CLICK_AFTER_SLEEP)))
            self.assertEqual(actions, expected)
            self.assertFalse(item.ledger.snapshot().pending)
            self.assertFalse(item.ledger.snapshot().archives)

    def test_compact_quotation_must_still_match_the_available_stamina(self):
        for initial, current in [(30, 30), (0, 1), (0, None)]:
            item = self.make_refill()
            item._open.return_value = Offer(2, (754, 508), (525, 508), initial)
            offer = Offer(2, (754, 508), (525, 508), current)
            if initial:
                self.assertFalse(self.use(item, current=offer))
                item._close.assert_called_once_with(offer)
            else:
                with self.assertRaises(RewardsError):
                    self.use(item, current=offer)
            item.session.task.click_relative.assert_not_called()
            self.assertFalse(item.ledger.snapshot().blocked)

    def test_single_digit_fallback_requires_ink_and_agreeing_recognition(self):
        # Numeric-strip geometry contract only. No item artwork or game input.
        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        task = Mock()
        self.assertIsNone(_single_digit(task, image))
        image[324:329, 518:614] = 200
        self.assertIsNone(_single_digit(task, image))
        task.ocr.assert_not_called()
        image[334:350, 564:569] = 220
        for first, second, expected in [("6", "6", 6), ("0", "0", 0), ("6", "8", None),
                                         ("1", "11", None), ("0", "O", None)]:
            a, b = Mock(), Mock()
            a.name, b.name = first, second
            task.ocr.side_effect = [[a], [b]]
            self.assertEqual(_single_digit(task, image), expected)
        for call in task.ocr.call_args_list:
            self.assertIs(call.kwargs["det"], False)
            self.assertGreaterEqual(call.kwargs["threshold"], .96)
            self.assertIs(call.kwargs["screenshot"], False)
        task.ocr.side_effect = ValueError("OnnxOCR required")
        self.assertIsNone(_single_digit(task, image))
        image[331:351, 518:614] = 240
        task.ocr.reset_mock()
        self.assertIsNone(_single_digit(task, image))
        task.ocr.assert_not_called()

    def make_runner(self, balances, *, limit=3, multiplier="auto", journal=None, **kwargs):
        session = FakeSession(world(), task=Mock())
        runner = TrainingRunner(session, dungeon="实战锻炼", daily_stabilizer_limit=limit,
                                multiplier=multiplier, journal=journal or PendingChargeLedger(), **kwargs)
        runner.flow = _FakeTrainingFlow(balances)
        return runner

    def make_refill(self, journal=None, limit=3):
        runner = self.make_runner([0], journal=journal, limit=limit)
        item = runner.stabilizer
        item.role = "1100000011"
        item.spent = 120
        item._last_frame = item._capture()
        item._open = Mock(return_value=Offer(2, (796, 580)))
        item._close = Mock(return_value=60)
        return item

    def use(self, item, *, role="1100000011", current=None, receipt=StabilizerReceipt(1, 60)):
        item._receipt = Mock(return_value=receipt)
        with patch("src.daily_stabilizer._offer", return_value=current or item._open.return_value), \
                patch("src.daily_stabilizer._role", return_value=role):
            return item.refill(0)

    def test_one_durable_dispatch_then_verify_inventory_and_stamina(self):
        item = self.make_refill()

        def check_ledger(*args, **kwargs):
            record, = item.ledger.snapshot().pending
            self.assertEqual(record["phase"], "dispatched")
            self.assertEqual(record["expected"], {"bottles": 1, "energy": 60})
            self.assertNotIn(item.role, str(record))

        item.session.task.click_relative.side_effect = check_ledger
        self.assertTrue(self.use(item, receipt=StabilizerReceipt(1, 61)))
        self.assertEqual(item.session.task.click_relative.call_count, 1)
        self.assertEqual(item.ledger.snapshot().confirmed_count("training_stabilizer"), 1)
        self.assertEqual(item.energy.stabilizers_used, 1)
        self.assertFalse(self.use(self.make_refill(item.ledger)))  # stale progress on restart

    def test_bad_receipt_is_left_pending_even_across_restarts(self):
        for bad in [StabilizerReceipt(2, 60), StabilizerReceipt(1, 30), StabilizerReceipt(1, 62)]:
            item = self.make_refill()
            with self.assertRaises(TrainingEnergyError):
                self.use(item, receipt=bad)
            self.assertTrue(item.ledger.snapshot().blocked)
            self.assertFalse(self.use(item))
            self.assertFalse(self.use(self.make_refill(item.ledger)))
            self.assertEqual(item.session.task.click_relative.call_count, 1)
            record, = item.ledger.snapshot().pending
            item.ledger.archive_manually(record["id"])
            next_run = self.make_refill(item.ledger)
            next_run.spent = 130
            self.assertFalse(self.use(next_run))

    def test_hover_rechecks_role_selection_stock_stop_and_day(self):
        for reason in ("role", "paid", "changed", "stopped", "new day"):
            item = self.make_refill()

            def hover(*args):
                if reason == "stopped":
                    item.session.stopped_flag = True
                if reason == "new day":
                    item.day -= 86400

            item.session.task.move_relative.side_effect = hover
            with self.assertRaises(RewardsError):
                self.use(item, role="other" if reason == "role" else item.role,
                         current={"paid": Offer(2), "changed": Offer(1, (796, 580))}.get(reason))
            item.session.task.click_relative.assert_not_called()
            self.assertFalse(item.ledger.snapshot().pending)

    def test_modal_checks_role_before_opening_dispatch_and_receipt(self):
        for identity in (None, "2200000022"):
            item = self.make_refill()
            with patch("src.daily_stabilizer._role", return_value=identity), \
                    patch("src.daily_stabilizer._offer", return_value=Offer(2, (796, 580))):
                with self.assertRaises(RewardsError):
                    item._dialog(item._last_frame)
            with self.assertRaises(RewardsError):
                self.use(item, role=identity)
            item.session.task.click_relative.assert_not_called()
            self.assertFalse(item.ledger.snapshot().blocked)

            item = self.make_refill()
            with patch("src.daily_stabilizer._role", side_effect=[item.role] * 3 + [identity]), \
                    patch("src.daily_stabilizer._offer",
                          side_effect=[item._open.return_value] * 3 + [Offer(1)]):
                with self.assertRaises(RewardsError):
                    item.refill(0)
            self.assertEqual(item.session.task.click_relative.call_count, 1)
            self.assertTrue(item.ledger.snapshot().blocked)

    def test_no_item_no_target_or_no_shortage_never_sends_confirm(self):
        for value in (Offer(0), Offer(3), Offer()):
            item = self.make_refill()
            item._open.return_value = value
            self.assertFalse(self.use(item))
            item._close.assert_called_once()
            item.session.task.click_relative.assert_not_called()
        item = self.make_refill()
        self.assertFalse(item.refill(30))
        for spent in (None, 150, -1, False):
            item.spent = spent
            self.assertFalse(item.refill(0))
        item._open.assert_not_called()

    def test_limit_survives_restart_and_resets_at_mainland_four_am(self):
        ledger = PendingChargeLedger()
        with patch("src.daily_stabilizer.time.time", return_value=71999):
            item = self.make_refill(ledger, limit=1)
            item.spent = 30
            self.assertTrue(self.use(item))
            other = self.make_refill(ledger, limit=1)
            self.assertFalse(self.use(other))
        with patch("src.daily_stabilizer.time.time", return_value=72000):
            self.assertFalse(self.use(other))
            self.assertTrue(self.use(self.make_refill(ledger, limit=1)))

    def test_receipt_reads_the_count_again_if_dialog_closed(self):
        item = self.make_refill()
        plan = item.energy.next_step(0, 2, entered=True).use
        item._stable = Mock(return_value=(item.role, 60))
        item._open.return_value = Offer(1)
        self.assertEqual(item._receipt(plan), StabilizerReceipt(1, 60))
        item._open.assert_called_once_with(60)
        item.session.task.click_relative.assert_not_called()

    def test_does_not_enter_paid_route_after_claiming_to_full(self):
        runner = self.make_runner([0])
        item = runner.stabilizer
        item._stable = Mock(side_effect=[("role", 0), True])
        item._collect_roam_rows = Mock(return_value=1)
        item._collect_tiers = Mock(return_value=(True, 1))
        item.refill = Mock()
        report = runner.run()
        self.assertEqual(report.outcome, "skipped", report.reason)
        self.assertTrue(report.returned_home)
        item.refill.assert_not_called()
        self.assertEqual(runner.flow.enters, 0)

    def test_independent_role_counters_do_not_store_raw_uid(self):
        item = self.make_refill(limit=1)
        self.assertTrue(self.use(item))
        second = self.make_refill(item.ledger, limit=1)
        second.role = "2200000022"
        self.assertTrue(self.use(second, role=second.role))
        self.assertFalse(self.use(self.make_refill(item.ledger, limit=1)))
        self.assertNotIn(second.role, str(item.ledger.snapshot()))

    def test_last_bottle_must_actually_read_zero(self):
        for count in (None, 0):
            item = self.make_refill()
            item._open.return_value = Offer(1, (796, 580))
            if count is None:
                with self.assertRaises(TrainingEnergyError):
                    self.use(item, receipt=StabilizerReceipt(count, 60))
                self.assertTrue(item.ledger.snapshot().blocked)
            else:
                self.assertTrue(self.use(item, receipt=StabilizerReceipt(count, 60)))
                self.assertEqual(item.energy.stabilizers_used, 1)
            self.assertEqual(item.session.task.click_relative.call_count, 1)

    def test_dispatch_record_failure_does_not_send_or_lock(self):
        item = self.make_refill()
        with patch.object(item.ledger, "mark_dispatched", return_value=False):
            with self.assertRaises(PendingChargeError):
                self.use(item)
        item.session.task.click_relative.assert_not_called()
        self.assertFalse(item.ledger.snapshot().blocked)

    def test_affordable_single_uses_free_stamina_before_any_dialog(self):
        runner = self._single_battle(PendingChargeLedger(), 0)
        self.assertEqual(runner.flow.enters, 1)
        runner.stabilizer.session.task.click_relative.assert_not_called()

    def test_stop_or_reset_during_ledger_io_never_reaches_input(self):
        for write in ("begin", "mark_dispatched"):
            for reason in ("stopped", "reset", "paid"):
                with self.subTest(write=write, reason=reason), TemporaryDirectory() as folder:
                    path = Path(folder) / "charges.json"
                    item = self.make_refill(PendingChargeLedger(path))
                    save = getattr(item.ledger, write)
                    option = [item._open.return_value]

                    def interrupt(*args, **kwargs):
                        result = save(*args, **kwargs)
                        if reason == "stopped":
                            item.session.stopped_flag = True
                        elif reason == "reset":
                            item.day -= 86400
                        else:
                            option[0] = Offer(2)
                        return result

                    with patch.object(item.ledger, write, side_effect=interrupt), \
                            patch.object(item, "_dialog", side_effect=lambda frame: option[0]), \
                            self.assertRaises(RewardsError):
                        self.use(item)
                    item.session.task.click_relative.assert_not_called()
                    state = PendingChargeLedger(path).snapshot()
                    self.assertFalse(state.blocked_for("daily_mail"))
                    self.assertFalse(state.pending)
                    record, = state.archives
                    self.assertEqual(record["resolution"], "withdrawn_before_send")
                    self.assertEqual(record["phase"], "prepared" if write == "begin" else "dispatched")
                    self.assertEqual(bool(record["dispatched_at"]), write == "mark_dispatched")
                    self.assertFalse(state.confirmed_count())
                    self.assertFalse(self.use(item))  # no retry by the same runner
                    self.assertTrue(self.make_refill(PendingChargeLedger(path))._within_limit())

    def test_pause_during_final_ocr_discards_the_pre_pause_offer(self):
        for stage in (1, 2, 3):  # hover, prepared record persisted, dispatch mark persisted
            for change in (True, False):
                with self.subTest(stage=stage, change=change):
                    item = self.make_refill()
                    task = item.session.task
                    task.executor.paused = False
                    task.exit_is_set.return_value = False
                    task._is_foreground.return_value = True
                    task.next_frame.return_value = world()
                    item.session = TaskRewardsSession(task)
                    offer = item._open.return_value
                    reads = []

                    def read(frame):
                        reads.append(offer)
                        if len(reads) == stage:
                            task.executor.paused = True
                        return offer

                    def resume(delay):
                        nonlocal offer
                        if task.executor.paused:
                            if change:
                                offer = Offer(2)  # the same stock, currency now selected
                            task.executor.paused = False

                    task.sleep.side_effect = resume
                    item._dialog = read
                    if change:
                        with self.assertRaises(RewardsError):
                            self.use(item)
                        item.session.task.click_relative.assert_not_called()
                        state = item.ledger.snapshot()
                        self.assertFalse(state.pending)
                        self.assertFalse(state.confirmed_count())
                        if stage == 3:
                            self.assertEqual(state.archives[0]["resolution"], "withdrawn_before_send")
                    else:
                        self.assertTrue(self.use(item))
                        item.session.task.click_relative.assert_called_once()
                    self.assertGreater(len(reads), stage)

    def test_reset_while_marking_before_press_is_not_a_charge(self):
        with TemporaryDirectory() as folder, patch("time.time", return_value=71999) as clock:
            path = Path(folder) / "charges.json"
            item = self.make_refill(PendingChargeLedger(path), limit=1)
            save = item.ledger.mark_dispatched

            def cross_day(*args, **kwargs):
                saved = save(*args, **kwargs)
                clock.return_value = 72000
                return saved

            with patch.object(item.ledger, "mark_dispatched", side_effect=cross_day), self.assertRaises(RewardsError):
                self.use(item)
            item.session.task.click_relative.assert_not_called()
            next_run = self.make_refill(PendingChargeLedger(path), limit=1)
            record, = next_run.ledger.snapshot().archives
            self.assertEqual(record["resolution"], "withdrawn_before_send")
            self.assertEqual(record["phase"], "dispatched")
            self.assertTrue(self.use(next_run))
            next_run.session.task.click_relative.assert_called_once()

    def test_receipt_or_backend_failure_never_cancels_a_dispatch(self):
        for error in (RuntimeError("backend"), RewardsError("stop", code="stopped")):
            item = self.make_refill()
            item.session.task.click_relative.side_effect = error
            with self.assertRaises(type(error)):
                self.use(item)
            item.session.task.click_relative.assert_called_once()
            row, = item.ledger.snapshot().pending
            self.assertEqual(row["phase"], "dispatched")
            with self.assertRaises(PendingChargeError):
                item.ledger.withdraw(row["id"])
            self.assertFalse(self.use(self.make_refill(item.ledger)))

    def test_unknown_final_guard_and_changed_owner_keep_the_dispatch(self):
        for fault in ("ocr", "role", "actor", "energy", "charge", "session", "ledger",
                      "new_task", "unexpected", "missing", "stock", "mark_error", "history"):
            with self.subTest(fault=fault), TemporaryDirectory() as folder:
                path = Path(folder) / "charges.json"
                ledger = PendingChargeLedger(path)
                item = self.make_refill(ledger)
                task = item.session.task
                save = ledger.mark_dispatched
                original = item.role
                actor = [original]
                offer = [item._open.return_value]

                def fail(*args, **kwargs):
                    marked = save(*args, **kwargs)
                    if fault == "mark_error":
                        raise PendingChargeError("ambiguous write")
                    if fault == "ocr":
                        actor[0] = None
                    elif fault == "role":
                        actor[0] = "1100009911"  # same masked UID
                    elif fault in ("missing", "stock"):
                        offer[0] = None if fault == "missing" else Offer(1)
                    elif fault == "unexpected":
                        item._capture = Mock(side_effect=RuntimeError("unverified"))
                    else:
                        if fault == "actor":
                            item.role = "1100009911"
                        elif fault == "energy":
                            item.energy.pending_use = None
                        elif fault == "charge":
                            item.energy.budget.pending = object()
                        elif fault == "session":
                            item.session = self.make_refill().session
                        elif fault == "ledger":
                            item.ledger = PendingChargeLedger(path)
                        elif fault == "new_task":
                            item.session.task = Mock()
                        elif fault == "history":
                            other = PendingChargeLedger(path)
                            other.begin("training")
                        item.session.stopped_flag = True
                    return marked

                with patch.object(ledger, "mark_dispatched", side_effect=fail), \
                        patch("src.daily_stabilizer._role", side_effect=lambda *a: actor[0]), \
                        patch("src.daily_stabilizer._offer", side_effect=lambda *a: offer[0]), \
                        self.assertRaises((RewardsError, PendingChargeError, RuntimeError)):
                    item.refill(0)
                task.click_relative.assert_not_called()
                item.session.task.click_relative.assert_not_called()
                state = PendingChargeLedger(path).snapshot()
                self.assertFalse(state.archives)
                self.assertEqual(state.pending[0]["phase"], "dispatched")
                self.assertEqual(len(state.pending), 2 if fault == "history" else 1)

    def test_pause_and_resume_entirely_inside_the_final_read(self):
        for change in ("role", "paid", "none"):
            with self.subTest(change=change):
                item = self.make_refill()
                task = item.session.task
                clock = task.executor._automation_clock = ActiveClock()
                offers = [item._open.return_value]
                actor = [item.role]
                reads = []

                def role(*args):
                    reads.append(actor[0])
                    if len(reads) == 3:
                        self.assertTrue(clock.pause())
                        self.assertFalse(clock.pause())
                        if change == "paid":
                            offers[0] = Offer(2)
                        elif change == "role":
                            actor[0] = "1100999911"
                        self.assertTrue(clock.resume())
                    return reads[-1]

                with patch("src.daily_stabilizer._role", side_effect=role), \
                        patch("src.daily_stabilizer._offer", side_effect=lambda *a: offers[0]):
                    item._receipt = Mock(return_value=StabilizerReceipt(1, 60))
                    if change == "none":
                        self.assertTrue(item.refill(0))
                    else:
                        with self.assertRaises(RewardsError):
                            item.refill(0)
                self.assertEqual(clock.pause_serial, 1)
                self.assertGreater(len(reads), 3)
                self.assertEqual(task.click_relative.call_count, int(change == "none"))
                self.assertEqual(item.ledger.snapshot().blocked, change == "role")

    def test_concurrent_write_or_replacement_while_reading_the_last_offer(self):
        from src.config_guard import atomic_write_json
        import json

        for change in ("training", "archive", "same-mark", "replace", "corrupt"):
            with self.subTest(change=change), TemporaryDirectory() as folder:
                path = Path(folder) / "charges.json"
                item = self.make_refill(PendingChargeLedger(path))
                other = PendingChargeLedger(path)
                reads = []

                def offer(frame):
                    reads.append(1)
                    if len(reads) == 3:
                        if change == "training":
                            other.begin("training")
                        elif change == "archive":
                            other.archive_manually("charge-0001")
                        elif change == "same-mark":
                            other.mark_dispatched("charge-0001")
                        elif change == "replace":
                            atomic_write_json(path, json.loads(path.read_text(encoding="utf8")))
                        else:
                            path.write_text("{bad", encoding="utf8")
                    return Offer(2) if len(reads) >= 3 and change in ("same-mark", "replace") else item._open.return_value

                with patch.object(item, "_dialog", side_effect=offer), patch("time.time", return_value=71999), \
                        self.assertRaises((PendingChargeError, RewardsError)):
                    item.day = -14400
                    self.use(item)
                item.session.task.click_relative.assert_not_called()
                state = other.snapshot()
                self.assertEqual(state.corrupt, change == "corrupt")
                self.assertEqual(len(state.pending), int(change not in ("archive", "corrupt")) + int(change == "training"))
                self.assertEqual([r["resolution"] for r in state.archives],
                                 ["archived_by_user"] if change == "archive" else [])

    def test_identity_check_during_a_refusal_cannot_use_a_pre_pause_frame(self):
        for fault in ("resume", "disabled", "none"):
            with self.subTest(fault=fault):
                item = self.make_refill()
                task = item.session.task
                clock = task.executor._automation_clock = ActiveClock()
                actor = [item.role]
                reads = []

                def read_role(*args):
                    reads.append(actor[0])
                    if len(reads) == 4:
                        if fault == "resume":
                            clock.pause()
                            actor[0] = "1100999911"
                            clock.resume()
                        if fault == "disabled":
                            item.session.stopped_flag = True
                    return reads[-1]

                def option(*args):
                    return Offer(2) if len(reads) >= 2 else item._open.return_value

                with patch("src.daily_stabilizer._role", side_effect=read_role), \
                        patch("src.daily_stabilizer._offer", side_effect=option), self.assertRaises(RewardsError):
                    item.refill(0)
                task.click_relative.assert_not_called()
                self.assertEqual(len(reads), 4)
                self.assertEqual(item.ledger.snapshot().blocked, fault != "none")

    def test_locked_ledger_prevents_an_overlapping_write(self):
        from PySide6.QtCore import QLockFile

        with TemporaryDirectory() as folder:
            path = Path(folder) / "charges.json"
            ledger = PendingChargeLedger(path)
            record = ledger.begin("training")
            other = QLockFile(str(path.resolve()) + ".lock")
            self.assertTrue(other.tryLock(0))
            try:
                with self.assertRaises(PendingChargeError):
                    ledger.begin("training_stabilizer")
                with self.assertRaises(PendingChargeError):
                    ledger.mark_dispatched(record["id"])
                with self.assertRaises(PendingChargeError):
                    ledger.archive_manually(record["id"])
                self.assertEqual(ledger.snapshot().pending, (record,))
            finally:
                other.unlock()
            self.assertTrue(ledger.mark_dispatched(record["id"]))
            with self.assertRaises(PendingChargeError):
                ledger.withdraw(record["id"])

    def test_dispatch_without_receipt_survives_0400_and_disk_reload(self):
        cutoff = 72000  # 04:00 at UTC+8
        with TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            with patch("time.time", return_value=cutoff - 2):
                first = self.make_refill(PendingChargeLedger(path))
                with self.assertRaises(TrainingEnergyError):
                    self.use(first, receipt=StabilizerReceipt(2, 60))
                self.assertEqual(first.session.task.click_relative.call_count, 1)
                record, = first.ledger.snapshot().pending
                self.assertEqual(record["phase"], "dispatched")
            with patch("time.time", return_value=cutoff + 3):
                new = self.make_refill(PendingChargeLedger(path))
                new.spent = 0
                self.assertFalse(self.use(new))
                new.session.task.click_relative.assert_not_called()
                runner = self.make_runner([0], journal=PendingChargeLedger(path))
                self.assertEqual(runner.run().outcome, "blocked")
                self.assertFalse(runner.flow.calls)
                self.assertEqual(new.ledger.snapshot().pending, (record,))
                self.assertFalse(new.ledger.snapshot().blocked_for("daily_mail"))

    def _single_battle(self, ledger, spent):
        runner = self.make_runner([30], mode="fixed", limit_runs=1, journal=ledger)
        item = runner.stabilizer
        item._stable = Mock(side_effect=[("1100000011", 30), True, 150 - spent])
        item._collect_roam_rows = Mock(return_value=0)
        item._collect_tiers = Mock(return_value=(False, 0))
        item._open = Mock()
        report = runner.run()
        self.assertEqual(report.confirmed_points, 30, report.reason)
        item._open.assert_not_called()
        return runner

    def test_previous_confirmed_battle_needs_fresh_objective_after_restart(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            self._single_battle(PendingChargeLedger(path), 90)
            for spent in (0, 90, 119):
                item = self.make_refill(PendingChargeLedger(path))
                item.spent = spent
                self.assertFalse(self.use(item))
                item._open.assert_not_called()
                item.session.task.click_relative.assert_not_called()
            receipt, = PendingChargeLedger(path).snapshot().archives
            self.assertEqual(receipt["detail"]["daily_before"], 90)
            self.assertNotIn("1100000011", str(receipt))
            self.assertTrue(self.use(self.make_refill(PendingChargeLedger(path))))

    def test_stale_battle_after_restart_cannot_consume_remaining_natural_stamina(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "claims.json"
            self._single_battle(PendingChargeLedger(path), 120)
            again = self.make_runner([30], mode="fixed", limit_runs=1, journal=PendingChargeLedger(path))
            item = again.stabilizer
            item._stable = Mock(side_effect=[("1100000011", 30), True, 30])
            item._collect_roam_rows = Mock(return_value=0)
            item._collect_tiers = Mock(return_value=(False, 0))
            item._open = Mock()
            report = again.run()
            self.assertIn("进度未刷新", report.reason)
            self.assertEqual(report.confirmed_points, 0)
            self.assertEqual(again.flow.enters, 0)
            item._open.assert_not_called()
            self.assertEqual(PendingChargeLedger(path).snapshot().confirmed_count("training"), 1)

    def test_last_battle_blocks_stale_120_but_not_another_role(self):
        ledger = PendingChargeLedger()
        self._single_battle(ledger, 120)
        item = self.make_refill(ledger)
        self.assertFalse(self.use(item))
        item._open.assert_not_called()
        other = self.make_refill(ledger)
        other.role = "2200000022"
        self.assertTrue(self.use(other, role=other.role))

    def test_pending_manual_and_unattributed_battles_cannot_authorize_a_bottle(self):
        for action in ("prepared", "dispatched", "manual", "unattributed", "withdrawn"):
            ledger = PendingChargeLedger()
            detail = {"points": 30}
            if action != "unattributed":
                detail.update(daily_role="11***11", daily_before=30)
            key = ledger.begin("training", detail=detail)["id"]
            if action in ("dispatched", "manual", "unattributed"):
                ledger.mark_dispatched(key)
            if action == "manual":
                ledger.archive_manually(key)
            if action == "unattributed":
                ledger.settle(key)
            if action == "withdrawn":
                ledger.withdraw(key)
            item = self.make_refill(ledger)
            self.assertEqual(self.use(item), action == "withdrawn", action)
            if action != "withdrawn":
                item._open.assert_not_called()
                self.assertFalse(ledger.snapshot().blocked_for("daily_mail"))

    def test_pending_bottle_receipt_keeps_mail_and_roam_independent(self):
        item = self.make_refill()
        with self.assertRaises(TrainingEnergyError):
            self.use(item, receipt=StabilizerReceipt(2, 60))
        runner = self.make_runner([0], journal=item.ledger)
        host = Host()
        run_group = host._run_plan_group

        def run(kind, members):
            if kind == "training":
                report = runner.run()
                return ModuleResult(module="auto_training", status=report.outcome, success=False,
                                    report=report.reason)
            return run_group(kind, members)

        host._run_plan_group = run
        result = QueueRuntime(host).run([builtin_row(key) for key in ("training", "mail", "roam")])
        self.assertEqual([record["status"] for record in result.records], ["blocked", "completed", "completed"])
        self.assertFalse(item.ledger.snapshot().blocked_for("daily_mail"))
        self.assertFalse(item.ledger.snapshot().blocked_for("daily_roam"))
        self.assertFalse(runner.flow.calls)

    def test_last_thirty_only_one_single_then_claim_first_and_stop(self):
        runner = self.make_runner([0, 0, 60, 30])
        item = runner.stabilizer
        item._stable = Mock(side_effect=[("1100000011", 0), True, 30, ("1100000011", 30), True])
        item._collect_roam_rows = Mock(side_effect=[0, 1])
        item._collect_tiers = Mock(side_effect=[(False, 0), (True, 1)])

        def one_bottle(available):
            self.assertEqual(available, 0)
            item.energy.stabilizers_used += 1
            return True

        item.refill = Mock(side_effect=one_bottle)
        report = runner.run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual((report.confirmed_runs, report.confirmed_points), (1, 30))
        self.assertEqual(item._collect_roam_rows.call_count, 2)
        item.refill.assert_called_once_with(0)
        self.assertTrue(report.returned_home)

    def test_existing_progress_plus_verified_bill_cannot_reuse_a_stale_row(self):
        runner = self.make_runner([0, 0, 60, 30])
        item = runner.stabilizer
        item._stable = Mock(side_effect=[("1100000011", 0), True, 30, ("1100000011", 30), True, 30])
        item._collect_roam_rows = Mock(return_value=0)
        item._collect_tiers = Mock(return_value=(False, 0))

        def use_one(_):
            item.energy.stabilizers_used += 1
            return True

        item.refill = Mock(side_effect=use_one)
        report = runner.run()
        self.assertEqual(report.outcome, "partial", report.reason)
        self.assertEqual(report.confirmed_points, 30)
        self.assertEqual(runner.flow.enters, 1)
        self.assertFalse(report.returned_home)
        item.refill.assert_called_once()

    def test_verified_objective_alone_ends_use_even_if_activity_is_not_full(self):
        runner = self.make_runner([0])
        item = runner.stabilizer
        item._stable = Mock(side_effect=[("role", 0), True])

        def receive():
            item._active_claim = dict(section="roam", label="task 累计消耗150点精力")
            item._verified("claim_button_gone")
            return 1

        item._collect_roam_rows = Mock(side_effect=receive)
        item._collect_tiers = Mock(return_value=(False, 0))
        item.refill = Mock()
        report = runner.run()
        self.assertEqual(report.outcome, "skipped", report.reason)
        self.assertTrue(item.report.claim_confirmed)
        item.refill.assert_not_called()

    def test_changed_wallet_during_hover_does_not_open_dialog(self):
        item = self.make_refill()
        del item._open
        item._wallet = Mock(side_effect=[(item.role, 0), (item.role, 0), (item.role, 30)])
        with self.assertRaises(RewardsError):
            item.refill(0)
        item.session.task.click_relative.assert_not_called()
        self.assertFalse(item.ledger.snapshot().blocked)

    def test_natural_recovery_while_checking_roam_avoids_use(self):
        runner = self.make_runner([29, 30], mode="fixed", limit_runs=1)
        item = runner.stabilizer
        item._stable = Mock(side_effect=[("1100000011", 29), True, 120])
        item._collect_roam_rows = Mock(return_value=0)
        item._collect_tiers = Mock(return_value=(False, 0))
        item.refill = Mock()
        report = runner.run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.confirmed_points, 30)
        item.refill.assert_not_called()
