"""Offline orchestration tests for BountyRunner (no game or real input)."""
from __future__ import annotations

import unittest

from src.bounty.approach import ApproachResult
from src.bounty.combat import CombatRunResult
from src.bounty.model import (
    BoardSlot,
    BountyObservation,
    OcrWord,
    Page,
    ResultKind,
    TargetPanel,
)
from src.bounty.navigation import NavigationError
from src.bounty.observation import ObservationOutcome
from src.bounty.runner import BountyRunner, BountyRunResult
from src.bounty.rules import BountyPlan


def word(text, x=900, y=950):
    return OcrWord(text, x, y, 120, 34)


def empty_case():
    return BountyObservation(page=Page.CASE, words=(word("前往万事公契栏"),))


def held_case():
    return BountyObservation(
        page=Page.CASE,
        target_name="放贷者哈曼特",
        leads=(),
        words=(word("追踪进度", 44, 140), word("查看悬赏", 1716, 961)),
    )


def success_result():
    return BountyObservation(
        page=Page.RESULT,
        result=ResultKind.SUCCESS,
        words=(
            word("挑战成功", 500, 300),
            word("悬赏目标已达成", 500, 400),
            word("前往", 960, 988),
        ),
    )


def failure_result():
    return BountyObservation(
        page=Page.RESULT,
        result=ResultKind.FAILURE,
        words=(word("复苏", 960, 988),),
    )


class FakeSession:
    def __init__(self, config=None):
        self.task = type("Task", (), {"config": config or {}})()


class FakeNavigator:
    def __init__(self, *, waits=(), panels=(), observations=(), pick=(0, "放贷者哈曼特", None),
                 now=10.0, travel_page=Page.WORLD, travel_error=None):
        self.session = FakeSession()
        self.waits = list(waits)
        self.panels = list(panels)
        self.observations = list(observations)
        self.pick = pick
        self.travel_page = travel_page
        self.travel_error = travel_error
        self._now = now
        self.calls = []
        self.said = []

    def now(self):
        return self._now

    def say(self, text):
        self.said.append(text)

    def leave(self):
        self.calls.append(("leave",))
        return Page.WORLD

    def open_case(self):
        self.calls.append(("open_case",))
        return Page.CASE

    def pick_slot(self, plan, *, on_wait=None, say=None):
        self.calls.append(("pick_slot", plan.max_bounties))
        return self.pick

    def click(self, x, y, *, delay=0.16):
        self.calls.append(("click", round(float(x)), round(float(y))))

    def press(self, key, *, down_time=None, after_sleep=0.16):
        self.calls.append(("press", key, down_time, after_sleep))

    def observe(self):
        if self.observations:
            return self.observations.pop(0)
        return BountyObservation(page=Page.CASE)

    def wait(self, check, seconds, missing=None):
        if not self.waits:
            raise AssertionError(f"no scripted wait for {missing}")
        obs = self.waits.pop(0)
        result = check(obs)
        if result is None:
            raise AssertionError(f"scripted observation failed predicate {missing}: {obs}")
        # Match the real navigator: wait() returns the truthy value produced by
        # the predicate, which is not always the observation itself.
        return result

    def travel(self, name, still):
        self.calls.append(("travel", name))
        if self.travel_error is not None:
            raise NavigationError(self.travel_error)
        return BountyObservation(page=self.travel_page)

    def close_poster(self):
        self.calls.append(("close_poster",))
        return BountyObservation(page=Page.BOARD)

    def act(self, action, still, check, missing=None, **kwargs):
        action()
        return self.wait(check, kwargs.get("seconds", 12.0), missing)

    def open_board(self):
        self.calls.append(("open_board",))
        return BountyObservation(page=Page.BOARD)

    def choose(self):
        self.calls.append(("choose",))
        if not self.panels:
            raise AssertionError("no panel scripted")
        return self.panels.pop(0)


class FakeApproach:
    def __init__(self, arrived=True, reason="到达提示已出现"):
        self.arrived = arrived
        self.reason = reason
        self.panels = []

    def approach(self, panel):
        self.panels.append(panel)
        return ApproachResult(self.arrived, self.reason, 4)


class FakeCombat:
    def __init__(self, ended=True, reason="战斗画面已消失"):
        self.ended = ended
        self.reason = reason
        self.kwargs = None

    def run(self, **kwargs):
        self.kwargs = kwargs
        return CombatRunResult(self.ended, self.reason, True, 10)


