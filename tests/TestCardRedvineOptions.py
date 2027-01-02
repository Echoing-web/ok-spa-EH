"""Offline coverage for the selectable Redvine strategies and options.

Everything here is pure decision logic or a scripted fake session: no game
window, real OCR model, pointer or keyboard input is used.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock
from unittest.mock import patch

import numpy as np

from src.cardgame import advise, decision, es_value, highscore, market, pilot, policies, runner, shop
from src.cardgame.runner import CardGameExit, CardGameRunner, FIX
from src.tasks.AutoCardGameTask import AutoCardGameTask


_ZERO_FRAME = np.zeros((1080, 1920, 3), dtype=np.uint8)


def L(text, cx=500, cy=500):
    return {"t": text, "x": cx - 20, "y": cy - 12, "cx": cx, "cy": cy}


def page(lines=(), on_click=None):
    return {"lines": list(lines), "on_click": on_click}


def hand_cards(cards):
    return [
        {"card": card, "rank_conf": 0.99, "suit_conf": 0.99,
         "x": 600 + 80 * i, "y": 900, "selected": False}
        for i, card in enumerate(cards)
    ]


class FakeSession:
    def __init__(self, lines=(), state_dir=None):
        self.state_dir = state_dir
        self.frame = _ZERO_FRAME
        self.clock = 0.0
        self.clicks = []
        self.drags = []
        self.sleeps = []
        self.logs = []
        self.screens = 0
        self.screen_script = []
        self.current = page(lines)

    def set_page(self, value, on_click=None):
        self.current = value if isinstance(value, dict) else page(value, on_click)

    def screen(self):
        self.screens += 1
        if self.screen_script:
            item = self.screen_script.pop(0)
            if isinstance(item, BaseException):
                raise item
            if callable(item):
                return item()
        return self.frame

    def ocr(self, frame):
        if isinstance(frame, np.ndarray) and frame.shape == (1080, 1920, 3):
            return [dict(item) for item in self.current["lines"]]
        return []

    def click(self, x, y, delay=0.7):
        self.clicks.append((x, y, delay))
        self.clock += delay
        handler = self.current.get("on_click")
        if handler is not None:
            handler(self, x, y)

    def drag(self, x1, y1, x2, y2, duration=0.6, settle_time=0.15):
        self.drags.append((x1, y1, x2, y2, duration, settle_time))
        self.clock += settle_time

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.clock += seconds

    def now(self):
        return self.clock

    def log(self, *args):
        self.logs.append(" ".join(str(arg) for arg in args))

    def save(self, frame, tag):
        pass

    def texts(self):
        return "\n".join(self.logs)


class StrategyRoutingTests(unittest.TestCase):
    def test_every_config_strategy_routes_to_a_real_policy(self):
        cards = ["2M", "3S", "4R", "5F", "7M", "8S", "9R", "TM"]
        state = {"levels": {}, "knowers": [], "seen": [], "plays": 3, "disc": 3}
        with mock.patch.object(policies, "flush_choice", return_value=("flush", [], {})) as flush, \
                mock.patch.object(policies, "smart_choice", return_value=("smart", [], {})) as smart, \
                mock.patch.object(policies, "original_choice", return_value=("original", [], {})) as original, \
                mock.patch.object(policies, "growth_choice", return_value=("growth", [], {})) as growth, \
                mock.patch.object(highscore, "choose", return_value=("highscore", [], {})) as high, \
                mock.patch.object(decision.es_play, "choose", return_value=("es", [], {})) as es:
            self.assertEqual(decision.choose_play(cards, state, 50, strategy="Flush Priority")[0], "flush")
            self.assertEqual(decision.choose_play(cards, state, 50, strategy="Smart Speedrun")[0], "smart")
            self.assertEqual(decision.choose_play(cards, state, 50, strategy="Classic Value")[0], "original")
            self.assertEqual(decision.choose_play(cards, state, 50, strategy="Orphan Growth")[0], "growth")
            self.assertEqual(decision.choose_play(cards, state, 50, strategy="High Score")[0], "highscore")
            self.assertEqual(decision.choose_play(cards, state, 50, strategy="E_s")[0], "es")
        for patched in (flush, smart, original, growth, high, es):
            self.assertEqual(patched.call_count, 1)
        # Aliases and the legacy enhanced switch still resolve deterministically.
        self.assertEqual(decision.normalize_strategy("同色优先"), decision.FLUSH)
        self.assertEqual(decision.normalize_strategy("综合速通"), decision.SMART)
        self.assertEqual(decision.normalize_strategy("原版估分"), decision.ORIGINAL)
        self.assertEqual(decision.normalize_strategy("孤行成长流"), decision.GROWTH)
        self.assertEqual(decision.normalize_strategy("高分稳过"), decision.HIGH_SCORE)
        self.assertEqual(decision.normalize_strategy("Classic", True), decision.ES)
        with self.assertRaises(ValueError):
            decision.normalize_strategy("nonexistent")

    def test_shop_mode_uses_es_and_highscore_but_not_other_policies(self):
        for strategy in ("E_s", "High Score"):
            self.assertEqual(decision.shop_mode(False, "3/14", strategy=strategy), decision.ES)
        for strategy in ("Flush Priority", "Smart Speedrun",
                         "Classic Value", "Orphan Growth"):
            self.assertEqual(decision.shop_mode(True, "3/14", strategy=strategy), decision.CLASSIC)
        # Classic plus the legacy switch still opts into E_s for compatibility.
        self.assertEqual(decision.shop_mode(True, "3/14", strategy="Classic"), decision.ES)
        self.assertEqual(decision.shop_mode(False, "14/14", strategy="High Score"), decision.CLASSIC)

    def test_new_policies_return_valid_actions_and_growth_prefers_lone_crown_hand(self):
        state = {"levels": {}, "knowers": [], "seen": [], "plays": 3, "disc": 3}
        cards = ["2M", "3S", "4R", "5F", "7M", "8S", "9R", "TF"]
        for strategy in ("classic", "es", "flush", "smart", "original", "highscore"):
            action, positions, best = decision.choose_play(cards, dict(state), 120, strategy=strategy)
            self.assertIn(action, ("play", "discard"))
            self.assertTrue(positions)
            self.assertIn("分数", best)

        growth_state = dict(state, knowers=[{"id": "named", "name": "孤行之冠"}])
        action, positions, best = policies.growth_choice(cards, growth_state, 900)
        self.assertTrue(action in ("play", "discard"))
        self.assertTrue(best["分数"] > 0)

    def test_new_knower_scoring_and_market_rules(self):
        state = {"levels": {}, "knowers": [], "seen": []}
        base = advise.evaluate(["JM"], state)
        self.assertEqual(
            advise.evaluate(["JM"], dict(state, knowers=[{"id": "x", "name": "孤行之冠"}]))["可信度"],
            base["可信度"] + 5)
        self.assertEqual(
            advise.evaluate(["JM", "2M"], dict(state, knowers=[{"id": "x", "name": "孤行之冠"}]))["可信度"],
            base["可信度"] + 9)
        self.assertEqual(
            advise.evaluate(["JM", "2M"], dict(state, knowers=[{"id": "x", "name": "稳定结构"}]))["可信度"],
            base["可信度"])
        self.assertEqual(
            advise.evaluate(["JM", "2M", "3M"],
                            dict(state, knowers=[{"id": "x", "name": "稳定结构"}]))["可信度"],
            base["可信度"] + 10)
        trust = dict(state, levels={"同族": [65, 5]})
        self.assertEqual(
            advise.evaluate(["JM"], dict(trust, knowers=[{"id": "x", "name": "公信之冠"}]))["可信度"],
            base["可信度"] + 20)  # 9 base types + one upgraded step, doubled
        odd_base = advise.evaluate(["3M"], state)["传闻"]
        self.assertEqual(
            advise.evaluate(["3M"], dict(state, knowers=[{"id": "x", "name": "奇巧之冠"}]))["传闻"],
            odd_base + 31)
        with_face = dict(state, knowers=[
            {"id": "x", "name": "首秀"}, {"id": "y", "name": "群像"}])
        self.assertEqual(
            advise.evaluate(["2M"], with_face)["可信度"],
            advise.evaluate(["2M"], dict(state, knowers=[{"id": "x", "name": "首秀"}]))["可信度"] + 6)
        self.assertTrue(market.matches_effect("群像", "所有传闻均视为人物传闻"))
        self.assertFalse(market.matches_effect("群像", "其他效果"))
        self.assertFalse(market.compatible("辐射", {"孤行之冠"}))
        self.assertTrue(market.compatible("辐射", {"加冕"}))
        self.assertIs(market.weights_for("growth"), market.GROWTH_WEIGHTS)
        self.assertIsNone(market.weights_for("classic"))

    def test_value_shop_refresh_switch_is_respected(self):
        st = {
            "levels": {}, "knowers": [], "seen": [], "slots": 6,
            "max_plays": 3, "max_disc": 3, "base_hand": 8,
            "played": {}, "cur_round": "1/14",
        }
        policy = es_value.ValueShop(st, 100, 0, es_value.TARGETS)
        items = [None, None, None]
        self.assertEqual(policy.choose(items, 0, allow_refresh=False), ("leave", None, None))
        # With refresh allowed and no offers, the valuation policy can reroll.
        self.assertEqual(policy.choose(items, 0, allow_refresh=True), ("reroll", None, None))


class RunnerOptionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.s = FakeSession(state_dir=self._tmp.name)
        self.r = CardGameRunner(self.s, state_dir=self._tmp.name)

    def test_constructor_normalizes_and_validates_options(self):
        r = CardGameRunner(
            self.s, strategy="High Score", difficulty="VIII", character="Gratia",
            progression_mode="Single", runs=3, max_losses=6,
            shop_enabled=False, refresh_shop=False,
            auto_switch_role=False, continue_after_claim=False, speed_up=True,
            reorder_informants=True, skip_cleared=False, finale_mode="Finale",
            total_timeout=30,
        )
        self.assertEqual(r.strategy_name, decision.HIGH_SCORE)
        self.assertEqual(r.difficulty, 8)
        self.assertEqual(r.character, "库拉蒂")
        self.assertEqual(r.progression_mode, "single")
        self.assertEqual(r.runs, 3)
        self.assertFalse(r.allow_sell)
        self.assertEqual(r.finale_mode, "finale")
        with self.assertRaises(ValueError):
            CardGameRunner(self.s, difficulty="IX")
        with self.assertRaises(ValueError):
            CardGameRunner(self.s, character="Nobody")
        with self.assertRaises(ValueError):
            CardGameRunner(self.s, progression_mode="endless")
        with self.assertRaises(ValueError):
            CardGameRunner(self.s, finale_mode="something")
        with self.assertRaises(ValueError):
            CardGameRunner(self.s, runs=0)
        with self.assertRaises(ValueError):
            CardGameRunner(self.s, total_timeout=-1)
        with self.assertRaises(ValueError):
            CardGameRunner(self.s, advice_only="yes")
        with self.assertRaises(ValueError):
            CardGameRunner(self.s, strategy="unknown")

    def test_advice_mode_logs_suggestions_and_never_clicks_or_dismisses_popups(self):
        r = CardGameRunner(self.s, advice_only=True, total_timeout=0.2, state_dir=self._tmp.name)
        self.s.set_page([
            L("回合1/14", 300, 100), L("对方 100"), L("出牌 3"), L("弃牌 3"),
        ])
        with mock.patch.object(r, "_hand", return_value=(None, hand_cards(["2M", "3S", "4R"]))), \
                mock.patch.object(r, "_num", side_effect=[50, 100]):
            self.assertEqual(r.run(), "advice")
        self.assertEqual(self.s.clicks, [])
        self.assertIn("建议[Classic]", self.s.texts())
        self.assertNotIn("出牌 位置", "".join([]))

        # A tutorial popup is logged and left untouched as well.
        tutorial = FakeSession([L("红藤秘弈教学", 900, 300), L("确定", 960, 1000)],
                               state_dir=self._tmp.name)
        r2 = CardGameRunner(tutorial, advice_only=True, total_timeout=0.2,
                            state_dir=self._tmp.name)
        self.assertEqual(r2.run(), "advice")
        self.assertEqual(tutorial.clicks, [])
        self.assertIn("保持原样", tutorial.texts())

    def test_advice_mode_uses_selected_strategy(self):
        s = FakeSession([L("回合1/14"), L("对方 100"), L("出牌 3"), L("弃牌 3")],
                        state_dir=self._tmp.name)
        r = CardGameRunner(s, advice_only=True, strategy="High Score",
                           total_timeout=0.2, state_dir=self._tmp.name)
        with mock.patch.object(r, "_hand", return_value=(None, hand_cards(["2M", "3S", "4R"]))), \
                mock.patch.object(r, "_num", side_effect=[50, 100]):
            self.assertEqual(r.run(), "advice")
        self.assertIn("建议[High Score]", s.texts())
        self.assertEqual(s.clicks, [])

    def test_difficulty_selection_uses_progress_and_verifies_click(self):
        r = CardGameRunner(self.s, difficulty="Auto Max", state_dir=self._tmp.name)
        r._cleared_progress = (1, 3)
        second = page([L("难度：II", 300, 200)])
        first = page([L("难度：I", 300, 200)])
        first["on_click"] = lambda fake, x, y: fake.set_page(second) if (x, y) == (158.0, 288.0) else None
        self.s.set_page(first)
        ls = self.s.current["lines"]
        lines = r._select_difficulty(ls, "难度：I")
        self.assertEqual(self.s.clicks, [(158.0, 288.0, 0.2)])
        self.assertEqual(runner._selected_difficulty("|".join(x["t"] for x in lines)), 2)

    def test_difficulty_explicit_selected_does_not_click_and_unlocked_failure_stops(self):
        page2 = page([L("难度：II", 300, 200), L("开始竞秘", 1500, 900)])
        self.s.set_page(page2)
        r = CardGameRunner(self.s, difficulty="II", state_dir=self._tmp.name)
        r._select_difficulty(page2["lines"], "难度：II")
        self.assertEqual(self.s.clicks, [])

        locked = page([L("未解锁", 500, 300)])
        start = page([L("难度：I", 300, 200)])
        start["on_click"] = lambda fake, x, y: fake.set_page(locked)
        s = FakeSession([start["lines"]], state_dir=self._tmp.name)
        s.set_page(start)
        rr = CardGameRunner(s, difficulty="VIII", state_dir=self._tmp.name)
        with self.assertRaisesRegex(CardGameExit, "未解锁"):
            rr._select_difficulty(start["lines"], "难度：I")

    def test_difficulty_ocr_confusions_and_split_boxes(self):
        cases = [
            ("难度Ⅰ", 1),
            ("难度Ⅱ", 2),
            ("难度Ⅲ", 3),
            ("难度Ⅳ", 4),
            ("难度Ⅴ", 5),
            ("难度Ⅵ", 6),
            ("难度Ⅶ", 7),
            ("难度Ⅷ", 8),
            ("难度11", 2),
            ("难度ll", 2),
            ("难度Il", 2),
            ("难度lI", 2),
            ("难度||", 2),
            ("难度111", 3),
            ("难度lll", 3),
            ("难度|||", 3),
            ("难度 1V", 4),
            ("难度 V1", 6),
            ("难度 Vll", 7),
            ("难度 V111", 8),
            ("难度：I|开始竞秘", 1),
            ("难度：II|开始竞秘", 2),
            ("难度|II", 2),
            ("难度：|11", 2),
            ("难度|公共休息室", 2),
            ("难度：IX", None),
            ("难度：10", None),
            ("门外人大厅|公共休息室|静默廊道", None),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(runner._selected_difficulty(text), expected)

        # 相邻 OCR 框：难度与罗马数字/混淆字符/关卡名分框
        split_cases = [
            ([L("难度", 1460, 157), L("II", 1525, 157)], 2),
            ([L("难度：", 1460, 157), L("11", 1525, 157)], 2),
            ([L("难度", 1460, 157), L("||", 1525, 157)], 2),
            ([L("难度", 1460, 157), L("Ⅲ", 1525, 157)], 3),
            ([L("难度", 1460, 157), L("公共休息室", 1580, 157)], 2),
            # 单框内 OCR 竖线混淆
            ([L("难度 ||", 1492, 157)], 2),
            ([L("难度 I|", 1492, 157)], 2),
            ([L("难度 |", 1492, 157)], 1),
        ]
        for lines, expected in split_cases:
            with self.subTest(lines=[x["t"] for x in lines]):
                self.assertEqual(
                    runner._selected_difficulty(runner._text(lines), lines),
                    expected,
                )

    def test_difficulty_detail_area_wins_over_left_list_and_unicode_noise(self):
        lines = [
            L("门外人大厅", 190, 200),
            L("公共休息室", 190, 320),
            L("静默廊道", 190, 440),
            L("未解锁", 190, 440),
            L("难度：", 1460, 157),
            L("Ⅲ", 1525, 157),
            L("静默廊道", 1620, 240),
        ]
        self.assertEqual(
            runner._selected_difficulty(runner._text(lines), lines),
            3,
        )

        # Ambiguous left-side names alone never stand in for the right detail.
        left_only = lines[:4]
        self.assertIsNone(
            runner._selected_difficulty(runner._text(left_only), left_only),
        )

    def test_difficulty_dynamic_point_and_no_change_stop(self):
        r = CardGameRunner(self.s, difficulty="II", state_dir=self._tmp.name)
        custom_lines = [
            L("红藤秘弈", 145, 49),
            L("关卡选择", 159, 76),
            L("门外人大厅", 215, 220),
            L("公共休息室", 218, 355),
            L("静默廊道", 220, 490),
            L("难度I", 1492, 157),
        ]
        self.assertEqual(r._difficulty_point(2, custom_lines), (218, 355))
        # 无匹配时回退到硬编码坐标
        self.assertEqual(r._difficulty_point(2), (158, 288))
        # 仅标签/罗马数字框也能定位
        label_lines = [L("难度：Ⅱ", 205, 340), L("II", 205, 340)]
        self.assertEqual(r._difficulty_point(2, label_lines), (205, 340))
        roman_lines = [L("11", 210, 345)]
        self.assertEqual(r._difficulty_point(2, roman_lines), (210, 345))
        # 单独的“1”不误匹配成罗马 I
        self.assertEqual(r._difficulty_point(1, [L("1", 210, 220)]), (158, 177))

        # 点击后画面无变化：有界重试 2 次并安全报错，不死循环
        stuck = page(custom_lines)
        self.s.set_page(stuck)
        with self.assertRaisesRegex(CardGameExit, "画面未变化"):
            r._select_difficulty(custom_lines, runner._text(custom_lines))
        self.assertEqual(self.s.clicks, [(218.0, 355.0, 0.2), (218.0, 355.0, 0.2)])

        # 左侧有多个关卡名导致无法识别当前选中时，若左侧存在目标框仍应主动点选第 2 关
        s2 = FakeSession(state_dir=self._tmp.name)
        r2 = CardGameRunner(s2, difficulty="Auto Max", state_dir=self._tmp.name)
        r2._cleared_progress = (1, 3)
        ambiguous = [
            L("门外人大厅", 215, 220),
            L("公共休息室", 218, 355),
            L("静默廊道", 220, 490),
        ]
        confirmed_l2 = page(ambiguous + [L("难度", 1460, 157), L("II", 1525, 157)])
        ambiguous_page = page(
            ambiguous,
            on_click=lambda fake, x, y: fake.set_page(confirmed_l2) if (x, y) == (218.0, 355.0) else None,
        )
        s2.set_page(ambiguous_page)
        out = r2._select_difficulty(ambiguous, runner._text(ambiguous))
        self.assertEqual(s2.clicks, [(218.0, 355.0, 0.2)])
        self.assertEqual(runner._selected_difficulty(runner._text(out), out), 2)

    def test_character_selection_cycles_to_requested_character(self):
        second = page([L("库拉蒂", 300, 200), L("挑战", 1600, 900)])
        first = page([L("红蔷薇", 300, 200), L("挑战", 1600, 900)])
        first["on_click"] = lambda fake, x, y: fake.set_page(second) \
            if (x, y) == FIX["右箭头"] else None
        self.s.set_page(first)
        r = CardGameRunner(self.s, character="Gratia", state_dir=self._tmp.name)
        text, lines = r._select_target_character(first["lines"], runner._text(first["lines"]))
        self.assertEqual(self.s.clicks, [(1844.0, 530.0, 1.65)])
        self.assertIn("库拉蒂", runner._text(lines))

    def test_character_cleared_options_and_progression_modes(self):
        cleared = page([L("挑战", 1600, 900), L("已通关 3/3", 500, 250)])
        state = {"losses": 0, "errors": 0, "last": None, "tried": False, "runs_done": 0}
        for kwargs in (
            {"auto_switch_role": False},
            {"progression_mode": "Climb Difficulties"},
            {"progression_mode": "Single"},
            {"stop_after_one": True},
        ):
            with self.subTest(kwargs=kwargs):
                s = FakeSession(cleared["lines"], state_dir=self._tmp.name)
                r = CardGameRunner(s, state_dir=self._tmp.name, **kwargs)
                with mock.patch.object(r, "_campaign_click") as click:
                    self.assertEqual(r._campaign_body(dict(state)), "character_cleared")
                click.assert_not_called()

        s = FakeSession(cleared["lines"], state_dir=self._tmp.name)
        r = CardGameRunner(s, skip_cleared=False, state_dir=self._tmp.name)
        with mock.patch.object(r, "_campaign_click") as click:
            self.assertIsNone(r._campaign_body(dict(state)))
        click.assert_called_once_with(1680, 950, 5, action="挑战", retry=True)

    def test_single_runs_and_continue_after_claim(self):
        done = page([L("重新挑战", 700, 900), L("退出", 900, 900)])
        self.s.set_page(done)
        r = CardGameRunner(self.s, progression_mode="Single", runs=2,
                           state_dir=self._tmp.name)
        state = {"losses": 0, "errors": 0, "last": "win", "tried": False, "runs_done": 0}
        with mock.patch.object(r, "_campaign_click") as click:
            self.assertIsNone(r._campaign_body(state))
            self.assertEqual(state["runs_done"], 1)
            click.assert_called_once()
            self.assertEqual(r._campaign_body(state), "runs_done")
            self.assertEqual(click.call_count, 1)

        r2 = CardGameRunner(self.s, continue_after_claim=False, state_dir=self._tmp.name)
        state2 = {"losses": 0, "errors": 0, "last": "win", "tried": False, "runs_done": 0}
        with mock.patch.object(r2, "_campaign_click") as click:
            self.assertEqual(r2._campaign_body(state2), "claim_done")
            click.assert_not_called()

    def test_finale_mode_clicks_red_vine_end_only_when_selected(self):
        def end_page():
            p = page([L("红藤尽头", 1219, 970), L("结算", 699, 969)])
            p["on_click"] = lambda fake, x, y: fake.set_page(page([L("加载中")]))
            return p

        for kwargs, expected, log in (
            ({"finale_mode": "Finale"}, (1219, 970, 0.0), "进入红藤之末"),
            ({"finale_mode": "Auto", "rewards": True}, (1219, 970, 0.0), "进入红藤之末"),
            ({"finale_mode": "Auto", "rewards": False}, (699, 969, 0.0), "点结算"),
            ({"finale_mode": "Tally"}, (699, 969, 0.0), "点结算"),
        ):
            with self.subTest(kwargs=kwargs):
                s = FakeSession(state_dir=self._tmp.name)
                s.set_page(end_page())
                r = CardGameRunner(s, mode="single", state_dir=self._tmp.name, **kwargs)
                # _campaign_click waits for the control to disappear and moves on.
                with mock.patch.object(r, "_campaign_click") as click:
                    state = {"losses": 0, "errors": 0, "last": None, "tried": False, "runs_done": 0}
                    returned = r._campaign_body(state)
                if "Finale" in str(kwargs) or (kwargs.get("finale_mode") == "Auto" and kwargs.get("rewards")):
                    self.assertEqual(returned, "finale")
                else:
                    self.assertIsNone(returned)
                click.assert_called_once()
                self.assertEqual(click.call_args.args[:2], tuple(expected[:2]))
                self.assertIn(log, s.texts())

        s = FakeSession(state_dir=self._tmp.name)
        s.set_page(page([L("红藤尽头", 400, 300), L("结算", 699, 969)]))
        r = CardGameRunner(s, finale_mode="Finale", state_dir=self._tmp.name)
        with self.assertRaisesRegex(CardGameExit, "未识别红藤尽头按钮"):
            r._campaign_body({"losses": 0, "errors": 0, "last": None, "tried": False, "runs_done": 0})
        self.assertEqual(s.clicks, [])

    def test_total_timeout_stops_campaign(self):
        r = CardGameRunner(self.s, total_timeout=1.0, state_dir=self._tmp.name)
        self.s.set_page([L("加载中")])

        def slow(state):
            self.s.sleep(1.5)
            return None

        with mock.patch.object(r, "_campaign_body", side_effect=slow):
            with self.assertRaisesRegex(CardGameExit, "总超时"):
                r.run()

    def test_shop_disabled_skips_trades_and_moves_on(self):
        self.s.set_page([L("桌边服务", 300, 300), L("下一回合", 1203, 967)])
        r = CardGameRunner(self.s, shop_enabled=False, state_dir=self._tmp.name)
        with mock.patch.object(r, "_look", return_value=self.s.current["lines"]):
            self.assertTrue(shop.CardGameShop(r).run(self.s.current["lines"]))
        self.assertEqual(self.s.clicks, [])
        self.assertIn("商店已关闭", self.s.texts())

    def test_speed_control_clicks_only_readable_slow_speed(self):
        next_page = page([L("2.0", 206, 57)])
        first = page([L("1.0", 206, 57)])
        first["on_click"] = lambda fake, x, y: fake.set_page(next_page) \
            if (x, y) == FIX["倍速"] else None
        self.s.set_page(first)
        r = CardGameRunner(self.s, speed_up=True, state_dir=self._tmp.name)
        lines = r._ensure_speed(first["lines"], "1/14")
        self.assertEqual(self.s.clicks, [(206.0, 57.0, 0.2)])
        self.assertEqual(runner.CardGameRunner._speed_value(lines), 2)

        unreadable = FakeSession([L("?", 206, 57)], state_dir=self._tmp.name)
        self.s.set_page(unreadable.current["lines"])
        r2 = CardGameRunner(unreadable, speed_up=True, state_dir=self._tmp.name)
        r2._ensure_speed(unreadable.current["lines"], "1/14")
        self.assertEqual(unreadable.clicks, [])

    def test_reorder_informants_drags_in_planned_order_once_per_round(self):
        knowers = [{"id": "named", "name": "加冕"}, {"id": "named", "name": "储君之冠"},
                   {"id": "named", "name": "偶合之冠"}]
        expected = policies.reorder_order(knowers)
        self.assertEqual(sorted(expected), [0, 1, 2])
        steps = policies.reorder_plan(knowers)
        self.assertEqual(steps, [(1, 0)])
        r = CardGameRunner(self.s, reorder_informants=True, state_dir=self._tmp.name)
        r.st["knowers"] = [dict(k) for k in knowers]
        r._maybe_reorder_knowers(1)
        self.assertEqual(len(self.s.drags), 1)
        self.assertEqual(self.s.drags[0][:4], (runner.INFORMANT_X, runner.INFORMANT_SLOT_Y[1],
                                               runner.INFORMANT_X, runner.INFORMANT_SLOT_Y[0]))
        self.assertEqual([k["name"] for k in r.st["knowers"]], [knowers[i]["name"] for i in expected])
        r._maybe_reorder_knowers(1)
        self.assertEqual(len(self.s.drags), 1)

    def test_resume_and_campaign_terminal_statuses(self):
        r = CardGameRunner(self.s, mode="campaign", state_dir=self._tmp.name)
        with mock.patch.object(r, "_campaign_body", return_value="runs_done"):
            self.assertEqual(r.run(), "runs_done")
        with mock.patch.object(r, "_campaign_body", return_value="claim_done"):
            self.assertEqual(r.run(), "claim_done")


    def test_skip_after_campaign_victory_counts_run_for_both_exit_paths(self):
        summary = page([
            L("竞秘成功", 960, 220), L("公共休息室8/8", 960, 320),
            L("点击空白处继续", 960, 900),
        ])
        reward_page = page([L("领取奖励", 840, 760), L("跳过", 706, 989)])
        done = page([L("重新挑战", 700, 900), L("退出", 900, 900)])
        lobby = page([L("红藤秘弈", 200, 80), L("挑战", 1600, 900), L("已通关2/8", 500, 250)])

        # Live v1.0.14 sequence: summary -> skip -> retry/exit must count 1 and stop.
        s1 = FakeSession(state_dir=self._tmp.name)
        r1 = CardGameRunner(s1, progression_mode="Single", runs=1,
                            rewards=False, state_dir=self._tmp.name)
        st1 = {"losses": 0, "errors": 0, "last": None, "tried": False, "runs_done": 0}
        with mock.patch.object(r1, "_campaign_click") as click:
            s1.set_page(summary)
            self.assertIsNone(r1._campaign_body(st1))
            self.assertEqual(st1["last"], "win")
            s1.set_page(reward_page)
            self.assertIsNone(r1._campaign_body(st1))
            self.assertTrue(st1.get("awaiting_post_skip"))
            s1.set_page(done)
            self.assertEqual(r1._campaign_body(st1), "runs_done")
            self.assertEqual(st1["runs_done"], 1)
            self.assertFalse(st1.get("awaiting_post_skip"))
            self.assertEqual(click.call_count, 2)  # continue + skip only; never exit

        # Direct skip -> lobby (no retry/exit receipt) must also count 1 and stop.
        s2 = FakeSession(state_dir=self._tmp.name)
        r2 = CardGameRunner(s2, progression_mode="Single", runs=1,
                            rewards=False, state_dir=self._tmp.name)
        st2 = {"losses": 0, "errors": 0, "last": None, "tried": False, "runs_done": 0}
        with mock.patch.object(r2, "_campaign_click") as click:
            s2.set_page(reward_page)
            self.assertIsNone(r2._campaign_body(st2))
            self.assertEqual(st2["last"], "win")
            s2.set_page(lobby)
            self.assertEqual(r2._campaign_body(st2), "runs_done")
            self.assertEqual(st2["runs_done"], 1)
            click.assert_called_once()  # skip only; never 挑战

        # runs=2 via retry/exit -> lobby must NOT double-count runs_done.
        s3 = FakeSession(state_dir=self._tmp.name)
        r3 = CardGameRunner(s3, progression_mode="Single", runs=2,
                            rewards=False, state_dir=self._tmp.name)
        st3 = {"losses": 0, "errors": 0, "last": None, "tried": False, "runs_done": 0}
        with mock.patch.object(r3, "_campaign_click") as click, \
                mock.patch.object(r3, "_sleep"):
            s3.set_page(summary)
            self.assertIsNone(r3._campaign_body(st3))
            s3.set_page(reward_page)
            self.assertIsNone(r3._campaign_body(st3))
            s3.set_page(done)
            self.assertIsNone(r3._campaign_body(st3))
            self.assertEqual(st3["runs_done"], 1)
            self.assertFalse(st3.get("awaiting_post_skip"))
            s3.set_page(lobby)
            self.assertIsNone(r3._campaign_body(st3))
            self.assertEqual(st3["runs_done"], 1)
            self.assertEqual(click.call_args.kwargs.get("action"), "挑战")

        # Fresh lobby (0 completed runs) starts run 1 normally; continue_after_claim=False stops on direct skip->lobby.
        s4 = FakeSession(lobby["lines"], state_dir=self._tmp.name)
        r4 = CardGameRunner(s4, progression_mode="Single", runs=1,
                            rewards=False, state_dir=self._tmp.name)
        st4 = {"losses": 0, "errors": 0, "last": None, "tried": False, "runs_done": 0}
        with mock.patch.object(r4, "_campaign_click") as click:
            self.assertIsNone(r4._campaign_body(st4))
            self.assertEqual(st4["runs_done"], 0)
            self.assertEqual(click.call_args.kwargs.get("action"), "挑战")

        s5 = FakeSession(state_dir=self._tmp.name)
        r5 = CardGameRunner(s5, continue_after_claim=False, rewards=False,
                            state_dir=self._tmp.name)
        st5 = {"losses": 0, "errors": 0, "last": None, "tried": False, "runs_done": 0}
        with mock.patch.object(r5, "_campaign_click") as click:
            s5.set_page(reward_page)
            self.assertIsNone(r5._campaign_body(st5))
            s5.set_page(lobby)
            self.assertEqual(r5._campaign_body(st5), "claim_done")
            click.assert_called_once()  # skip only

        # Climb All Characters continues after skip -> lobby without stopping early.
        s6 = FakeSession(state_dir=self._tmp.name)
        r6 = CardGameRunner(s6, progression_mode="Climb All Characters",
                            continue_after_claim=True, rewards=False,
                            state_dir=self._tmp.name)
        st6 = {"losses": 0, "errors": 0, "last": None, "tried": False, "runs_done": 0}
        with mock.patch.object(r6, "_campaign_click") as click, \
                mock.patch.object(r6, "_sleep"):
            s6.set_page(reward_page)
            self.assertIsNone(r6._campaign_body(st6))
            s6.set_page(lobby)
            self.assertIsNone(r6._campaign_body(st6))
            self.assertEqual(click.call_args.kwargs.get("action"), "挑战")


class TaskOptionsTests(unittest.TestCase):
    def make_task(self):
        task = AutoCardGameTask(mock.Mock(), None)
        task.config = dict(task.default_config)
        task.info_set = mock.Mock()
        task.log_info = mock.Mock()
        task.log_warning = mock.Mock()
        return task

    def test_new_defaults_validate_and_migrate_legacy_config(self):
        task = self.make_task()
        self.assertEqual(task.default_config["Card Strategy"], "Classic")
        self.assertEqual(task.default_config["Difficulty"], "Auto Max")
        self.assertEqual(task.default_config["Character"], "Auto")
        self.assertEqual(task.default_config["Progression Mode"], "Climb All Characters")
        self.assertIs(task.default_config["Skip Cleared"], True)
        self.assertIs(task.default_config["Shop Enabled"], True)
        self.assertIs(task.default_config["Refresh Shop"], True)
        self.assertIs(task.default_config["Auto Switch Role"], True)
        self.assertIs(task.default_config["Continue After Claim"], True)
        self.assertIs(task.default_config["Finale Mode"], "Tally")
        self.assertEqual(task.default_config["Runs"], 1)
        self.assertEqual(task.default_config["Retry On Defeat"], 4)
        self.assertEqual(task.default_config["Total Timeout (s)"], 7200)
        self.assertEqual(task.validate_config("Card Strategy", "Classic"), None)
        self.assertEqual(task.validate_config("Difficulty", "VIII"), None)
        self.assertIsNotNone(task.validate_config("Difficulty", "9"))
        self.assertIsNotNone(task.validate_config("Card Strategy", "bogus"))
        self.assertIsNotNone(task.validate_config("Character", "Nobody"))
        self.assertIsNotNone(task.validate_config("Progression Mode", "x"))
        self.assertIsNotNone(task.validate_config("Finale Mode", "x"))
        self.assertIsNotNone(task.validate_config("Runs", 0))
        self.assertIsNotNone(task.validate_config("Runs", True))
        self.assertIsNotNone(task.validate_config("Retry On Defeat", -1))
        self.assertIsNotNone(task.validate_config("Total Timeout (s)", 1))
        self.assertIsNotNone(task.validate_config("Advice Only", 1))
        self.assertEqual(task._runner_options(), {})

        task.config.update({
            "Card Strategy": "High Score", "Difficulty": "VIII", "Character": "Gratia",
            "Progression Mode": "Single", "Skip Cleared": False, "Reorder Informants": True,
            "Runs": 3, "Retry On Defeat": 0, "Shop Enabled": False, "Refresh Shop": False,
            "Auto Switch Role": False, "Continue After Claim": False, "Speed Up": True,
            "Finale Mode": "Finale", "Total Timeout (s)": 30,
        })
        options = task._runner_options()
        self.assertEqual(options["strategy"], "highscore")
        self.assertEqual(options["difficulty"], "VIII")
        self.assertEqual(options["character"], "Gratia")
        self.assertEqual(options["progression_mode"], "Single")
        self.assertIs(options["skip_cleared"], False)
        self.assertIs(options["reorder_informants"], True)
        self.assertEqual(options["runs"], 3)
        self.assertEqual(options["max_losses"], 1)
        self.assertIs(options["shop_enabled"], False)
        self.assertIs(options["refresh_shop"], False)
        self.assertIs(options["auto_switch_role"], False)
        self.assertIs(options["continue_after_claim"], False)
        self.assertIs(options["speed_up"], True)
        self.assertEqual(options["finale_mode"], "Finale")
        self.assertEqual(options["total_timeout"], 30)

    def test_advice_only_runs_read_only_without_budget_or_navigation(self):
        task = self.make_task()
        task.config["Advice Only"] = True
        with mock.patch("src.tasks.AutoCardGameTask.CardSession"), \
                patch("src.tasks.AutoCardGameTask.ensure_ready") as nav, \
                patch("src.tasks.AutoCardGameTask.ClaimBudget") as budget, \
                patch("src.tasks.AutoCardGameTask.CardGameRunner") as runner_cls:
            runner_cls.return_value.run.return_value = "advice"
            self.assertTrue(task.run())
        nav.assert_not_called()
        budget.assert_not_called()
        runner_cls.assert_called_once()
        self.assertIs(runner_cls.call_args.kwargs["advice_only"], True)
        self.assertIs(runner_cls.call_args.kwargs["rewards"], False)
        self.assertIn("advice", task.info_set.call_args.args[1])
        runner_cls.return_value.claim_budget = None

    def test_legacy_es_switch_still_maps_to_es_without_extra_default_kwargs(self):
        task = self.make_task()
        task.config["Use E_s Strategy"] = True
        options = task._runner_options()
        self.assertIs(options["experimental_strategy"], True)
        self.assertNotIn("strategy", options)
        task.config["Use E_s Strategy"] = False
        task.config["Card Strategy"] = "E_s"
        self.assertIs(task._runner_options()["experimental_strategy"], True)


if __name__ == "__main__":
    unittest.main()
