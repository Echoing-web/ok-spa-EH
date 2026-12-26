"""Handoff tests: StreetCombat drives the shared BountyCombatSession."""
from __future__ import annotations

import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from src.combat_input import RESOLVE_KEY
from src.street_hunt.combat import HUD_LOST_SECONDS, StreetCombat
from src.street_hunt.model import HuntExit

TAG_HUD = 1
TAG_HUD_RESOLVE = 2
TAG_HUD_DODGE = 3
TAG_END = 4


def frame(tag):
    array = np.zeros((1080, 1920, 3), dtype=np.uint8)
    array[0, 0, 0] = tag
    return array


class CombatClock:
    def __init__(self):
        self.value = 0.0

    def now(self):
        return self.value


class CombatCoordinator:
    def __init__(self, events):
        self.events = events

    @contextmanager
    def exclusive_input(self, owner):
        self.events.append(("exclusive_enter", owner))
        try:
            yield
        finally:
            self.events.append(("exclusive_exit", owner))

    @contextmanager
    def guard(self):
        self.events.append(("guard_enter",))
        try:
            yield
        finally:
            self.events.append(("guard_exit",))

    @contextmanager
    def prompt_response(self):
        self.events.append(("prompt_enter",))
        try:
            yield
        finally:
            self.events.append(("prompt_exit",))

    def can_drive(self, owner):
        return True

    def is_prompt_response_active(self):
        return False


class CombatSession:
    """Fake foreground session: frames, input and guard checks the adapter calls."""

    def __init__(self, clock, tags, *, stop_at=None, lock_error=None):
        self.clock = clock
        self.frames = [frame(tag) for tag in tags]
        self.last = self.frames[-1]
        self.stop_at = stop_at
        self.lock_error = lock_error
        self.checks = 0
        self.events = []
        self.downs = []
        self.ups = []
        self.presses = []
        self.locks = 0
        self.release_error = None

    def check_input(self):
        self.checks += 1
        if self.stop_at is not None and self.checks >= self.stop_at:
            raise HuntExit("用户占用或失焦，已停止")
        self.events.append(("check",))

    def screen(self):
        self.events.append(("screen",))
        if self.frames:
            self.last = self.frames.pop(0)
        return self.last

    def sleep(self, seconds):
        self.clock.value += float(seconds)

    def mouse_down(self, key="left"):
        self.events.append(("down", key))
        self.downs.append(key)

    def mouse_up(self, key="left"):
        self.events.append(("up", key))
        self.ups.append(key)
        if self.release_error is not None:
            raise self.release_error

    def press_key(self, name, after_sleep=None, down_time=None):
        self.events.append(("press", name))
        self.presses.append((name, down_time, after_sleep))

    def lock_target(self):
        self.events.append(("lock",))
        if self.lock_error is not None:
            raise self.lock_error
        self.locks += 1


def fake_hud(reference):
    return object() if int(reference[0, 0, 0]) in (TAG_HUD, TAG_HUD_RESOLVE, TAG_HUD_DODGE) else None


def fake_resolve(reference):
    return object() if int(reference[0, 0, 0]) == TAG_HUD_RESOLVE else None


def fake_dodge(reference):
    return object() if int(reference[0, 0, 0]) == TAG_HUD_DODGE else None


