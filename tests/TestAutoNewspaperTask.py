"""Offline tests for the manual daily newspaper task and its pure rules."""
from __future__ import annotations

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from ok.core.translation import get_translations

from src.click_timing import CLICK_AFTER_SLEEP, CLICK_HOLD_SECONDS, CLICK_HOVER_SECONDS
from src.daily_rewards import RewardsError, TaskRewardsSession
from src.manual_flow import ManualFlowRunner
from src.newspaper import NewspaperRunner
from src.newspaper_rules import (
    CANDIDATE_CARD, CandidateCard, CLOSE_X, DROP_SLOTS, MENU_NEXT_PAGE,
    OVERLAY_DISMISS, classify_rows, normalize_strategy, parse_candidates,
    plan_drag, slot_sequence,
)
from src.pending_charges import PendingChargeLedger
from src.tasks.AutoNewspaperTask import AutoNewspaperTask


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += float(seconds)


class FakeSession:
    def __init__(self, driver):
        self.driver = driver
        self.task = driver
        self.notes = []
        self.geometry = None
        self.stopped_flag = False
        self.foreground_flag = True

    def capture(self):
        return self.driver.frame

    def click(self, x, y):
        point = (int(x), int(y))
        self.driver.clicks.append(point)
        self.driver.events.append(("click", point))
        self.driver.on_click(point)

    def press(self, key):
        self.driver.keys.append(key)
        self.driver.events.append(("press", key))
        self.driver.on_press(key)

    def sleep(self, seconds):
        self.driver.clock.sleep(seconds)

    def stopped(self):
        return self.stopped_flag

    def foreground(self):
        return self.foreground_flag

    def input_ready(self, **kwargs):
        return True, "", ""

    def log(self, text):
        self.notes.append(text)

    def set_frame_geometry(self, geometry):
        self.geometry = geometry


class NewspaperDriver:
    """A deterministic page-state machine and OCR reader for runner tests."""

    def __init__(self, initial="world", *, fail_after_slots=None,
                 no_publish_receipt=False, candidates=(), consume=None,
                 stuck=False, refuse_swipe=False):
        self.state = initial
        self.frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.clock = FakeClock()
        self.clicks = []
        self.keys = []
        self.swipes = []
        self.events = []
        self.slot = 0
        self.fail_after_slots = fail_after_slots
        self.no_publish_receipt = no_publish_receipt
        self.candidates = tuple(candidates)
        self.consume = consume
        self.stuck = stuck
        self.refuse_swipe = refuse_swipe

    def _point(self):
        return {
            "menu_entry": (224, 383),
            "publish_ready": (1080, 668),
            "complete_work": (1140, 658),
        }.get(self.state)

    def read(self, image):
        from src.newspaper_rules import NewspaperReading
        modal = self.state in ("leave_modal", "publish_confirm")
        return NewspaperReading(
            state=self.state,
            point=self._point(),
            confirm_point=(754, 428) if modal else None,
            cancel_point=(524, 428) if modal else None,
            texts=(self.state,),
            candidates=self.candidates if self.state == "ready" else (),
        )

    def swipe_relative(self, from_x, from_y, to_x, to_y, duration=0.5, settle_time=0):
        self.events.append(
            ("swipe", from_x, from_y, to_x, to_y, duration, settle_time))
        self.swipes.append((from_x, from_y, to_x, to_y, duration, settle_time))
        if self.refuse_swipe:
            return False
        if self.stuck:
            return None
        if self.candidates and self.consume:
            cards = list(self.candidates)
            if self.consume == "max_score":
                best = max(range(len(cards)),
                           key=lambda i: cards[i].score if cards[i].score is not None else -1)
                cards.pop(best)
            else:
                cards.pop(0)
            self.candidates = tuple(cards)
        self.slot += 1
        if self.fail_after_slots == self.slot:
            self.state = "no_messages"
        elif self.slot >= 4:
            self.state = "publish_ready"

    def on_click(self, point):
        if self.state == "menu_page1" and point == MENU_NEXT_PAGE:
            self.state = "menu_entry"
        elif self.state == "menu_entry" and point == (224, 383):
            self.state = "ready"
        elif self.state == "page" and point == CLOSE_X:
            self.state = "leave_modal"
        elif self.state in ("ready", "page_unknown", "publish_ready",
                            "no_messages", "complete_work") and point == CLOSE_X:
            self.state = "leave_modal"
        elif self.state == "publish_ready" and point == (1080, 668):
            if self.no_publish_receipt:
                return
            self.state = "publish_confirm"
        elif self.state == "publish_confirm" and point == (754, 428):
            self.state = "complete_work"
        elif self.state == "complete_work" and point == (1140, 658):
            self.state = "reward_overlay"
        elif self.state == "reward_overlay" and point == OVERLAY_DISMISS:
            self.state = "page"
        elif self.state == "leave_modal" and point == (754, 428):
            self.state = "world"

    def on_press(self, key):
        if key == "esc" and self.state == "world":
            self.state = "menu_page1"
        elif key == "esc" and self.state in ("page", "menu_page1"):
            self.state = "world"


