"""Offline tests for the tracked-quest follow and prologue assist features."""
from __future__ import annotations

import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import cv2
import numpy as np

from src.click_timing import CLICK_AFTER_SLEEP, CLICK_HOLD_SECONDS, CLICK_HOVER_SECONDS
from src.config import config as APP_CONFIG
from src.input_guard import GuardDecision
from src.prologue_assist import PrologueDecision, PrologueTracker
from src.quest_follow import FollowDecision, FollowEngine
from src.quest_session import GuardedInput, QuestInputRefused
from src.quest_vision import (
    Marker,
    Objective,
    PromptHint,
    QUEST_HEIGHT,
    QUEST_WIDTH,
    ScreenText,
    TutorialAction,
    classify_interaction_prompt,
    classify_objective,
    classify_tutorial,
    extract_progress,
    find_objective_marker,
    interaction_matches,
    normalize_quest_frame,
    objective_complete,
    objective_risk_reason,
    page_block_reason,
    parse_distance,
    parse_objective,
)
from src.story_vision import (
    STORY_OPTION_CONFIG_KEY,
    STORY_OPTION_PAUSE,
    STORY_OPTIONS_LABEL,
)
from src.tasks.AutoFollowQuestTask import AutoFollowQuestTask
from src.tasks.AutoPrologueAssistTask import (
    STORY_HANDLING_ADVANCE,
    STORY_HANDLING_MODES,
    STORY_HANDLING_OFF,
    STORY_HANDLING_SKIP,
    AutoPrologueAssistTask,
)


# TaskTestCase in other modules clears the live trigger_tasks list before init_ok;
# capture the declared registration at import time like tests/TestMain.py does.
REGISTERED_TRIGGER_TASKS = list(APP_CONFIG.get("trigger_tasks", []))


def word(text, x=100, y=100, width=80, height=24, confidence=0.96):
    return ScreenText(text, x, y, width, height, confidence)


def objective_ocr(title="主线任务", text="前往旅馆", distance="12米"):
    title_words = [word(title, 120, 170, 160, 24), word(text, 140, 198, 220, 24)]
    distance_words = [word(distance, 80, 216, 50, 18)] if distance else []
    return title_words, distance_words


def empty_frame():
    return np.zeros((QUEST_HEIGHT, QUEST_WIDTH, 3), dtype=np.uint8)


class TestQuestVisionParsing(unittest.TestCase):
    def test_parse_chinese_objective_title_text_and_distance(self):
        title_words, distance_words = objective_ocr(
            "主线任务", "前往旅馆与店长交谈", "12米",
        )
        obj = parse_objective(title_words, distance_words)
        self.assertEqual(obj.title, "主线任务")
        self.assertEqual(obj.text, "前往旅馆与店长交谈")
        self.assertEqual(obj.distance, 12)
        self.assertEqual(obj.name, "主线任务 · 前往旅馆与店长交谈")

    def test_parse_basic_english_objective_preserves_word_spacing(self):
        title_words = [
            word("Main", 100, 170, 40, 20), word("Story", 150, 170, 42, 20),
            word("Talk", 100, 198, 40, 20), word("to", 145, 198, 20, 20),
            word("Elena", 170, 198, 44, 20),
        ]
        obj = parse_objective(title_words, [word("12m", 80, 216, 40, 18)])
        self.assertEqual(obj.title, "Main Story")
        self.assertEqual(obj.text, "Talk to Elena")
        self.assertEqual(obj.distance, 12)

    def test_objective_fallback_region_is_used_for_short_text(self):
        obj = parse_objective(
            [word("主线", 120, 170)], [], [word("去码头", 120, 196, 90)],
        )
        self.assertEqual(obj.title, "主线")
        self.assertEqual(obj.text, "去码头")

    def test_distance_parsing_and_strict_conflicts(self):
        for value, expected in (
            ("已到达", 0), ("已抵达", 0), ("12米", 12), ("12m", 12),
            ("12 M", 12), ("１２米", 12), ("m", None), ("12", None), ("", None),
        ):
            with self.subTest(value=value):
                self.assertEqual(parse_distance(value), expected)
        title_words, distance_words = objective_ocr(distance="12米")
        title_words.append(word("15米", 80, 216, 50, 18))
        self.assertEqual(parse_objective(title_words, distance_words, strict=False).distance, 12)
        self.assertIsNone(parse_objective(title_words, distance_words, strict=True).distance)

    def test_progress_and_completion_detection(self):
        self.assertEqual(extract_progress("击败敌人 1/3"), ((1, 3),))
        self.assertFalse(objective_complete("击败敌人 1/3"))
        self.assertTrue(objective_complete("击败敌人 3/3"))
        self.assertTrue(objective_complete("任务已完成"))
        self.assertFalse(objective_complete("尚未完成"))
        self.assertTrue(objective_complete("Completed"))
        self.assertFalse(objective_complete("not completed"))
        self.assertFalse(objective_complete("前往旅馆"))

    def test_risky_objective_and_prompt_text_are_rejected(self):
        cases = {
            "前往商店购买道具": "payment",
            "消耗50体力": "payment",
            "抽卡十连": "gacha",
            "删除角色并重置账号": "account",
            "同意用户协议": "agreement",
            "放弃当前任务": "destructive",
            "确认传送": "manual",
            "请选择对话分支": "branch",
            "Buy supplies": "payment",
            "Confirm teleport": "manual",
        }
        for text, expected_part in cases.items():
            with self.subTest(text=text):
                reason = objective_risk_reason(text)
                self.assertTrue(reason)
                self.assertIn(expected_part, reason)
        self.assertEqual(objective_risk_reason("前往旅馆与店长交谈"), "")
        self.assertEqual(page_block_reason("新手教程 下一页"), "")

    def test_objective_classification(self):
        self.assertEqual(classify_objective(Objective("主线", "前往旅馆", 12))[0], "walk")
        self.assertEqual(classify_objective(Objective("主线", "与店长对话", 4))[0], "talk")
        self.assertEqual(classify_objective(Objective("主线", "调查码头", 8))[0], "walk")
        self.assertEqual(classify_objective(Objective("主线", "Talk to Elena", 4))[0], "talk")
        self.assertEqual(classify_objective(Objective("主线", "Go to the dock", 8))[0], "walk")
        self.assertEqual(classify_objective(Objective("主线", "击败敌人 1/3", 5))[0], "combat")
        self.assertEqual(classify_objective(Objective("主线", "击败敌人 3/3", 5))[0], "complete")
        self.assertEqual(classify_objective(Objective("主线", "欣赏风景", 5))[0], "unknown")
        self.assertEqual(classify_objective(Objective("主线", "前往商店", 5))[0], "risk")

    def test_interaction_matches_only_the_current_safe_objective(self):
        talk = Objective("主线", "与店长交谈", 4)
        self.assertTrue(interaction_matches(talk, "交谈", 4, 4))
        self.assertTrue(interaction_matches(talk, "对话", 4, 4))
        self.assertTrue(interaction_matches(talk, "店长", 4, 4))
        self.assertTrue(interaction_matches(talk, "店员", 4, 4))
        self.assertFalse(interaction_matches(talk, "店员", 4, 4, require_name=True))
        self.assertFalse(interaction_matches(talk, "交谈", 5, 4))
        self.assertFalse(interaction_matches(talk, "购买", 4, 4))
        self.assertFalse(interaction_matches(talk, "确认", 4, 4))
        self.assertFalse(interaction_matches(Objective("主线", "与店长交谈 1/1", 4), "交谈", 4, 4))
        inspect = Objective("主线", "调查可疑的痕迹", 4)
        self.assertTrue(interaction_matches(inspect, "调查", 4, 4))
        self.assertTrue(interaction_matches(inspect, "查看", 4, 4))
        self.assertFalse(interaction_matches(inspect, "交谈", 4, 4))


