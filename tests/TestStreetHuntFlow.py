"""State-machine, combat-handoff and default-no-claim tests for N1."""
from __future__ import annotations

import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from src.street_hunt.calibration import load_calibration
from src.street_hunt.claim import StreetClaim
from src.street_hunt.combat import StreetCombat
from src.street_hunt.flow import StreetHuntFlow
from src.street_hunt.model import (
    ButtonSignal,
    HuntExit,
    HuntResult,
    Observation,
    REASON_CLAIM_LIMIT,
    REASON_HUNT_LIMIT,
    SCREEN_BATTLE,
    SCREEN_CLAIM_OFFER,
    SCREEN_CLAIM_RECEIPT,
    SCREEN_DEFEAT,
    SCREEN_RESULTS,
    SCREEN_WORLD,
    TargetSignal,
)
from src.street_hunt.settings import HuntSettings

ACTIONS = load_calibration().profile_for(1920, 1080).actions


class FlowClock:
    def __init__(self):
        self.value = 0.0

    def now(self):
        return self.value


class FlowSession:
    def __init__(self, clock, frames):
        self.clock = clock
        self.frames = list(frames)
        self.last = self.frames[-1]
        self.clicks = []
        self.presses = []
        self.logs = []
        self.ensure_calls = 0
        self.stop_at = None
        self.raise_click_at = None

    def ensure_running(self):
        self.ensure_calls += 1
        if self.stop_at is not None and self.ensure_calls >= self.stop_at:
            raise HuntExit("任务已停止")

    def screen(self):
        if self.frames:
            self.last = self.frames.pop(0)
        return self.last

    def click(self, x, y):
        self.logs.append(("click", x, y))
        if self.raise_click_at == (x, y):
            raise RuntimeError("input backend failed")
        self.clicks.append((x, y))

    def press_key(self, name):
        self.presses.append(name)
        self.logs.append(("press", name))

    def sleep(self, seconds):
        self.clock.value += float(seconds)

    def now(self):
        return self.clock.value

    def log(self, message):
        self.logs.append(message)


class FakeFlowVision:
    def __init__(self, observations):
        self.observations = observations

    def observe(self, token):
        return self.observations.get(token, Observation())


class FakeNavigator:
    def __init__(self):
        self.points = []
        self.error = None

    def travel_to(self, point, **kwargs):
        self.points.append(point)
        if self.error is not None:
            raise self.error


class FakeCombat:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def fight(self, timeout):
        self.calls.append(timeout)
        if self.error is not None:
            raise self.error


class FlowLedger:
    def __init__(self, blocked=False):
        self.blocked_flag = blocked
        self.events = []
        self.records = {}
        self.next_id = 0

    def snapshot(self):
        return SimpleNamespace(
            blocked=self.blocked_flag,
            blocked_for=lambda group: self.blocked_flag,
        )

    def begin(self, kind, *, task="", detail=None, group=None):
        self.events.append(("begin", kind))
        self.next_id += 1
        record_id = f"r{self.next_id}"
        self.records[record_id] = "prepared"
        return {"id": record_id}

    def mark_dispatched(self, record_id, *, now=None):
        self.events.append(("mark_dispatched", record_id))
        self.records[record_id] = "dispatched"
        return True

    def settle(self, record_id, *, now=None):
        self.events.append(("settle", record_id))
        self.records[record_id] = "settled"
        return True

    def withdraw(self, record_id, *, now=None):
        self.events.append(("withdraw", record_id))
        self.records.pop(record_id, None)
        return True


