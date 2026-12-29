"""Offline tests for the axis DSL, script axes, classic mode and input yield."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.axis import auto as auto_module
from src.axis.dsl import (
    MAX_DEPTH, MAX_SCRIPT, Program, ScriptError, compile_script, switch_slots,
    validate_script,
)
from src.axis.model import Axis, AxisError, Step, check, dump, parse, structure_problems
from src.axis.play import Play, Seen
from src.axis.program import FrameView, ProgramPlay
from src.axis.auto import AxisAutoTask, YIELD_MSG, AxisDrive
from src.input_guard import GuardDecision

def script_axis(script='E, Q', team=('甲',), opening_script=''):
    return Axis('测试脚本', team, (), (), script, opening_script)


class TestAxisDslParser(unittest.TestCase):
    def test_supported_commands_compile_to_expected_nodes(self):
        program = compile_script(
            'E, E(0.5), Q, holdE(1.5), attack(2), wait(0.5), switch(3), '
            'keydown(W), wait(0.2), keyup(W), mousedown, mouseup, '
            'l_click, l_click(0.3), r_click, l_hold(1.5), r_hold(1), '
            'jump, walk(W, 0.5), arc'
        )
        kinds = [node[0] for node in program.nodes]
        self.assertEqual(kinds[:7], ['skill', 'skill', 'skill', 'hold_skill', 'attack', 'wait', 'switch'])
        self.assertEqual(program.nodes[0], ('skill', 'E', 0.0))
        self.assertEqual(program.nodes[1], ('skill', 'E', 0.5))
        self.assertEqual(program.nodes[3], ('hold_skill', 1.5))
        self.assertEqual(program.nodes[4], ('attack', 2.0))
        self.assertEqual(program.nodes[6], ('switch', 3))
        self.assertIn(('keydown', 'W'), program.nodes)
        self.assertIn(('keyup', 'W'), program.nodes)
        self.assertIn(('click', 'left', 0.01), program.nodes)
        self.assertIn(('hold_mouse', 'right', 1.0), program.nodes)
        self.assertIn(('walk', 'w', 0.5), program.nodes)
        self.assertIn(('jump',), program.nodes)
        self.assertIn(('arc',), program.nodes)

    def test_conditions_and_loops_compile_with_nested_branches(self):
        program = compile_script(
            'if_(full, Q), if_(empty, switch(2)), if_(slot(30, lance), E), '
            'if_(spend(2, 10, charge), switch(3), E), until(empty, attack), '
            'if_(spend(2), E)'
        )
        self.assertEqual(program.nodes[0], ('if', ('full',), (('skill', 'Q', 0.0),)))
        self.assertEqual(program.nodes[1], ('if', ('empty',), (('switch', 2),)))
        self.assertEqual(program.nodes[2], ('if', ('slot', 30.0, 'lance'), (('skill', 'E', 0.0),)))
        self.assertEqual(program.nodes[3][1], ('spend', 2.0, 10.0, 'charge'))
        self.assertEqual(program.nodes[4][0], 'until')
        self.assertEqual(program.nodes[4][1], ('empty',))
        self.assertEqual(program.nodes[4][2], ('attack', 1.5))
        self.assertEqual(program.nodes[5][1], ('spend', 2.0, 15.0, None))

    def test_switch_slots_walks_nested_branches(self):
        program = compile_script(
            'if_(full, switch(2), if_(empty, switch(4))), switch(1)'
        )
        self.assertEqual(list(switch_slots(program.nodes)), [2, 4, 1])

    def test_dangerous_or_unknown_python_is_rejected(self):
        for text, fragment in [
            ('import os', '只允许指令表达式'),
            ('x = E', '只允许指令表达式'),
            ('def f(): pass', '只允许指令表达式'),
            ('__import__("os")', '未知指令'),
            ('eval("1")', '未知指令'),
            ('dance', '未知指令'),
            ('E(1, 2)', '最多接受一个'),
            ('attack(999)', '秒数应在'),
            ('wait', '需要一个秒数参数'),
            ('switch(5)', '1 到 4'),
            ('switch(1.5)', '1 到 4'),
            ('if_(slot(0), E)', '1 到 100'),
            ('if_(slot(101), E)', '1 到 100'),
            ('if_(slot(30, mana), E)', '资源槽名'),
            ('if_(spend(0), E)', '窗口必须大于 0'),
            ('if_(full, )', '语法错误'),
            ('if_(full)', '至少需要一个目标指令'),
            ('until(empty, switch(1))', 'until 里只能放'),
            ('until(empty, E, Q)', '只接受一个重复指令'),
            ('walk(Q, 1)', '方向只能是'),
            ('walk(W)', '需要方向和秒数'),
            ('keydown(Z)', '不支持的按键'),
            ('keydown(W)', '没有对应的 keyup'),
            ('keyup(W)', '没有对应的 keydown'),
            ('mousedown', '没有对应的 mouseup'),
            ('mouseup', '没有对应的 mousedown'),
            ('full', '只能作为条件'),
            ('E; import os', '只允许指令表达式'),
        ]:
            with self.subTest(text=text):
                self.assertNotIn(validate_script(text), (None, ''))
                with self.assertRaises(ScriptError):
                    compile_script(text)

    def test_length_and_nesting_limits(self):
        self.assertIn('不能超过', validate_script('E, ' * (MAX_SCRIPT // 2 + 5)))
        nested = 'E'
        for _ in range(MAX_DEPTH + 1):
            nested = f'if_(full, {nested})'
        self.assertIn('嵌套过深', validate_script(nested))
        self.assertIn('指令过多', validate_script('E, ' * 140))
        self.assertEqual(compile_script('').nodes, ())
        with self.assertRaises(ScriptError):
            compile_script(123)

    def test_key_and_mouse_holds_must_be_paired_in_one_branch(self):
        self.assertIsNone(validate_script('keydown(W), wait(0.5), keyup(W)'))
        self.assertIsNone(validate_script('mousedown, wait(0.2), mouseup'))
        self.assertIn('没有对应的 keyup', validate_script('if_(full, keydown(W)), keyup(W)'))
        self.assertIn('已经按住了', validate_script('keydown(W), keydown(W), keyup(W), keyup(W)'))


class TestAxisScriptModel(unittest.TestCase):
    def test_script_roundtrip_keeps_text_and_both_sections(self):
        axis = Axis(
            '脚本轴', ('甲', '乙'), (), (),
            'switch(2), E, if_(full, Q), attack(1)',
            'switch(1), wait(0.5)',
        )
        self.assertTrue(axis.is_script)
        self.assertEqual(structure_problems(axis), [])
        self.assertEqual(check(axis), [])
        text = dump(axis)
        parsed = parse(text)
        self.assertEqual(parsed, axis)
        self.assertEqual(dump(parsed), text)
        self.assertIn('[启动脚本]', text)
        self.assertIn('[脚本]', text)

    def test_parse_script_with_comments_and_aliases(self):
        axis = parse(
            '名称: 注释\n队伍: 甲, 乙\n[开场脚本]\n# comment\nwait(0.2)\n'
            '[出招表]\nE, Q # inline\nswitch(2)\n'
        )
        self.assertTrue(axis.is_script)
        self.assertEqual(axis.opening_script, 'wait(0.2)')
        self.assertEqual(axis.script, 'E, Q\nswitch(2)')
        self.assertEqual(check(axis), [])

    def test_script_must_not_mix_with_legacy_steps(self):
        axis = Axis('混写', ('甲',), (Step('switch', 1),), (), 'E')
        self.assertTrue(any('不能写在同一套轴里' in p for p in structure_problems(axis)))
        with self.assertRaises(AxisError):
            parse('名称: 混写\n队伍: 甲\n[脚本]\nE\n[循环]\n甲 普攻 1秒\n')

    def test_script_problems_report_slots_and_empty_loop(self):
        axis = Axis('槽位', ('甲', '乙'), (), (), 'switch(3), E')
        self.assertTrue(any('队伍里没有 3 号位' in p for p in check(axis)))
        opening_only = Axis('缺循环', ('甲',), (), (), '', 'E')
        self.assertTrue(any('循环步骤' in p for p in check(opening_only)))
        bad = Axis('坏脚本', ('甲',), (), (), 'E; import os')
        self.assertTrue(any('只允许指令表达式' in p for p in structure_problems(bad)))
        too_long = Axis('太长', ('甲',), (), (), 'E' * 1300)
        self.assertTrue(any('不能超过' in p for p in structure_problems(too_long)))

    def test_legacy_axis_parse_and_dump_stay_compatible(self):
        axis = Axis('旧轴', ('甲',), (Step('switch', 1),),
                    (Step('switch', 1), Step('skill'), Step('attack', 0, 2.0)))
        self.assertFalse(axis.is_script)
        self.assertEqual(parse(dump(axis)), axis)
        self.assertEqual(check(axis), [])


class TestProgramPlay(unittest.TestCase):
    def test_opening_runs_once_then_loop_repeats(self):
        axis = script_axis('E, Q', opening_script='wait(0.2), Q')
        play = ProgramPlay(axis)
        view = FrameView(slot=1, skill_lit=True, ultimate_lit=True)
        self.assertEqual(play.next(view, 0.0), 'idle')
        self.assertEqual(play.next(view, 0.2), 'q')
        self.assertEqual(play.next(view, 0.5), 'e')
        self.assertEqual(play.next(view, 0.6), 'q')
        self.assertEqual(play.next(view, 0.7), 'e')

    def test_condition_branches_skip_when_false_and_run_when_true(self):
        play = ProgramPlay(program=compile_script('if_(full, Q), E'))
        self.assertEqual(play.next(FrameView(skill_lit=True, ultimate_lit=True,
                                             reactor=None), 0.0), 'e')
        play = ProgramPlay(program=compile_script('if_(full, Q), E'))
        self.assertEqual(play.next(FrameView(skill_lit=True, ultimate_lit=True,
                                             reactor='full'), 0.0), 'q')

    def test_slot_condition_requires_known_resource_and_uses_named_bar(self):
        view_low = FrameView(skill_lit=True, resources=(('ammo', 10), ('charge', 20)))
        play = ProgramPlay(program=compile_script('if_(slot(30, charge), E), Q'))
        self.assertEqual(play.next(view_low, 0.0), 'e')
        view_high = FrameView(skill_lit=True, ultimate_lit=True,
                              resources=(('ammo', 10), ('charge', 60)))
        play = ProgramPlay(program=compile_script('if_(slot(30, charge), E), Q'))
        self.assertEqual(play.next(view_high, 0.0), 'q')
        view_unknown = FrameView(skill_lit=True, ultimate_lit=True,
                                 resources=(('ammo', 10), ('charge', None)))
        play = ProgramPlay(program=compile_script('if_(slot(30, charge), E), Q'))
        self.assertEqual(play.next(view_unknown, 0.0), 'q')

    def test_spend_waits_inside_window_and_skips_after_timeout(self):
        program = compile_script('if_(spend(2, 10, charge), switch(2)), E')
        play = ProgramPlay(program=program)
        axis = script_axis('E', team=('甲', '乙'))
        self.assertEqual(play.next(FrameView(slot=1, skill_lit=True,
                                             resources=(('charge', 80),)), 0.0), 'idle')
        self.assertEqual(play.next(FrameView(slot=1, skill_lit=True,
                                             resources=(('charge', 85),)), 1.0), 'idle')
        # Drop by >= 10 from the recent peak within the 2s window: branch runs.
        self.assertEqual(play.next(FrameView(slot=1, skill_lit=True,
                                             resources=(('charge', 70),)), 1.5), '2')

        play2 = ProgramPlay(program=program)
        self.assertEqual(play2.next(FrameView(slot=1, skill_lit=True,
                                              resources=(('charge', 80),)), 0.0), 'idle')
        self.assertEqual(play2.next(FrameView(slot=1, skill_lit=True,
                                              resources=(('charge', 80),)), 1.0), 'idle')
        self.assertEqual(play2.next(FrameView(slot=1, skill_lit=True,
                                              resources=(('charge', 80),)), 2.1), 'e')

    def test_until_is_bounded_and_stops_when_condition_holds(self):
        with patch('src.axis.program.UNTIL_TRIES', 3):
            play = ProgramPlay(program=compile_script('until(full, E), Q'))
            view = FrameView(skill_lit=True, ultimate_lit=True, reactor='partial')
            t = 0.0
            moves = []
            for _ in range(20):
                moves.append(play.next(view, t))
                t += 0.4
            self.assertIn('e', moves)
            self.assertIn('q', moves)
            self.assertTrue(any('until' in note for note in play.notes))

        play2 = ProgramPlay(program=compile_script('until(full, E), Q'))
        view = FrameView(skill_lit=True, ultimate_lit=True, reactor='partial')
        self.assertEqual(play2.next(view, 0.0), 'e')
        full = FrameView(skill_lit=True, ultimate_lit=True, reactor='full')
        self.assertEqual(play2.next(full, 0.1), 'q')

    def test_unlit_skill_waits_limited_time_then_notes_and_continues(self):
        play = ProgramPlay(program=compile_script('E, Q'))
        view = FrameView(skill_lit=False, skill_dark=True, ultimate_lit=True)
        self.assertEqual(play.next(view, 0.0), 'idle')
        self.assertEqual(play.next(view, 2.9), 'idle')
        self.assertEqual(play.next(view, 3.0), 'q')
        self.assertTrue(any('E 一直没亮' in note for note in play.notes))

    def test_switch_taps_slot_and_gives_up_with_note(self):
        play = ProgramPlay(program=compile_script('switch(2), E'))
        view = FrameView(slot=1, skill_lit=True)
        self.assertEqual(play.next(view, 0.0), '2')
        self.assertEqual(play.next(view, 0.1), 'idle')
        # Minimum spacing before any further switch action is enforced; wait
        # for the switch timeout and follow through with the next command.
        self.assertEqual(play.next(view, 4.1), 'e')
        self.assertTrue(any('没能切到 2 号位' in note for note in play.notes))

    def test_switch_completes_when_slot_matches(self):
        play = ProgramPlay(program=compile_script('switch(2), E'))
        self.assertEqual(play.next(FrameView(slot=1, skill_lit=True), 0.0), '2')
        self.assertEqual(play.next(FrameView(slot=2, skill_lit=True), 0.2), 'e')

    def test_movement_and_raw_holds_map_to_expected_moves(self):
        play = ProgramPlay(program=compile_script('keydown(W), wait(0.2), keyup(W), jump, arc'))
        view = FrameView(skill_lit=True)
        self.assertEqual(play.next(view, 0.0), 'down:key:w')
        self.assertEqual(play.next(view, 0.1), 'keep')
        self.assertEqual(play.next(view, 0.31), 'up:key:w')
        self.assertEqual(play.next(view, 0.41), 'space')
        self.assertEqual(play.next(view, 0.51), 'e')

        play = ProgramPlay(program=compile_script('walk(D, 0.4), l_click, r_hold(0.3)'))
        self.assertEqual(play.next(view, 0.0), 'hold:key:d')
        self.assertEqual(play.next(view, 0.4), 'click:left')
        self.assertEqual(play.next(view, 0.5), 'hold:mouse:right')
        # The script loop wraps around after the final command completes.
        self.assertEqual(play.next(view, 0.81), 'hold:key:d')

        play = ProgramPlay(program=compile_script('mousedown, wait(0.2), mouseup'))
        self.assertEqual(play.next(view, 0.0), 'down:mouse:left')
        self.assertEqual(play.next(view, 0.1), 'keep')
        self.assertEqual(play.next(view, 0.31), 'up:mouse:left')

    def test_classic_mode_turns_attack_into_left_clicks(self):
        play = ProgramPlay(program=compile_script('attack(0.5)'), classic=True)
        self.assertEqual(play.next(FrameView(), 0.0), 'click:left')
        normal = ProgramPlay(program=compile_script('attack(0.5)'))
        self.assertEqual(normal.next(FrameView(), 0.0), 'attack')

    def test_legacy_play_classic_mode_turns_attack_into_left_clicks(self):
        axis = Axis('经典', ('甲',), (), (Step('switch', 1), Step('attack', 0, 2.0)))
        play = Play(axis, classic=True)
        self.assertEqual(play.next(Seen(slot=1), 0.0), 'click:left')
        normal = Play(axis)
        self.assertEqual(normal.next(Seen(slot=1), 0.0), 'attack')

    def test_view_resource_lookup_returns_none_when_missing(self):
        view = FrameView(resources=(('ammo', 66), ('charge', 50)))
        self.assertEqual(view.resource(), 66)
        self.assertEqual(view.resource('charge'), 50)
        self.assertIsNone(view.resource('lance'))
        self.assertIsNone(FrameView().resource())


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


class FakeExecutor:
    def __init__(self):
        self.interaction = None
        self.paused = False
        self.exit_event = __import__('threading').Event()
        self.trigger_tasks = []
        self.remove_onetime_task = Mock()
        self._wake_executor = Mock()


def observation(**overrides):
    base = dict(
        problem='', readable=True, active=1, warning='', fight_icon=False,
        skill_lit=True, skill_dark=False, ultimate_lit=True, ultimate_dark=False,
        charged=True,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def make_task(axis, observation_value=None, view=None):
    task = AxisAutoTask(Mock(), None)
    ex = FakeExecutor()
    task._executor = ex
    task._enabled = True
    task._is_foreground = Mock(side_effect=lambda: not ex.paused)
    task._user_controls_probe = Mock(return_value=())
    task._now = Mock(return_value=0.0)
    task._read_frame = Mock(return_value=object())
    task._read_keys = Mock(return_value=frozenset())
    task._obs = observation(**(observation_value or {}))
    task._observe = Mock(return_value=task._obs)
    task._view = view or FrameView(slot=1, skill_lit=True, ultimate_lit=True,
                                   reactor='full', resources=(('charge', 80),))
    task._read_view = Mock(return_value=task._view)
    task._read_team = Mock(return_value=('甲',))
    rec = Recorder()
    for name in ('send_key', 'send_key_down', 'send_key_up', 'mouse_down', 'mouse_up'):
        setattr(task, name, Mock(side_effect=getattr(rec, name)))
    task.info_set = Mock()
    task.log_info = Mock()
    task.log_warning = Mock()
    task.log_debug = Mock()
    return task, rec


class TestAxisAutoScriptAndYield(unittest.TestCase):
    def _run(self, task, axis, *, hud=True):
        with patch.object(auto_module, 'active', return_value=(axis, '')), \
                patch.object(auto_module, 'find_combat_hud', return_value=object() if hud else None):
            task.run()

    def test_script_axis_drives_program_moves_and_releases(self):
        axis = script_axis('E, Q, attack(0.5)')
        task, rec = make_task(axis)
        self._run(task, axis)
        task._now.return_value = 0.1
        self._run(task, axis)
        task._now.return_value = 0.2
        self._run(task, axis)
        self.assertEqual(rec.events, [('tap', 'e', 0.05), ('tap', 'q', 0.05),
                                      ('down', 'mouse', 'left')])
        task.finish()
        self.assertEqual(rec.events[-1], ('up', 'mouse', 'left'))

    def test_classic_combat_detection_clicks_left_instead_of_holding(self):
        axis = script_axis('attack(0.5)')
        task, rec = make_task(axis, observation_value={'fight_icon': True, 'skill_lit': False})
        self._run(task, axis, hud=False)
        self.assertEqual(rec.events, [('down', 'mouse', 'left'), ('up', 'mouse', 'left')])
        self.assertIn('经典模式', str(task.info_set.call_args_list[-1]))

    def test_dark_skill_in_classic_mode_is_not_pressed(self):
        axis = script_axis('E, Q')
        task, rec = make_task(
            axis,
            observation_value={'fight_icon': True, 'skill_lit': False, 'ultimate_lit': True},
            view=FrameView(slot=1, skill_lit=False, skill_dark=True, ultimate_lit=True),
        )
        self._run(task, axis, hud=False)
        self.assertEqual(rec.events, [])

    def test_user_busy_yields_pushes_guard_and_resumes_without_reading_frames(self):
        axis = script_axis('attack(1)')
        task, rec = make_task(axis)
        task._read_keys.return_value = frozenset({'q'})
        task._now.return_value = 0.0
        self._run(task, axis)
        self.assertEqual(rec.events, [])
        self.assertEqual(task._yield_until, 1.0)
        self.assertIn('玩家', str(task.info_set.call_args_list[-1]))

        # During the yield window no frame is read and no key is sent.
        task._now.return_value = 0.4
        task._read_frame.reset_mock()
        self._run(task, axis)
        task._read_frame.assert_not_called()
        self.assertEqual(rec.events, [])
        self.assertIn(YIELD_MSG, str(task.info_set.call_args_list[-1]))

        # After the yield window the task reads the frame and takes over again.
        task._read_keys.return_value = frozenset()
        task._now.return_value = 1.1
        self._run(task, axis)
        self.assertEqual(rec.events, [('down', 'mouse', 'left')])
        task.finish()

    def test_unknown_move_fails_closed_and_releases(self):
        driver = AxisDrive(Mock())
        driver._guard = Mock(return_value=GuardDecision.allow())
        result = driver.execute('hold:key:w')
        self.assertTrue(result.ok)
        result = driver.execute('mystery')
        self.assertFalse(result.ok)
        self.assertEqual(result.code, 'unknown_move')
        self.assertEqual(driver.held, frozenset())

    def test_drive_parses_mouse_clicks_and_raw_keys(self):
        task = Mock()
        task._allow_input = Mock(return_value=GuardDecision.allow())
        task._press_control = Mock(return_value=True)
        task._release_control = Mock(return_value=True)
        task._send_key = Mock(return_value=True)
        driver = AxisDrive(task)
        self.assertTrue(driver.execute('click:left').ok)
        self.assertEqual(task._press_control.call_args.args, ('mouse', 'left'))
        self.assertEqual(task._release_control.call_args.args, ('mouse', 'left'))
        self.assertTrue(driver.execute('down:key:w').ok)
        self.assertEqual(driver.held, frozenset({('key', 'w')}))
        self.assertIn('w', driver.owned_probe_keys())
        self.assertTrue(driver.execute('up:key:w').ok)
        self.assertEqual(driver.held, frozenset())
        self.assertTrue(driver.execute('hold:mouse:right').ok)
        self.assertIn('rmb', driver.owned_probe_keys())
        self.assertTrue(driver.execute('keep').ok)
        self.assertEqual(driver.held, frozenset({('mouse', 'right')}))


if __name__ == '__main__':
    unittest.main()
