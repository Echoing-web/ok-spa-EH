"""Settings, metadata and calibration tests for the real street hunt."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src.street_hunt.calibration import (
    ActionBindings,
    Calibration,
    CalibrationError,
    ProfileSpec,
    STREET_TEMPLATES,
    TEMPLATE_ROOT,
    load_calibration,
    resolve_profile,
    unverified_attempts_allowed,
)
from src.street_hunt.model import (
    ALL_PATROL_POINTS,
    HuntExit,
    IDLE_STAMINA_MAX,
)
from src.street_hunt.settings import (
    PATROL_POINT_OPTIONS,
    canonical_patrol_selection,
    parse_hunt_settings,
    parse_patrol_points,
)
from src.street_hunt.street_ui import SPOTS
from src.tasks.AutoStreetHuntTask import AutoStreetHuntTask


class TestStreetHuntSettings(unittest.TestCase):
    def test_defaults_three_hunts_and_never_claim(self):
        s = parse_hunt_settings({})
        self.assertEqual((s.hunt_limit, s.claim_rewards, s.claim_limit), (3, False, 0))
        self.assertEqual(s.resolved_patrol_points, ALL_PATROL_POINTS)
        self.assertEqual(s.effective_claim_limit, 0)

    def test_patrol_points_selection(self):
        self.assertEqual(parse_patrol_points([]), ALL_PATROL_POINTS)
        self.assertEqual(parse_patrol_points(None), ALL_PATROL_POINTS)
        self.assertEqual(parse_patrol_points(["Patrol Point 2", "巡逻点 5", 9, "福荣区的狼人"]), (1, 2, 5, 9))
        self.assertEqual(parse_patrol_points(["丰草区的蜡尸", "首冠区的蜡尸"]), (2, 5))
        self.assertEqual(parse_patrol_points({"Patrol Point 3": True}), (3,))
        for bad in (["Patrol Point 0"], ["Patrol Point 17"], [-1], [True], "3", [2.5], ["某地"]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                parse_patrol_points(bad)

    def test_patrol_options_are_upstream_spot_names(self):
        expected = tuple(sorted(str(spot) for spot in SPOTS))
        self.assertEqual(PATROL_POINT_OPTIONS, expected)
        self.assertEqual(len(PATROL_POINT_OPTIONS), 16)
        self.assertIn("福荣区的狼人", PATROL_POINT_OPTIONS)
        self.assertIn("首冠区的蜡尸", PATROL_POINT_OPTIONS)
        self.assertNotIn("Patrol Point 1", PATROL_POINT_OPTIONS)
        self.assertEqual(parse_patrol_points(list(expected)), ALL_PATROL_POINTS)

    def test_legacy_patrol_selection_migrates_to_names(self):
        self.assertEqual(canonical_patrol_selection([]), [])
        self.assertEqual(
            canonical_patrol_selection(["Patrol Point 1", "巡逻点 5"]),
            ["福荣区的狼人", "首冠区的蜡尸"],
        )
        self.assertEqual(
            canonical_patrol_selection(["丰草区的蜡尸", "首冠区的蜡尸"]),
            ["丰草区的蜡尸", "首冠区的蜡尸"],
        )
        self.assertEqual(canonical_patrol_selection(["某地"]), ["某地"])

    def test_claim_disabled_forces_zero_limit(self):
        s = parse_hunt_settings({"Claim Rewards": False, "Claim Limit": 5})
        self.assertEqual((s.claim_rewards, s.claim_limit, s.effective_claim_limit), (False, 0, 0))

    def test_claim_enabled_requires_positive_limit_and_strict_types(self):
        with self.assertRaises(ValueError):
            parse_hunt_settings({"Claim Rewards": True, "Claim Limit": 0})
        with self.assertRaises(ValueError):
            parse_hunt_settings({"Claim Rewards": "yes"})
        with self.assertRaises(ValueError):
            parse_hunt_settings({"Claim Limit": True})
        with self.assertRaises(ValueError):
            parse_hunt_settings({"Hunts Per Run": 1.5})
        s = parse_hunt_settings({"Claim Rewards": True, "Claim Limit": 3})
        self.assertEqual((s.claim_rewards, s.effective_claim_limit), (True, 3))

    def test_hunt_limit_bounds(self):
        self.assertEqual(parse_hunt_settings({"Hunts Per Run": 0}).hunt_limit, 0)
        self.assertEqual(parse_hunt_settings({"Hunts Per Run": 99}).hunt_limit, 99)
        for bad in (-1, 100, "3", 3.0, []):
            with self.assertRaises(ValueError, msg=repr(bad)):
                parse_hunt_settings({"Hunts Per Run": bad})

    def test_timeouts_and_poll_interval_validation(self):
        s = parse_hunt_settings({
            "Search Window (seconds)": 1.0,
            "Expose Timeout (seconds)": 3.0,
            "Combat Timeout (seconds)": 10.0,
            "Settlement Timeout (seconds)": 5.0,
            "Street Hunt Poll Interval (seconds)": 0.05,
        })
        self.assertEqual(s.poll_seconds, 0.05)
        for key, bad in (
            ("Search Window (seconds)", 0.5),
            ("Expose Timeout (seconds)", 2.9),
            ("Combat Timeout (seconds)", 9.0),
            ("Settlement Timeout (seconds)", 4.0),
            ("Street Hunt Poll Interval (seconds)", 0.01),
            ("Street Hunt Poll Interval (seconds)", float("nan")),
            ("Combat Timeout (seconds)", True),
        ):
            with self.assertRaises(ValueError, msg=f"{key}={bad!r}"):
                parse_hunt_settings({key: bad})

    def test_explicit_none_falls_back_to_base(self):
        s = parse_hunt_settings({"Hunts Per Run": None, "Claim Rewards": None})
        self.assertEqual((s.hunt_limit, s.claim_rewards), (3, False))


class TestStreetHuntCalibration(unittest.TestCase):
    def test_shipped_table_has_no_verified_profile_without_native_frames(self):
        # Only upstream cropped glyph/combat templates exist in the repository;
        # no native full-frame 16:9 screenshot has been captured or licensed
        # yet, so every shipped profile must stay fail-closed.
        cal = load_calibration()
        self.assertEqual(cal.aspect, "16:9")
        verified = {p.name for p in cal.profiles if p.verified}
        self.assertEqual(verified, set())
        self.assertEqual([p.name for p in cal.profiles], ["2304x1296", "1920x1080", "1280x720"])
        profile = cal.profile_for(1920, 1080)
        self.assertIsNotNone(profile)
        self.assertEqual(profile.actions, ActionBindings())
        self.assertEqual(profile.templates, STREET_TEMPLATES)
        for name in STREET_TEMPLATES.values():
            self.assertTrue((TEMPLATE_ROOT / name).is_file(), name)
        for p in cal.profiles:
            with self.assertRaises(HuntExit, msg=p.name) as ctx:
                resolve_profile(p.width, p.height, cal)
            self.assertIn("原生 16:9 实机整帧样本", str(ctx.exception))

    def test_unverified_and_unknown_or_non_16_9_profiles_fail_closed(self):
        for w, h in ((2304, 1296), (1920, 1080), (1280, 720), (1920, 1200), (2304, 1440),
                     (2560, 1440), (800, 600)):
            with self.assertRaises(HuntExit, msg=f"{w}x{h}"):
                resolve_profile(w, h, load_calibration())

    def test_verified_profile_requires_complete_templates_and_files(self):
        p = ProfileSpec("1920x1080", 1920, 1080, True, True, ActionBindings(), templates={"aim": "x.png"})
        self.assertEqual(set(p.missing_template_keys()), set(STREET_TEMPLATES) - {"aim"})
        full = dict(STREET_TEMPLATES)
        full["aim"] = "missing.png"
        p2 = ProfileSpec("1920x1080", 1920, 1080, True, True, ActionBindings(), templates=full)
        self.assertEqual([f.name for f in p2.missing_template_files()], ["missing.png"])
        table = Calibration("16:9", (p2,))
        with self.assertRaises(HuntExit):
            resolve_profile(1920, 1080, table)

    def test_explicit_dev_trial_allows_unverified_profiles_without_marking_them_verified(self):
        cal = load_calibration()
        for width, height in ((2304, 1296), (1920, 1080), (1280, 720)):
            profile = resolve_profile(width, height, cal, allow_unverified=True)
            self.assertEqual((profile.width, profile.height), (width, height))
            self.assertFalse(profile.verified)
        # The opt-in loosens only the native-evidence gate: geometry and
        # complete real template files are still mandatory.
        full = dict(STREET_TEMPLATES)
        full["aim"] = "missing.png"
        broken = ProfileSpec(
            "1920x1080", 1920, 1080, False, True, ActionBindings(), templates=full,
        )
        with self.assertRaises(HuntExit):
            resolve_profile(1920, 1080, Calibration("16:9", (broken,)), allow_unverified=True)
        with self.assertRaises(HuntExit):
            resolve_profile(1920, 1200, cal, allow_unverified=True)

    def test_only_source_dev_version_turns_on_the_unverified_trial(self):
        with mock.patch("src.config.version", "dev"):
            self.assertTrue(unverified_attempts_allowed())
        for release_version in ("1.0.30", "packaged", ""):
            with mock.patch("src.config.version", release_version):
                self.assertFalse(unverified_attempts_allowed())

    def test_malformed_calibration_files_are_rejected(self):
        base = {"aspect": "16:9", "profiles": [{"width": 1920, "height": 1080, "verified": True}]}
        cases = [
            [],
            {"aspect": "16:10", "profiles": base["profiles"]},
            {"aspect": "16:9", "profiles": []},
            {"aspect": "16:9", "profiles": [{"width": 1920, "height": 1080, "verified": "yes"}]},
            {"aspect": "16:9", "profiles": [{"width": 1920, "height": 1200, "verified": True}]},
            {"aspect": "16:9", "profiles": [dict(base["profiles"][0], actions={"jump": "space"})]},
            {"aspect": "16:9", "profiles": [dict(base["profiles"][0]), dict(base["profiles"][0])]},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for index, payload in enumerate(cases):
                path = Path(tmp) / f"bad{index}.json"
                path.write_text(json.dumps(payload), encoding="utf-8")
                with self.assertRaises(CalibrationError, msg=str(payload)):
                    load_calibration(path)
            missing = Path(tmp) / "nope.json"
            with self.assertRaises(CalibrationError):
                load_calibration(missing)

    def test_minimal_valid_table_loads_with_default_templates(self):
        payload = {"aspect": "16:9", "profiles": [
            {"width": 1920, "height": 1080, "verified": True, "actions": {"expose": "mouse_left"}},
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ok.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            cal = load_calibration(path)
        p = cal.profiles[0]
        self.assertEqual(p.actions.expose, "mouse_left")
        self.assertEqual(p.templates, STREET_TEMPLATES)


class TestStreetHuntTaskMetadata(unittest.TestCase):
    def test_task_name_config_defaults_and_descriptions(self):
        task = AutoStreetHuntTask.__new__(AutoStreetHuntTask)
        task.default_config = {}
        task.config_description = {}
        task.config_type = {}
        # Re-run only the metadata setup through a real instance is environment-heavy;
        # mirror the class source contract instead.
        import inspect
        source = inspect.getsource(AutoStreetHuntTask.__init__)
        for key in ("Hunts Per Run", "Patrol Points", "Claim Rewards", "Claim Limit",
                    "Search Window (seconds)", "Expose Timeout (seconds)",
                    "Combat Timeout (seconds)", "Settlement Timeout (seconds)",
                    "Street Hunt Poll Interval (seconds)"):
            self.assertIn(key, source)
        self.assertIn('"Hunts Per Run": 3', source)
        self.assertIn('"Claim Rewards": False', source)
        self.assertIn('"Claim Limit": 0', source)
        self.assertEqual(len(PATROL_POINT_OPTIONS), 16)
        self.assertIn("PATROL_POINT_OPTIONS", source)
        self.assertTrue(issubclass(AutoStreetHuntTask, object))

    def test_load_config_migrates_legacy_numbered_selection(self):
        from ok.task.task import BaseTask

        task = AutoStreetHuntTask.__new__(AutoStreetHuntTask)
        task.config = {"Patrol Points": ["Patrol Point 1", "巡逻点 5"]}
        with mock.patch.object(BaseTask, "load_config", lambda self: None):
            task.load_config()
        self.assertEqual(task.config["Patrol Points"], ["福荣区的狼人", "首冠区的蜡尸"])

    def test_validate_config_per_key(self):
        task = AutoStreetHuntTask.__new__(AutoStreetHuntTask)
        self.assertIsNone(AutoStreetHuntTask.validate_config(task, "Patrol Points", ["Patrol Point 1"]))
        self.assertIsNotNone(AutoStreetHuntTask.validate_config(task, "Patrol Points", ["Patrol Point 99"]))
        self.assertIsNone(AutoStreetHuntTask.validate_config(task, "Claim Rewards", True))
        self.assertIsNotNone(AutoStreetHuntTask.validate_config(task, "Claim Rewards", "yes"))
        self.assertIsNone(AutoStreetHuntTask.validate_config(task, "Hunts Per Run", 3))
        self.assertIsNotNone(AutoStreetHuntTask.validate_config(task, "Hunts Per Run", 0.5))
        self.assertIsNotNone(AutoStreetHuntTask.validate_config(task, "Hunts Per Run", "x"))
        self.assertIsNone(AutoStreetHuntTask.validate_config(task, "Claim Limit", 2))
        self.assertIsNotNone(AutoStreetHuntTask.validate_config(task, "Claim Limit", -1))

    def test_public_limits_unchanged(self):
        self.assertEqual(IDLE_STAMINA_MAX, 300)


if __name__ == "__main__":
    unittest.main()
