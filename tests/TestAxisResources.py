"""Offline tests for resource-bar, roster portrait and skill-icon readers."""
from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

from src.axis import overlay, resources, roster, team_wheel
from src.axis.profiles import crop_portrait

IMAGES = Path(__file__).resolve().parent / 'images'


def load_image(name):
    return cv2.imdecode(np.fromfile(str(IMAGES / name), dtype=np.uint8), cv2.IMREAD_COLOR)


def reactor_frame(gold_fraction, *, flat=False, size=(720, 1280)):
    ys, xs = resources._RY, resources._RX
    count = len(ys)
    grad = (np.arange(count) % 100).astype(np.uint8)
    hsv = np.zeros((count, 3), np.uint8)
    split = int(count * gold_fraction)
    hsv[:, 0] = 25
    hsv[:split, 1] = 200
    hsv[split:, 1] = 20
    hsv[:, 2] = 160 if flat else 120 + grad % 80
    image = np.zeros((720, 1280, 3), np.uint8)
    image[ys, xs] = cv2.cvtColor(hsv.reshape(1, count, 3), cv2.COLOR_HSV2BGR)[0]
    if size != (720, 1280):
        image = cv2.resize(image, size, interpolation=cv2.INTER_LINEAR)
    return image


class TestAxisResources(unittest.TestCase):
    def test_role_alias_mapping_and_unknown_roles(self):
        self.assertEqual(resources.role_id('灰姑娘'), '1501')
        self.assertEqual(resources.role_id('厄什栗'), '1501')
        self.assertEqual(resources.role_id('侦探'), '1001')
        self.assertEqual(resources.role_id('雾宁'), '1001')
        self.assertEqual(resources.role_id('汀思黎'), '1509')
        self.assertEqual(resources.role_id('库拉蒂'), '1502')
        self.assertIsNone(resources.role_id('查无此人'))
        self.assertIsNone(resources.role_id(None))
        self.assertEqual(resources.role_id('海基'), '1002')
        self.assertEqual(resources.slot_names('海基'), ())
        self.assertEqual(resources.slot_names('灰姑娘'), ('gauge',))
        self.assertEqual(resources.slot_names('侦探'), ('ammo', 'charge'))
        self.assertEqual(resources.slot_names('汀思黎'), ('lance',))
        self.assertEqual(resources.slot_names('未知'), ())

    def test_reactor_level_detects_full_partial_empty_and_unknown(self):
        self.assertEqual(resources.reactor_from_small(reactor_frame(1.0)), 'full')
        self.assertEqual(resources.reactor_from_small(reactor_frame(0.5)), 'partial')
        self.assertEqual(resources.reactor_from_small(reactor_frame(0.0)), 'empty')
        # A flat disc is treated as covered/unreadable rather than empty.
        self.assertIsNone(resources.reactor_from_small(reactor_frame(1.0, flat=True)))
        self.assertIsNone(resources.reactor_from_small(np.zeros((720, 1280, 3), np.uint8)))
        self.assertIsNone(resources.reactor_from_small(np.zeros((10, 10, 3), np.uint8)))

    def test_reactor_level_normalizes_supported_16x9_frames(self):
        image_720 = reactor_frame(1.0)
        self.assertEqual(resources.reactor_level(image_720), 'full')
        image_1080 = cv2.resize(image_720, (1920, 1080), interpolation=cv2.INTER_LINEAR)
        self.assertEqual(resources.reactor_level(image_1080), 'full')
        # 16:10 is rejected by the normalized 16:9 frame contract.
        self.assertIsNone(resources.reactor_level(np.zeros((800, 1280, 3), np.uint8)))
        self.assertIsNone(resources.reactor_level(None))

    def test_prepare_normalizes_to_1280x720_and_rejects_garbage(self):
        small = resources.prepare(cv2.resize(reactor_frame(1.0), (1920, 1080)))
        self.assertIsNotNone(small)
        self.assertEqual(small.shape, (720, 1280, 3))
        self.assertIsNone(resources.prepare(np.zeros((720, 1280, 3), np.uint8)[:-10]))
        self.assertIsNone(resources.prepare('not a frame'))

    def test_read_small_is_conservative_for_missing_bars_and_roles(self):
        small = resources.prepare(load_image('combat_16x9_compact_legend.png'))
        reactor, bars = resources.read_small(small, '侦探')
        self.assertEqual(reactor, 'full')
        self.assertEqual([name for name, _ in bars], ['ammo', 'charge'])
        charge = dict(bars)['charge']
        self.assertIsNotNone(charge)
        self.assertTrue(0 <= charge <= 100)
        # Unreadable bars stay None and are never coerced to zero.
        reactor, bars = resources.read_small(small, '未知角色')
        self.assertEqual(reactor, 'full')
        self.assertEqual(bars, ())
        self.assertIsNone(resources.read_small(None, '侦探')[0])
        self.assertEqual(resources.read_small(None, '侦探')[1], ())
        self.assertIsNone(resources.slot_meter(small, '侦探', 'gauge'))
        self.assertIsNone(resources.slot_meter(small, '未知角色'))

    def test_slot_meter_reads_real_fixture_without_inventing_values(self):
        image = load_image('combat_16x9_compact_legend.png')
        value = resources.slot_meter(image, '侦探', 'charge')
        self.assertIsNotNone(value)
        self.assertTrue(0 <= value <= 100)
        ammo = resources.slot_meter(
            load_image('combat_16x9_dodge_a.png'), '侦探', 'ammo')
        self.assertIsNotNone(ammo)
        self.assertTrue(0 <= ammo <= 100)
        self.assertIsNone(resources.slot_meter(image, '侦探', 'lance'))


