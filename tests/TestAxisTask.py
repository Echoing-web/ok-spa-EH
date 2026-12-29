"""Axis reminder trigger task: overlay lifecycle, stop rules, and zero input."""
from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

from src.axis import overlay
from src.axis.model import Axis, Step
from src.axis.reminder import NO_AXIS, TEAM_LOST_AFTER, UNKNOWN_FRAME
from src.axis.task import AxisTask


def flow_axis(name='流程'):
    return Axis(
        name=name, team=('甲', '乙'), opening=(),
        loop=(Step('switch', 1), Step('skill'), Step('attack', 0, 2.0)),
    )


class FakeExecutor:
    pass


def make_task():
    task = AxisTask(Mock(), None)
    executor = FakeExecutor()
    executor.interaction = None
    executor.paused = False
    task._executor = executor
    task._is_foreground = Mock(return_value=True)
    task._now = Mock(return_value=0.0)
    task._read_frame = Mock(return_value=object())
    task._read_keys = Mock(return_value=frozenset())
    task._read_team = Mock(return_value=None)
    task.info_set = Mock()
    task.log_warning = Mock()
    task.log_info = Mock()
    task.log_debug = Mock()
    return task, executor


class TaskPatches:
    def __init__(self, axis, hud=None):
        self.axis = axis
        self.hud = hud

    def __enter__(self):
        self.hud_patch = patch('src.axis.task.find_combat_hud',
                               return_value=self.hud if self.hud is not None else object())
        self.hud_mock = self.hud_patch.__enter__()
        self.active_patch = patch('src.axis.task.active',
                                  return_value=(self.axis, '') if self.axis is not None
                                  else (None, NO_AXIS))
        self.active_mock = self.active_patch.__enter__()
        self.show_patch = patch.object(overlay, 'show')
        self.show_mock = self.show_patch.__enter__()
        self.hide_patch = patch.object(overlay, 'hide')
        self.hide_mock = self.hide_patch.__enter__()
        return self

    def __exit__(self, *_):
        self.hide_patch.__exit__(*_)
        self.show_patch.__exit__(*_)
        self.active_patch.__exit__(*_)
        self.hud_patch.__exit__(*_)


