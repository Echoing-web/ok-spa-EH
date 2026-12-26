"""Synthetic vision tests for the street werewolf hunt (N1).

The frames here are assembled offline from generated templates; they prove the
matching / gating / coordinate mapping logic only.  Real 16:9 game samples for
2304x1296, 1920x1080 and 1280x720 are still missing and are reported as
unverified (see docs/street-hunt.md).
"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from dataclasses import dataclass, replace
from pathlib import Path

import cv2
import numpy as np

from src.street_hunt.calibration import (
    BUTTON_CLAIM_TEMPLATE,
    PATROL_TEMPLATES,
    PROMPT_EXPOSE_TEMPLATE,
    REQUIRED_TEMPLATES,
    SCREEN_TEMPLATES,
    TARGET_TEMPLATES,
    load_calibration,
    patrol_template,
)
from src.street_hunt.model import (
    SCREEN_BATTLE,
    SCREEN_CLAIM_OFFER,
    SCREEN_CLAIM_RECEIPT,
    SCREEN_DEFEAT,
    SCREEN_RESULTS,
    SCREEN_UNKNOWN,
    SCREEN_WORLD,
)
from src.street_hunt.vision import StreetVision


def _smooth(seed, width, height, low=5):
    rng = np.random.default_rng(seed)
    grid = rng.integers(20, 236, size=(low, low, 3), dtype=np.uint8)
    return cv2.resize(grid, (width, height), interpolation=cv2.INTER_CUBIC)


def _background(seed=20261226):
    rng = np.random.default_rng(seed)
    grid = rng.integers(70, 150, size=(14, 24, 3), dtype=np.uint8)
    return cv2.resize(grid, (1920, 1080), interpolation=cv2.INTER_CUBIC)


def _paste(frame, template, x, y):
    h, w = template.shape[:2]
    frame[y:y + h, x:x + w] = template
    return frame


TEMPLATE_SIZES = {
    **{key: (200, 60) for key in SCREEN_TEMPLATES.values()},
    **{key: (76, 76) for key in TARGET_TEMPLATES.values()},
    BUTTON_CLAIM_TEMPLATE: (170, 52),
    PROMPT_EXPOSE_TEMPLATE: (184, 44),
    **{key: (46, 46) for key in PATROL_TEMPLATES},
}


@dataclass
class _Box:
    name: str


class _FakeMatch:
    def __init__(self, score, x=100, y=100, width=100, height=40):
        self.score = float(score)
        self.x = int(x)
        self.y = int(y)
        self.width = int(width)
        self.height = int(height)
        self.scale = 1.0
        self.mode = "raw"


class _TemplateDir:
    def __init__(self):
        self.root = Path(tempfile.mkdtemp(prefix="street_hunt_vision_"))
        self.images = {}
        for index, key in enumerate(REQUIRED_TEMPLATES):
            width, height = TEMPLATE_SIZES[key]
            # Distinct seeds and colour grids per template.
            grid = np.random.default_rng(1000 + index)
            low = grid.integers(0, 256, size=(6, 6, 3), dtype=np.uint8).astype(np.float32)
            low[:, :, index % 3] = np.clip(low[:, :, index % 3] * 1.15 + 25, 0, 255)
            image = cv2.resize(low.astype(np.uint8), (width, height), interpolation=cv2.INTER_CUBIC)
            self.images[key] = image
            path = self.root / f"{key}.png"
            ok, encoded = cv2.imencode(".png", image)
            if not ok:
                raise RuntimeError("PNG encoding failed")
            path.write_bytes(encoded.tobytes())

    def cleanup(self):
        shutil.rmtree(self.root, ignore_errors=True)


class TestStreetHuntVisionSynthetic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gallery = _TemplateDir()
        calibration = load_calibration()
        cls.profile = replace(calibration.profile_for(1920, 1080), verified=True)
        cls.templates = cls.gallery.images

    @classmethod
    def tearDownClass(cls):
        cls.gallery.cleanup()

    def _vision(self, ocr=None, threshold=0.86, **_):
        return StreetVision(
            self.profile, ocr=ocr, threshold=threshold, directory=self.gallery.root,
        )

    def _screen_frame(self, screen, seed=20261226):
        frame = _background(seed)
        key = SCREEN_TEMPLATES[screen]
        return _paste(frame, self.templates[key], 90, 56)

    # ---- unreadable / unknown input --------------------------------------
    def test_empty_and_unknown_frames_never_produce_signals(self):
        vision = self._vision()
        for frame in (
            None,
            np.zeros((0, 0, 3), dtype=np.uint8),
            np.zeros((1080, 1920, 3), dtype=np.uint8),
            _background(7),
            np.zeros((1080, 1920), dtype=np.uint8),
            np.zeros((1080, 1920, 4), dtype=np.uint8),
            np.zeros((1080, 1920, 5), dtype=np.uint8),
            np.zeros((4, 4, 3), dtype=np.uint8),
            np.zeros((4, 4), dtype=np.uint8),
            np.arange(48, dtype=np.uint8),
        ):
            obs = vision.observe(frame)
            self.assertEqual(obs.screen, SCREEN_UNKNOWN, msg=str(getattr(frame, "shape", None)))
            self.assertIsNone(obs.target)
            self.assertFalse(obs.expose_prompt)
            self.assertIsNone(obs.claim_button)
            self.assertIsNone(obs.claim_cost)
            self.assertIsNone(obs.idle_remaining)
            self.assertEqual(obs.patrol, ())

    def test_unknown_frame_has_no_claim_button_even_with_button_image(self):
        # A claim button image alone, with no recognised claim-offer screen, is
        # not enough to authorise a claim.
        frame = _background(11)
        _paste(frame, self.templates[BUTTON_CLAIM_TEMPLATE], 880, 820)
        obs = self._vision(ocr=lambda image: [_Box("消耗 10 空闲行程"), _Box("剩余 100/300")]).observe(frame)
        self.assertEqual(obs.screen, SCREEN_UNKNOWN)
        self.assertIsNone(obs.claim_button)

    # ---- screen recognition -------------------------------------------------
    def test_each_registered_screen_is_recognised_on_its_own(self):
        vision = self._vision()
        for screen in SCREEN_TEMPLATES:
            obs = vision.observe(self._screen_frame(screen))
            self.assertEqual(obs.screen, screen, msg=screen)

    def test_non_world_screens_carry_no_world_signals(self):
        vision = self._vision(ocr=lambda image: [])
        for screen in (SCREEN_BATTLE, SCREEN_DEFEAT, SCREEN_RESULTS, SCREEN_CLAIM_RECEIPT):
            obs = vision.observe(self._screen_frame(screen, seed=31))
            self.assertEqual(obs.screen, screen)
            self.assertIsNone(obs.target)
            self.assertFalse(obs.expose_prompt)
            self.assertIsNone(obs.claim_button)
            self.assertIsNone(obs.claim_cost)
            self.assertIsNone(obs.idle_remaining)

    def test_screen_ambiguity_is_treated_as_unknown(self):
        class _Scores(StreetVision):
            def __init__(self, scores):
                self.scores = scores
                self.threshold = 0.86
                self._templates = {}

            def _best(self, key, image):
                score = self.scores.get(key)
                return None if score is None else _FakeMatch(score)

        close = _Scores({"screen_world": 0.95, "screen_results": 0.94})
        self.assertEqual(close._screen(np.zeros((10, 10, 3), dtype=np.uint8)), SCREEN_UNKNOWN)
        clear = _Scores({"screen_world": 0.95, "screen_results": 0.90})
        self.assertEqual(clear._screen(np.zeros((10, 10, 3), dtype=np.uint8)), SCREEN_WORLD)
        none = _Scores({})
        self.assertEqual(none._screen(np.zeros((10, 10, 3), dtype=np.uint8)), SCREEN_UNKNOWN)
        single = _Scores({"screen_claim_offer": 0.87})
        self.assertEqual(single._screen(np.zeros((10, 10, 3), dtype=np.uint8)), SCREEN_CLAIM_OFFER)

    # ---- world targets -------------------------------------------------------
    def test_world_targets_and_prompt(self):
        vision = self._vision()
        kinds = {"werewolf": "target_werewolf", "corpse": "target_corpse", "banshee": "target_banshee"}
        for index, (kind, key) in enumerate(kinds.items()):
            frame = _background(40 + index)
            _paste(frame, self.templates[SCREEN_TEMPLATES[SCREEN_WORLD]], 90, 56)
            tx, ty = 900, 480
            _paste(frame, self.templates[key], tx, ty)
            _paste(frame, self.templates[PROMPT_EXPOSE_TEMPLATE], 720, 780)
            obs = vision.observe(frame)
            self.assertEqual(obs.screen, SCREEN_WORLD)
            self.assertIsNotNone(obs.target, msg=kind)
            self.assertEqual(obs.target.kind, kind)
            th, tw = self.templates[key].shape[:2]
            self.assertLessEqual(abs(obs.target.x - (tx + tw // 2.0)), 2.5)
            self.assertLessEqual(abs(obs.target.y - (ty + th // 2.0)), 2.5)
            self.assertGreaterEqual(obs.target.score, 0.86)
            self.assertTrue(obs.expose_prompt)
            self.assertIsNone(obs.claim_button)

    def test_world_without_target_or_prompt_has_no_signals(self):
        vision = self._vision()
        frame = self._screen_frame(SCREEN_WORLD, seed=77)
        obs = vision.observe(frame)
        self.assertEqual(obs.screen, SCREEN_WORLD)
        self.assertIsNone(obs.target)
        self.assertFalse(obs.expose_prompt)

    def test_world_prompt_without_target_does_not_invent_a_target(self):
        vision = self._vision()
        frame = self._screen_frame(SCREEN_WORLD, seed=78)
        _paste(frame, self.templates[PROMPT_EXPOSE_TEMPLATE], 720, 780)
        obs = vision.observe(frame)
        self.assertEqual(obs.screen, SCREEN_WORLD)
        self.assertIsNone(obs.target)
        self.assertTrue(obs.expose_prompt)

    # ---- claim offer ---------------------------------------------------------
    def _claim_frame(self):
        frame = _background(91)
        _paste(frame, self.templates[SCREEN_TEMPLATES[SCREEN_CLAIM_OFFER]], 90, 56)
        _paste(frame, self.templates[BUTTON_CLAIM_TEMPLATE], 880, 820)
        return frame

    def test_claim_offer_reads_button_cost_and_balance(self):
        seen = {}

        def ocr(image):
            seen["shape"] = image.shape
            return [_Box("领取奖励"), _Box("消耗 10 空闲行程"), _Box("当前空闲行程 125/300")]

        vision = self._vision(ocr=ocr)
        obs = vision.observe(self._claim_frame())
        self.assertEqual(obs.screen, SCREEN_CLAIM_OFFER)
        self.assertEqual(seen["shape"], (1080, 1920, 3))
        self.assertIsNotNone(obs.claim_button)
        bh, bw = self.templates[BUTTON_CLAIM_TEMPLATE].shape[:2]
        self.assertLessEqual(abs(obs.claim_button.x - (880 + bw // 2.0)), 2.5)
        self.assertLessEqual(abs(obs.claim_button.y - (820 + bh // 2.0)), 2.5)
        self.assertEqual(obs.claim_cost, 10)
        self.assertEqual(obs.idle_remaining, 125)

    def test_claim_offer_accepts_fullwidth_slash_and_twenty_cost(self):
        texts = [_Box("消耗 20 空闲行程"), _Box("剩余 300／300")]
        vision = self._vision(ocr=lambda image: texts)
        obs = vision.observe(self._claim_frame())
        self.assertEqual(obs.claim_cost, 20)
        self.assertEqual(obs.idle_remaining, 300)

    def test_claim_offer_unsupported_cost_is_reported_verbatim(self):
        vision = self._vision(ocr=lambda image: [_Box("消耗 30 空闲行程"), _Box("剩余 200/300")])
        obs = vision.observe(self._claim_frame())
        self.assertEqual(obs.claim_cost, 30)
        self.assertIsNotNone(obs.claim_button)

    def test_claim_offer_conflicting_cost_or_missing_balance_is_none(self):
        vision = self._vision(ocr=lambda image: [
            _Box("消耗 10 空闲行程"), _Box("消耗 20 空闲行程"), _Box("剩余 120/300"),
        ])
        obs = vision.observe(self._claim_frame())
        self.assertIsNone(obs.claim_cost)
        self.assertEqual(obs.idle_remaining, 120)

        vision = self._vision(ocr=lambda image: [
            _Box("消耗 10 空闲行程"), _Box("剩余 120/300"), _Box("剩余 121/300"),
        ])
        obs = vision.observe(self._claim_frame())
        self.assertEqual(obs.claim_cost, 10)
        self.assertIsNone(obs.idle_remaining)

        vision = self._vision(ocr=lambda image: [_Box("消耗 10 空闲行程"), _Box("剩余 120")])
        obs = vision.observe(self._claim_frame())
        self.assertIsNone(obs.idle_remaining)

    def test_claim_offer_without_button_has_no_claim_signal(self):
        frame = _background(91)
        _paste(frame, self.templates[SCREEN_TEMPLATES[SCREEN_CLAIM_OFFER]], 90, 56)
        vision = self._vision(ocr=lambda image: [_Box("消耗 10 空闲行程"), _Box("剩余 120/300")])
        obs = vision.observe(frame)
        self.assertEqual(obs.screen, SCREEN_CLAIM_OFFER)
        self.assertIsNone(obs.claim_button)
        self.assertEqual(obs.claim_cost, 10)

    def test_claim_offer_without_ocr_text_has_no_numbers(self):
        vision = self._vision(ocr=lambda image: [])
        obs = vision.observe(self._claim_frame())
        self.assertIsNotNone(obs.claim_button)
        self.assertIsNone(obs.claim_cost)
        self.assertIsNone(obs.idle_remaining)

    # ---- map patrol points -----------------------------------------------------
    def test_find_patrol_returns_only_requested_detected_pins(self):
        frame = _background(120)
        _paste(frame, self.templates[patrol_template(3)], 1500, 380)
        _paste(frame, self.templates[patrol_template(7)], 1180, 640)
        vision = self._vision()
        only7 = vision.find_patrol(frame, (7,))
        self.assertEqual([pin.point for pin in only7], [7])
        th, tw = self.templates[patrol_template(7)].shape[:2]
        self.assertLessEqual(abs(only7[0].x - (1180 + tw // 2.0)), 2.5)
        self.assertLessEqual(abs(only7[0].y - (640 + th // 2.0)), 2.5)
        self.assertGreaterEqual(only7[0].score, 0.86)

        both = vision.find_patrol(frame, tuple(range(1, 17)))
        self.assertEqual(sorted(pin.point for pin in both), [3, 7])
        self.assertEqual(vision.find_patrol(frame, (5,)), ())
        self.assertEqual(vision.find_patrol(None, (7,)), ())
        self.assertEqual(vision.find_patrol(frame, (0, 17, 7)), tuple(only7))

    def test_patrol_lookup_ignores_unrequested_pins_and_stops_on_unknown_frame(self):
        vision = self._vision()
        frame = _background(121)
        _paste(frame, self.templates[patrol_template(1)], 300, 300)
        self.assertEqual(vision.find_patrol(frame, (2,)), ())
        self.assertEqual(vision.find_patrol(np.zeros((10, 10, 3), dtype=np.uint8), (1,)), ())

    # ---- 16:9 native-resolution round trips (synthetic, not real samples) ----
    def _native_frame(self, width, height):
        base = _background(150)
        _paste(base, self.templates[SCREEN_TEMPLATES[SCREEN_WORLD]], 90, 56)
        _paste(base, self.templates["target_banshee"], 900, 480)
        _paste(base, self.templates[PROMPT_EXPOSE_TEMPLATE], 720, 780)
        _paste(base, self.templates[patrol_template(9)], 1300, 700)
        interpolation = cv2.INTER_AREA if width < 1920 else cv2.INTER_LINEAR
        return cv2.resize(base, (width, height), interpolation=interpolation)

    def test_16_9_native_resolutions_round_trip_synthetic(self):
        vision = self._vision()
        for width, height in ((2304, 1296), (1920, 1080), (1280, 720)):
            native = self._native_frame(width, height)
            obs = vision.observe(native)
            self.assertEqual(obs.screen, SCREEN_WORLD, msg=f"{width}x{height}")
            self.assertIsNotNone(obs.target, msg=f"{width}x{height}")
            self.assertEqual(obs.target.kind, "banshee")
            th, tw = self.templates["target_banshee"].shape[:2]
            self.assertLessEqual(abs(obs.target.x - (900 + tw // 2.0)), 3.0, msg=f"{width}x{height}")
            self.assertLessEqual(abs(obs.target.y - (480 + th // 2.0)), 3.0, msg=f"{width}x{height}")
            self.assertTrue(obs.expose_prompt, msg=f"{width}x{height}")
            pins = vision.find_patrol(native, (9,))
            self.assertEqual([pin.point for pin in pins], [9], msg=f"{width}x{height}")
            self.assertLessEqual(abs(pins[0].x - 1323), 4.0, msg=f"{width}x{height}")
            self.assertLessEqual(abs(pins[0].y - 723), 4.0, msg=f"{width}x{height}")


if __name__ == "__main__":
    unittest.main()
