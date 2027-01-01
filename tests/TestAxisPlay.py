"""Auto-axis decision logic tests (input-neutral)."""
from __future__ import annotations

import unittest

from src.axis.model import Axis, Step
from src.axis.play import (
    JOINED, LANDED, LIT_WAIT, PAUSE, PRESS_GAP, SETTLE, SKIP_DARK, SWITCH_WAIT,
    Play, Seen,
)


def solo(name='甲', loop=None):
    return Axis(name='t', team=(name,), opening=(),
                loop=loop or (Step('switch', 1), Step('skill'), Step('attack', 0, 2.0)))


class TestAxisPlay(unittest.TestCase):
    def test_single_member_ignores_slot_then_taps_lit_skill_and_holds_attack(self):
        play = Play(solo('灰姑娘'))
        # A just-switched member is not pressed in the same fresh frame.
        self.assertEqual(play.next(Seen(slot=1, skill=True), 0.0), 'idle')
        self.assertEqual(play.next(Seen(slot=1, skill=True), 0.2), 'e')
        # 灰姑娘's listed USE marks skill once: when the icon stays lit the
        # controller moves on instead of pressing E again.
        self.assertEqual(play.next(Seen(slot=1, skill=True), 0.6), 'attack')
        self.assertEqual(play.track.n, 2)
        self.assertEqual(play.next(Seen(slot=1, skill=False), 0.8), 'attack')

    def test_unknown_member_retries_lit_skill_after_press_gap_but_caps_tries(self):
        play = Play(solo('甲'))
        self.assertEqual(play.next(Seen(slot=1, skill=True), 0.0), 'idle')
        self.assertEqual(play.next(Seen(slot=1, skill=True), 0.2), 'e')
        self.assertEqual(play.next(Seen(slot=1, skill=True), 0.3), 'idle')
        # After the press gap the still-lit skill is pressed once more (2 tries).
        retry = 0.2 + PRESS_GAP + 0.1
        self.assertEqual(play.next(Seen(slot=1, skill=True), retry), 'e')
        now = retry + SETTLE + 0.05
        self.assertEqual(play.next(Seen(slot=1, skill=True), now), 'attack')
        now += 0.7
        self.assertEqual(play.next(Seen(slot=1, skill=True), now), 'attack')
        self.assertEqual(play.track.n, 2)

    def test_optional_skill_skips_only_after_dark_and_recovery_time(self):
        play = Play(solo(loop=(Step('switch', 1), Step('skill', optional=True),
                                   Step('attack', 0, 2.0))))
        # The switch just landed, so the fresh frame is idle first; the unlit
        # optional skill is then covered by attack while the skip timer runs.
        self.assertEqual(play.next(Seen(slot=1, skill=False, skill_dark=True), 0.0), 'idle')
        for i in range(1, 5):
            self.assertEqual(play.next(Seen(slot=1, skill=False, skill_dark=True), i * 0.2), 'attack')
            self.assertEqual(play.track.n, 1)
        self.assertEqual(play.next(Seen(slot=1, skill=False, skill_dark=True), 1.0), 'attack')
        self.assertEqual(play.track.n, 2)
        self.assertGreaterEqual(SKIP_DARK, 0.25)

    def test_required_skill_waits_limited_time_then_skips_with_a_note(self):
        play = Play(solo())
        for i in range(61):
            play.next(Seen(slot=1, skill=False, skill_dark=True), i * 0.2)
        self.assertEqual(play.track.n, 2)
        self.assertTrue(any('一直没亮' in note for note in play.notes))
        self.assertGreaterEqual(LIT_WAIT, 12.0)
        self.assertLessEqual(PAUSE, 0.25)
        self.assertGreaterEqual(LANDED, 0.1)
        self.assertGreaterEqual(JOINED, 0.1)
        self.assertGreaterEqual(SETTLE, 0.25)

    def test_hold_skill_returns_hold_until_its_duration_is_spent(self):
        axis = solo(loop=(Step('switch', 1), Step('hold_skill', 0, 0.5),
                          Step('attack', 0, 2.0)))
        play = Play(axis)
        self.assertEqual(play.next(Seen(slot=1, skill=True), 0.0), 'idle')
        self.assertEqual(play.next(Seen(slot=1, skill=True), 0.2), 'hold_skill')
        self.assertEqual(play.next(Seen(slot=1, skill=True), 0.4), 'hold_skill')
        self.assertEqual(play.next(Seen(slot=1, skill=True), 0.6), 'hold_skill')
        self.assertEqual(play.next(Seen(slot=1, skill=True), 0.8), 'attack')
        self.assertEqual(play.track.n, 2)

    def test_multi_member_switch_taps_slot_key_then_advances_once_on_field(self):
        axis = Axis(name='two', team=('甲', '乙'), opening=(),
                    loop=(Step('switch', 1), Step('attack', 0, 2.0)))
        play = Play(axis)
        self.assertEqual(play.next(Seen(slot=2), 0.0), '1')
        self.assertEqual(play.next(Seen(slot=2), 0.1), 'idle')
        self.assertEqual(play.next(Seen(slot=1), 0.3), 'attack')
        self.assertEqual(play.track.n, 1)

    def test_absent_switch_is_skipped_after_switch_wait_and_noted(self):
        axis = Axis(name='two', team=('甲', '乙'), opening=(),
                    loop=(Step('switch', 1), Step('attack', 0, 2.0)))
        play = Play(axis)
        for i in range(25):
            play.next(Seen(slot=2), i * 0.2)
        self.assertTrue(any('没能切到甲' in note for note in play.notes))
        self.assertGreaterEqual(SWITCH_WAIT, 4.0)

    def test_click_attack_taps_left_once_then_advances_after_settle(self):
        axis = Axis('t', ('甲',), (), (
            Step('switch', 1), Step('click_attack'), Step('attack', 0, 2.0)))
        for classic in (False, True):
            with self.subTest(classic=classic):
                play = Play(axis, classic=classic)
                self.assertEqual(play.next(Seen(slot=1), 0.0), 'click:left')
                self.assertEqual(play.track.n, 1)
                self.assertEqual(play.next(Seen(slot=1), 0.1), 'idle')
                self.assertEqual(play.next(Seen(slot=1), 0.2), 'idle')
                self.assertEqual(play.track.n, 1)
                self.assertEqual(play.next(Seen(slot=1), 0.3),
                                 'click:left' if classic else 'attack')
                self.assertEqual(play.track.n, 2)

    def test_ultimate_grace_ignores_brief_wrong_slot_but_plain_stray_still_resets(self):
        axis = Axis('t', ('甲', '乙'), (), (
            Step('switch', 1), Step('ultimate'), Step('attack', 0, 2.0)))
        play = Play(axis)
        self.assertEqual(play.next(Seen(slot=1, ultimate=True), 0.0), 'idle')
        self.assertEqual(play.next(Seen(slot=1, ultimate=True), 0.2), 'q')
        self.assertEqual(play.next(Seen(slot=2), 0.4), 'idle')
        self.assertEqual(play.next(Seen(slot=2), 0.6), 'attack')
        self.assertEqual(play.track.n, 2)
        # During the ultimate animation a misread/cut-scene slot must not rewind progress.
        for i in range(7):
            play.next(Seen(slot=2), 0.8 + i * 0.2)
        self.assertEqual(play.track.n, 2)
        # After the grace, a sustained wrong-slot reading still catches up as before.
        now = 2.2
        while play.track.n == 2 and now < 4.0:
            play.next(Seen(slot=2), now)
            now += 0.2
        self.assertEqual(play.track.n, 0)
        plain = Play(Axis('p', ('甲', '乙'), (), (
            Step('switch', 1), Step('attack', 0, 2.0))))
        self.assertEqual(plain.next(Seen(slot=1), 0.0), 'attack')
        self.assertEqual(plain.next(Seen(slot=2), 0.2), 'attack')
        self.assertEqual(plain.next(Seen(slot=2), 0.4), 'attack')
        self.assertEqual(plain.track.n, 1)
        self.assertEqual(plain.next(Seen(slot=2), 0.6), '1')
        self.assertEqual(plain.track.n, 0)

    def test_idle_is_returned_for_wait_steps_and_gap_before_landing(self):
        axis = solo(loop=(Step('switch', 1), Step('wait', 0, 0.5)))
        play = Play(axis)
        self.assertEqual(play.next(Seen(slot=1), 0.0), 'idle')
        self.assertEqual(play.next(Seen(slot=1), 0.2), 'idle')
        self.assertEqual(play.next(Seen(slot=1), 0.6), 'idle')


if __name__ == '__main__':
    unittest.main()