class TestAxisRoster(unittest.TestCase):
    def test_aliases_canonicalize_to_display_names(self):
        self.assertEqual(roster.canonical('厄什栗'), '灰姑娘')
        self.assertEqual(roster.canonical('gratia'), '库拉蒂')
        self.assertEqual(roster.canonical('cynthia'), '馨西亚二世')
        self.assertEqual(roster.canonical('汀思梨'), '汀思黎')
        self.assertEqual(roster.canonical('侦探'), '侦探')
        self.assertEqual(roster.canonical(' 路人 '), '路人')
        self.assertEqual(roster.role_id('灰姑娘'), '1501')
        self.assertIsNone(roster.role_id('路人'))
        self.assertEqual(roster.skin_title('101501001'), '魔法一夜')
        self.assertIsNone(roster.skin_title('bad-skin'))

    def test_builtin_rule_keys_include_all_roles_and_skins(self):
        titles = roster.BUILTINS
        self.assertEqual(len(roster.ROLES), 21)
        self.assertIn('灰姑娘', titles)
        self.assertEqual(titles['灰姑娘'], '灰姑娘 · 全部皮肤')
        self.assertIn('灰姑娘 · 魔法一夜', titles)
        self.assertIn('侦探', titles)
        self.assertEqual(titles['侦探'], '侦探 · 全部皮肤')
        self.assertEqual(sum(1 for name in titles if ' · ' in name and not name.endswith('全部皮肤')), 23)
        self.assertEqual(titles['海基'], '海基 · 全部皮肤')
        self.assertIn('海基 · 侦探', titles)
        self.assertEqual(roster.canonical('海基'), '海基')

    def test_portrait_matching_on_fixtures_and_uncertain_input(self):
        compact = load_image('combat_16x9_compact_legend.png')
        self.assertEqual(
            roster.read_portraits(compact),
            (('1502', '101502000'), ('1505', '101505000'),
             ('1509', '101509000'), ('1501', '101501000')),
        )
        self.assertEqual(
            roster.read_enhanced_team(compact).members,
            ('库拉蒂', '馨西亚二世', '汀思黎', '灰姑娘'),
        )
        # A fixture with an unreadable slot keeps it as None instead of guessing.
        dodge = load_image('combat_16x9_dodge_a.png')
        reading = roster.read_enhanced_team(dodge)
        self.assertIsNone(reading.members[0])
        self.assertEqual(reading.members[1:], ('阿芙', '汀思黎', '法索'))
        # Even when none of the four wheel templates matched, the portrait
        # fallback still recognizes the roster characters and clears the
        # all-unrecognized wheel problem.
        none_matched = team_wheel.TeamReading(
            members=(None, None, None, None), active=1,
            problem='战斗画面里认出了队伍轮盘，但认不出上面的角色，确认不了游戏里当前的队伍，先别照着按')
        with patch.object(team_wheel, 'read_team', return_value=none_matched):
            enhanced = roster.read_enhanced_team(compact)
        self.assertEqual(enhanced.problem, '')
        self.assertEqual(enhanced.members, ('库拉蒂', '馨西亚二世', '汀思黎', '灰姑娘'))
        # Blank/noisy crops and invalid input fail closed.
        self.assertIsNone(roster.portrait_hint(np.zeros((43, 42, 3), np.uint8)))
        self.assertIsNone(roster.portrait_hint(np.full((43, 42, 3), 255, np.uint8)))
        self.assertIsNone(roster.portrait_hint(None))
        rng = np.random.default_rng(7)
        self.assertIsNone(roster.portrait_hint(rng.integers(0, 255, (43, 42, 3), np.uint8)))
        self.assertEqual(roster.read_portraits('bad'), (None, None, None, None))

    def test_skill_icon_reader_recognises_pasted_template_and_fails_closed(self):
        bank = roster._icon_bank(str(roster.ASSET_DIR))
        template = bank.get('15012')
        self.assertIsNotNone(template)
        x, y = 1202, 589
        left, top = x - 19, y - 19
        lit = np.zeros((720, 1280, 3), np.uint8)
        self.assertEqual(template.shape[:2], (38, 38))
        lit[top:top + 38, left:left + 38] = template[..., None]
        dark = np.zeros((720, 1280, 3), np.uint8)
        dark[top:top + 38, left:left + 38] = 24
        self.assertIs(roster.skill_icon_lit(lit, '灰姑娘', 'E'), True)
        self.assertIs(roster.skill_icon_lit(dark, '灰姑娘', 'E'), False)
        self.assertIsNone(roster.skill_icon_lit(lit, '未知角色', 'E'))
        self.assertIsNone(roster.skill_icon_lit(lit, '灰姑娘', 'Z'))
        self.assertIsNone(roster.skill_icon_lit(lit, '灰姑娘', 'E', asset_dir='missing-dir'))
        self.assertIsNone(roster.skill_icon_lit(None, '灰姑娘', 'E'))

    def test_profiles_crop_uses_active_portrait_slice(self):
        compact = load_image('combat_16x9_compact_legend.png')
        small = resources.prepare(compact)
        crop = crop_portrait(small)
        self.assertEqual(crop.shape, (43, 42, 3))
        self.assertIsNone(crop_portrait(np.zeros((10, 10, 3), np.uint8)))
        self.assertIsNone(crop_portrait('bad'))


class TestAxisAvatars(unittest.TestCase):
    def test_avatar_files_cover_known_characters_and_aliases(self):
        for name in overlay.AVATAR_SLUGS:
            path = overlay.avatar_file(name)
            self.assertIsNotNone(path, name)
            self.assertTrue(path.is_file(), name)
        self.assertEqual(overlay.avatar_file('厄什栗').name, 'cinderella.png')
        self.assertEqual(overlay.avatar_file('gratia').name, 'gratia.png')
        self.assertEqual(overlay.avatar_file('海基').name, 'detective-huginn.png')
        self.assertEqual(overlay.avatar_file('侦探').name, 'detective-muninn.png')
        self.assertEqual(overlay.avatar_file('huginn').name, 'detective-huginn.png')
        self.assertIsNone(overlay.avatar_file('查无此人'))
        self.assertIsNone(overlay.avatar_file(''))
        self.assertIsNone(overlay.avatar_file(None))
        self.assertIsNone(overlay.avatar_file('灰姑娘', asset_dir='missing-dir'))


if __name__ == '__main__':
    unittest.main()
