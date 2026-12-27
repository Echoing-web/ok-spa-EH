"""State-machine tests for the real street hunt flow with scripted fake sessions.

The vision/navigator/combat doubles replace only the screen-reading and input
boundaries; the flow itself, the claim ledger (ClaimBudget), settings and
result accounting are the production classes.
"""
from __future__ import annotations

import math
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src.pending_charges import PendingChargeError
from src.street_hunt import street_vision as sv
from src.street_hunt import turn_rate
from src.street_hunt.claim import StreetClaim
from src.street_hunt import marker_walk
from src.street_hunt import flow as flow_mod
from src.street_hunt.flow import EXHAUSTED_REASON, StreetHuntFlow
from src.street_hunt.model import HuntExit, HuntResult
from src.street_hunt.settings import parse_hunt_settings
from src.street_hunt.street_ui import SPOTS

WORLD_TOKENS = (
    "world_plain", "world_marker", "world_roam", "alarmed", "prompt", "battle", "targeted",
    "offset_ring", "aligned_ring", "close_ring", "observe_offset",
)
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

    ``world_plain`` (roam on foot) -> ``alarmed`` -> activity_keys -> ``prompt`` ->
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
        self.alarm_after_turns = 1
        self.turns = 0
        self.holds = []
        self.calibrations = 0
        self.observing = False
        self.turn_on_observe = False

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
        self._turn(units, guard, observing)

    def steer_turn(self, units, guard):
        self._turn(units, guard, False)

    def calibrate_turn(self, picture, guard):
        guard()
        self.calibrations += 1
        return True

    def _turn(self, units, guard, observing):
        guard()
        self.events.append(("view_turn", units, observing))
        if self.mode == "world_plain":
            self.turns += 1
            if self.turns >= self.alarm_after_turns:
                self.mode = "alarmed"
        elif self.mode == "offset_ring":
            self.mode = "aligned_ring"

    def activity_keys(self, keys, seconds, guard, release_when=None, while_held=None):
        guard()
        keys = tuple(keys)
        self.events.append(("activity_keys", keys, seconds))
        self.events.append(("hold_start", keys))
        held = 0.0
        limit = float(seconds)
        observing_target = self.observing and self.mode in ("close_ring", "observe_offset")
        reveal_at = (
            0.35 if callable(while_held)
            and (self.mode in ("world_marker", "world_roam") or observing_target)
            else None
        )
        while held < limit - 1e-9:
            if reveal_at is not None and held < reveal_at - 1e-9:
                step = 0.01
            else:
                step = 0.02
            dt = min(step, limit - held)
            self.clock.now += dt
            held += dt
            if (reveal_at is not None and held >= reveal_at - 1e-9
                    and self.mode in ("world_marker", "world_roam")):
                # Moving into range reveals the red wanted ring while W is held.
                self.mode = "alarmed"
            if (reveal_at is not None and held >= reveal_at - 1e-9
                    and self.observing and self.mode in ("close_ring", "observe_offset")):
                # Only while the observe button is held does 「揭发」 show up.
                self.mode = "prompt"
            if callable(while_held) and while_held():
                break
            if callable(release_when) and release_when():
                break
        self.holds.append(round(held, 4))
        self.events.append(("hold_end", keys, round(held, 4)))
        if self.mode == "aligned_ring":
            self.mode = "prompt"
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
                if key == "right":
                    session.observing = True
                    if session.turn_on_observe and session.mode == "close_ring":
                        session.mode = "observe_offset"
            def __exit__(self_inner, *exc):
                if key == "right":
                    session.observing = False
                session.events.append(("unheld", key))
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
        return frame in ("alarmed", "prompt", "offset_ring", "aligned_ring",
                         "close_ring", "observe_offset")

    def ring(self, frame):
        if frame == "offset_ring":
            return sv.Ring(sv.RED, sv.NEAR, 20.0)
        if frame == "close_ring":
            return sv.Ring(sv.RED, sv.BESIDE, None)
        if frame == "observe_offset":
            return sv.Ring(sv.RED, sv.NEAR, 15.0)
        return RED_RING if frame in ("alarmed", "prompt", "aligned_ring") else None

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
        "Search Window (seconds)": 5.0,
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

    def test_visible_patrol_marker_is_approached_before_roaming(self):
        """A visible patrol marker must be walked toward before any circle search."""
        flow, session, vision, nav, combat, _ = self._build(start="world_marker")
        calls = []

        def fake_walk(native, see, guard, walker=None, arrived=None):
            calls.append(walker)
            native.activity_keys(("w",), 0.3, guard)
            session.mode = "alarmed"
            sight = marker_walk.Sight(session.now(), 1, 0.0, 8.0, picture="alarmed")
            self.assertTrue(arrived(sight), "a red ring ends the marker approach at once")
            return marker_walk.ARRIVED

        with patch.object(marker_walk, "walk_to", side_effect=fake_walk):
            result = flow.run()

        self.assertEqual(result.caught, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(session.events[0], ("activity_keys", ("w",), 0.3))
        first_walk = session.events.index(("activity_keys", ("w",), 0.3))
        self.assertFalse(
            any(event[0] == "view_turn" for event in session.events[:first_walk]),
            "the visible marker must be approached before any roam steering",
        )

    def test_roam_circle_stays_tight_around_the_patrol_point(self):
        """Each steer step keeps the walking circle inside the patrol area."""
        flow, session, vision, nav, combat, _ = self._build(start="world_plain")
        session.alarm_after_turns = 1000
        result = flow.run()

        self.assertEqual(result.caught, 0)
        steps = [event[1] for event in session.events if event[0] == "view_turn"]
        self.assertGreater(len(steps), 3)
        self.assertTrue(all(units > 0 for units in steps), "the circle turns to the right")
        for units in steps:
            degrees_per_second = units * turn_rate.TURN.value / 0.08
            radius = flow_mod.ROAM_WALK_SPEED / math.radians(degrees_per_second)
            self.assertLessEqual(
                radius, flow_mod.ROAM_CIRCLE_RADIUS * 1.3,
                "each step must keep the circle close to ROAM_CIRCLE_RADIUS",
            )
            self.assertGreater(radius, flow_mod.ROAM_CIRCLE_RADIUS * 0.5)

    def test_no_ring_roams_on_foot_and_releases_w_when_red_ring_appears(self):
        """Teleport arrival must not stand still; W stops early once RED appears."""
        flow, session, vision, nav, combat, _ = self._build(start="world_roam")
        result = flow.run()

        self.assertEqual(result.caught, 1)
        self.assertEqual(session.events[0], ("activity_keys", ("w",), 1.2))
        self.assertGreaterEqual(session.holds[0], 0.35)
        self.assertLessEqual(
            session.holds[0], 0.43,
            "red ring must be noticed within one 0.08s watch interval while W is held",
        )
        self.assertLess(session.holds[0], 1.2, "red ring must interrupt the walking leg")
        start = session.events.index(("hold_start", ("w",)))
        end = next(
            index for index, event in enumerate(session.events)
            if event[0] == "hold_end" and event[1] == ("w",)
        )
        self.assertTrue(
            any(event[0] == "view_turn" for event in session.events[start:end]),
            "camera steering must happen while W is still held",
        )
        self.assertFalse(
            any(event[0] == "view_turn" for event in session.events[end:]),
            "steering must stop together with W when the red ring appears",
        )

    def test_no_ring_keeps_roaming_in_short_legs_instead_of_standing_still(self):
        """Without RED every walking leg steers continuously while W stays down."""
        flow, session, vision, nav, combat, _ = self._build(start="world_plain")
        session.alarm_after_turns = 1000
        result = flow.run()

        self.assertEqual(result.caught, 0)
        self.assertEqual(session.holds[:3], [1.2, 1.5, 1.0])
        hold_spans = []
        start = None
        for index, event in enumerate(session.events):
            if event[0] == "hold_start":
                start = index
            elif event[0] == "hold_end" and start is not None:
                hold_spans.append((start, index))
                start = None
        self.assertGreaterEqual(len(hold_spans), 3)
        turns = [index for index, event in enumerate(session.events)
                 if event[0] == "view_turn"]
        for start, end in hold_spans[:3]:
            self.assertTrue(any(start < index < end for index in turns))
        self.assertTrue(all(
            any(start < index < end for start, end in hold_spans) for index in turns
        ), "all roam steering must happen while W is held")

    def test_red_ring_tip_steers_camera_while_walking_toward_target(self):
        """The chase starts on foot and corrects toward the red pointer with W held."""
        flow, session, vision, nav, combat, _ = self._build(start="offset_ring")
        result = flow.run()

        self.assertEqual(result.caught, 1)
        self.assertEqual(session.calibrations, 1, "camera response must be measured before steering")
        turns = [event for event in session.events if event[0] == "view_turn"]
        expected = 20.0 * 0.75 / turn_rate.TURN.value
        expected = max(-180, min(180, round(expected)))
        self.assertEqual(turns[0], ("view_turn", expected, False))
        turn_index = session.events.index(turns[0])
        start = session.events.index(("hold_start", ("w",)))
        end = next(i for i, event in enumerate(session.events)
                   if event[0] == "hold_end" and event[1] == ("w",))
        self.assertTrue(start < turn_index < end, "steering must happen while W is held")

    def test_close_target_keeps_walking_and_observing_until_expose_prompt(self):
        """Beside the target the chase must not stand still: W and observe stay down until 「揭发」."""
        flow, session, vision, nav, combat, _ = self._build(start="close_ring")
        result = flow.run()

        self.assertEqual(result.caught, 1)
        self.assertEqual(combat.calls, 1)
        right_down = session.events.index(("held", "right"))
        right_up = session.events.index(("unheld", "right"))
        left_click = session.events.index(("click_mouse", "left"))
        self.assertLess(right_down, right_up)
        self.assertLess(right_down, left_click, "「揭发」 is clicked while observe is still held")
        self.assertLess(left_click, right_up)
        observing = session.events[right_down:right_up]
        self.assertTrue(
            any(e[0] == "activity_keys" and e[1] == ("w",) for e in observing),
            "W must stay held while observing a close target",
        )
        self.assertLess(
            session.holds[0], 0.5,
            "the step must end as soon as the prompt appears, not run out its full length",
        )

    def test_observing_steers_camera_at_red_ring_tip_while_walking(self):
        """With observe held, a still-off red ring keeps steering the camera while W is down."""
        flow, session, vision, nav, combat, _ = self._build(start="close_ring")
        session.turn_on_observe = True
        result = flow.run()

        self.assertEqual(result.caught, 1)
        right_down = session.events.index(("held", "right"))
        right_up = session.events.index(("unheld", "right"))
        observing = session.events[right_down:right_up]
        expected = max(-180, min(180, round(15.0 * 0.75 / turn_rate.TURN.value)))
        hold_start = next(i for i, e in enumerate(observing) if e[0] == "hold_start")
        hold_end = next(i for i, e in enumerate(observing) if e[0] == "hold_end")
        turns = [i for i, e in enumerate(observing) if e[0] == "view_turn"]
        self.assertIn(("view_turn", expected, False), observing)
        self.assertTrue(
            any(hold_start < i < hold_end for i in turns),
            "steering must happen while W is held during observe",
        )

    def test_observing_gives_up_and_releases_when_target_ring_disappears(self):
        """A red ring unreadable for several polls while observing ends the chase without clicking."""
        flow, session, vision, nav, combat, _ = self._build(start="close_ring")
        original_ring = vision.ring
        vision.ring = lambda frame: None if session.observing else original_ring(frame)
        result = flow.run()

        self.assertEqual(result.caught, 0)
        self.assertEqual(combat.calls, 0)
        self.assertNotIn(("click_mouse", "left"), session.events)
        right_down = session.events.index(("held", "right"))
        right_up = session.events.index(("unheld", "right"))
        observing = session.events[right_down:right_up]
        self.assertTrue(any(e[0] == "hold_end" and e[1] == ("w",) for e in observing),
                        "W must be released before observe is released")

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
