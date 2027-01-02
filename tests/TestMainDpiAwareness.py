"""Unit tests for early Windows DPI awareness setup in main.py."""
from __future__ import annotations

import ast
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import main as app_main

ROOT = Path(__file__).resolve().parents[1]


class _FakeDll:
    def __init__(self, **funcs):
        for name, fn in funcs.items():
            setattr(self, name, fn)


class TestMainDpiAwareness(unittest.TestCase):
    def test_non_windows_returns_early(self):
        with patch.object(app_main.os, "name", "posix"), \
                patch.object(app_main.ctypes, "WinDLL", create=True) as win_dll:
            self.assertEqual(app_main.configure_dpi_awareness(), "non-windows")
            win_dll.assert_not_called()

    def test_shcore_success_sets_per_monitor_v1(self):
        setter = Mock(return_value=0)
        shcore = _FakeDll(SetProcessDpiAwareness=setter)
        with patch.object(app_main.os, "name", "nt"), \
                patch.object(app_main.ctypes, "WinDLL", return_value=shcore, create=True) as win_dll:
            self.assertEqual(app_main.configure_dpi_awareness(), "set")
        win_dll.assert_called_once_with("shcore")
        setter.assert_called_once_with(2)

    def test_shcore_access_denied_returns_access_denied(self):
        setter = Mock(return_value=-2147024891)
        shcore = _FakeDll(SetProcessDpiAwareness=setter)
        with patch.object(app_main.os, "name", "nt"), \
                patch.object(app_main.ctypes, "WinDLL", return_value=shcore, create=True):
            self.assertEqual(app_main.configure_dpi_awareness(), "access-denied")

    def test_shcore_other_hresult_is_formatted_hex(self):
        setter = Mock(return_value=-2147024809)  # E_INVALIDARG (0x80070057)
        shcore = _FakeDll(SetProcessDpiAwareness=setter)
        with patch.object(app_main.os, "name", "nt"), \
                patch.object(app_main.ctypes, "WinDLL", return_value=shcore, create=True):
            self.assertEqual(app_main.configure_dpi_awareness(), "hresult:0x80070057")

    def test_shcore_failure_falls_back_to_user32(self):
        fallback_fn = Mock(return_value=1)
        user32 = _FakeDll(SetProcessDPIAware=fallback_fn)

        def fake_windll(name):
            if name == "shcore":
                raise OSError("shcore missing")
            if name == "user32":
                return user32
            raise AssertionError(f"unexpected DLL {name}")

        with patch.object(app_main.os, "name", "nt"), \
                patch.object(app_main.ctypes, "WinDLL", side_effect=fake_windll, create=True):
            self.assertEqual(app_main.configure_dpi_awareness(), "fallback")
        fallback_fn.assert_called_once_with()

    def test_user32_zero_or_exception_returns_failed(self):
        fallback_zero = Mock(return_value=0)
        user32_zero = _FakeDll(SetProcessDPIAware=fallback_zero)

        def fake_windll_zero(name):
            if name == "shcore":
                raise OSError("shcore missing")
            return user32_zero

        with patch.object(app_main.os, "name", "nt"), \
                patch.object(app_main.ctypes, "WinDLL", side_effect=fake_windll_zero, create=True):
            self.assertEqual(app_main.configure_dpi_awareness(), "failed")

        with patch.object(app_main.os, "name", "nt"), \
                patch.object(app_main.ctypes, "WinDLL", side_effect=OSError("unavailable"), create=True):
            self.assertEqual(app_main.configure_dpi_awareness(), "failed")

    def test_main_block_configures_dpi_before_runtime_and_butler_cli(self):
        tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
        main_body = None
        for node in tree.body:
            if isinstance(node, ast.If) and isinstance(node.test, ast.Compare):
                if (
                    isinstance(node.test.left, ast.Name)
                    and node.test.left.id == "__name__"
                    and len(node.test.comparators) == 1
                    and isinstance(node.test.comparators[0], ast.Constant)
                    and node.test.comparators[0].value == "__main__"
                ):
                    main_body = node.body
                    break
        self.assertIsNotNone(main_body, "__main__ block not found in main.py")

        call_order = []
        for stmt in main_body:
            for sub in ast.walk(stmt):
                if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name):
                    if sub.func.id in ("configure_dpi_awareness", "prepare_portable_runtime", "butler_cli_main", "install_ok_compat"):
                        call_order.append(sub.func.id)
        self.assertIn("configure_dpi_awareness", call_order)
        self.assertIn("prepare_portable_runtime", call_order)
        self.assertIn("butler_cli_main", call_order)
        self.assertLess(
            call_order.index("configure_dpi_awareness"),
            call_order.index("prepare_portable_runtime"),
        )
        self.assertLess(
            call_order.index("configure_dpi_awareness"),
            call_order.index("butler_cli_main"),
        )


if __name__ == "__main__":
    unittest.main()
