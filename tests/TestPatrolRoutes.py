"""Offline tests for passive key probing, route storage, validation, sharing, and settings."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src import key_state
from src.axis import keys as axis_keys
from src.patrol import routes
from src.patrol.input import held_movement
from src.patrol.routes import (
    MAX_FILE_BYTES,
    MAX_NAME_LENGTH,
    MAX_START_LENGTH,
    MAX_STEP_MS,
    MAX_STEPS,
    MAX_TOTAL_MS,
    RecordingAccumulator,
    RouteError,
    RouteExistsError,
    clean_completion_time,
    clean_name,
    clean_start,
    clean_steps,
    delete_route,
    export_document,
    export_route,
    export_route_text,
    import_route,
    list_routes,
    load_route,
    mark_completed,
    route_document,
    route_exists,
    route_segments,
    scan_routes,
    unique_route_name,
    validate_document,
    write_route,
)
from src.patrol.settings import (
    MODE_PLAYBACK,
    MODE_RECORD,
    PatrolSettings,
    parse_settings,
    validate_setting,
)


class TestPassiveKeyObservation(unittest.TestCase):
    def test_held_codes_uses_high_bit_and_is_read_only(self):
        pressed = {0x57, 0x44}
        seen = []

        def probe(code):
            seen.append(code)
            return 0x8001 if code in pressed else 0x0001

        held = key_state.held_codes((0x57, 0x41, 0x53, 0x44), probe=probe)
        self.assertEqual(held, frozenset({0x57, 0x44}))
        self.assertEqual(seen, [0x57, 0x41, 0x53, 0x44])

    def test_held_codes_raises_when_probe_unavailable(self):
        with patch.object(key_state, "_system_probe", return_value=None):
            with self.assertRaises(OSError):
                key_state.held_codes((0x57,))

    def test_axis_reminder_patch_seam_is_preserved(self):
        with patch.object(axis_keys, "_system_probe", return_value=None):
            with self.assertRaises(OSError):
                axis_keys.held_keys()
        with patch.object(
            axis_keys, "_system_probe",
            return_value=lambda code: 0x8000 if code == 0x45 else 0,
        ):
            self.assertEqual(axis_keys.held_keys(), frozenset({"e"}))

    def test_held_movement_returns_canonical_wasd_order(self):
        held = held_movement(
            probe=lambda code: 0x8000 if code in (0x44, 0x57) else 0
        )
        self.assertEqual(held, ("W", "D"))
        self.assertEqual(
            held_movement(probe=lambda code: 0), (),
        )


class TestRecordingAccumulator(unittest.TestCase):
    def test_samples_become_steps_trimming_leading_and_trailing_idle(self):
        acc = RecordingAccumulator()
        acc.sample(0.0, ())
        acc.sample(0.5, ("w",))
        acc.sample(1.0, ("w",))
        acc.sample(1.5, ())
        acc.sample(2.0, ("d",))
        self.assertEqual(
            acc.finish(2.5),
            [
                {"keys": ["W"], "ms": 1000},
                {"keys": [], "ms": 500},
                {"keys": ["D"], "ms": 500},
            ],
        )

    def test_empty_recording_returns_no_steps(self):
        acc = RecordingAccumulator()
        acc.sample(0, ())
        acc.sample(5, ())
        self.assertEqual(acc.finish(10), [])
        self.assertEqual(RecordingAccumulator().finish(10), [])

    def test_keys_are_canonicalized_and_deduplicated(self):
        acc = RecordingAccumulator()
        acc.sample(0, ("d", "w", "D"))
        acc.sample(1, ("W", "D"))
        self.assertEqual(
            acc.finish(1.5),
            [{"keys": ["W", "D"], "ms": 1500}],
        )

    def test_long_holds_and_internal_idle_split_at_max_step(self):
        acc = RecordingAccumulator()
        acc.sample(0, ("W",))
        acc.sample(6.2, ())
        acc.sample(12.5, ("D",))
        steps = acc.finish(13.0)
        self.assertEqual(
            steps,
            [
                {"keys": ["W"], "ms": 5000},
                {"keys": ["W"], "ms": 1200},
                {"keys": [], "ms": 5000},
                {"keys": [], "ms": 1300},
                {"keys": ["D"], "ms": 500},
            ],
        )

    def test_max_total_limit_caps_recording(self):
        acc = RecordingAccumulator(max_total_ms=300)
        acc.sample(0.0, ("W",))
        self.assertTrue(acc.sample(1.0, ("D",)))
        self.assertTrue(acc.limit_reached)
        steps = acc.finish(1.0)
        self.assertEqual(sum(step["ms"] for step in steps), 300)
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["keys"], ["W"])

    def test_max_steps_limit_reached_saves_only_appended_steps(self):
        acc = RecordingAccumulator(max_steps=2, max_step_ms=200, max_total_ms=5000)
        reached = False
        for index, key in enumerate(("W", "D", "A", "S")):
            reached = acc.sample(index * 0.1, (key,))
            if reached:
                break
        self.assertTrue(reached)
        self.assertTrue(acc.limit_reached)
        steps = acc.finish(0.4)
        self.assertEqual(len(steps), 2)
        self.assertEqual([step["keys"] for step in steps], [["W"], ["D"]])

    def test_zero_elapsed_and_backwards_time_do_not_create_negative_steps(self):
        acc = RecordingAccumulator()
        acc.sample(2.0, ("W",))
        acc.sample(1.0, ("D",))
        self.assertEqual(acc.finish(2.0), [])
        acc2 = RecordingAccumulator()
        acc2.sample(2.0, ("W",))
        acc2.sample(1.0, ("D",))
        self.assertEqual(acc2.finish(2.25), [{"keys": ["D"], "ms": 250}])


class TestRouteValidation(unittest.TestCase):
    def test_names_reject_unsafe_or_reserved_input(self):
        self.assertEqual(clean_name(" 采集 路线-1_a "), "采集 路线-1_a")
        for bad in (
            "", "   ", "a" * (MAX_NAME_LENGTH + 1), "bad/name", "bad\\name",
            "bad.name", "CON", "nul", "COM1", "LPT9", "line\nbreak", "a:b",
        ):
            with self.subTest(name=bad):
                with self.assertRaises(RouteError):
                    clean_name(bad)
        with self.assertRaises(RouteError):
            clean_name(123)

    def test_start_note_and_completion_time_validation(self):
        self.assertEqual(clean_start("  stand   here   face north "), "stand here face north")
        self.assertEqual(clean_start(None), "")
        with self.assertRaises(RouteError):
            clean_start("x" * (MAX_START_LENGTH + 1))
        with self.assertRaises(RouteError):
            clean_start("a\x07b")
        with self.assertRaises(RouteError):
            clean_start(5)
        self.assertEqual(clean_completion_time("2026-01-02 03:04:05"), "2026-01-02 03:04:05")
        for bad in ("2026-01-02", "2026-13-40 00:00:00", "today", 123):
            with self.subTest(time=bad):
                with self.assertRaises(RouteError):
                    clean_completion_time(bad)

    def test_steps_merge_split_canonicalize_and_keep_internal_idle(self):
        steps = clean_steps([
            {"keys": ["w"], "ms": 1000},
            {"keys": ["W"], "ms": 1200},
            {"keys": [], "ms": 300},
            {"keys": ["d", "w"], "ms": 500},
        ])
        self.assertEqual(steps, [
            {"keys": ["W"], "ms": 2200},
            {"keys": [], "ms": 300},
            {"keys": ["W", "D"], "ms": 500},
        ])
        self.assertEqual(
            route_segments(steps),
            [
                {"index": 1, "start_ms": 0, "duration_ms": 2200, "keys": ["W"]},
                {"index": 2, "start_ms": 2200, "duration_ms": 300, "keys": []},
                {"index": 3, "start_ms": 2500, "duration_ms": 500, "keys": ["W", "D"]},
            ],
        )
        long_steps = clean_steps([
            {"keys": ["W"], "ms": 4000},
            {"keys": ["W"], "ms": 4000},
        ])
        self.assertEqual(long_steps, [
            {"keys": ["W"], "ms": 4000},
            {"keys": ["W"], "ms": 4000},
        ])

    def test_steps_reject_empty_edges_bad_types_and_limits(self):
        bad_cases = [
            [],
            [{"keys": [], "ms": 100}],
            [{"keys": ["W"], "ms": 100}, {"keys": [], "ms": 100}],
            [{"keys": [], "ms": 100}, {"keys": ["W"], "ms": 100}],
            [{"keys": ["Q"], "ms": 100}],
            [{"keys": ["W"], "ms": 0}],
            [{"keys": ["W"], "ms": MAX_STEP_MS + 1}],
            [{"keys": ["W"], "ms": True}],
            [{"keys": ["W"], "ms": 1.5}],
            [{"keys": ["W"], "ms": 100, "extra": 1}],
            [{"keys": ["W"], "ms": 100}, {"keys": ["W"], "ms": 100, "extra": 1}],
            ["not a step"],
            [{"keys": ["W"], "ms": 5000}] * 37,
            [{"keys": ["W"], "ms": 5000}] * (MAX_STEPS + 1),
        ]
        for bad in bad_cases:
            with self.subTest(bad=bad[:2]):
                with self.assertRaises(RouteError):
                    clean_steps(bad)

    def test_route_document_and_strict_document_validation(self):
        document = route_document(
            "Route", [{"keys": ["W"], "ms": 1000}],
            start=" start ", last_completed="2026-01-02 03:04:05",
        )
        self.assertEqual(document["duration_ms"], 1000)
        self.assertEqual(document["start"], "start")
        self.assertEqual(document["segments"][0]["start_ms"], 0)
        self.assertEqual(
            validate_document(document, local=True, expected_name="Route"),
            document,
        )
        with self.assertRaises(RouteError):
            validate_document(document, local=False)
        mutations = []
        for field, value in (
            ("version", 2),
            ("version", True),
            ("name", "Other"),
            ("duration_ms", 999),
            ("duration_ms", True),
            ("segments", []),
            ("steps", [{"keys": ["W"], "ms": 999}]),
            ("start", "x" * (MAX_START_LENGTH + 1)),
            ("last_completed", "yesterday"),
            ("screenshot", "a.png"),
            ("local_path", "C:/secret"),
        ):
            mutated = dict(document)
            mutated[field] = value
            mutations.append(mutated)
        for mutated in mutations:
            with self.subTest(field=mutated, mutated=mutated):
                with self.assertRaises(RouteError):
                    validate_document(mutated, local=True, expected_name="Route")
        missing = dict(document)
        del missing["segments"]
        with self.assertRaises(RouteError):
            validate_document(missing, local=True)


class TestRouteStorageAndSharing(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name) / "routes"

    def tearDown(self):
        self.temp.cleanup()

    def test_write_load_list_and_scan_routes(self):
        steps = [
            {"keys": ["W"], "ms": 1000},
            {"keys": ["W", "D"], "ms": 500},
        ]
        written = write_route(
            self.folder, "City Loop", steps, start="corner by fountain",
        )
        self.assertEqual(written["name"], "City Loop")
        self.assertEqual(written["duration_ms"], 1500)
        self.assertEqual(
            load_route(self.folder, "City Loop"), written,
        )
        self.assertEqual(route_exists(self.folder, "City Loop"), True)
        self.assertEqual(route_exists(self.folder, "city loop"), True)
        self.assertEqual(route_exists(self.folder, "missing"), False)
        summaries, errors = scan_routes(self.folder)
        self.assertEqual(errors, [])
        self.assertEqual(len(summaries), 1)
        self.assertEqual(summaries[0]["name"], "City Loop")
        self.assertEqual(summaries[0]["segment_count"], 2)
        self.assertEqual(summaries[0]["start"], "corner by fountain")
        self.assertEqual(summaries[0]["last_completed"], "")
        self.assertEqual(list_routes(self.folder), summaries)
        # No temporary files remain.
        self.assertEqual(
            sorted(path.name for path in self.folder.iterdir()),
            ["City Loop.json"],
        )

    def test_duplicate_name_never_overwrites_existing_route(self):
        write_route(self.folder, "Dup", [{"keys": ["W"], "ms": 1000}], start="keep")
        original = (self.folder / "Dup.json").read_bytes()
        with self.assertRaises(RouteExistsError):
            write_route(self.folder, "Dup", [{"keys": ["D"], "ms": 2000}])
        with self.assertRaises(RouteExistsError):
            write_route(self.folder, "dup", [{"keys": ["D"], "ms": 2000}])
        self.assertEqual((self.folder / "Dup.json").read_bytes(), original)
        self.assertEqual(load_route(self.folder, "Dup")["steps"], [{"keys": ["W"], "ms": 1000}])
        with self.assertRaises(RouteError):
            load_route(self.folder, "dup")

    def test_route_name_used_as_stem_cannot_escape_directory(self):
        write_route(self.folder, "Safe", [{"keys": ["W"], "ms": 100}])
        for bad in ("../Safe", "sub/Safe", "Safe.json", "..", "CON"):
            with self.subTest(name=bad):
                with self.assertRaises(RouteError):
                    load_route(self.folder, bad)
                with self.assertRaises(RouteError):
                    write_route(self.folder, bad, [{"keys": ["W"], "ms": 100}])

    def test_mark_completed_updates_only_local_timestamp(self):
        write_route(
            self.folder, "Done", [{"keys": ["W"], "ms": 1000}], start="north gate",
        )
        updated = mark_completed(
            self.folder, "Done", when="2026-05-06 07:08:09",
        )
        self.assertEqual(updated["last_completed"], "2026-05-06 07:08:09")
        self.assertEqual(updated["steps"], [{"keys": ["W"], "ms": 1000}])
        self.assertEqual(updated["start"], "north gate")
        self.assertEqual(
            load_route(self.folder, "Done")["last_completed"],
            "2026-05-06 07:08:09",
        )
        with self.assertRaises(RouteError):
            mark_completed(self.folder, "missing", when="2026-05-06 07:08:09")
        with self.assertRaises(RouteError):
            mark_completed(self.folder, "Done", when="bad")
        self.assertEqual(load_route(self.folder, "Done")["last_completed"], "2026-05-06 07:08:09")

    def test_delete_route_and_remove_selected(self):
        for name in ("A", "B", "C"):
            write_route(self.folder, name, [{"keys": ["W"], "ms": 100}])
        self.assertTrue(delete_route(self.folder, "B"))
        self.assertFalse(delete_route(self.folder, "B"))
        self.assertEqual([item["name"] for item in list_routes(self.folder)], ["A", "C"])
        with self.assertRaises(RouteError):
            delete_route(self.folder, "../A")

    def test_corrupt_and_unreadable_files_are_reported_and_left_untouched(self):
        write_route(self.folder, "Good", [{"keys": ["W"], "ms": 100}])
        (self.folder / "Broken.json").write_text("{broken", encoding="utf-8")
        (self.folder / "Wrong.json").write_text(
            json.dumps({"version": 1, "name": "Wrong", "duration_ms": 1,
                        "steps": [{"keys": ["W"], "ms": 1}], "segments": []}),
            encoding="utf-8",
        )
        (self.folder / "bad!name.json").write_text("{}", encoding="utf-8")
        (self.folder / ".hidden.json").write_text("{}", encoding="utf-8")
        summaries, errors = scan_routes(self.folder)
        self.assertEqual([item["name"] for item in summaries], ["Good"])
        self.assertEqual(len(errors), 3)
        self.assertEqual((self.folder / "Broken.json").read_text(encoding="utf-8"), "{broken")
        with self.assertRaises(RouteError):
            load_route(self.folder, "Broken")

    def test_oversized_route_file_rejected(self):
        self.folder.mkdir(parents=True)
        (self.folder / "Huge.json").write_bytes(b"{" + b" " * (MAX_FILE_BYTES + 5) + b"}")
        with self.assertRaises(RouteError):
            load_route(self.folder, "Huge")

    def test_export_contains_only_directions_durations_segments_and_start(self):
        write_route(
            self.folder, "Share Me",
            [{"keys": ["W"], "ms": 1000}, {"keys": ["D"], "ms": 500}],
            start="near bridge",
        )
        mark_completed(self.folder, "Share Me", when="2026-02-03 04:05:06")
        exported_text = export_route(self.folder, "Share Me")
        exported = json.loads(exported_text)
        self.assertEqual(
            set(exported), {"version", "name", "duration_ms", "steps", "segments", "start"},
        )
        self.assertNotIn("last_completed", exported)
        self.assertNotIn("last_completed", exported_text)
        self.assertNotIn("2026-02-03", exported_text)
        self.assertEqual(exported["start"], "near bridge")
        self.assertEqual(exported["steps"], [
            {"keys": ["W"], "ms": 1000}, {"keys": ["D"], "ms": 500},
        ])
        self.assertEqual(len(exported["segments"]), 2)
        for step in exported["steps"]:
            self.assertEqual(set(step), {"keys", "ms"})
        # Unknown local-only fields supplied by a caller are stripped.
        hostile = dict(exported)
        hostile.update({
            "last_completed": "2026-02-03 04:05:06",
            "images": ["minimap.png"], "screenshot": "secret.png",
            "local_path": "C:/private/routes", "secrets": {"token": "abc"},
        })
        clean = export_document(hostile)
        serialized = json.dumps(clean, ensure_ascii=False)
        for forbidden in (
            "last_completed", "images", "minimap", "screenshot", "local_path",
            "C:/private", "secret", "token", "2026-02-03",
        ):
            self.assertNotIn(forbidden, serialized)

    def test_import_roundtrip_rejects_duplicates_and_private_fields(self):
        write_route(
            self.folder, "Source", [{"keys": ["W"], "ms": 1000}], start="start note",
        )
        mark_completed(self.folder, "Source", when="2026-02-03 04:05:06")
        share_text = export_route(self.folder, "Source")
        other = Path(self.temp.name) / "other"
        imported = import_route(other, share_text)
        self.assertEqual(imported["name"], "Source")
        self.assertEqual(imported.get("start"), "start note")
        self.assertNotIn("last_completed", imported)
        self.assertEqual(load_route(other, "Source"), imported)
        original = (other / "Source.json").read_bytes()
        with self.assertRaises(RouteExistsError):
            import_route(other, share_text)
        self.assertEqual((other / "Source.json").read_bytes(), original)
        # Optional rename imports without overwriting.
        renamed = import_route(other, share_text, name="Copy")
        self.assertEqual(renamed["name"], "Copy")
        self.assertEqual(renamed["steps"], imported["steps"])

        local_doc = load_route(self.folder, "Source")
        with self.assertRaises(RouteError):
            import_route(other, json.dumps(local_doc))
        hostile = json.loads(share_text)
        hostile["images"] = ["map.png"]
        with self.assertRaises(RouteError):
            import_route(other, json.dumps(hostile))
        with self.assertRaises(RouteError):
            import_route(other, "{not json")
        with self.assertRaises(RouteError):
            import_route(other, b"x" * (MAX_FILE_BYTES + 1))
        with self.assertRaises(RouteError):
            import_route(other, 123)
        with self.assertRaises(RouteError):
            import_route(other, share_text, name="CON")

    def test_unique_route_name_adds_bounded_suffix(self):
        base = "Route 20261228-094324"
        folder = self.folder
        self.assertEqual(unique_route_name(folder, base), base)
        write_route(folder, base, [{"keys": ["W"], "ms": 100}])
        self.assertEqual(unique_route_name(folder, base), base + "-2")
        write_route(folder, base + "-2", [{"keys": ["W"], "ms": 100}])
        self.assertEqual(unique_route_name(folder, base), base + "-3")
        long_name = "a" * MAX_NAME_LENGTH
        write_route(folder, long_name, [{"keys": ["W"], "ms": 100}])
        candidate = unique_route_name(folder, long_name)
        self.assertLessEqual(len(candidate), MAX_NAME_LENGTH)
        self.assertTrue(candidate.endswith("-2"))
        self.assertEqual(clean_name(candidate), candidate)


class TestPatrolSettings(unittest.TestCase):
    def test_default_and_full_parse(self):
        self.assertEqual(parse_settings({}), PatrolSettings())
        parsed = parse_settings({
            "Mode": MODE_RECORD,
            "Routes": ["A", "Route B"],
            "Rounds": 3,
            "Start Segment": 2,
            "Record Name": "  My Route  ",
            "Start Note": "  face   north ",
            "Fight When Attacked": False,
            "Combat Timeout (seconds)": 30,
        })
        self.assertEqual(parsed, PatrolSettings(
            mode=MODE_RECORD,
            routes=("A", "Route B"),
            rounds=3,
            start_segment=2,
            record_name="My Route",
            start_note="face north",
            fight_when_attacked=False,
            combat_timeout=30,
        ))

    def test_validate_setting_accepts_and_rejects_boundaries(self):
        valid = {
            "Mode": [MODE_PLAYBACK, MODE_RECORD],
            "Routes": [[], ["A"], ["采集 路线", "B-2"]],
            "Rounds": [1, 99],
            "Start Segment": [0, 999],
            "Record Name": ["", "A", "My Route 1"],
            "Start Note": ["", "here", "x" * MAX_START_LENGTH],
            "Fight When Attacked": [True, False],
            "Combat Timeout (seconds)": [10, 900],
        }
        for key, values in valid.items():
            for value in values:
                self.assertIsNone(validate_setting(key, value), (key, value))
        invalid = {
            "Mode": ["playback", "", None],
            "Routes": ["A", [1], ["bad/name"], ["A", "a"], None],
            "Rounds": [0, 100, True, 1.5, "1"],
            "Start Segment": [-1, 1000, True, "0"],
            "Record Name": ["bad/name", "CON", "x" * 33, 5],
            "Start Note": ["x" * (MAX_START_LENGTH + 1), "a\nb", 5],
            "Fight When Attacked": [1, 0, "true"],
            "Combat Timeout (seconds)": [9, 901, True, "180"],
        }
        for key, values in invalid.items():
            for value in values:
                self.assertIsInstance(validate_setting(key, value), str, (key, value))
        self.assertIsNone(validate_setting("Unknown Key", object()))
        with self.assertRaises(ValueError):
            parse_settings({"Routes": ["Dup", "dup"]})
        with self.assertRaises(ValueError):
            parse_settings({"Rounds": 0})
        with self.assertRaises(ValueError):
            parse_settings({"Mode": "Other"})


if __name__ == "__main__":
    unittest.main()
