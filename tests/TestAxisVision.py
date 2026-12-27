"""Production Axis Auto path: real calibrated templates + local combat fixtures.

These tests do not replace ``_read_team``/``_read_seen``.  They feed captured
local 16:9 frames through the default task route, whose vision reads the raw
upstream team-wheel/skill/ultimate templates under ``assets/``.
"""
from __future__ import annotations

import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src.axis import auto as auto_module
from src.axis import combat_vision, team_wheel
from src.axis.auto import AxisAutoTask
from src.axis.model import EMPTY, Axis, Step
from src.battle_vision import find_combat_hud
from src.held_inputs import held_controls

FIXTURES = Path(__file__).with_name('images')
COMPACT = 'combat_16x9_compact_legend.png'
DODGE = 'combat_16x9_dodge_a.png'
PRIMARY = 'combat_16x9_primary_legend_status_core.png'
SHIFTED = 'combat_16x9_shifted_hud.png'


def read_fixture(name):
    path = FIXTURES / name
    if not path.is_file():
        raise unittest.SkipTest(f'missing local combat fixture: {name}')
    return cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)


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


def make_task(frame):
    """Real task with real vision hooks; only frame source, clock and OS input are fakes."""
    task = AxisAutoTask(Mock(), None)
    ex = FakeExecutor()
    task._executor = ex
    task._enabled = True
    task._is_foreground = Mock(side_effect=lambda: not ex.paused)
    task._user_controls_probe = Mock(return_value=())
    task._now = Mock(return_value=0.0)
    task._read_frame = Mock(side_effect=lambda: frame)
    task._read_keys = Mock(return_value=frozenset())
    rec = Recorder()
    for name in ('send_key', 'send_key_down', 'send_key_up', 'mouse_down', 'mouse_up'):
        setattr(task, name, Mock(side_effect=getattr(rec, name)))
    task.info_set = Mock()
    task.log_info = Mock()
    task.log_warning = Mock()
    task.log_debug = Mock()
    return task, ex, rec


def run_at(task, now):
    task._now.return_value = now
    return task.run()


def message(task):
    if not task.info_set.called:
        return ''
    return str(task.info_set.call_args.args[-1])


@contextmanager
def running(axis):
    with patch.object(auto_module, 'active', return_value=(axis, '')):
        yield