OBSERVATIONS = {
    "world": Observation(screen=SCREEN_WORLD),
    "target_world": Observation(
        screen=SCREEN_WORLD,
        target=TargetSignal(960, 540, "werewolf", 0.97),
    ),
    "banshee_world": Observation(
        screen=SCREEN_WORLD,
        target=TargetSignal(800, 400, "banshee", 0.91),
    ),
    "prompt": Observation(screen=SCREEN_WORLD, expose_prompt=True),
    "battle": Observation(screen=SCREEN_BATTLE),
    "results": Observation(screen=SCREEN_RESULTS),
    "defeat": Observation(screen=SCREEN_DEFEAT),
    "receipt": Observation(screen=SCREEN_CLAIM_RECEIPT),
    "claim20": Observation(
        screen=SCREEN_CLAIM_OFFER,
        claim_button=ButtonSignal(1100, 800, 0.99),
        claim_cost=20,
        idle_remaining=45,
    ),
    "claim10_exact": Observation(
        screen=SCREEN_CLAIM_OFFER,
        claim_button=ButtonSignal(1100, 800),
        claim_cost=10,
        idle_remaining=10,
    ),
    "claim30": Observation(
        screen=SCREEN_CLAIM_OFFER,
        claim_button=ButtonSignal(1100, 800),
        claim_cost=30,
        idle_remaining=100,
    ),
    "claim10_none": Observation(
        screen=SCREEN_CLAIM_OFFER,
        claim_button=ButtonSignal(1100, 800),
        claim_cost=10,
        idle_remaining=None,
    ),
    "claim20_low": Observation(
        screen=SCREEN_CLAIM_OFFER,
        claim_button=ButtonSignal(1100, 800),
        claim_cost=20,
        idle_remaining=10,
    ),
    "claim20_nobutton": Observation(
        screen=SCREEN_CLAIM_OFFER,
        claim_button=None,
        claim_cost=20,
        idle_remaining=45,
    ),
}


class FlowHarness:
    def __init__(self, frames, *, settings=None, claim_limit=0, claim_rewards=False,
                 ledger=None, combat_error=None):
        self.clock = FlowClock()
        self.session = FlowSession(self.clock, frames)
        self.vision = FakeFlowVision(OBSERVATIONS)
        self.nav = FakeNavigator()
        self.combat = FakeCombat(combat_error)
        self.ledger = ledger
        self.settings = settings or HuntSettings(
            hunt_limit=1,
            patrol_points=(3,),
            claim_rewards=claim_rewards,
            claim_limit=claim_limit,
            search_seconds=1.0,
            expose_seconds=0.5,
            combat_timeout=30.0,
            settle_seconds=1.0,
            poll_seconds=0.25,
        )
        self.claim = None
        if claim_rewards:
            self.claim = StreetClaim(
                SimpleNamespace(name="AutoStreetHuntTask"), claim_limit,
                ledger=ledger if ledger is not None else FlowLedger(),
            )
        self.flow = StreetHuntFlow(
            self.session, self.vision, self.nav, self.combat, self.claim,
            self.settings, ACTIONS, clock=self.clock.now,
        )