class FakeDialogueDriver:
    def __init__(self, *, talk=ObservationOutcome.DONE, observed=ObservationOutcome.DONE,
                 talk_reason="对话完成", observe_reason="线索完成"):
        self.talk = talk
        self.observed = observed
        self.talk_reason = talk_reason
        self.observe_reason = observe_reason
        self.talk_seconds = None
        self.observe_kwargs = None

    def run_dialogue(self, *, max_seconds=120.0):
        self.talk_seconds = max_seconds
        return type("Result", (), {"outcome": self.talk, "reason": self.talk_reason})()

    def run_observation(self, **kwargs):
        self.observe_kwargs = kwargs
        return type("Result", (), {"outcome": self.observed, "reason": self.observe_reason})()


class RunnerSuccessTests(unittest.TestCase):
    def test_direct_fight_completes_one_bounty_and_honours_limit(self):
        panel = TargetPanel("放贷者哈曼特", ready=True, locked=False, fight=True)
        nav = FakeNavigator(
            waits=[
                empty_case(),
                BountyObservation(page=Page.BOARD, words=(word("接取悬赏令", 1095, 712),)),
                held_case(),
                held_case(),
                BountyObservation(page=Page.COMBAT),
                success_result(),
                BountyObservation(page=Page.CASE),
            ],
            panels=[panel],
            observations=[held_case()],
        )
        approach = FakeApproach()
        combat = FakeCombat()
        runner = BountyRunner(
            nav,
            plan=BountyPlan(max_bounties=1),
            approach_factory=lambda: approach,
            combat_session_factory=lambda: combat,
        )
        result = runner.run()
        self.assertIsInstance(result, BountyRunResult)
        self.assertEqual(result.completed, ("放贷者哈曼特",))
        self.assertEqual(result.caught_current, True)
        self.assertIn("1", result.reason)
        self.assertEqual(approach.panels, [panel])
        self.assertIsNotNone(combat.kwargs)
        self.assertEqual(combat.kwargs["lost_after"], 8.0)
        self.assertGreater(combat.kwargs["deadline"], nav.now())
        self.assertIn(("travel", "track"), nav.calls)
        self.assertIn(("click", 1020, 1005), nav.calls)  # result button word center
        self.assertIn(("click", 537, 500), nav.calls)
        self.assertIn(("click", 1155, 729), nav.calls)  # accept button word center
        self.assertIn(("leave",), nav.calls)

    def test_case_state_reads_held_and_empty_without_rechecking_a_string(self):
        nav = FakeNavigator(waits=[held_case(), empty_case()])
        runner = BountyRunner(nav, plan=BountyPlan(max_bounties=0))

        self.assertEqual(runner._case_state(), "held")
        self.assertEqual(runner._case_state(), "empty")

    def test_empty_board_at_limit_ends_without_picking_or_refighting(self):
        nav = FakeNavigator(waits=[empty_case()], pick=None)
        runner = BountyRunner(nav, plan=BountyPlan(max_bounties=0))
        result = runner.run()
        self.assertEqual(result.completed, ())
        self.assertIn("没有可接", result.reason)
        self.assertEqual(
            nav.calls,
            [
                ("leave",),
                ("open_case",),
                ("travel", "board"),
                ("open_board",),
                ("pick_slot", 0),
                ("leave",),
            ],
        )

    def test_configured_combat_timeout_is_clamped(self):
        nav = FakeNavigator(waits=[empty_case()], pick=None)
        nav.session = FakeSession({"Combat Timeout (seconds)": 5})
        runner = BountyRunner(nav, plan=BountyPlan(max_bounties=0))
        self.assertEqual(runner._fight_timeout(), 10)
        nav.session = FakeSession({"Combat Timeout (seconds)": 5000})
        self.assertEqual(runner._fight_timeout(), 900)
        nav.session = FakeSession({"Combat Timeout (seconds)": "bad"})
        self.assertEqual(runner._fight_timeout(), 600)