class OrderTask:
    """Task adapter used to verify ManualFlowRunner clicks keep the shared order."""

    enabled = True
    paused = False

    def __init__(self):
        self.events = []
        self.executor = SimpleNamespace(paused=False, current_task=None)

    def exit_is_set(self):
        return False

    def _is_foreground(self):
        return True

    def _input_guard_check(self):
        self.events.append(("recheck",))
        return SimpleNamespace(ok=True, code="", detail="")

    def move_relative(self, x, y):
        self.events.append(("move", x, y))

    def sleep(self, seconds):
        self.events.append(("sleep", seconds))

    def click_relative(self, x, y, **kwargs):
        self.events.append(("click", x, y, kwargs))


def task_box(text, cx, cy, width=60, height=20):
    return SimpleNamespace(
        name=text, x=cx - width / 2, y=cy - height / 2,
        width=width, height=height, confidence=.95,
    )


class TestNewspaperRules(unittest.TestCase):
    def test_ready_publish_and_drag_sequence(self):
        ready = classify_rows([
            ("发报", 100, 40), ("待选讯息", 1020, 50),
            ("未完成版面选稿", 1100, 665),
        ])
        self.assertEqual(ready.state, "ready")
        for strategy in ("auto_synergy", "quick_fill", " QUICK_FILL "):
            self.assertEqual(slot_sequence(strategy), DROP_SLOTS)
        self.assertEqual(len(DROP_SLOTS), 4)
        self.assertEqual(normalize_strategy("auto_synergy"), "auto_synergy")
        self.assertIsNone(normalize_strategy("unknown"))
        self.assertIsNone(normalize_strategy(1))
        with self.assertRaises(ValueError):
            slot_sequence("bad")

        publish = classify_rows([("发报", 100, 40), ("交付印版", 1100, 665)])
        self.assertEqual(publish.state, "publish_ready")
        self.assertEqual(publish.point, (1100, 665))
        complete = classify_rows([("发报", 100, 40), ("完成工作", 1100, 665)])
        self.assertEqual(complete.state, "complete_work")
        self.assertEqual(complete.point, (1100, 665))

        no_more = classify_rows([
            ("发报", 100, 40), ("待选讯息", 1020, 50),
            ("暂无讯息", 1120, 400),
        ])
        self.assertEqual(no_more.state, "no_messages")
        # 「交付印版」 is a ready-to-publish state even if the empty candidate
        # panel also says 暂无讯息 after filling the fourth slot.
        both = classify_rows([
            ("发报", 100, 40), ("暂无讯息", 1120, 400),
            ("交付印版", 1100, 665),
        ])
        self.assertEqual(both.state, "publish_ready")

    def test_strategy_selection_differs_and_falls_back_with_basis(self):
        cards = (
            CandidateCard("普通讯息", point=CANDIDATE_CARD, score=1),
            CandidateCard("高协同讯息", point=None, score=5),
        )
        quick = plan_drag("quick_fill", candidates=cards, slot_index=0)
        self.assertEqual(quick.action, "drag")
        self.assertEqual(quick.source, "quick_fill")
        self.assertEqual(quick.origin, CANDIDATE_CARD)
        self.assertEqual(quick.selected_score, None)
        self.assertEqual(quick.slot, DROP_SLOTS[0])

        # Auto Synergy sees an explicit higher score on an uncalibrated
        # lower card and refuses to guess its drag origin.
        blocked = plan_drag("auto_synergy", candidates=cards, slot_index=0)
        self.assertEqual(blocked.action, "block")
        self.assertEqual(blocked.source, "auto_synergy_uncalibrated")
        self.assertIsNone(blocked.origin)
        self.assertEqual(blocked.selected_score, 5)

        # With calibrated origins, Auto Synergy picks the higher score while
        # Quick Fill still drags the top candidate.
        calibrated = (
            CandidateCard("普通讯息", point=(1110, 145), score=1),
            CandidateCard("高协同讯息", point=(1110, 300), score=5),
        )
        auto = plan_drag("auto_synergy", candidates=calibrated, slot_index=1)
        self.assertEqual(auto.action, "drag")
        self.assertEqual(auto.source, "auto_synergy")
        self.assertEqual(auto.origin, (1110, 300))
        self.assertEqual(auto.selected_score, 5)
        self.assertEqual(auto.slot, DROP_SLOTS[1])
        self.assertIn("高协同讯息", auto.reason)
        quick_calibrated = plan_drag(
            "quick_fill", candidates=calibrated, slot_index=1)
        self.assertEqual(quick_calibrated.source, "quick_fill")
        self.assertEqual(quick_calibrated.origin, CANDIDATE_CARD)

        # No explicit distinct scores: automatic fallback to the verified
        # four-slot top-candidate sequence, with the reason recorded.
        fallback = plan_drag(
            "auto_synergy",
            candidates=(CandidateCard("普通讯息", point=CANDIDATE_CARD),),
            slot_index=2,
        )
        self.assertEqual(fallback.action, "drag")
        self.assertTrue(fallback.fallback)
        self.assertEqual(fallback.origin, CANDIDATE_CARD)
        self.assertEqual(fallback.slot, DROP_SLOTS[2])
        self.assertIn("回退已验证", fallback.reason)
        self.assertIn("依据", fallback.reason)

        # Parser retains explicit synergy markers and only marks the top row
        # with the calibrated drag origin.
        parsed = parse_candidates([
            ("待选讯息", 1020, 50),
            ("普通讯息 协同+2", 1080, 120),
            ("高协同讯息 协同：7", 1080, 220),
            ("暂无讯息", 1120, 400),
        ])
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0].point, CANDIDATE_CARD)
        self.assertEqual(parsed[0].score, 2)
        self.assertIsNone(parsed[1].point)
        self.assertEqual(parsed[1].score, 7)

    def test_modals_overlay_published_and_menu_states(self):
        leave = classify_rows([
            ("离开印版", 640, 260), ("是否确认离开本期印版", 640, 300),
            ("确认", 754, 428), ("取消", 524, 428),
        ])
        self.assertEqual(leave.state, "leave_modal")
        self.assertEqual(leave.confirm_point, (754, 428))
        self.assertEqual(leave.cancel_point, (524, 428))

        confirm = classify_rows([
            ("发报", 100, 40), ("是否确认交付印版", 640, 260),
            ("确认", 754, 428), ("取消", 524, 428),
        ])
        self.assertEqual(confirm.state, "publish_confirm")
        self.assertEqual(confirm.confirm_point, (754, 428))

        # Ambiguous duplicate confirm labels must not offer a click target.
        duplicated = classify_rows([
            ("离开印版", 640, 260), ("确认", 500, 428), ("确认", 760, 428),
        ])
        self.assertEqual(duplicated.state, "leave_modal")
        self.assertIsNone(duplicated.confirm_point)

        self.assertEqual(
            classify_rows([("发报", 100, 40), ("点击空白区域关闭", 640, 600)]).state,
            "reward_overlay")
        self.assertEqual(
            classify_rows([("发报", 100, 40), ("已发行", 1100, 300)]).state,
            "published")
        self.assertEqual(
            classify_rows([("发报", 100, 40), ("本期报纸已成功发行", 640, 300)]).state,
            "published")

        entry = classify_rows([("发报", 225, 384)])
        self.assertEqual(entry.state, "menu_entry")
        self.assertEqual(entry.point, (225, 384))
        duplicate_entry = classify_rows([("发报", 225, 384), ("发报", 700, 384)])
        self.assertEqual(duplicate_entry.state, "menu_entry")
        self.assertIsNone(duplicate_entry.point)
        self.assertEqual(classify_rows([("城中大事", 280, 310)]).state, "menu_page1")
        self.assertEqual(classify_rows([]).state, "unknown")

    def test_reader_uses_full_screen_words_and_menu_fallback(self):
        from src.newspaper import NewspaperReader
        from src.newspaper_rules import NewspaperReading

        class OcrTask:
            def __init__(self, boxes):
                self.boxes = boxes
                self.calls = 0

            def ocr(self, frame=None, threshold=None):
                self.calls += 1
                return self.boxes

        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        task = OcrTask([
            task_box("发报", 100, 40), task_box("待选讯息", 1020, 52),
        ])
        reader = NewspaperReader(task=task)
        reading = reader.read(frame)
        self.assertEqual(reading.state, "ready")
        self.assertEqual(task.calls, 1)
        self.assertEqual(reading.candidates, ())
        task = OcrTask([
            task_box("发报", 100, 40), task_box("待选讯息", 1020, 52),
            task_box("协同+6", 1080, 140),
        ])
        reader = NewspaperReader(task=task)
        reading = reader.read(frame)
        self.assertEqual(reading.state, "ready")
        self.assertEqual(len(reading.candidates), 1)
        self.assertEqual(reading.candidates[0].score, 6)
        self.assertEqual(reading.candidates[0].point, CANDIDATE_CARD)

        task = OcrTask([])
        reader = NewspaperReader(task=task)
        with patch.object(reader, "world", return_value=True):
            self.assertEqual(reader.read(frame).state, "world")
        with patch.object(reader, "world", return_value=False), \
                patch.object(reader, "is_menu", return_value=True):
            self.assertEqual(reader.read(frame).state, "menu_page1")