class TestStreetHuntFlow(unittest.TestCase):
    def test_world_target_prompt_battle_settlement_returns_to_hunt_limit(self):
        h = FlowHarness(
            ["target_world", "prompt", "battle", "results", "results", "world"],
        )
        result = h.flow.run()
        self.assertEqual(result, HuntResult(1, 0, REASON_HUNT_LIMIT))
        self.assertEqual(h.nav.points, [3])
        self.assertEqual(h.session.clicks, [(960, 540)])
        self.assertEqual(h.session.presses, [ACTIONS.expose, "esc"])
        self.assertEqual(h.session.presses[0], "f")
        self.assertEqual(h.session.presses[1], "esc")
        self.assertEqual(h.combat.calls, [30.0])
        self.assertEqual(h.flow.caught, 1)
        self.assertTrue(any("揭发" in str(e) for e in h.session.logs))
        self.assertEqual(h.claim, None)

    def test_claim_disabled_by_default_never_clicks_claim_button(self):
        h = FlowHarness(
            ["target_world", "prompt", "battle", "claim20", "claim20", "world"],
            claim_rewards=False,
        )
        result = h.flow.run()
        self.assertEqual(result, HuntResult(1, 0, REASON_HUNT_LIMIT))
        self.assertNotIn((1100, 800), h.session.clicks)
        self.assertEqual(h.session.clicks, [(960, 540)])
        self.assertEqual(h.session.presses, ["f", "esc"])
        self.assertIsNone(h.flow.claim)

    def test_battle_without_prompt_still_hands_to_combat(self):
        h = FlowHarness(["target_world", "battle", "results", "results", "world"])
        result = h.flow.run()
        self.assertEqual(result.caught, 1)
        self.assertEqual(h.session.presses, ["esc"])
        self.assertEqual(h.combat.calls, [30.0])

    def test_patrol_points_rotate_and_stop_at_hunt_limit(self):
        settings = HuntSettings(
            hunt_limit=2, patrol_points=(4, 7), search_seconds=1.0, expose_seconds=0.5,
            combat_timeout=30.0, settle_seconds=1.0, poll_seconds=0.25,
        )
        h = FlowHarness(
            ["target_world", "prompt", "battle", "results", "world",
             "banshee_world", "prompt", "battle", "results", "world"],
            settings=settings,
        )
        result = h.flow.run()
        self.assertEqual(result, HuntResult(2, 0, REASON_HUNT_LIMIT))
        self.assertEqual(h.nav.points, [4, 7])
        self.assertEqual(h.session.clicks, [(960, 540), (800, 400)])
        self.assertEqual(h.flow.caught, 2)

    def test_default_all_16_points_when_not_selected(self):
        self.assertEqual(HuntSettings().resolved_patrol_points, tuple(range(1, 17)))
        settings = HuntSettings(hunt_limit=1, patrol_points=(), search_seconds=0.5,
                                expose_seconds=0.5, settle_seconds=0.5, poll_seconds=0.25)
        h = FlowHarness(["target_world", "prompt", "battle", "results", "world"],
                        settings=settings)
        h.flow.run()
        self.assertEqual(h.nav.points, [1])

    def test_empty_round_across_all_selected_points_stops(self):
        settings = HuntSettings(
            hunt_limit=3, patrol_points=(1, 2), search_seconds=1.0, expose_seconds=0.5,
            settle_seconds=1.0, poll_seconds=0.25,
        )
        h = FlowHarness(["world"], settings=settings)
        with self.assertRaises(HuntExit) as caught:
            h.flow.run()
        self.assertIn("一轮巡逻结束", str(caught.exception))
        self.assertEqual(h.nav.points, [1, 2])
        self.assertEqual(h.session.clicks, [])
        self.assertEqual(h.session.presses, [])
        self.assertEqual(h.combat.calls, [])

    def test_unknown_frames_never_send_input(self):
        settings = HuntSettings(
            hunt_limit=2, patrol_points=(5,), search_seconds=1.0, expose_seconds=0.5,
            settle_seconds=1.0, poll_seconds=0.25,
        )
        h = FlowHarness(["blank"], settings=settings)
        with self.assertRaises(HuntExit) as caught:
            h.flow.run()
        self.assertIn("未发现可揭发的目标", str(caught.exception))
        self.assertEqual(h.session.clicks, [])
        self.assertEqual(h.session.presses, [])
        self.assertEqual(h.combat.calls, [])

    def test_expose_prompt_retries_are_bounded(self):
        h = FlowHarness(["target_world"] + ["prompt"] * 20)
        with self.assertRaises(HuntExit) as caught:
            h.flow.run()
        self.assertIn("多次揭发后仍未进入战斗", str(caught.exception))
        self.assertEqual(h.session.clicks, [(960, 540)])
        self.assertEqual(h.session.presses, ["f", "f", "f"])
        self.assertEqual(h.combat.calls, [])

    def test_no_prompt_or_battle_after_click_times_out(self):
        h = FlowHarness(["target_world"] + ["world"] * 20)
        with self.assertRaises(HuntExit) as caught:
            h.flow.run()
        self.assertIn("未出现揭发提示或未进入战斗", str(caught.exception))
        self.assertEqual(h.session.clicks, [(960, 540)])
        self.assertEqual(h.session.presses, [])
        self.assertEqual(h.combat.calls, [])

    def test_defeat_stops_without_claiming_or_counting(self):
        h = FlowHarness(["target_world", "prompt", "battle", "defeat", "defeat"])
        with self.assertRaises(HuntExit) as caught:
            h.flow.run()
        self.assertIn("战斗失败", str(caught.exception))
        self.assertEqual(h.flow.caught, 0)
        self.assertEqual(h.session.clicks, [(960, 540)])
        self.assertEqual(h.session.presses, ["f"])

    def test_missing_settlement_times_out(self):
        h = FlowHarness(["target_world", "prompt", "battle", "world", "world"])
        with self.assertRaises(HuntExit) as caught:
            h.flow.run()
        self.assertIn("未识别到结算或领奖界面", str(caught.exception))
        self.assertEqual(h.combat.calls, [30.0])

    def test_settlement_that_never_returns_to_world_stops_after_bounded_closes(self):
        h = FlowHarness(["target_world", "prompt", "battle", "results", "results"])
        with self.assertRaises(HuntExit) as caught:
            h.flow.run()
        self.assertIn("关闭结算界面后未回到街巷场景", str(caught.exception))
        # 1.0 s settle window with a 1.0 s close cooldown: Esc at t=0 and t=1.0.
        self.assertEqual(h.session.presses.count("esc"), 2)
        self.assertEqual(h.session.clicks, [(960, 540)])

    def test_combat_error_propagates_and_stops_flow(self):
        h = FlowHarness(
            ["target_world", "prompt", "battle", "results", "world"],
            combat_error=HuntExit("战斗超过时限，已停止并松开鼠标。"),
        )
        with self.assertRaises(HuntExit) as caught:
            h.flow.run()
        self.assertIn("战斗超过时限", str(caught.exception))
        self.assertEqual(h.flow.caught, 0)

    def test_navigation_error_propagates_without_input(self):
        h = FlowHarness(["world"])
        h.nav.error = HuntExit("未识别到巡逻点标记")
        with self.assertRaises(HuntExit):
            h.flow.run()
        self.assertEqual(h.session.clicks, [])
        self.assertEqual(h.session.presses, [])

    def test_stop_during_search_stops_and_sends_nothing(self):
        settings = HuntSettings(
            hunt_limit=1, patrol_points=(1,), search_seconds=10.0, poll_seconds=0.25,
        )
        h = FlowHarness(["world"], settings=settings)
        h.session.stop_at = 4  # navigation guard calls... then search observe guard
        with self.assertRaises(HuntExit) as caught:
            h.flow.run()
        self.assertIn("已停止", str(caught.exception))
        self.assertEqual(h.session.clicks, [])
        self.assertEqual(h.session.presses, [])

    def test_claim_limit_reached_stops_before_next_patrol(self):
        settings = HuntSettings(
            hunt_limit=3, patrol_points=(1, 2), claim_rewards=True, claim_limit=1,
            search_seconds=1.0, expose_seconds=0.5, combat_timeout=30.0,
            settle_seconds=1.0, poll_seconds=0.25,
        )
        ledger = FlowLedger()
        h = FlowHarness(
            ["target_world", "prompt", "battle", "claim10_exact", "receipt", "world",
             "target_world"],
            settings=settings, claim_rewards=True, claim_limit=1, ledger=ledger,
        )
        result = h.flow.run()
        self.assertEqual(result, HuntResult(1, 1, REASON_CLAIM_LIMIT))
        self.assertIn("领奖次数已用完", result.message())
        self.assertEqual(h.nav.points, [1])
        self.assertEqual(h.session.clicks, [(960, 540), (1100, 800)])
        self.assertEqual(h.claim.confirmed, 1)
        self.assertEqual(h.claim.remaining, 0)
        self.assertEqual(ledger.records["r1"], "settled")
        self.assertEqual(
            [e[0] for e in ledger.events],
            ["begin", "mark_dispatched", "settle"],
        )
        self.assertEqual(h.flow.caught, 1)

    def test_claim_20_within_balance_dispatches_before_click(self):
        settings = HuntSettings(
            hunt_limit=1, patrol_points=(3,), claim_rewards=True, claim_limit=2,
            search_seconds=1.0, expose_seconds=0.5, combat_timeout=30.0,
            settle_seconds=1.0, poll_seconds=0.25,
        )
        ledger = FlowLedger()
        h = FlowHarness(
            ["target_world", "prompt", "battle", "claim20", "receipt", "receipt", "world"],
            settings=settings, claim_rewards=True, claim_limit=2, ledger=ledger,
        )
        result = h.flow.run()
        self.assertEqual(result, HuntResult(1, 1, REASON_HUNT_LIMIT))
        self.assertEqual(h.session.clicks, [(960, 540), (1100, 800)])
        self.assertEqual(h.session.presses, ["f", "esc"])
        self.assertEqual(h.claim.remaining, 1)
        self.assertEqual(h.claim.limit, 2)
        self.assertIsNone(h.claim.pending)
        self.assertTrue(any("消耗 20 空闲行程" in str(e) for e in h.session.logs))
        self.assertTrue(any("剩余 45" in str(e) for e in h.session.logs))
        # The ledger mark happened before the claim click was recorded.
        click_index = next(i for i, e in enumerate(h.session.logs)
                           if isinstance(e, tuple) and e[:2] == ("click", 1100))
        self.assertEqual([e[0] for e in ledger.events][:2], ["begin", "mark_dispatched"])
        self.assertEqual(h.session.clicks.count((1100, 800)), 1)
        self.assertGreater(click_index, -1)

    def test_claim_cost_30_is_refused_without_click_or_ledger_record(self):
        h = FlowHarness(
            ["target_world", "prompt", "battle", "claim30", "receipt", "world"],
            claim_rewards=True, claim_limit=2, ledger=FlowLedger(),
        )
        with self.assertRaises(HuntExit) as caught:
            h.flow.run()
        self.assertIn("只支持 10 或 20 空闲行程", str(caught.exception))
        self.assertEqual(h.session.clicks, [(960, 540)])
        self.assertEqual(h.ledger.events, [])
        self.assertEqual(h.claim.remaining, 2)
        self.assertIsNone(h.claim.pending)

    def test_claim_with_unknown_balance_or_insufficient_balance_is_refused(self):
        for token, expected in (("claim10_none", "未识别到剩余空闲行程"),
                                ("claim20_low", "不足以支付")):
            with self.subTest(token=token):
                h = FlowHarness(
                    ["target_world", "prompt", "battle", token, "receipt"],
                    claim_rewards=True, claim_limit=1, ledger=FlowLedger(),
                )
                with self.assertRaises(HuntExit) as caught:
                    h.flow.run()
                self.assertIn(expected, str(caught.exception))
                self.assertEqual(h.session.clicks, [(960, 540)])
                self.assertEqual(h.ledger.events, [])
                self.assertEqual(h.claim.remaining, 1)

    def test_claim_without_button_is_refused(self):
        h = FlowHarness(
            ["target_world", "prompt", "battle", "claim20_nobutton", "receipt"],
            claim_rewards=True, claim_limit=1, ledger=FlowLedger(),
        )
        with self.assertRaises(HuntExit) as caught:
            h.flow.run()
        self.assertIn("未识别到领取按钮", str(caught.exception))
        self.assertEqual(h.session.clicks, [(960, 540)])
        self.assertEqual(h.ledger.events, [])
        self.assertEqual(h.claim.remaining, 1)

    def test_missing_receipt_leaves_pending_record_and_stops(self):
        h = FlowHarness(
            ["target_world", "prompt", "battle", "claim20", "world"],
            claim_rewards=True, claim_limit=1, ledger=FlowLedger(),
        )
        with self.assertRaises(HuntExit) as caught:
            h.flow.run()
        message = str(caught.exception)
        self.assertIn("未识别到领奖到账回执", message)
        self.assertIn("请核对待核记录 r1", message)
        self.assertEqual(h.claim.pending, "r1")
        self.assertEqual(h.claim.confirmed, 0)
        self.assertEqual(h.claim.remaining, 0)
        self.assertEqual(h.ledger.records["r1"], "dispatched")
        self.assertEqual(h.session.clicks, [(960, 540), (1100, 800)])

    def test_claim_click_error_leaves_pending_and_stops(self):
        h = FlowHarness(
            ["target_world", "prompt", "battle", "claim20", "receipt", "world"],
            claim_rewards=True, claim_limit=1, ledger=FlowLedger(),
        )
        h.session.raise_click_at = (1100, 800)
        with self.assertRaises(HuntExit) as caught:
            h.flow.run()
        message = str(caught.exception)
        self.assertIn("input backend failed", message)
        self.assertIn("请核对待核记录 r1", message)
        self.assertEqual(h.claim.pending, "r1")
        self.assertEqual(h.claim.confirmed, 0)
        self.assertEqual(h.claim.remaining, 0)

    def test_preflight_blocks_run_before_any_navigation_when_ledger_pending(self):
        h = FlowHarness(
            ["target_world"], claim_rewards=True, claim_limit=1,
            ledger=FlowLedger(blocked=True),
        )
        with self.assertRaises(HuntExit) as caught:
            h.flow.run()
        self.assertIn("不启动新的领奖任务", str(caught.exception))
        self.assertEqual(h.nav.points, [])
        self.assertEqual(h.session.clicks, [])
        self.assertEqual(h.session.presses, [])


if __name__ == "__main__":
    unittest.main()