class TestQuestVisionMarkerAndPrompts(unittest.TestCase):
    def test_color_fallback_finds_warm_marker_and_ignores_blank_or_hud_corner(self):
        frame = empty_frame()
        cv2.circle(frame, (700, 300), 11, (0, 225, 255), -1)
        marker = find_objective_marker(frame)
        self.assertIsNotNone(marker)
        self.assertEqual(marker.source, "color_fallback")
        self.assertLessEqual(abs(marker.x - 700), 2)
        self.assertLessEqual(abs(marker.y - 300), 2)
        self.assertGreater(marker.confidence, 0.7)
        self.assertIsNone(find_objective_marker(empty_frame()))

        excluded = empty_frame()
        cv2.circle(excluded, (100, 100), 11, (0, 225, 255), -1)
        self.assertIsNone(find_objective_marker(excluded))

    def test_marker_detection_normalizes_other_16_9_frames(self):
        frame = empty_frame()
        cv2.circle(frame, (900, 360), 12, (0, 225, 255), -1)
        big = cv2.resize(frame, (2304, 1296), interpolation=cv2.INTER_NEAREST)
        marker = find_objective_marker(big)
        self.assertIsNotNone(marker)
        self.assertLessEqual(abs(marker.x - 900), 4)
        self.assertLessEqual(abs(marker.y - 360), 4)

    def test_template_marker_takes_priority_when_supplied(self):
        template = np.zeros((24, 24), dtype=np.uint8)
        cv2.circle(template, (12, 12), 8, 255, -1)
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        cv2.circle(frame, (412, 212), 8, (220, 220, 220), -1)
        marker = find_objective_marker(frame, template=template)
        self.assertIsNotNone(marker)
        self.assertEqual(marker.source, "template")
        self.assertLessEqual(abs(marker.x - 412), 2)
        self.assertLessEqual(abs(marker.y - 212), 2)

    def test_prompt_classifier_requires_matching_keycap_and_safe_known_label(self):
        keycap = word("F", 500, 300, 28, 28)
        grapple = classify_interaction_prompt([keycap, word("钩索", 600, 300)], "f")
        self.assertEqual(grapple.kind, "grapple")
        self.assertEqual(grapple.label, "钩索")

        interact = classify_interaction_prompt([keycap, word("交谈", 600, 300)], "f")
        self.assertEqual(interact.kind, "interact")
        english = classify_interaction_prompt(
            [keycap, word("Talk", 600, 300), word("to", 645, 300, 30), word("Elena", 680, 300)],
            "f",
        )
        self.assertEqual(english.kind, "interact")

        wrong_key = classify_interaction_prompt(
            [word("E", 500, 300, 28, 28), word("交谈", 600, 300)], "f",
        )
        self.assertEqual(wrong_key.kind, "")
        self.assertEqual(wrong_key.reason, "no_keycap")

        blocked = classify_interaction_prompt([keycap, word("购买", 600, 300)], "f")
        self.assertEqual(blocked.kind, "blocked")
        unknown = classify_interaction_prompt([keycap, word("未知动作", 600, 300)], "f")
        self.assertEqual(unknown.kind, "unknown")

        duplicate = classify_interaction_prompt(
            [keycap, word("F", 520, 300, 28, 28), word("交谈", 600, 300)], "f",
        )
        self.assertEqual(duplicate.kind, "unknown")
        self.assertEqual(duplicate.reason, "multiple_keycaps")

        custom = classify_interaction_prompt(
            [word("G", 500, 300, 28, 28), word("钩索", 600, 300)], "g",
        )
        self.assertEqual(custom.kind, "grapple")

    def test_tutorial_classifier_requires_context_button_position_and_safety(self):
        context = word("新手教程", 640, 100, 160, 30)
        next_button = word("下一页", 960, 660, 120, 36)
        action = classify_tutorial([context, next_button])
        self.assertIsNotNone(action)
        self.assertEqual(action.kind, "next")
        self.assertEqual(action.label, "下一页")
        self.assertEqual((action.x, action.y), (960, 660))

        finish = classify_tutorial([context, word("完成", 960, 660, 90, 36)])
        self.assertEqual(finish.kind, "finish")
        english = classify_tutorial([word("Tutorial", 640, 100), word("Next", 1100, 300)])
        self.assertEqual(english.kind, "next")

        self.assertIsNone(classify_tutorial([word("下一页", 960, 660)]))
        blocked = classify_tutorial([
            context, word("用户协议", 640, 180), word("下一页", 960, 660),
        ])
        self.assertEqual(blocked.kind, "blocked")
        self.assertEqual(blocked.reason, "agreement_or_consent")
        multiple = classify_tutorial([
            context, word("下一页", 960, 660), word("完成", 1100, 300),
        ])
        self.assertEqual(multiple.kind, "blocked")
        self.assertEqual(multiple.reason, "multiple_tutorial_buttons")
        waiting = classify_tutorial([context])
        self.assertEqual(waiting.kind, "waiting")