class TestDefaultVisionReading(unittest.TestCase):
    def test_upstream_assets_are_present_raw(self):
        for name in (
                combat_vision.FIGHT_ICON_FILE, combat_vision.FIGHT_SIMPLE_FILE,
                combat_vision.E_LIT_FILE, combat_vision.Q_LIT_FILE,
                combat_vision.Q_KEY_FILE, combat_vision.Q_ALT_FILE):
            path = combat_vision.ASSET_DIR / name
            with self.subTest(name=name):
                self.assertTrue(path.is_file())
                self.assertGreater(path.stat().st_size, 100)
        self.assertTrue((combat_vision.ASSET_DIR / 'README.md').is_file())

    def test_real_fixture_readings_with_default_templates(self):
        compact = read_fixture(COMPACT)
        self.assertIsNotNone(find_combat_hud(compact))
        state = combat_vision.read_state(compact)
        self.assertEqual(state.problem, '')
        self.assertEqual(state.team.problem, '')
        self.assertEqual(state.team.members, (None, '馨西亚二世', '汀思黎', None))
        self.assertEqual(state.active, 1)
        self.assertTrue(state.skill_lit and not state.skill_dark)
        # Q is genuinely unreadable on this captured simplified HUD: upstream
        # any_ultimate returns (False, False), so it is unknown, never pressed.
        self.assertFalse(state.ultimate_lit or state.ultimate_dark)
        self.assertIn('Q 绝技亮暗看不清', state.warning)
        self.assertTrue(state.charged)

        state = combat_vision.read_state(read_fixture(DODGE))
        self.assertEqual(state.problem, '')
        self.assertEqual(state.team.members, (None, None, '汀思黎', '法索'))
        self.assertEqual(state.active, 1)
        self.assertTrue(state.skill_lit and state.ultimate_lit)
        self.assertEqual(state.warning, '')
        self.assertTrue(state.charged)

        state = combat_vision.read_state(read_fixture(PRIMARY))
        self.assertEqual(state.problem, '')
        self.assertEqual(state.team.members, (None, None, None, '汀思黎'))
        self.assertEqual(state.active, 3)
        self.assertTrue(state.skill_lit and state.ultimate_dark)
        self.assertFalse(state.ultimate_lit)
        self.assertEqual(state.warning, '')
        self.assertFalse(state.charged)

        state = combat_vision.read_state(read_fixture(SHIFTED))
        self.assertEqual(state.problem, '')
        self.assertEqual(state.team.members, (None, None, None, '法索'))
        self.assertEqual(state.active, 1)
        self.assertTrue(state.skill_dark and state.ultimate_dark)
        self.assertFalse(state.skill_lit or state.ultimate_lit)
        self.assertEqual(state.warning, '')

    def test_read_state_supported_16_9_resolutions(self):
        base = read_fixture(DODGE)
        for size in ((1280, 720), (1600, 900), (1920, 1080), (2304, 1296), (3840, 2160)):
            with self.subTest(size=size):
                if size == base.shape[1::-1]:
                    frame = base
                else:
                    interpolation = cv2.INTER_AREA if size[0] > 1920 else cv2.INTER_CUBIC
                    frame = cv2.resize(base, size, interpolation=interpolation)
                state = combat_vision.read_state(frame)
                self.assertEqual(state.problem, '')
                self.assertEqual(state.team.members, (None, None, '汀思黎', '法索'))
                self.assertEqual(state.active, 1)
                self.assertTrue(state.skill_lit and state.ultimate_lit and state.charged)
                self.assertEqual(state.warning, '')

    def test_missing_templates_and_unreadable_frames_are_explained(self):
        frame = read_fixture(DODGE)
        with tempfile.TemporaryDirectory() as tmp, patch.object(combat_vision, 'ASSET_DIR', Path(tmp)):
            state = combat_vision.read_state(frame)
            self.assertIn('缺少战斗视觉素材', state.problem)
        for bad in (None, object(), np.zeros((1080, 1920), np.uint8)):
            with self.subTest(kind=type(bad).__name__):
                state = combat_vision.read_state(bad)
                self.assertTrue(state.problem)
                self.assertIn('看不清战斗画面', state.problem)

    def test_constructed_blank_skill_icons_are_unknown_never_lit(self):
        frame = read_fixture(DODGE).copy()
        # Deterministic constructed control on a real frame: replace both
        # calibrated icon regions with pixels that are neither calibrated
        # "lit" nor "dark" (178 gray for E, low-glow/vivid color for Q).
        frame[903:1048, 1622:1766] = (100, 100, 220)
        frame[838:927, 1760:1850] = 178
        state = combat_vision.read_state(frame)
        self.assertEqual(state.problem, '')
        self.assertFalse(state.skill_lit or state.skill_dark)
        self.assertFalse(state.ultimate_lit or state.ultimate_dark)
        self.assertIn('E 技能亮暗看不清，不会按 E', state.warning)
        self.assertIn('Q 绝技亮暗看不清，不会按 Q', state.warning)

    def test_wheel_problem_does_not_block_solo_skill_reading(self):
        frame = read_fixture(DODGE).copy()
        frame[700:1080, 0:380] = 128  # simulated cover over the team wheel only
        state = combat_vision.read_state(frame)
        self.assertIn('确认不了游戏里当前的队伍', state.problem)
        self.assertTrue(state.readable)
        self.assertTrue(state.skill_lit and state.ultimate_lit)
        task, _, rec = make_task(frame)
        axis = Axis('单人', ('甲',), (), (Step('switch', 1), Step('skill')))
        with running(axis):
            run_at(task, 0.0)
            run_at(task, 0.2)
        self.assertEqual(rec.events, [('tap', 'e', 0.05)])
        task.finish()


