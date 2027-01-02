"""Offline tests for Unicode-safe OpenCV image I/O and template loading."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

from src.image_io import safe_imread, safe_imwrite


class TestImageIo(unittest.TestCase):
    def test_roundtrip_unicode_directory_and_filename_png(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "中文目录_白银之城" / "兑换码入口_测试.png"
            img = np.zeros((24, 32, 3), dtype=np.uint8)
            img[4:20, 8:24] = (30, 140, 220)

            self.assertTrue(safe_imwrite(target, img))
            self.assertTrue(target.is_file())

            loaded_color = safe_imread(target, cv2.IMREAD_COLOR)
            self.assertIsNotNone(loaded_color)
            self.assertEqual(loaded_color.shape, img.shape)
            np.testing.assert_array_equal(loaded_color, img)

            loaded_gray = safe_imread(str(target), cv2.IMREAD_GRAYSCALE)
            self.assertIsNotNone(loaded_gray)
            self.assertEqual(loaded_gray.shape, (24, 32))

    def test_roundtrip_explicit_extension_without_suffix(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "模板输出" / "无扩展名图片"
            img = np.full((16, 16, 3), 180, dtype=np.uint8)

            self.assertTrue(safe_imwrite(target, img, ext="png"))
            loaded = safe_imread(target)
            self.assertIsNotNone(loaded)
            np.testing.assert_array_equal(loaded, img)

    def test_missing_file_raises_file_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "不存在的目录" / "missing.png"
            with self.assertRaises(FileNotFoundError):
                safe_imread(missing)

    def test_empty_or_corrupt_file_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp) / "空文件.png"
            empty.write_bytes(b"")
            self.assertIsNone(safe_imread(empty))

            corrupt = Path(tmp) / "损坏图片.png"
            corrupt.write_bytes(b"not-a-valid-png")
            self.assertIsNone(safe_imread(corrupt))

    def test_write_without_extension_raises_value_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "no_ext"
            img = np.zeros((8, 8, 3), dtype=np.uint8)
            with self.assertRaises(ValueError):
                safe_imwrite(target, img)

    def test_loads_real_chinese_asset_template(self):
        assets = Path(__file__).resolve().parents[1] / "assets" / "templates"
        target = assets / "兑换码入口_1920x1080_50_858.png"
        if not target.is_file():
            self.skipTest("Chinese template asset missing")
        loaded = safe_imread(target, cv2.IMREAD_COLOR)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.ndim, 3)


if __name__ == "__main__":
    unittest.main()
