"""Settings, calibration and task-metadata tests for the N1 street hunt."""
from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

from src.street_hunt.calibration import (
    ASSET_ROOT,
    PATROL_TEMPLATES,
    REQUIRED_TEMPLATES,
    Calibration,
    CalibrationError,
    load_calibration,
    resolve_profile,
)
from src.street_hunt.model import HuntExit
from src.street_hunt.settings import (
    CONFIG_DESCRIPTION,
    CONFIG_KEYS,
    DEFAULT_SETTINGS,
    MIN_POLL_SECONDS,
    PATROL_POINT_OPTIONS,
    HuntSettings,
    parse_hunt_settings,
    parse_patrol_points,
)
from src.tasks.AutoStreetHuntTask import AutoStreetHuntTask

ALL_POINTS = tuple(range(1, 17))


class TestStreetHuntSettings(unittest.TestCase):
    def test_defaults_hunt_three_and_never_claim(self):
        settings = parse_hunt_settings({})
        self.assertEqual(settings, HuntSettings())
        self.assertEqual(settings.hunt_limit, 3)
        self.assertFalse(settings.claim_rewards)
        self.assertEqual(settings.claim_limit, 0)
        self.assertEqual(settings.patrol_points, ALL_POINTS)
        self.assertEqual(settings.poll_seconds, 0.25)
        self.assertEqual(DEFAULT_SETTINGS.hunt_limit, 3)
        self.assertFalse(DEFAULT_SETTINGS.claim_rewards)

    def test_patrol_points_selection(self):
        self.assertEqual(parse_patrol_points([]), ALL_POINTS)
        self.assertEqual(parse_patrol_points([3, 7, 3]), (3, 7))
        self.assertEqual(
            parse_patrol_points(["Patrol Point 3", "Patrol Point 7"]), (3, 7),
        )
        self.assertEqual(
            parse_patrol_points(["16", "1", "巡逻点 4", "patrol point 2", "Patrol Point 1"]),
            (1, 2, 4, 16),
        )
        self.assertEqual(parse_patrol_points([1, 16]), (1, 16))
        for bad in (
            "1", 1, {"a": 1}, [0], [17], [-1], ["0"], ["17"], ["Patrol Point 0"],
            ["Patrol Point 17"], ["不是点"], [True], [1.5], [None], [None, 1], [""],
        ):
            with self.assertRaises(ValueError, msg=repr(bad)):
                parse_patrol_points(bad)

    def test_claim_disabled_forces_zero_limit(self):
        settings = parse_hunt_settings({"Claim Rewards": False, "Claim Limit": 5})
        self.assertFalse(settings.claim_rewards)
        self.assertEqual(settings.claim_limit, 0)
        settings = parse_hunt_settings({"Claim Rewards": True, "Claim Limit": 5})
        self.assertTrue(settings.claim_rewards)
        self.assertEqual(settings.claim_limit, 5)
        settings = parse_hunt_settings({"Claim Rewards": True, "Claim Limit": 99})
        self.assertEqual(settings.claim_limit, 99)

    def test_claim_enabled_requires_positive_limit_and_strict_types(self):
        for config in (
            {"Claim Rewards": True},
            {"Claim Rewards": True, "Claim Limit": 0},
            {"Claim Rewards": True, "Claim Limit": -1},
            {"Claim Rewards": True, "Claim Limit": 100},
            {"Claim Rewards": 1, "Claim Limit": 2},
            {"Claim Rewards": "yes", "Claim Limit": 2},
            {"Claim Rewards": False, "Claim Limit": True},
            {"Claim Rewards": False, "Claim Limit": 1.5},
            {"Claim Rewards": False, "Claim Limit": "3"},
        ):
            with self.assertRaises(ValueError, msg=repr(config)):
                parse_hunt_settings(config)
        self.assertEqual(parse_hunt_settings({"Claim Rewards": False}).claim_limit, 0)
        # Programmatic snake_case aliases follow the same validation.
        settings = parse_hunt_settings({"claim_rewards": True, "claim_limit": 2})
        self.assertEqual((settings.claim_rewards, settings.claim_limit), (True, 2))

    def test_hunt_limit_bounds(self):
        self.assertEqual(parse_hunt_settings({"Hunts Per Run": 1}).hunt_limit, 1)
        self.assertEqual(parse_hunt_settings({"Hunts Per Run": 99}).hunt_limit, 99)
        for bad in (0, -3, 100, True, 3.0, "3", [3]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                parse_hunt_settings({"Hunts Per Run": bad})

    def test_timeouts_and_poll_interval_validation(self):
        self.assertEqual(parse_hunt_settings({"Street Hunt Poll Interval (seconds)": 0.05}).poll_seconds, 0.05)
        for key in (
            "Search Window (seconds)",
            "Expose Timeout (seconds)",
            "Combat Timeout (seconds)",
            "Settlement Timeout (seconds)",
            "Street Hunt Poll Interval (seconds)",
        ):
            self.assertGreater(MIN_POLL_SECONDS, 0)
            for bad in (0, -1, float("nan"), float("inf"), "10", True, [1]):
                with self.assertRaises(ValueError, msg=f"{key}={bad!r}"):
                    parse_hunt_settings({key: bad})
        for bad in (0.01, 0.049):
            with self.assertRaises(ValueError, msg=repr(bad)):
                parse_hunt_settings({"Street Hunt Poll Interval (seconds)": bad})
        settings = parse_hunt_settings({
            "Search Window (seconds)": 5,
            "Expose Timeout (seconds)": 2.5,
            "Combat Timeout (seconds)": 60,
            "Settlement Timeout (seconds)": 10,
        })
        self.assertEqual(
            (settings.search_seconds, settings.expose_seconds, settings.combat_timeout,
             settings.settle_seconds),
            (5.0, 2.5, 60.0, 10.0),
        )

    def test_explicit_none_falls_back_to_base(self):
        settings = parse_hunt_settings({"Hunts Per Run": None, "Patrol Points": None}, base=HuntSettings(hunt_limit=7))
        self.assertEqual(settings.hunt_limit, 7)
        self.assertEqual(settings.patrol_points, ALL_POINTS)


class TestStreetHuntCalibration(unittest.TestCase):
    def test_shipped_table_lists_three_16_9_profiles_all_unverified(self):
        table = load_calibration()
        self.assertEqual(table.aspect, "16:9")
        self.assertEqual([p.name for p in table.profiles], ["2304x1296", "1920x1080", "1280x720"])
        self.assertEqual([(p.width, p.height) for p in table.profiles],
                         [(2304, 1296), (1920, 1080), (1280, 720)])
        self.assertEqual([p.name for p in table.profiles if p.preferred], ["2304x1296"])
        for profile in table.profiles:
            self.assertFalse(profile.verified, msg=profile.name)
            self.assertEqual(profile.missing_template_keys(), (), msg=profile.name)
            self.assertEqual(tuple(profile.templates), REQUIRED_TEMPLATES)
            self.assertEqual(profile.actions.open_map, "m")
            self.assertEqual(profile.actions.expose, "f")
            self.assertEqual(profile.actions.close_settlement, "esc")
            self.assertIn("patrol_16", profile.templates)
            for filename in profile.templates.values():
                self.assertTrue(filename.endswith(".png"))
            # No real 16:9 street-hunt screenshots are shipped yet.
            self.assertEqual(len(profile.missing_template_files()), len(REQUIRED_TEMPLATES))
            self.assertFalse((ASSET_ROOT / profile.name).exists())
        self.assertEqual(len(PATROL_TEMPLATES), 16)
        self.assertEqual(len(REQUIRED_TEMPLATES), 27)

    def test_resolve_profile_fails_closed_for_every_unverified_size(self):
        table = load_calibration()
        for width, height in ((2304, 1296), (1920, 1080), (1280, 720)):
            with self.assertRaises(HuntExit, msg=f"{width}x{height}") as caught:
                resolve_profile(width, height, table)
            message = str(caught.exception)
            self.assertIn(f"{width}x{height}", message)
            self.assertIn("未验证", message)

    def test_resolve_profile_rejects_unknown_and_non_16_9_sizes(self):
        table = load_calibration()
        for size in ((2304, 1440), (1920, 1200), (1280, 800), (2560, 1440), (1366, 768), (0, 0)):
            with self.assertRaises(HuntExit, msg=repr(size)) as caught:
                resolve_profile(size[0], size[1], table)
            self.assertIn("16:9", str(caught.exception))
            self.assertIn("未发送任何输入", str(caught.exception))

    def test_verified_profile_still_requires_complete_template_registration(self):
        table = load_calibration()
        profile = table.profile_for(1280, 720)
        incomplete = replace(
            profile, verified=True,
            templates={key: value for key, value in profile.templates.items() if key != "patrol_07"},
        )
        with self.assertRaises(HuntExit) as caught:
            resolve_profile(1280, 720, Calibration("16:9", (incomplete,)))
        self.assertIn("patrol_07", str(caught.exception))
        complete = replace(profile, verified=True)
        resolved = resolve_profile(1280, 720, Calibration("16:9", (complete,)))
        self.assertIs(resolved, complete)

    def _write(self, data):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        json.dump(data, handle)
        handle.close()
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        return Path(handle.name)

    def _entry(self, **overrides):
        entry = {
            "width": 1920, "height": 1080, "verified": False,
            "actions": {"open_map": "m", "expose": "f", "close_settlement": "esc"},
            "templates": {key: f"{key}.png" for key in REQUIRED_TEMPLATES},
        }
        entry.update(overrides)
        return entry

    def test_malformed_calibration_files_are_rejected(self):
        cases = [
            {"aspect": "16:10", "profiles": [self._entry()]},
            {"aspect": "16:9", "profiles": []},
            {"aspect": "16:9", "profiles": [self._entry(width=2304, height=1440)]},
            {"aspect": "16:9", "profiles": [self._entry(verified="true")]},
            {"aspect": "16:9", "profiles": [self._entry(), self._entry()]},
            {"aspect": "16:9", "profiles": [self._entry(actions={"open_map": ""})]},
            {"aspect": "16:9", "profiles": [self._entry(actions={"teleport": "t"})]},
            {"aspect": "16:9", "profiles": [self._entry(templates=["x"])]},
            {"aspect": "16:9", "profiles": ["bad"]},
            [],
        ]
        for data in cases:
            path = self._write(data)
            with self.assertRaises(CalibrationError, msg=repr(data)):
                load_calibration(path)
        with self.assertRaises(CalibrationError):
            load_calibration(Path(tempfile.gettempdir()) / "street_hunt_no_such_calibration.json")

    def test_valid_minimal_table_loads(self):
        path = self._write({"aspect": "16:9", "profiles": [self._entry(verified=True)]})
        table = load_calibration(path)
        self.assertEqual(table.profile_for(1920, 1080).verified, True)
        self.assertEqual(resolve_profile(1920, 1080, table).name, "1920x1080")


class TestStreetHuntTaskMetadata(unittest.TestCase):
    def setUp(self):
        self.task = AutoStreetHuntTask(Mock(), None)

    def test_task_name_config_defaults_and_descriptions(self):
        task = self.task
        self.assertEqual(task.name, "Auto Street Hunt")
        self.assertIn("16:9", task.description)
        self.assertIn("Simplified Chinese", task.description)
        self.assertIn("Never buys idle-stamina", task.description)
        defaults = dict(task.default_config)
        self.assertEqual(defaults["Hunts Per Run"], 3)
        self.assertEqual(defaults["Patrol Points"], [])
        self.assertIs(defaults["Claim Rewards"], False)
        self.assertEqual(defaults["Claim Limit"], 0)
        expected_keys = {
            "Hunts Per Run": DEFAULT_SETTINGS.hunt_limit,
            "Patrol Points": [],
            "Claim Rewards": DEFAULT_SETTINGS.claim_rewards,
            "Claim Limit": DEFAULT_SETTINGS.claim_limit,
            "Search Window (seconds)": DEFAULT_SETTINGS.search_seconds,
            "Expose Timeout (seconds)": DEFAULT_SETTINGS.expose_seconds,
            "Combat Timeout (seconds)": DEFAULT_SETTINGS.combat_timeout,
            "Settlement Timeout (seconds)": DEFAULT_SETTINGS.settle_seconds,
            "Street Hunt Poll Interval (seconds)": DEFAULT_SETTINGS.poll_seconds,
        }
        self.assertEqual(set(defaults), set(expected_keys))
        self.assertEqual(set(CONFIG_KEYS.values()), set(expected_keys))
        for key, value in expected_keys.items():
            self.assertEqual(defaults[key], value, msg=key)
            self.assertTrue(str(task.config_description.get(key, "")).strip(), msg=key)
            self.assertIn(key, CONFIG_DESCRIPTION)
        self.assertEqual(
            list(task.config_type["Patrol Points"]["options"]), list(PATROL_POINT_OPTIONS),
        )
        self.assertEqual(len(PATROL_POINT_OPTIONS), 16)
        self.assertEqual(PATROL_POINT_OPTIONS[0], "Patrol Point 1")
        self.assertEqual(PATROL_POINT_OPTIONS[-1], "Patrol Point 16")
        # A list default plus "options" is how ok-script resolves a multi-selection editor.
        self.assertIsInstance(defaults["Patrol Points"], list)

    def test_task_config_round_trips_through_parser(self):
        config = {
            "Hunts Per Run": 5,
            "Patrol Points": ["Patrol Point 4", "Patrol Point 12"],
            "Claim Rewards": True,
            "Claim Limit": 2,
            "Search Window (seconds)": 12.5,
            "Expose Timeout (seconds)": 6.0,
            "Combat Timeout (seconds)": 120.0,
            "Settlement Timeout (seconds)": 15.0,
            "Street Hunt Poll Interval (seconds)": 0.4,
        }
        # Defaults from the task class must be a valid config on their own.
        defaults = dict(self.task.default_config)
        self.assertEqual(parse_hunt_settings(defaults), DEFAULT_SETTINGS)
        settings = parse_hunt_settings(config)
        self.assertEqual(settings.hunt_limit, 5)
        self.assertEqual(settings.patrol_points, (4, 12))
        self.assertTrue(settings.claim_rewards)
        self.assertEqual(settings.claim_limit, 2)
        self.assertEqual(settings.search_seconds, 12.5)
        self.assertEqual(settings.poll_seconds, 0.4)

    def test_validate_config_per_key(self):
        task = self.task
        self.assertIsNone(task.validate_config("Patrol Points", ["Patrol Point 3"]))
        self.assertIsNone(task.validate_config("Patrol Points", []))
        for bad in (["Patrol Point 0"], ["x"], "1"):
            self.assertIsNotNone(task.validate_config("Patrol Points", bad), msg=repr(bad))
        self.assertIsNone(task.validate_config("Claim Rewards", True))
        self.assertIsNone(task.validate_config("Claim Rewards", False))
        self.assertIsNotNone(task.validate_config("Claim Rewards", "yes"))
        for good in (0, 1, 99):
            self.assertIsNone(task.validate_config("Claim Limit", good), msg=repr(good))
        for bad in (-1, 100, "3", True, 1.5):
            self.assertIsNotNone(task.validate_config("Claim Limit", bad), msg=repr(bad))
        self.assertIsNone(task.validate_config("Hunts Per Run", 3))
        self.assertIsNotNone(task.validate_config("Hunts Per Run", 0))
        for key in ("Search Window (seconds)", "Expose Timeout (seconds)",
                    "Combat Timeout (seconds)", "Settlement Timeout (seconds)"):
            self.assertIsNone(task.validate_config(key, 5.0), msg=key)
            self.assertIsNotNone(task.validate_config(key, 0), msg=key)
            self.assertIsNotNone(task.validate_config(key, "5"), msg=key)
        self.assertIsNone(task.validate_config("Street Hunt Poll Interval (seconds)", 0.05))
        self.assertIsNotNone(task.validate_config("Street Hunt Poll Interval (seconds)", 0.01))
        self.assertIsNone(task.validate_config("Some Future Key", object()))


if __name__ == "__main__":
    unittest.main()