class RunnerClueTests(unittest.TestCase):
    def test_clue_branch_uses_dialogue_then_bounded_observation_and_finish(self):
        panel = TargetPanel("哈曼特三号", ready=True, locked=False, fight=False)
        clue_ready = BountyObservation(page=Page.CLUE, clue_progress="2/3")
        final_obs = BountyObservation(page=Page.CLUE, end_observation=True,
                                     words=(word("结束观察", 1700, 940),))
        nav = FakeNavigator(
            waits=[
                empty_case(),
                BountyObservation(page=Page.BOARD, words=(word("接取悬赏令", 1095, 712),)),
                held_case(),
                held_case(),
                clue_ready,
                success_result(),
                BountyObservation(page=Page.CASE),
            ],
            panels=[panel],
            observations=[
                BountyObservation(page=Page.WORLD, has_talk=True),
                final_obs,
            ],
        )
        driver = FakeDialogueDriver()
        runner = BountyRunner(
            nav,
            plan=BountyPlan(max_bounties=1),
            approach_factory=lambda: FakeApproach(),
            observation_driver_factory=lambda: driver,
        )
        result = runner.run()
        self.assertEqual(result.completed, ("哈曼特三号",))
        self.assertIn(("press", "f", 0.06, 0.3), nav.calls)
        self.assertEqual(driver.talk_seconds, 120.0)
        self.assertEqual(
            driver.observe_kwargs,
            {"max_clicks": 30, "max_view_steps": None, "max_seconds": 180.0, "click_finish": False},
        )
        self.assertIn(("click", 1760, 957), nav.calls)

    def test_dialogue_failure_raises_and_does_not_click_observation(self):
        panel = TargetPanel("哈曼特三号", ready=True, locked=False, fight=False)
        nav = FakeNavigator(
            waits=[empty_case(), BountyObservation(page=Page.BOARD, words=(word("接取悬赏令", 1095, 712),)),
                   held_case(), held_case()],
            panels=[panel],
            observations=[BountyObservation(page=Page.WORLD, has_talk=True)],
        )
        driver = FakeDialogueDriver(talk=ObservationOutcome.TIMEOUT, talk_reason="对话超过 120 秒")
        runner = BountyRunner(
            nav,
            plan=BountyPlan(max_bounties=1),
            approach_factory=lambda: FakeApproach(),
            observation_driver_factory=lambda: driver,
        )
        with self.assertRaisesRegex(NavigationError, "对话没有结束"):
            runner.run()
        self.assertIsNone(driver.observe_kwargs)
        self.assertNotIn(("click", 1020, 1005), nav.calls)

    def test_observation_not_done_does_not_click_finish(self):
        panel = TargetPanel("哈曼特三号", ready=True, locked=False, fight=False)
        nav = FakeNavigator(
            waits=[empty_case(), BountyObservation(page=Page.BOARD, words=(word("接取悬赏令", 1095, 712),)),
                   held_case(), held_case(),
                   BountyObservation(page=Page.CLUE)],
            panels=[panel],
            observations=[BountyObservation(page=Page.WORLD, has_talk=True)],
        )
        driver = FakeDialogueDriver(observed=ObservationOutcome.CLUE_LIMIT,
                                    observe_reason="线索进度已满（3/3），但未确认到结束观察")
        runner = BountyRunner(
            nav,
            plan=BountyPlan(max_bounties=1),
            approach_factory=lambda: FakeApproach(),
            observation_driver_factory=lambda: driver,
        )
        with self.assertRaisesRegex(NavigationError, "线索没找齐"):
            runner.run()
        self.assertNotIn(("click", 1700, 940), nav.calls)


class RunnerBoardArrivalTests(unittest.TestCase):
    """C4: the booth shortcut must not be followed by a blind open_board()."""

    def test_board_arrival_goes_straight_to_picker_without_reopening_board(self):
        nav = FakeNavigator(waits=[empty_case()], pick=None, travel_page=Page.BOARD)
        result = BountyRunner(nav, plan=BountyPlan(max_bounties=0)).run()
        self.assertIn("没有可接", result.reason)
        self.assertEqual(
            nav.calls,
            [
                ("leave",),
                ("open_case",),
                ("travel", "board"),
                ("pick_slot", 0),
                ("leave",),
            ],
        )

    def test_poster_arrival_is_closed_to_board_before_picking(self):
        # The navigator normally normalizes the poster before returning, but
        # the runner also accepts a raw poster arrival defensively.
        nav = FakeNavigator(waits=[empty_case()], pick=None, travel_page=Page.DETAIL)
        BountyRunner(nav, plan=BountyPlan(max_bounties=0)).run()
        self.assertEqual(
            nav.calls,
            [
                ("leave",),
                ("open_case",),
                ("travel", "board"),
                ("close_poster",),
                ("pick_slot", 0),
                ("leave",),
            ],
        )

    def test_unknown_or_failed_travel_does_not_open_board_or_pick(self):
        nav = FakeNavigator(
            waits=[empty_case()],
            pick=None,
            travel_page=Page.UNKNOWN,
            travel_error="传送后没有到达大世界、告示板或悬赏令",
        )
        with self.assertRaisesRegex(NavigationError, "传送后没有到达"):
            BountyRunner(nav, plan=BountyPlan(max_bounties=0)).run()
        self.assertEqual(
            nav.calls,
            [("leave",), ("open_case",), ("travel", "board")],
        )


