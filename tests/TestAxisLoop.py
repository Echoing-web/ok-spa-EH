"""Offline tests for built-in teams, character profiles and AxisLoopTask."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from src.axis import auto as auto_module
from src.axis import profiles as profiles_module
from src.axis import roster, teams
from src.axis.loop import AxisLoopTask, CONFIRM_FRAMES, PROMPT_COOLDOWN
from src.axis.model import Axis, check
from src.axis.profiles import (
    ACTIONS, ProfileStore, crop_portrait, normalize_action, similarity,
)
from src.axis.program import FrameView
from src.axis.resources import prepare
from src.axis.team_wheel import TeamReading
from src.input_guard import GuardDecision
from tests.TestAxisDsl import Recorder, FakeExecutor, observation, make_task


def reading(members=('灰姑娘', '考狄莱', '馨西亚二世', '库拉蒂'), active=1, problem=''):
    return TeamReading(members=tuple(members), active=active, problem=problem)


class TestBuiltinTeams(unittest.TestCase):
    def test_shipped_builtins_validate_cleanly(self):
        self.assertEqual(teams.validate_builtins(), [])
        self.assertEqual(set(teams.TEAMS), {'cinderella', 'detective', 'longwind'})
        for info in teams.TEAMS.values():
            axis = teams.build_axis(info.key, info.members)
            self.assertTrue(axis.is_script)
            self.assertEqual(check(axis), [])
            self.assertEqual(axis.team, info.members)

    def test_resolve_accepts_key_title_and_casefold(self):
        self.assertEqual(teams.resolve('cinderella'), 'cinderella')
        self.assertEqual(teams.resolve('灰姑娘队'), 'cinderella')
        self.assertEqual(teams.resolve('DETECTIVE'), 'detective')
        self.assertEqual(teams.resolve('侦探队四人轮换'), 'longwind')
        self.assertIsNone(teams.resolve('none'))
        self.assertIsNone(teams.resolve(None))

    def test_cinderella_matches_any_slot_order_and_rejects_other_members(self):
        order = ('库拉蒂', '考狄莱', '灰姑娘', '馨西亚二世')
        self.assertEqual(teams.match('cinderella', order), order)
        self.assertIsNone(teams.match('cinderella', ('库拉蒂', '考狄莱', '灰姑娘', '汀思黎')))
        self.assertIsNone(teams.match('cinderella', ('库拉蒂', '库拉蒂', '灰姑娘', '馨西亚二世')))
        self.assertIsNone(teams.match('cinderella', ('库拉蒂', '考狄莱', '灰姑娘')))
        self.assertIsNone(teams.match('cinderella', ('库拉蒂', '考狄莱', '灰姑娘', None)))

    def test_ordered_teams_require_exact_slots(self):
        detective = ('侦探', '汀思黎', '考狄莱', '馨西亚二世')
        self.assertEqual(teams.match('detective', detective), detective)
        self.assertIsNone(teams.match('detective', ('汀思黎', '侦探', '考狄莱', '馨西亚二世')))
        longwind = ('侦探', '汀思黎', '梭闪', '菲斯')
        self.assertEqual(teams.match('longwind', longwind), longwind)
        self.assertIsNone(teams.match('longwind', detective))
        # 海基 is a different role from 侦探(雾宁), never merged into 侦探队.
        self.assertIsNone(teams.match('detective', ('海基', '汀思黎', '考狄莱', '馨西亚二世')))

    def test_build_axis_maps_cinderella_placeholders_to_observed_slots(self):
        lineup = ('库拉蒂', '馨西亚二世', '考狄莱', '灰姑娘')
        axis = teams.build_axis('cinderella', lineup)
        self.assertEqual(axis.team, lineup)
        self.assertIn('switch(1)', axis.opening_script)  # 库拉蒂 in slot 1
        self.assertIn('switch(3)', axis.opening_script)  # 考狄莱 in slot 3
        self.assertIn('switch(2)', axis.script)          # 馨西亚二世 in slot 2
        self.assertIn('switch(4)', axis.script)          # 灰姑娘 in slot 4
        self.assertEqual(axis.name, '内置·灰姑娘队')
        with self.assertRaises(ValueError):
            teams.build_axis('cinderella', ('侦探', '汀思黎', '考狄莱', '馨西亚二世'))
        with self.assertRaises(ValueError):
            teams.build_axis('unknown', lineup)

    def test_problem_explains_unknown_or_wrong_lineup(self):
        text = teams.problem('cinderella', (None, '库拉蒂', '考狄莱', '灰姑娘'))
        self.assertIn('认不出', text if '认不出' in text else '看不清')
        self.assertIn('灰姑娘队', text)
        wrong = teams.problem('detective', ('侦探', '汀思黎', '考狄莱', '库拉蒂'))
        self.assertIn('不是「侦探队」', wrong)
        self.assertIn('顺序必须是', wrong)
        self.assertIn('站位可调', teams.problem('cinderella', ('侦探', '库拉蒂', '考狄莱', '灰姑娘')))
        self.assertIn('没有选择', teams.problem('unknown', ()))


class TestAxisProfiles(unittest.TestCase):
    def test_normalize_action_accepts_aliases_and_chinese_titles(self):
        self.assertEqual(normalize_action('all'), 'all')
        self.assertEqual(normalize_action('keep'), 'all')
        self.assertEqual(normalize_action('guard_only'), 'guard')
        self.assertEqual(normalize_action('仅闪避'), 'dodge')
        self.assertEqual(normalize_action('off'), 'none')
        self.assertEqual(normalize_action('二者关闭'), 'none')
        self.assertEqual(set(ACTIONS.values()), {'保留全部', '仅化解', '仅闪避', '二者关闭'})
        with self.assertRaises(ValueError):
            normalize_action('attack')

    def test_store_defaults_disabled_and_loads_corrupt_file_safely(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'axis_profiles.json'
            store = ProfileStore(path=path)
            self.assertFalse(store.enabled)
            self.assertEqual(store.problem, '')
            self.assertEqual(store.summary(), '未启用 · 保持当前化解/闪避设置')
            self.assertEqual(store.filter(np.zeros((720, 1280, 3), np.uint8), True, True), (True, True))
            path.write_text('{broken', 'utf-8')
            broken = ProfileStore(path=path)
            self.assertFalse(broken.enabled)
            self.assertTrue(broken.problem)
            self.assertEqual(broken.export_rules(), {})

    def test_rules_import_export_persist_and_reject_unknown_keys(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'axis_profiles.json'
            store = ProfileStore(path=path)
            with self.assertRaises(ValueError):
                store.import_rules({'路人': 'none'})
            with self.assertRaises(ValueError):
                store.import_rules({'灰姑娘': 'dance'})
            with self.assertRaises(ValueError):
                store.import_rules(['bad'])
            store.set_rule('灰姑娘', 'guard', save=True)
            store.set_rule('灰姑娘 · 魔法一夜', 'none', save=True)
            store.set_enabled(True, save=True)
            self.assertEqual(store.export_rules(),
                             {'灰姑娘': 'guard', '灰姑娘 · 魔法一夜': 'none'})
            store.set_rule('灰姑娘 · 魔法一夜', None, save=True)
            self.assertEqual(store.export_rules(), {'灰姑娘': 'guard'})

            reloaded = ProfileStore(path=path)
            self.assertTrue(reloaded.enabled)
            self.assertEqual(reloaded.rule('灰姑娘'), 'guard')
            self.assertEqual(reloaded.summary(), '已启用 · 1 条角色/外观规则，0 个本机模板')

    def test_rule_filtering_on_real_fixture_prefers_skin_rule(self):
        import cv2
        image = cv2.imdecode(np.fromfile(
            str(Path(__file__).resolve().parent / 'images' / 'combat_16x9_compact_legend.png'),
            dtype=np.uint8), cv2.IMREAD_COLOR)
        small = prepare(image)
        with tempfile.TemporaryDirectory() as folder:
            store = ProfileStore(Path(folder) / 'p.json')
            store.set_rule('库拉蒂', 'none', save=True)
            self.assertFalse(store.enabled)
            self.assertEqual(store.filter(small, True, True), (True, True))  # disabled
            store.set_enabled(True, save=True)
            self.assertEqual(store.filter(small, True, True), (False, False))
            store.set_rule('库拉蒂 · 骑士', 'dodge', save=True)
            self.assertEqual(store.filter(small, True, True), (False, True))
            store.set_rule('库拉蒂 · 骑士', 'guard', save=True)
            self.assertEqual(store.filter(small, True, True), (True, False))
            store.set_rule('库拉蒂 · 骑士', 'all', save=True)
            self.assertEqual(store.filter(small, True, True), (True, True))
            # An unreadable frame never changes the switches.
            self.assertEqual(store.filter(None, True, True), (True, True))

    def test_calibrated_template_has_priority_and_ambiguity_is_conservative(self):
        with tempfile.TemporaryDirectory() as folder:
            store = ProfileStore(Path(folder) / 'p.json')
            frame = np.random.default_rng(3).integers(0, 80, (720, 1280, 3), dtype=np.uint8)
            store.set_enabled(True, save=True)
            store.add_template('我的主控', 'none', image=frame)
            self.assertEqual(store.problem, '')
            self.assertEqual(len(store.profiles), 1)
            self.assertEqual(store.filter(frame, True, True), (False, False))
            store.set_template_action('我的主控', 'guard')
            self.assertEqual(store.filter(frame, True, True), (True, False))
            store.set_template_action('我的主控', 'dodge')
            self.assertEqual(store.filter(frame, True, True), (False, True))
            store.set_template_action('我的主控', 'all')
            self.assertEqual(store.filter(frame, True, True), (True, True))
            # A rule for the same frame's role cannot override a calibrated template.
            store.set_rule('库拉蒂', 'none', save=True)
            self.assertEqual(store.filter(frame, True, True), (True, True))
            store.set_template_action('我的主控', 'none')
            self.assertEqual(store.filter(frame, True, True), (False, False))
            # Two equally similar templates with different actions are ambiguous.
            store.add_template('另一主控', 'all', image=frame)
            self.assertEqual(store.filter(frame, True, True), (True, True))
            self.assertTrue(store.delete_template('另一主控'))
            self.assertFalse(store.delete_template('不存在'))
            self.assertEqual(store.filter(frame, True, True), (False, False))

    def test_template_rejects_bad_names_shapes_and_actions(self):
        with tempfile.TemporaryDirectory() as folder:
            store = ProfileStore(Path(folder) / 'p.json')
            frame = np.random.default_rng(4).integers(0, 80, (720, 1280, 3), dtype=np.uint8)
            with self.assertRaises(ValueError):
                store.add_template('', 'none', image=frame)
            with self.assertRaises(ValueError):
                store.add_template('bad\x00name', 'none', image=frame)
            with self.assertRaises(ValueError):
                store.add_template('名字' * 30, 'none', image=frame)
            with self.assertRaises(ValueError):
                store.add_template('好', 'dance', image=frame)
            with self.assertRaises(ValueError):
                store.add_template('好', 'none', image=np.zeros((10, 10, 3), np.uint8))
            with self.assertRaises(ValueError):
                store.set_rule('路人', 'none', save=False)
            self.assertEqual(store.profiles, ())

    def test_similarity_and_crop_shapes(self):
        frame = np.random.default_rng(5).integers(0, 120, (720, 1280, 3), dtype=np.uint8)
        crop = crop_portrait(frame)
        self.assertEqual(crop.shape, (43, 42, 3))
        self.assertEqual(similarity(crop, crop), 1.0)
        self.assertLess(similarity(crop, np.zeros_like(crop)), .95)
        self.assertEqual(similarity(crop, None), 0.0)


class LoopTaskMixin:
    def make_loop_task(self, builtin='灰姑娘队'):
        task = AxisLoopTask(Mock(), None)
        ex = FakeExecutor()
        task._executor = ex
        task._enabled = True
        task.config = dict(task.default_config)
        task.config['Built-in Team'] = builtin
        task._is_foreground = Mock(side_effect=lambda: not ex.paused)
        task._user_controls_probe = Mock(return_value=())
        task._now = Mock(return_value=0.0)
        task._read_frame = Mock(return_value=object())
        task._read_keys = Mock(return_value=frozenset())
        task._obs = observation(active=1)
        task._observe = Mock(return_value=task._obs)
        task._view = FrameView(slot=1, skill_lit=True, ultimate_lit=True,
                               reactor='full', resources=())
        task._read_view = Mock(return_value=task._view)
        task._allow_input = Mock(return_value=GuardDecision.allow())
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        task._profiles = ProfileStore(Path(temp.name) / 'profiles.json')
        rec = Recorder()
        for name in ('send_key', 'send_key_down', 'send_key_up', 'mouse_down', 'mouse_up'):
            setattr(task, name, Mock(side_effect=getattr(rec, name)))
        task.info_set = Mock()
        task.log_info = Mock()
        task.log_warning = Mock()
        task.log_debug = Mock()
        return task, rec


class TestAxisLoopTask(unittest.TestCase, LoopTaskMixin):
    def test_defaults_are_opt_in_and_config_is_validated(self):
        task = AxisLoopTask(Mock(), None)
        self.assertIs(task.default_config['_enabled'], False)
        self.assertEqual(task.name, 'Axis Loop')
        self.assertEqual(task.trigger_interval, 0.08)
        self.assertEqual(task.default_config['Built-in Team'], '灰姑娘队')
        self.assertIs(task.default_config['Auto Resolve'], True)
        self.assertIs(task.default_config['Auto Dodge'], True)
        self.assertEqual(task.default_config['Resolve Key'], 'space')
        self.assertEqual(task.default_config['Dodge Key'], 'shift')
        options = task.config_type['Built-in Team']['options']
        self.assertEqual(set(options), {'灰姑娘队', '侦探队', '侦探队四人轮换'})
        for key in ('Built-in Team', 'Auto Resolve', 'Auto Dodge', 'Resolve Key', 'Dodge Key'):
            self.assertTrue(task.config_description[key])
        self.assertIsNone(task.validate_config('Built-in Team', '侦探队'))
        self.assertIsNone(task.validate_config('Auto Resolve', False))
        self.assertIsNone(task.validate_config('Resolve Key', 'f'))
        self.assertTrue(task.validate_config('Built-in Team', '不存在'))
        self.assertTrue(task.validate_config('Auto Resolve', 'yes'))
        self.assertTrue(task.validate_config('Dodge Key', 'z'))

    def test_confirmation_needs_two_matching_frames_then_reuses_axis(self):
        task, _ = self.make_loop_task()
        task._read_roster = Mock(return_value=reading())
        frame = object()
        axis, reason = task._resolve_axis(frame)
        self.assertIsNone(axis)
        self.assertIn('1/2', reason)
        self.assertEqual(CONFIRM_FRAMES, 2)
        axis, reason = task._resolve_axis(frame)
        self.assertIsNotNone(axis)
        self.assertEqual(reason, '')
        self.assertEqual(axis.team, ('灰姑娘', '考狄莱', '馨西亚二世', '库拉蒂'))
        self.assertIs(task._resolve_axis(frame)[0], axis)

    def test_unknown_or_mismatched_lineup_resets_confirmation(self):
        task, _ = self.make_loop_task()
        task._read_roster = Mock(return_value=reading(
            members=(None, '考狄莱', '馨西亚二世', '库拉蒂')))
        axis, reason = task._resolve_axis(object())
        self.assertIsNone(axis)
        self.assertIn('认不出', reason)
        self.assertEqual(task._confirm_frames, 0)

        task, _ = self.make_loop_task('侦探队')
        task._read_roster = Mock(return_value=reading())
        axis, reason = task._resolve_axis(object())
        self.assertIsNone(axis)
        self.assertIn('不是「侦探队」', reason)
        self.assertEqual(task._confirm_frames, 0)

        task, _ = self.make_loop_task()
        task._read_roster = Mock(return_value=reading(problem='轮盘看不清'))
        axis, reason = task._resolve_axis(object())
        self.assertIsNone(axis)
        self.assertIn('轮盘看不清', reason)

        task, _ = self.make_loop_task()
        task.config['Built-in Team'] = '坏编队'
        task._read_roster = Mock(return_value=reading())
        axis, reason = task._resolve_axis(object())
        self.assertIsNone(axis)
        self.assertIn('设置无效', reason)

        task, _ = self.make_loop_task()
        task._read_roster = Mock(return_value=reading(members=('灰姑娘', '考狄莱', '馨西亚二世')))
        axis, reason = task._resolve_axis(object())
        self.assertIsNone(axis)
        self.assertIn('不是「灰姑娘队」', reason)

    def test_confirmed_loop_run_sends_mapped_switch_on_second_frame(self):
        task, rec = self.make_loop_task()
        task._read_roster = Mock(return_value=reading(
            members=('灰姑娘', '考狄莱', '馨西亚二世', '库拉蒂'), active=1))
        with patch.object(auto_module, 'find_combat_hud', return_value=object()):
            task.run()
            self.assertEqual(rec.events, [])
            self.assertIn('正在确认', str(task.info_set.call_args_list[-1]))
            task.run()
        self.assertEqual(rec.events, [('tap', '4', 0.05)])
        self.assertIsNotNone(task._loop_axis)
        self.assertEqual(task._loop_axis.team, ('灰姑娘', '考狄莱', '馨西亚二世', '库拉蒂'))
        task.finish()
        self.assertIsNone(task._loop_axis)
        self.assertEqual(task._confirm_frames, 0)

    def test_prompt_priority_cooldown_and_config_keys(self):
        task, _ = self.make_loop_task()
        frame = object()
        with patch('src.axis.loop.find_resolve_prompt', return_value=object()) as resolve, \
                patch('src.axis.loop.find_dodge_prompt', return_value=None) as dodge:
            self.assertEqual(task._priority_move(frame, 0.0), 'space')
            resolve.assert_called_once()
            self.assertIsNone(task._priority_move(frame, 0.1))
            self.assertIsNone(task._priority_move(frame, PROMPT_COOLDOWN - 0.01))
            self.assertGreaterEqual(dodge.call_count, 1)
        with patch('src.axis.loop.find_resolve_prompt', return_value=None), \
                patch('src.axis.loop.find_dodge_prompt', return_value=object()):
            self.assertEqual(task._priority_move(frame, 1.0), 'shift')
            self.assertIsNone(task._priority_move(frame, 1.1))
        task.config['Resolve Key'] = 'f'
        task._last_resolve_press = -1e9
        task._last_dodge_press = -1e9
        with patch('src.axis.loop.find_resolve_prompt', return_value=object()), \
                patch('src.axis.loop.find_dodge_prompt', return_value=None):
            self.assertEqual(task._priority_move(frame, 5.0), 'f')

    def test_prompt_switches_off_and_profiles_can_only_restrict(self):
        task, _ = self.make_loop_task()
        frame = object()
        with patch('src.axis.loop.find_resolve_prompt', return_value=object()) as resolve, \
                patch('src.axis.loop.find_dodge_prompt', return_value=None):
            task.config['Auto Resolve'] = False
            task.config['Auto Dodge'] = False
            self.assertIsNone(task._priority_move(frame, 0.0))
            resolve.assert_not_called()
            task.config['Auto Dodge'] = True
            # Profiles disabled: dodge switch remains effective.
            with patch('src.axis.loop.find_dodge_prompt', return_value=object()):
                self.assertEqual(task._priority_move(frame, 1.0), 'shift')
            task._last_dodge_press = -1e9
            task._profiles = Mock(enabled=True, filter_frame=Mock(return_value=(False, False)))
            with patch('src.axis.loop.find_dodge_prompt', return_value=object()):
                self.assertIsNone(task._priority_move(frame, 2.0))
            task._profiles.filter_frame.side_effect = RuntimeError('blur')
            with patch('src.axis.loop.find_dodge_prompt', return_value=object()):
                self.assertEqual(task._priority_move(frame, 3.0), 'shift')

    def test_loop_read_view_upgrades_lit_using_skinned_role_icons(self):
        task, _ = self.make_loop_task()
        axis = Axis('脚本', ('灰姑娘',), (), (), 'E, Q')
        frame = np.zeros((720, 1280, 3), np.uint8)
        obs = SimpleNamespace(skill_lit=False, skill_dark=True,
                              ultimate_lit=False, ultimate_dark=True)
        with patch.object(roster, 'skill_icon_lit', side_effect=lambda f, role, key, use_ring=False: key == 'E'):
            view = AxisLoopTask._read_view(task, frame, axis, obs, 1)
        self.assertTrue(view.skill_lit)
        self.assertFalse(view.skill_dark)
        self.assertFalse(view.ultimate_lit)
        self.assertTrue(view.ultimate_dark)
        obs = SimpleNamespace(skill_lit=True, skill_dark=False,
                              ultimate_lit=False, ultimate_dark=True)
        with patch.object(roster, 'skill_icon_lit', return_value=False):
            view = AxisLoopTask._read_view(task, frame, axis, obs, 1)
        self.assertTrue(view.skill_lit)

    def test_default_config_keeps_enabled_off_in_registration(self):
        from src.config import config
        entries = [tuple(item) for item in config.get('trigger_tasks', [])]
        self.assertIn(('src.axis.loop', 'AxisLoopTask'), entries)
        index = entries.index(('src.axis.loop', 'AxisLoopTask'))
        self.assertGreater(index, entries.index(('src.axis.auto', 'AxisAutoTask')))


if __name__ == '__main__':
    unittest.main()