class TestFollowEngine(unittest.TestCase):
    def engine(self, **kwargs):
        kwargs.setdefault("required_observations", 2)
        kwargs.setdefault("action_cooldown", 0.0)
        return FollowEngine(**kwargs)

    def test_far_marker_turns_right_then_walks_after_stability(self):
        engine = self.engine()
        objective = Objective("主线", "前往旅馆", 20)
        marker = Marker(900, 300, 0.9)
        first = engine.decide(objective=objective, marker=marker, now=1.0)
        self.assertEqual(first.action, "idle")
        self.assertEqual(first.reason, "stabilizing")
        second = engine.decide(objective=objective, marker=marker, now=1.1)
        self.assertEqual(second.action, "turn_right")
        self.assertGreater(second.turn_step, 0)

        left = self.engine()
        result = None
        for now in (1.0, 1.1):
            result = left.decide(objective=objective, marker=Marker(400, 300, 0.9), now=now)
        self.assertEqual(result.action, "turn_left")

        centered = self.engine()
        for now in (1.0, 1.1):
            result = centered.decide(objective=objective, marker=Marker(640, 300, 0.9), now=now)
        self.assertEqual(result.action, "walk")

    def test_near_distance_uses_near_and_arrival_waits_for_prompt(self):
        engine = self.engine()
        objective = Objective("主线", "前往旅馆", 7)
        result = None
        for now in (1.0, 1.1):
            result = engine.decide(objective=objective, marker=Marker(640, 300, 0.9), now=now)
        self.assertEqual(result.action, "near")

        arrival = self.engine()
        walk_obj = Objective("主线", "调查痕迹", 2)
        result = None
        for now in (1.0, 1.1):
            result = arrival.decide(objective=walk_obj, marker=Marker(640, 300, 0.9), now=now)
        self.assertEqual(result.action, "idle")
        self.assertEqual(result.reason, "waiting_for_interaction_prompt")

    def test_matching_prompt_interacts_and_unmatched_prompt_suppresses_talk_fallback(self):
        engine = self.engine()
        talk = Objective("主线", "与店长交谈", 2)
        marker = Marker(640, 300, 0.9)
        result = None
        for now in (1.0, 1.1):
            result = engine.decide(
                objective=talk, marker=marker, prompt_label="交谈", now=now,
            )
        self.assertEqual(result.action, "interact")
        self.assertEqual(result.label, "交谈")

        fallback = self.engine()
        result = None
        for now in (1.0, 1.1):
            result = fallback.decide(objective=talk, marker=marker, now=now)
        self.assertEqual(result.action, "interact")
        self.assertEqual(result.reason, "talk_arrival")

        unmatched = self.engine()
        result = None
        for now in (1.0, 1.1):
            result = unmatched.decide(
                objective=talk, marker=marker, prompt_label="", prompt_present=True, now=now,
            )
        self.assertEqual(result.action, "idle")
        self.assertEqual(result.reason, "ignoring_unmatched_prompt")

    def test_dangerous_complete_and_combat_objectives_latch_stop(self):
        for text, expected in (
            ("前往商店购买道具", "payment_or_consumption"),
            ("调查旅馆 2/2", "objective_complete"),
            ("击败敌人 1/3", "manual_combat"),
            ("欣赏风景", "unsupported_objective"),
        ):
            with self.subTest(text=text):
                engine = self.engine()
                decision = engine.decide(
                    objective=Objective("主线", text, 10),
                    marker=Marker(640, 300, 0.9), now=1.0,
                )
                self.assertEqual(decision.action, "stop")
                self.assertTrue(engine.halted)
                self.assertEqual(engine.halt_reason, expected)
                again = engine.decide(
                    objective=Objective("主线", "前往旅馆", 10),
                    marker=Marker(640, 300, 0.9), now=2.0,
                )
                self.assertEqual(again.action, "stop")
                engine.reset()
                self.assertFalse(engine.halted)

    def test_walk_can_be_disabled(self):
        engine = self.engine()
        result = None
        for now in (1.0, 1.1):
            result = engine.decide(
                objective=Objective("主线", "前往旅馆", 20),
                marker=Marker(640, 300, 0.9), now=now, allow_walk=False,
            )
        self.assertEqual(result.action, "idle")
        self.assertEqual(result.reason, "walk_disabled")

    def test_missing_marker_and_distance_wait_without_input(self):
        engine = self.engine()
        objective = Objective("主线", "前往旅馆", 20)
        marker = Marker(640, 300, 0.9)
        for now in (1.0, 1.1):
            result = engine.decide(objective=objective, marker=marker, now=now)
        self.assertEqual(result.action, "walk")
        missing = engine.decide(objective=objective, marker=None, now=1.2)
        self.assertEqual(missing.action, "idle")
        self.assertEqual(missing.reason, "waiting_marker_or_distance")
        no_distance = engine.decide(
            objective=Objective("主线", "前往旅馆", None), marker=marker, now=1.3,
        )
        self.assertEqual(no_distance.action, "idle")
        # The marker returning after a gap needs fresh stability again.
        again = engine.decide(objective=objective, marker=marker, now=1.4)
        self.assertEqual(again.reason, "stabilizing")

    def test_action_cooldown_and_no_progress_halt(self):
        engine = self.engine(action_cooldown=1.0)
        objective = Objective("主线", "前往旅馆", 20)
        marker = Marker(640, 300, 0.9)
        result = None
        for now in (1.0, 1.1):
            result = engine.decide(objective=objective, marker=marker, now=now)
        self.assertEqual(result.action, "walk")
        cooling = engine.decide(objective=objective, marker=marker, now=1.5)
        self.assertEqual(cooling.reason, "cooldown")
        waiting = engine.decide(objective=objective, marker=marker, now=2.2)
        self.assertEqual(waiting.action, "walk")

        stuck = self.engine(action_cooldown=0.0, max_stuck=3)
        for index, now in enumerate((1.0, 1.1, 1.2, 1.3, 1.4, 1.5)):
            result = stuck.decide(objective=objective, marker=marker, now=now)
        self.assertEqual(result.action, "stop")
        self.assertEqual(result.reason, "no_progress")

    def test_repeated_turns_without_alignment_halt(self):
        engine = self.engine(max_turns=2)
        objective = Objective("主线", "前往旅馆", 20)
        marker = Marker(900, 300, 0.9)
        results = [
            engine.decide(objective=objective, marker=marker, now=1.0 + index * 0.1)
            for index in range(5)
        ]
        self.assertEqual(results[-1].action, "stop")
        self.assertEqual(results[-1].reason, "cannot_align_marker")


