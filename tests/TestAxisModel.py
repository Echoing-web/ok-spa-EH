"""Axis data: save/naming/validation, import/export text and store safety."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from src.axis import advice, model
from src.axis.model import (
    EMPTY, NAME_LIMIT, TEAM_NAME_LIMIT, TEXT_LIMIT, Axis, AxisError, Step, Store,
)


def sample_axis(name='周本'):
    return Axis(
        name=name,
        team=('甲', EMPTY, '丙'),
        opening=(Step('switch', 1), Step('skill', optional=True, joined=True)),
        loop=(
            Step('switch', 3),
            Step('attack', 0, 2.5),
            Step('hold_skill', 0, 1.0, joined=True),
            Step('dodge', 0, 0, joined=True),
        ),
    )


class TestAxisAdvice(unittest.TestCase):
    def test_reference_suggest_orders_roles_and_understands_aliases(self):
        loop = advice.suggest(('库拉蒂', '厄什栗', '馨西亚', '汀思黎'))
        self.assertEqual([step.slot for step in loop if step.kind == 'switch'], [3, 1, 4, 2])
        self.assertEqual([step.seconds for step in loop if step.kind == 'switch'], [0.0] * 4)
        self.assertTrue(any(step.kind == 'attack' and step.seconds == 4.5 for step in loop))
        self.assertTrue(any(step.kind == 'charge' and step.seconds == 1.2 for step in loop))
        # Unknown names still get the generic starting pattern.
        generic = advice.suggest(('甲',))
        self.assertEqual([step.kind for step in generic], ['switch', 'ultimate', 'skill', 'attack'])
        with self.assertRaises(AxisError) as caught:
            advice.suggest((EMPTY,))
        self.assertIn('还没选队伍', str(caught.exception))

    def test_tips_use_canonical_character_for_aliases(self):
        axis = model.parse('名称: 别名\n队伍: firtho\n[循环]\nfirtho 技能\n')
        tips = advice.tips(axis)
        self.assertTrue(any('法索' in tip and '长按技能' in tip for tip in tips), tips)


class TestAxisModel(unittest.TestCase):
    def test_sample_roundtrip_is_identical(self):
        axis = model.parse(advice.SAMPLE)
        self.assertEqual(model.check(axis), [])
        self.assertEqual(model.parse(model.dump(axis)), axis)

    def test_custom_axis_roundtrip_keeps_every_field(self):
        axis = sample_axis()
        self.assertEqual(model.check(axis), [])
        text = model.dump(axis)
        self.assertEqual(model.parse(text), axis)
        self.assertEqual(model.dump(model.parse(text)), text)

    def test_roundtrip_without_trailing_fields(self):
        axis = Axis('简单', ('甲',), (), (Step('switch', 1), Step('attack', 0, 1.0)))
        self.assertEqual(model.check(axis), [])
        self.assertEqual(model.parse(model.dump(axis)), axis)

    def test_draft_load_allows_incomplete_axis_but_check_explains(self):
        text = '名称: 草稿\n队伍: 甲\n[循环]\n甲 普攻 1秒\n'
        axis = model.parse(text, draft=True)
        self.assertEqual(model.check(axis), [])
        draft = model.parse('名称: 草稿\n队伍: 甲\n[循环]\n3 普攻 1秒\n', draft=True)
        self.assertTrue(any('队伍里没有 3 号位' in p for p in model.check(draft)))
        with self.assertRaises(AxisError):
            model.parse('名称: 草稿\n队伍: 甲\n[循环]\n3 普攻 1秒\n')

    # -------------------------------------------------------------- names
    def test_name_limits_and_controls(self):
        self.assertEqual(model.name_problem(''), '轴名不能为空')
        self.assertEqual(model.name_problem('  '), '轴名不能为空')
        self.assertEqual(model.name_problem(' 名'), '轴名前后不能有空格')
        self.assertEqual(model.name_problem('名 '), '轴名前后不能有空格')
        self.assertEqual(model.name_problem('名' * NAME_LIMIT), '')
        self.assertIn('最多', model.name_problem('名' * (NAME_LIMIT + 1)))
        for bad in ('bad\x00', 'bad\x07', 'bad\x7f', 'bad\u202e'):
            self.assertIn('控制字符', model.name_problem(bad))
        self.assertEqual(model.name_problem(5), '轴名必须是文字')
        self.assertIn('文件名', model.name_problem('...'))

    def test_team_limits_and_controls(self):
        axis = Axis('a', ('甲' * (TEAM_NAME_LIMIT + 1),), (), ())
        self.assertIn(f'最多 {TEAM_NAME_LIMIT}', '；'.join(model.structure_problems(axis)))
        axis = Axis('a', ('',), (), ())
        self.assertIn('不能为空', '；'.join(model.structure_problems(axis)))
        axis = Axis('a', (' 甲',), (), ())
        self.assertIn('前后也不能有空格', '；'.join(model.structure_problems(axis)))
        axis = Axis('a', ('甲\x00',), (), ())
        self.assertIn('控制字符', '；'.join(model.structure_problems(axis)))
        axis = Axis('a', ('甲',) * 5, (), ())
        self.assertIn('最多 4 个人', '；'.join(model.structure_problems(axis)))
        axis = Axis('a', ('甲', '乙', '丙', '丁', EMPTY), (), ())
        self.assertIn('最多 4 个人', '；'.join(model.structure_problems(axis)))

    # --------------------------------------------------------- text input
    def test_text_too_long_and_too_many_lines(self):
        with self.assertRaises(AxisError) as caught:
            model.parse('a' * (TEXT_LIMIT + 1))
        self.assertIn('太长', str(caught.exception))
        with self.assertRaises(AxisError) as caught:
            model.parse('名称: a\n' * model.LINES_LIMIT + '\xff')
        self.assertIn('最多', str(caught.exception))
        long_line = '名称: a\n[循环]\n' + '甲 ' + '普攻 ' * model.LINE_LIMIT + '\n'
        with self.assertRaises(AxisError) as caught:
            model.parse(long_line)
        self.assertIn('太长了', str(caught.exception))

    def test_control_characters_rejected_in_text(self):
        for bad in ('\x00', '\x07', '\x7f', '\u202e'):
            with self.assertRaises(AxisError) as caught:
                model.parse('名称: a\n' + bad + '\n')
            self.assertIn('控制字符', str(caught.exception))
        # line breaks, tabs and BOM are normal formatting, not rejected as characters
        model.parse('\ufeff名称: a\r\n\t队伍: 甲, 乙\n[循环]\n甲 普攻 1秒\n')

    def test_unknown_action_unknown_section_and_unknown_person(self):
        with self.assertRaises(AxisError) as caught:
            model.parse('名称: a\n队伍: 甲\n[循环]\n甲 跳舞\n')
        self.assertIn('不认识的动作「跳舞」', str(caught.exception))
        with self.assertRaises(AxisError) as caught:
            model.parse('名称: a\n队伍: 甲\n[循环]\n甲 普攻 1秒\n[加时]\n甲 普攻\n')
        self.assertIn('不认识的段落「加时」', str(caught.exception))
        with self.assertRaises(AxisError) as caught:
            model.parse('名称: a\n队伍: 甲\n[循环]\n乙 普攻 1秒\n')
        self.assertIn('队伍里没有「乙」', str(caught.exception))

    def test_unknown_step_kind_is_not_silently_accepted(self):
        axis = Axis('a', ('甲',), (), (Step('switch', 1), Step('dance')))
        problems = model.structure_problems(axis)
        self.assertTrue(any('不认识的动作「dance」' in p for p in problems))
        self.assertTrue(any('不认识的动作「dance」' in p for p in model.check(axis)))
        with self.assertRaises(AxisError):
            model.parse(model.dump(axis), draft=True)

    def test_team_and_step_slot_mismatch(self):
        axis = Axis('a', ('甲',), (), (Step('switch', 2), Step('attack', 0, 1.0)))
        problems = model.check(axis)
        self.assertTrue(any('队伍里没有 2 号位' in p for p in problems), problems)
        axis = Axis('a', ('甲', EMPTY), (), (Step('switch', 2), Step('attack', 0, 1.0)))
        self.assertTrue(any('队伍里没有 2 号位' in p for p in model.check(axis)))

    def test_team_and_loop_requirements(self):
        self.assertIn('还没选队伍', model.check(Axis('a', (), (), (Step('switch', 1), Step('attack', 0, 1.0)))))
        self.assertIn('循环里还没有步骤', model.check(Axis('a', ('甲',), (), ())))
        self.assertIn('队伍里有重复的角色', model.check(Axis('a', ('甲', '甲'), (), (Step('switch', 1), Step('attack', 0, 1.0)))))
        axis = Axis('a', ('甲',), (), (Step('attack', 0, 1.0),))
        self.assertTrue(any('第一步要先选谁上场' in p for p in model.check(axis)))
        axis = Axis('a', ('甲',), (), (Step('switch', 1), Step('skill', optional=True)))
        self.assertTrue(any('至少要有一步' in p for p in model.check(axis)))

    def test_click_attack_is_a_zero_duration_single_tap_action(self):
        axis = Axis('a', ('甲',), (), (Step('switch', 1), Step('click_attack')))
        self.assertEqual(model.check(axis), [])
        self.assertEqual(model.describe(Step('click_attack')), '点按普攻')
        self.assertIn('点按一下左键', model.how(Step('click_attack')))
        text = model.dump(axis)
        parsed = model.parse(text)
        self.assertEqual(parsed.loop, axis.loop)
        self.assertEqual(model.parse('队伍: 甲\n[循环]\n甲 点按普攻').loop,
                         (Step('switch', 1), Step('click_attack')))
        # The old alias now names the one-tap action, while 普攻 stays a hold.
        self.assertEqual(model.KINDS['attack'].name, '普攻')
        self.assertNotIn('点按普攻', model.KINDS['attack'].aliases)
        problems = model.check(Axis('a', ('甲',), (), (Step('switch', 1), Step('click_attack', 0, 1.0))))
        self.assertTrue(any('不能设置持续时间' in p for p in problems), problems)

    def test_seconds_limits_are_validated(self):
        axis = Axis('a', ('甲',), (), (Step('attack', 0, 0.0), Step('wait', 0, 31.0)))
        problems = model.check(axis)
        self.assertTrue(any('时间要在 0 到 90' in p for p in problems), problems)
        self.assertTrue(any('时间要在 0 到 30' in p for p in problems), problems)
        bad = Axis('a', ('甲',), (), (Step('attack', 0, float('nan')),))
        self.assertTrue(any('时间不对' in p for p in model.structure_problems(bad)))
        bad = Axis('a', ('甲',), (), (Step('switch', 1, 1.0),))
        self.assertTrue(any('切人不能带时间' in p for p in model.structure_problems(bad)))


class TestAxisStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / 'axes')

    def test_empty_store(self):
        self.assertEqual(self.store.names(), [])
        self.assertEqual(self.store.using(), '')
        with self.assertRaises(FileNotFoundError):
            self.store.load('不存在')

    def test_save_load_use_delete(self):
        axis = sample_axis('周本')
        saved = self.store.save(axis)
        self.assertEqual(saved, '周本')
        self.assertEqual(self.store.names(), ['周本'])
        self.assertEqual(self.store.load('周本'), axis)
        self.assertEqual(self.store.using(), '周本')
        second = sample_axis('深渊')
        self.store.save(second)
        self.store.use('深渊')
        self.assertEqual(self.store.using(), '深渊')
        self.assertEqual(self.store.names(), sorted(['周本', '深渊']))
        self.store.delete('周本')
        self.assertEqual(self.store.names(), ['深渊'])
        with self.assertRaises(AxisError):
            self.store.use('周本')

    def test_invalid_save_does_not_damage_existing_axis(self):
        self.store.save(sample_axis('周本'))
        path = Path(self.tmp.name) / 'axes' / '周本.axis'
        before = path.read_text('utf-8')
        bad = Axis('周本', ('甲',), (), (Step('switch', 1), Step('dance')))
        with self.assertRaises(AxisError):
            self.store.save(bad)
        self.assertEqual(path.read_text('utf-8'), before)
        self.assertEqual(self.store.load('周本'), sample_axis('周本'))
        self.assertEqual([p.name for p in path.parent.iterdir()], ['周本.axis'])

    def test_same_name_gets_a_free_name_and_keeps_original(self):
        self.store.save(sample_axis('周本'))
        self.assertEqual(self.store.free('周本'), '周本 2')
        self.store.save(sample_axis('周本 2'))
        self.assertEqual(self.store.free('周本'), '周本 3')
        self.assertEqual(self.store.free('新轴'), '新轴')
        self.assertEqual(self.store.free('周本 2'), '周本 2 2')
        self.assertEqual(self.store.load('周本'), sample_axis('周本'))

    def test_same_name_is_case_insensitive_and_trimmed(self):
        self.store.save(sample_axis('Boss'))
        self.assertEqual(self.store.free('boss'), 'boss 2')
        self.assertEqual(self.store.free('  Boss  '), 'Boss 2')
        with self.assertRaises(AxisError):
            self.store.free('   ')

    def test_free_name_respects_limits(self):
        long_name = '名' * NAME_LIMIT
        self.store.save(sample_axis(long_name))
        free = self.store.free(long_name)
        self.assertNotEqual(free, long_name)
        self.assertLessEqual(len(free), NAME_LIMIT)
        self.assertEqual(free, long_name[:NAME_LIMIT - 2] + ' 2')
        self.assertEqual(model.name_problem(free), '')
        self.assertEqual(self.store.free('名' * (NAME_LIMIT + 5)), free)
        with self.assertRaises(AxisError):
            self.store.free('bad\x00')

    def test_corrupt_file_is_reported_and_other_axes_survive(self):
        self.store.save(sample_axis('好的'))
        folder = Path(self.tmp.name) / 'axes'
        (folder / '坏的.axis').write_text('名称: 坏的\n[循环]\n乱写\n', 'utf-8')
        self.assertEqual(set(self.store.names()), {'好的', '坏的'})
        with self.assertRaises(AxisError):
            self.store.load('坏的')
        self.assertEqual(self.store.load('好的'), sample_axis('好的'))

    def test_draft_load_of_incomplete_saved_axis(self):
        folder = Path(self.tmp.name) / 'axes'
        folder.mkdir(parents=True)
        (folder / '草稿.axis').write_text('名称: 草稿\n队伍: 甲\n', 'utf-8')
        draft = self.store.load('草稿', draft=True)
        self.assertEqual(draft.name, '草稿')
        self.assertTrue(model.check(draft))
        with self.assertRaises(AxisError):
            self.store.load('草稿')


if __name__ == '__main__':
    unittest.main()
