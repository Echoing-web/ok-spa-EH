"""Tests for tools/golden_replay.py offline screenshot replay harness."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tools import golden_replay


class GoldenReplayTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_dir = Path(self._tmp.name)

    def _save_png(self, rel: str, w: int, h: int, fill: int = 128) -> Path:
        p = self.tmp_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        img = np.full((h, w, 3), fill, dtype=np.uint8)
        ok, buf = cv2.imencode(".png", img)
        self.assertTrue(ok)
        p.write_bytes(buf.tobytes())
        return p

    def test_resolution_bucket_and_aspect_ratio(self):
        self.assertEqual("720p", golden_replay.resolution_bucket(1280, 720))
        self.assertEqual("1080p", golden_replay.resolution_bucket(1920, 1080))
        self.assertEqual("1440p", golden_replay.resolution_bucket(2560, 1440))
        self.assertEqual("4k", golden_replay.resolution_bucket(3840, 2160))
        self.assertTrue(golden_replay.is_aspect_16_9(1920, 1080))
        self.assertTrue(golden_replay.is_aspect_16_9(2560, 1440))
        self.assertFalse(golden_replay.is_aspect_16_9(1600, 1200))

    def test_unicode_path_record_and_verify_roundtrip(self):
        img_dir = self.tmp_dir / "实机截图"
        self._save_png("实机截图/高清1080.png", 1920, 1080)
        self._save_png("实机截图/方屏.png", 1000, 1000)
        manifest = self.tmp_dir / "manifest.json"

        rc_rec = golden_replay.main(["--dir", str(img_dir), "--record", str(manifest)])
        self.assertEqual(0, rc_rec)
        self.assertTrue(manifest.is_file())
        data = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(2, data["total"])

        rc_ver = golden_replay.main(["--dir", str(img_dir), "--verify", str(manifest)])
        self.assertEqual(0, rc_ver)

        # Mutate resolution -> verify must fail with mismatch
        self._save_png("实机截图/高清1080.png", 1280, 720)
        rc_fail = golden_replay.main(["--dir", str(img_dir), "--verify", str(manifest)])
        self.assertEqual(1, rc_fail)

        # Restore original resolution, then add an unexpected EXTRA file -> verify must fail
        self._save_png("实机截图/高清1080.png", 1920, 1080)
        self._save_png("实机截图/新增未登记.png", 1280, 720)
        rc_extra = golden_replay.main(["--dir", str(img_dir), "--verify", str(manifest)])
        self.assertEqual(1, rc_extra)

    def test_missing_or_empty_dir_returns_two(self):
        rc_missing = golden_replay.main(["--dir", str(self.tmp_dir / "does_not_exist")])
        self.assertEqual(2, rc_missing)

        empty_dir = self.tmp_dir / "empty"
        empty_dir.mkdir()
        rc_empty = golden_replay.main(["--dir", str(empty_dir)])
        self.assertEqual(2, rc_empty)

        rc_allowed = golden_replay.main(["--dir", str(empty_dir), "--allow-empty"])
        self.assertEqual(0, rc_allowed)

    def test_corrupt_image_fails_replay(self):
        bad_dir = self.tmp_dir / "bad"
        bad_dir.mkdir()
        (bad_dir / "broken.png").write_bytes(b"not a real png")
        rc = golden_replay.main(["--dir", str(bad_dir)])
        self.assertEqual(1, rc)


if __name__ == "__main__":
    unittest.main()