class TestPrologueTracker(unittest.TestCase):
    def hint(self, kind="grapple", label="钩索", key="f"):
        return PromptHint(kind=kind, label=label, keycap=word(key, 500, 300))

    def test_prompt_requires_stability_then_respects_cooldown_and_retry_limit(self):
        tracker = PrologueTracker(action_cooldown=0.8)
        hint = self.hint()
        self.assertEqual(tracker.observe_prompt(hint, 1.0).action, "idle")
        first = tracker.observe_prompt(hint, 1.1)
        self.assertEqual(first.action, "press_grapple")
        self.assertEqual(tracker.observe_prompt(hint, 1.2).action, "cooldown")
        second = tracker.observe_prompt(hint, 2.0)
        self.assertEqual(second.action, "press_grapple")
        third = tracker.observe_prompt(hint, 2.9)
        self.assertEqual(third.action, "press_grapple")
        halted = tracker.observe_prompt(hint, 3.8)
        self.assertEqual(halted.action, "stop")
        self.assertTrue(tracker.halted)
        self.assertEqual(tracker.halt_reason, "prompt_unconfirmed")

    def test_prompt_absence_resets_attempts_and_disabled_or_blocked_is_safe(self):
        tracker = PrologueTracker(action_cooldown=0.8)
        hint = self.hint()
        for now in (1.0, 1.1):
            tracker.observe_prompt(hint, now)
        self.assertEqual(tracker.observe_prompt(None, 1.2).action, "idle")
        self.assertEqual(tracker.observe_prompt(hint, 1.3).action, "idle")
        self.assertEqual(tracker.observe_prompt(hint, 1.4).action, "press_grapple")

        disabled = PrologueTracker()
        self.assertEqual(
            disabled.observe_prompt(hint, 1.0, allowed=False).action, "idle",
        )
        self.assertFalse(disabled.halted)

        blocked = PrologueTracker()
        result = blocked.observe_prompt(self.hint(kind="blocked", label="购买"), 1.0)
        self.assertEqual(result.action, "stop")
        self.assertEqual(blocked.halt_reason, "payment_or_consumption")

    def test_tutorial_click_cooldown_retry_and_change_readback(self):
        tracker = PrologueTracker(action_cooldown=0.8)
        action = TutorialAction("next", "下一页", 960, 660, "下一页:12:8")
        self.assertEqual(tracker.observe_tutorial(action, 1.0).action, "idle")
        clicked = tracker.observe_tutorial(action, 1.1)
        self.assertEqual(clicked.action, "click_tutorial")
        self.assertEqual((clicked.x, clicked.y), (960, 660))
        self.assertEqual(tracker.observe_tutorial(action, 1.2).action, "cooldown")
        self.assertEqual(tracker.observe_tutorial(action, 2.0).action, "click_tutorial")
        self.assertEqual(tracker.observe_tutorial(action, 2.9).action, "click_tutorial")
        self.assertEqual(tracker.observe_tutorial(action, 3.8).action, "stop")
        self.assertEqual(tracker.halt_reason, "tutorial_unconfirmed")

        changed = PrologueTracker(action_cooldown=0.8)
        first = TutorialAction("next", "下一页", 960, 660, "a")
        for now in (1.0, 1.1):
            changed.observe_tutorial(first, now)
        second = TutorialAction("finish", "完成", 960, 660, "b")
        self.assertEqual(changed.observe_tutorial(second, 1.2).action, "idle")
        self.assertEqual(changed.observe_tutorial(second, 1.3).action, "click_tutorial")
        blocked = changed.observe_tutorial(
            TutorialAction("blocked", reason="agreement_or_consent"), 1.4,
        )
        self.assertEqual(blocked.action, "stop")
        self.assertEqual(changed.halt_reason, "agreement_or_consent")


class FakeInputTask:
    def __init__(self):
        self.events = []
        self.allow = True
        self.sleep = self._sleep
        self._foreground = True
        self.executor = SimpleNamespace(
            paused=False,
            interaction=None,
            exit_event=threading.Event(),
        )

    def _sleep(self, seconds):
        self.events.append(("sleep", round(seconds, 4)))

    def _is_foreground(self):
        return self._foreground

    def _uses_background_input(self):
        return False

    def _input_guard_check(self, *, owned_controls=()):
        self.events.append("guard")
        return GuardDecision.allow() if self.allow else GuardDecision.deny(
            "user_busy", "The user is holding Shift.",
        )

    def send_key(self, key, down_time=0.02, after_sleep=0):
        self.events.append(("send_key", key, round(down_time, 4), round(after_sleep, 4)))
        return True

    def move_relative(self, x, y):
        self.events.append(("move", round(x, 4), round(y, 4)))

    def click_relative(self, x, y, **kwargs):
        self.events.append(("click", round(x, 4), round(y, 4), kwargs))