class TestAxisTask(unittest.TestCase):
    def test_defaults_and_registration_shape(self):
        task = AxisTask(Mock(), None)
        self.assertIs(task.default_config.get('_enabled'), False)
        self.assertEqual(task.name, 'Axis')
        self.assertEqual(task.default_config.get('Mode'), '提醒打轴')
        self.assertEqual(task.config_type['Mode']['options'], ['提醒打轴', '自动打轴'])
        self.assertEqual(task._mode(), '提醒打轴')
        self.assertAlmostEqual(task.trigger_interval, 0.08)
        self.assertGreater(task.decision_frame_timeout, 0.0)
        self.assertIn('never sends input', task.description)
        self.assertFalse(hasattr(task, 'trigger_branch'))
        self.assertIsNotNone(task.icon)
        self.assertIsNone(task.validate_config('Mode', '自动打轴'))
        self.assertIsNotNone(task.validate_config('Mode', 'unknown'))

    def test_mode_switches_between_reminder_and_auto(self):
        task, _ = make_task()
        task.config = {'_enabled': True, 'Mode': '自动打轴'}
        with patch('src.axis.task.AxisAutoTask.run', return_value=False) as auto_run:
            self.assertFalse(task.run())
            auto_run.assert_called_once_with()
        self.assertEqual(task._active_mode, '自动打轴')
        # Switching to reminder starts the overlay and leaves auto play cleared.
        task.config = {'_enabled': True, 'Mode': '提醒打轴'}
        with TaskPatches(flow_axis()) as p:
            self.assertFalse(task.run())
            self.assertEqual(task._active_mode, '提醒打轴')
            self.assertIsNotNone(task._reminder)
            p.show_mock.assert_called()
        # Switching back to auto hides the reminder strip and dispatches auto.
        task.config = {'_enabled': True, 'Mode': '自动打轴'}
        with patch('src.axis.task.AxisAutoTask.run', return_value=False) as auto_run, \
                patch.object(overlay, 'hide') as hide_mock:
            self.assertFalse(task.run())
            auto_run.assert_called_once_with()
            hide_mock.assert_called()
        self.assertIsNone(task._reminder)
        self.assertEqual(task._active_mode, '自动打轴')

    def test_reminder_uses_monitor_press_events_between_ticks(self):
        task, _ = make_task()

        class FakeMonitor:
            def __init__(self):
                self.taken = 0
                self.stopped = False

            def start(self):
                pass

            def stop(self):
                self.stopped = True

            def take(self):
                self.taken += 1
                return frozenset(), ['1'] if self.taken == 1 else []

        monitor = FakeMonitor()
        task._key_monitor = monitor
        with TaskPatches(flow_axis()):
            task.run()
            self.assertEqual(monitor.taken, 1)
            self.assertEqual(task._reminder.follow.track.n, 1)
            task.run()
            self.assertEqual(task._reminder.follow.track.n, 1)

    def test_combat_shows_and_follows_observed_presses(self):
        task, _ = make_task()
        with TaskPatches(flow_axis()) as p:
            self.assertFalse(task.run())
            self.assertIsNotNone(task._reminder)
            p.show_mock.assert_called_once_with(task._reminder)
            view = task._reminder.view()
            self.assertFalse(view.off)
            self.assertEqual(view.n, 0)
            task._now.return_value = 0.1
            task._read_keys.return_value = frozenset({'1'})
            task.run()
            self.assertEqual(task._reminder.follow.track.n, 1)
            task._now.return_value = 0.2
            task._read_keys.return_value = frozenset()
            task.run()
            task._now.return_value = 0.3
            task._read_keys.return_value = frozenset({'e'})
            task.run()
            self.assertEqual(task._reminder.follow.track.n, 2)
            self.assertEqual(task._reminder.view().n, 2)
            p.hide_mock.assert_not_called()

    def test_no_axis_shows_explanation_instead_of_steps(self):
        task, _ = make_task()
        with TaskPatches(None) as p:
            self.assertFalse(task.run())
            reminder = task._reminder
            self.assertIsNotNone(reminder)
            view = reminder.view()
            self.assertTrue(view.off)
            self.assertIsNone(view.axis)
            self.assertEqual(view.words, NO_AXIS)
            p.show_mock.assert_called_once_with(reminder)
            self.assertIn(NO_AXIS, [c.args[0] for c in task.log_warning.call_args_list])

    def test_broken_axis_reason_is_logged_once_and_not_guided(self):
        task, _ = make_task()
        with patch('src.axis.task.active', return_value=(None, '轴「坏的」有问题：循环里还没有步骤')) as active_mock, \
                patch('src.axis.task.find_combat_hud', return_value=object()), \
                patch.object(overlay, 'show') as show_mock, patch.object(overlay, 'hide'):
            task.run()
            task._now.return_value = 0.1
            task._read_keys.return_value = frozenset({'1', 'e'})
            task.run()
            view = task._reminder.view()
            self.assertTrue(view.off)
            self.assertIn('有问题', view.words)
            self.assertIsNone(task._reminder.follow)
            self.assertEqual(active_mock.call_count, 1)
            self.assertEqual(task.log_warning.call_count, 1)
            self.assertGreaterEqual(show_mock.call_count, 1)

    def test_injected_team_mismatch_stops_and_does_not_advance_or_replay_keys(self):
        task, _ = make_task()
        task._read_team.return_value = ('乙', '甲')
        with TaskPatches(flow_axis()) as p:
            task.run()
            reminder = task._reminder
            view = reminder.view()
            self.assertTrue(view.off)
            self.assertIsNone(view.axis)
            self.assertIn('不一样', view.words)
            task._now.return_value = 0.1
            task._read_keys.return_value = frozenset({'1'})
            task.run()
            self.assertEqual(reminder.follow.track.n, 0)
            self.assertTrue(reminder.view().off)
            # lineup is confirmed correct again; held keys are not replayed
            task._read_team.return_value = ('甲', '乙')
            task._now.return_value = 0.2
            task._read_keys.return_value = frozenset({'1'})
            task.run()
            self.assertEqual(reminder.follow.track.n, 0)
            self.assertFalse(reminder.view().off)
            task._now.return_value = 0.3
            task._read_keys.return_value = frozenset()
            task.run()
            task._now.return_value = 0.4
            task._read_keys.return_value = frozenset({'1'})
            task.run()
            self.assertEqual(reminder.follow.track.n, 1)
            p.show_mock.assert_called()

    def test_failed_team_probe_is_treated_as_unconfirmed(self):
        task, _ = make_task()
        task._read_team.side_effect = RuntimeError('probe broke')
        with TaskPatches(flow_axis()):
            task.run()
            view = task._reminder.view()
            self.assertFalse(view.off)
            self.assertIsNotNone(view.axis)
            self.assertEqual(task._reminder.follow.track.n, 0)
            task._now.return_value = TEAM_LOST_AFTER
            task.run()
            view = task._reminder.view()
            self.assertTrue(view.off)
            self.assertIn('确认不了', view.words)
            self.assertEqual(task._reminder.follow.track.n, 0)

    def test_unreadable_keys_or_frame_stops_with_explanation(self):
        task, _ = make_task()
        with TaskPatches(flow_axis()) as p:
            task.run()
            self.assertIsNotNone(task._reminder)
            task._read_keys.side_effect = OSError('no probe')
            task._now.return_value = 0.1
            task.run()
            view = task._reminder.view()
            self.assertTrue(view.off)
            self.assertIsNone(view.axis)
            self.assertEqual(view.words, UNKNOWN_FRAME)
            # keys held while it was unreadable are not fresh presses
            task._read_keys.side_effect = None
            task._read_keys.return_value = frozenset()
            task._now.return_value = 0.2
            task.run()
            self.assertFalse(task._reminder.view().off)
            self.assertEqual(task._reminder.follow.track.n, 0)
            # a new press after readable guidance resumes does advance
            task._read_keys.return_value = frozenset({'1'})
            task._now.return_value = 0.25
            task.run()
            self.assertEqual(task._reminder.follow.track.n, 1)
            # capture failure after combat began
            task._read_keys.return_value = frozenset()
            task._read_frame.return_value = None
            task._now.return_value = 0.3
            task.run()
            self.assertEqual(task._reminder.view().words, UNKNOWN_FRAME)
            p.show_mock.assert_called_with(task._reminder)

    def test_frame_failure_before_combat_shows_nothing(self):
        task, _ = make_task()
        task._read_frame.return_value = None
        with TaskPatches(flow_axis()) as p:
            self.assertFalse(task.run())
            self.assertIsNone(task._reminder)
            p.show_mock.assert_not_called()
            p.hide_mock.assert_called_once_with()

    def test_hud_error_is_unknown_not_combat(self):
        task, _ = make_task()
        with TaskPatches(flow_axis()) as p:
            task.run()
            self.assertFalse(task._reminder.view().off)
            p.hud_mock.side_effect = RuntimeError('vision error')
            task._now.return_value = 0.1
            task.run()
            view = task._reminder.view()
            self.assertTrue(view.off)
            self.assertEqual(view.words, UNKNOWN_FRAME)
            self.assertIsNone(view.axis)

    def test_away_hides_and_long_absence_starts_next_combat_over(self):
        task, _ = make_task()
        with TaskPatches(flow_axis()) as p:
            task.run()
            task._now.return_value = 0.1
            task._read_keys.return_value = frozenset({'1'})
            task.run()
            self.assertEqual(task._reminder.follow.track.n, 1)
            # leave combat: strip hidden immediately, session still alive
            p.hud_mock.return_value = None
            task._now.return_value = 0.2
            task._read_keys.return_value = frozenset()
            task.run()
            p.hide_mock.assert_called_with()
            self.assertEqual(task._reminder.view(), None)
            self.assertTrue(task._reminder.fighting)
            # brief return continues at the same step
            p.hud_mock.return_value = object()
            task._now.return_value = 0.4
            task.run()
            self.assertEqual(task._reminder.follow.track.n, 1)
            # a long non-combat gap ends the session
            p.hud_mock.return_value = None
            task._now.return_value = 0.5
            task.run()
            task._now.return_value = 0.5 + 2.0
            task.run()
            self.assertIsNone(task._reminder)
            # next combat starts at the first step again
            p.hud_mock.return_value = object()
            task._now.return_value = 10.0
            task._read_keys.return_value = frozenset()
            task.run()
            self.assertIsNotNone(task._reminder)
            self.assertEqual(task._reminder.follow.track.n, 0)
            p.show_mock.assert_called_with(task._reminder)

    def test_leaving_foreground_finishes_and_hides(self):
        task, _ = make_task()
        with TaskPatches(flow_axis()) as p:
            task.run()
            p.show_mock.reset_mock()
            task._is_foreground.return_value = False
            task._now.return_value = 0.1
            self.assertFalse(task.run())
            self.assertIsNone(task._reminder)
            p.show_mock.assert_not_called()
            p.hide_mock.assert_called_with()

    def test_finish_is_safe_without_session_and_hides(self):
        task, _ = make_task()
        with patch.object(overlay, 'hide') as hide_mock:
            task.finish()
            task.finish()
            self.assertEqual(hide_mock.call_count, 2)
            self.assertIsNone(task._reminder)

    def test_disable_finishes_reminder(self):
        task, _ = make_task()
        with TaskPatches(flow_axis()) as p:
            task.run()
            self.assertIsNotNone(task._reminder)
            base_disable = Mock()
            with patch('src.axis.task.GameTriggerTask.disable', base_disable):
                task.disable()
            base_disable.assert_called_once_with()
            self.assertIsNone(task._reminder)
            p.hide_mock.assert_called_with()

    def test_manual_reminder_never_asks_executor_to_send_anything(self):
        task = AxisTask(Mock(), None)
        executor = Mock()
        task._executor = executor
        task._is_foreground = Mock(return_value=True)
        now = Mock(return_value=0.0)
        task._now = now
        task._read_frame = Mock(return_value=object())
        task._read_keys = Mock(return_value=frozenset())
        task._read_team = Mock(return_value=None)
        with TaskPatches(flow_axis()) as p:
            executor.reset_mock()
            task.run()
            for step_time, keys in ((0.1, {'1'}), (0.2, set()), (0.3, {'e'}), (0.4, set()),
                                    (0.5, {'lmb'}), (1.5, {'lmb'}), (2.5, {'lmb'})):
                now.return_value = step_time
                task._read_keys.return_value = frozenset(keys)
                task.run()
            p.hud_mock.return_value = None
            now.return_value = 6.0
            task.run()
            now.return_value = 9.0
            task.run()
            self.assertEqual(executor.mock_calls, [])
        self.assertEqual(executor.mock_calls, [])


if __name__ == '__main__':
    unittest.main()
