"""Offline tests for the MAA shop purchase port (no real input or OCR)."""
from __future__ import annotations

import hashlib
import inspect
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.hotel import engine as hotel_engine
from src.hotel import shop, vision
from src.hotel.engine import HotelEngine
from src.hotel.shop import CharacterSynergy, score_card_text


IGNIS = CharacterSynergy("test", "ignis", "carry", 99)
GRAVITAS = CharacterSynergy("test", "gravitas", "carry", 99)


class GuardStopped(RuntimeError):
    pass


class RecordingView:
    text_scale = 3

    def __init__(self, frame, texts, boxes):
        self.frame = frame
        self.texts = texts
        self.boxes = boxes

    def text(self, box, *, scale=None):
        self.boxes.append(tuple(box))
        return self.texts.get(tuple(box), "")


class ShopSession:
    """One shop visit: two stable frames, fresh catalyst captures, then Esc."""

    def __init__(self, descriptions, *, fail_at=None, stop_on_capture=False,
                 entry_frame=None):
        self.initial = (
            np.zeros((1080, 1920, 3), dtype=np.uint8)
            if entry_frame is None else entry_frame
        )
        self.end = np.ones((1080, 1920, 3), dtype=np.uint8)
        self.recapture = []
        for description in descriptions:
            frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
            frame[0, 0] = (len(self.recapture) + 1, 1, 2)
            self.recapture.append((frame, description))
        self.fail_at = fail_at
        self.stop_on_capture = stop_on_capture
        self.failures = 0
        self.capture_count = 0
        self.esc_sent = False
        self.stopped = False
        self.task = None
        self.actions = []
        self.sleeps = []
        self.logs = []
        # H3: 「客房寻珍」 is now a bounded wait for a whitelisted 「确认」
        # button (15s) instead of an instant stop; the clock must advance so
        # the zero-input diagnostic stop can fire without real sleeping.
        self.time = 0.0

    def now(self):
        return self.time

    def sleep(self, seconds):
        self.sleeps.append(float(seconds))
        self.time += float(seconds)

    def log(self, message):
        self.logs.append(message)

    def _ensure_running(self):
        if self.stopped:
            raise GuardStopped("任务已停止")

    def screen(self):
        self._ensure_running()
        self.capture_count += 1
        if self.esc_sent:
            return self.end
        if self.capture_count <= 2:
            return self.initial  # initial detection + stability confirmation
        index = self.capture_count - 3
        self.actions.append(("capture", index))
        if self.fail_at == index:
            self.failures += 1
            if self.stop_on_capture:
                self.stopped = True
                self._ensure_running()
            raise RuntimeError("未捕获到游戏画面，已停止")
        frame, _description = self.recapture[index]
        return frame

    def click(self, x, y):
        self._ensure_running()
        self.actions.append(("click", x, y))

    def press(self, key):
        self._ensure_running()
        self.actions.append(("press", key))
        if key == "esc":
            self.esc_sent = True


def _shop_run(descriptions, *, carry=IGNIS, fail_at=None, stop_on_capture=False,
              entry_frame=None):
    session = ShopSession(
        descriptions, fail_at=fail_at, stop_on_capture=stop_on_capture,
        entry_frame=entry_frame,
    )
    boxes = []
    recapture_descriptions = {
        id(frame): description for frame, description in session.recapture
    }

    def reader(frame):
        if frame is session.end:
            return RecordingView(frame, {vision.MODAL_TITLE: "客房寻珍"}, boxes)
        if frame is session.initial:
            return RecordingView(frame, {vision.ROOM_TITLE: "商店"}, boxes)
        return RecordingView(
            frame, {shop.SHOP_DESC_BOX: recapture_descriptions[id(frame)]}, boxes,
        )

    engine = HotelEngine(session, reader=reader, hit_factory=lambda frame: None)
    with patch.object(shop, "resolve_carry", return_value=(1, carry)) as resolve:
        result = engine.run()
    return result, session, boxes, resolve