class TestGuardedInput(unittest.TestCase):
    def test_press_and_hold_require_guard_and_split_into_released_chunks(self):
        task = FakeInputTask()
        guard = GuardedInput(task)
        self.assertTrue(guard.press_key("f", down_time=0.06, after_sleep=0.05))
        self.assertIn(("send_key", "f", 0.06, 0.05), task.events)

        task.events.clear()
        self.assertTrue(guard.hold_key("w", 0.25))
        key_calls = [event for event in task.events if event[0] == "send_key"]
        self.assertEqual([round(event[2], 2) for event in key_calls], [0.12, 0.12, 0.01])

        task = FakeInputTask()
        calls = {"n": 0}

        def guard_once(*, owned_controls=()):
            calls["n"] += 1
            task.events.append("guard")
            return GuardDecision.allow() if calls["n"] == 1 else GuardDecision.deny(
                "stopped", "stopped",
            )

        task._input_guard_check = guard_once
        guard = GuardedInput(task)
        self.assertFalse(guard.hold_key("w", 0.25))
        key_calls = [event for event in task.events if event[0] == "send_key"]
        self.assertEqual(len(key_calls), 1)

    def test_press_refused_without_input_when_guard_denies(self):
        task = FakeInputTask()
        task.allow = False
        guard = GuardedInput(task)
        self.assertFalse(guard.press_key("f"))
        self.assertFalse(guard.hold_key("w", 0.2))
        self.assertFalse(any(event[0] == "send_key" for event in task.events))

    def test_click_relative_uses_standard_hover_recheck_hold_settle_order(self):
        task = FakeInputTask()
        guard = GuardedInput(task)
        rechecks = []

        def recheck():
            rechecks.append("recheck")
            task.events.append("recheck")
            return True

        task.events.clear()
        self.assertTrue(guard.click_relative(0.5, 0.5, recheck=recheck))
        events = task.events
        move_index = next(i for i, event in enumerate(events) if event[0] == "move")
        sleep_index = next(
            i for i, event in enumerate(events)
            if event == ("sleep", CLICK_HOVER_SECONDS)
        )
        recheck_index = events.index("recheck")
        click_index = next(i for i, event in enumerate(events) if event[0] == "click")
        self.assertLess(move_index, sleep_index)
        self.assertLess(sleep_index, recheck_index)
        self.assertLess(recheck_index, click_index)
        click_event = events[click_index]
        self.assertEqual(click_event[3]["down_time"], CLICK_HOLD_SECONDS)
        self.assertEqual(click_event[3]["after_sleep"], CLICK_AFTER_SLEEP)
        self.assertEqual(rechecks, ["recheck"])

    def test_background_backend_requires_real_os_foreground_and_turn_guard_raises(self):
        task = FakeInputTask()
        task._uses_background_input = lambda: True
        task.hwnd = SimpleNamespace(is_foreground=lambda: False)
        guard = GuardedInput(task)
        self.assertFalse(guard.foreground())
        self.assertFalse(guard.press_key("f"))

        task = FakeInputTask()
        guard = GuardedInput(task)
        task._input_guard_check = lambda *, owned_controls=(): GuardDecision.deny(
            "stopped", "stopped",
        )
        with self.assertRaises(QuestInputRefused):
            guard.turn("right", 300)


def make_follow_task(executor=None, **overrides):
    task = AutoFollowQuestTask(executor or Mock(), None)
    task.config = dict(task.default_config)
    task.config.update(overrides)
    task._is_foreground = lambda: True
    task._uses_background_input = lambda: False
    task.executor.paused = False
    task.executor.trigger_tasks = []
    for name in ("info_set", "log_info", "log_warning", "log_debug", "ocr"):
        setattr(task, name, Mock())
    task._input = Mock()
    task._input.foreground.return_value = True
    task._input.guard.return_value = GuardDecision.allow()
    task._input.press_key.return_value = True
    task._input.hold_key.return_value = True
    task._input.turn.return_value = None
    task._read_frame = Mock(return_value=empty_frame())
    task._find_marker = Mock(return_value=Marker(640, 300, 0.9))
    task._read_prompt = Mock(return_value=PromptHint())
    task._ocr_call = Mock(return_value=[])
    task._now = Mock(return_value=1.0)
    story = Mock()
    story.run.return_value = False
    story.last_decision_label = "exploration_ui"
    task._story_assist = Mock(return_value=story)
    return task, story