class TestStreetCombat(unittest.TestCase):
    def _fight(self, tags, *, timeout=5.0, lost_after=0.2, stop_at=None, lock_error=None):
        clock = CombatClock()
        session = CombatSession(clock, tags, stop_at=stop_at, lock_error=lock_error)
        self.coordinator = CombatCoordinator(session.events)
        patches = [
            patch("src.street_hunt.combat.resize_reference", side_effect=lambda f: f),
            patch("src.street_hunt.combat.battle_vision.find_combat_hud", side_effect=fake_hud),
            patch("src.street_hunt.combat.battle_vision.find_resolve_prompt",
                  side_effect=fake_resolve),
            patch("src.street_hunt.combat.battle_vision.find_dodge_prompt",
                  side_effect=fake_dodge),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        combat = StreetCombat(session, clock=clock.now, coordinator=self.coordinator,
                              lost_after=lost_after)
        return combat, session, clock

    def test_default_hud_loss_grace_is_shared_bounty_value(self):
        self.assertEqual(HUD_LOST_SECONDS, 8.0)

    def test_lock_once_then_hold_left_until_hud_lost_and_release(self):
        combat, session, clock = self._fight([TAG_HUD, TAG_HUD, TAG_END])
        result = combat.fight(5.0)
        self.assertIs(combat.last_result, result)
        self.assertTrue(result.ended)
        self.assertTrue(result.seen_hud)
        self.assertEqual(session.locks, 1)
        self.assertEqual(session.downs, ["left"])
        self.assertEqual(session.ups, ["left"])
        self.assertEqual(session.presses, [])
        kinds = [e[0] for e in session.events]
        self.assertEqual(kinds[0], "exclusive_enter")
        self.assertLess(kinds.index("lock"), kinds.index("screen"))
        self.assertLess(kinds.index("lock"), kinds.index("down"))
        self.assertEqual(kinds.count("lock"), 1)
        self.assertGreaterEqual(clock.value, 0.2)
        last_up = len(kinds) - 1 - kinds[::-1].index("up")
        # The shared session releases as soon as the HUD is absent, then keeps
        # polling until the loss grace elapses before leaving the input lock.
        self.assertLess(last_up, kinds.index("exclusive_exit"))
        self.assertEqual(kinds[-1], "exclusive_exit")

    def test_resolve_prompt_releases_left_presses_shared_space_and_reholds(self):
        combat, session, _clock = self._fight([TAG_HUD, TAG_HUD_RESOLVE, TAG_END])
        combat.fight(5.0)
        self.assertEqual(session.presses, [(RESOLVE_KEY, 0.045, 0.05)])
        self.assertEqual(RESOLVE_KEY, "space")
        self.assertEqual(session.downs, ["left", "left"])
        self.assertEqual(session.ups, ["left", "left"])
        events = [e[0] for e in session.events]
        press_index = events.index("press")
        last_down = len(events) - 1 - events[::-1].index("down")
        self.assertLess(events.index("up"), press_index)
        self.assertLess(press_index, last_down)
        self.assertIn("prompt_enter", events)
        self.assertIn("prompt_exit", events)
        self.assertLess(events.index("prompt_enter"), press_index)
        self.assertLess(press_index, events.index("prompt_exit"))
        self.assertIn("exclusive_exit", events)

    def test_dodge_prompt_presses_shift(self):
        combat, session, _clock = self._fight([TAG_HUD, TAG_HUD_DODGE, TAG_END])
        combat.fight(5.0)
        self.assertEqual(session.presses, [("shift", 0.045, 0.05)])

    def test_hud_never_appears_fails_closed_without_leaving_button_down(self):
        combat, session, clock = self._fight([TAG_END], timeout=5.0)
        with self.assertRaises(HuntExit) as caught:
            combat.fight(5.0)
        self.assertIn("未确认战斗界面", str(caught.exception))
        self.assertEqual(session.downs, [])
        self.assertEqual(session.ups, [])
        self.assertGreaterEqual(clock.value, 0.2)
        self.assertEqual(session.events[-1][0], "exclusive_exit")

    def test_fight_timeout_releases_left_and_exits_exclusive_input(self):
        combat, session, _clock = self._fight([TAG_HUD], timeout=1.0)
        with self.assertRaises(HuntExit) as caught:
            combat.fight(1.0)
        self.assertIn("战斗超过时限", str(caught.exception))
        self.assertEqual(session.downs, ["left"])
        self.assertEqual(session.ups, ["left"])
        kinds = [e[0] for e in session.events]
        self.assertIn("exclusive_exit", kinds)
        self.assertEqual(kinds[-1], "up")

    def test_user_takeover_or_stop_mid_fight_releases_left(self):
        combat, session, _clock = self._fight([TAG_HUD, TAG_HUD, TAG_HUD], stop_at=3)
        with self.assertRaises(HuntExit) as caught:
            combat.fight(5.0)
        self.assertIn("用户占用或失焦", str(caught.exception))
        self.assertEqual(session.downs, ["left"])
        self.assertEqual(session.ups, ["left"])
        kinds = [e[0] for e in session.events]
        self.assertIn("exclusive_exit", kinds)
        self.assertEqual(kinds[-1], "up")

    def test_lock_refused_by_guard_never_holds_the_button(self):
        error = HuntExit("游戏不在前台，已停止")
        combat, session, _clock = self._fight([TAG_HUD, TAG_END], lock_error=error)
        with self.assertRaises(HuntExit) as caught:
            combat.fight(5.0)
        self.assertIn("不在前台", str(caught.exception))
        self.assertEqual(session.downs, [])
        self.assertEqual(session.ups, [])
        self.assertEqual(session.events[-1][0], "exclusive_exit")

    def test_release_failure_never_masks_the_original_timeout(self):
        combat, session, _clock = self._fight([TAG_HUD], timeout=1.0)
        session.release_error = RuntimeError("device gone")
        with self.assertRaises(HuntExit) as caught:
            combat.fight(1.0)
        self.assertIn("战斗超过时限", str(caught.exception))
        self.assertEqual(session.ups, ["left"])
        kinds = [e[0] for e in session.events]
        self.assertIn("exclusive_exit", kinds)
        self.assertEqual(kinds[-1], "up")


if __name__ == "__main__":
    unittest.main()
