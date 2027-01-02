"""Offline unit tests for PauseHotkey fallback and OverlayHotkey warning downgrade."""

from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.compat.ok_script import run_controls_adapter as adapter
from src.ui_text_zh_tw import ZH_TW_TEXT


class TestHotkeyFallback(unittest.TestCase):
    def tearDown(self):
        adapter.release_pause_hotkey()
        adapter.release_overlay_hotkey()

    def _fake_app(self):
        return SimpleNamespace(
            installNativeEventFilter=Mock(),
            removeNativeEventFilter=Mock(),
            aboutToQuit=SimpleNamespace(connect=Mock()),
        )

    def test_f10_free_registers_f10_without_fallback_notice(self):
        attempts = []

        def register(hotkey_id, modifiers, vk):
            attempts.append((hotkey_id, modifiers, vk))
            return True

        with (
            patch.object(adapter, "_register_hotkey", side_effect=register),
            patch.object(adapter, "_unregister_hotkey"),
            patch.object(adapter.QCoreApplication, "instance", return_value=self._fake_app()),
            patch.object(adapter, "_notify_hotkey_status") as notify,
        ):
            handler = adapter.install_pause_hotkey()

        self.assertIsNotNone(handler)
        self.assertEqual(handler.label, "F10")
        self.assertEqual(attempts, [(0x5342, 0x4000, 0x79)])
        notify.assert_not_called()

    def test_f10_occupied_falls_back_to_pause_never_f12(self):
        attempts = []

        def register(hotkey_id, modifiers, vk):
            attempts.append((modifiers, vk))
            return vk == 0x13  # Pause free, F10 occupied

        with (
            patch.object(adapter, "_register_hotkey", side_effect=register),
            patch.object(adapter, "_unregister_hotkey"),
            patch.object(adapter.QCoreApplication, "instance", return_value=self._fake_app()),
            patch.object(adapter, "_notify_hotkey_status") as notify,
        ):
            handler = adapter.install_pause_hotkey()

        self.assertIsNotNone(handler)
        self.assertEqual(handler.label, "Pause")
        self.assertEqual(attempts, [(0x4000, 0x79), (0x4000, 0x13)])
        self.assertTrue(all(vk != 0x7B for _, vk in attempts))  # Never F12
        notify.assert_called_once()
        self.assertIn("Pause", notify.call_args.args[0])
        self.assertFalse(notify.call_args.kwargs.get("error"))

    def test_f10_and_pause_occupied_falls_back_to_ctrl_alt_f10(self):
        attempts = []

        def register(hotkey_id, modifiers, vk):
            attempts.append((modifiers, vk))
            return modifiers == 0x4003 and vk == 0x79

        with (
            patch.object(adapter, "_register_hotkey", side_effect=register),
            patch.object(adapter, "_unregister_hotkey"),
            patch.object(adapter.QCoreApplication, "instance", return_value=self._fake_app()),
            patch.object(adapter, "_notify_hotkey_status") as notify,
        ):
            handler = adapter.install_pause_hotkey()

        self.assertIsNotNone(handler)
        self.assertEqual(handler.label, "Ctrl+Alt+F10")
        self.assertEqual(attempts, [(0x4000, 0x79), (0x4000, 0x13), (0x4003, 0x79)])
        notify.assert_called_once()
        self.assertIn("Ctrl+Alt+F10", notify.call_args.args[0])
        self.assertFalse(notify.call_args.kwargs.get("error"))

    def test_all_pause_candidates_occupied_returns_none_and_notifies_error(self):
        with (
            patch.object(adapter, "_register_hotkey", return_value=False),
            patch.object(adapter.QCoreApplication, "instance", return_value=self._fake_app()),
            patch.object(adapter, "_notify_hotkey_status") as notify,
            patch.object(adapter.logger, "error") as log_error,
        ):
            self.assertIsNone(adapter.install_pause_hotkey())

        self.assertTrue(log_error.called)
        notify.assert_called_once()
        self.assertTrue(notify.call_args.kwargs.get("error"))

    def test_overlay_hotkey_failure_downgrades_to_warning_when_disabled(self):
        with (
            patch.object(adapter, "_register_hotkey", return_value=False),
            patch.object(adapter, "_log_overlay_enabled", return_value=False),
            patch.object(adapter.QCoreApplication, "instance", return_value=self._fake_app()),
            patch.object(adapter.logger, "warning") as log_warn,
            patch.object(adapter.logger, "error") as log_err,
            patch.object(adapter, "_notify_hotkey_status") as notify,
        ):
            self.assertIsNone(adapter.install_overlay_hotkey())

        log_warn.assert_called_once()
        log_err.assert_not_called()
        notify.assert_not_called()

    def test_overlay_hotkey_failure_notifies_and_logs_error_when_enabled(self):
        with (
            patch.object(adapter, "_register_hotkey", return_value=False),
            patch.object(adapter, "_log_overlay_enabled", return_value=True),
            patch.object(adapter.QCoreApplication, "instance", return_value=self._fake_app()),
            patch.object(adapter.logger, "error") as log_err,
            patch.object(adapter, "_notify_hotkey_status") as notify,
        ):
            self.assertIsNone(adapter.install_overlay_hotkey())

        log_err.assert_called_once()
        notify.assert_called_once()
        self.assertFalse(notify.call_args.kwargs.get("error"))

    def test_overlay_hotkey_exception_respects_overlay_enabled_state(self):
        with (
            patch.object(adapter, "_register_hotkey", side_effect=RuntimeError("boom")),
            patch.object(adapter, "_log_overlay_enabled", return_value=False),
            patch.object(adapter.QCoreApplication, "instance", return_value=self._fake_app()),
            patch.object(adapter.logger, "warning") as log_warn,
            patch.object(adapter.logger, "error") as log_err,
            patch.object(adapter, "_notify_hotkey_status") as notify,
        ):
            self.assertIsNone(adapter.install_overlay_hotkey())

        log_warn.assert_called_once()
        log_err.assert_not_called()
        notify.assert_not_called()

        with (
            patch.object(adapter, "_register_hotkey", side_effect=RuntimeError("boom")),
            patch.object(adapter, "_log_overlay_enabled", return_value=True),
            patch.object(adapter.QCoreApplication, "instance", return_value=self._fake_app()),
            patch.object(adapter.logger, "error") as log_err,
            patch.object(adapter, "_notify_hotkey_status") as notify,
        ):
            self.assertIsNone(adapter.install_overlay_hotkey())

        log_err.assert_called_once()
        notify.assert_called_once()
        self.assertFalse(notify.call_args.kwargs.get("error"))

    def test_hotkey_notifications_have_zh_tw_entries(self):
        expected_pairs = (
            (
                "全局暂停热键 F10 已被占用，已自动回退为 {label}。",
                "Global pause hotkey F10 is occupied; fell back to {label}.",
            ),
            (
                "全局暂停热键注册失败（F10 / Pause / Ctrl+Alt+F10 均被占用），请检查热键冲突或重启 ok-spa。",
                "Could not register global pause hotkey (F10 / Pause / Ctrl+Alt+F10 are all occupied). Check hotkey conflicts or restart ok-spa.",
            ),
            (
                "日志小窗热键 F8 已被占用，小窗仍会按设置显示但无法用 F8 切换。",
                "Log overlay hotkey F8 is occupied; the overlay will still follow settings but cannot be toggled with F8.",
            ),
        )
        for pair in expected_pairs:
            self.assertIn(pair, ZH_TW_TEXT)


if __name__ == "__main__":
    unittest.main()