class TestFollowQuestTask(unittest.TestCase):
    def test_registered_default_off_trigger_with_icon_and_config_validation(self):
        self.assertIn(
            ["src.tasks.AutoFollowQuestTask", "AutoFollowQuestTask"],
            REGISTERED_TRIGGER_TASKS,
        )
        task = AutoFollowQuestTask(Mock(), None)
        self.assertIs(task.default_config["_enabled"], False)
        self.assertGreater(task.trigger_interval, 0)
        self.assertIsNone(getattr(task, "trigger_branch", None))
        self.assertEqual(task.name, "Auto Follow Tracked Quest")
        self.assertTrue(task.icon.endswith("quest.svg"))
        self.assertIsNone(task.validate_config("Walk to Objective", False))
        self.assertIsNone(task.validate_config("Skip Story", True))
        self.assertIsNotNone(task.validate_config("Skip Story", 1))
        self.assertIsNone(task.validate_config("Interaction Distance (m)", 4))
        self.assertIsNotNone(task.validate_config("Interaction Distance (m)", 0))
        self.assertIsNotNone(task.validate_config("Interaction Distance (m)", 51))
        self.assertIsNotNone(task.validate_config("Action Cooldown (s)", True))
        self.assertIsNotNone(task.validate_config("Action Cooldown (s)", 11))
        self.assertIsNotNone(task.validate_config("Walk Step (s)", 0.05))
        self.assertIsNone(task.validate_config("unknown", "ignored"))

    def test_story_delegate_is_reused_with_pause_on_options_and_skip_flag(self):
        task = AutoFollowQuestTask(Mock(), None)
        task.config = dict(task.default_config)
        delegate = task._story_assist()
        from src.tasks.AutoSkipStoryTask import AutoSkipStoryTask
        self.assertIsInstance(delegate, AutoSkipStoryTask)
        self.assertIs(delegate, task._story_task)
        self.assertIs(delegate.config[STORY_OPTION_CONFIG_KEY], STORY_OPTION_PAUSE)
        self.assertIs(delegate.config["Skip Story"], False)
        task.config["Skip Story"] = True
        self.assertIs(task._story_assist().config["Skip Story"], True)

    def test_external_auto_skip_story_is_yielded_to_without_creating_delegate(self):
        task, story = make_follow_task()
        other = type("AutoSkipStoryTask", (), {"enabled": True, "name": "Auto Advance Story"})()
        task.executor.trigger_tasks = [other]
        task._read_frame.return_value = empty_frame()
        task._find_marker.return_value = None
        with patch("src.tasks.AutoFollowQuestTask.read_objective",
                   return_value=Objective("", "", None)), \
                patch("src.tasks.AutoFollowQuestTask.record_poll"), \
                patch("src.tasks.AutoFollowQuestTask.record_diagnostic"):
            self.assertFalse(task.run())
        task._story_assist.assert_not_called()

    def test_story_choice_menu_latches_halt(self):
        task, story = make_follow_task()
        story.run.return_value = False
        story.last_decision_label = STORY_OPTIONS_LABEL
        with patch("src.tasks.AutoFollowQuestTask.record_poll"), \
                patch("src.tasks.AutoFollowQuestTask.record_diagnostic"):
            self.assertFalse(task.run())
        self.assertTrue(task._engine.halted)
        self.assertEqual(task._engine.halt_reason, "branch_or_choice")
        task.log_info.assert_called()
        self.assertTrue(task.log_info.call_args.kwargs.get("notify"))

    def test_story_action_yields_brief_recovery_before_following(self):
        task, story = make_follow_task()
        task._now.side_effect = [1.0, 1.2]
        story.run.return_value = True
        story.last_decision_label = "skip"
        with patch("src.tasks.AutoFollowQuestTask.record_poll"), \
                patch("src.tasks.AutoFollowQuestTask.record_diagnostic"):
            self.assertTrue(task.run())
            self.assertFalse(task.run())
        self.assertEqual(story.run.call_count, 1)
        task._input.hold_key.assert_not_called()

    def test_walk_and_turn_actions_call_shared_input_after_stability(self):
        task, _story = make_follow_task()
        task._now.side_effect = [1.0, 1.1]
        objective = Objective("主线", "前往旅馆", 20)
        with patch("src.tasks.AutoFollowQuestTask.read_objective", return_value=objective), \
                patch("src.tasks.AutoFollowQuestTask.record_poll"), \
                patch("src.tasks.AutoFollowQuestTask.record_diagnostic"):
            self.assertFalse(task.run())
            self.assertTrue(task.run())
        task._input.hold_key.assert_called_once_with("w", 0.45)
        task.info_set.assert_called_with("Quest Follow", "walk: 主线 · 前往旅馆")

        task, _story = make_follow_task()
        task._now.side_effect = [1.0, 1.1]
        task._find_marker.return_value = Marker(900, 300, 0.9)
        with patch("src.tasks.AutoFollowQuestTask.read_objective", return_value=objective), \
                patch("src.tasks.AutoFollowQuestTask.record_poll"), \
                patch("src.tasks.AutoFollowQuestTask.record_diagnostic"):
            self.assertFalse(task.run())
            self.assertTrue(task.run())
        task._input.turn.assert_called_once()
        direction, step = task._input.turn.call_args.args
        self.assertEqual(direction, "right")
        self.assertGreater(step, 0)

    def test_interact_uses_matching_prompt_and_dangerous_prompt_halts(self):
        task, _story = make_follow_task()
        task._now.side_effect = [1.0, 1.1]
        task._find_marker.return_value = Marker(640, 300, 0.9)
        task._read_prompt.return_value = PromptHint(kind="interact", label="交谈")
        objective = Objective("主线", "与店长交谈", 2)
        with patch("src.tasks.AutoFollowQuestTask.read_objective", return_value=objective), \
                patch("src.tasks.AutoFollowQuestTask.record_poll"), \
                patch("src.tasks.AutoFollowQuestTask.record_diagnostic"):
            self.assertFalse(task.run())
            self.assertTrue(task.run())
        task._input.press_key.assert_called_once_with("f", down_time=0.06, after_sleep=0.05)

        task, _story = make_follow_task()
        task._read_prompt.return_value = PromptHint(
            kind="blocked", label="购买", reason="payment_or_consumption",
        )
        with patch("src.tasks.AutoFollowQuestTask.read_objective", return_value=objective), \
                patch("src.tasks.AutoFollowQuestTask.record_poll"), \
                patch("src.tasks.AutoFollowQuestTask.record_diagnostic"):
            self.assertFalse(task.run())
        self.assertTrue(task._engine.halted)
        self.assertEqual(task._engine.halt_reason, "payment_or_consumption")
        task._input.press_key.assert_not_called()

    def test_dangerous_or_complete_objective_and_missing_marker_send_no_input(self):
        for objective, expected in (
            (Objective("主线", "前往商店购买道具", 5), "payment_or_consumption"),
            (Objective("主线", "调查旅馆 2/2", 5), "objective_complete"),
        ):
            with self.subTest(expected=expected):
                task, _story = make_follow_task()
                with patch("src.tasks.AutoFollowQuestTask.read_objective", return_value=objective), \
                        patch("src.tasks.AutoFollowQuestTask.record_poll"), \
                        patch("src.tasks.AutoFollowQuestTask.record_diagnostic"):
                    self.assertFalse(task.run())
                self.assertTrue(task._engine.halted)
                self.assertEqual(task._engine.halt_reason, expected)
                task._input.turn.assert_not_called()
                task._input.hold_key.assert_not_called()
                task._input.press_key.assert_not_called()

        task, _story = make_follow_task()
        task._find_marker.return_value = None
        with patch("src.tasks.AutoFollowQuestTask.read_objective",
                   return_value=Objective("主线", "前往旅馆", 20)), \
                patch("src.tasks.AutoFollowQuestTask.record_poll"), \
                patch("src.tasks.AutoFollowQuestTask.record_diagnostic"):
            self.assertFalse(task.run())
        task._input.turn.assert_not_called()
        task._input.hold_key.assert_not_called()

    def test_guard_denial_and_focus_loss_halt_without_input(self):
        task, _story = make_follow_task()
        task._input.guard.return_value = GuardDecision.deny("user_busy", "Shift")
        with patch("src.tasks.AutoFollowQuestTask.record_poll"), \
                patch("src.tasks.AutoFollowQuestTask.record_diagnostic"):
            self.assertFalse(task.run())
        task._input.hold_key.assert_not_called()
        self.assertFalse(task._engine.halted)

        task, _story = make_follow_task()
        task._read_frame.return_value = empty_frame()
        task._find_marker.return_value = None
        with patch("src.tasks.AutoFollowQuestTask.read_objective",
                   return_value=Objective("", "", None)), \
                patch("src.tasks.AutoFollowQuestTask.record_poll"), \
                patch("src.tasks.AutoFollowQuestTask.record_diagnostic"):
            self.assertFalse(task.run())
        self.assertTrue(task._had_foreground)
        task._input.foreground.return_value = False
        self.assertFalse(task.run())
        self.assertTrue(task._engine.halted)
        self.assertEqual(task._engine.halt_reason, "focus_lost")
        task._input.release_all.assert_any_call("not_foreground")