class RunnerFailureTests(unittest.TestCase):
    def test_failed_fight_clicks_revive_waits_for_world_and_raises(self):
        panel = TargetPanel("哈曼特三号", ready=True, locked=False, fight=True)
        nav = FakeNavigator(
            waits=[
                empty_case(),
                BountyObservation(page=Page.BOARD, words=(word("接取悬赏令", 1095, 712),)),
                held_case(),
                held_case(),
                BountyObservation(page=Page.COMBAT),
                failure_result(),
                BountyObservation(page=Page.WORLD),
            ],
            panels=[panel],
            observations=[held_case()],
        )
        runner = BountyRunner(
            nav,
            plan=BountyPlan(max_bounties=1),
            approach_factory=lambda: FakeApproach(),
            combat_session_factory=lambda: FakeCombat(),
        )
        with self.assertRaisesRegex(NavigationError, "战斗失败"):
            runner.run()
        self.assertIn(("click", 1020, 1005), nav.calls)
        self.assertEqual(nav.waits, [])

    def test_combat_timeout_is_reported_as_navigation_error(self):
        panel = TargetPanel("哈曼特三号", ready=True, locked=False, fight=True)
        nav = FakeNavigator(
            waits=[empty_case(), BountyObservation(page=Page.BOARD, words=(word("接取悬赏令", 1095, 712),)),
                   held_case(), held_case(),
                   BountyObservation(page=Page.COMBAT)],
            panels=[panel],
            observations=[held_case()],
        )

        class TimedOutCombat:
            def run(self, **kwargs):
                raise TimeoutError("限时战斗任务达到总超时")

        runner = BountyRunner(
            nav,
            plan=BountyPlan(max_bounties=1),
            approach_factory=lambda: FakeApproach(),
            combat_session_factory=lambda: TimedOutCombat(),
        )
        with self.assertRaisesRegex(NavigationError, "总超时"):
            runner.run()

    def test_unarrived_after_two_attempts_raises(self):
        panel = TargetPanel("哈曼特三号", ready=True, locked=False, fight=True)
        nav = FakeNavigator(waits=[empty_case()], panels=[panel, panel])
        runner = BountyRunner(
            nav,
            plan=BountyPlan(max_bounties=1),
            approach_factory=lambda: FakeApproach(arrived=False, reason="看不到目标标记"),
        )
        # The first case-state wait is empty, so drive _solve directly with a held script.
        nav.waits = [held_case()]
        with self.assertRaisesRegex(NavigationError, "没走到"):
            runner._solve()
        self.assertEqual([c for c in nav.calls if c[0] == "travel"], [("travel", "track")] * 2)
        self.assertEqual(len([c for c in nav.calls if c[0] == "choose"]), 2)


if __name__ == "__main__":
    unittest.main()


class BountyScopeRunnerTests(unittest.TestCase):
    def test_small_only_scope_is_passed_and_scope_stop_finishes_as_result(self):
        from src.bounty.navigation import BountyScopeStop
        from src.bounty.rules import SCOPE_SMALL_ONLY

        class StopNavigator(FakeNavigator):
            def __init__(self):
                super().__init__(waits=[held_case()])
                self.scopes = []

            def choose(self, scope=None):
                self.scopes.append(scope)
                raise BountyScopeStop("没有识别到悬赏详情节点，已安全结束")

        nav = StopNavigator()
        runner = BountyRunner(
            nav,
            plan=BountyPlan(scope=SCOPE_SMALL_ONLY),
            approach_factory=FakeApproach,
            observation_driver_factory=FakeDialogueDriver,
            combat_session_factory=FakeCombat,
        )
        result = runner.run()
        self.assertIsInstance(result, BountyRunResult)
        self.assertIn("没有识别到悬赏详情节点", result.reason)
        self.assertEqual(nav.scopes, [SCOPE_SMALL_ONLY])
        self.assertEqual(nav.calls[0], ("leave",))
        self.assertEqual(nav.calls[-1], ("leave",))
        self.assertIn("没有识别到悬赏详情节点，已安全结束", nav.said)

    def test_default_all_scope_keeps_no_argument_choose_contract(self):
        panel = TargetPanel("放贷者哈曼特", ready=True, locked=False, fight=True)
        nav = FakeNavigator(
            waits=[
                empty_case(),
                BountyObservation(page=Page.BOARD, words=(word("接取悬赏令", 1095, 712),)),
                held_case(),
                held_case(),
                BountyObservation(page=Page.COMBAT),
                success_result(),
                BountyObservation(page=Page.CASE),
            ],
            panels=[panel],
            observations=[held_case()],
        )
        runner = BountyRunner(
            nav,
            plan=BountyPlan(max_bounties=1),
            approach_factory=FakeApproach,
            combat_session_factory=FakeCombat,
        )
        result = runner.run()
        self.assertEqual(result.completed, ("放贷者哈曼特",))
        self.assertIn(("choose",), nav.calls)
