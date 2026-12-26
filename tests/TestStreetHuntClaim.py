"""Claim boundary and shared-ledger accounting tests for the real street hunt."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from src.pending_charges import PendingChargeError
from src.street_hunt.claim import (
    LEDGER_GROUP,
    LEDGER_KIND,
    StreetClaim,
    evaluate_claim,
)
from src.street_hunt.model import HuntExit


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

    def snapshot(self):
        return SimpleNamespace(blocked=self.blocked_flag,
                               blocked_for=lambda group: self.blocked_flag)

    def begin(self, kind, *, task="", detail=None, group=None):
        self.events.append(("begin", kind))
        if self.fail_begin is not None:
            raise self.fail_begin
        self.next_id += 1
        record_id = f"r{self.next_id}"
        self.records[record_id] = "prepared"
        return {"id": record_id}

    def mark_dispatched(self, record_id, *, now=None):
        self.events.append(("mark", record_id))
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
        self.records.pop(record_id, None)
        return True


class TestEvaluateClaim(unittest.TestCase):
    def test_recognised_cost_within_balance_is_allowed(self):
        for price, balance in ((10, 10), (20, 300), (10, 300)):
            self.assertTrue(evaluate_claim(remaining=1, price=price, balance=balance).allowed)

    def test_no_remaining_claims_blocks_even_valid_offer(self):
        self.assertFalse(evaluate_claim(remaining=0, price=10, balance=300).allowed)

    def test_cost_must_be_exactly_10_or_20(self):
        for price in (0, 5, 15, 30, 10.0, "10", True, None):
            self.assertFalse(evaluate_claim(remaining=1, price=price, balance=300).allowed)

    def test_missing_invalid_or_insufficient_balance_is_rejected(self):
        for balance in (None, -1, 301, 9, "300", True):
            self.assertFalse(evaluate_claim(remaining=1, price=10, balance=balance).allowed)
        self.assertFalse(evaluate_claim(remaining=1, price=20, balance=19).allowed)


class TestStreetClaimBudget(unittest.TestCase):
    def setUp(self):
        self.ledger = FakeLedger()
        self.claim = StreetClaim("task", 2, ledger=self.ledger)

    def test_limit_and_initial_state(self):
        self.assertEqual((self.claim.limit, self.claim.remaining, self.claim.confirmed), (2, 2, 0))
        self.assertIsNone(self.claim.pending)
        self.assertIs(StreetClaim("t", 2, ledger=self.ledger).budget.stop, HuntExit)

    def test_preflight_blocks_pending_record_before_any_claim(self):
        self.ledger.blocked_flag = True
        with self.assertRaises(HuntExit):
            self.claim.preflight()
        zero = StreetClaim("t", 0, ledger=self.ledger)
        zero.preflight()  # remaining is zero: nothing to preflight

    def test_dispatch_persists_and_marks_before_clicking(self):
        order = []
        original = self.ledger.mark_dispatched
        def mark(rid, now=None):
            order.append("mark")
            return original(rid, now=now)
        self.ledger.mark_dispatched = mark
        self.claim.dispatch(lambda: order.append("click"))
        self.assertEqual(order, ["mark", "click"])
        self.assertEqual(self.claim.remaining, 1)
        self.assertEqual(self.claim.pending, "r1")
        self.assertEqual(self.ledger.records["r1"], "dispatched")

    def test_begin_failure_never_clicks_and_keeps_count(self):
        self.ledger.fail_begin = PendingChargeError("disk full")
        clicked = []
        with self.assertRaises(HuntExit):
            self.claim.dispatch(lambda: clicked.append(1))
        self.assertEqual(clicked, [])
        self.assertEqual(self.claim.remaining, 2)
        self.assertIsNone(self.claim.pending)

    def test_mark_not_saved_or_raising_never_clicks_and_withdraws(self):
        self.ledger.mark_result = False
        with self.assertRaises(HuntExit):
            self.claim.dispatch(lambda: None)
        self.assertEqual(self.ledger.records["r1"], "prepared")
        self.assertEqual((self.claim.remaining, self.claim.pending), (2, None))
        self.ledger.mark_error = PendingChargeError("disk")
        with self.assertRaises(HuntExit):
            self.claim.dispatch(lambda: None)
        self.assertNotIn("r2", self.ledger.records)
        self.assertEqual((self.claim.remaining, self.claim.pending), (2, None))

    def test_click_error_leaves_pending_record_and_counts_the_attempt(self):
        def explode():
            raise RuntimeError("click failed")
        with self.assertRaises(RuntimeError):
            self.claim.dispatch(explode)
        self.assertEqual(self.claim.pending, "r1")
        self.assertEqual(self.claim.remaining, 1)
        self.assertEqual(self.ledger.records["r1"], "dispatched")
        self.assertEqual(self.claim.with_pending("结果不明。"), "结果不明。请核对待核记录 r1")

    def test_second_dispatch_while_pending_is_refused_before_ledger(self):
        self.claim.dispatch(lambda: None)
        with self.assertRaises(HuntExit):
            self.claim.dispatch(lambda: None)
        self.assertEqual(self.claim.remaining, 1)

    def test_received_settles_and_counts_confirmed_only_on_success(self):
        self.claim.dispatch(lambda: None)
        self.claim.received()
        self.assertEqual((self.claim.confirmed, self.claim.pending, self.claim.remaining), (1, None, 1))
        self.ledger.settle_result = False
        self.claim.dispatch(lambda: None)
        with self.assertRaises(HuntExit):
            self.claim.received()
        self.assertEqual(self.claim.confirmed, 1)
        self.assertEqual(self.claim.pending, "r2")
        with self.assertRaises(HuntExit):
            self.claim.check_complete()

    def test_exhausted_budget_refuses_dispatch(self):
        c = StreetClaim("t", 1, ledger=self.ledger)
        c.dispatch(lambda: None)
        c.received()
        with self.assertRaises(HuntExit):
            c.dispatch(lambda: None)
        self.assertEqual(c.remaining, 0)
        self.assertEqual(len([e for e in self.ledger.events if e[0] == "begin"]), 1)

    def test_can_claim_delegates_remaining_from_budget(self):
        c = StreetClaim("t", 2, ledger=self.ledger)
        self.assertTrue(c.can_claim(10, 10).allowed)
        c.dispatch(lambda: None)
        self.assertTrue(c.can_claim(10, 10).allowed)  # one attempt remains after dispatch
        c.received()
        c.dispatch(lambda: None)
        c.received()
        self.assertFalse(c.can_claim(10, 10).allowed)

    def test_kind_group_are_street_hunt_scoped(self):
        self.assertEqual(LEDGER_GROUP, "street_hunt")
        self.assertEqual(LEDGER_KIND, "street_hunt_reward")


if __name__ == "__main__":
    unittest.main()