def make_prologue_task(**overrides):
    task = AutoPrologueAssistTask(Mock(), None)
    task.config = dict(task.default_config)
    task.config.update({
        "Story Handling": STORY_HANDLING_OFF,
        "Turn Tutorial Pages": False,
        "Interact Prompts": False,
        "Auto Grapple": False,
        "Combat Assist": False,
    })
    task.config.update(overrides)
    task._is_foreground = lambda: True
    task._uses_background_input = lambda: False
    task.executor.paused = False
    task.executor.trigger_tasks = []
    for name in (
        "info_set", "log_info", "log_warning", "log_debug", "ocr",
        "move_relative", "click_relative", "send_key", "sleep",
    ):
        setattr(task, name, Mock())
    task._input = Mock()
    task._input.foreground.return_value = True
    task._input.guard.return_value = GuardDecision.allow()
    task._input.press_key.return_value = True
    task._input.click_relative.return_value = True
    task._read_frame = Mock(return_value=empty_frame())
    task._ocr_call = Mock(return_value=[])
    task._now = Mock(return_value=1.0)
    task._is_exploration = Mock(return_value=True)
    task._combat_hud_present = Mock(return_value=False)
    story = Mock()
    story.run.return_value = False
    story.last_decision_label = "exploration_ui"
    task._story_assist = Mock(return_value=story)
    combat = Mock()
    combat.run.return_value = False
    task._combat_assist = Mock(return_value=combat)
    task._dispose_combat_assist = Mock()
    return task, story, combat


