"""Real team-wheel adapter and the default manual-reminder team path."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src.axis import overlay, roster, team_wheel
from src.axis.model import EMPTY, Axis, Step
from src.axis.reminder import Reminder, TEAM_LOST_AFTER
from src.axis.task import AxisTask

SLUGS = ('detective-muninn', 'tinsley', 'cynthia-ii', 'firtho')
ZH = {'detective-muninn': '侦探', 'tinsley': '汀思黎',
      'cynthia-ii': '馨西亚二世', 'firtho': '法索'}
ZH_TEAM = tuple(ZH[slug] for slug in SLUGS)
TAGS_FILE = 'sp_auto_wheel_tags_1920x1080_0_0.png'


def _read(path):
    return cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_UNCHANGED)


def _draw_tags(frame, tags):
    if not tags:
        return frame
    sheet = _read(Path(team_wheel.WHEEL_DIR) / TAGS_FILE)
    for slot in tags:
        x, y = team_wheel.TAGS[slot]
        piece = sheet[:, (slot - 1) * 28:slot * 28]
        mask = piece[:, :, 3] > 0
        gray = piece[:, :, 0]
        target = frame[y:y + 28, x:x + 28]
        target[mask] = np.repeat(gray[:, :, None], 3, axis=2)[mask]
    return frame


def compose_frame(lineup=SLUGS, *, size=(1920, 1080), tags=(2, 3, 4), seed=7):
    """A 1080p test frame with avatars/tags at measured positions."""
    rng = np.random.default_rng(seed)
    frame = rng.integers(20, 236, (1080, 1920, 3), dtype=np.uint8)
    for (_, cx, cy, _, _), slug in zip(team_wheel.WHEEL_SLOTS, lineup):
        avatar = _read(Path(team_wheel.WHEEL_DIR) / f'{slug}.png')
        height, width = avatar.shape[:2]
        x, y = cx - width // 2, cy - height // 2
        frame[y:y + height, x:x + width] = avatar[:, :, :3]
    frame = _draw_tags(frame, tags)
    if tuple(size) != (1920, 1080):
        interpolation = cv2.INTER_AREA if size[0] > 1920 else cv2.INTER_CUBIC
        frame = cv2.resize(frame, tuple(size), interpolation=interpolation)
    return frame


def corrupt_slot(frame, slot_index):
    """Cover one wheel avatar with noise while keeping its tag visible."""
    _, cx, cy, _, _ = team_wheel.WHEEL_SLOTS[slot_index]
    rng = np.random.default_rng(99 + slot_index)
    frame[cy - 34:cy + 34, cx - 34:cx + 34] = rng.integers(
        0, 256, (68, 68, 3), dtype=np.uint8)
    return _draw_tags(frame, (2, 3, 4))


class TestWheelRecognition(unittest.TestCase):
    def test_recognizes_real_templates_in_slot_order(self):
        for lineup in (SLUGS, ('tinsley', 'firtho', 'detective-muninn', 'cynthia-ii')):
            with self.subTest(lineup=lineup):
                reading = team_wheel.read_team(compose_frame(lineup))
                self.assertEqual(reading.problem, '')
                self.assertEqual(reading.members, tuple(ZH[s] for s in lineup))

    def test_reads_supported_16_9_resolutions(self):
        base = compose_frame()
        for size in ((1280, 720), (1600, 900), (2304, 1296), (3840, 2160)):
            with self.subTest(size=size):
                interpolation = cv2.INTER_AREA if size[0] > 1920 else cv2.INTER_CUBIC
                frame = cv2.resize(base, size, interpolation=interpolation)
                reading = team_wheel.read_team(frame)
                self.assertEqual(reading.problem, '', (size, reading))
                self.assertEqual(reading.members, ZH_TEAM)

    def test_real_combat_fixture_recognizes_wheel_and_unseen_slots_fail_closed(self):
        fixture = Path(__file__).with_name('images') / 'combat_16x9_compact_legend.png'
        if not fixture.is_file():
            self.skipTest('missing local combat fixture')
        frame = cv2.imdecode(np.fromfile(str(fixture), dtype=np.uint8), cv2.IMREAD_COLOR)
        reading = team_wheel.read_team(frame)
        self.assertEqual(reading.problem, '')
        # Real capture: the wheel is visible and two template characters match;
        # the active and fourth slots have no reliable template match.
        self.assertEqual(reading.members, (None, '馨西亚二世', '汀思黎', None))
        matched = Axis('真实画面', (EMPTY, '馨西亚', '汀思黎', EMPTY), (), ())
        self.assertEqual(roster.lineup_problem(matched, reading), '')
        wrong = Axis('真实错位', (EMPTY, '侦探', EMPTY, EMPTY), (), ())
        message = roster.lineup_problem(wrong, reading)
        self.assertIn('2 号位是馨西亚二世', message)
        self.assertIn('侦探', message)
        unseen = Axis('真实未知位', ('侦探',), (), ())
        message = roster.lineup_problem(unseen, reading)
        self.assertIn('1 号位', message)
        self.assertIn('认不出', message)

    def test_missing_templates_or_blank_frames_are_explained(self):
        good = compose_frame()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(team_wheel, 'WHEEL_DIR', Path(tmp)):
                reading = team_wheel.read_team(good)
        self.assertIn('缺少队伍轮盘识别素材', reading.problem)
        self.assertIn('确认不了', reading.problem)
        for bad in (None, object(), np.full((1080, 1920, 3), 128, np.uint8),
                    np.full((1000, 1600, 3), 128, np.uint8),
                    np.full((720, 1280), 128, np.uint8)):
            with self.subTest(kind=type(bad).__name__):
                reading = team_wheel.read_team(bad)
                self.assertTrue(reading.problem)
                self.assertIn('确认不了', reading.problem)

    def test_active_tag_gate_rejects_hidden_or_switching_wheel(self):
        for tags in ((), (2, 3), (1, 2, 3, 4)):
            with self.subTest(tags=tags):
                reading = team_wheel.read_team(compose_frame(tags=tags))
                self.assertTrue(reading.problem, reading)
                self.assertIn('确认不了', reading.problem)
                self.assertFalse(any(reading.members))

    def test_unrecognized_slot_is_none_and_comparison_stops(self):
        reading = team_wheel.read_team(corrupt_slot(compose_frame(), 2))
        self.assertEqual(reading.problem, '')
        self.assertIsNone(reading.members[2])
        self.assertEqual(reading.members[0], '侦探')
        axis = Axis('确认', ZH_TEAM, (), ())
        message = roster.lineup_problem(axis, reading)
        self.assertIn('3 号位', message)
        self.assertIn('认不出', message)
        self.assertIn('馨西亚二世', message)
        self.assertIn('先别照着按', message)


class TestLineupComparison(unittest.TestCase):
    def test_same_team_and_aliases_pass(self):
        axis = Axis('同名', ZH_TEAM, (), ())
        self.assertEqual(roster.lineup_problem(
            axis, team_wheel.TeamReading(members=ZH_TEAM)), '')
        alias = Axis('别名', ('雾宁', '汀思梨', '馨西亚', 'firtho'), (), ())
        self.assertEqual(roster.lineup_problem(
            alias, team_wheel.TeamReading(members=ZH_TEAM)), '')

    def test_wrong_slot_names_slot_and_character(self):
        axis = Axis('错位', ('侦探', '法索'), (), ())
        message = roster.lineup_problem(
            axis, team_wheel.TeamReading(members=ZH_TEAM))
        self.assertIn('2 号位是汀思黎', message)
        self.assertIn('法索', message)
        self.assertIn('不一样', message)
        self.assertIn('别照着按', message)

    def test_roster_names_compare_canonically_and_unknown_slot_fails_closed(self):
        axis = Axis('全名录', ('灰姑娘', '汀思黎', '馨西亚二世', '库拉蒂'), (), ())
        reading = team_wheel.TeamReading(
            members=('灰姑娘', '汀思黎', '馨西亚二世', '库拉蒂'))
        self.assertEqual(roster.lineup_problem(axis, reading), '')
        # A roster name outside the four wheel templates is now a normal
        # mismatch instead of "cannot identify".
        message = roster.lineup_problem(
            axis, team_wheel.TeamReading(members=ZH_TEAM))
        self.assertIn('1 号位是侦探', message)
        self.assertIn('灰姑娘', message)
        self.assertIn('不一样', message)
        unknown_slot = team_wheel.TeamReading(members=(None, '汀思黎', None, None))
        message = roster.lineup_problem(
            Axis('只认四个', ('灰姑娘',), (), ()), unknown_slot)
        self.assertIn('1 号位', message)
        self.assertIn('认不出', message)
        self.assertIn('灰姑娘', message)

    def test_blank_slots_are_skipped_and_probe_problem_is_kept(self):
        axis = Axis('留空', (EMPTY, '侦探', EMPTY, EMPTY), (), ())
        reading = team_wheel.TeamReading(members=('汀思黎', '侦探', None, None))
        self.assertEqual(roster.lineup_problem(axis, reading), '')
        problem = team_wheel.TeamReading(problem='缺少队伍角标，确认不了队伍')
        self.assertEqual(roster.lineup_problem(
            axis, problem), '缺少队伍角标，确认不了队伍')
        disclaimer = Axis('无要求', (), (), ())
        self.assertEqual(roster.lineup_problem(
            disclaimer, team_wheel.TeamReading(members=ZH_TEAM)), '')


class TestDefaultTaskTeamPath(unittest.TestCase):
    def make_task(self, frame, axis):
        task = AxisTask(Mock(), None)
        executor = Mock()
        task._executor = executor
        task._is_foreground = Mock(return_value=True)
        task._now = Mock(return_value=0.0)
        task._read_frame = Mock(return_value=frame)
        task._read_keys = Mock(return_value=frozenset())
        task.info_set = Mock()
        task.log_warning = Mock()
        task.log_info = Mock()
        task.log_debug = Mock()
        # Deliberately no `task._read_team = ...`: use the production adapter.
        return task, executor

    def patches(self, axis, *, real_hud=False):
        values = {'active': Mock(return_value=(axis, ''))}
        if not real_hud:
            values['find_combat_hud'] = Mock(return_value=object())
        return patch.multiple('src.axis.task', **values)

    def test_default_task_recognizes_same_team_and_stays_read_only(self):
        axis = Axis('轮盘', ZH_TEAM, (), (Step('switch', 1), Step('skill')))
        task, executor = self.make_task(compose_frame(), axis)
        self.assertIs(task._read_team.__func__, AxisTask._read_team)
        with self.patches(axis), patch.object(overlay, 'show') as show, \
                patch.object(overlay, 'hide'):
            self.assertFalse(task.run())
            self.assertIsNotNone(task._reminder)
            view = task._reminder.view()
            self.assertFalse(view.off)
            self.assertEqual(view.words, '')
            show.assert_called_once_with(task._reminder)
            task._now.return_value = 0.1
            task._read_keys.return_value = frozenset({'1'})
            task.run()
            self.assertEqual(task._reminder.follow.track.n, 1)
        self.assertEqual(executor.mock_calls, [])

    def test_default_task_wrong_team_stops_and_explains_slot_character(self):
        axis = Axis('错队', ('侦探', '法索'), (), (Step('switch', 1), Step('skill')))
        task, executor = self.make_task(compose_frame(), axis)
        with self.patches(axis), patch.object(overlay, 'show') as show, \
                patch.object(overlay, 'hide'):
            task.run()
            reminder = task._reminder
            view = reminder.view()
            self.assertTrue(view.off)
            self.assertIsNone(view.axis)
            self.assertIn('2 号位是汀思黎', view.words)
            self.assertIn('法索', view.words)
            task._now.return_value = 0.1
            task._read_keys.return_value = frozenset({'1'})
            task.run()
            self.assertEqual(reminder.follow.track.n, 0)
            self.assertTrue(reminder.view().off)
            # Real frame now matches the axis while '1' is still held: no replay.
            task._read_frame.return_value = compose_frame(
                ('detective-muninn', 'firtho', 'cynthia-ii', 'tinsley'))
            task._now.return_value = 0.2
            task.run()
            self.assertEqual(reminder.view().words, '')
            self.assertEqual(reminder.follow.track.n, 0)
            # Release then press again advances normally.
            task._read_keys.return_value = frozenset()
            task._now.return_value = 0.3
            task.run()
            task._read_keys.return_value = frozenset({'1'})
            task._now.return_value = 0.4
            task.run()
            self.assertEqual(reminder.follow.track.n, 1)
            self.assertGreaterEqual(show.call_count, 1)
        self.assertEqual(executor.mock_calls, [])

    def test_default_task_unreadable_wheel_stops_with_reason(self):
        axis = Axis('轮盘', ZH_TEAM, (), (Step('switch', 1), Step('skill')))
        blank = np.full((1080, 1920, 3), 128, np.uint8)
        task, executor = self.make_task(blank, axis)
        with self.patches(axis), patch.object(overlay, 'show'), \
                patch.object(overlay, 'hide'):
            task.run()
            view = task._reminder.view()
            self.assertFalse(view.off)
            self.assertEqual(view.words, '')
            # Within the grace period the axis and progress stay alive.
            task._now.return_value = 1.0
            task._read_keys.return_value = frozenset({'1'})
            task.run()
            self.assertEqual(task._reminder.follow.track.n, 1)
            self.assertFalse(task._reminder.view().off)
            # Still unreadable past the timeout: guidance stops with a reason.
            task._now.return_value = TEAM_LOST_AFTER
            task.run()
            view = task._reminder.view()
            self.assertTrue(view.off)
            self.assertIn('确认不了', view.words)
            task._now.return_value = TEAM_LOST_AFTER + 0.1
            task._read_keys.return_value = frozenset()
            task.run()
            task._now.return_value = TEAM_LOST_AFTER + 0.2
            task._read_keys.return_value = frozenset({'1'})
            task.run()
            self.assertEqual(task._reminder.follow.track.n, 1)
        self.assertEqual(executor.mock_calls, [])

    def test_default_task_real_combat_fixture_drives_partial_team_check(self):
        fixture = Path(__file__).with_name('images') / 'combat_16x9_compact_legend.png'
        if not fixture.is_file():
            self.skipTest('missing local combat fixture')
        frame = cv2.imdecode(np.fromfile(str(fixture), dtype=np.uint8), cv2.IMREAD_COLOR)
        good = Axis('真实队伍', (EMPTY, '馨西亚', '汀思黎', EMPTY), (), (Step('skill'),))
        task, executor = self.make_task(frame, good)
        # Use the real HUD gate on this fixture as well: no find_combat_hud mock.
        with self.patches(good, real_hud=True), patch.object(overlay, 'show'), \
                patch.object(overlay, 'hide'):
            task.run()
            view = task._reminder.view()
            self.assertFalse(view.off)
            self.assertEqual(view.words, '')
        self.assertEqual(executor.mock_calls, [])
        # Slots outside the four wheel templates (灰姑娘/库拉蒂) are filled by
        # the roster portrait fallback and confirm the full team as well.
        full = Axis('头像补全队伍', ('库拉蒂', '馨西亚', '汀思黎', '灰姑娘'), (),
                    (Step('switch', 1), Step('skill')))
        task, executor = self.make_task(frame, full)
        with self.patches(full, real_hud=True), patch.object(overlay, 'show'), \
                patch.object(overlay, 'hide'):
            task.run()
            view = task._reminder.view()
            self.assertFalse(view.off)
            self.assertEqual(view.words, '')
        self.assertEqual(executor.mock_calls, [])
        bad = Axis('真实错队', (EMPTY, '侦探', EMPTY, EMPTY), (), (Step('skill'),))
        task, executor = self.make_task(frame, bad)
        with self.patches(bad, real_hud=True), patch.object(overlay, 'show'), \
                patch.object(overlay, 'hide'):
            task.run()
            view = task._reminder.view()
            self.assertTrue(view.off)
            self.assertIn('2 号位是馨西亚二世', view.words)
            self.assertIn('侦探', view.words)
        self.assertEqual(executor.mock_calls, [])

    def test_reminder_bind_team_dispatches_reading_fail_closed(self):
        axis = Axis('轮盘', ('侦探', '法索'), (), (Step('switch', 1), Step('skill')))
        reminder = Reminder(axis)
        reminder.observe('combat', 0.0, None)
        message = reminder.bind_team(team_wheel.TeamReading(members=ZH_TEAM), 0.0)
        self.assertIn('2 号位是汀思黎', message)
        self.assertTrue(reminder.view().off)
        # An unreadable reading is held for the grace timeout before stopping.
        reminder = Reminder(axis)
        reminder.observe('combat', 0.0, None)
        problem = team_wheel.TeamReading(problem='缺少队伍轮盘识别素材，确认不了队伍')
        self.assertEqual(reminder.bind_team(problem, 1.0), '')
        self.assertFalse(reminder.view().off)
        self.assertEqual(
            reminder.bind_team(problem, 1.0 + TEAM_LOST_AFTER), problem.problem)
        self.assertTrue(reminder.view().off)


if __name__ == '__main__':
    unittest.main()