class TestDefaultTaskVisionRoute(unittest.TestCase):
    def test_default_methods_are_not_overridden_and_read_real_frames(self):
        frame = read_fixture(COMPACT)
        axis = Axis('真实轮盘', (EMPTY, '馨西亚', '汀思黎', EMPTY), (),
                    (Step('switch', 2), Step('skill')))
        task, _, _ = make_task(frame)
        self.assertIs(task._read_team.__func__, AxisAutoTask._read_team)
        self.assertIs(task._read_seen.__func__, AxisAutoTask._read_seen)
        reading = task._read_team(frame)
        self.assertEqual(reading.problem, '')
        self.assertEqual(reading.active, 1)
        self.assertEqual(reading.members, (None, '馨西亚二世', '汀思黎', None))
        seen = task._read_seen(frame, axis)
        self.assertEqual(seen.slot, 1)
        self.assertTrue(seen.skill and seen.skill_dark is False)
        self.assertFalse(seen.ultimate or seen.ultimate_dark)
        self.assertTrue(seen.full)

    def test_real_multi_member_route_switches_from_observed_active_slot(self):
        frame = read_fixture(COMPACT)
        axis = Axis('真实轮盘', (EMPTY, '馨西亚', '汀思黎', EMPTY), (),
                    (Step('switch', 2), Step('skill'), Step('attack', 0, 2.0)))
        task, ex, rec = make_task(frame)
        with running(axis):
            run_at(task, 0.0)
        # Active slot 1 and axis declares slot 1 blank: still a real observed
        # slot, so switching to declared slot 2 is driven on the default path.
        self.assertEqual(rec.events, [('tap', '2', 0.05)])
        self.assertIn('自动打轴', message(task))
        self.assertEqual(held_controls(task), set())
        task.finish()

    def test_real_route_drives_lit_skill_then_ultimate_then_attack_hold(self):
        axis = Axis('真实连招', ('甲',), (),
                    (Step('switch', 1), Step('skill'), Step('ultimate'),
                     Step('attack', 0, 2.0)))
        dodge = read_fixture(DODGE)
        primary = read_fixture(PRIMARY)
        shifted = read_fixture(SHIFTED)
        task, _, rec = make_task(dodge)
        with running(axis):
            run_at(task, 0.0)      # switch lands; wait LANDED before a skill
            self.assertEqual(rec.events, [])
            run_at(task, 0.2)      # E confirmed lit -> tap E
            self.assertEqual(rec.events, [('tap', 'e', 0.05)])
            run_at(task, 0.5)      # E still lit inside gap -> upstream falls back to attack
            self.assertEqual(rec.events[-1], ('down', 'mouse', 'left'))
            self.assertEqual(held_controls(task), {('mouse', 'left')})
            run_at(task, 0.8)      # E still lit after gap -> bounded retry (TRIES=2)
            self.assertEqual(rec.events[-2:], [('up', 'mouse', 'left'), ('tap', 'e', 0.05)])
            self.assertFalse(any(event[0] == 'tap' and event[1] == 'q' for event in rec.events))
            task._read_frame.side_effect = lambda: primary
            run_at(task, 1.1)      # still E lit -> attack hold while waiting retry gap
            self.assertFalse(any(event[0] == 'tap' and event[1] == 'q' for event in rec.events))
            task._read_frame.side_effect = lambda: shifted
            run_at(task, 1.6)      # E and Q confirmed dark on real shifted fixture
            self.assertIn('绝技', message(task))
            self.assertFalse(any(event[0] == 'tap' and event[1] == 'q' for event in rec.events))
            task._read_frame.side_effect = lambda: dodge
            run_at(task, 1.9)      # Q confirmed lit -> tap Q
            self.assertEqual(rec.events[-1], ('tap', 'q', 0.05))
            task._read_frame.side_effect = lambda: primary
            run_at(task, 2.2)      # real primary fixture: Q confirmed dark -> attack
        self.assertEqual(rec.events[-1], ('down', 'mouse', 'left'))
        self.assertEqual(held_controls(task), {('mouse', 'left')})
        task._read_frame.side_effect = lambda: dodge
        task.finish()
        self.assertEqual(rec.events[-1], ('up', 'mouse', 'left'))
        self.assertEqual(held_controls(task), set())

    def test_real_route_works_across_supported_resolutions(self):
        base = read_fixture(DODGE)
        axis = Axis('多分辨率', ('甲',), (),
                    (Step('switch', 1), Step('skill'), Step('attack', 0, 2.0)))
        for size in ((1280, 720), (1600, 900), (2304, 1296), (3840, 2160)):
            with self.subTest(size=size):
                interpolation = cv2.INTER_AREA if size[0] > 1920 else cv2.INTER_CUBIC
                frame = cv2.resize(base, size, interpolation=interpolation)
                task, _, rec = make_task(frame)
                with running(axis):
                    run_at(task, 0.0)
                    run_at(task, 0.2)
                self.assertEqual(rec.events, [('tap', 'e', 0.05)])
                task.finish()

    def test_one_vision_read_per_run_and_fresh_read_next_run(self):
        frame = read_fixture(COMPACT)
        axis = Axis('缓存', (EMPTY, '馨西亚', '汀思黎', EMPTY), (),
                    (Step('switch', 2), Step('skill')))
        task, _, _ = make_task(frame)
        with patch.object(auto_module, 'read_state', wraps=combat_vision.read_state) as spy, \
                running(axis):
            run_at(task, 0.0)
            self.assertEqual(spy.call_count, 1)
            self.assertEqual(task._read_frame.call_count, 1)
            run_at(task, 0.1)
            # Same ndarray identity still triggers a fresh read on the next run.
            self.assertEqual(spy.call_count, 2)
            self.assertEqual(task._read_frame.call_count, 2)
        task.finish()

    def test_unknown_q_on_real_compact_never_taps_q_and_explains(self):
        frame = read_fixture(COMPACT)
        axis = Axis('只看清E', ('甲',), (), (Step('ultimate'), Step('attack', 0, 2.0)))
        task, _, rec = make_task(frame)
        with running(axis):
            run_at(task, 0.0)
            run_at(task, 0.2)
        self.assertEqual(rec.events, [('down', 'mouse', 'left')])
        self.assertFalse(any(event[0] == 'tap' and event[1] == 'q' for event in rec.events))
        self.assertIn('Q 绝技亮暗看不清，不会按 Q', message(task))
        task.finish()

    def test_wrong_team_real_frame_stops_before_any_key_and_explains(self):
        frame = read_fixture(COMPACT)
        axis = Axis('错队', (EMPTY, '侦探', EMPTY, EMPTY), (),
                    (Step('switch', 2), Step('skill')))
        task, _, rec = make_task(frame)
        with running(axis):
            run_at(task, 0.0)
        self.assertEqual(rec.events, [])
        self.assertEqual(held_controls(task), set())
        self.assertIn('2 号位是馨西亚二世', message(task))
        self.assertIn('侦探', message(task))
        self.assertIn('已停止自动打轴', message(task))

    def test_blank_frame_and_missing_wheel_templates_stop_with_reason(self):
        frame = read_fixture(COMPACT)
        wheel_hidden = frame.copy()
        wheel_hidden[700:1080, 0:380] = 128  # HUD still visible, wheel covered
        axis = Axis('轮盘', (EMPTY, '馨西亚', EMPTY, EMPTY), (), (Step('skill'),))
        task, _, rec = make_task(wheel_hidden)
        with running(axis):
            run_at(task, 0.0)
        self.assertEqual(rec.events, [])
        self.assertIn('确认不了游戏里当前的队伍', message(task))

        task, _, rec = make_task(frame)
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(team_wheel, 'WHEEL_DIR', Path(tmp)), running(axis):
            run_at(task, 0.0)
        self.assertEqual(rec.events, [])
        self.assertIn('缺少队伍轮盘识别素材', message(task))

    def test_missing_skill_templates_stop_before_keys_for_solo_and_team_axes(self):
        frame = read_fixture(DODGE)
        with tempfile.TemporaryDirectory() as tmp, patch.object(combat_vision, 'ASSET_DIR', Path(tmp)):
            for axis in (Axis('单人', ('甲',), (), (Step('skill'),)),
                         Axis('队伍', (EMPTY, EMPTY, '汀思黎', '法索'), (), (Step('skill'),))):
                with self.subTest(team=axis.team):
                    task, _, rec = make_task(frame)
                    with running(axis):
                        run_at(task, 0.0)
                    self.assertEqual(rec.events, [])
                    self.assertIn('缺少战斗视觉素材', message(task))
                    self.assertEqual(held_controls(task), set())

    def test_focus_loss_after_real_hold_releases_before_frame_read(self):
        frame = read_fixture(DODGE)
        axis = Axis('失焦', ('甲',), (), (Step('attack', 0, 2.0),))
        task, ex, rec = make_task(frame)
        with running(axis):
            run_at(task, 0.0)
            self.assertEqual(rec.events, [('down', 'mouse', 'left')])
            ex.paused = True
            task._read_frame = Mock(side_effect=AssertionError('must not capture while unfocused'))
            run_at(task, 0.1)
        self.assertEqual(rec.events[-1], ('up', 'mouse', 'left'))
        self.assertEqual(held_controls(task), set())
        task._read_frame.assert_not_called()
        self.assertIn('不在前台', message(task))


if __name__ == '__main__':
    unittest.main()
