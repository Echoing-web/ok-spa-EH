"""Auto-axis trigger contract: safe holds, fail-closed stops, local inputs."""
from __future__ import annotations

import threading
import unittest
from contextlib import contextmanager
from unittest.mock import Mock, patch

from src.axis import auto as auto_module
from src.axis.auto import AxisAutoTask, AxisDrive, NO_SEEN, NO_SLOT, NO_TEAM
from src.axis.model import Axis, Step
from src.axis.play import Seen
from src.combat_input import combat_input
from src.held_inputs import held_controls
from src.tasks.GameTriggerTask import GameTriggerTask


class FakeExecutor:
    def __init__(self):
        self.interaction = None
        self.paused = False
        self.exit_event = threading.Event()
        self.trigger_tasks = []
        self.remove_onetime_task = Mock()
        self._wake_executor = Mock()


class Recorder:
    def __init__(self):
        self.events = []

    def send_key(self, key, down_time=0.02, interval=-1, after_sleep=0):
        self.events.append(('tap', key, round(down_time, 3)))
        return True

    def send_key_down(self, key, after_sleep=0):
        self.events.append(('down', 'key', key))
        return True

    def send_key_up(self, key, after_sleep=0):
        self.events.append(('up', 'key', key))
        return True

    def mouse_down(self, x=-1, y=-1, name=None, key='left'):
        self.events.append(('down', 'mouse', key))
        return True

    def mouse_up(self, name=None, key='left'):
        self.events.append(('up', 'mouse', key))
        return True


def make_task(team=None, seen=None, *, default_vision=False):
    task = AxisAutoTask(Mock(), None)
    ex = FakeExecutor()
    task._executor = ex
    task._enabled = True
    task._is_foreground = Mock(side_effect=lambda: not ex.paused)
    task._user_controls_probe = Mock(return_value=())
    task._now = Mock(return_value=0.0)
    task._read_frame = Mock(return_value=object())
    task._read_keys = Mock(return_value=frozenset())
    if not default_vision:
        task._read_team = Mock(return_value=team)
        task._read_seen = Mock(return_value=seen)
    rec = Recorder()
    for name in ('send_key', 'send_key_down', 'send_key_up', 'mouse_down', 'mouse_up'):
        setattr(task, name, Mock(side_effect=getattr(rec, name)))
    task.info_set = Mock()
    task.log_info = Mock()
    task.log_warning = Mock()
    task.log_debug = Mock()
    return task, ex, rec


def solo_axis(name='甲', skill=True, *, loop=None):
    return Axis(name='temp', team=(name,), opening=(),
                loop=loop or (Step('switch', 1), Step('skill'), Step('attack', 0, 2.0)))


def two_axis():
    return Axis(name='two', team=('甲', '乙'), opening=(),
                loop=(Step('switch', 1), Step('attack', 0, 2.0)))


@contextmanager
def running(axis=None, reason=''):
    with patch.object(auto_module, 'active', return_value=(axis, reason)), \
            patch.object(auto_module, 'find_combat_hud', return_value=object()):
        yield


def message(task):
    if not task.info_set.called:
        return ''
    return str(task.info_set.call_args.args[-1])


def lead_attack(task, rec, ex, now=0.0):
    """Drive one lit skill then capture the held left button on the attack step."""
    task._read_seen.return_value = Seen(slot=1, skill=True)
    task._now.return_value = now
    with running(solo_axis('灰姑娘')):
        task.run()
        task._now.return_value = now + 0.2
        task.run()
    task._read_seen.return_value = Seen(slot=1, skill=False)
    task._now.return_value = now + 0.5
    with running(solo_axis('灰姑娘')):
        task.run()
    return ('down', 'mouse', 'left') in rec.events


