"""Offline tests for the activity top-up planner and Peak bill adjustment."""
from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from src.coffee.bill import (
    PEAK_MAX_COST, PEAK_MIN_COST, PEAK_MINUS_POINT, PeakBill,
    parse_peak_bill, verify_peak_receipt,
)
from src.coffee.engine import CoffeeEngine, CoffeeExit, _RunState
from src.coffee.reward import RewardView
from src.daily_topup_strategy import plan_activity_topup
from tests.TestCoffeeFeature import SessionBase, make_frame


class BillSession(SessionBase):
    def __init__(self, bill=None, bills=None):
        super().__init__()
        self.bill = bill
        self.bills = list(bills or [])
        self.frame = make_frame()
        self.minus_clicks = 0

    def screen(self):
        self.screen_calls += 1
        return self.frame

    def click(self, x, y):
        super().click(x, y)
        if (x, y) == PEAK_MINUS_POINT:
            self.minus_clicks += 1
            if self.bills:
                self.bill = self.bills.pop(0)
            elif self.bill is not None:
                self.bill = PeakBill(
                    self.bill.balance, self.bill.cap,
                    self.bill.count - 1, self.bill.maximum,
                    self.bill.cost - 2, self.bill.coins - 2000,
                    self.bill.adjustable,
                )

    def read_peak_bill(self, frame):
        if callable(self.bill):
            return self.bill(frame)
        return self.bill


class TestActivityTopupPlanner(unittest.TestCase):
    def test_complete_unknown_and_invalid_inputs_never_plan_consumption(self):
        done = plan_activity_topup(
            score=100, energy=50, leisure=0, item=0,
            authorized=("consumable", "coffee", "training"))
        self.assertEqual(done.outcome, "complete")
        self.assertEqual(done.actions, ())

        for kwargs in (
            {"score": None},
            {"score": 101},
            {"energy": None},
            {"leisure": None},
            {"item": None},
            {"budget": None},
            {"budget": -2},
            {"reserve": -1},
        ):
            base = dict(score=40, energy=50, leisure=0, item=0,
                        authorized=("consumable", "coffee"))
            base.update(kwargs)
            with self.subTest(kwargs=kwargs):
                plan = plan_activity_topup(**base)
                self.assertEqual(plan.outcome, "unknown", plan)
                self.assertEqual(plan.actions, ())
        bad = plan_activity_topup(
            score=40, energy=50, leisure=0, item=0,
            authorized=("coffee",), path_priority=("unknown",))
        self.assertEqual(bad.outcome, "unknown")

    def test_priority_limits_and_authorization_order_free_paths(self):
        plan = plan_activity_topup(
            score=80, energy=50, leisure=0, item=0,
            authorized=("consumable", "coffee", "training"),
            training_available=True,
            path_limits={"consumable": 1, "coffee": 1, "training": 2},
        )
        self.assertEqual(plan.outcome, "ready")
        self.assertEqual(plan.thresholds, (100,))
        self.assertEqual(plan.remaining, 20)
        self.assertEqual([a.path for a in plan.actions],
                         ["consumable", "coffee"])
        self.assertEqual(plan.action_for("consumable").expected_gain, 10)
        self.assertEqual(plan.action_for("coffee").target_cost, 10)

        reverse = plan_activity_topup(
            score=90, energy=50, leisure=0, item=0,
            authorized=("consumable", "coffee", "training"),
            training_available=True,
            path_priority=("training", "coffee", "consumable"),
        )
        self.assertEqual([a.path for a in reverse.actions], ["training"])
        self.assertEqual(reverse.action_for("training").expected_gain, 10)

        disabled = plan_activity_topup(
            score=40, energy=50, leisure=0, item=0,
            authorized=("coffee",),
        )
        self.assertEqual([a.path for a in disabled.actions], ["coffee"])
        self.assertEqual(disabled.reasons.count("consumable_disabled"), 1)

    def test_coffee_cost_is_lowered_to_remaining_budget_balance_and_minimum(self):
        self.assertEqual(plan_activity_topup(
            score=60, energy=50, leisure=0, item=1,
            authorized=("coffee",)).target_cost, 30)
        self.assertEqual(plan_activity_topup(
            score=76, energy=50, leisure=0, item=1,
            authorized=("coffee",)).target_cost, 24)
        self.assertEqual(plan_activity_topup(
            score=75, energy=50, leisure=0, item=1,
            authorized=("coffee",)).target_cost, 26)
        self.assertEqual(plan_activity_topup(
            score=99, energy=50, leisure=0, item=1,
            authorized=("coffee",)).target_cost, 10)
        self.assertEqual(plan_activity_topup(
            score=60, energy=50, leisure=0, item=1,
            authorized=("coffee",), budget=18).target_cost, 18)
        self.assertEqual(plan_activity_topup(
            score=60, energy=50, leisure=0, item=1,
            authorized=("coffee",), idle_balance=25, reserve=5).target_cost, 20)
        none = plan_activity_topup(
            score=60, energy=50, leisure=0, item=1,
            authorized=("coffee",), idle_balance=18, reserve=10)
        self.assertEqual(none.outcome, "unavailable")
        self.assertIn("coffee_budget_insufficient", none.reasons)
        self.assertEqual(none.actions, ())

    def test_tasks_done_or_unauthorized_produce_no_action(self):
        for kwargs, authorized in (
            ({"energy": 150}, ("consumable", "coffee", "training")),
            ({"leisure": 10}, ("coffee",)),
            ({"item": 1}, ("consumable",)),
        ):
            base = dict(score=40, energy=50, leisure=0, item=0,
                        authorized=authorized)
            base.update(kwargs)
            with self.subTest(kwargs=kwargs):
                plan = plan_activity_topup(**base)
                self.assertEqual(plan.outcome, "unavailable")
                self.assertEqual(plan.actions, ())
        no_auth = plan_activity_topup(
            score=40, energy=50, leisure=0, item=0, authorized=())
        self.assertEqual(no_auth.outcome, "unavailable")
        self.assertEqual(no_auth.actions, ())


