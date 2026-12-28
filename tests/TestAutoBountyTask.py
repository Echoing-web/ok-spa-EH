"""Offline failure-reporting tests for AutoBountyTask (no game or real input)."""
from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

import src.tasks.AutoBountyTask as module
from src.bounty.navigation import NavigationError
from src.tasks.AutoBountyTask import AutoBountyTask


class StrictLogger:
    """Same single-message warning signature as the ok Logger."""

    def __init__(self):
        self.warnings = []

    def warning(self, message):
        self.warnings.append(message)


class FailureReportingTests(unittest.TestCase):
    def test_navigation_failure_keeps_the_original_reason(self):
        task = object.__new__(AutoBountyTask)
        task.log_info = Mock()
        task.log_error = Mock()
        logger = StrictLogger()
        reason = "主菜单第二页没找到「悬赏缉录」"
        with patch.object(module, "logger", logger), patch.object(
            module, "BountySession", side_effect=NavigationError(reason)
        ):
            task.run()

        expected = f"Auto Bounty failed: {reason}"
        self.assertEqual(task.last_error, reason)
        self.assertEqual(logger.warnings, [expected])
        task.log_error.assert_called_once_with(expected)
        task.log_info.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class BountyScopeTaskConfigTests(unittest.TestCase):
    def test_scope_config_default_options_and_validation(self):
        from unittest.mock import Mock

        task = AutoBountyTask(Mock(), None)
        self.assertEqual(task.default_config["Bounty Scope"], "All")
        self.assertEqual(task.config_type["Bounty Scope"]["options"], ["All", "Small Only"])
        self.assertIn("Bounty Scope", task.config_description)
        self.assertIsNone(task.validate_config("Bounty Scope", "All"))
        self.assertIsNone(task.validate_config("Bounty Scope", "Small Only"))
        for value in ("small_only", "", None, 1, "Unknown"):
            with self.subTest(value=value):
                self.assertIn(
                    "must be All or Small Only",
                    task.validate_config("Bounty Scope", value),
                )
        self.assertIsNone(task.validate_config("Other", "ignored"))
