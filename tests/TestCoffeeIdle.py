"""Offline tests for Coffee Workshop settings, verification and idle cleanup."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.claim_budget import ClaimBudget
from src.coffee import options as coffee_options
from src.coffee.adapter import CoffeeSession
from src.coffee.engine import CoffeeEngine, CoffeeExit, _RunState
from src.coffee.refill import (
    RefillLayout,
    RefillModalView,
    RefillResult,
    decide_refill_modal,
    parse_inventory_count,
    parse_modal_words,
    parse_refill_receipt,
    verify_refill,
)
from src.coffee.reward import (
    RewardView,
    parse_balance,
    parse_reward,
    read_reward,
    verify_paid,
)
from src.pending_charges import PendingChargeLedger
from src.tasks.AutoCoffeeIdleTask import AutoCoffeeIdleTask
from src.tasks.AutoCoffeeTask import AutoCoffeeTask
from tests.TestCoffeeFeature import (
    FastSession,
    PeakSession,
    RuleSession,
    make_frame,
    patch_vision,
)
from tests.TestCoffeeTask import make_task as make_session_task


def ready(energy=50, cap=300, cost=20, two_buttons=False):
    return RewardView("ready", energy, cap, cost, cost * 1000, two_buttons)


def paid(energy=30, cap=300, cost=20, two_buttons=False):
    return RewardView("paid", energy, cap, cost, cost * 1000, two_buttons)


class RewardFastSession(FastSession):
    """FastSession plus a deterministic OCR reward stream."""

    def __init__(self, energy=50, cap=300, cost=20, after_view=None, **kwargs):
        super().__init__(**kwargs)
        self.energy = energy
        self.cap = cap
        self.cost = cost
        self.after_view = after_view
        self.reads = []
        self.hook_calls = []

    def click(self, x, y):
        tag = self.last_tag
        super().click(x, y)
        if tag == "reward" and (x, y) == (1298, 988):
            self.energy -= self.cost

    def read_reward(self, frame, *, two_buttons=False, expected_cost=None):
        self.reads.append((self.phase, self.last_tag, two_buttons, expected_cost))
        if self.last_tag == "reward":
            return ready(self.energy, self.cap, self.cost, two_buttons)
        if self.last_tag == "claimed":
            if self.after_view is not None:
                return self.after_view
            return paid(self.energy, self.cap, self.cost, two_buttons)
        return None


def edge_frame(level):
    frame = make_frame()
    y = round(248 + 106.67 * level)
    frame[y - 20 : y + 20, 50:58, 1] = 255
    return frame


def make_coffee_task(cls=AutoCoffeeTask, config=None):
    task = cls(Mock(), None)
    task.config = dict(task.default_config)
    if config:
        task.config.update(config)
    task.info_set = Mock()
    task.log_info = Mock()
    task.log_warning = Mock()
    return task


class TestCoffeeOptions(unittest.TestCase):
    def test_level_options_and_parsing(self):
        self.assertEqual(
            coffee_options.LEVEL_OPTIONS,
            ("Auto", "Highest Unlocked", *(f"Level {i}" for i in range(1, 8))),
        )
        self.assertIsNone(coffee_options.parse_level("Auto"))
        self.assertEqual(coffee_options.parse_level("Highest Unlocked"), "highest")
        self.assertEqual(coffee_options.parse_level("Level 1"), 0)
        self.assertEqual(coffee_options.parse_level("Level 7"), 6)
        for bad in ("Level 0", "Level 8", "level 1", "", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                coffee_options.parse_level(bad)

    def test_idle_claim_limit(self):
        self.assertEqual(coffee_options.idle_claim_limit("All", 0), 15)
        self.assertEqual(coffee_options.idle_claim_limit("Partial", 1), 1)
        self.assertEqual(coffee_options.idle_claim_limit("Partial", 15), 15)
        for mode, count in (("Partial", 0), ("Partial", 16), ("Partial", True),
                            ("Bad", 1)):
            with self.subTest(mode=mode, count=count):
                self.assertEqual(coffee_options.idle_claim_limit(mode, count), 0)
        self.assertEqual(coffee_options.idle_claim_limit("All", True), 15)


class TestCoffeeRewardReading(unittest.TestCase):
    def test_parse_balance(self):
        self.assertEqual(parse_balance("123/300"), (123, 300))
        self.assertEqual(parse_balance("空闲行程 50 ／ 300"), (50, 300))
        self.assertEqual(parse_balance("0/300"), (0, 300))
        for bad in ("100/80", "0/0", "abc", "", "123", None):
            with self.subTest(bad=bad):
                self.assertIsNone(parse_balance(bad))

    def test_parse_ready_and_paid(self):
        both = {
            "cost_words": ("消耗:20",),
            "count_words": ("1/1", "耗费空闲行程"),
            "amount_words": ("20000",),
            "button_words": ("领取奖励",),
        }
        view = parse_reward(
            balance_words=("123/300",), title_words=("营业完成",), **both
        )
        self.assertEqual(view, ready(123, 300, 20))
        self.assertEqual(
            parse_reward(balance_words=("5/300",), **both),
            ready(5, 300, 20),
        )
        self.assertIsNone(
            parse_reward(balance_words=("123/300",), **{**both, "cost_words": ("消耗:15",)})
        )
        self.assertIsNone(
            parse_reward(balance_words=("123/300",), **{**both, "amount_words": ("19000",)})
        )
        self.assertIsNone(
            parse_reward(balance_words=("123/300",), **{**both, "count_words": ("2/1", "耗费空闲行程")})
        )
        self.assertIsNone(
            parse_reward(balance_words=("123/300",), **{**both, "button_words": ("跳过",)})
        )
        self.assertIsNone(parse_reward(balance_words=("123/300", "extra"), **both))
        receipt = parse_reward(
            balance_words=("103/300",),
            title_words=("获得道具",),
            amount_words=("20000",),
            expected_cost=20,
        )
        self.assertEqual(receipt, paid(103, 300, 20))
        self.assertIsNone(
            parse_reward(
                balance_words=("103/300",),
                title_words=("获得道具",),
                amount_words=("20000",),
                expected_cost=15,
            )
        )

    def test_verify_paid_accepts_natural_recovery_and_rejects_drift(self):
        before = ready(50, 300, 20)
        self.assertTrue(verify_paid(before, paid(30, 300, 20)))
        # One idle-stamina point can recover while the claim is settling.
        self.assertTrue(verify_paid(before, paid(31, 300, 20)))
        for after in (
            paid(29, 300, 20),
            paid(32, 300, 20),
            paid(30, 350, 20),
            ready(30, 300, 20),
        ):
            with self.subTest(after=after):
                self.assertFalse(verify_paid(before, after))
        self.assertFalse(verify_paid(None, paid(30, 300, 20)))
        self.assertFalse(verify_paid(ready(50, 300, 20), None))

    def test_read_reward_uses_layout_specific_regions(self):
        def reader_for(two_buttons):
            dx = -93 if two_buttons else 0
            regions = {
                (1735, 29, 1843, 91): ("123/300",),
                (864, 372, 1054, 450): ("营业完成",),
                (1190 + dx, 900, 1384 + dx, 953): ("消耗:20",),
                (895, 574, 1026, 657): ("1/1", "耗费空闲行程"),
                (895, 705, 1034, 768): ("20000",),
                (1228 + dx, 958, 1346 + dx, 1012): ("领取奖励",),
            }
            return lambda region: regions.get(tuple(region), ())

        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        for two_buttons in (False, True):
            with self.subTest(two_buttons=two_buttons):
                self.assertEqual(
                    read_reward(frame, reader_for(two_buttons), two_buttons=two_buttons),
                    ready(123, 300, 20, two_buttons),
                )

        def paid_reader(region):
            return {
                (1735, 29, 1843, 91): ("103/300",),
                (864, 372, 1054, 450): ("获得道具",),
                (899, 534, 1026, 648): ("20000",),
            }.get(tuple(region), ())

        self.assertEqual(
            read_reward(frame, paid_reader, expected_cost=20),
            paid(103, 300, 20),
        )
        self.assertIsNone(read_reward(None, paid_reader))
        self.assertIsNone(read_reward(np.zeros((10, 10, 3), dtype=np.uint8), paid_reader))

    def test_ready_reward_page_with_obtained_item_title(self):
        # The claim page also uses the "获得道具" heading for the idle-stamina
        # item; its receipt-sized amount region reads "1/1 耗费空闲行程".
        both = {
            "cost_words": ("消耗：20",),
            "count_words": ("1/1", "耗费空闲行程"),
            "amount_words": ("20000",),
            "button_words": ("领取奖励",),
        }
        self.assertEqual(
            parse_reward(
                balance_words=("54/350",),
                title_words=("获得道具",),
                **both,
            ),
            ready(54, 350, 20),
        )
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        regions = {
            (1735, 29, 1843, 91): ("54/350",),
            (864, 372, 1054, 450): ("获得道具",),
            (1190, 900, 1384, 953): ("消耗：", "20"),
            (895, 574, 1026, 657): ("1/1", "耗费空闲行程"),
            (895, 705, 1034, 768): ("20000",),
            (1228, 958, 1346, 1012): ("领取奖励",),
            (899, 534, 1026, 648): ("1/1", "耗费空闲行程"),
        }
        self.assertEqual(
            read_reward(frame, lambda region: regions.get(tuple(region), ()), expected_cost=20),
            ready(54, 350, 20),
        )

    def test_adapter_reads_reward_through_public_task_ocr(self):
        task = make_session_task()
        boxes = {
            (216, 124): [SimpleNamespace(name="123/300")],
            (380, 156): [SimpleNamespace(name="营业完成")],
            (388, 106): [SimpleNamespace(name="消耗:20")],
            (262, 166): [SimpleNamespace(name="1/1"), SimpleNamespace(name="耗费空闲行程")],
            (278, 126): [SimpleNamespace(name="20000")],
            (236, 108): [SimpleNamespace(name="领取奖励")],
        }

        def ocr(frame, **kwargs):
            h, w = frame.shape[:2]
            return boxes.get((w, h), [])

        task.ocr = Mock(side_effect=ocr)
        session = CoffeeSession(task)
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertEqual(session.read_reward(frame), ready(123, 300, 20))
        self.assertTrue(task.ocr.called)


class TestCoffeeRefillPolicy(unittest.TestCase):
    def test_verify_refill_accepts_only_verified_travel_plan_use(self):
        good = RefillResult("行程计划表", 2, 1, 50, 100, "获得道具")
        self.assertEqual(verify_refill(good), (True, ""))
        for result in (
            None,
            RefillResult("反应釜晶体", 2, 1, 50, 100, "获得道具"),
            RefillResult("行程计划表", 0, -1, 50, 100, "获得道具"),
            RefillResult("行程计划表", 2, 2, 50, 100, "获得道具"),
            RefillResult("行程计划表", 2, 0, 50, 100, "获得道具"),
            RefillResult("行程计划表", 2, 1, 50, 50, "获得道具"),
            RefillResult("行程计划表", 2, 1, None, 100, "获得道具"),
            RefillResult("行程计划表", 2, 1, 50, 100, "余额不足"),
        ):
            with self.subTest(result=result):
                self.assertFalse(verify_refill(result)[0])

    def test_refill_modal_parser_and_decision_require_explicit_safe_evidence(self):
        good = parse_modal_words(
            title_words=("空闲行程补充",),
            desc_words=("消耗 1 行程计划表 补充 60 空闲行程",),
            cancel_words=("取消",),
            confirm_words=("确认",),
            count_words=("行程计划表 拥有 2",),
            energy_words=("空闲行程 50/300",),
        )
        self.assertEqual(good.screen, "select")
        self.assertEqual(good.consume_count, 1)
        self.assertEqual(good.count_before, 2)
        self.assertEqual(good.energy_before, 50)
        self.assertEqual(decide_refill_modal(good, energy_before=50), ("confirm", ""))
        self.assertEqual(decide_refill_modal(good, energy_before=60)[0], "cancel")

        exchange = parse_modal_words(
            title_words=("空闲行程补充",),
            desc_words=("行程计划表 兑换次数：1",),
            cancel_words=("取消",),
            confirm_words=("确认",),
            count_words=("拥有2",),
            energy_words=("50/300",),
        )
        self.assertEqual(exchange.screen, "exchange")
        self.assertEqual(exchange.exchange_count, 1)
        self.assertEqual(decide_refill_modal(exchange), ("confirm", ""))

        forbidden = parse_modal_words(
            title_words=("空闲行程补充",),
            desc_words=("消耗 1 反应釜晶体 补充 60 空闲行程",),
            cancel_words=("取消",),
            confirm_words=("确认",),
            count_words=("拥有2",),
            energy_words=("50/300",),
        )
        action, why = decide_refill_modal(forbidden)
        self.assertEqual(action, "cancel")
        self.assertIn("禁用词", why)

        for desc, words in (
            ("当前空闲行程已满", "已满"),
            ("说明未知", "未命中行程计划表"),
            ("消耗 2 行程计划表 补充 60 空闲行程", "消耗数量"),
        ):
            view = parse_modal_words(
                title_words=("空闲行程补充",),
                desc_words=(desc,),
                cancel_words=("取消",),
                confirm_words=("确认",),
                count_words=("拥有2",),
                energy_words=("50/300",),
            )
            action, why = decide_refill_modal(view)
            self.assertEqual(action, "cancel", desc)
            self.assertIn(words, why)

        for kwargs, expected in (
            ({"count_words": ("行程计划表",)}, "库存数量"),
            ({"count_words": ("拥有0",)}, "库存中没有"),
            ({"confirm_words": ()}, "确认按钮"),
            ({"cancel_words": ()}, "取消按钮"),
            ({"energy_words": ()}, "补体前空闲行程"),
        ):
            base = dict(
                title_words=("空闲行程补充",),
                desc_words=("消耗 1 行程计划表 补充 60 空闲行程",),
                cancel_words=("取消",),
                confirm_words=("确认",),
                count_words=("拥有2",),
                energy_words=("50/300",),
            )
            base.update(kwargs)
            action, why = decide_refill_modal(parse_modal_words(**base))
            self.assertEqual(action, "cancel", kwargs)
            self.assertIn(expected, why)

        self.assertEqual(
            parse_inventory_count(("库存：3",),
                                  (r"库存[:：]?(\d+)",)),
            3,
        )
        self.assertIsNone(parse_inventory_count(("库存：3", "拥有4")))

    def test_refill_receipt_requires_count_drop_energy_gain_and_receipt(self):
        good = parse_refill_receipt(
            count_before=2, energy_before=50,
            receipt_words=("获得道具 行程计划表",),
            count_words=("拥有1",),
            energy_words=("110/300",),
        )
        self.assertEqual(good, RefillResult("行程计划表", 2, 1, 50, 110, "获得道具"))
        for kwargs in (
            dict(receipt_words=("获得道具 银币",)),
            dict(receipt_words=("行程计划表",)),
            dict(count_words=("拥有2",)),
            dict(energy_words=("50/300",)),
            dict(energy_words=()),
        ):
            base = dict(
                count_before=2, energy_before=50,
                receipt_words=("补充成功 空闲行程",),
                count_words=("拥有1",),
                energy_words=("110/300",),
            )
            base.update(kwargs)
            self.assertIsNone(parse_refill_receipt(**base), kwargs)

    def test_uncalibrated_refill_stops_with_cancel_and_no_claim(self):
        session = RuleSession("refill", rules={"refill": 0.99})
        engine = CoffeeEngine(session)
        engine.allow_refill = True
        state = _RunState(peak=False, fast=False, last=session.now())
        with patch_vision(session), self.assertRaises(CoffeeExit) as caught:
            engine._handle_refill(state, session.now)
        self.assertIn("已启用行程计划表补体但未能核验", str(caught.exception))
        self.assertEqual(session.clicks, [(788, 763)])


class TestCoffeeEngineSettings(unittest.TestCase):
    def test_fixed_daily_level_allows_already_starred_level(self):
        session = RuleSession(
            "list", rules={"daily": 0.99, "start": 0.99},
            level_values=[3] * 7,
        )
        session.frame = edge_frame(2)
        engine = CoffeeEngine(session)
        engine.level = 2
        state = _RunState(peak=False, fast=False, last=session.now())
        with patch_vision(session):
            engine._handle_daily_list(state, session.now)
            engine._handle_daily_list(state, session.now)
        self.assertEqual(state.target, 2)
        self.assertEqual(state.started_runs, 1)
        self.assertEqual(state.stage, "play")
        self.assertEqual(
            session.clicks,
            [(230, 248 + 2 * 106.67), (1666, 933)],
        )
        self.assertIn("开始第 3 关", session.logs)

    def test_highest_unlocked_selects_last_unlocked_level(self):
        session = RuleSession(
            "list", rules={"daily": 0.99, "start": 0.99},
            level_values=[1, 2, 3],
        )
        session.frame = edge_frame(2)
        engine = CoffeeEngine(session)
        engine.level = "highest"
        state = _RunState(peak=False, fast=False, last=session.now())
        with patch_vision(session):
            engine._handle_daily_list(state, session.now)
            engine._handle_daily_list(state, session.now)
        self.assertEqual(state.target, 2)
        self.assertEqual(session.clicks[0], (230, 248 + 2 * 106.67))

    def test_fast_fixed_level_uses_selected_row(self):
        session = RuleSession(
            "list", rules={"daily": 0.99, "start": 0.99},
            level_values=[3] * 7,
        )
        session.frame = edge_frame(0)
        engine = CoffeeEngine(session)
        engine.level = 0
        state = _RunState(peak=False, fast=True, last=session.now())
        with patch_vision(session):
            engine._handle_daily_list(state, session.now)
            engine._handle_daily_list(state, session.now)
        self.assertEqual(state.target, 0)
        self.assertEqual(state.started_runs, 1)
        self.assertEqual(session.clicks, [(230, 248), (1666, 933)])
        self.assertTrue(any("速刷第 1 关" in line for line in session.logs))

    def test_max_runs_stops_fast_after_first_verified_claim(self):
        session = FastSession()
        engine = CoffeeEngine(session)
        engine.max_runs = 1
        with patch_vision(session):
            result = engine.run("Fast")
        self.assertTrue(result)
        self.assertEqual(session.clicks.count((1298, 988)), 1)
        self.assertEqual(session.clicks.count((1213, 988)), 0)
        self.assertEqual(session.rechallenge_count, 0)
        self.assertNotIn((788, 763), session.clicks)

    def test_max_runs_stops_peak_before_starting_another_shift(self):
        session = PeakSession()
        engine = CoffeeEngine(session)
        engine.max_runs = 1
        with patch_vision(session):
            result = engine.run("Peak")
        self.assertIsInstance(result, str)
        self.assertIn("营业局数上限", result)
        self.assertEqual(session.starts, 1)
        self.assertEqual(session.clicks.count((1298, 988)), 0)

    def test_total_timeout_stops_before_screen_idle_timeout(self):
        session = RuleSession("front", jump_after=3, jump_by=6.0)
        engine = CoffeeEngine(session)
        engine.total_timeout = 5
        with patch_vision(session), self.assertRaises(CoffeeExit) as caught:
            engine.run("Daily")
        self.assertIn("总超时（5 秒）", str(caught.exception))
        self.assertEqual(session.saves, [("front", "state")])
        self.assertEqual(session.clicks, [])

    def test_reserve_allows_claim_only_after_verified_balance_and_receipt(self):
        session = RewardFastSession(energy=50, cap=300, cost=20)
        engine = CoffeeEngine(session)
        engine.reserve = 30
        engine.max_runs = 1
        with patch_vision(session):
            result = engine.run("Fast")
        self.assertTrue(result)
        self.assertEqual(session.clicks.count((1298, 988)), 1)
        self.assertEqual(len(session.reads), 2)
        self.assertEqual(session.reads[0][2:], (False, None))
        self.assertEqual(session.reads[1][2:], (False, None))
        self.assertEqual(session.energy, 30)

    def test_reserve_shortfall_stops_before_claim_click(self):
        session = RewardFastSession(energy=50, cap=300, cost=20)
        engine = CoffeeEngine(session)
        engine.reserve = 40
        engine.max_runs = 1
        with patch_vision(session), self.assertRaises(CoffeeExit) as caught:
            engine.run("Fast")
        self.assertIn("低于保留值 40", str(caught.exception))
        self.assertEqual(session.clicks.count((1298, 988)), 0)
        self.assertEqual(len(session.reads), 1)

    def test_reserve_unreadable_balance_stops_before_claim_click(self):
        session = RewardFastSession(energy=50)
        session.read_reward = lambda *args, **kwargs: None
        engine = CoffeeEngine(session)
        engine.reserve = 10
        with patch_vision(session), self.assertRaises(CoffeeExit) as caught:
            engine.run("Fast")
        self.assertIn("无法核对领奖页", str(caught.exception))
        self.assertEqual(session.clicks.count((1298, 988)), 0)

    def test_receipt_mismatch_leaves_pending_charge_and_no_settlement(self):
        with TemporaryDirectory() as tmp:
            ledger = PendingChargeLedger(Path(tmp) / "pending.json")
            budget = ClaimBudget(
                "Coffee", 1, CoffeeExit, ledger, group="coffee",
                detail={"source": "coffee_manual", "run_id": "run-1"},
            )
            session = RewardFastSession(
                energy=50, cap=300, cost=20, after_view=paid(25, 300, 20),
            )
            engine = CoffeeEngine(session)
            engine.claim_budget = budget
            engine.reserve = 10
            engine.max_runs = 1
            with patch_vision(session), self.assertRaises(CoffeeExit) as caught:
                engine.run("Fast")
            self.assertIn("未通过核对", str(caught.exception))
            self.assertIn(budget.pending, str(caught.exception))
            self.assertEqual(session.clicks.count((1298, 988)), 1)
            self.assertEqual(budget.confirmed, 0)
            snapshot = ledger.snapshot()
            self.assertTrue(snapshot.blocked_for("coffee"))
            self.assertEqual(snapshot.pending[0]["phase"], "dispatched")

    def test_reserve_refill_hook_is_verified_before_claim(self):
        session = RewardFastSession(energy=50, cap=300, cost=20)
        engine = CoffeeEngine(session)
        engine.reserve = 40
        engine.max_runs = 1
        engine.allow_refill = True

        def hook(*, reason, energy_before=None):
            session.hook_calls.append((reason, energy_before))
            session.energy += 50
            return RefillResult(
                "行程计划表", 2, 1, energy_before, session.energy, "获得道具"
            )

        session.refill_travel_plan = hook
        with patch_vision(session):
            result = engine.run("Fast")
        self.assertTrue(result)
        self.assertEqual(session.hook_calls, [("reserve_shortfall", 50)])
        self.assertEqual(session.clicks.count((1298, 988)), 1)
        self.assertTrue(any("行程计划表补体已核验 2 -> 1" in line for line in session.logs))

    def test_reserve_refill_without_adapter_stops_before_claim(self):
        session = RewardFastSession(energy=50, cap=300, cost=20)
        engine = CoffeeEngine(session)
        engine.reserve = 40
        engine.allow_refill = True
        with patch_vision(session), self.assertRaises(CoffeeExit) as caught:
            engine.run("Fast")
        self.assertIn("已启用行程计划表补体但未能核验", str(caught.exception))
        self.assertEqual(session.clicks.count((1298, 988)), 0)

    def test_insufficient_balance_refill_hook_is_verified_before_claim(self):
        session = RewardFastSession(energy=10, cap=300, cost=20)
        engine = CoffeeEngine(session)
        engine.allow_refill = True
        engine.max_runs = 1

        def hook(*, reason, energy_before=None):
            session.hook_calls.append((reason, energy_before))
            session.energy += 30
            return RefillResult(
                "行程计划表", 1, 0, energy_before, session.energy, "补充成功"
            )

        session.refill_travel_plan = hook
        with patch_vision(session):
            result = engine.run("Fast")
        self.assertTrue(result)
        self.assertEqual(session.hook_calls, [("insufficient_balance", 10)])
        self.assertEqual(session.clicks.count((1298, 988)), 1)
        self.assertEqual(session.energy, 20)

    def test_finish_claim_enforces_max_runs_without_budget(self):
        engine = CoffeeEngine(Mock())
        engine._save = Mock()
        state = _RunState(peak=False, fast=False, started_runs=1)
        engine.max_runs = 1
        self.assertTrue(engine._finish_claim(state))
        self.assertEqual(state.claims, 1)
        state = _RunState(peak=False, fast=False, started_runs=1)
        engine.max_runs = 2
        self.assertFalse(engine._finish_claim(state))

    def test_red_cost_with_refill_opted_in_stops_without_claiming(self):
        session = FastSession(red_cost=True)
        engine = CoffeeEngine(session)
        engine.allow_refill = True
        with patch_vision(session), self.assertRaises(CoffeeExit) as caught:
            engine.run("Fast")
        self.assertIn("已启用行程计划表补体", str(caught.exception))
        self.assertEqual(session.clicks.count((1298, 988)), 0)

    def test_daily_prepare_claim_uses_two_button_layout(self):
        session = Mock()
        session.read_reward.return_value = ready(50, 300, 6, True)
        engine = CoffeeEngine(session)
        engine.reserve = 40
        state = _RunState(peak=False, fast=False, stage="play", target=0)
        frame = make_frame()
        reading, message = engine._prepare_claim(state, frame, True)
        self.assertIsNone(message)
        self.assertEqual(reading.cost, 6)
        session.read_reward.assert_called_once_with(
            frame, two_buttons=True, expected_cost=None
        )


class TestCoffeeIdleEngineAndTask(unittest.TestCase):
    def test_idle_refill_dialog_makes_normal_completion(self):
        session = RuleSession("refill", rules={"refill": 0.99})
        engine = CoffeeEngine(session)
        engine.idle_clear = True
        engine.verify_cost = True
        engine.expected_cost = 20
        with patch_vision(session):
            result = engine.run("Fast")
        self.assertIn("速清已结束", result)
        self.assertEqual(session.clicks, [(788, 763)])

    def test_idle_partial_mode_claims_two_rounds_and_settles_ledger(self):
        with TemporaryDirectory() as tmp:
            ledger = PendingChargeLedger(Path(tmp) / "pending.json")
            session = RewardFastSession(
                energy=50, cap=300, cost=20, refill_after_rechallenge=False,
            )
            task = make_coffee_task(
                AutoCoffeeIdleTask,
                {"Consumption Mode": "Partial", "Partial Claim Limit": 2},
            )
            with patch("src.tasks.AutoCoffeeTask.CoffeeSession", return_value=session), \
                    patch("src.tasks.AutoCoffeeTask.ensure_ready") as nav, \
                    patch("src.claim_budget.default_ledger", return_value=ledger), \
                    patch_vision(session):
                result = task.run()
            self.assertTrue(result)
            nav.assert_called_once_with("coffee", session)
            self.assertEqual(session.clicks.count((1298, 988)), 2)
            self.assertEqual(session.clicks.count((1213, 988)), 1)
            self.assertNotIn((788, 763), session.clicks)
            self.assertEqual(ledger.snapshot().confirmed_count("coffee"), 2)
            archives = ledger.snapshot().archives
            self.assertEqual([item["detail"]["source"] for item in archives],
                             ["coffee_idle", "coffee_idle"])
            self.assertEqual([item["detail"]["mode"] for item in archives],
                             ["fast", "fast"])
            self.assertEqual([item["detail"]["level"] for item in archives], [7, 7])
            self.assertEqual([item["detail"]["round"] for item in archives], [1, 2])
            self.assertIn("Verified claims: 2/2", task.info_set.call_args.args[1])
            self.assertEqual(session.reads[0][3], 20)
            self.assertEqual(session.reads[1][3], 20)
            self.assertEqual(session.energy, 10)

    def test_idle_red_cost_finishes_without_claim_or_refill_click(self):
        session = FastSession(red_cost=True, refill_after_rechallenge=False)
        task = make_coffee_task(AutoCoffeeIdleTask)
        with TemporaryDirectory() as tmp:
            ledger = PendingChargeLedger(Path(tmp) / "pending.json")
            with patch("src.tasks.AutoCoffeeTask.CoffeeSession", return_value=session), \
                    patch("src.tasks.AutoCoffeeTask.ensure_ready"), \
                    patch("src.claim_budget.default_ledger", return_value=ledger), \
                    patch_vision(session):
                result = task.run()
        self.assertTrue(result)
        self.assertEqual(session.clicks.count((1298, 988)), 0)
        self.assertEqual(session.clicks.count((788, 763)), 0)
        self.assertEqual(ledger.snapshot().confirmed_count("coffee"), 0)
        self.assertIn("Verified claims: 0/15", task.info_set.call_args.args[1])

    def test_idle_rejects_non_20_cost_before_claim_click(self):
        session = RewardFastSession(
            energy=50, cap=300, cost=4, refill_after_rechallenge=False,
        )
        task = make_coffee_task(AutoCoffeeIdleTask)
        with TemporaryDirectory() as tmp:
            ledger = PendingChargeLedger(Path(tmp) / "pending.json")
            with patch("src.tasks.AutoCoffeeTask.CoffeeSession", return_value=session), \
                    patch("src.tasks.AutoCoffeeTask.ensure_ready"), \
                    patch("src.claim_budget.default_ledger", return_value=ledger), \
                    patch_vision(session):
                result = task.run()
        self.assertFalse(result)
        self.assertEqual(session.clicks.count((1298, 988)), 0)
        self.assertIn("速清只领取消耗 20", task.info_set.call_args.args[1])
        self.assertFalse(ledger.snapshot().blocked_for("coffee"))

    def test_idle_uninsufficient_balance_completes_without_claim(self):
        session = RewardFastSession(
            energy=15, cap=300, cost=20, refill_after_rechallenge=False,
        )
        task = make_coffee_task(AutoCoffeeIdleTask)
        with TemporaryDirectory() as tmp:
            ledger = PendingChargeLedger(Path(tmp) / "pending.json")
            with patch("src.tasks.AutoCoffeeTask.CoffeeSession", return_value=session), \
                    patch("src.tasks.AutoCoffeeTask.ensure_ready"), \
                    patch("src.claim_budget.default_ledger", return_value=ledger), \
                    patch_vision(session):
                result = task.run()
        self.assertTrue(result)
        self.assertEqual(session.clicks.count((1298, 988)), 0)
        self.assertEqual(ledger.snapshot().confirmed_count("coffee"), 0)

    def test_idle_receipt_mismatch_keeps_pending_and_blocks_restart(self):
        with TemporaryDirectory() as tmp:
            ledger = PendingChargeLedger(Path(tmp) / "pending.json")
            session = RewardFastSession(
                energy=50, cap=300, cost=20,
                after_view=paid(35, 300, 20),
                refill_after_rechallenge=False,
            )
            task = make_coffee_task(AutoCoffeeIdleTask)
            with patch("src.tasks.AutoCoffeeTask.CoffeeSession", return_value=session), \
                    patch("src.tasks.AutoCoffeeTask.ensure_ready"), \
                    patch("src.claim_budget.default_ledger", return_value=ledger), \
                    patch_vision(session):
                result = task.run()
            self.assertFalse(result)
            self.assertEqual(session.clicks.count((1298, 988)), 1)
            message = task.info_set.call_args.args[1]
            self.assertIn("请核对待核记录", message)
            snapshot = ledger.snapshot()
            self.assertTrue(snapshot.blocked_for("coffee"))
            record = snapshot.pending[0]
            self.assertEqual(record["detail"]["source"], "coffee_idle")
            self.assertEqual(record["detail"]["mode"], "fast")
            self.assertEqual(record["detail"]["level"], 7)

            # A second run is blocked at preflight before navigation.
            session2 = RewardFastSession(refill_after_rechallenge=False)
            task2 = make_coffee_task(AutoCoffeeIdleTask)
            with patch("src.tasks.AutoCoffeeTask.CoffeeSession", return_value=session2), \
                    patch("src.tasks.AutoCoffeeTask.ensure_ready") as nav, \
                    patch("src.tasks.AutoCoffeeTask.CoffeeEngine") as engine_cls, \
                    patch("src.claim_budget.default_ledger", return_value=ledger):
                self.assertFalse(task2.run())
            nav.assert_not_called()
            engine_cls.assert_not_called()
            self.assertIn("待核记录", task2.info_set.call_args.args[1])

    def test_idle_receipt_accepts_one_point_natural_recovery(self):
        with TemporaryDirectory() as tmp:
            ledger = PendingChargeLedger(Path(tmp) / "pending.json")
            session = RewardFastSession(
                energy=50, cap=300, cost=20,
                after_view=paid(31, 300, 20),
                refill_after_rechallenge=False,
            )
            task = make_coffee_task(
                AutoCoffeeIdleTask,
                {"Consumption Mode": "Partial", "Partial Claim Limit": 1},
            )
            with patch("src.tasks.AutoCoffeeTask.CoffeeSession", return_value=session), \
                    patch("src.tasks.AutoCoffeeTask.ensure_ready"), \
                    patch("src.claim_budget.default_ledger", return_value=ledger), \
                    patch_vision(session):
                result = task.run()
            self.assertTrue(result)
            self.assertEqual(session.clicks.count((1298, 988)), 1)
            self.assertEqual(ledger.snapshot().confirmed_count("coffee"), 1)
            self.assertFalse(ledger.snapshot().blocked_for("coffee"))

    def test_idle_total_timeout_uses_config(self):
        session = RuleSession("front", jump_after=2, jump_by=61.0)
        task = make_coffee_task(AutoCoffeeIdleTask, {"Total Timeout (s)": 60})
        with TemporaryDirectory() as tmp:
            ledger = PendingChargeLedger(Path(tmp) / "pending.json")
            with patch("src.tasks.AutoCoffeeTask.CoffeeSession", return_value=session), \
                    patch("src.tasks.AutoCoffeeTask.ensure_ready"), \
                    patch("src.claim_budget.default_ledger", return_value=ledger), \
                    patch_vision(session):
                result = task.run()
        self.assertFalse(result)
        self.assertIn("总超时（60 秒）", task.info_set.call_args.args[1])
        self.assertEqual(session.clicks, [])

    def test_idle_config_defaults_validation_and_engine_wiring(self):
        task = make_coffee_task(AutoCoffeeIdleTask)
        self.assertEqual(
            task.default_config,
            {
                "Consumption Mode": "All",
                "Partial Claim Limit": 1,
                "Total Timeout (s)": 3600,
            },
        )
        self.assertEqual(task.config_type["Consumption Mode"]["options"], ["All", "Partial"])
        self.assertIsNone(task.validate_config("Consumption Mode", "Partial"))
        self.assertEqual(
            task.validate_config("Consumption Mode", "Some"),
            "Consumption Mode must be All or Partial.",
        )
        self.assertEqual(
            task.validate_config("Partial Claim Limit", 0),
            "Partial Claim Limit must be an integer from 1 to 15.",
        )
        self.assertIsNone(task.validate_config("Partial Claim Limit", 15))
        self.assertIsNotNone(task.validate_config("Partial Claim Limit", True))
        self.assertEqual(
            task.validate_config("Total Timeout (s)", 59),
            "Total Timeout (s) must be an integer from 60 to 86400.",
        )
        self.assertIsNone(task.validate_config("Total Timeout (s)", 60))
        self.assertIsNone(task.validate_config("unknown", "ignored"))
        self.assertEqual(task._claim_limit({"Consumption Mode": "All", "Partial Claim Limit": 1}), (15, None))
        self.assertEqual(
            task._claim_limit({"Consumption Mode": "Partial", "Partial Claim Limit": 7}),
            (7, None),
        )
        self.assertEqual(task.run_scope(), "Fast")

        task = make_coffee_task(
            AutoCoffeeIdleTask,
            {
                "Consumption Mode": "Partial",
                "Partial Claim Limit": 3,
                "Total Timeout (s)": 500,
            },
        )
        session = object()
        with TemporaryDirectory() as tmp:
            ledger = PendingChargeLedger(Path(tmp) / "pending.json")
            with patch("src.tasks.AutoCoffeeTask.CoffeeSession", return_value=session) as session_cls, \
                    patch("src.tasks.AutoCoffeeTask.ensure_ready") as nav, \
                    patch("src.tasks.AutoCoffeeTask.ClaimBudget") as budget_cls, \
                    patch("src.tasks.AutoCoffeeTask.CoffeeEngine") as engine_cls, \
                    patch("src.claim_budget.default_ledger", return_value=ledger):
                budget_cls.return_value.limit = 3
                budget_cls.return_value.confirmed = 0
                budget_cls.return_value.pending = None
                self.assertTrue(task.run())
        session_cls.assert_called_once_with(task)
        nav.assert_called_once_with("coffee", session)
        budget_cls.assert_called_once()
        self.assertEqual(budget_cls.call_args.args[:3], ("Coffee Idle Cleanup", 3, CoffeeExit))
        self.assertEqual(budget_cls.call_args.kwargs["group"], "coffee")
        self.assertEqual(budget_cls.call_args.kwargs["detail"]["source"], "coffee_idle")
        engine_cls.assert_called_once_with(session)
        engine = engine_cls.return_value
        self.assertTrue(engine.idle_clear)
        self.assertTrue(engine.verify_cost)
        self.assertEqual(engine.expected_cost, 20)
        self.assertFalse(engine.allow_refill)
        self.assertEqual(engine.reserve, 0)
        self.assertEqual(engine.max_runs, 0)
        self.assertIsNone(engine.level)
        self.assertEqual(engine.total_timeout, 500)
        engine.run.assert_called_once_with("Fast")

    def test_invalid_idle_config_stops_before_session(self):
        task = make_coffee_task(AutoCoffeeIdleTask, {"Consumption Mode": "Some"})
        with patch("src.tasks.AutoCoffeeTask.CoffeeSession") as session_cls:
            self.assertFalse(task.run())
        session_cls.assert_not_called()
        self.assertEqual(
            task.info_set.call_args.args[1],
            "Consumption Mode must be All or Partial.",
        )
        task.log_warning.assert_called_once_with(
            "Consumption Mode must be All or Partial.", notify=True
        )


class TestAutoCoffeeTaskSettings(unittest.TestCase):
    def test_default_settings_and_validation(self):
        task = make_coffee_task()
        self.assertEqual(task.default_config["Shop Level"], "Auto")
        self.assertEqual(
            task.config_type["Shop Level"]["options"],
            list(coffee_options.LEVEL_OPTIONS),
        )
        self.assertEqual(
            task.config_type["Navigation"]["options"],
            ["Enter and Stay", "Enter and Exit", "Lobby Only"],
        )
        self.assertEqual(task.default_config["Max Runs"], 0)
        self.assertEqual(task.default_config["Reserve Idle Stamina"], 0)
        self.assertFalse(task.default_config["Allow Travel Plan Refill"])
        self.assertEqual(task.default_config["Total Timeout (s)"], 1800)
        self.assertIsNone(task.validate_config("Shop Level", "Level 7"))
        self.assertEqual(
            task.validate_config("Shop Level", "Level 8"),
            "Level must be Auto, Highest Unlocked, or Level 1 through Level 7.",
        )
        self.assertEqual(
            task.validate_config("Max Runs", 100),
            "Max Runs must be an integer from 0 to 99.",
        )
        self.assertIsNotNone(task.validate_config("Max Runs", True))
        self.assertEqual(
            task.validate_config("Reserve Idle Stamina", 301),
            "Reserve Idle Stamina must be an integer from 0 to 300.",
        )
        self.assertEqual(
            task.validate_config("Allow Travel Plan Refill", 1),
            "Allow Travel Plan Refill must be true or false.",
        )
        self.assertEqual(
            task.validate_config("Navigation", "Teleport"),
            "Navigation must be Enter and Stay, Enter and Exit, or Lobby Only.",
        )
        self.assertEqual(
            task.validate_config("Total Timeout (s)", 30),
            "Total Timeout (s) must be an integer from 60 to 86400.",
        )
        self.assertIsNone(task.validate_config("Total Timeout (s)", 60))
        self.assertIsNone(task.validate_config("Total Timeout (s)", 86400))

    def test_settings_are_passed_to_engine_and_lobby_only_skips_navigation(self):
        task = make_coffee_task(config={
            "Shop Level": "Level 4",
            "Max Runs": 3,
            "Reserve Idle Stamina": 25,
            "Allow Travel Plan Refill": True,
            "Navigation": "Lobby Only",
            "Total Timeout (s)": 900,
        })
        session = object()
        with TemporaryDirectory() as tmp:
            ledger = PendingChargeLedger(Path(tmp) / "pending.json")
            with patch("src.tasks.AutoCoffeeTask.CoffeeSession", return_value=session), \
                    patch("src.tasks.AutoCoffeeTask.ensure_ready") as nav, \
                    patch("src.tasks.AutoCoffeeTask.CoffeeEngine") as engine_cls, \
                    patch("src.claim_budget.default_ledger", return_value=ledger):
                self.assertTrue(task.run())
                # ClaimBudget writes only on dispatch; empty ledger stays clean.
                self.assertFalse(ledger.snapshot().blocked)
        nav.assert_not_called()
        engine_cls.assert_called_once_with(session)
        engine = engine_cls.return_value
        self.assertEqual(engine.level, 3)
        self.assertEqual(engine.max_runs, 3)
        self.assertEqual(engine.reserve, 25)
        self.assertTrue(engine.allow_refill)
        self.assertEqual(engine.total_timeout, 900)
        engine.run.assert_called_once_with("Daily")

    def test_invalid_new_setting_stops_before_session(self):
        task = make_coffee_task(config={"Shop Level": "Level 8"})
        with patch("src.tasks.AutoCoffeeTask.CoffeeSession") as session_cls:
            self.assertFalse(task.run())
        session_cls.assert_not_called()
        self.assertIn("Level must be", task.info_set.call_args.args[1])

    def test_enter_and_exit_calls_safe_exit_after_success(self):
        task = make_coffee_task(config={"Navigation": "Enter and Exit"})
        session = object()
        result = SimpleNamespace(returned_home=True, reason="")
        with TemporaryDirectory() as tmp:
            ledger = PendingChargeLedger(Path(tmp) / "pending.json")
            with patch("src.tasks.AutoCoffeeTask.CoffeeSession", return_value=session), \
                    patch("src.tasks.AutoCoffeeTask.ensure_ready") as nav, \
                    patch("src.tasks.AutoCoffeeTask.CoffeeEngine"), \
                    patch("src.tasks.AutoCoffeeTask.leave_workshop", return_value=result) as leave, \
                    patch("src.claim_budget.default_ledger", return_value=ledger):
                self.assertTrue(task.run())
        nav.assert_called_once_with("coffee", session)
        leave.assert_called_once_with(task)
        self.assertEqual(task.log_info.call_count, 2)
        self.assertTrue(any("left the workshop" in call.args[0] for call in task.log_info.call_args_list))

    def test_enter_and_exit_failure_is_reported(self):
        task = make_coffee_task(config={"Navigation": "Enter and Exit"})
        result = SimpleNamespace(returned_home=False, reason="仍停在未知页面")
        with TemporaryDirectory() as tmp:
            ledger = PendingChargeLedger(Path(tmp) / "pending.json")
            with patch("src.tasks.AutoCoffeeTask.CoffeeSession"), \
                    patch("src.tasks.AutoCoffeeTask.ensure_ready"), \
                    patch("src.tasks.AutoCoffeeTask.CoffeeEngine"), \
                    patch("src.tasks.AutoCoffeeTask.leave_workshop", return_value=result), \
                    patch("src.claim_budget.default_ledger", return_value=ledger):
                self.assertFalse(task.run())
        self.assertIn("automatic exit was not confirmed", task.info_set.call_args.args[1])
        self.assertIn("仍停在未知页面", task.info_set.call_args.args[1])
        task.log_warning.assert_called_once()
        task.log_info.assert_not_called()

    def test_enter_and_stay_does_not_call_exit(self):
        task = make_coffee_task()
        with TemporaryDirectory() as tmp:
            ledger = PendingChargeLedger(Path(tmp) / "pending.json")
            with patch("src.tasks.AutoCoffeeTask.CoffeeSession"), \
                    patch("src.tasks.AutoCoffeeTask.ensure_ready") as nav, \
                    patch("src.tasks.AutoCoffeeTask.CoffeeEngine"), \
                    patch("src.tasks.AutoCoffeeTask.leave_workshop") as leave, \
                    patch("src.claim_budget.default_ledger", return_value=ledger):
                self.assertTrue(task.run())
        nav.assert_called_once()
        leave.assert_not_called()

    def test_idle_task_is_registered_and_has_unique_icon(self):
        from src.config import config
        from src.task_icons import task_icon

        self.assertIn(
            ["src.tasks.AutoCoffeeIdleTask", "AutoCoffeeIdleTask"],
            config["onetime_tasks"],
        )
        task = AutoCoffeeIdleTask(Mock(), None)
        self.assertEqual(task.icon, task_icon("coffee_idle"))
        self.assertEqual(task.name, "Coffee Idle Cleanup")

    def test_refill_forbidden_words_checked_in_buttons_and_cross_counts(self):
        for override in (
            {"confirm_words": ("确认购买",)},
            {"cancel_words": ("续订",)},
            {"count_words": ("拥有1月卡",)},
            {"desc_words": ("消耗 1 行程计划表 兑换次数:2",)},
            {"desc_words": ("消耗 2 行程计划表 兑换次数:1",)},
        ):
            base = dict(
                title_words=("空闲行程补充",),
                desc_words=("消耗 1 行程计划表 补充 60 空闲行程",),
                cancel_words=("取消",),
                confirm_words=("确认",),
                count_words=("拥有2",),
                energy_words=("50/300",),
            )
            base.update(override)
            action, _why = decide_refill_modal(parse_modal_words(**base))
            self.assertEqual(action, "cancel", override)

    def test_balance_wide_fallback_reads_unclipped_settlement_and_lobby_balance(self):
        from src.coffee import bill, reward

        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        lobby_reads = {reward.BALANCE_WIDE_REGION: ("204/300",)}
        got_lobby = reward.read_reward(
            frame,
            lambda region: {
                (864, 372, 1054, 450): ("获得道具",),
                (1190, 900, 1384, 953): ("消耗：20",),
                (895, 574, 1026, 657): ("1/1",),
                (895, 705, 1034, 768): ("20000",),
                (1228, 958, 1346, 1012): ("领取奖励",),
                (899, 534, 1026, 648): ("1/1",),
                **lobby_reads,
            }.get(tuple(region), ()),
            expected_cost=20,
        )
        self.assertEqual(got_lobby, ready(204, 300, 20))
        peak = bill.read_peak_bill(
            frame,
            lambda region: {
                bill.PEAK_BALANCE_WIDE_REGION: ("268/300",),
                bill.PEAK_FRACTION_REGION: ("9/9",),
                bill.PEAK_COINS_REGION: ("18000",),
                bill.PEAK_COST_REGION: ("消耗：18",),
            }.get(tuple(region), ()),
        )
        self.assertEqual(peak.energy, 268)
        self.assertEqual(peak.cap, 300)



    def test_refill_forbidden_words_checked_in_buttons_and_cross_counts(self):
        for override in (
            {"confirm_words": ("确认购买",)},
            {"cancel_words": ("续订",)},
            {"count_words": ("拥有1月卡",)},
            {"desc_words": ("消耗 1 行程计划表 兑换次数:2",)},
            {"desc_words": ("消耗 2 行程计划表 兑换次数:1",)},
        ):
            base = dict(
                title_words=("空闲行程补充",),
                desc_words=("消耗 1 行程计划表 补充 60 空闲行程",),
                cancel_words=("取消",),
                confirm_words=("确认",),
                count_words=("拥有2",),
                energy_words=("50/300",),
            )
            base.update(override)
            action, _why = decide_refill_modal(parse_modal_words(**base))
            self.assertEqual(action, "cancel", override)

    def test_balance_wide_fallback_reads_unclipped_settlement_and_lobby_balance(self):
        from src.coffee import bill, reward

        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertGreaterEqual(RefillLayout().energy_region[2], 1868)
        self.assertLessEqual(RefillLayout().energy_region[0], 1621)

        def wide_reward_reader(region):
            return {
                reward.BALANCE_REGION: ("268",),  # simulated clipped tight box
                reward.BALANCE_WIDE_REGION: ("268/300",),
                (864, 372, 1054, 450): ("营业完成",),
                (1190, 900, 1384, 953): ("消耗:20",),
                (895, 574, 1026, 657): ("1/1", "耗费空闲行程"),
                (895, 705, 1034, 768): ("20000",),
                (1228, 958, 1346, 1012): ("领取奖励",),
            }.get(tuple(region), ())

        self.assertEqual(read_reward(frame, wide_reward_reader), ready(268, 300, 20))

        def wide_bill_reader(region):
            return {
                bill.PEAK_BALANCE_REGION: (),
                bill.PEAK_BALANCE_WIDE_REGION: ("268/300",),
                bill.PEAK_FRACTION_REGION: ("9/9", "耗费空闲行程"),
                bill.PEAK_COINS_REGION: ("18000",),
                bill.PEAK_COST_REGION: ("消耗:18",),
            }.get(tuple(region), ())

        parsed = bill.read_peak_bill(frame, wide_bill_reader)
        self.assertEqual(parsed, bill.PeakBill(268, 300, 9, 9, 18, 18000, False))


if __name__ == "__main__":
    unittest.main()