class TestPeakBillParsing(unittest.TestCase):
    def good(self, **overrides):
        values = dict(
            balance_words=("103/300",),
            fraction_words=("10/15", "空闲行程"),
            coins_words=("20000",),
            cost_words=("消耗:20",),
            minus_words=("-",),
        )
        values.update(overrides)
        return parse_peak_bill(**values)

    def test_parse_and_verify_peak_receipt(self):
        bill = self.good()
        self.assertEqual(bill, PeakBill(103, 300, 10, 15, 20, 2000 * 10, True))
        self.assertFalse(self.good(minus_words=()).adjustable)
        for bad in (
            {"balance_words": ("103/300", "extra")},
            {"fraction_words": ("10/5",)},
            {"fraction_words": ("10/15", "2/3")},
            {"coins_words": ("19000",)},
            {"cost_words": ("19",)},
            {"cost_words": ("abc",)},
            {"cost_words": ("20",), "coins_words": ("20001",)},
        ):
            with self.subTest(bad=bad):
                self.assertIsNone(self.good(**bad))
        receipt = RewardView("paid", 83, 300, 20, 20000)
        self.assertTrue(verify_peak_receipt(bill, receipt))
        # One idle-stamina point can recover while the claim is settling.
        self.assertTrue(verify_peak_receipt(bill, RewardView("paid", 84, 300, 20, 20000)))
        for bad_receipt in (
            None,
            RewardView("paid", 82, 300, 20, 20000),
            RewardView("paid", 85, 300, 20, 20000),
            RewardView("paid", 83, 301, 20, 20000),
            RewardView("paid", 83, 300, 18, 20000),
            RewardView("ready", 83, 300, 20, 20000),
        ):
            self.assertFalse(verify_peak_receipt(bill, bad_receipt))

    def test_engine_lowers_peak_shares_step_by_step_and_stops_fail_closed(self):
        initial = PeakBill(100, 300, 15, 15, 30, 30000, True)
        session = BillSession(initial)
        engine = CoffeeEngine(session)
        engine.peak_target_cost = 20
        engine.peak_budget = 20
        state = _RunState(peak=True, fast=False, last=session.now())
        bill = engine._prepare_peak_bill(state, session.frame)
        self.assertEqual((bill.count, bill.cost), (10, 20))
        self.assertEqual(session.minus_clicks, 5)
        self.assertEqual(session.clicks, [PEAK_MINUS_POINT] * 5)

        # Missing reading or non-adjustable control stops without any click.
        for bad in (None, PeakBill(100, 300, 15, 15, 30, 30000, False),
                    PeakBill(8, 300, 15, 15, 30, 30000, True)):
            session = BillSession(bad)
            engine = CoffeeEngine(session)
            engine.peak_target_cost = 20
            with self.subTest(bad=bad), self.assertRaises(CoffeeExit):
                engine._prepare_peak_bill(state, session.frame)
            self.assertEqual(session.clicks, [])

        # An invalid target (odd / outside 10-30) never clicks or claims.
        session = BillSession(initial)
        engine = CoffeeEngine(session)
        engine.peak_target_cost = 11
        with self.assertRaises(CoffeeExit):
            engine._prepare_peak_bill(state, session.frame)
        self.assertEqual(session.clicks, [])
        # Failed adjustment verification stops before retrying or claiming.
        session = BillSession(initial)
        session.read_peak_bill = (
            lambda frame: initial if not session.minus_clicks else None)
        # The initial settled reading succeeds before the minus click, then
        # every post-click reading is unknown and must stop with one click.
        engine = CoffeeEngine(session)
        engine.peak_target_cost = 20
        with self.assertRaises(CoffeeExit):
            engine._prepare_peak_bill(state, session.frame)
        self.assertEqual(session.minus_clicks, 1)

        # Verify the whole reward handler only claims after the adjusted bill.
        reward = make_frame()
        session = BillSession(initial)
        session.frame = reward
        session.match = lambda a, key: 0.99 if key == "claim3" else 0.0
        session.sleep = lambda seconds: setattr(session, "clock", session.clock + seconds)
        session.screen = lambda: reward
        engine = CoffeeEngine(session)
        engine.peak_target_cost = 20
        state = _RunState(peak=True, fast=False, stage="play", last=session.now())
        with patch("src.coffee.engine.vision.match", side_effect=session.match):
            engine._handle_reward(state, session.now)
        self.assertEqual(session.clicks.count(PEAK_MINUS_POINT), 5)
        self.assertEqual(session.clicks.count((1298, 988)), 1)
        self.assertEqual(state.stage, "claim")


if __name__ == "__main__":
    unittest.main()
