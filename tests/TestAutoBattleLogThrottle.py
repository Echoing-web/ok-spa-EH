"""Regression tests for AutoBattleTask State info_set log throttling."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

import numpy as np

from src.tasks.AutoBattleTask import AutoBattleTask, logger as battle_logger


class TestAutoBattleLogThrottle(unittest.TestCase):
    def _make_task(self):
        executor = Mock()
        executor.interaction = None
        task = AutoBattleTask(executor, None)
        task.config = dict(task.default_config)
        task.info = {}

        def record_info(key, value):
            task.info[key] = value

        task.info_set = Mock(side_effect=record_info)
        return task

    def test_repeated_waiting_state_is_throttled_without_debug_spam(self):
        task = self._make_task()
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        clock = [100.0]
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock, return_value=frame), \
                patch("src.tasks.AutoBattleTask.find_resolve_prompt", return_value=None), \
                patch("src.tasks.AutoBattleTask.find_dodge_prompt", return_value=None), \
                patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=None) as find_hud, \
                patch("src.tasks.AutoBattleTask.time.monotonic", side_effect=lambda: clock[0]), \
                patch("src.tasks.AutoBattleTask.record_diagnostic"), \
                patch.object(battle_logger, "debug", wraps=battle_logger.debug) as debug_log:
            for t in (100.0, 100.2, 105.0, 129.9):
                clock[0] = t
                self.assertFalse(task.run())
            self.assertEqual(find_hud.call_count, 4)
            self.assertEqual(task.info_set.call_count, 1)
            self.assertEqual(task.info_set.call_args.args, ("State", "Waiting for Combat HUD"))
            debug_log.assert_not_called()

            clock[0] = 130.0
            self.assertFalse(task.run())
            self.assertEqual(task.info_set.call_count, 2)

    def test_state_transitions_emit_immediately(self):
        task = self._make_task()
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        hud = SimpleNamespace(confidence=0.9)
        clock = [200.0]
        with patch.object(task, "_is_foreground", return_value=True), \
                patch.object(AutoBattleTask, "frame", new_callable=PropertyMock, return_value=frame), \
                patch("src.tasks.AutoBattleTask.find_resolve_prompt", return_value=None), \
                patch("src.tasks.AutoBattleTask.find_dodge_prompt", return_value=None), \
                patch("src.tasks.AutoBattleTask.find_combat_hud", side_effect=[None, hud, None]), \
                patch("src.tasks.AutoBattleTask.find_locked_marker", return_value=None), \
                patch("src.tasks.AutoBattleTask.send_lock_click", return_value=True), \
                patch("src.tasks.AutoBattleTask.record_diagnostic"), \
                patch("src.tasks.AutoBattleTask.time.monotonic", side_effect=lambda: clock[0]), \
                patch.object(task, "mouse_down"), \
                patch.object(task, "mouse_up"):
            task.run()
            clock[0] = 200.5
            task.run()
            clock[0] = 201.0
            task.run()

        states = [call.args for call in task.info_set.call_args_list]
        self.assertEqual(
            states,
            [
                ("State", "Waiting for Combat HUD"),
                ("State", "Attacking"),
                ("State", "Waiting for Combat HUD"),
            ],
        )

    def test_external_info_change_triggers_immediate_reemit(self):
        task = self._make_task()
        clock = [300.0]
        with patch("src.tasks.AutoBattleTask.time.monotonic", side_effect=lambda: clock[0]):
            self.assertTrue(task._set_state_info("Attacking"))
            clock[0] = 301.0
            self.assertFalse(task._set_state_info("Attacking"))
            # External overwrite of task.info["State"] must cause immediate re-emit
            task.info["State"] = "Overwritten"
            clock[0] = 302.0
            self.assertTrue(task._set_state_info("Attacking"))
            self.assertEqual(task.info["State"], "Attacking")
            self.assertEqual(task.info_set.call_count, 2)

    def test_info_set_exception_does_not_advance_cache(self):
        task = self._make_task()
        calls = {"n": 0}

        def flaky_info_set(key, value):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("transient logger error")
            task.info[key] = value

        task.info_set = Mock(side_effect=flaky_info_set)
        clock = [400.0]
        with patch("src.tasks.AutoBattleTask.time.monotonic", side_effect=lambda: clock[0]):
            with self.assertRaises(RuntimeError):
                task._set_state_info("Waiting for Game")
            self.assertIsNone(task._last_info_state)
            self.assertIsNone(task._last_info_state_at)

            # Immediately retrying within interval must succeed instead of being throttled
            clock[0] = 400.5
            self.assertTrue(task._set_state_info("Waiting for Game"))
            self.assertEqual(task._last_info_state, "Waiting for Game")
            self.assertEqual(task._last_info_state_at, 400.5)
            self.assertEqual(task.info["State"], "Waiting for Game")


if __name__ == "__main__":
    unittest.main()
