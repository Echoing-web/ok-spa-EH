"""Offline tests for the Coffee Workshop ok-script adapter and task wrapper."""
from __future__ import annotations

import time
import unittest
from unittest.mock import Mock, patch

import numpy as np
from ok.task.exceptions import FinishedException, TaskDisabledException

from src.click_timing import (
    CLICK_AFTER_SLEEP, CLICK_HOLD_SECONDS, CLICK_HOVER_SECONDS,
)
from src.coffee.adapter import CoffeeSession, redact_uid, reference_frame
from src.coffee.engine import CoffeeEngine, CoffeeExit
from src.coffee.refill import RefillLayout, RefillResult
from src.foreground_session import ForegroundSession
from src.tasks.AutoCoffeeTask import AutoCoffeeTask


def make_task():
    task = Mock()
    task.exit_is_set.return_value = False
    task._is_foreground.return_value = True
    task.next_frame.return_value = np.zeros((1080, 1920, 3), dtype=np.uint8)
    return task


class TestCoffeeSession(unittest.TestCase):
    def test_disabled_task_is_stopped_before_capture_or_click(self):
        task = make_task()
        task.enabled = False
        session = CoffeeSession(task)
        for action in (session.screen, lambda: session.click(960, 540)):
            with self.assertRaises(CoffeeExit) as caught:
                action()
            self.assertEqual(str(caught.exception), "任务已停止")
        task.next_frame.assert_not_called()
        task.click_relative.assert_not_called()

    def test_reference_frame_resizes_16_by_9_and_crops_known_title_bar(self):
        resized = reference_frame(np.zeros((720, 1280, 3), dtype=np.uint8))
        self.assertEqual(resized.shape, (1080, 1920, 3))
        self.assertEqual(resized.dtype, np.uint8)

        titled = np.zeros((1134, 1924, 3), dtype=np.uint8)
        titled[52:1132, :] = 91
        cropped = reference_frame(titled)
        self.assertEqual(cropped.shape, (1080, 1920, 3))
        self.assertTrue(np.all(cropped[20:40, 20:40] == 91))

    def test_reference_frame_rejects_missing_and_wrong_aspect(self):
        for frame in (None, np.zeros((1440, 2304, 3), dtype=np.uint8),
                      np.zeros((1080,), dtype=np.uint8)):
            with self.subTest(shape=getattr(frame, "shape", None)):
                with self.assertRaises(CoffeeExit):
                    reference_frame(frame)
        with self.assertRaises(CoffeeExit) as caught:
            reference_frame(np.zeros((1440, 2304, 3), dtype=np.uint8))
        self.assertIn("16:9", str(caught.exception))

    def test_uid_redaction(self):
        self.assertEqual(redact_uid("UID: 123456789 ok"), "UID:**** ok")
        self.assertEqual(redact_uid("uid： 42"), "UID:****")
        self.assertEqual(redact_uid("no account here"), "no account here")

    def test_screen_checks_stop_focus_and_capture(self):
        task = make_task()
        task.next_frame.return_value = np.zeros((720, 1280, 3), dtype=np.uint8)
        session = CoffeeSession(task)
        self.assertEqual(session.screen().shape, (1080, 1920, 3))

        task.exit_is_set.return_value = True
        with self.assertRaises(CoffeeExit) as caught:
            session.screen()
        self.assertIn("任务已停止", str(caught.exception))

        task = make_task()
        task._is_foreground.return_value = False
        with self.assertRaises(CoffeeExit) as caught:
            CoffeeSession(task).screen()
        self.assertIn("失去焦点", str(caught.exception))
        task.next_frame.assert_not_called()

        task = make_task()
        task.next_frame.return_value = None
        with self.assertRaises(CoffeeExit) as caught:
            CoffeeSession(task).screen()
        self.assertIn("未捕获到游戏画面", str(caught.exception))

    def test_click_uses_relative_foreground_input_with_reference_timing(self):
        task = make_task()
        CoffeeSession(task).click(960, 540)
        task.move_relative.assert_called_once_with(0.5, 0.5)
        task.sleep.assert_called_once_with(0.03)
        task.click_relative.assert_called_once_with(
            0.5, 0.5, down_time=0.08, after_sleep=0.06)

    def test_click_checks_foreground_after_input_before_returning(self):
        task = make_task()
        task._is_foreground.side_effect = [True, True, False]
        with self.assertRaises(CoffeeExit):
            CoffeeSession(task).click(960, 540)
        task.click_relative.assert_called_once()

    def test_park_cursor_is_best_effort_except_on_task_stop(self):
        task = make_task()
        session = CoffeeSession(task)
        session.park_cursor()
        task.move_relative.assert_called_once_with(0.70, 0.78)

        task = make_task()
        task.move_relative.side_effect = OSError("cursor unavailable")
        CoffeeSession(task).park_cursor()  # cosmetic, must not abort

        task = make_task()
        task.exit_is_set.return_value = True
        with self.assertRaises(CoffeeExit):
            CoffeeSession(task).park_cursor()
        task.move_relative.assert_not_called()

    def test_keys_release_even_after_stop_is_requested(self):
        task = make_task()
        session = CoffeeSession(task)
        session.key_down("space")
        task.send_key_down.assert_called_once_with("space")
        session.key_up("space")
        task.send_key_up.assert_called_once_with("space")
        session.press("esc")
        task.send_key.assert_called_once_with(
            "esc", down_time=ForegroundSession.KEY_DOWN_TIME, after_sleep=0.08)

        task.exit_is_set.return_value = True
        with self.assertRaises(CoffeeExit):
            session.key_down("space")
        session.key_up("space")  # finally-block cleanup must still run
        self.assertEqual(task.send_key_up.call_count, 2)

    def test_log_and_save_are_safe(self):
        task = make_task()
        session = CoffeeSession(task)
        session.log("selected", "UID: 123456789")
        task.log_info.assert_called_once_with("selected UID:****")

        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        session.save(frame, "peak state/1")
        task.screenshot.assert_called_once_with(name="coffee_peak_state_1", frame=frame)
        task.screenshot.side_effect = OSError("disk full")
        session.save(frame, "state")  # must not raise

        session.on_exit("体力不足，已停止")
        task.info_set.assert_called_once_with("Coffee Reason", "体力不足，已停止")

    def test_clock_helpers(self):
        before = time.monotonic()
        self.assertGreaterEqual(CoffeeSession.now(), before)
        with patch("src.coffee.adapter.time.sleep") as sleep:
            CoffeeSession.sleep(0.25)
            CoffeeSession.sleep(-1)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [0.25, 0.0])