def _courtesy_clicks():
    actions = []
    for point in shop.COURTESY_SLOTS:
        actions.extend([("click", *point), ("click", *shop.BUY_BUTTON)])
    return actions


class TestShopScoring(unittest.TestCase):
    def test_layout_matches_real_1920_courtesy_and_catalyst_rows(self):
        self.assertEqual(
            shop.COURTESY_SLOTS,
            ((120, 570), (295, 570), (470, 570), (645, 570),
             (817, 570), (991, 570), (1166, 570)),
        )
        self.assertEqual(
            shop.CATALYST_SLOTS,
            ((119, 293), (294, 293), (468, 293), (643, 293)),
        )
        self.assertEqual(shop.BUY_BUTTON, (1658, 987))
        self.assertEqual(shop.SHOP_DESC_BOX, (1380, 143, 1890, 518))
        self.assertEqual(shop.BUY_THRESHOLD, 32)
        self.assertEqual(
            (shop.AFTER_SLOT_SECONDS, shop.AFTER_BUY_SECONDS, shop.AFTER_EXIT_SECONDS),
            (0.35, 0.50, 0.70),
        )

    def test_blue_base_and_empty_description_are_below_threshold(self):
        for text in ("", "完全不认识的词条"):
            evaluation = score_card_text(0, text, "blue", IGNIS, True)
            self.assertEqual(evaluation.score, 8)
            self.assertEqual(evaluation.rarity, "blue")
            self.assertFalse(evaluation.is_upgrade)
            self.assertLess(evaluation.score, 32)

    def test_weight_sums_hit_the_exact_threshold(self):
        cases = {
            "暴击": 34,             # 8 + 26
            "高频恢复": 32,         # 8 + 16 + 8: exactly >= 32 buys
            "攻击力": 30,           # 8 + 22: below 32 skips
            "高频": 24,
            "降低目标": 30,
            "易伤": 28,
            "暴击攻击力": 56,       # 8 + 26 + 22
            "暴·击": 34,           # punctuation removed by normalized fallback
            "CRIT": 34,            # normalized lower-case match
            "Attack": 30,
            "暴击crit": 60,        # both locales count once per normalized term
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(score_card_text(0, text, "blue", IGNIS, True).score, expected)

    def test_all_weight_terms_have_their_upstream_values(self):
        expected_zh = {
            "暴击": 26, "攻击力": 22, "降低目标": 22, "易伤": 20, "高频": 16,
            "伤害加成": 16, "普攻": 14, "真伤": 14, "直伤": 12, "绝技": 12,
            "奇袭": 10, "恢复": 8, "生存": 6, "招待券": 6,
        }
        expected_en = {
            "crit": 26, "attack": 22, "reduce": 22, "vulnerable": 20,
            "dmgbonus": 16, "damage": 14, "basic": 14, "truedamage": 14,
            "ultimate": 12, "ambush": 10, "heal": 8, "survive": 6, "ticket": 6,
        }
        self.assertEqual(shop.CATALYST_WEIGHTS["zh_cn"], expected_zh)
        self.assertEqual(shop.CATALYST_WEIGHTS["en_us"], expected_en)
        for locale, weights in shop.CATALYST_WEIGHTS.items():
            for term, weight in weights.items():
                with self.subTest(locale=locale, term=term):
                    self.assertEqual(
                        score_card_text(0, term, "blue", CharacterSynergy("", "", "", 0), True).score,
                        # "damage" is also an upstream substring of "truedamage";
                        # MAA counts both matching terms.
                        36 if term == "truedamage" else 8 + weight,
                    )

    def test_every_carry_element_matches_chinese_and_english_terms(self):
        for element, terms in shop.ELEMENT_TERMS.items():
            carry = CharacterSynergy("test", element, "carry", 1)
            for locale in ("zh_cn", "en_us"):
                for term in terms[locale]:
                    with self.subTest(element=element, term=term):
                        # Blue base 8 + element synergy 28 = 36, buys without weights.
                        self.assertEqual(
                            score_card_text(0, f"无关文本 {term} 无关文本", "blue", carry, True).score,
                            36,
                        )
            self.assertFalse(
                score_card_text(0, "无协同", "blue", carry, True).score >= 32,
            )

    def test_element_normalization_is_case_insensitive_and_word_delimited(self):
        # "Burn" is an upstream en_us term; its normalized form matches uppercase too.
        self.assertEqual(score_card_text(0, "BURN", "blue", IGNIS, True).score, 36)
        # Normalized element containment is substring-based just like MAA.
        self.assertEqual(score_card_text(0, "ignis", "blue", IGNIS, True).score, 36)

    def test_upgrade_bonus_is_only_for_catalyst_cards(self):
        for text in ("Lv 1 → Lv 2", "lv2>lv3", "进度2/3", "进度3/3"):
            with self.subTest(text=text):
                catalyst = score_card_text(0, text, "blue", IGNIS, True)
                self.assertTrue(catalyst.is_upgrade)
                self.assertEqual(catalyst.score, 8 + 65)
                regular = score_card_text(0, text, "blue", IGNIS, False)
                self.assertTrue(regular.is_upgrade)
                self.assertEqual(regular.score, 8)

    def test_rarity_switch_and_missing_element(self):
        no_element = CharacterSynergy("", "", "", 0)
        self.assertEqual(score_card_text(0, "", "gold", no_element, True).score, 48)
        self.assertEqual(score_card_text(0, "", "purple", no_element, True).score, 24)
        self.assertEqual(score_card_text(0, "", "blue", no_element, True).score, 8)
        self.assertEqual(score_card_text(0, "", "unknown", no_element, True).score, 8)

    def test_character_synergies_match_profiles(self):
        self.assertEqual(len(shop.CHARACTER_SYNERGIES), 19)
        self.assertEqual(shop.CHARACTER_SYNERGIES["ashley"].carry_priority, 98)
        self.assertEqual(shop.CHARACTER_SYNERGIES["rex"].element, "fulmen")
        self.assertEqual(shop.CHARACTER_SYNERGIES["morgane"].element, "ferrugo")
        self.assertEqual(shop.FALLBACK_SYNERGY.element, "ignis")


class TestAvatarCarry(unittest.TestCase):
    def test_real_png_assets_match_manifest_and_load_without_embedded_bytes(self):
        assets_dir = shop.AVATAR_DIR
        self.assertEqual(
            assets_dir,
            Path(shop.__file__).resolve().parents[2] / "assets" / "hotel" / "avatars",
        )
        files = sorted(
            path.relative_to(assets_dir).as_posix()
            for path in assets_dir.glob("*/*.png")
        )
        self.assertEqual(files, sorted(shop.AVATAR_MANIFEST))
        self.assertEqual(len(files), 19)
        self.assertEqual(shop.avatar_manifest(), shop.AVATAR_MANIFEST)
        for relative, expected_sha in shop.AVATAR_MANIFEST.items():
            data = (assets_dir / relative).read_bytes()
            with self.subTest(template=relative):
                self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
                self.assertEqual(hashlib.sha256(data).hexdigest(), expected_sha)
        self.assertEqual(
            {name: shop.AVATAR_MANIFEST[name] for name in (
                "alf/default.png",
                "ashley/skin_magical_night.png",
                "rex/default.png",
            )},
            {
                "alf/default.png": "b003a1a1670d6e7707ea496567a185cb018a3d583e57af8f27fc76057b9723d0",
                "ashley/skin_magical_night.png": "2c35db552649ec71c4cc0d17d4e6c6268dd5535030065423e6ac51450f6e734b",
                "rex/default.png": "07ab16b1ee45bb5238c47d7b0302879fb1f8297e694495b64ed4481bce3b48a0",
            },
        )
        self.assertFalse(hasattr(shop, "_AVATAR_BUNDLE_B85"))
        source = inspect.getsource(shop)
        self.assertNotIn("_AVATAR_BUNDLE", source)
        self.assertNotIn("b85decode", source)
        self.assertNotIn("zipfile", source)

        templates = shop.load_avatar_matcher()
        self.assertEqual(len(templates), 19)
        self.assertEqual(
            [template.char_id for template in templates],
            [name.split("/")[0] for name in sorted(shop.AVATAR_MANIFEST)],
        )
        self.assertEqual(templates[0].char_id, "alf")
        self.assertEqual(templates[0].gray.shape, (shop._MASK_IDX.shape[0],))
        self.assertEqual(templates[0].hsv.shape, (144,))
        # Normalized vectors are unit length within float32 tolerance.
        self.assertAlmostEqual(float(np.linalg.norm(templates[0].gray)), 1.0, places=5)
        self.assertAlmostEqual(float(np.linalg.norm(templates[0].hsv)), 1.0, places=5)

    def test_missing_asset_root_raises_and_resolves_to_slot_one_ignis(self):
        blank = np.zeros((1080, 1920, 3), dtype=np.uint8)
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "avatars-missing"
            with self.assertRaises(FileNotFoundError):
                shop.load_avatar_matcher(missing)
            self.assertEqual(
                shop.resolve_carry(
                    blank, loader=lambda: shop.load_avatar_matcher(missing),
                ),
                (1, shop.FALLBACK_SYNERGY),
            )

    def test_corrupt_pngs_skip_like_maa_and_empty_dir_falls_back(self):
        blank = np.zeros((1080, 1920, 3), dtype=np.uint8)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            broken = root / "broken"
            broken.mkdir()
            (broken / "default.png").write_bytes(b"not a PNG")
            with self.assertRaises(ValueError):
                shop.load_avatar_matcher(root)
            self.assertEqual(
                shop.resolve_carry(
                    blank, loader=lambda: shop.load_avatar_matcher(root),
                ),
                (1, shop.FALLBACK_SYNERGY),
            )

            rex = root / "rex"
            rex.mkdir()
            shutil.copyfile(
                shop.AVATAR_DIR / "rex" / "default.png", rex / "default.png",
            )
            # A bad PNG is skipped; remaining usable templates still load, as
            # in upstream LoadAvatarMatcher (it only errors when none remain).
            templates = shop.load_avatar_matcher(root)
            self.assertEqual(
                [(template.char_id, template.variant) for template in templates],
                [("rex", "default")],
            )

    def test_matcher_failure_has_upstream_slot_one_ignis_fallback(self):
        def broken_loader():
            raise FileNotFoundError("avatars missing")

        self.assertEqual(
            shop.resolve_carry(np.zeros((1080, 1920, 3), dtype=np.uint8), loader=broken_loader),
            (1, shop.FALLBACK_SYNERGY),
        )
        self.assertEqual(
            shop.detect_carry_synergy(np.zeros((1080, 1920, 3), dtype=np.uint8), None),
            (1, shop.FALLBACK_SYNERGY),
        )

    def test_analyze_squad_active_and_highest_priority_semantics(self):
        def hit(char_id, slot):
            return shop.AvatarMatch(char_id, "default", 0.9 if slot == 0 else 0.7, 0.8, 0.9, True)

        matches = (hit("feys", 0), hit("ashley", 1), hit("rex", 2), shop.AvatarMatch())
        plan = shop.analyze_squad(matches, {
            key: synergy.carry_priority for key, synergy in shop.CHARACTER_SYNERGIES.items()
        })
        self.assertEqual(plan.active_char_id, "feys")
        self.assertEqual((plan.main_dps_slot, plan.main_dps_char_id), (2, "ashley"))

    def test_analyze_squad_with_no_hits_defaults_to_slot_one(self):
        plan = shop.analyze_squad((shop.AvatarMatch(),) * 4, {})
        self.assertEqual((plan.main_dps_slot, plan.active_char_id, plan.main_dps_char_id), (1, "", ""))

    def test_real_matcher_reads_synthetic_radial_portraits(self):
        canvas = np.zeros((1080, 1920, 3), dtype=np.uint8)
        for name, (cx, cy, radius) in {
            "feys/default.png": (195, 800, 38),      # active, slot 1
            "rex/default.png": (122, 912, 32),       # main DPS, slot 2
            "ashley/default.png": (227, 986, 32),    # slot 3
            "bentham/default.png": (297, 888, 32),   # slot 4
        }.items():
            source = cv2.imdecode(
                np.frombuffer(
                    (shop.AVATAR_DIR / name).read_bytes(), dtype=np.uint8,
                ),
                cv2.IMREAD_COLOR,
            )
            portrait = cv2.resize(source, (2 * radius, 2 * radius))
            canvas[cy - radius:cy + radius, cx - radius:cx + radius] = portrait
        templates = shop.load_avatar_matcher()
        matches = shop.scan_squad_wheel(canvas, templates)
        self.assertEqual(
            [match.char_id for match in matches], ["feys", "rex", "ashley", "bentham"],
        )
        self.assertTrue(all(match.hit for match in matches))
        slot, carry = shop.detect_carry_synergy(canvas, templates)
        # Main DPS is ashley (slot 3, priority 98); the returned synergy is
        # nevertheless the active portrait's (feys, gravitas), as upstream does.
        self.assertEqual((slot, carry.id, carry.element), (3, "feys", "gravitas"))
        # Blank wheel: no hit, fallback remains ignis at slot one.
        blank = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.assertEqual(shop.resolve_carry(blank, loader=lambda: templates), (1, shop.FALLBACK_SYNERGY))


class TestShopFlow(unittest.TestCase):
    def test_courtesy_all_buy_then_catalysts_recapture_boundary_then_escape(self):
        # scores 34, 30 (<32), 32, 32: buy the first, skip the second,
        # then buy the last two after their own fresh captures.
        descriptions = ["暴击", "攻击力", "高频恢复", "高频恢复"]
        result, session, boxes, resolve = _shop_run(descriptions)
        self.assertFalse(result.ok)
        self.assertIn("客房寻珍", result.message)
        expected = _courtesy_clicks()
        for index, slot in enumerate(shop.CATALYST_SLOTS):
            expected.extend([("click", *slot), ("capture", index)])
            if index in (0, 2, 3):
                expected.append(("click", *shop.BUY_BUTTON))
        expected.append(("press", "esc"))
        self.assertEqual(session.actions, expected)
        self.assertEqual(session.failures, 0)
        resolve.assert_called_once()
        self.assertIs(resolve.call_args.args[0], session.initial)
        # Only modal detection and description OCR occurred; no price/balance/
        # budget/ticket/receipt ROI was ever read before any purchase.
        # Other reads are frame classification only (special-stop/roster/page
        # guards on the same shop-open frame, plus H3's whitelist 「确认」 text
        # on the terminal 「客房寻珍」 page), never input to a purchase.
        self.assertEqual(set(boxes), {
            vision.ROOM_TITLE, vision.MODAL_TITLE, vision.SUMMARY_TITLE,
            (80, 20, 360, 110), vision.ABORT_CONFIRM_BUTTON, shop.SHOP_DESC_BOX,
        })
        self.assertEqual(boxes.count(shop.SHOP_DESC_BOX), len(descriptions))
        # No read overlaps the local buy/payment area or MAA's scaled price ROI.
        price_area = (1470, 885, 1830, 1015)
        for left, top, right, bottom in boxes:
            self.assertFalse(left < price_area[2] and right > price_area[0]
                             and top < price_area[3] and bottom > price_area[1])
        for slot in shop.COURTESY_SLOTS:
            self.assertEqual(session.actions.count(("click", *slot)), 1)

    def test_all_catalyst_descriptions_below_threshold_still_buys_all_courtesy(self):
        descriptions = ["", "攻击力", "易伤", ""]  # every catalyst skipped
        _result, session, _boxes, _resolve = _shop_run(descriptions)
        expected = _courtesy_clicks()
        for index, slot in enumerate(shop.CATALYST_SLOTS):
            expected.extend([("click", *slot), ("capture", index)])
        expected.append(("press", "esc"))
        self.assertEqual(session.actions, expected)
        # Every courtesy buy happened before the first catalyst description was read.
        first_capture = session.actions.index(("capture", 0))
        self.assertEqual(
            session.actions[:first_capture],
            [*_courtesy_clicks(), ("click", *shop.CATALYST_SLOTS[0])],
        )
        self.assertEqual(
            session.actions.count(("click", *shop.BUY_BUTTON)),
            len(shop.COURTESY_SLOTS),
        )

    def test_empty_catalyst_description_does_not_buy(self):
        _result, session, _boxes, _resolve = _shop_run(["", "", "", ""])
        expected = _courtesy_clicks()
        for index, slot in enumerate(shop.CATALYST_SLOTS):
            expected.extend([("click", *slot), ("capture", index)])
        expected.append(("press", "esc"))
        self.assertEqual(session.actions, expected)

    def test_detected_carry_controls_catalyst_score_without_any_other_gate(self):
        # Same description "重力": synergy only for gravitas carry, not ignis.
        ignis_result, ignis_session, _, _ = _shop_run(
            ["重力", "攻击力", "攻击力", "攻击力"], carry=IGNIS,
        )
        gravitas_result, gravitas_session, _, _ = _shop_run(
            ["重力", "攻击力", "攻击力", "攻击力"], carry=GRAVITAS,
        )
        self.assertFalse(ignis_result.ok)
        self.assertFalse(gravitas_result.ok)
        ignis_buy = ignis_session.actions.index(("press", "esc"))
        gravitas_buy = gravitas_session.actions.index(("press", "esc"))
        # Ignis skips all catalysts: its last action is the final fresh capture.
        self.assertEqual(ignis_session.actions[ignis_buy - 1], ("capture", 3))
        # Gravitas buys slot 1 (36 points) right after its fresh capture.
        first_capture = gravitas_session.actions.index(("capture", 0))
        self.assertEqual(
            gravitas_session.actions[first_capture:first_capture + 2],
            [("capture", 0), ("click", *shop.BUY_BUTTON)],
        )
        self.assertEqual(gravitas_buy - 1, gravitas_session.actions.index(("capture", 3)))

    def test_real_carry_detection_from_entry_frame_reaches_purchase_decision(self):
        canvas = np.zeros((1080, 1920, 3), dtype=np.uint8)
        # Active feys (gravitas) overrides higher-priority main DPS rex.
        for name, (cx, cy, radius) in {
            "feys/default.png": (195, 800, 38),
            "rex/default.png": (122, 912, 32),
        }.items():
            source = cv2.imdecode(
                np.frombuffer(
                    (shop.AVATAR_DIR / name).read_bytes(), dtype=np.uint8,
                ),
                cv2.IMREAD_COLOR,
            )
            portrait = cv2.resize(source, (2 * radius, 2 * radius))
            canvas[cy - radius:cy + radius, cx - radius:cx + radius] = portrait
        session = ShopSession(["重力", "攻击力", "攻击力", "攻击力"], entry_frame=canvas)
        boxes = []
        recapture = {id(frame): description for frame, description in session.recapture}

        def reader(frame):
            if frame is session.end:
                return RecordingView(frame, {vision.MODAL_TITLE: "客房寻珍"}, boxes)
            if frame is session.initial:
                return RecordingView(frame, {vision.ROOM_TITLE: "商店"}, boxes)
            return RecordingView(frame, {shop.SHOP_DESC_BOX: recapture[id(frame)]}, boxes)

        engine = HotelEngine(session, reader=reader, hit_factory=lambda frame: None)
        result = engine.run()
        self.assertFalse(result.ok)
        first_capture = session.actions.index(("capture", 0))
        self.assertEqual(
            session.actions[first_capture:first_capture + 2],
            [("capture", 0), ("click", *shop.BUY_BUTTON)],
        )

    def test_capture_failure_breaks_catalyst_loop_and_still_escapes(self):
        _result, session, _boxes, _resolve = _shop_run(
            ["暴击", "高频恢复", "高频恢复", "高频恢复"], fail_at=1,
        )
        self.assertEqual(session.failures, 1)
        self.assertEqual(session.actions, [
            *_courtesy_clicks(),
            ("click", *shop.CATALYST_SLOTS[0]), ("capture", 0),
            ("click", *shop.BUY_BUTTON),
            ("click", *shop.CATALYST_SLOTS[1]), ("capture", 1),
            ("press", "esc"),
        ])
        self.assertTrue(any("抓图失败" in message for message in session.logs))

    def test_capture_failure_at_first_catalyst_buys_no_catalyst(self):
        _result, session, _boxes, _resolve = _shop_run(
            ["暴击", "高频恢复", "高频恢复", "高频恢复"], fail_at=0,
        )
        self.assertEqual(session.actions, [
            *_courtesy_clicks(),
            ("click", *shop.CATALYST_SLOTS[0]), ("capture", 0),
            ("press", "esc"),
        ])

    def test_stop_during_recapture_propagates_without_escape(self):
        with self.assertRaises(GuardStopped):
            _shop_run(
                ["暴击", "高频恢复", "高频恢复", "高频恢复"],
                fail_at=1, stop_on_capture=True,
            )

    def test_esc_is_sent_after_every_catalyst_including_skips(self):
        _result, session, _boxes, _resolve = _shop_run(["", "易伤", "生存", ""])
        self.assertEqual(session.actions[-1], ("press", "esc"))
        self.assertEqual(session.esc_sent, True)
        self.assertFalse(any(action[0] == "press" for action in session.actions[:-1]))

    def test_shop_action_is_the_only_purchase_entry(self):
        view = RecordingView(
            np.zeros((1080, 1920, 3), dtype=np.uint8),
            {vision.ROOM_TITLE: "商店", vision.SHOP_BUY: "购买"}, [],
        )
        action = vision.shop_action(view)
        self.assertEqual(action.kind, "shop")
        self.assertEqual(action.label, "商店：按 MAA 顺序购买后离店")
        self.assertIsNone(action.point)
        self.assertIsNone(action.key)


class _ColourOcrTask:
    """Synthetic OCR: red crop is title 商店, blue crop is description 暴击."""

    def ocr(self, *, frame, threshold, log, screenshot):
        from types import SimpleNamespace
        height, width = frame.shape[:2]
        blue, green, red = (float(value) for value in frame[:, :, :3].mean(axis=(0, 1)))
        name = ""
        if red > 180 and green < 30 and blue < 30:
            name = "商店"
        elif blue > 180 and red < 30 and green < 30:
            name = "暴击"
        if not name:
            return []
        return [SimpleNamespace(name=name, x=0, y=0, width=width, height=height)]


class TestShopVisualFixture(unittest.TestCase):
    def test_synthetic_16x9_fixture_recovers_title_and_description_through_frameview(self):
        """Synthetic pixel fixture only: NOT evidence from a real game capture."""
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        title = vision.ROOM_TITLE
        frame[title[1]:title[3], title[0]:title[2]] = (0, 0, 255)
        box = shop.SHOP_DESC_BOX
        frame[box[1]:box[3], box[0]:box[2]] = (255, 0, 0)
        view = vision.FrameView(frame, _ColourOcrTask())
        self.assertTrue(view.valid())
        self.assertEqual(vision.shop_action(view).kind, "shop")
        description = view.text(shop.SHOP_DESC_BOX, scale=view.text_scale)
        self.assertEqual(description, "暴击")
        self.assertEqual(score_card_text(0, description, "blue", IGNIS, True).score, 34)
        self.assertIsNone(vision.special_stop(view))
        # The description ROI is disjoint from every fixed purchase control.
        self.assertGreater(box[0], title[2])
        for x, y in (*shop.COURTESY_SLOTS, *shop.CATALYST_SLOTS, shop.BUY_BUTTON):
            self.assertFalse(box[0] <= x < box[2] and box[1] <= y < box[3])
        self.assertEqual(frame.shape, (1080, 1920, 3))


if __name__ == "__main__":
    unittest.main()
