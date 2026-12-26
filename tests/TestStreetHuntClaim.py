"""Claim-boundary and pending-charge accounting tests for the street hunt."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from src.pending_charges import PendingChargeError
from src.street_hunt.claim import LEDGER_GROUP, LEDGER_KIND, StreetClaim, evaluate_claim
from src.street_hunt.model import (
    ButtonSignal,
    HuntExit,
    Observation,
    SCREEN_CLAIM_OFFER,
    SCREEN_RESULTS,
    SCREEN_WORLD,
)


class FakeLedger:
    def __init__(self, *, blocked=False):
        self.blocked_flag = blocked
        self.events = []
        self.records = {}
        self.next_id = 0
        self.fail_begin = None
        self.mark_result = True
        self.mark_error = None
        self.settle_result = True
        self.withdraw_result = True
        self.withdraw_error = None

    def snapshot(self):
        self.events.append(("snapshot",))
        return SimpleNamespace(
            blocked=self.blocked_flag,
            blocked_for=lambda group: self.blocked_flag,
        )

    def begin(self, kind, *, task="", detail=None, group=None):
        self.events.append(("begin", kind, detail, group))
        if self.fail_begin is not None:
            raise self.fail_begin
        self.next_id += 1
        record_id = f"r{self.next_id}"
        self.records[record_id] = "prepared"
        return {"id": record_id}

    def mark_dispatched(self, record_id, *, now=None):
        self.events.append(("mark_dispatched", record_id))
        if self.mark_error is not None:
            raise self.mark_error
        if self.mark_result:
            self.records[record_id] = "dispatched"
        return self.mark_result

    def settle(self, record_id, *, now=None):
        self.events.append(("settle", record_id))
        if self.settle_result:
            self.records[record_id] = "settled"
        return self.settle_result

    def withdraw(self, record_id, *, now=None):
        self.events.append(("withdraw", record_id))
        if self.withdraw_error is not None:
            raise self.withdraw_error
        if self.withdraw_result:
            self.records.pop(record_id, None)
        return self.withdraw_result


def offer(cost=20, idle=45, button=True):
    return Observation(
        screen=SCREEN_CLAIM_OFFER,
        claim_button=ButtonSignal(1100, 800) if button else None,
        claim_cost=cost,
        idle_remaining=idle,
    )


class TestEvaluateClaim(unittest.TestCase):
    def test_recognised_offer_within_balance_is_allowed(self):
        for cost, idle in ((10, 10), (10, 300), (20, 20), (20, 45), (20, 300)):
            with self.subTest(cost=cost, idle=idle):
                decision = evaluate_claim(offer(cost, idle), remaining=3)
                self.assertTrue(decision.allowed, decision.reason)
                self.assertEqual(decision.reason, "")

    def test_no_remaining_claims_blocks_even_valid_offer(self):
        decision = evaluate_claim(offer(10, 50), remaining=0)
        self.assertFalse(decision.allowed)
        self.assertIn("领奖次数已用完", decision.reason)
        self.assertFalse(evaluate_claim(offer(10, 50), remaining=-1).allowed)

    def test_wrong_screen_is_rejected(self):
        for screen in (SCREEN_WORLD, SCREEN_RESULTS, "unknown", ""):
            observation = Observation(screen=screen, claim_cost=10, idle_remaining=50,
                                      claim_button=ButtonSignal(1, 2))
            decision = evaluate_claim(observation, remaining=2)
            self.assertFalse(decision.allowed)
            self.assertIn("当前不是领奖界面", decision.reason)

    def test_cost_must_be_exactly_10_or_20(self):
        for cost in (None, 0, 5, 9, 11, 15, 19, 21, 30, 150, -10, "10", 10.0, True, False):
            with self.subTest(cost=cost):
                decision = evaluate_claim(offer(cost, 300), remaining=2)
                self.assertFalse(decision.allowed, f"cost={cost!r} must be refused")
                self.assertIn("只支持 10 或 20 空闲行程", decision.reason)
                self.assertIn("未点击领奖", decision.reason)

    def test_missing_or_invalid_balance_is_rejected(self):
        for idle in (None, -1, 301, 1000, True, False, "50", 30.0, [30]):
            with self.subTest(idle=idle):
                decision = evaluate_claim(offer(20, idle), remaining=2)
                self.assertFalse(decision.allowed, f"idle={idle!r} must be refused")
                self.assertIn("未点击领奖", decision.reason)
                if idle is None:
                    self.assertIn("未识别到剩余空闲行程", decision.reason)
                else:
                    self.assertIn("0-300", decision.reason)

    def test_balance_must_cover_the_cost(self):
        for cost, idle in ((10, 9), (20, 19), (20, 0), (10, 0)):
            with self.subTest(cost=cost, idle=idle):
                decision = evaluate_claim(offer(cost, idle), remaining=2)
                self.assertFalse(decision.allowed)
                self.assertIn("不足以支付", decision.reason)
                self.assertIn("未点击领奖", decision.reason)

    def test_balance_equal_to_cost_is_allowed(self):
        self.assertTrue(evaluate_claim(offer(20, 20), remaining=1).allowed)
        self.assertTrue(evaluate_claim(offer(10, 10), remaining=1).allowed)


class TestStreetClaimBudget(unittest.TestCase):
    def _claim(self, limit=2, ledger=None, blocked=False):
        self.ledger = ledger if ledger is not None else FakeLedger(blocked=blocked)
        self.task = SimpleNamespace(name="AutoStreetHuntTask")
        return StreetClaim(self.task, limit, ledger=self.ledger)

    def test_shared_ledger_scope_and_kind(self):
        claim = self._claim()
        events = []
        claim.dispatch(lambda: events.append("click"))
        begin = [e for e in self.ledger.events if e[0] == "begin"][0]
        self.assertEqual(begin[1], LEDGER_KIND)
        self.assertEqual(begin[3], LEDGER_GROUP)
        self.assertEqual(begin[2]["task"], "street_hunt")
        self.assertEqual(begin[2]["source"], "street_hunt")
        self.assertEqual(begin[2]["limit"], 2)
        self.assertEqual(begin[2]["attempt"], 1)
        self.assertEqual(events, ["click"])

    def test_limit_and_initial_state(self):
        claim = self._claim(limit=3)
        self.assertEqual((claim.limit, claim.remaining, claim.confirmed), (3, 3, 0))
        self.assertIsNone(claim.pending)
        claim0 = self._claim(limit=0)
        self.assertEqual((claim0.limit, claim0.remaining), (0, 0))

    def test_preflight_blocks_only_with_remaining_claims_and_pending_record(self):
        claim = self._claim(blocked=True)
        with self.assertRaises(HuntExit) as caught:
            claim.preflight()
        self.assertIn("不启动新的领奖任务", str(caught.exception))
        exhausted = self._claim(limit=0, blocked=True)
        exhausted.preflight()  # nothing to claim: no preflight failure
        clean = self._claim()
        clean.preflight()
        self.assertEqual(self.ledger.events, [("snapshot",)])

    def test_dispatch_persists_and_marks_before_clicking(self):
        claim = self._claim(limit=2)
        order = []
        ledger = self.ledger
        original_begin = ledger.begin
        original_mark = ledger.mark_dispatched

        def begin(*args, **kwargs):
            order.append("begin")
            return original_begin(*args, **kwargs)

        def mark(*args, **kwargs):
            order.append("mark_dispatched")
            return original_mark(*args, **kwargs)

        ledger.begin = begin
        ledger.mark_dispatched = mark
        claim.dispatch(lambda: order.append("click"))
        self.assertEqual(order, ["begin", "mark_dispatched", "click"])
        self.assertEqual(claim.remaining, 1)
        self.assertEqual(claim.confirmed, 0)
        self.assertEqual(claim.pending, "r1")
        self.assertEqual(ledger.records["r1"], "dispatched")

    def test_begin_failure_never_clicks_and_keeps_count(self):
        claim = self._claim(limit=2)
        self.ledger.fail_begin = PendingChargeError("disk full")
        clicks = []
        with self.assertRaises(HuntExit) as caught:
            claim.dispatch(lambda: clicks.append("x"))
        self.assertIn("无法登记领奖", str(caught.exception))
        self.assertEqual(clicks, [])
        self.assertEqual(claim.remaining, 2)
        self.assertIsNone(claim.pending)

    def test_mark_not_saved_clears_pending_and_never_clicks(self):
        claim = self._claim(limit=2)
        self.ledger.mark_result = False
        clicks = []
        with self.assertRaises(HuntExit) as caught:
            claim.dispatch(lambda: clicks.append("x"))
        self.assertIn("未发送点击", str(caught.exception))
        self.assertEqual(clicks, [])
        self.assertEqual(claim.remaining, 2)
        self.assertIsNone(claim.pending)
        self.assertEqual(self.ledger.events[-1], ("mark_dispatched", "r1"))
        self.assertEqual(claim.with_pending("未发送点击"), "未发送点击")

    def test_mark_error_withdraws_and_keeps_count(self):
        claim = self._claim(limit=2)
        self.ledger.mark_error = PendingChargeError("io")
        clicks = []
        with self.assertRaises(HuntExit) as caught:
            claim.dispatch(lambda: clicks.append("x"))
        self.assertIn("本次次数未扣除", str(caught.exception))
        self.assertEqual(clicks, [])
        self.assertEqual(claim.remaining, 2)
        self.assertIsNone(claim.pending)

    def test_mark_error_with_failed_withdraw_keeps_pending_for_review(self):
        claim = self._claim(limit=2)
        self.ledger.mark_error = PendingChargeError("io")
        self.ledger.withdraw_result = False
        with self.assertRaises(HuntExit):
            claim.dispatch(lambda: None)
        self.assertEqual(claim.remaining, 2)
        self.assertEqual(claim.pending, "r1")

    def test_click_error_leaves_pending_record_and_counts_the_attempt(self):
        claim = self._claim(limit=2)

        def failing_click():
            raise RuntimeError("input backend failed")

        with self.assertRaises(RuntimeError):
            claim.dispatch(failing_click)
        self.assertEqual(claim.remaining, 1)
        self.assertEqual(claim.confirmed, 0)
        self.assertEqual(claim.pending, "r1")
        self.assertEqual(self.ledger.records["r1"], "dispatched")
        self.assertIn("r1", claim.with_pending("点击失败"))
        with self.assertRaises(HuntExit) as caught:
            claim.check_complete()
        self.assertIn("领奖结果不明", str(caught.exception))
        self.assertIn("r1", str(caught.exception))

    def test_second_dispatch_while_pending_is_refused_before_ledger(self):
        claim = self._claim(limit=2)
        claim.dispatch(lambda: None)
        events_before = list(self.ledger.events)
        with self.assertRaises(HuntExit):
            claim.dispatch(lambda: self.fail("must not click"))
        self.assertEqual(self.ledger.events, events_before)
        self.assertEqual(claim.remaining, 1)

    def test_exhausted_budget_refuses_dispatch_and_reports_boundary(self):
        claim = self._claim(limit=1)
        clicks = []
        claim.dispatch(lambda: clicks.append("first"))
        self.assertEqual(claim.remaining, 0)
        self.assertFalse(claim.evaluate(offer(10, 50)).allowed)
        with self.assertRaises(HuntExit) as caught:
            claim.dispatch(lambda: clicks.append("second"))
        self.assertIn("领奖次数已用完", str(caught.exception))
        self.assertEqual(clicks, ["first"])

    def test_received_settles_and_counts_confirmed_only_on_success(self):
        claim = self._claim(limit=2)
        claim.dispatch(lambda: None)
        claim.received()
        self.assertEqual(claim.confirmed, 1)
        self.assertIsNone(claim.pending)
        self.assertEqual(self.ledger.records["r1"], "settled")
        self.assertEqual(claim.remaining, 1)
        claim.check_complete()
        self.assertNotIn(("settle", "r1"), [])  # settled exactly once
        self.assertEqual(self.ledger.events.count(("settle", "r1")), 1)

    def test_received_without_pending_or_failed_settle_keeps_pending(self):
        claim = self._claim(limit=2)
        with self.assertRaises(HuntExit) as caught:
            claim.received()
        self.assertIn("无法核销领奖", str(caught.exception))
        self.assertEqual(claim.confirmed, 0)

        claim.dispatch(lambda: None)
        self.ledger.settle_result = False
        with self.assertRaises(HuntExit) as caught:
            claim.received()
        self.assertIn("无法核销领奖", str(caught.exception))
        self.assertEqual(claim.confirmed, 0)
        self.assertEqual(claim.pending, "r1")
        self.assertEqual(claim.remaining, 1)

    def test_with_pending_message_formatting(self):
        claim = self._claim(limit=1)
        claim.dispatch(lambda: None)
        self.assertEqual(
            claim.with_pending("点击领取后未识别到回执。"),
            "点击领取后未识别到回执。请核对待核记录 r1",
        )
        self.assertEqual(
            claim.with_pending("点击领取后未识别到回执"),
            "点击领取后未识别到回执。请核对待核记录 r1",
        )
        self.assertEqual(
            claim.with_pending("receipt missing."),
            "receipt missing. 请核对待核记录 r1",
        )
        # Already mentions the record: never duplicated.
        once = claim.with_pending("点击领取后未识别到回执。")
        self.assertEqual(claim.with_pending(once), once)

    def test_evaluate_delegates_remaining_from_budget(self):
        claim = self._claim(limit=1)
        self.assertTrue(claim.evaluate(offer(10, 10)).allowed)
        claim.dispatch(lambda: None)
        decision = claim.evaluate(offer(10, 10))
        self.assertFalse(decision.allowed)
        self.assertIn("领奖次数已用完", decision.reason)


if __name__ == "__main__":
    unittest.main()
