"""Manual reminder logic: step following, stop/explain rules, read-only key probe."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.axis import advice, keys as key_module, overlay
from src.axis.hint import Follow
from src.axis.keys import KeyMonitor
from src.axis.model import EMPTY, Axis, Step, Store, AxisError
from src.axis.reminder import (
    LOST_AFTER, ManualFollow, NO_AXIS, Reminder, TEAM_LOST_AFTER, UNKNOWN_FRAME,
    active, team_mismatch,
)
from src.axis.team_wheel import TeamReading


def flow_axis(name='流程'):
    return Axis(
        name=name, team=('甲', '乙'), opening=(),
        loop=(Step('switch', 1), Step('skill'), Step('attack', 0, 2.0)),
    )


def gauge_axis():
    return Axis(name='蓄力', team=('甲',), opening=(),
                loop=(Step('switch', 1), Step('gauge', 0, 15.0)))


class TestAxisReminder(unittest.TestCase):
    def test_manual_flow_advances_only_through_observed_keys(self):
        axis = flow_axis()
        reminder = Reminder(axis)
        self.assertIsNone(reminder.view())
        reminder.observe('combat', 0.0, keys=())
        view = reminder.view()
        self.assertIs(view.axis, axis)
        self.assertEqual(view.n, 0)
        self.assertFalse(view.off)
        # press 1 -> switch to slot 1
        reminder.observe('combat', 0.1, keys=('1',))
        self.assertEqual(reminder.follow.track.n, 1)
        reminder.observe('combat', 0.2, keys=())
        # press e -> skill
        reminder.observe('combat', 0.3, keys=('e',))
        self.assertEqual(reminder.follow.track.n, 2)
        reminder.observe('combat', 0.4, keys=())
        # hold lmb -> progress follows elapsed time, not a new key
        reminder.observe('combat', 0.5, keys=('lmb',))
        self.assertAlmostEqual(reminder.view().share, 0.0, places=6)
        reminder.observe('combat', 0.6, keys=('lmb',))
        self.assertAlmostEqual(reminder.view().share, 0.05, places=6)
        reminder.observe('combat', 1.5, keys=('lmb',))
        self.assertAlmostEqual(reminder.view().share, 0.5, places=6)
        # duration reached: next step is the loop's switch again (n=3)
        reminder.observe('combat', 2.5, keys=('lmb',))
        self.assertEqual(reminder.follow.track.n, 3)
        self.assertEqual(reminder.view().n, 3)

    def test_wrong_key_shows_slip_and_does_not_advance(self):
        reminder = Reminder(flow_axis())
        reminder.observe('combat', 0.0, keys=())
        reminder.observe('combat', 0.1, keys=('1',))
        reminder.observe('combat', 0.2, keys=())
        reminder.observe('combat', 0.3, keys=('q',))
        self.assertEqual(reminder.follow.track.n, 1)
        view = reminder.view()
        self.assertFalse(view.off)
        self.assertIn('按错了', view.words)
        self.assertEqual(view.wrong, 0.3)
        self.assertIsNone(view.missed)
        # the explanation fades after WORDS_SHOWN without stopping guidance
        reminder.observe('combat', 0.3 + 2.0, keys=())
        self.assertEqual(reminder.view().words, '')

    def test_missed_steps_are_recorded_when_player_jumps_ahead(self):
        axis = Axis('跳步', ('甲',), (), (Step('switch', 1), Step('skill'),
                                           Step('attack', 0, 2.0), Step('ultimate')))
        reminder = Reminder(axis)
        reminder.observe('combat', 0.0, keys=())
        reminder.observe('combat', 0.1, keys=('1',))
        reminder.observe('combat', 0.2, keys=())
        reminder.observe('combat', 0.3, keys=('q',))
        view = reminder.view()
        self.assertIn('漏了', view.words)
        self.assertEqual(view.missed, 2)

    def test_away_hides_at_once_and_long_gap_ends_session(self):
        reminder = Reminder(flow_axis())
        reminder.observe('combat', 0.0, keys=())
        reminder.observe('away', 0.1, keys=())
        self.assertIsNone(reminder.view())
        self.assertTrue(reminder.fighting)
        # comes back within the grace window: guidance resumes at the same step
        reminder.observe('combat', 0.5, keys=())
        self.assertIsNotNone(reminder.view())
        reminder.observe('away', 1.0, keys=())
        reminder.observe('away', 1.0 + LOST_AFTER - 0.1, keys=())
        self.assertTrue(reminder.fighting)
        reminder.observe('away', 1.0 + LOST_AFTER, keys=())
        self.assertFalse(reminder.fighting)
        self.assertIsNone(reminder.view())
        # the next combat starts over from the first step
        reminder.observe('combat', 10.0, keys=())
        self.assertEqual(reminder.follow.track.n, 0)
        self.assertIsNotNone(reminder.view())

    def test_unknown_frame_or_unreadable_state_shows_reason_not_steps(self):
        reminder = Reminder(flow_axis())
        reminder.observe('unknown', 0.0, keys=None)
        self.assertIsNone(reminder.view())  # not in a combat yet, nothing to explain
        reminder.observe('combat', 1.0, keys=())
        self.assertIsNotNone(reminder.view())
        reminder.observe('unknown', 1.1, keys=None)
        view = reminder.view()
        self.assertTrue(view.off)
        self.assertIsNone(view.axis)
        self.assertEqual(view.words, UNKNOWN_FRAME)
        # nonsense state is not combat either; it hides instead of guiding
        reminder.observe('combat', 1.2, keys=())
        reminder.observe('nonsense', 1.3, keys=None)
        self.assertIsNone(reminder.view())
        reminder.observe('combat', 1.4, keys=())
        self.assertFalse(reminder.view().off)

    def test_broken_or_missing_axis_stops_with_explanation(self):
        for axis, problem in ((None, NO_AXIS), (None, '轴「坏的」有问题：循环里还没有步骤')):
            reminder = Reminder(axis, problem)
            reminder.observe('combat', 0.0, keys=())
            reminder.observe('combat', 0.1, keys=('1', 'e', 'q', 'lmb'))
            view = reminder.view()
            self.assertTrue(view.off)
            self.assertIsNone(view.axis)
            self.assertEqual(view.words, problem)
            self.assertIsNone(reminder.follow)

    def test_quick_taps_between_ticks_advance_reminder(self):
        axis = flow_axis()
        reminder = Reminder(axis)
        reminder.observe('combat', 0.0, keys=frozenset(), presses=[])
        # The monitor saw '1' press+release between two reminder ticks: the
        # held snapshot is already empty but the press event is preserved.
        reminder.observe('combat', 0.1, keys=frozenset(), presses=['1'])
        self.assertEqual(reminder.follow.track.n, 1)
        reminder.observe('combat', 0.2, keys=frozenset(), presses=['e'])
        self.assertEqual(reminder.follow.track.n, 2)
        # Ordered presses in one tick are applied in order.
        reminder.observe('combat', 0.3, keys=frozenset(), presses=['1', 'e'])
        self.assertEqual(reminder.follow.track.n, 3)

    def test_key_monitor_catches_press_and_release_between_polls(self):
        held = set()
        codes = {'1': 0x31, 'e': 0x45}
        monitor = KeyMonitor(probe=lambda code: 0x8000 if code in held else 0)
        monitor.poll()
        self.assertEqual(monitor.take(), (frozenset(), []))
        held.add(0x45)
        monitor.poll()
        held.discard(0x45)
        monitor.poll()
        self.assertEqual(monitor.take(), (frozenset(), ['e']))
        self.assertEqual(monitor.take(), (frozenset(), []))
        held.update((0x31, 0x45))
        monitor.poll()
        self.assertEqual(monitor.take()[0], frozenset({'1', 'e'}))
        held.clear()
        monitor.poll()
        self.assertEqual(monitor.take()[0], frozenset())

    def test_team_mismatch_stops_guidance_and_does_not_advance(self):
        axis = flow_axis()
        reminder = Reminder(axis)
        reminder.observe('combat', 0.0, keys=())
        self.assertEqual(reminder.bind_team(('甲', '乙')), '')
        self.assertEqual(team_mismatch(axis, ('甲', '乙', '丙')), '')
        message = reminder.bind_team(('乙', '甲'))
        self.assertIn('不一样', message)
        reminder.observe('combat', 0.1, keys=('1',))
        reminder.observe('combat', 0.2, keys=('e',))
        view = reminder.view()
        self.assertTrue(view.off)
        self.assertIsNone(view.axis)
        self.assertEqual(view.words, message)
        self.assertEqual(reminder.follow.track.n, 0)
        # keys held during the mismatch are not replayed once it is cleared
        reminder.bind_team(('甲', '乙'))
        reminder.observe('combat', 0.3, keys=())
        self.assertEqual(reminder.follow.track.n, 0)
        self.assertFalse(reminder.view().off)
        reminder.observe('combat', 0.4, keys=('1',))
        self.assertEqual(reminder.follow.track.n, 1)

    def test_unconfirmed_lineup_keeps_guidance_until_timeout(self):
        message = team_mismatch(flow_axis(), None)
        self.assertIn('确认不了', message)
        reminder = Reminder(flow_axis())
        reminder.observe('combat', 0.0, keys=())
        self.assertEqual(reminder.bind_team(None, 0.0), '')
        self.assertFalse(reminder.view().off)
        reminder.observe('combat', 0.1, keys=('1',))
        self.assertEqual(reminder.follow.track.n, 1)
        self.assertFalse(reminder.view().off)
        self.assertEqual(reminder.bind_team(None, TEAM_LOST_AFTER - 0.1), '')
        self.assertFalse(reminder.view().off)
        # The lineup is confirmed again before the timeout: progress is kept.
        self.assertEqual(reminder.bind_team(('甲', '乙'), 2.0), '')
        self.assertEqual(reminder.follow.track.n, 1)
        self.assertFalse(reminder.view().off)
        # A new outage gets a fresh grace period and stops only at the timeout.
        self.assertEqual(reminder.bind_team(None, 3.0), '')
        self.assertEqual(reminder.bind_team(None, 3.0 + TEAM_LOST_AFTER - 0.1), '')
        self.assertFalse(reminder.view().off)
        self.assertEqual(reminder.bind_team(None, 3.0 + TEAM_LOST_AFTER), message)
        view = reminder.view()
        self.assertTrue(view.off)
        self.assertIsNone(view.axis)
        self.assertEqual(view.words, message)
        self.assertEqual(reminder.follow.track.n, 1)
        # Confirming the team again clears the stop without losing progress.
        self.assertEqual(reminder.bind_team(('甲', '乙'), 10.0), '')
        self.assertFalse(reminder.view().off)
        self.assertEqual(reminder.follow.track.n, 1)
        self.assertIn('确认不了', team_mismatch(Axis('空', (), (), ()), None))

    def test_hidden_wheel_or_unreadable_slot_uses_grace_but_mismatch_stops(self):
        axis = flow_axis()
        reminder = Reminder(axis)
        reminder.observe('combat', 0.0, keys=())
        self.assertEqual(
            reminder.bind_team(TeamReading(members=('甲', '乙')), 0.0), '')
        reminder.observe('combat', 0.1, keys=('1',))
        self.assertEqual(reminder.follow.track.n, 1)
        # Ultimate animations can hide the wheel or some avatars temporarily.
        hidden = TeamReading(
            problem='战斗画面里看不清队伍轮盘（可能被挡住、不在场或正在切换），'
                    '确认不了游戏里当前的队伍，先别照着按')
        self.assertEqual(reminder.bind_team(hidden, 0.2), '')
        view = reminder.view()
        self.assertFalse(view.off)
        self.assertIs(view.axis, axis)
        self.assertEqual(reminder.follow.track.n, 1)
        self.assertEqual(
            reminder.bind_team(TeamReading(members=('甲', None)), 1.0), '')
        self.assertFalse(reminder.view().off)
        # Wheel returns within the grace period: same step, same progress.
        self.assertEqual(
            reminder.bind_team(TeamReading(members=('甲', '乙')), 1.5), '')
        self.assertFalse(reminder.view().off)
        self.assertEqual(reminder.follow.track.n, 1)
        # A readable but different character still stops at once.
        message = reminder.bind_team(TeamReading(members=('乙', '甲')), 2.0)
        self.assertIn('1 号位是乙', message)
        self.assertTrue(reminder.view().off)
        self.assertIsNone(reminder.view().axis)

    def test_team_mismatch_reports_only_declared_slots(self):
        axis = Axis('缺人', ('甲', EMPTY), (), (Step('switch', 1), Step('attack', 0, 1.0)))
        self.assertEqual(team_mismatch(axis, ('甲', '别人')), '')
        self.assertEqual(team_mismatch(axis, ('甲',)), '')
        self.assertIn('不一样', team_mismatch(axis, ('别人', '甲')))

    def test_bind_team_before_combat_is_ignored(self):
        reminder = Reminder(flow_axis())
        self.assertEqual(reminder.bind_team(('乙', '甲')), '')

    def test_manual_gauge_uses_configured_duration_as_timer(self):
        reminder = Reminder(gauge_axis())
        reminder.observe('combat', 0.0, keys=())
        reminder.observe('combat', 0.1, keys=('1',))
        reminder.observe('combat', 0.2, keys=())
        reminder.observe('combat', 0.3, keys=('lmb',))
        self.assertEqual(reminder.follow.track.n, 1)
        reminder.observe('combat', 5.0, keys=('lmb',))
        self.assertEqual(reminder.follow.track.n, 1)
        reminder.observe('combat', 15.3, keys=('lmb',))
        self.assertEqual(reminder.follow.track.n, 2)

    def test_plain_follow_never_completes_gauge_without_vision(self):
        axis = gauge_axis()
        follow = Follow(axis)
        follow.track.n, follow.began = 1, 0.0
        follow.tick(100.0)
        self.assertEqual(follow.track.n, 1)
        manual = ManualFollow(axis)
        manual.track.n, manual.began = 1, 0.0
        manual.tick(15.0)
        self.assertEqual(manual.track.n, 2)

    def test_stop_hides_and_forgets_follow(self):
        reminder = Reminder(flow_axis())
        reminder.observe('combat', 0.0, keys=())
        reminder.stop()
        self.assertIsNone(reminder.view())
        self.assertIsNone(reminder.follow)
        self.assertFalse(reminder.fighting)


class TestActiveAxis(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'axes')

    def test_no_axis_at_all(self):
        axis, reason = active(self.store)
        self.assertIsNone(axis)
        self.assertIn('还没有可用的轴', reason)
        self.assertIn('打轴', reason)

    def test_ready_axis_is_returned(self):
        ready = flow_axis('可用的轴')
        self.store.save(ready)
        self.store.use('可用的轴')
        axis, reason = active(self.store)
        self.assertEqual(reason, '')
        self.assertEqual(axis, ready)

    def test_broken_axis_file_stops_with_reason(self):
        folder = Path(self.tmp.name) / 'axes'
        folder.mkdir(parents=True)
        (folder / '坏的.axis').write_text('名称: 坏的\n队伍: 甲\n', 'utf-8')
        axis, reason = active(self.store)
        self.assertIsNone(axis)
        self.assertIn('有问题', reason)
        self.assertIn('坏的', reason)

    def test_incomplete_axis_selected_is_rejected(self):
        axis = Axis('草稿', ('甲',), (), (Step('attack', 0, 1.0),))
        saved = self.store.save(axis)
        self.store.use(saved)
        found, reason = active(self.store)
        self.assertIsNone(found)
        self.assertIn('有问题', reason)
        self.assertIn('第一步要先选谁上场', reason)

    def test_missing_selected_file_stops_with_reason(self):
        self.store.save(flow_axis('存在'))
        self.store.using = lambda: '不见了'
        axis, reason = active(self.store)
        self.assertIsNone(axis)
        self.assertIn('找不到轴「不见了」', reason)

    def test_unreadable_axis_stops_with_reason(self):
        self.store.save(flow_axis('编码坏'))
        path = Path(self.tmp.name) / 'axes' / '编码坏.axis'
        path.write_bytes(b'\xff\xfe\x00\x00')
        axis, reason = active(self.store)
        self.assertIsNone(axis)
        self.assertIn('读不出轴', reason)


class TestHeldKeysProbe(unittest.TestCase):
    def test_probe_only_reports_reminder_keys_and_never_sends(self):
        held_codes = {0x31, 0x45, 0x10, 0x01}
        got = key_module.held_keys(probe=lambda code: 0x8000 if code in held_codes else 0)
        self.assertEqual(got, frozenset({'1', 'e', 'shift', 'lmb'}))

    def test_probe_empty_and_high_bit_strict(self):
        self.assertEqual(key_module.held_keys(probe=lambda code: 0), frozenset())
        self.assertEqual(key_module.held_keys(probe=lambda code: 0x7FFF), frozenset())
        self.assertEqual(key_module.held_keys(probe=lambda code: 0x8001), frozenset(
            name for name in key_module.KEY_CODES))

    def test_key_map_covers_every_reminder_key(self):
        self.assertEqual(set(key_module.KEY_CODES), {'1', '2', '3', '4', 'e', 'q', 'shift', 'lmb'})
        self.assertEqual(len(set(key_module.KEY_CODES.values())), len(key_module.KEY_CODES))

    def test_missing_probe_raises_instead_of_guessing(self):
        with patch.object(key_module, '_system_probe', return_value=None):
            with self.assertRaises(OSError):
                key_module.held_keys()


class TestOverlaySource(unittest.TestCase):
    def setUp(self):
        overlay.hide()
        self.addCleanup(overlay.hide)

    def test_show_exposes_current_view_and_hide_clears(self):
        reminder = Reminder(flow_axis())
        self.assertIsNone(overlay.current())
        reminder.observe('combat', 0.0, keys=())
        overlay.show(reminder)
        view = overlay.current()
        self.assertIs(reminder.view().axis, view.axis)
        self.assertEqual(view.n, 0)
        overlay.hide()
        self.assertIsNone(overlay.current())


if __name__ == '__main__':
    unittest.main()