class TestAutoNewspaperTask(unittest.TestCase):
    def test_defaults_validation_and_chinese_translation(self):
        task = AutoNewspaperTask(Mock(), None)
        self.assertEqual(task.default_config["Newspaper Strategy"], "auto_synergy")
        self.assertIn("Newspaper Strategy", task.config_description)
        self.assertEqual(
            task.config_type["Newspaper Strategy"]["options"],
            ["auto_synergy", "quick_fill"])
        self.assertIsNone(task.validate_config("Newspaper Strategy", "auto_synergy"))
        self.assertIsNone(task.validate_config("Newspaper Strategy", "quick_fill"))
        for bad in ("unknown", "", None, 1, True):
            self.assertIsNotNone(task.validate_config("Newspaper Strategy", bad))
        tr = get_translations("zh_CN").gettext
        self.assertEqual(tr(task.name), "每日发报")
        self.assertNotEqual(tr(task.description), task.description)
        for text in (*task.config_description.keys(), *task.config_description.values(),
                     *task.config_type["Newspaper Strategy"]["options"]):
            self.assertNotEqual(tr(text), text)
        for message in (
            "Unknown newspaper strategy. Choose auto_synergy or quick_fill.",
        ):
            self.assertNotEqual(tr(message), message)
            self.assertRegex(tr(message), r"[\u4e00-\u9fff]")

    def test_click_uses_move_hover_recheck_hold_settle_order(self):
        task = OrderTask()
        session = TaskRewardsSession(task)
        runner = ManualFlowRunner(
            session, reader=SimpleNamespace(), ledger=PendingChargeLedger())
        runner._click(640, 360)
        events = task.events
        self.assertEqual(events[0], ("recheck",))  # pre-click guard
        move = events.index(("move", 0.5, 0.5))
        sleep = events.index(("sleep", CLICK_HOVER_SECONDS))
        recheck = events.index(("recheck",), move + 1)
        click = next(i for i, event in enumerate(events) if event[0] == "click")
        self.assertLess(move, sleep)
        self.assertLess(sleep, recheck)
        self.assertLess(recheck, click)
        clicked = events[click]
        self.assertEqual(clicked[1:3], (0.5, 0.5))
        self.assertEqual(clicked[3], {
            "down_time": CLICK_HOLD_SECONDS, "after_sleep": CLICK_AFTER_SLEEP,
        })
        self.assertGreaterEqual(CLICK_HOLD_SECONDS, 0.08)

    def test_drag_checks_guard_and_uses_public_swipe_api(self):
        class BlockedSession:
            def __init__(self, ready):
                self.task = Mock()
                self.ready = ready

            def stopped(self):
                return False

            def foreground(self):
                return True

            def input_ready(self, **kwargs):
                return self.ready, "input_guard", "blocked"

            def sleep(self, seconds):
                pass

        runner = ManualFlowRunner(
            BlockedSession(False), reader=SimpleNamespace(),
            ledger=PendingChargeLedger())
        runner._geometry = None
        with self.assertRaises(RewardsError) as raised:
            runner._drag(10, 20, 30, 40, duration=0.4, settle_time=0.2)
        self.assertEqual(raised.exception.code, "input_guard")
        runner.session.task.swipe_relative.assert_not_called()

        good = BlockedSession(True)
        runner = ManualFlowRunner(
            good, reader=SimpleNamespace(), ledger=PendingChargeLedger())
        runner._geometry = None
        runner._drag(1110, 145, 580, 222, duration=0.45, settle_time=0.4)
        good.task.swipe_relative.assert_called_once()
        args, kwargs = good.task.swipe_relative.call_args
        self.assertAlmostEqual(args[0], 1110 / 1280)
        self.assertAlmostEqual(args[1], 145 / 720)
        self.assertAlmostEqual(args[2], 580 / 1280)
        self.assertAlmostEqual(args[3], 222 / 720)
        self.assertEqual(kwargs, {"duration": 0.45, "settle_time": 0.4})

    def test_drag_switches_game_to_foreground_for_cursor_sync_backend(self):
        events = []

        class Session:
            def __init__(self):
                self.task = Mock()
                self.task.swipe_relative.side_effect = (
                    lambda *args, **kwargs: events.append("swipe"))

            def stopped(self):
                return False

            def foreground(self):
                return True

            def input_ready(self, **kwargs):
                return True, "", ""

            def sleep(self, seconds):
                pass

        session = Session()
        runner = ManualFlowRunner(
            session, reader=SimpleNamespace(), ledger=PendingChargeLedger())
        runner._geometry = None
        with patch("src.manual_flow.uses_foreground_navigation", return_value=True), \
                patch("src.manual_flow.ensure_navigation_foreground",
                      side_effect=lambda task, message: events.append("foreground")):
            runner._drag(1110, 145, 580, 222, duration=0.45, settle_time=0.4)
        self.assertEqual(events, ["foreground", "swipe"])

        with patch("src.manual_flow.uses_foreground_navigation", return_value=True), \
                patch("src.manual_flow.ensure_navigation_foreground",
                      side_effect=RuntimeError("未能将游戏切回前台，未执行拖拽。")):
            with self.assertRaises(RewardsError) as raised:
                runner._drag(1110, 145, 580, 222, duration=0.45, settle_time=0.4)
        self.assertEqual(raised.exception.code, "foreground")
        self.assertEqual(events, ["foreground", "swipe"])

    def test_drag_refused_by_backend_stops_without_further_drags(self):
        cards = (CandidateCard("只有一条", point=CANDIDATE_CARD),)
        driver = NewspaperDriver("world", candidates=cards, refuse_swipe=True)
        session = FakeSession(driver)
        runner = NewspaperRunner(
            session, reader=driver, ledger=PendingChargeLedger(),
            clock=driver.clock, navigation_timeout=4.0,
            transition_timeout=2.0, publish_timeout=2.0, poll=0.1,
        )
        result = runner.run()
        self.assertEqual(result["outcome"], "blocked")
        self.assertEqual(len(driver.swipes), 1)
        self.assertNotIn((1080, 668), driver.clicks)
        self.assertTrue(result["returned_home"])

    def test_unchanged_candidate_panel_retries_once_then_stops(self):
        cards = (CandidateCard("拖不动的讯息", point=CANDIDATE_CARD),)
        driver = NewspaperDriver("world", candidates=cards, stuck=True)
        session = FakeSession(driver)
        runner = NewspaperRunner(
            session, reader=driver, ledger=PendingChargeLedger(),
            clock=driver.clock, navigation_timeout=4.0,
            transition_timeout=2.0, publish_timeout=2.0, poll=0.1,
        )
        result = runner.run()
        self.assertEqual(result["outcome"], "blocked")
        self.assertEqual(len(driver.swipes), 2)
        self.assertNotIn((1080, 668), driver.clicks)
        self.assertTrue(any("重试一次" in note for note in result["notes"]))
        self.assertTrue(result["returned_home"])

    def test_happy_path_drags_four_slots_publishes_and_returns_home(self):
        driver = NewspaperDriver("world")
        session = FakeSession(driver)
        ledger = PendingChargeLedger()
        runner = NewspaperRunner(
            session, reader=driver, ledger=ledger, clock=driver.clock,
            navigation_timeout=4.0, transition_timeout=2.0, publish_timeout=2.0,
            poll=0.1,
        )
        result = runner.run()
        self.assertEqual(result["outcome"], "published")
        self.assertTrue(result["published"])
        self.assertTrue(result["returned_home"])
        self.assertEqual(len(driver.swipes), 4)
        expected_slots = [
            (slot[0] / 1280, slot[1] / 720) for slot in DROP_SLOTS
        ]
        for swipe, expected in zip(driver.swipes, expected_slots):
            self.assertAlmostEqual(swipe[0], CANDIDATE_CARD[0] / 1280)
            self.assertAlmostEqual(swipe[1], CANDIDATE_CARD[1] / 720)
            self.assertAlmostEqual(swipe[2], expected[0])
            self.assertAlmostEqual(swipe[3], expected[1])
            self.assertEqual(swipe[4:], (0.45, 0.40))
        # Navigation: Esc opens menu, arrow flips to page 2, 发报 opens page.
        self.assertIn(("click", MENU_NEXT_PAGE), driver.events)
        self.assertEqual(driver.clicks.count((1080, 668)), 1)
        self.assertEqual(driver.clicks.count((754, 428)), 2)
        self.assertEqual(driver.clicks.count((1140, 658)), 1)
        self.assertEqual(driver.clicks.count(CLOSE_X), 1)
        self.assertIn(("click", OVERLAY_DISMISS), driver.events)
        # Ledger was recorded and settled only after the receipt.
        snapshot = ledger.snapshot()
        self.assertFalse(snapshot.pending)
        self.assertEqual(len(snapshot.archives), 1)
        self.assertEqual(snapshot.archives[0]["kind"], "newspaper_publish")
        self.assertEqual(snapshot.archives[0]["resolution"], "confirmed")
        self.assertEqual(result["layout_source"], "verified_fallback")
        self.assertTrue(any("回退已验证" in note for note in result["notes"]))
        detail = snapshot.archives[0]["detail"]
        self.assertEqual(detail["strategy"], "auto_synergy")
        self.assertEqual(detail["layout_source"], "verified_fallback")
        self.assertEqual(len(detail["layout_steps"]), 4)

    def test_quick_fill_strategy_ignores_scores_and_drags_top_candidates(self):
        cards = (
            CandidateCard("普通讯息", point=CANDIDATE_CARD, score=1),
            CandidateCard("高协同讯息", point=None, score=9),
        )
        driver = NewspaperDriver("world", candidates=cards, consume="top")
        session = FakeSession(driver)
        runner = NewspaperRunner(
            session, reader=driver, ledger=PendingChargeLedger(),
            strategy="quick_fill", clock=driver.clock,
            navigation_timeout=4.0, transition_timeout=2.0, publish_timeout=2.0,
            poll=0.1,
        )
        result = runner.run()
        self.assertEqual(result["outcome"], "published")
        self.assertEqual(result["strategy"], "quick_fill")
        self.assertEqual(result["layout_source"], "quick_fill")
        self.assertEqual(len(driver.swipes), 4)
        self.assertTrue(all(swipe[0] == CANDIDATE_CARD[0] / 1280
                            for swipe in driver.swipes))
        self.assertTrue(any("不读取候选协同分值" in note
                            for note in result["notes"]))

    def test_auto_synergy_uses_explicit_highest_score_when_calibrated(self):
        card_pairs = (
            (CandidateCard("高协同讯息", point=CANDIDATE_CARD, score=8),
             CandidateCard("普通讯息", point=None, score=2)),
        ) * 4
        cards = tuple(card for pair in card_pairs for card in pair)
        driver = NewspaperDriver("world", candidates=cards, consume="max_score")
        session = FakeSession(driver)
        ledger = PendingChargeLedger()
        runner = NewspaperRunner(
            session, reader=driver, ledger=ledger,
            strategy="auto_synergy", clock=driver.clock,
            navigation_timeout=4.0, transition_timeout=2.0, publish_timeout=2.0,
            poll=0.1,
        )
        result = runner.run()
        self.assertEqual(result["outcome"], "published")
        self.assertEqual(result["layout_source"], "auto_synergy")
        self.assertEqual(len(driver.swipes), 4)
        self.assertTrue(any("协同分值 8" in note for note in result["notes"]))
        detail = ledger.snapshot().archives[0]["detail"]
        self.assertEqual(detail["layout_source"], "auto_synergy")
        self.assertTrue(all(step["source"] == "auto_synergy"
                            for step in detail["layout_steps"]))
        self.assertTrue(all(step["selected_score"] == 8
                            for step in detail["layout_steps"]))

    def test_auto_synergy_blocks_when_best_candidate_origin_uncalibrated(self):
        cards = (
            CandidateCard("普通讯息", point=CANDIDATE_CARD, score=1),
            CandidateCard("高协同讯息", point=None, score=9),
        )
        driver = NewspaperDriver("world", candidates=cards)
        session = FakeSession(driver)
        ledger = PendingChargeLedger()
        runner = NewspaperRunner(
            session, reader=driver, ledger=ledger,
            strategy="auto_synergy", clock=driver.clock,
            navigation_timeout=4.0, transition_timeout=2.0, publish_timeout=2.0,
            poll=0.1,
        )
        result = runner.run()
        self.assertEqual(result["outcome"], "blocked")
        self.assertFalse(result["published"])
        self.assertTrue(result["returned_home"])
        self.assertEqual(driver.swipes, [])
        self.assertNotIn((1080, 668), driver.clicks)
        self.assertEqual(result["layout_source"], "auto_synergy_uncalibrated")
        self.assertTrue(any("没有已校准拖拽起点" in note
                            for note in result["notes"]))
        self.assertFalse(ledger.snapshot().pending)
        self.assertFalse(ledger.snapshot().archives)

    def test_no_messages_stops_without_publish_and_confirms_leave(self):
        driver = NewspaperDriver("world", fail_after_slots=1)
        session = FakeSession(driver)
        ledger = PendingChargeLedger()
        runner = NewspaperRunner(
            session, reader=driver, ledger=ledger, clock=driver.clock,
            navigation_timeout=4.0, transition_timeout=2.0, publish_timeout=2.0,
            poll=0.1,
        )
        result = runner.run()
        self.assertEqual(result["outcome"], "incomplete")
        self.assertFalse(result["published"])
        self.assertTrue(result["returned_home"])
        self.assertEqual(len(driver.swipes), 1)
        self.assertNotIn((1080, 668), driver.clicks)
        self.assertIn(CLOSE_X, driver.clicks)
        self.assertIn((754, 428), driver.clicks)
        self.assertFalse(ledger.snapshot().pending)
        self.assertFalse(ledger.snapshot().archives)

    def test_unconfirmed_publish_keeps_pending_record_and_blocks_retry(self):
        driver = NewspaperDriver("world", no_publish_receipt=True)
        session = FakeSession(driver)
        ledger = PendingChargeLedger()
        runner = NewspaperRunner(
            session, reader=driver, ledger=ledger, clock=driver.clock,
            navigation_timeout=4.0, transition_timeout=2.0, publish_timeout=1.0,
            poll=0.1,
        )
        result = runner.run()
        self.assertEqual(result["outcome"], "unconfirmed")
        self.assertFalse(result["published"])
        self.assertTrue(result["returned_home"])
        self.assertEqual(driver.clicks.count((1080, 668)), 1)
        snapshot = ledger.snapshot()
        self.assertEqual(len(snapshot.pending), 1)
        self.assertTrue(snapshot.blocked_for("newspaper_publish"))

        second = NewspaperDriver("world")
        second_session = FakeSession(second)
        second_runner = NewspaperRunner(
            second_session, reader=second, ledger=ledger, clock=second.clock,
            navigation_timeout=2.0, transition_timeout=1.0, publish_timeout=1.0,
            poll=0.1,
        )
        second_result = second_runner.run()
        self.assertEqual(second_result["outcome"], "blocked")
        self.assertEqual(second.clicks, [])
        self.assertEqual(second.swipes, [])
        self.assertEqual(second.keys, [])

    def test_foreground_loss_at_start_sends_no_input(self):
        driver = NewspaperDriver("world")
        session = FakeSession(driver)
        session.foreground_flag = False
        runner = NewspaperRunner(
            session, reader=driver, ledger=PendingChargeLedger(), clock=driver.clock,
            navigation_timeout=1.0, transition_timeout=1.0, publish_timeout=1.0,
            poll=0.1,
        )
        result = runner.run()
        self.assertEqual(driver.clicks, [])
        self.assertEqual(driver.swipes, [])
        self.assertEqual(driver.keys, [])
        self.assertFalse(result["returned_home"])

    def test_task_run_reports_and_marks_success_only_with_home(self):
        task = AutoNewspaperTask(Mock(), None)
        task.config = dict(task.default_config)
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        task.capture_failure = Mock()
        report = {
            "outcome": "published", "reason": "done", "returned_home": True,
            "published": True, "notes": [],
        }
        with patch("src.tasks.AutoNewspaperTask.NewspaperRunner") as runner_cls, \
                patch("src.tasks.AutoNewspaperTask.TaskRewardsSession"):
            runner_cls.return_value.run.return_value = report
            self.assertTrue(task.run())
        self.assertIs(task.last_report, report)
        task.capture_failure.assert_not_called()

        report = dict(report, outcome="unconfirmed", returned_home=True, published=False)
        with patch("src.tasks.AutoNewspaperTask.NewspaperRunner") as runner_cls, \
                patch("src.tasks.AutoNewspaperTask.TaskRewardsSession"):
            runner_cls.return_value.run.return_value = report
            self.assertFalse(task.run())
        task.capture_failure.assert_called_once()


if __name__ == "__main__":
    unittest.main()
