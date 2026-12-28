"""Offline tests for hotel card scoring and the merchant entry prompt.

No game window, real input or OCR call: a view returns positioned OcrWord-like
objects, exactly the shape FrameView.locate exposes after one crop.
"""
from __future__ import annotations

from types import SimpleNamespace
import json
import unittest

import numpy as np

from src.hotel import card_policy
from src.hotel import vision
from src.hotel.card_policy import CardPolicy, offers_for_view
from src.hotel.vision import FrameView, OcrWord


class CardOcrView:
    """Scripted OCR rows; word centres match the fixture coordinates."""

    def __init__(self, *, gift=(), card=(), levels=(), badges=(), retry_fixes_gift=False):
        self.rows = {265: list(gift), 264: [*levels, *card], 420: list(badges)}
        self.retry_fixes_gift = retry_fixes_gift

    def locate(self, box, *, scale=None, threshold=None):
        top = int(box[1])
        text_words = []
        for text, x, y in self.rows.get(top, ()):
            if top == 265 and self.retry_fixes_gift and scale >= 3 and text == "开幕鸣镜":
                text = "开幕鸣铳"
            if top == 265 and self.retry_fixes_gift and scale < 3:
                pass
            width, height = 40, 20
            text_words.append(OcrWord(text, round(x - width / 2), round(y - height / 2), width, height))
        return tuple(text_words)


class RealFrameCardOcr:
    """OCR stub for a real 1920x1080 FrameView crop.

    It only returns words when the frame crop has the enlarged physical size
    implied by the 1280x720 boxes.  Coordinates are returned relative
    to the resized crop, as ok-script's task.ocr does.
    """

    def __init__(self, *, gift=(), card=(), levels=(), badges=()):
        self.rows = {
            (2608, 120): (205, 265, 2.0, [*gift]),
            (2282, 161): (205, 264, 1.75, [*levels, *card]),
            (2282, 189): (205, 420, 1.75, [*badges]),
        }
        self.crops = []

    def ocr(self, *, frame, threshold, log, screenshot):
        height, width = frame.shape[:2]
        self.crops.append((width, height))
        spec = self.rows.get((width, height))
        if spec is None:
            return ()
        left, top, scale, words = spec
        left_px = round(left * 1.5)
        top_px = round(top * 1.5)
        result = []
        for text, x, y in words:
            # The word centre is at (x, y) in the 1280x720 frame.
            result.append(SimpleNamespace(
                name=text,
                x=((x - 20) * 1.5 - left_px) * scale,
                y=((y - 10) * 1.5 - top_px) * scale,
                width=40 * 1.5 * scale,
                height=20 * 1.5 * scale,
                confidence=.99,
            ))
        return result


class HotelCardPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = json.loads(card_policy.POLICY_PATH.read_text(encoding="utf-8"))

    def test_cards_need_three_names_levels_and_both_badges_per_column(self):
        view = CardOcrView(
            levels=[("Lv1>Lv2", 331, 281), ("Lv1>Lv2", 640, 281), ("Lv2>Lv3", 949, 281)],
            card=[("沸腾矾", 331, 305), ("透绿柱", 640, 304), ("斜长晶", 949, 305)],
            badges=[("高频", 901, 443), ("直伤", 999, 443), ("低频", 283, 473),
                    ("直伤", 381, 473), ("持续", 592, 473), ("直伤", 690, 474)],
        )
        offers = offers_for_view("cards", view, self.data)
        self.assertEqual([(o.cid, o.level, o.previous) for o in offers],
                         [("10009", 2, 1), ("10027", 2, 1), ("10002", 3, 2)])
        # Missing a badge, overlapping badges, or a non-contiguous upgrade is unreadable.
        view.rows[420].remove(view.rows[420][0])
        self.assertIsNone(offers_for_view("cards", view, self.data))
        view2 = CardOcrView(levels=[("Lv1>Lv3", 331, 281)], card=[("沸腾矾", 331, 305)])
        self.assertIsNone(offers_for_view("cards", view2, self.data))

    def test_real_1920_frame_scales_reference_boxes_before_ocr(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        task = RealFrameCardOcr(
            levels=[("Lv1>Lv2", 331, 281), ("Lv1>Lv2", 640, 281), ("Lv2>Lv3", 949, 281)],
            card=[("沸腾矾", 331, 305), ("透绿柱", 640, 304), ("斜长晶", 949, 305)],
            badges=[("高频", 901, 443), ("直伤", 999, 443), ("低频", 283, 473),
                    ("直伤", 381, 473), ("持续", 592, 473), ("直伤", 690, 474)],
        )
        offers = offers_for_view("cards", FrameView(frame, task), self.data)
        self.assertEqual([(o.cid, o.level, o.previous) for o in offers],
                         [("10009", 2, 1), ("10027", 2, 1), ("10002", 3, 2)])
        self.assertIn((2282, 161), task.crops)
        self.assertIn((2282, 189), task.crops)

        gift_task = RealFrameCardOcr(
            gift=[("火海流淌", 344, 285), ("火中锻剑", 643, 285), ("独舞之人", 941, 285)],
        )
        gift = offers_for_view("gift", FrameView(frame, gift_task), self.data)
        self.assertEqual([o.name for o in gift], ["火海流淌", "火中锻剑", "独舞之人"])
        self.assertEqual(gift_task.crops, [(2608, 120)])

    def test_real_team_changes_choice_and_unknown_or_duplicate_team_does_not_score(self):
        view = CardOcrView(
            levels=[("Lv1>Lv2", 331, 281), ("Lv1>Lv2", 640, 281), ("Lv2>Lv3", 949, 281)],
            card=[("沸腾矾", 331, 305), ("透绿柱", 640, 304), ("斜长晶", 949, 305)],
            badges=[("高频", 901, 443), ("直伤", 999, 443), ("低频", 283, 473),
                    ("直伤", 381, 473), ("持续", 592, 473), ("直伤", 690, 474)],
        )
        offers = offers_for_view("cards", view, self.data)
        for main, expected in (("1501", 0), ("1001", 1), ("1007", 2), (None, 2)):
            policy = CardPolicy(self.data)
            if main:
                policy.team = (main,)
            choice, _scores = policy.rank("cards", offers)
            self.assertEqual(choice.index, expected, main)
        # Unknown/unreadable team members give no leader-element affinity; the
        # pure numeric still picks last, but cannot fabricate a known team.
        policy = CardPolicy(self.data)
        self.assertFalse(policy.observe_party([
            SimpleNamespace(char_id="ashley", hit=True), SimpleNamespace(char_id="alf", hit=True),
            SimpleNamespace(char_id="ashley", hit=True), SimpleNamespace(char_id="feys", hit=True),
        ]))
        matches = [SimpleNamespace(char_id=s, hit=True) for s in ("ashley", "alf", "feys", "grimm")]
        self.assertFalse(policy.observe_party(matches))
        self.assertTrue(policy.observe_party(matches))
        self.assertEqual(policy.team, ("1501", "1004", "1014", "1005"))
        self.assertTrue(policy.team_signature)

    def test_exclusive_gift_requires_its_owner_and_is_invalid_for_unknown_team(self):
        view = CardOcrView(gift=[("火海流淌", 344, 285), ("火中锻剑", 643, 285), ("独舞之人", 941, 285)])
        offers = offers_for_view("gift", view, self.data)
        self.assertEqual(len(offers), 3)
        policy = CardPolicy(self.data)
        policy.team = ("1501", None, "1507", None)
        choice, _scores = policy.rank("gift", offers)
        self.assertEqual(choice.index, 0)
        policy.team = ("1507", None, None, None)
        choice, scores = policy.rank("gift", offers)
        self.assertIsNone(choice)
        self.assertTrue(all(score <= 0 for score in scores))
        policy.team = ()
        self.assertIsNone(policy.rank("gift", offers)[0])

    def test_gift_retry_uses_fresh_full_row_only_when_other_columns_agree(self):
        view = CardOcrView(
            gift=[("开幕鸣镜", 344, 285), ("安神的草药", 643, 285), ("奇袭的回声", 942, 285)],
            retry_fixes_gift=True,
        )
        offers = offers_for_view("gift", view, self.data)
        self.assertIsNotNone(offers)
        self.assertEqual(offers[0].name, "开幕鸣铳")
        bad = CardOcrView(
            gift=[("开幕鸣镜", 344, 285), ("安神的草药", 643, 285), ("奇袭的回声", 942, 285)],
            retry_fixes_gift=True,
        )
        # If the retry changes one of the other two, identity is no longer trustworthy.
        original = bad.locate
        def drift(box, *, scale=None, threshold=None):
            words = original(box, scale=scale, threshold=threshold)
            if int(box[1]) == 265 and scale >= 3:
                return tuple(OcrWord("地窖陈酿", w.x, w.y, w.width, w.height) if w.text == "安神的草药" else w for w in words)
            return words
        bad.locate = drift
        self.assertIsNone(offers_for_view("gift", bad, self.data))

    def test_gift_normalizes_dots_split_names_and_old_titles(self):
        split = CardOcrView(gift=[
            ("矩阵乘法", 330, 285), ("Ⅰ", 345, 285),
            ("矩阵乘法", 633, 285), ("Ⅱ", 648, 285),
            ("矩阵乘法", 931, 285), ("Ⅲ", 946, 285),
        ])
        offers = offers_for_view("gift", split, self.data)
        self.assertEqual(
            [o.name for o in offers],
            ["矩阵乘法·Ⅰ", "矩阵乘法·Ⅱ", "矩阵乘法·Ⅲ"],
        )
        alias = CardOcrView(gift=[
            ("烧录唱片", 344, 285), ("火海流淌", 643, 285), ("独舞之人", 941, 285),
        ])
        offers = offers_for_view("gift", alias, self.data)
        self.assertEqual([(o.cid, o.name) for o in offers][0], ("10108", "刻录唱片"))

    def test_same_name_plain_catalyst_without_badges_falls_back_instead_of_guessing(self):
        view = CardOcrView(card=[("紫金砂", 332, 266), ("发烟硫", 640, 266), ("翠玉铜", 948, 266)])
        self.assertIsNone(offers_for_view("cards", view, self.data))
        view = CardOcrView(card=[("紫金砂", 332, 266), ("斜长晶", 640, 266), ("翠玉铜", 948, 266)])
        self.assertIsNone(offers_for_view("cards", view, self.data))

    def test_upgrade_rows_prove_held_traits_and_confirmed_pick_records_next_level(self):
        fixture = dict(
            levels=[("Lv1>Lv2", 331, 281), ("Lv1>Lv2", 640, 281), ("Lv2>Lv3", 949, 281)],
            card=[("沸腾矾", 331, 305), ("透绿柱", 640, 304), ("斜长晶", 949, 305)],
            badges=[("高频", 901, 443), ("直伤", 999, 443), ("低频", 283, 473),
                    ("直伤", 381, 473), ("持续", 592, 473), ("直伤", 690, 474)],
        )
        card_view = CardOcrView(**fixture)
        gift_view = CardOcrView(gift=[("落日海滩", 344, 284), ("深夜舞厅", 643, 285), ("午后秘话", 942, 285)])
        policy = CardPolicy(self.data)
        cards = offers_for_view("cards", card_view, self.data)
        first = policy.choose("cards", cards)
        self.assertIsNotNone(first)
        self.assertFalse(policy.buffs)
        self.assertEqual(policy.choose("cards", cards).index, 2)
        gift = offers_for_view("gift", gift_view, self.data)
        second = policy.choose("gift", gift)
        self.assertEqual(second.index, 2)
        self.assertTrue(policy.buffs)
        self.assertEqual(policy.buffs[("cards", "10002")], 2)
        self.assertIsNone(policy._confirmed)

        fresh = CardPolicy(self.data)
        self.assertEqual(fresh.choose("cards", cards).index, 2)
        fresh.confirm()
        self.assertEqual(fresh.buffs.get(("cards", "10002")), None)
        fresh.leave_selection_page(verified_change=True)
        self.assertEqual(fresh.buffs[("cards", "10002")], 3)
        self.assertIsNone(fresh._confirmed)

    def test_equal_positive_scores_prefer_middle_and_nonpositive_allows_fallback(self):
        policy = CardPolicy(self.data)
        offers = tuple(card_policy.Offer("cards", f"x{i}", "测试", "主控 · 特效", 3) for i in range(3))
        choice, scores = policy.rank("cards", offers)
        self.assertEqual(scores, (3.0, 3.0, 3.0))
        self.assertEqual(choice.index, 1)
        zeros = tuple(card_policy.Offer("cards", f"z{i}", "测试", "其他", 0) for i in range(3))
        self.assertIsNone(policy.rank("cards", zeros)[0])


class HotelShopEntryPromptTests(unittest.TestCase):
    def _view(self, *, key="F", words=()):
        return SimpleNamespace(
            text_scale=1.0,
            text=lambda box, scale=None: (
                key if tuple(box) == vision.INTERACTION_KEY else ""
            ),
            locate=lambda box, scale=None: (
                tuple(words) if tuple(box) == vision.SHOP_INTERACT_PROMPT else ()
            ),
        )

    def test_interaction_panel_requires_f_key_and_a_prompt_verb(self):
        panel = (
            OcrWord("恢复生命值", x=1060, y=544, width=106, height=27),
            OcrWord("购买", x=1058, y=620, width=48, height=26),
        )
        for verb in vision.SHOP_INTERACT_TERMS:
            action = vision.shop_entry_prompt(self._view(key="F", words=panel))
            self.assertIsNotNone(action)
            self.assertEqual((action.kind, action.key), ("press", "f"))
            self.assertIn(verb, action.label)

        # The overhead 「购买补给品 / 恢复生命值」 marker has no F key glyph
        # in the interaction panel and must never trigger a press by itself.
        floating = (OcrWord("恢复生命值", x=929, y=408, width=166, height=40),)
        self.assertIsNone(vision.shop_entry_prompt(self._view(key="", words=floating)))
        self.assertIsNone(vision.shop_entry_prompt(self._view(key="F", words=())))

        for prompt in ("", "战争", "商品", "选择一扇门"):
            wrong = (OcrWord(prompt, x=1060, y=600, width=120, height=28),) if prompt else ()
            self.assertIsNone(
                vision.shop_entry_prompt(self._view(key="F", words=wrong))
            )


if __name__ == "__main__":
    unittest.main()
