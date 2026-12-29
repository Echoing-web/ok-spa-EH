"""Offline tests for AutoBattleTask E/Q active skills and ultimate."""
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, PropertyMock, patch

from src.axis.combat_vision import SkillObservation, read_skill_state
from src.combat_input import combat_input
from src.tasks.AutoBattleTask import AutoBattleTask


class FakeExecutor:
    def __init__(self):
        self.interaction = None
        self.paused = False
        self.exit_event = threading.Event()
        self.trigger_tasks = []
        self.remove_onetime_task = Mock()
        self._wake_executor = Mock()


class SkillBattleTest(unittest.TestCase):
    def setUp(self):
        self.task = AutoBattleTask(Mock(), None)
        self.task.config = dict(self.task.default_config)
        self.task.config["Auto Lock"] = False
        self.task._executor = FakeExecutor()
        self.task._enabled = True
        self.task._is_foreground = Mock(return_value=True)
        self.task.mouse_down = Mock(return_value=None)
        self.task.mouse_up = Mock(return_value=None)
        self.task.send_key = Mock(return_value=None)
        self.task.info_set = Mock()
        self.task.log_info = Mock()
        self.task.log_warning = Mock()
        self.task._last_diagnostic_state = None
        self.task._holding_attack = False
        self.task._lock_session_active = False
        self.task._last_hud_at = 0.0
        self.task._last_click_at = 0.0
        self.task._last_press_at = 0.0
        self.task._skill_previous_ready = False
        self.task._ultimate_previous_ready = False
        self.task._skill_consumed = False
        self.task._ultimate_consumed = False
        self.task._skill_dark_frames = 0
        self.task._ultimate_dark_frames = 0
        self.task._last_skill_at = float("-inf")
        self.task._last_ultimate_at = float("-inf")
        self.clock = [100.0]
        self.frame = object()
        self.hud = SimpleNamespace(confidence=0.93)
        self.patches = [
            patch("src.tasks.AutoBattleTask.record_diagnostic"),
            patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=self.hud),
            patch("src.tasks.AutoBattleTask.find_locked_marker", return_value=None),
            patch("src.tasks.AutoBattleTask.find_resolve_prompt", return_value=None),
            patch("src.tasks.AutoBattleTask.find_dodge_prompt", return_value=None),
            patch("src.tasks.AutoBattleTask.send_lock_click", return_value=True),
            patch("src.tasks.AutoBattleTask.time.monotonic",
                  side_effect=lambda: self.clock[0]),
            patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                         side_effect=lambda: self.frame),
        ]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        combat_input._response_depth = 0
        combat_input._suspended_attacker = None
        combat_input.bind_attacker(self.task)
        self.addCleanup(lambda: combat_input.unbind_attacker(self.task))

    def observe(self, **kwargs):
        values = dict(skill_lit=False, skill_dark=True,
                      ultimate_lit=False, ultimate_dark=True)
        values.update(kwargs)
        obs = SkillObservation(**values)
        patcher = patch("src.tasks.AutoBattleTask.read_skill_state", return_value=obs)
        patcher.start()
        self.addCleanup(patcher.stop)
        return obs

    def test_first_lit_frame_arms_and_second_presses_e_with_attack_released(self):
        self.observe(skill_lit=True, skill_dark=False,
                     ultimate_lit=False, ultimate_dark=True)
        events = []
        self.task.mouse_down.side_effect = lambda **kw: events.append(("down", kw["key"]))
        self.task.mouse_up.side_effect = lambda **kw: events.append(("up", kw["key"]))
        self.task.send_key.side_effect = (
            lambda key, **kw: events.append(("key", key, kw)))
        self.assertTrue(self.task.run())
        self.assertEqual(events, [("down", "left")])
        self.task.send_key.assert_not_called()
        self.clock[0] = 100.2
        self.assertTrue(self.task.run())
        self.assertEqual(events, [
            ("down", "left"),
            ("up", "left"),
            ("key", "e", {"down_time": 0.05, "after_sleep": 0.05}),
            ("down", "left"),
        ])
        self.task.info_set.assert_any_call("Last Skill", "E 技能")
        self.assertTrue(self.task._holding_attack)

    def test_ultimate_takes_priority_over_skill_then_skill_fires(self):
        self.observe(skill_lit=True, skill_dark=False,
                     ultimate_lit=True, ultimate_dark=False)
        sent = []
        self.task.send_key.side_effect = lambda key, **kw: sent.append(key)
        self.task.run()
        self.clock[0] = 100.2
        self.task.run()
        self.assertEqual(sent, ["q"])
        self.task.info_set.assert_any_call("Last Skill", "Q 大招")
        self.clock[0] = 100.8
        self.task.run()
        self.assertEqual(sent, ["q", "e"])

    def test_consumed_skill_waits_for_three_dark_frames_and_cooldown(self):
        self.observe(skill_lit=True, skill_dark=False)
        sent = []
        self.task.send_key.side_effect = lambda key, **kw: sent.append((key, self.clock[0]))
        self.task.run()
        self.clock[0] = 100.2
        self.task.run()
        self.assertEqual(sent, [("e", 100.2)])
        # Still lit: consumed suppresses another press.
        self.clock[0] = 100.3
        self.task.run()
        self.clock[0] = 100.4
        self.task.run()
        self.assertEqual(len(sent), 1)
        # Three dark frames reset the edge; lighting up again still needs two
        # fresh lit frames and the cooldown to elapse.
        with patch("src.tasks.AutoBattleTask.read_skill_state",
                   return_value=SkillObservation(skill_lit=False, skill_dark=True)):
            for at in (100.5, 100.6, 100.7):
                self.clock[0] = at
                self.task.run()
        with patch("src.tasks.AutoBattleTask.read_skill_state",
                   return_value=SkillObservation(skill_lit=True, skill_dark=False)):
            self.clock[0] = 100.55
            self.task.run()
            self.clock[0] = 100.60
            self.task.run()
            self.assertEqual(len(sent), 1)  # still inside 0.45s cooldown
            self.clock[0] = 100.80
            self.task.run()
        self.assertEqual(sent, [("e", 100.2), ("e", 100.8)])

    def test_disabled_switches_never_read_or_press(self):
        self.task.config["Auto Skill"] = False
        self.task.config["Auto Ultimate"] = False
        self.observe(skill_lit=True, skill_dark=False,
                     ultimate_lit=True, ultimate_dark=False)
        with patch("src.tasks.AutoBattleTask.read_skill_state") as reader:
            for at in (100.0, 100.2, 100.4):
                self.clock[0] = at
                self.task.run()
        reader.assert_not_called()
        self.task.send_key.assert_not_called()

    def test_unreadable_or_unknown_skill_state_never_presses(self):
        self.observe(problem="看不清")
        for at in (100.0, 100.2):
            self.clock[0] = at
            self.task.run()
        self.task.send_key.assert_not_called()
        # A skill whose state is neither lit nor dark is unknown, not "lit".
        self.task._reset_skill_tracking_locked()
        patcher = patch(
            "src.tasks.AutoBattleTask.read_skill_state",
            return_value=SkillObservation(skill_lit=False, skill_dark=False,
                                          ultimate_lit=False, ultimate_dark=False),
        )
        with patcher:
            for at in (100.3, 100.5):
                self.clock[0] = at
                self.task.run()
        self.task.send_key.assert_not_called()

    def test_prompt_has_priority_over_ready_skill(self):
        match = SimpleNamespace(x=100, y=100, width=10, height=10, confidence=0.95)
        self.task._ready_prompt = Mock(return_value=("resolve", match, 0.6, (0, 0, 1, 1)))
        self.task.config["Resolve Cooldown (s)"] = 0.0
        self.observe(skill_lit=True, skill_dark=False,
                     ultimate_lit=True, ultimate_dark=False)
        with patch("src.tasks.AutoBattleTask.read_skill_state") as reader:
            self.assertTrue(self.task.run())
        reader.assert_not_called()
        self.task.send_key.assert_called_once_with(
            "space", down_time=0.045, after_sleep=0.05)
        self.task.info_set.assert_any_call("Last Prompt", "化解")

    def test_missing_combat_hud_never_presses_skill(self):
        self.observe(skill_lit=True, skill_dark=False,
                     ultimate_lit=True, ultimate_dark=False)
        with patch("src.tasks.AutoBattleTask.find_combat_hud", return_value=None):
            for at in (100.0, 100.2):
                self.clock[0] = at
                self.task.run()
        self.task.send_key.assert_not_called()

    def test_focus_lost_after_vision_discards_skill_without_pressing(self):
        self.observe(skill_lit=True, skill_dark=False)
        self.task.run()
        self.clock[0] = 100.2
        self.task._is_foreground.side_effect = [True, False]
        with patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                          return_value=self.frame):
            self.assertFalse(self.task.run())
        self.task.send_key.assert_not_called()
        self.assertFalse(self.task._holding_attack)

    def test_send_key_failure_still_resumes_held_attack(self):
        self.observe(skill_lit=True, skill_dark=False)
        self.task.send_key.side_effect = RuntimeError("input failed")
        self.task.run()
        self.clock[0] = 100.2
        with patch.object(AutoBattleTask, "frame", new_callable=PropertyMock,
                          return_value=self.frame):
            self.assertTrue(self.task.run())
        self.assertEqual(self.task.mouse_down.call_count, 2)
        self.assertTrue(self.task._holding_attack)

    def test_configured_key_and_hold_are_used(self):
        self.task.config["Skill Key"] = "r"
        self.task.config["Skill Hold (s)"] = 0.12
        self.observe(skill_lit=True, skill_dark=False)
        self.task.run()
        self.clock[0] = 100.2
        self.task.run()
        self.task.send_key.assert_called_once_with(
            "r", down_time=0.12, after_sleep=0.05)

    def test_config_defaults_and_validation(self):
        task = AutoBattleTask(Mock(), None)
        self.assertIs(task.default_config["Auto Skill"], True)
        self.assertIs(task.default_config["Auto Ultimate"], True)
        self.assertIs(task.default_config["Prompt Notifications"], True)
        self.assertEqual(task.default_config["Skill Key"], "e")
        self.assertEqual(task.default_config["Ultimate Key"], "q")
        for key in ("Auto Skill", "Auto Ultimate", "Skill Key", "Ultimate Key",
                    "Skill Hold (s)", "Skill Cooldown (s)",
                    "Ultimate Hold (s)", "Ultimate Cooldown (s)",
                    "Prompt Notifications"):
            self.assertIn(key, task.config_description)
        self.assertIsNone(task.validate_config("Auto Skill", False))
        self.assertIsNotNone(task.validate_config("Auto Skill", 1))
        self.assertIsNone(task.validate_config("Prompt Notifications", False))
        self.assertIsNotNone(task.validate_config("Prompt Notifications", 1))
        self.assertIsNone(task.validate_config("Skill Key", "r"))
        self.assertIsNotNone(task.validate_config("Skill Key", ""))
        self.assertIsNone(task.validate_config("Ultimate Cooldown (s)", 0))
        self.assertIsNone(task.validate_config("Ultimate Cooldown (s)", 10))
        self.assertIsNotNone(task.validate_config("Ultimate Cooldown (s)", 11))
        self.assertIsNone(task.validate_config("Skill Hold (s)", 0.5))
        self.assertIsNotNone(task.validate_config("Skill Hold (s)", True))

    def test_prompt_notifications_switch_controls_resolve_and_dodge_alerts(self):
        match = SimpleNamespace(x=100, y=100, width=10, height=10, confidence=0.95)
        resolve_message = "Resolve prompt icon detected; pressed Space to counter."
        dodge_message = "Dodge prompt icon detected; pressed shift to dodge."
        self.task._answer_prompt("resolve", match)
        self.task.log_info.assert_called_once_with(resolve_message, notify=True)
        self.task.log_info.reset_mock()
        self.task.config["Prompt Notifications"] = False
        self.task._answer_prompt("resolve", match)
        self.task.log_info.assert_called_once_with(resolve_message, notify=False)
        self.task.log_info.reset_mock()
        self.task._answer_prompt("dodge", match)
        self.task.log_info.assert_called_once_with(dodge_message, notify=False)
        self.task.log_info.reset_mock()
        self.task.config["Prompt Notifications"] = True
        self.task._answer_prompt("dodge", match)
        self.task.log_info.assert_called_once_with(dodge_message, notify=True)

    def test_real_fixture_skill_reader_needs_no_team_wheel(self):
        import cv2
        frame = cv2.imread("tests/images/combat_16x9_compact_legend.png")
        self.assertIsNotNone(frame)
        state = read_skill_state(frame)
        self.assertTrue(state.skill_lit and not state.skill_dark)
        # Q is genuinely unknown on this simplified-HUD capture, never ready.
        self.assertFalse(state.ultimate_known)


if __name__ == "__main__":
    unittest.main()