def _refill_layout():
    return RefillLayout(
        title_region=(1, 1, 2, 2),
        description_region=(3, 3, 4, 4),
        cancel_region=(5, 5, 6, 6),
        confirm_region=(7, 7, 8, 8),
        inventory_region=(9, 9, 10, 10),
        energy_region=(11, 11, 12, 12),
        receipt_region=(13, 13, 14, 14),
        after_inventory_region=(15, 15, 16, 16),
        after_energy_region=(17, 17, 18, 18),
        card_point=(888, 450),
        cancel_point=(788, 763),
        confirm_point=(1131, 755),
        poll_attempts=2,
        poll_interval=0.0,
    )


def _modal_words(layout, *, title=("空闲行程补充",),
                 desc=("消耗 1 行程计划表 补充 60 空闲行程",),
                 cancel=("取消",), confirm=("确认",),
                 inventory=("行程计划表 拥有 2",),
                 energy=("空闲行程 50/300",)):
    return {
        layout.title_region: title,
        layout.description_region: desc,
        layout.cancel_region: cancel,
        layout.confirm_region: confirm,
        layout.inventory_region: inventory,
        layout.energy_region: energy,
    }


class _HarnessSession(CoffeeSession):
    def __init__(self, task, harness):
        self.harness = harness
        super().__init__(task)

    def _read_words(self, frame, region):
        return tuple(
            self.harness.states.get(self.harness.state, {}).get(region, ())
        )


class RefillHarness:
    def __init__(self, states, transitions=None):
        self.layout = _refill_layout()
        self.task = make_task()
        self.states = dict(states)
        self.transitions = dict(transitions or {})
        self.state = "select"
        self.events = []
        self.clicked = []
        self.task.move_relative.side_effect = (
            lambda x, y: self.events.append(
                ("move", round(x * 1920), round(y * 1080)))
        )
        self.task.sleep.side_effect = (
            lambda seconds: self.events.append(("sleep", seconds)))
        self.task.click_relative.side_effect = self._click
        self.task.send_key.side_effect = (
            lambda name, **kwargs: self.events.append(("key", name)))
        self.task.log_info.side_effect = (
            lambda *args, **kwargs: self.events.append(("log",) + args))
        self.session = _HarnessSession(self.task, self)
        self.session.refill_layout = self.layout

    def _click(self, x, y, **kwargs):
        point = (round(x * 1920), round(y * 1080))
        self.events.append(("click", point[0], point[1], kwargs))
        self.clicked.append(point)
        nxt = self.transitions.get((self.state, point))
        if nxt:
            self.state = nxt


