"""State-machine tests for the real street hunt flow with scripted fake sessions.

The vision/navigator/combat doubles replace only the screen-reading and input
boundaries; the flow itself, the claim ledger (ClaimBudget), settings and
result accounting are the production classes.
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src.pending_charges import PendingChargeError
from src.street_hunt import street_vision as sv
from src.street_hunt.claim import StreetClaim
from src.street_hunt import marker_walk
from src.street_hunt.flow import EXHAUSTED_REASON, StreetHuntFlow
from src.street_hunt.model import HuntExit, HuntResult
from src.street_hunt.settings import parse_hunt_settings
from src.street_hunt.street_ui import SPOTS

WORLD_TOKENS = ("world_plain", "world_marker", "alarmed", "prompt", "battle", "targeted")
RED_RING = sv.Ring(sv.RED, sv.NEAR, 0.0)


class FlowClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class FlowLedger:
    def __init__(self):
        self.blocked = False
        self.records = {}
        self.mark_result = True
        self.settle_result = True
        self.n = 0

    def snapshot(self):
        return SimpleNamespace(blocked=self.blocked, blocked_for=lambda group: self.blocked)

    def begin(self, kind, *, task="", detail=None, group=None):
        self.n += 1
        rid = f"r{self.n}"
        self.records[rid] = "prepared"
        return {"id": rid}

    def mark_dispatched(self, rid, *, now=None):
        if self.mark_result:
            self.records[rid] = "dispatched"
        return self.mark_result

    def settle(self, rid, *, now=None):
        if self.settle_result:
            self.records[rid] = "settled"
        return self.settle_result

    def withdraw(self, rid, *, now=None):
        self.records.pop(rid, None)
        return True


class FlowSession:
    """Scripted screen + input journal.

    ``world_plain`` (sweep) -> ``alarmed`` -> activity_keys -> ``prompt`` ->
    click_mouse(expose) -> ``battle`` -> combat -> ``results`` -> ``world``.
    When a claim offer is shown, clicking the claim/give-up points switches to
    ``claim_clicked`` / ``world``.
    """

    def __init__(self, clock, *, start="world_plain", apperance=True, stop_after=None):
        self.clock = clock
        self.mode = start
        self.events = []
        self.screens = 0
        self.guards = 0
        self.stop_after = stop_after
        self.result_calls = 0
        self.claim_point = (1000, 700)
        self.give_up_point = (1100, 700)

    def now(self):
        return self.clock.now

    def sleep(self, seconds):
        self.clock.now += float(seconds)
        self.events.append(("sleep", round(float(seconds), 3)))

    def check_input(self):
        self.guards += 1
        if self.stop_after is not None and self.guards > self.stop_after:
            raise HuntExit("任务已停止")

    def screen(self):
        self.screens += 1
        mode = self.mode
        if mode == "claim_clicked":
            self.mode = "world"
            return "claim_receipt"
        if mode == "results":
            self.result_calls += 1
            if self.result_calls >= 2:
                self.mode = "world"
                return "world"
            return "results"
        return mode

    def view_turn(self, units, guard, observing=False):
        guard()
        self.events.append(("view_turn", units, observing))
        if self.mode == "world_plain":
            self.mode = "alarmed"

    def activity_keys(self, keys, seconds, guard, release_when=None):
        guard()
        self.events.append(("activity_keys", tuple(keys), seconds))
        if callable(release_when) and self.mode == "world_marker":
            # Simulate the camera/key reader delivering new frames while W is
            # held: walking into range reveals the red wanted ring.
            self.mode = "alarmed"
            self.clock.now += 0.05
            release_when()
            return
        if self.mode == "alarmed":
            self.mode = "prompt"

    def click_mouse(self, key, guard, seconds=0.08):
        guard()
        self.events.append(("click_mouse", key))
        if key == "left" and self.mode == "prompt":
            self.mode = "battle"

    def click(self, x, y):
        self.events.append(("click", x, y))
        if (x, y) == self.claim_point:
            self.mode = "claim_clicked"
        elif (x, y) == self.give_up_point:
            self.mode = "world"

    def mouse_held(self, key, guard):
        session = self
        class _Ctx:
            def __enter__(self_inner):
                guard()
                session.events.append(("held", key))
            def __exit__(self_inner, *exc):
                return False
        return _Ctx()


class FakeVision:
    def __init__(self):
        self.task = None
        self.purse = 50

    def page(self, frame):
        if frame in WORLD_TOKENS:
            return "world"
        return None if frame == "unknown" else frame

    def alarmed(self, frame):
        return frame in ("alarmed", "prompt")

    def ring(self, frame):
        return RED_RING if frame in ("alarmed", "prompt") else None

    def watching(self, frame):
        return None

    def can_expose(self, frame):
        return frame == "prompt"

    def targeted(self, frame):
        return frame == "targeted"

    def fight_visible(self, frame):
        return frame == "battle"

    def marker(self, frame):
        return SimpleNamespace(bearing=0.0, metres=21) if frame == "world_marker" else None

    def reference(self, frame):
        return frame

    def offer(self, frame):
        return (20, (1000, 700)) if frame == "claim" else None

    def give_up(self, frame):
        return (1100, 700) if frame == "claim" else None

    def balance(self, frame, area=None):
        return self.purse if frame in ("claim", "claim_unknown") else None

    def receipt(self, frame, coins):
        return frame == "claim_receipt" and int(coins) == 20000


class FakeNavigator:
    def __init__(self, session, balance=50):
        self.session = session
        self.balance = balance
        self.events = []

    def ensure_balance(self):
        self.events.append("ensure_balance")
        return self.balance

    def open_map(self):
        self.session.check_input()
        self.events.append("open_map")
        return (SPOTS[0], self.balance)

    def select(self, here, goal):
        self.session.check_input()
        self.events.append(("select", str(goal)))

    def depart(self, goal):
        self.session.check_input()
        self.events.append(("depart", str(goal)))

    def home(self):
        self.session.check_input()
        self.events.append("home")


class FakeCombat:
    def __init__(self, session, next_mode="results"):
        self.session = session
        self.next_mode = next_mode
        self.calls = 0

    def fight(self, timeout):
        self.calls += 1
        self.session.events.append(("fight", timeout))
        self.session.mode = self.next_mode
        return True


def make_settings(**overrides):
    base = {
        "Hunts Per Run": 1,
        "Patrol Points": [1],
        "Search Window (seconds)": 1.0,
        "Expose Timeout (seconds)": 3.0,
        "Combat Timeout (seconds)": 10.0,
        "Settlement Timeout (seconds)": 5.0,
        "Street Hunt Poll Interval (seconds)": 0.05,
    }
    base.update(overrides)
    return parse_hunt_settings(base)


class TestStreetHuntFlow(unittest.TestCase):
    def _build(self, *, start="world_plain", settings=None, claim_limit=None, ledger=None,
               balance=50, next_mode="results", stop_after=None, purse=50):
        clock = FlowClock()
        session = FlowSession(clock, start=start, stop_after=stop_after)
        vision = FakeVision()
        vision.purse = purse
        navigator = FakeNavigator(session, balance)
        combat = FakeCombat(session, next_mode)
        if settings is None:
            settings = make_settings(**(
                {"Claim Rewards": True, "Claim Limit": claim_limit}
                if claim_limit is not None else {}
            ))
        claim = StreetClaim("task", claim_limit, ledger=ledger) if claim_limit is not None else None
        flow = StreetHuntFlow(session, vision, navigator, combat, claim, settings,
                              SimpleNamespace(observe="right", expose="left"), clock=clock)
        return flow, session, vision, navigator, combat, claim

    def test_default_hunt_reaches_battle_and_never_claims(self):
        flow, session, vision, nav, combat, _ = self._build()
        result = flow.run()
        self.assertEqual((result.caught, result.claims, result.visited), (1, 0, 1))
        self.assertEqual(combat.calls, 1)
        keys = [e for e in session.events if e[0] in ("click", "click_mouse")]
        self.assertEqual(keys, [("click_mouse", "left")])
        self.assertIn("home", nav.events)
        self.assertNotIn("ensure_balance", nav.events)

    def test_world_patrol_marker_walks_toward_target_before_sweeping(self):
        """A plain-world patrol icon must start movement, not only trigger turns."""
        flow, session, vision, nav, combat, _ = self._build(start="world_marker")

        class MarkerEyes:
            def __init__(self, capture, task, kind=None, clock=None):
                self.capture, self.clock, self.count = capture, clock, 0

            def __call__(self):
                self.count += 1
                picture = self.capture()
                return marker_walk.Sight(
                    self.clock(), self.count, 0.0, 21, picture=picture,
                )

        with patch.object(marker_walk, "Eyes", MarkerEyes):
            result = flow.run()

        self.assertEqual(result.caught, 1)
        held = [event for event in session.events
                if event[0] == "activity_keys" and event[1] == ("w",)]
        self.assertGreaterEqual(len(held), 2, "must walk first, then enter close-range catch")
        first_walk = session.events.index(held[0])
        self.assertFalse(
            any(event[0] == "view_turn" for event in session.events[:first_walk]),
            "the visible marker must be approached before an idle sweep",
        )

    def test_claim_disabled_by_default_declines_offer_and_never_registers(self):
        flow, session, vision, nav, combat, _ = self._build(next_mode="claim")
        result = flow.run()
        self.assertEqual((result.caught, result.claims), (1, 0))
        self.assertIn(("click", 1100, 700), session.events)
        self.assertNotIn(("click", 1000, 700), session.events)

    def test_claim_20_within_balance_dispatch_then_receipt(self):
        ledger = FlowLedger()
        flow, session, vision, nav, combat, claim = self._build(
            next_mode="claim", claim_limit=1, ledger=ledger, balance=50)
        result = flow.run()
        self.assertEqual((result.caught, result.claims), (1, 1))
        self.assertEqual(ledger.n, 1)
        self.assertEqual(claim.confirmed, 1)
        self.assertIsNone(claim.pending)
        self.assertEqual(ledger.records["r1"], "settled")
        self.assertIn(("click", 1000, 700), session.events)
        self.assertNotIn(("click", 1100, 700), session.events)

    def test_claim_missing_receipt_leaves_pending_and_stops(self):
        ledger = FlowLedger()
        flow, session, vision, nav, combat, claim = self._build(
            next_mode="claim", claim_limit=1, ledger=ledger, balance=50)
        # The spent balance is never decremented and the receipt never appears.
        vision.receipt = lambda frame, coins: False
        session.claim_point = (-1, -1)
        with self.assertRaises(HuntExit) as ctx:
            flow.run()
        self.assertIn("待核记录", str(ctx.exception))
        self.assertIn("r1", str(ctx.exception))
        self.assertEqual(claim.pending, "r1")
        self.assertEqual(claim.confirmed, 0)
        self.assertEqual(ledger.records["r1"], "dispatched")

    def test_claim_rejected_when_balance_insufficient_never_clicks_claim(self):
        flow, session, vision, nav, combat, claim = self._build(
            next_mode="claim", claim_limit=1, ledger=FlowLedger(), balance=15, purse=15)
        with self.assertRaises(HuntExit) as ctx:
            flow.run()
        self.assertIn("不足", str(ctx.exception))
        self.assertNotIn(("click", 1000, 700), session.events)
        self.assertEqual(claim.confirmed, 0)

    def test_preflight_pending_ledger_blocks_before_navigation(self):
        ledger = FlowLedger()
        ledger.blocked = True
        flow, session, vision, nav, combat, claim = self._build(
            claim_limit=1, ledger=ledger, balance=50)
        with self.assertRaises(HuntExit):
            flow.run()
        self.assertEqual(session.events, [])
        self.assertEqual(nav.events, [])

    def test_claim_limit_exhausted_stops_before_next_patrol(self):
        ledger = FlowLedger()
        settings = make_settings(**{"Hunts Per Run": 3, "Patrol Points": [1, 2, 3],
                                    "Claim Rewards": True, "Claim Limit": 1})
        flow, session, vision, nav, combat, claim = self._build(
            start="world_plain", settings=settings, claim_limit=1, ledger=ledger, balance=50,
            next_mode="claim")
        # After the confirmed claim the quota is used up: stop before the next patrol.
        result = flow.run()
        self.assertEqual(claim.confirmed, 1)
        self.assertEqual(result.reason, EXHAUSTED_REASON)
        self.assertEqual(result.claims, 1)
        self.assertEqual([e for e in nav.events if isinstance(e, tuple) and e[0] == "select"],
                         [("select", str(SPOTS[0]))])

    def test_hunt_limit_one_visits_only_first_patrol(self):
        settings = make_settings(**{"Hunts Per Run": 1, "Patrol Points": [1, 2, 3]})
        flow, session, vision, nav, combat, _ = self._build(settings=settings)
        result = flow.run()
        self.assertEqual(result.caught, 1)
        selects = [e for e in nav.events if isinstance(e, tuple) and e[0] == "select"]
        self.assertEqual(selects, [("select", str(SPOTS[0]))])
        self.assertIn("已抓够 1 次", result.reason)

    def test_unknown_frames_never_send_any_input(self):
        flow, session, vision, nav, combat, _ = self._build(start="unknown")
        result = flow.run()
        self.assertEqual(result.caught, 0)
        self.assertGreaterEqual(result.skipped, 1)
        kinds = {e[0] for e in session.events}
        self.assertTrue(kinds <= {"sleep"}, kinds)
        self.assertEqual(combat.calls, 0)

    def test_stop_during_search_stops_and_sends_nothing(self):
        flow, session, vision, nav, combat, _ = self._build(start="unknown", stop_after=3)
        with self.assertRaises(HuntExit):
            flow.run()
        kinds = {e[0] for e in session.events}
        self.assertTrue(kinds <= {"sleep"}, kinds)

    def test_settlement_timeout_raises_when_never_returning_to_world(self):
        flow, session, vision, nav, combat, _ = self._build(next_mode="results")
        session.result_calls = 0
        original = session.screen

        def stuck():
            if session.mode == "results":
                session.screens += 1
                return "results"
            return original()
        session.screen = stuck
        with self.assertRaises(HuntExit):
            flow.run()

    def test_navigation_failure_propagates_without_combat(self):
        flow, session, vision, nav, combat, _ = self._build()
        def fail(here, goal):
            raise HuntExit("巡逻点无法打开")
        nav.select = fail
        with self.assertRaises(HuntExit):
            flow.run()
        self.assertEqual(combat.calls, 0)


if __name__ == "__main__":
    unittest.main()