class TestAxisAutoTask(unittest.TestCase):
    def test_default_config_is_manual_opt_in_and_default_vision_fails_closed(self):
        task, _, rec = make_task()
        self.assertIs(task.default_config['_enabled'], False)
        self.assertEqual(task.trigger_interval, 0.08)
        self.assertEqual(task.name, 'Axis Auto')
        self.assertIsInstance(task._drive, AxisDrive)
        # Real (un-overridden) task hooks no longer return a constant None:
        # an unusable frame comes back as an explained team problem and no state.
        raw = AxisAutoTask(Mock(), None)
        reading = raw._read_team(object())
        self.assertTrue(reading.problem)
        self.assertIn('看不清战斗画面', reading.problem)
        self.assertIsNone(raw._read_seen(object(), two_axis()))
        self.assertEqual(rec.events, [])
        self.assertEqual(held_controls(task), set())

    def test_production_vision_hooks_fail_closed_for_team_and_seen(self):
        # Multi-member axis with an unreadable frame stops with the vision reason.
        task, _, rec = make_task(default_vision=True)
        with running(two_axis()):
            task.run()
            for _ in range(5):
                task.run()
        self.assertEqual(rec.events, [])
        self.assertIn('确认不了游戏里当前的队伍', message(task))

        # Single-member axis has no team question, but still needs skill sight.
        task, _, rec = make_task(default_vision=True)
        with running(solo_axis()):
            task.run()
            for _ in range(5):
                task.run()
        self.assertEqual(rec.events, [])
        self.assertIn(NO_SEEN.split('，')[0], message(task))

    def test_team_mismatch_unknown_or_error_stops_before_any_key(self):
        for team_result in (('乙', '甲'), None, RuntimeError('gone')):
            with self.subTest(team_result=team_result):
                task, _, rec = make_task(team=team_result,
                                         seen=Seen(slot=1, skill=True))
                if isinstance(team_result, Exception):
                    task._read_team.side_effect = RuntimeError('probe')
                with running(two_axis()):
                    task.run()
                self.assertEqual(rec.events, [])
                self.assertEqual(held_controls(task), set())
                if isinstance(team_result, tuple):
                    self.assertIn('不一样', message(task))
                else:
                    self.assertIn(NO_TEAM.split('，')[0], message(task))

    def test_unknown_slot_or_unreadable_seen_stops_even_for_valid_team(self):
        for seen in (Seen(slot=None, skill=True), None):
            with self.subTest(seen=seen):
                task, _, rec = make_task(team=('甲', '乙'), seen=seen)
                if seen is None:
                    task._read_seen.side_effect = RuntimeError('blur')
                with running(two_axis()):
                    task.run()
                self.assertEqual(rec.events, [])
                self.assertEqual(held_controls(task), set())
                expected = NO_SEEN if seen is None else NO_SLOT
                self.assertIn(expected.split('，')[0], message(task))

    def test_no_combat_evidence_or_unknown_combat_state_never_presses(self):
        task, ex, rec = make_task(team=('甲', '乙'), seen=Seen(slot=1, skill=True))
        with patch.object(auto_module, 'active', return_value=(two_axis(), '')), \
                patch.object(auto_module, 'find_combat_hud', return_value=None):
            for _ in range(4):
                task.run()
        self.assertEqual(rec.events, [])
        # An unreadable frame is not "not in combat": it is unknown combat state.
        task._read_frame.side_effect = RuntimeError('lost frame')
        with patch.object(auto_module, 'active', return_value=(two_axis(), '')), \
                patch.object(auto_module, 'find_combat_hud', side_effect=RuntimeError('probe')):
            task.run()
        self.assertEqual(rec.events, [])
        self.assertEqual(held_controls(task), set())

    def test_missing_or_invalid_axis_stops_with_its_reason(self):
        task, _, rec = make_task(team=('甲', '乙'), seen=Seen(slot=1, skill=True))
        with running(None, '轴「临时」有问题，修正后才能自动打轴'):
            task.run()
        self.assertEqual(rec.events, [])
        self.assertIn('轴「临时」有问题', message(task))
        self.assertIsNone(task._play)

    def test_skill_tap_then_attack_hold_uses_real_ledger_and_finish_releases(self):
        axis = solo_axis('灰姑娘')
        task, _, rec = make_task(team=None, seen=Seen(slot=1, skill=True))
        self.assertTrue(lead_attack(task, rec, task._executor))
        self.assertEqual(rec.events, [('tap', 'e', 0.05), ('down', 'mouse', 'left')])
        self.assertEqual(held_controls(task), {('mouse', 'left')})
        # Tapping E happened before this helper's window; verify a fresh tap.
        task2, ex2, rec2 = make_task(seen=Seen(slot=1, skill=True))
        task2._now.return_value = 0.0
        with running(axis):
            task2.run()            # switch just landed -> idle
            self.assertEqual(rec2.events, [])
            task2._now.return_value = 0.2
            task2.run()            # lit skill -> tap E once
        self.assertEqual(rec2.events, [('tap', 'e', 0.05)])
        self.assertEqual(held_controls(task2), set())
        task.finish()
        self.assertEqual(rec.events[-1], ('up', 'mouse', 'left'))
        self.assertEqual(held_controls(task), set())

    def test_repeated_attack_frames_do_not_repress_held_mouse(self):
        axis = solo_axis('灰姑娘')
        task, _, rec = make_task(seen=Seen(slot=1, skill=True))
        self.assertTrue(lead_attack(task, rec, task._executor))
        count = len(rec.events)
        task._now.return_value = 0.8
        with running(axis):
            task.run()
            task.run()
        self.assertEqual(len(rec.events), count)
        self.assertEqual(held_controls(task), {('mouse', 'left')})
        task.finish()

    def test_hold_skill_holds_e_and_finish_releases_with_ledger(self):
        axis = solo_axis('甲', loop=(Step('switch', 1), Step('hold_skill', 0, 0.5),
                                     Step('attack', 0, 2.0)))
        task, _, rec = make_task(seen=Seen(slot=1, skill=True))
        task._now.return_value = 0.0
        with running(axis):
            task.run()
        self.assertEqual(rec.events, [])
        task._now.return_value = 0.2
        with running(axis):
            task.run()
            task._now.return_value = 0.4
            task.run()
        self.assertEqual(rec.events, [('down', 'key', 'e')])
        self.assertEqual(held_controls(task), {('key', 'e')})
        task.finish()
        self.assertEqual(rec.events, [('down', 'key', 'e'), ('up', 'key', 'e')])
        self.assertEqual(held_controls(task), set())

    def _assert_releases_on(self, blocker):
        task, ex, rec = make_task(seen=Seen(slot=1, skill=True))
        self.assertTrue(lead_attack(task, rec, ex))
        before = len(rec.events)
        blocker(task, ex)
        task._now.return_value = 0.9
        with running(solo_axis('灰姑娘')):
            task.run()
        after = rec.events[before:]
        self.assertIn(('up', 'mouse', 'left'), after)
        self.assertEqual(held_controls(task), set())
        self.assertEqual(task._play, None)
        # No further input while the blocker remains.
        task._now.return_value = 1.1
        with running(solo_axis('灰姑娘')):
            task.run()
        self.assertEqual(rec.events[before:], after)
        return task, ex, rec

    def test_pause_focus_loss_releases_held_attack(self):
        def pause(task, ex):
            ex.paused = True
        self._assert_releases_on(pause)

    def test_focus_loss_releases_before_frame_capture_is_read(self):
        task, ex, rec = make_task(seen=Seen(slot=1, skill=True))
        self.assertTrue(lead_attack(task, rec, ex))
        before = len(rec.events)
        ex.paused = True
        task._read_frame = Mock(side_effect=AssertionError('frame source must not be touched'))
        with running(solo_axis('灰姑娘')):
            task.run()
        self.assertEqual(rec.events[before:], [('up', 'mouse', 'left')])
        task._read_frame.assert_not_called()
        self.assertEqual(held_controls(task), set())
        self.assertIsNone(task._play)
        self.assertIn('不在前台', message(task))

    def test_stop_exit_event_releases_held_attack(self):
        def stop(task, ex):
            ex.exit_event.set()
        self._assert_releases_on(stop)

    def test_user_keyboard_or_mouse_activity_releases_held_attack(self):
        def busy_key(task, ex):
            task._read_keys.return_value = frozenset({'q'})
        task, _, rec = self._assert_releases_on(busy_key)
        self.assertTrue(any('玩家' in str(c) for c in task.log_warning.call_args_list))

        def busy_mouse(task, ex):
            # While the axis itself holds the left button, a different control
            # must still prove user occupancy is detected and not exempted.
            task._user_controls_probe.return_value = ('Right mouse button',)
        task2, _, _ = self._assert_releases_on(busy_mouse)
        self.assertGreaterEqual(task2.log_warning.call_count, 1)

    def test_observer_exception_or_missing_frame_mid_hold_releases(self):
        def bad_seen(task, ex):
            task._read_seen.side_effect = RuntimeError('bad')
        self._assert_releases_on(bad_seen)

        def no_frame(task, ex):
            task._read_frame.return_value = None
        self._assert_releases_on(no_frame)

    def test_conflict_with_enabled_autobattle_releases_and_stops(self):
        def conflict(task, ex):
            other = type('AutoBattleTask', (), {})()
            other.enabled = True
            other.disable = Mock()
            ex.trigger_tasks = [other]
        task, _, _ = self._assert_releases_on(conflict)
        self.assertIn('自动战斗', message(task))

    def test_enabled_autobattle_is_disabled_on_enable_before_parent_enable(self):
        conflict = type('AutoBattleTask', (), {})()
        conflict.enabled = True
        conflict.name = '自动战斗'
        other = type('SomethingElse', (), {})()
        other.enabled = True
        other.disable = Mock()
        events = []
        conflict.disable = Mock(side_effect=lambda: events.append('disable') or setattr(conflict, 'enabled', False))
        task, ex, _ = make_task()
        ex.trigger_tasks = [conflict, other]

        def parent_enable(self):
            events.append('parent_enable')
            self._enabled = True

        with patch.object(GameTriggerTask, 'enable', parent_enable):
            task.enable()
        self.assertEqual(events, ['disable', 'parent_enable'])
        self.assertFalse(conflict.enabled)
        other.disable.assert_not_called()
        self.assertTrue(task._enabled)

    def test_pause_controller_and_disable_hooks_release_without_new_keys(self):
        task, ex, rec = make_task(seen=Seen(slot=1, skill=True))
        self.assertTrue(lead_attack(task, rec, ex))
        before = len(rec.events)
        task._on_executor_paused(True)
        self.assertEqual(rec.events[before:], [('up', 'mouse', 'left')])
        self.assertEqual(held_controls(task), set())

        task2, ex2, rec2 = make_task(seen=Seen(slot=1, skill=True))
        self.assertTrue(lead_attack(task2, rec2, ex2))
        before2 = len(rec2.events)
        task2.config = {'_enabled': True}
        task2.disable()
        self.assertEqual(rec2.events[before2:], [('up', 'mouse', 'left')])
        self.assertEqual(held_controls(task2), set())
        self.assertFalse(task2.enabled)

    def test_release_failure_keeps_ledger_then_forced_fallback_clears_it(self):
        task, ex, rec = make_task(seen=Seen(slot=1, skill=True))
        self.assertTrue(lead_attack(task, rec, ex))
        task.mouse_up = Mock(side_effect=RuntimeError('hold refused'))
        with patch.object(auto_module, 'force_release_input', return_value=False):
            task.finish()
        self.assertEqual(held_controls(task), {('mouse', 'left')})
        with patch.object(auto_module, 'force_release_input', return_value=True) as force:
            task.finish()
        force.assert_called()
        self.assertEqual(held_controls(task), set())

    def test_training_exclusive_owner_blocks_auto_sends(self):
        owner = object()
        task, _, rec = make_task(team=('甲', '乙'), seen=Seen(slot=1, skill=True))
        with running(two_axis()), combat_input.exclusive_input(owner):
            for _ in range(3):
                task.run()
        self.assertEqual(rec.events, [])
        self.assertEqual(held_controls(task), set())
        self.assertTrue(task.log_warning.called)

    def test_unified_axis_task_defaults_to_read_only_reminder_mode(self):
        from src.axis.task import AxisTask
        task = AxisTask(Mock(), None)
        self.assertEqual(task.name, 'Axis')
        self.assertEqual(task.default_config['_enabled'], False)
        self.assertEqual(task.default_config['Mode'], '提醒打轴')
        self.assertEqual(task.config_type['Mode']['options'], ['提醒打轴', '自动打轴'])
        self.assertEqual(task._mode(), '提醒打轴')

    def test_executor_paused_listener_can_be_registered_through_ledger_hook(self):
        task, _, rec = make_task(seen=Seen(slot=1, skill=True))
        self.assertTrue(lead_attack(task, rec, task._executor))
        before = len(rec.events)
        task._on_held_inputs_released()
        self.assertEqual(held_controls(task), set())
        self.assertEqual(rec.events[before:], [])


if __name__ == '__main__':
    unittest.main()