class TestCoffeeRefillAdapter(unittest.TestCase):
    def _happy_harness(self):
        layout = _refill_layout()
        states = {
            "select": _modal_words(layout),
            "selected": _modal_words(layout),
            "exchange": _modal_words(
                layout, desc=("行程计划表 兑换次数：1",)),
            "receipt": {
                layout.receipt_region: (
                    "获得道具", "行程计划表", "补充空闲行程"),
                layout.after_inventory_region: ("行程计划表 拥有 1",),
                layout.after_energy_region: ("空闲行程 110/300",),
            },
            "dismissed": {},
        }
        transitions = {
            ("select", layout.card_point): "selected",
            ("selected", layout.confirm_point): "exchange",
            ("exchange", layout.confirm_point): "receipt",
            ("select", layout.cancel_point): "dismissed",
            ("selected", layout.cancel_point): "dismissed",
            ("exchange", layout.cancel_point): "dismissed",
        }
        return RefillHarness(states, transitions)

    def test_refill_adapter_confirms_two_stage_dialog_with_standard_click_order(self):
        harness = self._happy_harness()
        result = harness.session.refill_travel_plan(
            reason="reserve_shortfall", energy_before=50)
        self.assertEqual(
            result, RefillResult("行程计划表", 2, 1, 50, 110, "获得道具"))
        self.assertEqual(harness.clicked, [
            harness.layout.card_point,
            harness.layout.confirm_point,
            harness.layout.confirm_point,
        ])
        self.assertTrue(any("行程计划表补体已确认" in str(event)
                            for event in harness.events if event[0] == "log"))
        clicks = [
            index for index, event in enumerate(harness.events)
            if event[0] == "click"
        ]
        self.assertEqual(len(clicks), 3)
        for index in clicks:
            event = harness.events[index]
            self.assertEqual(
                event[3], {
                    "down_time": CLICK_HOLD_SECONDS,
                    "after_sleep": CLICK_AFTER_SLEEP,
                })
            self.assertEqual(
                harness.events[index - 1], ("sleep", CLICK_HOVER_SECONDS))
            self.assertEqual(
                harness.events[index - 2], ("move", event[1], event[2]))

    def test_engine_accepts_verified_adapter_refill_result(self):
        harness = self._happy_harness()
        engine = CoffeeEngine(harness.session)
        result, why = engine._run_refill_hook(
            "reserve_shortfall", energy_before=50)
        self.assertEqual(why, "")
        self.assertEqual(
            result, RefillResult("行程计划表", 2, 1, 50, 110, "获得道具"))

    def test_refill_adapter_cancels_on_forbidden_item_or_missing_count(self):
        for desc, expected in (
            (("消耗 1 反应釜晶体 补充 60 空闲行程",), "禁用词"),
            (("消耗 1 行程计划表 补充 60 空闲行程",), "库存数量"),
        ):
            with self.subTest(expected=expected):
                layout = _refill_layout()
                words = _modal_words(
                    layout, desc=desc,
                    inventory=() if expected == "库存数量" else ("拥有2",),
                )
                harness = RefillHarness(
                    {"select": words, "dismissed": {}},
                    {("select", layout.cancel_point): "dismissed"},
                )
                with self.assertRaises(CoffeeExit) as caught:
                    harness.session.refill_travel_plan(reason="refill_dialog")
                self.assertIn(expected, str(caught.exception))
                self.assertIn("已取消并停止", str(caught.exception))
                self.assertIn("未消耗道具", str(caught.exception))
                self.assertEqual(harness.clicked, [layout.cancel_point])

    def test_refill_adapter_unknown_screen_or_energy_mismatch_is_conservative(self):
        harness = RefillHarness({"select": {}})
        with self.assertRaises(CoffeeExit) as caught:
            harness.session.refill_travel_plan(reason="refill_dialog")
        self.assertIn("补体弹窗未确认", str(caught.exception))
        self.assertEqual(harness.clicked, [])
        self.assertEqual(harness.clicked, [])

        harness = self._happy_harness()
        with self.assertRaises(CoffeeExit) as caught:
            harness.session.refill_travel_plan(
                reason="insufficient_balance", energy_before=60)
        self.assertIn("读数不一致", str(caught.exception))
        self.assertEqual(harness.clicked, [harness.layout.cancel_point])

    def test_refill_adapter_cancels_when_exchange_count_is_not_one(self):
        layout = _refill_layout()
        states = {
            "select": _modal_words(layout),
            "selected": _modal_words(layout),
            "exchange": _modal_words(
                layout, desc=("行程计划表 兑换次数：2",)),
            "dismissed": {},
        }
        transitions = {
            ("select", layout.card_point): "selected",
            ("selected", layout.confirm_point): "exchange",
            ("select", layout.cancel_point): "dismissed",
            ("selected", layout.cancel_point): "dismissed",
            ("exchange", layout.cancel_point): "dismissed",
        }
        harness = RefillHarness(states, transitions)
        with self.assertRaises(CoffeeExit) as caught:
            harness.session.refill_travel_plan(reason="reserve_shortfall",
                                               energy_before=50)
        self.assertIn("兑换次数确认页未通过核对", str(caught.exception))
        self.assertEqual(harness.clicked, [
            layout.card_point, layout.confirm_point, layout.cancel_point])

    def test_refill_adapter_missing_or_mismatched_receipt_never_reconfirms(self):
        for receipt in (
            {},
            {
                _refill_layout().receipt_region: (
                    "获得道具", "行程计划表", "补充空闲行程"),
                _refill_layout().after_inventory_region: ("拥有2",),
                _refill_layout().after_energy_region: ("110/300",),
            },
        ):
            with self.subTest(receipt=bool(receipt)):
                layout = _refill_layout()
                states = {
                    "select": _modal_words(layout),
                    "selected": _modal_words(layout),
                    "waiting": dict(receipt),
                }
                transitions = {
                    ("select", layout.card_point): "selected",
                    ("selected", layout.confirm_point): "waiting",
                }
                harness = RefillHarness(states, transitions)
                with self.assertRaises(CoffeeExit) as caught:
                    harness.session.refill_travel_plan(
                        reason="reserve_shortfall", energy_before=50)
                self.assertIn("补体后未确认到账回执", str(caught.exception))
                self.assertEqual(harness.clicked, [
                    layout.card_point, layout.confirm_point])
                self.assertEqual(harness.clicked.count(layout.confirm_point), 1)


