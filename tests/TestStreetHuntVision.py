"""Real-template and real-recogniser tests for the street hunt adapter.

The glyph composites paste the upstream cropped 1920x1080 templates onto plain
frames, so these tests exercise the real ``_seen`` template matching of
``street_vision`` (not a synthetic stand-in).  They are NOT native full-frame
game captures and do not enable any profile: the shipped calibration keeps all
profiles unverified, and these tests inject an in-memory verified flag only to
exercise the detection code.  2304x1296 / 1280x720 only check that the adapter
re-normalises a 16:9 frame to the 1920x1080 reference.
"""
from __future__ import annotations

import unittest
from dataclasses import replace

import cv2
import numpy as np

from src.frame_geometry import resize_reference
from src.street_hunt import street_vision as sv
from src.street_hunt.calibration import (
    STREET_TEMPLATES,
    TEMPLATE_ROOT,
    load_calibration,
    resolve_profile,
)
from src.street_hunt.model import HuntExit, PAGE_UNKNOWN, PAGE_WORLD
from src.street_hunt.vision import StreetVision


def _glyph(name: str) -> np.ndarray:
    return cv2.imdecode(
        np.fromfile(TEMPLATE_ROOT / STREET_TEMPLATES[name], np.uint8), cv2.IMREAD_GRAYSCALE,
    )


def _composite(name: str | None, size=(1920, 1080)) -> np.ndarray:
    frame = np.zeros((1080, 1920, 3), np.uint8)
    if name is not None:
        glyph = _glyph(name)
        x0, y0, _x1, _y1 = sv.GLYPHS[name][1]
        h, w = glyph.shape
        if name == "mark":
            # MARK reads red-minus-max(blue, green): put the glyph in red only.
            frame[y0:y0 + h, x0:x0 + w, 2] = glyph
        else:
            frame[y0:y0 + h, x0:x0 + w, :] = glyph[..., None]
    if size != (1920, 1080):
        frame = cv2.resize(frame, size, interpolation=cv2.INTER_CUBIC)
    return frame


class TestStreetHuntRealGlyphs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Test fixture only: the shipped table has no verified profile (no
        # native full frames); force the flag on a copy for detection tests.
        base = load_calibration().profile_for(1920, 1080)
        assert base is not None
        cls.profile = replace(base, verified=True)
        cls.vision = StreetVision(cls.profile, task=None)

    def test_shipped_templates_are_native_files_for_every_glyph(self):
        self.assertTrue(str(TEMPLATE_ROOT).replace("\\", "/").endswith("assets/street_hunt/templates"))
        for key in ("aim", "lock", "expose", "mark"):
            path = TEMPLATE_ROOT / STREET_TEMPLATES[key]
            self.assertTrue(path.is_file(), path)
            glyph = _glyph(key)
            self.assertGreater(min(glyph.shape[:2]), 10)

    def test_empty_frame_has_no_signal_and_never_a_world_page(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        self.assertIsNone(self.vision.ring(frame))
        self.assertFalse(self.vision.alarmed(frame))
        self.assertIsNone(self.vision.watching(frame))
        self.assertFalse(self.vision.can_expose(frame))
        self.assertFalse(self.vision.targeted(frame))
        self.assertFalse(self.vision.fight_visible(frame))
        self.assertIsNone(self.vision.marker(frame))
        self.assertIsNone(self.vision.offer(frame))
        self.assertIsNone(self.vision.give_up(frame))
        self.assertIsNone(self.vision.balance(frame))
        self.assertIsNone(self.vision.page(frame))

    def test_real_aim_and_lock_glyphs_map_to_watching_states(self):
        self.assertEqual(self.vision.watching(_composite("aim")), sv.AIM)
        self.assertEqual(self.vision.watching(_composite("lock")), sv.LOCK)

    def test_real_expose_glyph_enables_expose_prompt(self):
        frame = _composite("expose")
        self.assertTrue(self.vision.can_expose(frame))
        self.assertIsNone(self.vision.watching(frame))
        self.assertFalse(self.vision.targeted(frame))

    def test_real_mark_glyph_maps_to_targeted(self):
        frame = _composite("mark")
        self.assertTrue(self.vision.targeted(frame))
        self.assertFalse(self.vision.can_expose(frame))
        self.assertIsNone(self.vision.watching(frame))

    def test_other_glyphs_do_not_cross_trigger(self):
        aim, lock, expose, mark = (_composite(n) for n in ("aim", "lock", "expose", "mark"))
        self.assertFalse(sv.can_expose(aim) or sv.can_expose(lock) or sv.can_expose(mark))
        self.assertFalse(sv.targeted(aim) or sv.targeted(lock) or sv.targeted(expose))
        self.assertNotEqual(self.vision.watching(expose), sv.LOCK)
        self.assertNotEqual(self.vision.watching(mark), sv.LOCK)

    def test_reference_accepts_three_16_9_sizes_and_rejects_16_10(self):
        for w, h in ((2304, 1296), (1920, 1080), (1280, 720)):
            ref = StreetVision.reference(np.zeros((h, w, 3), np.uint8))
            self.assertIsNotNone(ref)
            self.assertEqual(ref.shape[:2], (1080, 1920))
        self.assertIsNone(StreetVision.reference(np.zeros((1080, 1728, 3), np.uint8)))
        self.assertIsNone(StreetVision.reference(np.zeros((1440, 2304, 3), np.uint8)))
        self.assertIsNone(StreetVision.reference(np.zeros((1080, 1920, 4), np.uint8)[:, :, :3].copy()[:, :1728]))
        self.assertIsNone(StreetVision.reference("not a frame"))

    def test_rescaled_16_9_composites_still_detect_after_normalisation(self):
        # Only the adapter's normalisation is checked here; the 2304x1296 and
        # 1280x720 profiles stay unverified because these are rescaled synthetic
        # composites, not native captures.
        for size in ((2304, 1296), (1280, 720)):
            self.assertTrue(self.vision.can_expose(_composite("expose", size)), size)
            self.assertTrue(self.vision.targeted(_composite("mark", size)), size)
            self.assertEqual(self.vision.watching(_composite("lock", size)), sv.LOCK, size)

    def test_unverified_profiles_fail_closed_at_resolve(self):
        cal = load_calibration()
        for w, h in ((2304, 1296), (1920, 1080), (1280, 720), (1920, 1200)):
            with self.assertRaises(HuntExit, msg=f"{w}x{h}"):
                resolve_profile(w, h, cal)


if __name__ == "__main__":
    unittest.main()
