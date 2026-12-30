"""Offline tests for the split activity pages, monthly/reputation/achievement,
estate assistance and activity top-up steps (no live game or input)."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from src.daily_plan import (
    ACTIVITY_CONFIG_KEY, DAILY_STEPS, DEFAULT_PLAN_ORDER, ORDER_KEY, PLAN_VERSION,
    STEP_BY_ID, VERSION_KEY, enabled_steps, migrate_plan, normalize_order,
)
from src.daily_extras import DailyExtrasRunner
from src.daily_extras_reader import (
    MONTHLY_BUTTON_REGION, MONTHLY_DAYS_REGION, ActivitySnapshot, DailyExtrasReader,
    ReputationSnapshot, AchievementSnapshot, ExplorationSnapshot, MonthlySnapshot,
)
from src.daily_estate_assist import (
    AssistDone, AssistOverview, AssistReport, AssistRow, AssistTeam,
    DailyEstateAssistRunner, EstateAssistReader, CLAIMABLE, FREE, RUNNING, FULL,
)
from src.daily_topup import (
    DailyTopupReader, DailyTopupRunner, FoodChoice, TopupTasks, USE_POINT,
)
from src.pending_charges import PendingChargeLedger
from tests.TestDailyExtras import activity_boxes, full_box
from tests.TestDailyRewards import (
    FakeClock, FakeOcrTask, FakeSession, blank, got_large, menu, roam, world,
)


class StubExtrasReader(DailyExtrasReader):
    """Reader returning snapshots driven by a shared test state."""

    def __init__(self, state):
        super().__init__(task=FakeOcrTask([]))
        self.state = state

    def _visible(self, kind):
        return self.state.get("page") == kind

    def menu_state(self, image):
        if not self.state.get("menu"):
            return None
        return self.state.get("menu_state", "first")

    def menu_back_point(self, image):
        return (400, 300) if self.state.get("menu_state") == "second" else None

    def menu_reputation_point(self, image):
        return (640, 200) if self.state.get("menu_state") == "first" else None

    def menu_next_point(self, image):
        return (800, 300) if self.state.get("menu_state") == "first" else None

    def menu_achievement_point(self, image):
        return (700, 300) if self.state.get("menu_state") == "second" else None

    def menu_exploration_point(self, image):
        return (850, 300) if self.state.get("menu_state") == "second" else None

    def signin_switch_point(self, image):
        return (200, 220)

    def forecast_switch_point(self, image):
        return (160, 150)

    def signin(self, image):
        return self.state.get("signin") if self._visible("signin") else None

    def forecast(self, image):
        return self.state.get("forecast") if self._visible("forecast") else None

    def monthly(self, image):
        value = self.state.get("monthly")
        return value() if callable(value) else value

    def reputation(self, image):
        return self.state.get("reputation") if self._visible("reputation") else None

    def achievement(self, image):
        return self.state.get("achievement") if self._visible("achievement") else None

    def exploration_page(self, image):
        if not self._visible("exploration"):
            return None
        return self.state.get("exploration_page", "inner")

    def exploration_subdistrict_point(self, image):
        return self.state.get("subdistrict_point")

    def exploration(self, image):
        return self.state.get("exploration") if self._visible("exploration") else None

    def mail(self, image):
        return self.state.get("mail") if self._visible("mail") else None


class TestDailyPlanMigration(unittest.TestCase):
    def test_step_definitions_and_defaults(self):
        ids = [step.id for step in DAILY_STEPS]
        self.assertEqual(len(ids), 16)
        self.assertEqual(set(ids), set(DEFAULT_PLAN_ORDER))
        self.assertEqual(len(DEFAULT_PLAN_ORDER), 16)
        self.assertIn("estate_assist", STEP_BY_ID)
        self.assertEqual(STEP_BY_ID["estate_assist"].group, "assist")
        self.assertEqual(STEP_BY_ID["coffee_topup"].group, "topup")
        self.assertEqual(STEP_BY_ID["consumable_topup"].group, "topup")
        self.assertFalse(STEP_BY_ID["estate_assist"].default_enabled)
        self.assertFalse(STEP_BY_ID["coffee_topup"].default_enabled)
        self.assertFalse(STEP_BY_ID["consumable_topup"].default_enabled)
        self.assertFalse(STEP_BY_ID["signin"].default_enabled)
        self.assertFalse(STEP_BY_ID["forecast"].default_enabled)
        self.assertFalse(STEP_BY_ID["exploration"].default_enabled)
        self.assertTrue(STEP_BY_ID["monthly"].default_enabled)
        config = {step.config_key: step.default_enabled for step in DAILY_STEPS}
        config.update({ORDER_KEY: list(DEFAULT_PLAN_ORDER), VERSION_KEY: 0})
        migrate_plan(config)
        self.assertEqual(config[VERSION_KEY], PLAN_VERSION)
        self.assertEqual([s.id for s in enabled_steps(config)],
                         ["monthly", "estate", "roam", "pass", "plan"])

    def test_v8_activity_order_and_switch_split_at_the_same_position(self):
        v8 = ["training", "estate", "gifts", "roam", "pass", "plan", "activity", "mail"]
        config = {
            ORDER_KEY: list(v8), VERSION_KEY: 8,
            "Claim Daily Rewards": True,
            ACTIVITY_CONFIG_KEY: True,
            "Claim Activity Rewards": True,
            "Claim Roam Rewards": True,
            "Claim Mail Rewards": True,
        }
        migrate_plan(config)
        order = config[ORDER_KEY]
        self.assertEqual(config[VERSION_KEY], PLAN_VERSION)
        self.assertNotIn("activity", order)
        self.assertEqual(len(order), 16)
        split = order.index("signin")
        self.assertEqual(order[split + 1], "forecast")
        kept_original = [x for x in v8 if x != "activity"]
        self.assertEqual([x for x in order if x in kept_original], kept_original)
        self.assertIs(config["Claim Sign-in Rewards"], True)
        self.assertIs(config["Claim Fourteen-day Forecast"], True)
        self.assertTrue(config["Claim Monthly Card"] if "Claim Monthly Card" in config
                        else True)  # missing keys use new defaults

    def test_v8_switched_off_activity_stays_off_and_old_individual_values_win_pre_v6(self):
        v8 = ["training", "estate", "gifts", "roam", "pass", "plan", "activity", "mail"]
        config = {ORDER_KEY: list(v8), VERSION_KEY: 8,
                  "Claim Activity Rewards": False,
                  "Claim Sign-in Rewards": True,
                  "Claim Fourteen-day Forecast": True}
        migrate_plan(config)
        self.assertIs(config["Claim Sign-in Rewards"], False)
        self.assertIs(config["Claim Fourteen-day Forecast"], False)

        v5 = ("estate", "roam", "pass", "plan", "signin", "mail", "forecast")
        old = {ORDER_KEY: list(v5), VERSION_KEY: 5,
               "Claim Sign-in Rewards": True,
               "Claim Fourteen-day Forecast": False}
        migrate_plan(old)
        self.assertIs(old["Claim Sign-in Rewards"], True)
        self.assertIs(old["Claim Fourteen-day Forecast"], False)
        order = old[ORDER_KEY]
        self.assertLess(order.index("signin"), order.index("forecast"))
        kept = [x for x in order if x in (*v5, "signin", "forecast")]
        self.assertEqual(kept, list(v5))

    def test_pre_v6_merged_key_seeds_both_and_fresh_current_order_can_use_legacy_key(self):
        old = {"VERSION_KEY": 5, ACTIVITY_CONFIG_KEY: True}
        migrate_plan(old)
        self.assertIs(old["Claim Sign-in Rewards"], True)
        self.assertIs(old["Claim Fourteen-day Forecast"], True)

        fresh = {ORDER_KEY: list(DEFAULT_PLAN_ORDER), VERSION_KEY: 0,
                 ACTIVITY_CONFIG_KEY: True}
        migrate_plan(fresh)
        self.assertIs(fresh["Claim Sign-in Rewards"], True)
        self.assertIs(fresh["Claim Fourteen-day Forecast"], True)


class TestDailyExtrasReaderNewPages(unittest.TestCase):
    def reader_with_rows(self, rows):
        class RowsReader(DailyExtrasReader):
            def full_rows(self, image):
                return list(rows)
        return RowsReader(task=FakeOcrTask([]))

    def signin_rows(self, states, extra=()):
        rows = [("城中大事", 104, 42), ("开幕签到", round(.92 * 1280), round(.17 * 720))]
        for day, state in enumerate(states, 1):
            x = round((.325, .424, .526, .627, .728, .829, .930)[day - 1] * 1280)
            rows.append((f"{day:02}", x, 396))
            rows.append((state, x, 634))
        rows.extend(extra)
        return rows

    def test_signin_reads_single_ready_day_and_validates_order(self):
        states = ["已领取", "已领取", "已领取", "待领取", "待签到", "待签到", "待签到"]
        snap = self.reader_with_rows(self.signin_rows(states)).signin(blank())
        self.assertEqual(snap.kind, "ready")
        self.assertEqual(snap.states, tuple(states))
        self.assertEqual(snap.ready_points, ((803, 515),))
        done = self.reader_with_rows(self.signin_rows(["已领取"] * 7)).signin(blank())
        self.assertEqual(done.kind, "done")
        waiting = self.reader_with_rows(
            self.signin_rows(["已领取"] * 3 + ["待签到"] * 4)).signin(blank())
        self.assertEqual(waiting.kind, "waiting")
        for bad in (
            ["待领取", "待领取"] + ["已领取"] * 5,
            ["已领取", "待领取", "已领取"] + ["待领取"] * 4,
            ["已领取"] * 3 + ["待签到", "已领取", "已领取", "已领取"],
        ):
            self.assertEqual(self.reader_with_rows(self.signin_rows(bad)).signin(blank()).kind,
                             "unknown", bad)
        # Missing a day or adding 明日可领 to a claimed day fails closed.
        rows = self.signin_rows(["已领取"] * 7)
        self.assertEqual(self.reader_with_rows(rows[:-1]).signin(blank()).kind, "unknown")
        extra = self.signin_rows(
            ["已领取", "已领取", "已领取", "待签到", "待签到", "待签到", "待签到"],
            extra=[("明日可领", round(.325 * 1280), 634)])
        self.assertEqual(self.reader_with_rows(extra).signin(blank()).kind, "unknown")

    def test_forecast_excludes_opening_signin_header(self):
        plain = activity_boxes()
        snap = DailyExtrasReader(task=FakeOcrTask(plain)).forecast(blank())
        self.assertEqual(snap.kind, "ready")
        rows = self.signin_rows(["已领取", "已领取", "已领取", "待领取",
                                 "待签到", "待签到", "待签到"])
        reader = self.reader_with_rows(rows)
        self.assertIsNone(reader.forecast(blank()))
        self.assertEqual(reader.signin(blank()).kind, "ready")

    def test_monthly_claim_close_blocked_and_unknown(self):
        reader = DailyExtrasReader(task=FakeOcrTask([]))

        def words(reader, image, region, threshold=.75, scale=1.0):
            if region == MONTHLY_DAYS_REGION:
                return [("剩余天数", 850, 290), ("20天", 1000, 290)]
            if region == MONTHLY_BUTTON_REGION:
                label = self.monthly_button
                return [(label, 960, 850)]
            return []

        with patch("src.daily_extras_reader.words_1920", side_effect=words):
            self.monthly_button = "点击领取"
            claim = reader.monthly(blank())
            self.assertEqual((claim.kind, claim.days, claim.point),
                             ("claim", "20", (640, 567)))
            self.monthly_button = "点击空白区域关闭"
            close = reader.monthly(blank())
            self.assertEqual((close.kind, close.point), ("close", (640, 607)))
            self.monthly_button = "续订月卡"
            blocked = reader.monthly(blank())
            self.assertEqual(blocked.kind, "unknown")
            self.monthly_button = "其他"
            self.assertEqual(reader.monthly(blank()).kind, "unknown")

            def no_days(reader, image, region, threshold=.75, scale=1.0):
                return []
            with patch("src.daily_extras_reader.words_1920", side_effect=no_days):
                self.assertIsNone(reader.monthly(blank()))

    def test_reputation_ready_done_locked_and_lower_level(self):
        reader = DailyExtrasReader(task=FakeOcrTask([]))

        def template(image, key, region, threshold, mirror=False):
            return (100, 100) if key in ("rep_title", "rep_current") else None

        def words(reader, image, region, threshold=.75, scale=1.0):
            if region == (103, 177, 206, 249):
                return [("5", 150, 210)]
            if region == (1734, 552, 1864, 655):
                return [("5", 1790, 600)]
            if region == (1380, 960, 1700, 1020):
                return [("领取", 1500, 990)]
            if region == (1765, 670, 1836, 726):
                return [("4", 1800, 698)]
            return []

        with patch("src.daily_extras_reader.template_point",
                   side_effect=lambda *args, **kwargs: (100, 100)
                   if args[1] == "rep_title" else
                   ((100, 100) if args[1] == "rep_current" else None)), \
                patch("src.daily_extras_reader.words_1920", side_effect=words), \
                patch("src.daily_extras_reader.button_state", return_value="ready"):
            snap = reader.reputation(blank())
            self.assertEqual(snap.kind, "ready")
            self.assertEqual((snap.level, snap.selected, snap.lower), (5, 5, 4))
            self.assertEqual(snap.claim_point, (round(1540 * 2 / 3), 660))
            self.assertIsNotNone(snap.lower_point)

        def done_words(reader, image, region, threshold=.75, scale=1.0):
            if region == (103, 177, 206, 249):
                return [("5", 150, 210)]
            if region == (1734, 552, 1864, 655):
                return [("5", 1790, 600)]
            if region == (1380, 960, 1700, 1020):
                return [("已领取", 1500, 990)]
            return []

        with patch("src.daily_extras_reader.template_point",
                   side_effect=lambda *args, **kwargs: (100, 100)
                   if args[1] in ("rep_title", "rep_current") else None), \
                patch("src.daily_extras_reader.words_1920", side_effect=done_words), \
                patch("src.daily_extras_reader.button_state", return_value="grey"):
            done = reader.reputation(blank())
            self.assertEqual(done.kind, "done")
            self.assertIsNone(done.claim_point)

        def locked_words(reader, image, region, threshold=.75, scale=1.0):
            if region == (103, 177, 206, 249):
                return [("5", 150, 210)]
            if region == (1734, 552, 1864, 655):
                return [("6", 1790, 600)]
            if region == (1380, 960, 1700, 1020):
                return [("未达到该等级", 1500, 990)]
            return []

        with patch("src.daily_extras_reader.template_point",
                   side_effect=lambda *args, **kwargs: (100, 100)
                   if args[1] in ("rep_title", "rep_current") else None), \
                patch("src.daily_extras_reader.words_1920", side_effect=locked_words):
            self.assertEqual(reader.reputation(blank()).kind, "locked")

        with patch("src.daily_extras_reader.template_point", return_value=None):
            self.assertIsNone(reader.reputation(blank()))

    def test_achievement_ready_grey_gone_and_ambiguous(self):
        reader = DailyExtrasReader(task=FakeOcrTask([]))

        def template(image, key, region, threshold, mirror=False):
            return (100, 100) if key in ("achievement_title", "achievement_total") else None

        def make(button_text, state="ready", extra_near=()):
            words = [("达成总数", 200, 920), (button_text, 1700, 550), *extra_near]

            def w(reader, image, region, threshold=.75, scale=1.0):
                if region == (1540, 520, 1860, 580):
                    return [(button_text, 1700, 550)]
                return words
            return w

        with patch("src.daily_extras_reader.template_point", side_effect=template), \
                patch("src.daily_extras_reader.button_state", return_value="ready"), \
                patch("src.daily_extras_reader.words_1920", side_effect=make("一键领取")):
            snap = reader.achievement(blank())
            self.assertEqual(snap.kind, "ready")
            self.assertEqual(snap.point, (round(1700 * 2 / 3), round(550 * 2 / 3)))

        with patch("src.daily_extras_reader.template_point", side_effect=template), \
                patch("src.daily_extras_reader.button_state", return_value="grey"), \
                patch("src.daily_extras_reader.words_1920", side_effect=make("全部领取")):
            self.assertEqual(reader.achievement(blank()).kind, "done")

        with patch("src.daily_extras_reader.template_point", side_effect=template), \
                patch("src.daily_extras_reader.words_1920",
                      side_effect=make("", extra_near=[("已达成", 1700, 900)])):
            self.assertEqual(reader.achievement(blank()).kind, "done")

        for side in (
            make("一键领取", extra_near=[("商城", 1000, 800)]),
            make("购买"),
            make("一键领取", extra_near=[("价格", 1700, 550)]),
            make("领取"),
        ):
            with patch("src.daily_extras_reader.template_point", side_effect=template), \
                    patch("src.daily_extras_reader.button_state", return_value="ready"), \
                    patch("src.daily_extras_reader.words_1920", side_effect=side):
                self.assertEqual(reader.achievement(blank()).kind, "unknown")

        with patch("src.daily_extras_reader.template_point", return_value=None):
            self.assertIsNone(reader.achievement(blank()))

    def test_exploration_reads_prompt_based_chests_and_fails_closed(self):
        reader = DailyExtrasReader(task=FakeOcrTask([]))

        def rows(header=(), overview=(), districts=(), chest=()):
            def words(r, image, region, threshold=.75, scale=1.0):
                if region == (55, 18, 310, 105):
                    return list(header)
                if region == (45, 120, 225, 200):
                    return list(overview)
                if region == (40, 115, 390, 970):
                    return list(districts)
                if region == (105, 760, 835, 1055):
                    return list(chest)
                if region == (200, 380, 1750, 790):
                    return [("城区探索", 600, 500)]
                return []
            return words

        with patch("src.daily_extras_reader.words_1920", side_effect=rows()):
            self.assertIsNone(reader.exploration_page(blank()))
        with patch("src.daily_extras_reader.words_1920",
                   side_effect=rows(header=[("城区探索", 120, 50)],
                                    districts=[("莫戈街", 120, 300)])):
            self.assertEqual(reader.exploration_page(blank()), "overview")
        with patch("src.daily_extras_reader.words_1920",
                   side_effect=rows(header=[("城区探索", 120, 50)],
                                    overview=[("进度总览", 100, 150)])):
            self.assertEqual(reader.exploration_page(blank()), "inner")
        with patch("src.daily_extras_reader.words_1920",
                   side_effect=rows(header=[("城区探索", 120, 50)])):
            self.assertEqual(reader.exploration_page(blank()), "unknown")
        with patch("src.daily_extras_reader.words_1920",
                   side_effect=rows(header=[("城区探索", 120, 50)],
                                    overview=[("进度总览", 100, 150)],
                                    chest=[("待领取", 300, 900), ("已领取", 450, 900)])):
            snap = reader.exploration(blank())
            self.assertEqual(snap.kind, "ready")
            self.assertEqual(snap.ready_points, ((300, 900),))
            self.assertEqual(snap.point, (300, 900))
        with patch("src.daily_extras_reader.words_1920",
                   side_effect=rows(header=[("城区探索", 120, 50)],
                                    overview=[("进度总览", 100, 150)],
                                    chest=[("已领取", 450, 900), ("已开启", 550, 900)])):
            snap = reader.exploration(blank())
            self.assertEqual(snap.kind, "done")
            self.assertEqual(len(snap.done_points), 2)
        for bad_chest in (
            [],
            [("进度总览", 100, 150)],
            [("待领取", 300, 900), ("可领取", 303, 902)],
            [("待领取", 300, 900), ("已领取", 302, 901)],
            [("待领取", 300, 900), ("购买", 600, 900)],
        ):
            with patch("src.daily_extras_reader.words_1920",
                       side_effect=rows(header=[("城区探索", 120, 50)],
                                        overview=[("进度总览", 100, 150)],
                                        chest=bad_chest)):
                self.assertEqual(reader.exploration(blank()).kind, "unknown", bad_chest)

        with patch("src.daily_extras_reader.words_1920",
                   side_effect=rows(header=[("城区探索", 120, 50)],
                                    overview=[("进度总览", 100, 150)])), \
                patch.object(reader, "is_menu", return_value=True):
            self.assertIsNotNone(reader.menu_exploration_point(blank()))


class ExtrasRunnerBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.ledger = PendingChargeLedger(self.tmp / "pending.json")
        patcher = patch("src.daily_rewards.default_ledger", return_value=self.ledger)
        patcher.start()
        self.addCleanup(patcher.stop)

    def make(self, state):
        clock = FakeClock()

        def refresh(session):
            if state.get("got"):
                session.frame = got_large()
            elif state.get("menu"):
                session.frame = menu()
            elif state.get("page") == "world":
                session.frame = world()
            else:
                session.frame = blank()

        def on_press(session, key):
            if key == "esc":
                if state.get("menu"):
                    state["menu"] = False
                    state["page"] = "world"
                    state["got"] = False
                elif state.get("page") in ("signin", "forecast"):
                    state["page"] = "world"
                    state["got"] = False
                else:
                    state["page"] = "world"
                    state["got"] = False
                refresh(session)
            elif key in ("f1", "activity"):
                state["page"] = state.get("open_page", "forecast")
                refresh(session)

        def on_click(session, x, y):
            state.setdefault("clicks", []).append((x, y))
            handler = state.get("on_click")
            if handler:
                handler(session, x, y)
            refresh(session)

        session = FakeSession(blank(), on_click, on_press)
        session.sleep = clock.sleep
        refresh(session)
        reader = StubExtrasReader(state)
        runner = DailyExtrasRunner(session, reader=reader, stability_timeout=1.2,
                                   poll=.2, clock=clock, ledger=self.ledger,
                                   navigation_timeout=8.0,
                                   report_unselected=False)
        return runner, session, state



class TestDailyExtrasRunners(ExtrasRunnerBase):
    def make_runner(self, state, sections):
        clock = FakeClock()

        def refresh(session):
            if state.get("got"):
                session.frame = got_large()
            elif state.get("menu"):
                session.frame = menu()
            elif state.get("page") == "world":
                session.frame = world()
            else:
                session.frame = blank()

        def on_press(session, key):
            if key == "esc":
                if state.get("page") == "world" and not state.get("menu"):
                    state["menu"] = True
                    state["menu_state"] = "first"
                else:
                    state["menu"] = False
                    state["page"] = "world"
                state["got"] = False
                refresh(session)
            elif key in ("f1", "activity"):
                state["page"] = state.get("open_page", "forecast")
                refresh(session)

        def on_click(session, x, y):
            state.setdefault("clicks", []).append((x, y))
            handler = state.get("on_click")
            if handler:
                handler(session, x, y)
            refresh(session)

        session = FakeSession(blank(), on_click, on_press)
        session.sleep = clock.sleep
        session._clock_now = clock
        refresh(session)
        runner = DailyExtrasRunner(session, reader=StubExtrasReader(state),
                                   stability_timeout=1.2, poll=.2, sections=sections,
                                   clock=clock, ledger=self.ledger,
                                   navigation_timeout=8.0, report_unselected=False)
        return runner, session

    def test_monthly_absent_does_nothing(self):
        state = {"page": "world", "monthly": None}
        runner, session = self.make_runner(state, ["monthly"])
        report = runner.run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.sections, {"monthly": "not_present"})
        self.assertEqual(session.clicks, [])
        self.assertEqual(self.ledger.snapshot().pending, ())

    def test_monthly_claim_verifies_receipt_and_dismisses(self):
        state = {"page": "world"}

        def on_click(session, x, y):
            if (x, y) == (640, 567):
                state["got"] = True
            elif state.get("got") and (x, y) == (640, 661):
                state["got"] = False
                state["monthly"] = None

        state["monthly"] = MonthlySnapshot(
            "claim", "20", (640, 567), "点击领取")
        state["on_click"] = on_click
        runner, session = self.make_runner(state, ["monthly"])
        report = runner.run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.sections, {"monthly": "claimed"})
        self.assertTrue(report.claim_confirmed)
        self.assertEqual(session.clicks, [(640, 567), (640, 661)])
        self.assertEqual(self.ledger.snapshot().confirmed_count("daily_monthly"), 1)
        self.assertEqual(self.ledger.snapshot().pending, ())

    def test_monthly_flipped_close_state_is_verified_and_closed(self):
        state = {"page": "world",
                 "monthly": MonthlySnapshot("claim", "20", (640, 567), "点击领取"),
                 "got": False}

        def on_click(session, x, y):
            if (x, y) == (640, 567):
                state["monthly"] = MonthlySnapshot("close", "20", (640, 607), "点击空白区域关闭")
            elif (x, y) == (640, 607):
                state["monthly"] = None

        state["on_click"] = on_click
        runner, session = self.make_runner(state, ["monthly"])
        report = runner.run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.sections, {"monthly": "claimed"})
        self.assertEqual(session.clicks, [(640, 567), (640, 607)])
        self.assertEqual(self.ledger.snapshot().pending, ())

    def test_monthly_already_claimed_close_does_not_touch_ledger(self):
        state = {"page": "world",
                 "monthly": MonthlySnapshot("close", "3", (640, 607), "点击空白区域关闭")}

        def on_click(session, x, y):
            if (x, y) == (640, 607):
                state["monthly"] = None

        state["on_click"] = on_click
        runner, session = self.make_runner(state, ["monthly"])
        report = runner.run()
        self.assertEqual(report.sections, {"monthly": "already_claimed"})
        self.assertEqual(session.clicks, [(640, 607)])
        self.assertEqual(self.ledger.snapshot().pending, ())
        self.assertEqual(self.ledger.snapshot().archives, ())

    def test_unconfirmed_monthly_claim_keeps_pending_and_never_clicks_twice(self):
        state = {"page": "world",
                 "monthly": MonthlySnapshot("claim", "20", (640, 567), "点击领取")}
        state["on_click"] = lambda session, x, y: None
        runner, session = self.make_runner(state, ["monthly"])
        report = runner.run()
        self.assertEqual(report.sections, {"monthly": "failed"})
        self.assertEqual(session.clicks, [(640, 567)])
        pending = self.ledger.snapshot().pending
        self.assertEqual([p["kind"] for p in pending], ["daily_monthly"])

    def test_reputation_claims_current_then_lower_and_stops(self):
        state = {"page": "world", "menu": False, "menu_state": "first"}

        def on_click(session, x, y):
            if state.get("menu") and (x, y) == (640, 200):
                state["menu"] = False
                state["page"] = "reputation"
                state["reputation"] = ReputationSnapshot(
                    "ready", 5, 5, 4, (1000, 660), (1100, 450))
            elif state.get("got") and (x, y) == (640, 661):
                state["got"] = False
                state["reputation"] = ReputationSnapshot("done", 5, 5, 4)
            elif state.get("page") == "reputation" and (x, y) == (1000, 660):
                state["got"] = True
                state.setdefault("claims", 0)
                state["claims"] += 1
            elif state.get("page") == "reputation" and (x, y) == (1100, 450):
                state["reputation"] = ReputationSnapshot(
                    "ready", 5, 4, None, (1000, 660), None)
            elif state.get("got") and (x, y) == (640, 661):
                pass

        # The dismissal after the first claim must land on the done state.
        def click(session, x, y):
            if state.get("got") and (x, y) == (640, 661):
                state["got"] = False
                state["reputation"] = ReputationSnapshot(
                    "done", 5, 5 if state.get("claims") == 1 else 4,
                    None if state.get("claims") > 1 else 4,
                    None, (1100, 450) if state.get("claims") == 1 else None)
                return
            on_click(session, x, y)

        state["on_click"] = click
        # Starting from world, Esc opens the first menu page.
        def press(session, key):
            if key in ("esc", "back"):
                if state.get("menu"):
                    return
                if state.get("page") in ("reputation",):
                    state["page"] = "world"
                    state["got"] = False
                else:
                    state["menu"] = True
                    state["menu_state"] = "first"

        # Wire through the generic runner state machine via custom session below.
        runner, session = self.make_runner(state, ["reputation"])
        session.on_press = press

        def refresh(session):
            if state.get("page") == "world" and not state.get("menu"):
                session.frame = world()
            elif state.get("got"):
                session.frame = got_large()
            elif state.get("menu"):
                session.frame = menu()
            else:
                session.frame = blank()
        # Patch session internals after creation: on_click wrapper must refresh.
        def click_refresh(session, x, y):
            click(session, x, y)
            refresh(session)
        session.on_click = click_refresh
        session.on_press = lambda s, k: (press(s, k), refresh(s))
        refresh(session)
        runner.reader = StubExtrasReader(state)
        report = runner.run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.sections, {"reputation": "claimed"})
        self.assertEqual(state.get("claims"), 2)
        self.assertEqual(self.ledger.snapshot().confirmed_count("daily_reputation"), 2)
        self.assertEqual(self.ledger.snapshot().pending, ())

    def test_achievement_claims_once_and_verifies_button_gone(self):
        state = {"page": "world", "achievement": None}

        def on_click(session, x, y):
            if state.get("menu") and (x, y) == (800, 300):
                state["menu_state"] = "second"
            elif (x, y) == (700, 300):
                state["menu"] = False
                state["page"] = "achievement"
                state["achievement"] = AchievementSnapshot(
                    "ready", (900, 600), "一键领取")
            elif state.get("got") and (x, y) == (640, 661):
                state["got"] = False
                state["achievement"] = AchievementSnapshot("done", label="grey")
            elif state.get("page") == "achievement" and (x, y) == (900, 600):
                state["got"] = True

        state["on_click"] = on_click
        runner, session = self.make_runner(state, ["achievement"])
        report = runner.run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.sections, {"achievement": "claimed"})
        self.assertEqual(session.clicks.count((900, 600)), 1)
        self.assertEqual(self.ledger.snapshot().confirmed_count("daily_achievement"), 1)
        self.assertEqual(self.ledger.snapshot().pending, ())

    def test_exploration_claims_chest_with_ledger_and_verifies_prompt_gone(self):
        state = {"page": "world", "menu": False, "menu_state": "first"}

        def on_click(session, x, y):
            if state.get("menu") and (x, y) == (800, 300):
                state["menu_state"] = "second"
            elif state.get("menu") and (x, y) == (850, 300):
                state["menu"] = False
                state["page"] = "exploration"
                state["exploration_page"] = "overview"
                state["subdistrict_point"] = (520, 320)
            elif state.get("page") == "exploration" and (x, y) == (520, 320):
                state["exploration_page"] = "inner"
                state["exploration"] = ExplorationSnapshot(
                    "ready", ((300, 900),), (), ("待领取",))
            elif state.get("page") == "exploration" and (x, y) == (300, 900):
                state["got"] = True
                state["pending_exploration"] = ExplorationSnapshot(
                    "done", (), ((300, 900),), ("已领取",))
            elif state.get("got") and (x, y) == (640, 661):
                state["got"] = False
                state["exploration"] = state["pending_exploration"]

        state["on_click"] = on_click
        runner, session = self.make_runner(state, ["exploration"])
        report = runner.run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.sections, {"exploration": "claimed"})
        self.assertEqual(session.clicks.count((300, 900)), 1)
        self.assertEqual(self.ledger.snapshot().confirmed_count("daily_exploration"), 1)
        self.assertEqual(self.ledger.snapshot().pending, ())

    def test_exploration_unknown_prompt_stops_without_claim_click(self):
        state = {"page": "world", "menu": False, "menu_state": "first"}

        def on_click(session, x, y):
            if state.get("menu") and (x, y) == (800, 300):
                state["menu_state"] = "second"
            elif state.get("menu") and (x, y) == (850, 300):
                state["menu"] = False
                state["page"] = "exploration"
                state["exploration_page"] = "inner"
                state["exploration"] = ExplorationSnapshot("unknown")

        state["on_click"] = on_click
        runner, session = self.make_runner(state, ["exploration"])
        report = runner.run()
        self.assertEqual(report.outcome, "failed")
        self.assertEqual(report.sections, {"exploration": "failed"})
        self.assertEqual(self.ledger.snapshot().archives, ())
        self.assertEqual(self.ledger.snapshot().pending, ())

    def test_signin_claims_single_ready_day_and_verifies_state(self):
        before = ActivitySnapshot("ready", ((803, 515),), (
            "已领取", "已领取", "已领取", "待领取", "待签到", "待签到", "待签到"))
        after = ActivitySnapshot("done", (), (
            "已领取", "已领取", "已领取", "已领取", "待签到", "待签到", "待签到"))
        state = {"page": "world", "open_page": "signin", "signin": None}

        def on_click(session, x, y):
            if (x, y) == (803, 515):
                state["got"] = True
                state["pending_signin"] = after
            elif state.get("got") and (x, y) == (640, 661):
                state["got"] = False
                state["signin"] = state["pending_signin"]

        state["on_click"] = on_click
        runner, session = self.make_runner(state, ["signin"])
        original_on_press = session.on_press

        def press(session, key):
            original_on_press(session, key)
            if key in ("f1", "activity"):
                state["signin"] = before

        session.on_press = press
        report = runner.run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.sections, {"signin": "claimed"})
        self.assertEqual(session.clicks.count((803, 515)), 1)
        self.assertEqual(self.ledger.snapshot().confirmed_count("daily_activity"), 1)
        self.assertEqual(self.ledger.snapshot().pending, ())

    def test_signin_switches_from_forecast_view_once(self):
        before = ActivitySnapshot("ready", ((803, 515),), (
            "已领取", "已领取", "已领取", "待领取", "待签到", "待签到", "待签到"))
        done = ActivitySnapshot("done", (), ("已领取",) * 7)
        state = {"page": "world", "open_page": "forecast",
                 "forecast": ActivitySnapshot("done", (), ("已领取",) * 8),
                 "signin": None}

        def on_click(session, x, y):
            if (x, y) == (200, 220):
                state["page"] = "signin"
                state["signin"] = done

        state["on_click"] = on_click
        runner, session = self.make_runner(state, ["signin"])
        report = runner.run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.sections, {"signin": "already_done"})
        self.assertEqual(session.clicks, [(200, 220)])


class TestDailyEstateAssistRunner(ExtrasRunnerBase):
    def make_assist(self, state):
        clock = FakeClock()
        reader = EstateAssistReader(task=FakeOcrTask([]))

        def set_page(page):
            state["page"] = page
            if page == "world":
                session.frame = world()
            elif page == "got":
                session.frame = got_large()
            else:
                session.frame = blank()

        reader.assist_page = lambda image: state["page"] if state["page"] in (
            "overview", "pick", "report") else None
        reader.estate_page = lambda image: (
            "estate" if state["page"] == "estate" else "other")
        reader.entrance = lambda image: (state["estate_state"], state.get("count"))
        reader.report = lambda image: (
            state.get("report") if state["page"] == "report" else None)
        reader.overview = lambda image: (
            state.get("overview") if state["page"] == "overview" else None)
        reader.pick = lambda image: (
            state.get("team") if state["page"] == "pick" else None)
        reader.cards = lambda image: tuple(state.get("cards", ()))

        def on_press(session, key):
            if key == "esc":
                page = state["page"]
                if page in ("overview", "pick"):
                    set_page("estate")
                elif page == "estate":
                    set_page("world")
                elif page == "report":
                    set_page("world")
                else:
                    set_page("world")

        def on_click(session, x, y):
            state.setdefault("clicks", []).append((x, y))
            handler = state.get("on_click")
            if handler:
                handler(session, x, y)

        session = FakeSession(blank(), on_click, on_press)
        session.sleep = clock.sleep
        set_page(state.get("page", "estate"))
        state["_set_page"] = set_page
        runner = DailyEstateAssistRunner(
            session, reader=reader, stability_timeout=1.0, poll=.2,
            clock=clock, ledger=self.ledger, report_unselected=False)
        return runner, session

    def test_assist_pending_or_stopped_sends_no_cleanup_input(self):
        for stopped in (True, False):
            with self.subTest(stopped=stopped):
                runner, session = self.make_assist({"page": "estate", "estate_state": FULL})
                if stopped:
                    session.stopped_flag = True
                else:
                    self.ledger.begin("daily_estate_assist")
                report = runner.run()
                self.assertEqual(report.outcome, "stopped" if stopped else "blocked")
                self.assertEqual((session.keys, session.clicks), ([], []))

    def test_assist_login_screen_never_presses_back(self):
        import cv2

        runner, session = self.make_assist({"page": "other", "estate_state": FULL})
        runner.reader = EstateAssistReader(task=FakeOcrTask([]))
        session.frame = cv2.imread(str(Path(__file__).parent / "images" / "login_screen.png"))
        self.assertIsNotNone(session.frame)
        runner.navigation_timeout = 1.0
        self.assertEqual(runner.run().outcome, "failed")
        self.assertEqual((session.keys, session.clicks), ([], []))

    def test_stuck_estate_or_old_report_gets_one_exit_attempt(self):
        for page in ("estate", "report"):
            with self.subTest(page=page):
                runner, session = self.make_assist({"page": page, "estate_state": FULL})
                runner.navigation_timeout = 1.0
                session.on_press = None
                report = runner.run()
                self.assertFalse(report.returned_home)
                self.assertEqual(len(session.keys) + len(session.clicks), 1)

    def test_claim_without_resend_button_closes_stuck_report_only_once(self):
        state = {"page": "estate", "estate_state": CLAIMABLE,
                 "report": AssistReport((AssistDone("A"),))}

        def open_report(session, x, y):
            if state["page"] == "estate" and (x, y) == (1225, 107):
                state["_set_page"]("report")

        state["on_click"] = open_report
        runner, session = self.make_assist(state)
        report = runner.run()
        self.assertEqual(report.outcome, "partial")
        self.assertFalse(report.returned_home)
        self.assertEqual(self.ledger.snapshot().confirmed_count("daily_estate_assist"), 1)
        self.assertEqual(session.clicks, [(1225, 107), runner.reader.report_close_point(session.frame)])
        self.assertEqual(session.keys, [])

    def test_assist_only_cancels_mode_once_and_never_claims_login_reward(self):
        from tests.TestBlockingDialogs import login_boxes, mode_boxes

        for boxes, expected in ((mode_boxes(), [(480, 400)]), (login_boxes(), [])):
            with self.subTest(expected=expected):
                runner, session = self.make_assist({"page": "other", "estate_state": FULL})
                session.task = SimpleNamespace(ocr=lambda **kwargs: boxes)
                runner.navigation_timeout = 1.0
                self.assertEqual(runner.run().outcome, "failed")
                self.assertEqual(session.clicks, expected)
                self.assertEqual(session.keys, [])

    def test_assist_stuck_reward_overlay_is_dismissed_once_and_stays_pending(self):
        state = {"page": "estate", "estate_state": CLAIMABLE}

        def stuck_reward(session, x, y):
            if (x, y) == (1225, 107):
                state["_set_page"]("got")

        state["on_click"] = stuck_reward
        runner, session = self.make_assist(state)
        self.assertEqual(runner.run().outcome, "failed")
        self.assertEqual(session.clicks, [(1225, 107), (640, 661)])
        self.assertEqual(session.keys, [])
        self.assertEqual(len(self.ledger.snapshot().pending), 1)

    def test_world_after_resend_is_not_a_running_team_receipt(self):
        state = {"page": "estate", "estate_state": CLAIMABLE,
                 "report": AssistReport((AssistDone("A", "r", ("a", "b")),), again_point=(809, 659))}

        def return_to_world(session, x, y):
            if (x, y) == (1225, 107):
                state["_set_page"]("report")
            elif (x, y) == (809, 659):
                state["_set_page"]("world")

        state["on_click"] = return_to_world
        runner, session = self.make_assist(state)
        self.assertEqual(runner.run().outcome, "partial")
        self.assertEqual(session.clicks, [(1225, 107), (809, 659)])
        self.assertEqual(session.keys, [])
        self.assertFalse(runner._again_done)
        snapshot = self.ledger.snapshot()
        self.assertEqual(snapshot.confirmed_count("daily_estate_assist"), 1)
        self.assertEqual(len(snapshot.pending), 1)

    def test_resend_rejects_changes_between_claim_and_hover(self):
        from dataclasses import replace

        done = AssistDone("A", "r", ("a", "b"))
        initial = AssistReport((done,), (809, 659))
        for change, changed in (
                ("team", replace(initial, rows=(replace(done, faces=("c", "d")),))),
                ("estate", replace(initial, rows=(replace(done, name="B"),))),
                ("reward", replace(initial, rows=(replace(done, reward="other"),))),
                ("button", replace(initial, again_point=(855, 659))),
                ("missing", replace(initial, again_point=None)),
                ("empty", replace(initial, rows=())),
                ("transient", replace(initial, rows=(replace(done, faces=("c", "d")),))),
                ("duplicate", replace(initial, rows=(done, done)))):
            with self.subTest(change=change):
                state = {"page": "estate", "estate_state": CLAIMABLE}

                def on_click(session, x, y):
                    if (x, y) == (1225, 107):
                        state["_set_page"]("report")

                state["on_click"] = on_click
                runner, session = self.make_assist(state)
                runner.ledger = PendingChargeLedger(self.tmp / f"{change}.json")
                # Even a single changed frame after the claim must stop dispatch.
                first = changed if change == "duplicate" else initial
                reports = iter((first, first, changed))
                last = initial if change == "transient" else changed
                runner.reader.report = lambda image: next(reports, last)
                self.assertEqual(runner.run().outcome, "partial")
                self.assertEqual(session.clicks, [(1225, 107)])
                self.assertEqual(session.keys, [])
                snapshot = runner.ledger.snapshot()
                self.assertEqual(snapshot.confirmed_count("daily_estate_assist"), 1)
                self.assertEqual(snapshot.pending, ())

    def test_resend_requires_one_matching_running_estate_per_team(self):
        from dataclasses import replace

        done = AssistDone("A", "r", ("a", "b"))
        report = AssistReport((done,), (809, 659))
        running = AssistRow("A", "召回", True, (1000, 200), done.reward, done.faces)
        other = replace(running, name="B", point=(1000, 350))
        for change, rows, confirmed in (
                ("other_estate", (other,), False),
                ("other_team", (replace(running, faces=("c", "d")),), False),
                ("other_reward", (replace(running, reward="other"),), False),
                ("ambiguous", (running, replace(other, name="A")), False),
                ("reordered", (other, running), True)):
            with self.subTest(change=change):
                state = {"page": "estate", "estate_state": CLAIMABLE, "report": report,
                         "overview": AssistOverview(len(rows), len(rows), rows)}

                def on_click(session, x, y):
                    state["_set_page"]("report" if (x, y) == (1225, 107) else "overview")

                state["on_click"] = on_click
                runner, session = self.make_assist(state)
                runner.ledger = PendingChargeLedger(self.tmp / f"{change}.json")
                result = runner.run()
                self.assertEqual(result.outcome, "completed" if confirmed else "partial")
                self.assertEqual(session.clicks, [(1225, 107), report.again_point])
                snapshot = runner.ledger.snapshot()
                self.assertEqual(snapshot.confirmed_count("daily_estate_assist"), 2 if confirmed else 1)
                self.assertEqual([p["phase"] for p in snapshot.pending],
                                 [] if confirmed else ["dispatched"])

    def test_running_team_needs_detail_inside_the_matched_portrait(self):
        reader = EstateAssistReader(task=FakeOcrTask([]))
        rng = np.random.default_rng(9)
        face = rng.integers(20, 220, (24, 24, 3), dtype=np.uint8)
        flat = np.full_like(face, (255, 120, 0))
        border = face.copy()
        border[4:-4, 4:-4] = 0
        transparent = np.dstack((face, np.zeros(face.shape[:2], dtype=np.uint8)))
        for case, expected, actual, matches in (
                ("solid", flat, face, False),
                ("border_only", border, face, False),
                ("transparent", transparent, transparent, False),
                ("too_small", face[:11], face[:11], False),
                ("brighter", face, face + 15, True),
                ("minor_noise", face, face + rng.integers(0, 5, face.shape, dtype=np.uint8), True)):
            with self.subTest(case=case):
                done = AssistDone("A", "r", (expected, "b"))
                row = AssistRow("A", "召回", True, (1000, 200), "r", (actual, "b"))
                self.assertEqual(reader.running(AssistOverview(1, 1, (row,)), done), matches)

    def test_resend_checks_receipt_against_the_last_confirmed_crop(self):
        # Each 3px shift is within the reader's tolerance, the combined 6px is not.
        strip = np.random.default_rng(7).integers(0, 256, (24, 30, 3), dtype=np.uint8)
        faces = ("a", "b")
        point = (809, 659)
        initial = AssistReport((AssistDone("A", strip[:, :24], faces),), point)
        hovered = AssistReport((AssistDone("A", strip[:, 3:27], faces),), point)
        running = AssistRow("A", "召回", True, (1000, 200), strip[:, 6:], faces)
        state = {"page": "estate", "estate_state": CLAIMABLE,
                 "overview": AssistOverview(1, 1, (running,))}

        def on_click(session, x, y):
            state["_set_page"]("report" if (x, y) == (1225, 107) else "overview")

        state["on_click"] = on_click
        runner, session = self.make_assist(state)
        reports = iter((initial,) * 4)
        runner.reader.report = lambda image: next(reports, hovered)
        self.assertEqual(runner.run().outcome, "completed")
        self.assertEqual(session.clicks, [(1225, 107), point])
        self.assertEqual(self.ledger.snapshot().confirmed_count("daily_estate_assist"), 2)

    def test_start_needs_a_unique_running_estate_with_the_same_reward(self):
        from dataclasses import replace

        slot, start = (1131, 213), (1083, 659)
        free = AssistRow("A", "协助", False, slot, "r")
        team = AssistTeam(2, True, "r", ("a", "b"), start, True, True)
        running = replace(free, button="召回", timed=True, faces=team.faces)
        for change, rows in (("reward", (replace(running, reward="other"),)),
                             ("duplicate", (running, replace(free, point=(1131, 350))))):
            with self.subTest(change=change):
                state = {"page": "estate", "estate_state": FREE, "team": team,
                         "overview": AssistOverview(0, 1, (free,))}

                def on_click(session, x, y):
                    if (x, y) == start:
                        state["overview"] = AssistOverview(1, 1, rows)
                    state["_set_page"]("pick" if (x, y) == slot else "overview")

                state["on_click"] = on_click
                runner, session = self.make_assist(state)
                runner.ledger = PendingChargeLedger(self.tmp / f"{change}.json")
                self.assertEqual(runner.run().outcome, "failed")
                self.assertEqual(session.clicks, [(1225, 107), slot, start])
                snapshot = runner.ledger.snapshot()
                self.assertEqual([p["phase"] for p in snapshot.pending], ["dispatched"])
                self.assertEqual(snapshot.confirmed_count("daily_estate_assist"), 0)

    def test_start_rechecks_target_after_hover_and_does_not_retry(self):
        from dataclasses import replace

        from src.click_timing import CLICK_AFTER_SLEEP, CLICK_HOLD_SECONDS, CLICK_HOVER_SECONDS
        from src.daily_rewards import TaskRewardsSession
        from tests.TestBlockingDialogs import login_boxes

        slot = (1131, 213)
        start = (1083, 659)
        row = AssistRow("A", "协助", False, slot, "r")
        team = AssistTeam(2, True, "r", ("a", "b"), start, True, True)
        for change in ("price", "reward", "team", "loading", "login",
                       "input_error", "no_receipt", "late_price", "late_team", "late_stop",
                       "resume_price", "late_resume_login", "resume_same", "resume_twice"):
            with self.subTest(change=change):
                attempted = change in ("input_error", "no_receipt", "resume_same")
                marked = attempted or change.startswith("late_")
                order, resumes = [], []
                state = {"page": "estate", "estate_state": FREE, "team": team,
                         "overview": AssistOverview(0, 1, (row,))}
                fixture, session = self.make_assist(state)

                def hover(x, y):
                    if (round(x * 1280), round(y * 720)) != start:
                        return
                    order.append(("move", ledger.snapshot().pending[0]["phase"]))
                    if marked or change.startswith("resume_"):
                        return
                    if change == "price":
                        state["team"] = replace(team, free_of_charge=False, price_clear=False)
                    elif change == "reward":
                        state["team"] = replace(team, reward="different")
                    elif change == "team":
                        state["team"] = replace(team, faces=("c", "d"))
                    elif change == "login":
                        task.ocr = lambda **kwargs: login_boxes()
                    else:
                        state["_set_page"]("other")

                def click(x, y, **kwargs):
                    point = round(x * 1280), round(y * 720)
                    session.clicks.append(point)
                    if point == start:
                        order.append(("press", ledger.snapshot().pending[0]["phase"],
                                      kwargs["down_time"], kwargs["after_sleep"]))
                        if change == "input_error":
                            raise RuntimeError("mock press failed")
                        return
                    state["_set_page"]("overview" if point == (1225, 107) else "pick")

                read_pick = fixture.reader.pick

                def pick(image):
                    team_at_read = read_pick(image)
                    if order and "resume" in change and (not resumes or change == "resume_twice"):
                        if ("mark" in order) == change.startswith("late_"):
                            task.executor.paused = True
                    return team_at_read

                fixture.reader.pick = pick

                def wait(seconds):
                    if task.executor.paused:
                        resumes.append(seconds)
                        task.executor.paused = False
                        if change == "resume_price":
                            state["team"] = replace(team, free_of_charge=False, price_clear=False)
                        elif change == "late_resume_login":
                            task.ocr = lambda **kwargs: login_boxes()
                    if order and seconds == CLICK_HOVER_SECONDS:
                        order.append(("hover", seconds))
                    session.sleep(seconds)

                class Task(SimpleNamespace):
                    def _input_guard_check(self):
                        if order and order[-1] != "guard":
                            order.append("guard")
                        return SimpleNamespace(ok=True, code="", detail="")

                task = Task(enabled=True, exit_is_set=lambda: False, _is_foreground=lambda: True,
                            move_relative=hover, click_relative=click, send_key=Mock(),
                            next_frame=session.capture, sleep=wait, executor=SimpleNamespace(paused=False))

                class Ledger(PendingChargeLedger):
                    def mark_dispatched(self, record_id):
                        result = super().mark_dispatched(record_id)
                        order.append("mark")
                        if change == "late_price":
                            state["team"] = replace(team, free_of_charge=False, price_clear=False)
                        elif change == "late_team":
                            state["team"] = replace(team, faces=("c", "d"))
                        elif change == "late_stop":
                            task.enabled = False
                        return result

                ledger = Ledger()
                runner = DailyEstateAssistRunner(
                    TaskRewardsSession(task), reader=fixture.reader, clock=fixture._clock,
                    ledger=ledger, stability_timeout=1.0, poll=.2)
                with patch.object(TaskRewardsSession, "save_diagnostic"):
                    self.assertEqual(runner.run().outcome, "stopped" if change == "late_stop" else "failed")
                    if marked:
                        task.enabled = True
                        self.assertEqual(runner.run().outcome, "blocked")
                task.send_key.assert_not_called()
                snapshot = ledger.snapshot()
                self.assertEqual(session.clicks, [(1225, 107), slot] + ([start] if attempted else []))
                expected = [("move", "prepared"), ("hover", CLICK_HOVER_SECONDS), "guard"]
                if marked:
                    expected.append("mark")
                    if change != "late_stop":
                        expected.append("guard")
                if attempted:
                    expected.append(("press", "dispatched", CLICK_HOLD_SECONDS, CLICK_AFTER_SLEEP))
                self.assertEqual(order[:len(expected)], expected)
                self.assertEqual(order.count(("hover", CLICK_HOVER_SECONDS)), 1)
                if "resume" in change:
                    self.assertEqual(len(resumes), 2 if change == "resume_twice" else 1)
                if marked:
                    self.assertEqual([r["phase"] for r in snapshot.pending], ["dispatched"])
                    self.assertEqual(snapshot.archives, ())
                else:
                    self.assertEqual(snapshot.pending, ())
                    self.assertEqual([r["resolution"] for r in snapshot.archives], ["withdrawn_before_send"])

    def test_claim_resend_dispatch_flow_ledgers_every_commit_and_never_recalls(self):
        reward_a, reward_b = "rewardA", "rewardB"
        faces_a = ("faceA1", "faceA2")
        faces_b = ("faceB1", "faceB2")
        row_running = AssistRow("地产A", "召回", True, (1000, 200),
                                reward_a, faces_a)
        row_free = AssistRow("地产B", "协助", False, (1131, 213),
                             reward_b, faces_b)
        report = AssistReport(
            (AssistDone("地产A", reward_a, faces_a),), again_point=(809, 659))
        overview_before = AssistOverview(0, 2, (row_free,))
        overview_after_again = AssistOverview(
            1, 2, (row_running, row_free))
        overview_after_start = AssistOverview(
            2, 2, (row_running, AssistRow("地产B", "召回", True, (1131, 213),
                                           reward_b, faces_b)))
        team0 = AssistTeam(0, False, reward_b, (None, None), (1083, 659), True)
        team1 = AssistTeam(1, False, reward_b, ("faceB1", None), (1083, 659), True)
        team2 = AssistTeam(2, True, reward_b, faces_b, (1083, 659), True, True)
        state = {"page": "estate", "estate_state": CLAIMABLE,
                 "report": report, "overview": overview_before,
                 "team": team0, "cards": ((300, 150), (520, 340)),
                 "team_step": 0, "clicks": []}

        def on_click(session, x, y):
            page = state["page"]
            if page == "estate" and (x, y) == (1225, 107):
                state["_set_page"]("report")
            elif page == "report" and (x, y) == (809, 659):
                state["overview"] = overview_after_again
                state["_set_page"]("overview")
            elif page == "overview" and (x, y) == (1131, 213):
                state["team"] = team0
                state["_set_page"]("pick")
            elif page == "pick" and (x, y) in state["cards"]:
                state["team_step"] += 1
                state["team"] = team1 if state["team_step"] == 1 else team2
            elif page == "pick" and (x, y) == (1083, 659):
                state["overview"] = overview_after_start
                state["_set_page"]("overview")

        state["on_click"] = on_click
        runner, session = self.make_assist(state)
        report_obj = runner.run()
        self.assertEqual(report_obj.outcome, "completed", report_obj.reason)
        self.assertEqual(report_obj.sections, {"assist": "claimed"})
        self.assertTrue(report_obj.claim_confirmed)
        self.assertTrue(report_obj.returned_home)
        self.assertEqual(state.get("claims", []), [])
        self.assertEqual(self.ledger.snapshot().confirmed_count("daily_estate_assist"), 3)
        self.assertEqual(self.ledger.snapshot().pending, ())
        clicks = state["clicks"]
        self.assertEqual(clicks[0], (1225, 107))
        self.assertEqual(clicks[1], (809, 659))
        self.assertIn((1131, 213), clicks)
        self.assertIn((1083, 659), clicks)
        # Row 地产A is running (召回) and its button must never be clicked.
        self.assertNotIn((1000, 200), clicks)
        self.assertNotIn((1131, 213), clicks[-1:])

    def test_failed_again_receipt_keeps_pending_and_never_retries(self):
        reward_a = "rewardA"
        faces_a = ("faceA1", "faceA2")
        report = AssistReport(
            (AssistDone("地产A", reward_a, faces_a),), again_point=(809, 659))
        # After 一键协助 the row is NOT running, so the receipt is unconfirmed.
        wrong_overview = AssistOverview(
            1, 2, (AssistRow("地产A", "协助", False, (1000, 200), reward_a, faces_a),))
        state = {"page": "estate", "estate_state": CLAIMABLE,
                 "report": report, "overview": wrong_overview,
                 "team": None, "cards": (), "clicks": []}

        def on_click(session, x, y):
            page = state["page"]
            if page == "estate" and (x, y) == (1225, 107):
                state["_set_page"]("report")
            elif page == "report" and (x, y) == (809, 659):
                state["_set_page"]("overview")

        state["on_click"] = on_click
        runner, session = self.make_assist(state)
        report_obj = runner.run()
        self.assertEqual(report_obj.sections, {"assist": "failed"})
        self.assertEqual(state["clicks"].count((809, 659)), 1)
        self.assertEqual(state["clicks"].count((1225, 107)), 1)
        self.assertEqual(session.keys, [])
        pending = self.ledger.snapshot().pending
        self.assertEqual([p["kind"] for p in pending], ["daily_estate_assist"])
        self.assertEqual(self.ledger.snapshot().confirmed_count("daily_estate_assist"), 1)

    def test_free_estate_without_cards_stops_without_clicking_recall(self):
        row_running = AssistRow("地产A", "召回", True, (1000, 200), "rA", ("a1", "a2"))
        row_free = AssistRow("地产B", "协助", False, (1131, 213), "rB", ("b1", "b2"))
        overview = AssistOverview(1, 2, (row_running, row_free))
        team = AssistTeam(0, False, "rB", (None, None), (1083, 659), True)
        state = {"page": "estate", "estate_state": FREE,
                 "overview": overview, "team": team, "cards": (), "clicks": []}

        def on_click(session, x, y):
            if state["page"] == "estate" and (x, y) == (1225, 107):
                state["_set_page"]("overview")
            elif state["page"] == "overview" and (x, y) == (1131, 213):
                state["_set_page"]("pick")

        state["on_click"] = on_click
        runner, session = self.make_assist(state)
        report_obj = runner.run()
        self.assertEqual(report_obj.sections, {"assist": "failed"})
        self.assertNotIn((1000, 200), state["clicks"])
        self.assertNotIn((1083, 659), state["clicks"])
        self.assertEqual(self.ledger.snapshot().pending, ())


class TopupStubReader(DailyTopupReader):
    def __init__(self, state):
        super().__init__(task=None)
        self.state = state

    def tasks(self, image):
        return self.state.get("tasks") if self.state.get("phase") == "roam" else None

    def in_bag(self, image):
        return bool(self.state.get("in_bag"))

    def choose_food(self, image):
        return self.state.get("choice", FoodChoice("unknown"))

    def food_details(self, image, choice):
        return self.state.get("food") if choice.marked else None

    def food_dialog(self, image, food):
        return self.state.get("dialog")

    def spent_one(self, image, choice):
        return bool(self.state.get("spent"))


class TestDailyTopupRunner(ExtrasRunnerBase):
    def make_topup(self, state, sections, coffee_hook=None, **runner_kwargs):
        clock = FakeClock()

        def on_press(session, key):
            if key in ("esc", "back"):
                state["phase"] = "world"
                session.frame = world()

        def on_click(session, x, y):
            state.setdefault("clicks", []).append((x, y))
            handler = state.get("on_click")
            if handler:
                handler(session, x, y)

        session = FakeSession(roam(), on_click, on_press)
        session.sleep = clock.sleep
        runner = DailyTopupRunner(
            session, reader=TopupStubReader(state), stability_timeout=1.5,
            poll=.2, sections=sections, clock=clock, ledger=self.ledger,
            report_unselected=False, navigation_timeout=8.0,
            coffee_hook=coffee_hook, **runner_kwargs)
        return runner, session

    def test_consumable_gate_not_needed_when_activity_or_energy_or_task_done(self):
        for tasks in (
            TopupTasks(100, 50, 0, 0, (1027, 300)),
            TopupTasks(40, 150, 0, 0, (1027, 300)),
            TopupTasks(40, 50, 0, 1, (1027, 300)),
        ):
            state = {"phase": "roam", "tasks": tasks, "in_bag": False}
            runner, session = self.make_topup(state, ["consumable_topup"])
            report = runner.run()
            self.assertEqual(report.sections, {"consumable_topup": "not_needed"}, tasks)
            self.assertEqual(state.get("clicks", []), [])
            self.assertEqual(self.ledger.snapshot().pending, ())

    def test_consumable_unknown_reading_fails_closed(self):
        state = {"phase": "roam", "tasks": TopupTasks(40, None, 0, 0, (1027, 300))}
        runner, session = self.make_topup(state, ["consumable_topup"])
        report = runner.run()
        self.assertEqual(report.sections, {"consumable_topup": "failed"})
        self.assertEqual(state.get("clicks", []), [])
        self.assertIn("未知", report.reason)

    def test_consumable_uses_one_green_item_confirms_dialog_and_verifies_stack(self):
        state = {"phase": "roam", "tasks": TopupTasks(40, 50, 10, 0, (1027, 300)),
                 "in_bag": False, "choice": FoodChoice("unknown"),
                 "food": "咖啡豆", "dialog": None, "spent": False}

        def on_click(session, x, y):
            if (x, y) == (1027, 300):
                state["phase"] = "bag"
                state["in_bag"] = True
                state["choice"] = FoodChoice("ready", 100, 200, 5, False, 1)
                session.frame = blank()
            elif (x, y) == (100, 200):
                state["choice"] = FoodChoice("ready", 100, 200, 5, True, 1)
            elif (x, y) == USE_POINT:
                state["use_clicks"] = state.get("use_clicks", 0) + 1
                state["dialog"] = ((500, 470), (760, 470))
            elif (x, y) == (760, 470):
                state["dialog"] = None
                state["choice"] = FoodChoice("ready", 100, 200, 4, True, 1)
                state["spent"] = True

        state["on_click"] = on_click
        runner, session = self.make_topup(state, ["consumable_topup"])
        report = runner.run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.sections, {"consumable_topup": "claimed"})
        self.assertTrue(report.claim_confirmed)
        self.assertEqual(state.get("use_clicks"), 1)
        self.assertEqual(state["clicks"].count((760, 470)), 1)
        self.assertEqual(state["clicks"].count(USE_POINT), 1)
        snap = self.ledger.snapshot()
        self.assertEqual(snap.confirmed_count("daily_topup_item"), 1)
        self.assertEqual(snap.pending, ())

    def test_consumable_immediate_use_without_dialog_is_verified_by_inventory(self):
        state = {"phase": "roam", "tasks": TopupTasks(40, 50, 10, 0, (1027, 300)),
                 "in_bag": False, "choice": FoodChoice("unknown"),
                 "food": "咖啡豆", "dialog": None, "spent": False}

        def on_click(session, x, y):
            if (x, y) == (1027, 300):
                state["phase"] = "bag"
                state["in_bag"] = True
                state["choice"] = FoodChoice("ready", 100, 200, 5, True, 1)
                session.frame = blank()
            elif (x, y) == USE_POINT:
                state["choice"] = FoodChoice("ready", 100, 200, 4, True, 1)
                state["spent"] = True

        state["on_click"] = on_click
        runner, session = self.make_topup(state, ["consumable_topup"])
        report = runner.run()
        self.assertEqual(report.sections, {"consumable_topup": "claimed"})
        self.assertEqual(state["clicks"], [(1027, 300), USE_POINT])
        self.assertEqual(self.ledger.snapshot().confirmed_count("daily_topup_item"), 1)

    def test_consumable_dialog_with_extra_wording_or_no_decrease_keeps_pending(self):
        state = {"phase": "roam", "tasks": TopupTasks(40, 50, 10, 0, (1027, 300)),
                 "in_bag": False, "choice": FoodChoice("unknown"),
                 "food": "咖啡豆", "dialog": None, "spent": False}

        def on_click(session, x, y):
            if (x, y) == (1027, 300):
                state["phase"] = "bag"
                state["in_bag"] = True
                state["choice"] = FoodChoice("ready", 100, 200, 5, True, 1)
                session.frame = blank()
            elif (x, y) == USE_POINT:
                # No dialog, no stock decrease: an unconfirmed receipt.
                pass

        state["on_click"] = on_click
        runner, session = self.make_topup(state, ["consumable_topup"])
        report = runner.run()
        self.assertEqual(report.sections, {"consumable_topup": "failed"})
        self.assertEqual(state["clicks"].count(USE_POINT), 1)
        snap = self.ledger.snapshot()
        self.assertEqual([p["kind"] for p in snap.pending], ["daily_topup_item"])

    def test_coffee_gate_and_once_only_hook(self):
        seen = []

        def hook(task_state):
            seen.append(task_state)
            return True

        state = {"phase": "roam", "tasks": TopupTasks(40, 50, 0, 0, (1027, 300)),
                 "in_bag": False}
        runner, session = self.make_topup(state, ["coffee_topup"], coffee_hook=hook)
        report = runner.run()
        self.assertEqual(report.outcome, "completed", report.reason)
        self.assertEqual(report.sections, {"coffee_topup": "claimed"})
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].leisure, 0)
        self.assertEqual(seen[0].energy, 50)
        self.assertEqual(seen[0].target_cost, 30)

        for tasks in (
            TopupTasks(99, 50, 10, 0, None),
            TopupTasks(40, 150, 0, 0, None),
            TopupTasks(100, 50, 0, 0, None),
        ):
            seen.clear()
            state = {"phase": "roam", "tasks": tasks, "in_bag": False}
            runner, session = self.make_topup(state, ["coffee_topup"], coffee_hook=hook)
            report = runner.run()
            self.assertEqual(report.sections, {"coffee_topup": "not_needed"}, tasks)
            self.assertEqual(seen, [])

    def test_coffee_target_cost_follows_remaining_activity_and_budget(self):
        seen = []
        state = {"phase": "roam", "tasks": TopupTasks(76, 50, 0, 0, (1027, 300))}
        runner, session = self.make_topup(
            state, ["coffee_topup"],
            coffee_hook=lambda item: seen.append(item) or True,
            peak_budget=24)
        report = runner.run()
        self.assertEqual(report.sections, {"coffee_topup": "claimed"})
        self.assertEqual(seen[0].target_cost, 24)

        seen.clear()
        state = {"phase": "roam", "tasks": TopupTasks(76, 50, 0, 0, (1027, 300))}
        runner, session = self.make_topup(
            state, ["coffee_topup"],
            coffee_hook=lambda item: seen.append(item) or True,
            peak_budget=18)
        report = runner.run()
        self.assertEqual(report.sections, {"coffee_topup": "claimed"})
        self.assertEqual(seen[0].target_cost, 18)

    def test_coffee_budget_below_minimum_stops_without_hook_or_click(self):
        seen = []
        state = {"phase": "roam", "tasks": TopupTasks(40, 50, 0, 0, None)}
        runner, session = self.make_topup(
            state, ["coffee_topup"],
            coffee_hook=lambda item: seen.append(item) or True,
            peak_budget=8)
        report = runner.run()
        self.assertEqual(report.sections, {"coffee_topup": "failed"})
        self.assertIn("预算", report.reason)
        self.assertEqual(seen, [])
        self.assertEqual(state.get("clicks", []), [])
        self.assertEqual(self.ledger.snapshot().pending, ())

    def test_coffee_unknown_leisure_fails_without_hook(self):
        seen = []
        state = {"phase": "roam", "tasks": TopupTasks(40, 50, None, 0, None)}
        runner, session = self.make_topup(
            state, ["coffee_topup"], coffee_hook=lambda s: seen.append(s) or True)
        report = runner.run()
        self.assertEqual(report.sections, {"coffee_topup": "failed"})
        self.assertEqual(seen, [])
        self.assertEqual(state.get("clicks", []), [])

    def test_coffee_pending_record_blocks_before_any_input(self):
        record = self.ledger.begin("daily_topup_coffee", task="AutoDailyTask",
                                   detail={"mode": "peak"}, group="daily_topup_coffee")
        self.ledger.mark_dispatched(record["id"])
        seen = []
        state = {"phase": "roam", "tasks": TopupTasks(40, 50, 0, 0, None)}
        runner, session = self.make_topup(
            state, ["coffee_topup"], coffee_hook=lambda s: seen.append(s) or True)
        report = runner.run()
        self.assertEqual(seen, [])
        self.assertEqual(report.sections, {"coffee_topup": "blocked"})
        self.assertEqual(state.get("clicks", []), [])
        self.assertEqual(len(self.ledger.snapshot().pending), 1)

    def test_coffee_launch_uses_single_claim_budget_and_peak_mode(self):
        from src.daily_topup import DailyTopupRunner, TopupTasks
        created = {}

        class FakeCoffeeSession:
            def __init__(self, task):
                self.task = task
                self.closed = False
            def close(self):
                self.closed = True

        class FakeEngine:
            def __init__(self, session, return_after_claim=False):
                self.session = session
                self.return_after_claim = return_after_claim
                self.claim_budget = None
                created["engine"] = self
            def run(self, mode):
                created["mode"] = mode
                assert self.claim_budget.limit == 1
                assert self.claim_budget.remaining == 1
                assert self.claim_budget.group == "daily_topup_coffee"
                self.claim_budget.dispatch(lambda: None, kind="coffee", mode="peak")
                self.claim_budget.received()

        task = SimpleNamespace(record_settled=Mock(), name="task")
        session = Mock(task=task)
        reader = TopupStubReader({})
        runner = DailyTopupRunner(session, reader=reader, sections=["coffee_topup"],
                                  ledger=self.ledger, report_unselected=False)
        ensured = []
        left = []
        with patch("src.daily_topup.CoffeeSession", FakeCoffeeSession), \
                patch("src.daily_topup.CoffeeEngine", FakeEngine), \
                patch("src.daily_topup.ensure_ready",
                      side_effect=lambda mode, s: ensured.append(mode)), \
                patch("src.daily_topup.leave_workshop",
                      side_effect=lambda t: left.append(t) or SimpleNamespace(
                          returned_home=True, reason="")):
            result = runner._launch_peak_coffee(
                TopupTasks(40, 50, 0, None))
        self.assertTrue(result)
        self.assertEqual(created["mode"], "Peak")
        self.assertTrue(created["engine"].return_after_claim)
        self.assertTrue(created["engine"].session.closed)
        self.assertEqual(ensured, ["coffee"])
        self.assertEqual(left, [task])
        schema = self.ledger.snapshot()
        self.assertEqual(schema.confirmed_count("coffee"), 1)
        self.assertEqual(schema.pending, ())
        task.record_settled.assert_called_once_with(1, "activity_reward")


if __name__ == "__main__":
    unittest.main()