class TestPrologueAssistTask(unittest.TestCase):
    def test_registered_default_off_trigger_with_icon_and_config_validation(self):
        self.assertIn(
            ["src.tasks.AutoPrologueAssistTask", "AutoPrologueAssistTask"],
            REGISTERED_TRIGGER_TASKS,
        )
        task = AutoPrologueAssistTask(Mock(), None)
        self.assertEqual(task.default_config["_enabled"], False)
        self.assertEqual(task.default_config["Story Handling"], STORY_HANDLING_OFF)
        self.assertIn(task.default_config["Story Handling"], STORY_HANDLING_MODES)
        self.assertIs(task.default_config["Auto Grapple"], False)
        self.assertGreater(task.trigger_interval, 0)
        self.assertEqual(task.name, "Auto Prologue Assist")
        self.assertTrue(task.icon.endswith("prologue.svg"))
        self.assertEqual(
            tuple(task.config_type["Story Handling"]["options"]),
            STORY_HANDLING_MODES,
        )
        self.assertIsNone(task.validate_config("Story Handling", STORY_HANDLING_SKIP))
        self.assertIsNotNone(task.validate_config("Story Handling", "Unknown"))
        self.assertIsNone(task.validate_config("Auto Grapple", True))
        self.assertIsNotNone(task.validate_config("Auto Grapple", 1))
        self.assertIsNone(task.validate_config("Action Cooldown (s)", 1.5))
        self.assertIsNotNone(task.validate_config("Action Cooldown (s)", -1))

    def test_story_delegate_config_for_advance_and_skip_modes(self):
        task = AutoPrologueAssistTask(Mock(), None)
        task.config = dict(task.default_config)
        delegate = task._story_assist(STORY_HANDLING_ADVANCE)
        self.assertIs(delegate.config["Skip Story"], False)
        self.assertIs(delegate.config[STORY_OPTION_CONFIG_KEY], STORY_OPTION_PAUSE)
        delegate = task._story_assist(STORY_HANDLING_SKIP)
        self.assertIs(delegate.config["Skip Story"], True)

    def test_story_branch_halts_and_story_action_yields(self):
        task, story, _combat = make_prologue_task(
            **{"Story Handling": STORY_HANDLING_SKIP},
        )
        story.run.return_value = False
        story.last_decision_label = STORY_OPTIONS_LABEL
        with patch("src.tasks.AutoPrologueAssistTask.record_poll"), \
                patch("src.tasks.AutoPrologueAssistTask.record_diagnostic"):
            self.assertFalse(task.run())
        self.assertTrue(task._tracker.halted)
        self.assertEqual(task._tracker.halt_reason, "branch_or_choice")

        task, story, _combat = make_prologue_task(
            **{"Story Handling": STORY_HANDLING_ADVANCE},
        )
        task._now.side_effect = [2.0, 2.2]
        story.run.return_value = True
        story.last_decision_label = "next"
        with patch("src.tasks.AutoPrologueAssistTask.record_poll"), \
                patch("src.tasks.AutoPrologueAssistTask.record_diagnostic"):
            self.assertTrue(task.run())
            self.assertFalse(task.run())
        self.assertEqual(story.run.call_count, 1)

    def test_story_mode_off_and_external_story_task_skip_delegate(self):
        task, story, _combat = make_prologue_task()
        with patch("src.tasks.AutoPrologueAssistTask.record_poll"), \
                patch("src.tasks.AutoPrologueAssistTask.record_diagnostic"):
            task.run()
        task._story_assist.assert_not_called()

        task, story, _combat = make_prologue_task(
            **{"Story Handling": STORY_HANDLING_SKIP},
        )
        other = type("AutoSkipStoryTask", (), {"enabled": True, "name": "Auto Advance Story"})()
        task.executor.trigger_tasks = [other]
        with patch("src.tasks.AutoPrologueAssistTask.record_poll"), \
                patch("src.tasks.AutoPrologueAssistTask.record_diagnostic"):
            task.run()
        task._story_assist.assert_not_called()

    def test_tutorial_page_clicks_with_stability_and_coordinate_ratio(self):
        task, _story, _combat = make_prologue_task(
            **{"Turn Tutorial Pages": True},
        )
        task._now.side_effect = [1.0, 1.1]
        words = [
            ScreenText("新手教程", 640, 100, 160, 30, 0.99),
            ScreenText("下一页", 960, 660, 120, 36, 0.99),
        ]
        with patch("src.tasks.AutoPrologueAssistTask.read_ocr_region", return_value=words), \
                patch("src.tasks.AutoPrologueAssistTask.record_poll"), \
                patch("src.tasks.AutoPrologueAssistTask.record_diagnostic"):
            self.assertFalse(task.run())
            self.assertTrue(task.run())
        task._input.click_relative.assert_called_once()
        args, kwargs = task._input.click_relative.call_args
        self.assertAlmostEqual(args[0], 960 / QUEST_WIDTH)
        self.assertAlmostEqual(args[1], 660 / QUEST_HEIGHT)
        self.assertTrue(callable(kwargs["recheck"]))

    def test_tutorial_retry_limit_halts_from_task(self):
        task, _story, _combat = make_prologue_task(
            **{"Turn Tutorial Pages": True, "Action Cooldown (s)": 0.0},
        )
        task._now.side_effect = [1.0, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6]
        words = [
            ScreenText("新手教程", 640, 100, 160, 30, 0.99),
            ScreenText("下一页", 960, 660, 120, 36, 0.99),
        ]
        with patch("src.tasks.AutoPrologueAssistTask.read_ocr_region", return_value=words), \
                patch("src.tasks.AutoPrologueAssistTask.record_poll"), \
                patch("src.tasks.AutoPrologueAssistTask.record_diagnostic"):
            for _ in range(6):
                task.run()
        self.assertTrue(task._tracker.halted)
        self.assertEqual(task._tracker.halt_reason, "tutorial_unconfirmed")
        self.assertEqual(task._input.click_relative.call_count, 3)

    def test_combat_assist_reuses_internal_delegate_and_yields_to_external_auto_battle(self):
        task, _story, combat = make_prologue_task(**{"Combat Assist": True})
        combat.run.return_value = True
        with patch("src.tasks.AutoPrologueAssistTask.record_poll"), \
                patch("src.tasks.AutoPrologueAssistTask.record_diagnostic"):
            task.config["Turn Tutorial Pages"] = False
            # Avoid the tutorial OCR path in this combat-only case.
            self.assertTrue(task.run())
        task._combat_assist.assert_called_once_with()
        task.info_set.assert_called_with("Prologue Assist", "Combat")

        task, _story, combat = make_prologue_task(**{"Combat Assist": True})
        other = type("AutoBattleTask", (), {"enabled": True, "name": "Auto Battle"})()
        task.executor.trigger_tasks = [other]
        task._combat_hud_present.return_value = True
        with patch("src.tasks.AutoPrologueAssistTask.record_poll"), \
                patch("src.tasks.AutoPrologueAssistTask.record_diagnostic"):
            self.assertFalse(task.run())
        task._combat_assist.assert_not_called()

    def test_internal_combat_delegate_reuses_auto_battle_public_lifecycle(self):
        task = AutoPrologueAssistTask(Mock(), None)
        task.config = dict(task.default_config)
        fake = Mock()
        fake.default_config = {"_enabled": True}
        with patch("src.tasks.AutoPrologueAssistTask.AutoBattleTask", return_value=fake) as cls:
            delegate = task._combat_assist()
        cls.assert_called_once_with(task.executor, None)
        self.assertIs(delegate, fake)
        fake.on_create.assert_called_once_with()
        self.assertIs(fake.config["_enabled"], True)

    def test_prompt_interact_and_grapple_require_world_hud_and_feature_switch(self):
        task, _story, _combat = make_prologue_task(**{"Interact Prompts": True})
        task._now.side_effect = [1.0, 1.1]
        words = [
            ScreenText("F", 500, 300, 28, 28, 0.99),
            ScreenText("交谈", 600, 300, 80, 28, 0.99),
        ]
        with patch("src.tasks.AutoPrologueAssistTask.read_ocr_region", return_value=words), \
                patch("src.tasks.AutoPrologueAssistTask.record_poll"), \
                patch("src.tasks.AutoPrologueAssistTask.record_diagnostic"):
            self.assertFalse(task.run())
            self.assertTrue(task.run())
        task._input.press_key.assert_called_once_with("f", down_time=0.06, after_sleep=0.05)

        task, _story, _combat = make_prologue_task(**{"Auto Grapple": False})
        task._now.side_effect = [1.0, 1.1]
        grapple_words = [
            ScreenText("F", 500, 300, 28, 28, 0.99),
            ScreenText("钩索", 600, 300, 80, 28, 0.99),
        ]
        with patch("src.tasks.AutoPrologueAssistTask.read_ocr_region", return_value=grapple_words), \
                patch("src.tasks.AutoPrologueAssistTask.record_poll"), \
                patch("src.tasks.AutoPrologueAssistTask.record_diagnostic"):
            self.assertFalse(task.run())
            self.assertFalse(task.run())
        task._input.press_key.assert_not_called()

        task, _story, _combat = make_prologue_task(**{"Auto Grapple": True})
        task._now.side_effect = [1.0, 1.1]
        with patch("src.tasks.AutoPrologueAssistTask.read_ocr_region", return_value=grapple_words), \
                patch("src.tasks.AutoPrologueAssistTask.record_poll"), \
                patch("src.tasks.AutoPrologueAssistTask.record_diagnostic"):
            self.assertFalse(task.run())
            self.assertTrue(task.run())
        task._input.press_key.assert_called_once_with("f", down_time=0.06, after_sleep=0.05)

    def test_prompt_blocked_or_without_world_hud_or_combat_does_not_press(self):
        task, _story, _combat = make_prologue_task(**{"Interact Prompts": True})
        blocked = [
            ScreenText("F", 500, 300, 28, 28, 0.99),
            ScreenText("购买", 600, 300, 80, 28, 0.99),
        ]
        with patch("src.tasks.AutoPrologueAssistTask.read_ocr_region", return_value=blocked), \
                patch("src.tasks.AutoPrologueAssistTask.record_poll"), \
                patch("src.tasks.AutoPrologueAssistTask.record_diagnostic"):
            self.assertFalse(task.run())
        self.assertTrue(task._tracker.halted)
        self.assertEqual(task._tracker.halt_reason, "payment_or_consumption")

        task, _story, _combat = make_prologue_task(**{"Interact Prompts": True})
        task._is_exploration.return_value = False
        with patch("src.tasks.AutoPrologueAssistTask.record_poll"), \
                patch("src.tasks.AutoPrologueAssistTask.record_diagnostic"):
            self.assertFalse(task.run())
        task._input.press_key.assert_not_called()

        task, _story, _combat = make_prologue_task(**{"Interact Prompts": True})
        task._combat_hud_present.return_value = True
        with patch("src.tasks.AutoPrologueAssistTask.record_poll"), \
                patch("src.tasks.AutoPrologueAssistTask.record_diagnostic"):
            self.assertFalse(task.run())
        task._input.press_key.assert_not_called()

    def test_focus_loss_halts_and_releases_input(self):
        task, _story, _combat = make_prologue_task()
        with patch("src.tasks.AutoPrologueAssistTask.record_poll"), \
                patch("src.tasks.AutoPrologueAssistTask.record_diagnostic"):
            self.assertFalse(task.run())
        self.assertTrue(task._had_foreground)
        task._input.foreground.return_value = False
        self.assertFalse(task.run())
        self.assertTrue(task._tracker.halted)
        self.assertEqual(task._tracker.halt_reason, "focus_lost")
        task._input.release_all.assert_any_call("not_foreground")


if __name__ == "__main__":
    unittest.main()