class TestAutoCoffeeTask(unittest.TestCase):
    def make_task(self):
        task = AutoCoffeeTask(Mock(), None)
        task.config = dict(task.default_config)
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        return task

    def test_default_config_options_and_validation(self):
        task = self.make_task()
        self.assertEqual(task.default_config["Mode"], "Daily")
        self.assertEqual(task.config_type["Mode"]["options"], ["Daily", "Fast", "Peak"])
        self.assertIsNone(task.validate_config("Mode", "Peak"))
        self.assertIsNotNone(task.validate_config("Mode", "daily"))
        self.assertIsNotNone(task.validate_config("Mode", "Turbo"))
        self.assertIsNone(task.validate_config("unknown", "ignored"))

    def test_each_mode_is_passed_to_engine(self):
        for mode in ("Daily", "Fast", "Peak"):
            with self.subTest(mode=mode):
                task = self.make_task()
                task.config["Mode"] = mode
                session = object()
                with patch("src.tasks.AutoCoffeeTask.CoffeeSession", return_value=session) as session_cls, \
                        patch("src.tasks.AutoCoffeeTask.ensure_ready") as nav_cls, \
                        patch("src.tasks.AutoCoffeeTask.CoffeeEngine") as engine_cls:
                    self.assertTrue(task.run())
                session_cls.assert_called_once_with(task)
                nav_cls.assert_called_once_with("coffee", session)
                engine_cls.assert_called_once_with(session)
                engine_cls.return_value.run.assert_called_once_with(mode)
                task.info_set.assert_called_once()
                task.log_info.assert_called_once_with("Coffee Workshop run finished.", notify=True)
                task.log_warning.assert_not_called()

    def test_invalid_mode_stops_before_constructing_session(self):
        task = self.make_task()
        task.config["Mode"] = "Turbo"
        with patch("src.tasks.AutoCoffeeTask.CoffeeSession") as session_cls:
            self.assertFalse(task.run())
        session_cls.assert_not_called()
        self.assertIn("Mode must be", task.info_set.call_args.args[1])
        task.log_warning.assert_called_once_with(
            "Mode must be Daily, Fast, or Peak.", notify=True)

    def test_expected_exit_is_reported_as_failure(self):
        task = self.make_task()
        with patch("src.tasks.AutoCoffeeTask.CoffeeSession"), \
                patch("src.tasks.AutoCoffeeTask.ensure_ready"), \
                patch("src.tasks.AutoCoffeeTask.CoffeeEngine") as engine_cls:
            engine_cls.return_value.run.side_effect = CoffeeExit("体力不足，已停止")
            self.assertFalse(task.run())
        self.assertEqual(task.info_set.call_args.args[1], "体力不足，已停止")
        task.log_warning.assert_called_once_with("体力不足，已停止", notify=True)
        task.log_info.assert_not_called()

    def test_exit_after_dispatch_includes_pending_record_id(self):
        for exc in (CoffeeExit("游戏失去焦点或任务已暂停，已停止"),
                    RuntimeError("secret detail")):
            with self.subTest(exc=type(exc).__name__):
                task = self.make_task()
                task.config["Reward Claim Limit"] = 1
                with patch("src.tasks.AutoCoffeeTask.CoffeeSession"), \
                        patch("src.tasks.AutoCoffeeTask.ensure_ready"), \
                        patch("src.tasks.AutoCoffeeTask.ClaimBudget") as budget_cls, \
                        patch("src.tasks.AutoCoffeeTask.CoffeeEngine") as engine_cls:
                    budget = budget_cls.return_value
                    budget.pending = "charge-0001"
                    budget.with_pending.side_effect = (
                        lambda message: f"{message}。请核对待核记录 charge-0001")
                    engine_cls.return_value.run.side_effect = exc
                    self.assertFalse(task.run())
                message = task.info_set.call_args.args[1]
                self.assertIn("请核对待核记录 charge-0001", message)
                task.log_warning.assert_called_once_with(message, notify=True)

    def test_unexpected_exception_is_logged_without_leaking_detail(self):
        task = self.make_task()
        with patch("src.tasks.AutoCoffeeTask.CoffeeSession"), \
                patch("src.tasks.AutoCoffeeTask.ensure_ready"), \
                patch("src.tasks.AutoCoffeeTask.CoffeeEngine") as engine_cls, \
                patch("src.tasks.AutoCoffeeTask.logger") as logger:
            engine_cls.return_value.run.side_effect = RuntimeError("secret detail")
            self.assertFalse(task.run())
        logger.exception.assert_called_once()
        message = task.info_set.call_args.args[1]
        self.assertIn("RuntimeError", message)
        self.assertNotIn("secret detail", message)
        task.log_warning.assert_called_once_with(message, notify=True)

    def test_task_cancellation_propagates_without_error_notification(self):
        for error_type in (TaskDisabledException, FinishedException):
            with self.subTest(error=error_type.__name__):
                task = self.make_task()
                with patch("src.tasks.AutoCoffeeTask.CoffeeSession"), \
                        patch("src.tasks.AutoCoffeeTask.ensure_ready"), \
                        patch("src.tasks.AutoCoffeeTask.CoffeeEngine") as engine_cls, \
                        patch("src.tasks.AutoCoffeeTask.logger") as logger:
                    engine_cls.return_value.run.side_effect = error_type()
                    with self.assertRaises(error_type):
                        task.run()
                logger.exception.assert_not_called()
                task.log_warning.assert_not_called()
                task.info_set.assert_not_called()

    def test_navigation_failure_stops_before_engine(self):
        from src.activity_nav import NavigationError

        task = self.make_task()
        with patch("src.tasks.AutoCoffeeTask.CoffeeSession"), \
                patch("src.tasks.AutoCoffeeTask.ensure_ready",
                      side_effect=NavigationError("活动导航按钮位置异常")) as nav_cls, \
                patch("src.tasks.AutoCoffeeTask.CoffeeEngine") as engine_cls:
            self.assertFalse(task.run())
        nav_cls.assert_called_once()
        engine_cls.assert_not_called()
        self.assertEqual(task.info_set.call_args.args[1], "活动导航按钮位置异常")
        task.log_warning.assert_called_once_with("活动导航按钮位置异常", notify=True)
        task.log_info.assert_not_called()


if __name__ == "__main__":
    unittest.main()
