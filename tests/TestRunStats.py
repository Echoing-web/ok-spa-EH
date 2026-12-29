"""Tests for the read-only run statistics store, aggregation and page rows."""

import csv
import io
import json
import os
import subprocess
import sys
import textwrap
import unittest
from unittest import mock
from pathlib import Path
from tempfile import TemporaryDirectory

from ok.task.exceptions import TaskDisabledException

from src import run_stats
from src.run_stats_page import UNKNOWN, display_rows


class RunRecordTest(unittest.TestCase):
    def test_payload_carries_known_and_unknown_amounts(self):
        record = run_stats.RunRecord(task="Auto Training", task_id="m.AutoTrainingTask",
                                     scope="Category/Dungeon", mode="Fixed Number of Runs",
                                     started_ts=1000.0)
        record.add_consumption("stamina", 30)
        record.add_consumption("item", None)
        record.add_income("reward", 2)
        record.add_settled(2, "training_reward")
        record.mark_unknown("income.points")
        payload = record.payload(run_stats.RESULT_COMPLETED, ended_ts=1060.0)

        self.assertEqual(payload["duration_s"], 60.0)
        self.assertEqual(payload["consumption"], {"item": None, "stamina": 30.0})
        self.assertEqual(payload["income"], {"reward": 2.0})
        self.assertEqual(payload["settled"], 2)
        self.assertEqual(payload["settled_kinds"], {"training_reward": 2})
        self.assertIn("consumption.item", payload["unknown"])
        self.assertIn("income.points", payload["unknown"])
        self.assertEqual(payload["result"], "completed")
        self.assertTrue(payload["run_id"])

    def test_unknown_amount_is_sticky(self):
        record = run_stats.RunRecord(task="T")
        record.add_income("reward", None)
        record.add_income("reward", 5)
        self.assertIsNone(record.income["reward"])

    def test_non_numeric_amounts_are_rejected_as_unknown(self):
        record = run_stats.RunRecord(task="T")
        record.add_consumption("stamina", "12")
        record.add_consumption("stamina", True)
        self.assertIsNone(record.consumption["stamina"])

    def test_labels_drop_paths_and_ids(self):
        record = run_stats.RunRecord(task="C:\\Users\\alice\\ok-spa\\x", scope="/home/a/b")
        self.assertNotIn("\\", record.task)
        self.assertNotIn("alice", record.task)
        self.assertNotIn("/", record.scope)


class RunStatsStoreTest(unittest.TestCase):
    def setUp(self):
        self._temp = TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.dir = Path(self._temp.name)

    def test_append_and_read_roundtrip(self):
        store = run_stats.RunStatsStore(self.dir)
        record = run_stats.RunRecord(task="Auto Hotel", started_ts=10.0)
        self.assertTrue(store.append(record.payload(run_stats.RESULT_COMPLETED, ended_ts=20.0)))
        self.assertEqual(len(store.records()), 1)
        self.assertEqual(store.records()[0]["task"], "Auto Hotel")

    def test_missing_folder_is_created_on_write(self):
        store = run_stats.RunStatsStore(self.dir / "deep" / "nested")
        self.assertEqual(store.records(), [])
        self.assertTrue(store.append({"task": "x"}))
        self.assertTrue(store.path.is_file())

    def test_corrupt_file_is_quarantined_not_raised(self):
        store = run_stats.RunStatsStore(self.dir)
        store.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(store.records(), [])
        backups = list(self.dir.glob("runs.corrupt-*.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "{not json")
        self.assertTrue(store.append({"task": "after"}))

    def test_unwritable_store_returns_false_and_does_not_raise(self):
        target = self.dir / "blocked"
        target.write_text("", encoding="utf-8")
        store = run_stats.RunStatsStore(target)  # a file where a folder belongs
        self.assertEqual(store.records(), [])
        self.assertFalse(store.append({"task": "x"}))

    def test_record_cap_keeps_newest(self):
        store = run_stats.RunStatsStore(self.dir, max_records=3)
        for index in range(6):
            store.append({"task": f"t{index}"})
        self.assertEqual([row["task"] for row in store.records()], ["t3", "t4", "t5"])


class SummariseTest(unittest.TestCase):
    def test_groups_by_task_and_scope(self):
        records = [
            {"task": "Auto Training", "scope": "A/B", "result": "completed",
             "duration_s": 100.0, "settled": 2, "consumption": {"stamina": 30},
             "income": {"reward": 1}, "unknown": []},
            {"task": "Auto Training", "scope": "A/B", "result": "failed",
             "duration_s": 50.0, "settled": 0, "consumption": {"stamina": 0},
             "income": {}, "unknown": ["income.reward"]},
            {"task": "Auto Hotel", "scope": "lowest", "result": "completed",
             "duration_s": 20.0, "settled": 0, "consumption": {},
             "income": {"rooms": 4}, "unknown": []},
        ]
        rows = run_stats.summarise(records)
        self.assertEqual(len(rows), 2)
        grouped = {row["scope"]: row for row in rows}
        training = grouped["A/B"]
        self.assertEqual(training["runs"], 2)
        self.assertEqual(training["completed"], 1)
        self.assertEqual(training["failed"], 1)
        self.assertEqual(training["duration_total_s"], 150.0)
        self.assertEqual(training["avg_duration_s"], 75.0)
        self.assertEqual(training["settled"], 2)
        self.assertEqual(training["consumption"], {"stamina": 30.0})
        self.assertEqual(training["unknown"], ["income.reward"])
        self.assertEqual(grouped["lowest"]["income"], {"rooms": 4.0})

    def test_unknown_total_stays_unknown(self):
        records = [
            {"task": "T", "scope": "s", "result": "completed", "duration_s": 10.0,
             "consumption": {"stamina": 10}},
            {"task": "T", "scope": "s", "result": "completed", "duration_s": 10.0,
             "consumption": {"stamina": None}},
        ]
        rows = run_stats.summarise(records)
        self.assertIsNone(rows[0]["consumption"]["stamina"])

    def test_missing_duration_does_not_fake_an_average(self):
        rows = run_stats.summarise([
            {"task": "T", "scope": "s", "result": "stopped", "duration_s": None},
        ])
        self.assertIsNone(rows[0]["avg_duration_s"])
        self.assertEqual(rows[0]["duration_known_runs"], 0)


class CsvTest(unittest.TestCase):
    def test_csv_marks_unknown_and_omits_private_fields(self):
        text = run_stats.csv_text([
            {"run_id": "1", "task": "Auto Training", "scope": "A/B", "mode": "m",
             "result": "completed", "started_at": "2026-01-01T00:00:00",
             "ended_at": "2026-01-01T00:01:00", "duration_s": 60.0, "settled": 1,
             "consumption": {"stamina": None}, "income": {}, "unknown": ["consumption.stamina"],
             "uid": "123456789", "account": "someone", "path": "C:/Users/alice"},
        ])
        rows = list(csv.reader(io.StringIO(text)))
        self.assertEqual(rows[0], list(run_stats.CSV_COLUMNS))
        self.assertEqual(len(rows), 2)
        self.assertIn("unknown", rows[1][0 + 9])
        for private in ("123456789", "someone", "alice"):
            self.assertNotIn(private, text)

    def test_export_writes_a_file_and_tolerates_a_bad_folder(self):
        with TemporaryDirectory() as temp:
            target = run_stats.export_csv([{"task": "T"}], Path(temp) / "out.csv")
            self.assertIsNotNone(target)
            self.assertTrue(target.is_file())
            blocked = Path(temp) / "afile"
            blocked.write_text("", encoding="utf-8")
            self.assertIsNone(run_stats.export_csv([{"task": "T"}], blocked / "out.csv"))


class _DemoTask(run_stats.RunStatsMixin):
    name = "Demo Task"

    def __init__(self, store, behaviour):
        self.run_stats_store = store
        self.behaviour = behaviour
        self.seen = None

    def run_scope(self):
        return "demo/scope"

    def run_mode(self):
        return "demo-mode"

    def run(self):
        self.seen = self.run_stats
        if self.behaviour == "raise":
            raise RuntimeError("boom")
        if self.behaviour == "stop":
            raise TaskDisabledException()
        if self.behaviour == "false":
            self.record_settled(1, "activity_reward")
            return False
        self.record_settled(2, "activity_reward")
        return True


class _EstateBase(run_stats.RunStatsMixin):
    """Stand-in for ``AutoEstateTask``: records income of its own step."""

    name = "Estate Step"

    def __init__(self, store):
        self.run_stats_store = store

    def run_scope(self):
        return "estate/scope"

    def run(self):
        self.record_income("estate", 3)
        return True


class _DailyChild(_EstateBase):
    """Stand-in for ``AutoDailyTask``: calls ``super().run()`` on purpose."""

    name = "Daily Plan"

    def run(self):
        self.record_settled(1, "training_reward")
        return super().run()


class _TriggerBase:
    """Stand-in for ok's TriggerTask so isinstance() can be exercised."""


class _TriggerDemo(_TriggerBase, run_stats.RunStatsMixin):
    name = "Trigger"

    def __init__(self, store):
        self.run_stats_store = store

    def run(self):
        return True


class MixinTest(unittest.TestCase):
    def setUp(self):
        self._temp = TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.store = run_stats.RunStatsStore(Path(self._temp.name))

    def test_completed_run_records_scope_and_settlement(self):
        task = _DemoTask(self.store, "ok")
        self.assertTrue(task.run())
        record = self.store.records()[0]
        self.assertEqual(record["result"], "completed")
        self.assertEqual(record["scope"], "demo/scope")
        self.assertEqual(record["mode"], "demo-mode")
        self.assertEqual(record["settled"], 2)
        self.assertIsNone(task.run_stats)
        self.assertIsNotNone(task.seen)

    def test_returning_false_is_a_failure_result(self):
        _DemoTask(self.store, "false").run()
        self.assertEqual(self.store.records()[0]["result"], "failed")

    def test_exception_keeps_the_partial_record(self):
        with self.assertRaises(RuntimeError):
            _DemoTask(self.store, "raise").run()
        self.assertEqual(self.store.records()[0]["result"], "failed")

    def test_disabled_task_is_recorded_as_stopped(self):
        with self.assertRaises(TaskDisabledException):
            _DemoTask(self.store, "stop").run()
        self.assertEqual(self.store.records()[0]["result"], "stopped")

    def test_store_failure_never_breaks_the_run(self):
        blocker = Path(self._temp.name) / "blocked"
        blocker.write_text("", encoding="utf-8")
        task = _DemoTask(run_stats.RunStatsStore(blocker), "ok")
        self.assertTrue(task.run())  # a bad store must not raise into the task

    def test_trigger_run_is_not_recorded(self):
        with mock.patch.object(run_stats, "TriggerTask", _TriggerBase):
            self.assertTrue(_TriggerDemo(self.store).run())
        self.assertEqual(self.store.records(), [])

    def test_page_rows_show_unknown_as_dash(self):
        rows = display_rows([
            {"task": "T", "scope": "", "result": "completed", "duration_s": None,
             "settled": 0, "consumption": {"stamina": None}, "income": {},
             "unknown": ["consumption.stamina"]},
        ])
        self.assertEqual(rows[0][1], UNKNOWN)
        self.assertEqual(rows[0][6], UNKNOWN)
        self.assertIn("stamina: —", rows[0][8])
        self.assertEqual(rows[0][10], "consumption.stamina")

    def test_nested_super_run_writes_exactly_one_row(self):
        task = _DailyChild(self.store)
        self.assertTrue(task.run())
        records = self.store.records()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["task"], "Daily Plan")
        # The outer record keeps the settlement and the inner income.
        self.assertEqual(records[0]["settled"], 1)
        self.assertEqual(records[0]["income"], {"estate": 3.0})
        self.assertEqual(records[0]["result"], "completed")
        self.assertIsNone(task.run_stats)

    def test_undecodable_file_is_quarantined_before_any_write(self):
        path = Path(self._temp.name) / "runs.json"
        raw = "坏".encode("gbk")
        path.write_bytes(raw)
        store = run_stats.RunStatsStore(Path(self._temp.name))
        self.assertEqual(store.records(), [])
        corrupt = list(Path(self._temp.name).glob("runs.corrupt-*.json"))
        self.assertEqual(len(corrupt), 1)
        # The original bytes survive in the quarantine copy, never overwritten.
        self.assertEqual(corrupt[0].read_bytes(), raw)
        self.assertTrue(store.append({"task": "T"}))
        self.assertEqual([row["task"] for row in store.records()], ["T"])

    def test_bom_file_is_read_not_quarantined(self):
        path = Path(self._temp.name) / "runs.json"
        path.write_text(json.dumps({"version": 1, "runs": [{"task": "T"}]}), encoding="utf-8-sig")
        self.assertEqual(len(run_stats.RunStatsStore(Path(self._temp.name)).records()), 1)
        self.assertEqual(list(Path(self._temp.name).glob("runs.corrupt-*.json")), [])

    def test_csv_escapes_formula_cells_and_keeps_a_bom(self):
        text = run_stats.csv_text([{"task": "=cmd|' /C calc'!A0", "scope": "+1",
                                    "result": "completed"}])
        rows = list(csv.reader(io.StringIO(text)))
        self.assertEqual(rows[1][1], "'=cmd|' /C calc'!A0")
        self.assertEqual(rows[1][2], "'+1")
        target = run_stats.export_csv([{"task": "T"}], Path(self._temp.name) / "x.csv")
        self.assertTrue(target.read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_page_rows_show_unknown_when_nothing_was_recorded(self):
        rows = display_rows([{"task": "T", "scope": "", "result": "completed",
                              "duration_s": 1.0, "settled": 0, "consumption": {},
                              "income": {}, "unknown": []}])
        self.assertEqual(rows[0][8], UNKNOWN)
        self.assertEqual(rows[0][9], UNKNOWN)

    def test_claim_task_records_confirmed_claims_before_a_failure(self):
        from src.tasks import AutoCoffeeTask as module

        task = module.AutoCoffeeTask(mock.Mock(), None)
        task.config = {**task.default_config, "Reward Claim Limit": 2}
        task.run_stats_store = self.store
        task.info_set = mock.Mock()
        task.log_warning = mock.Mock()
        task.capture_failure = mock.Mock()
        task.log_info = mock.Mock()
        with mock.patch.object(module, "record_diagnostic"), \
                mock.patch.object(module, "ClaimBudget") as budget, \
                mock.patch.object(module, "ensure_ready",
                                  side_effect=module.NavigationError("nope")):
            budget.return_value.confirmed = 2
            budget.return_value.limit = 2
            budget.return_value.with_pending.side_effect = lambda message: message
            self.assertFalse(task.run())
        record = self.store.records()[0]
        self.assertEqual(record["result"], "failed")
        self.assertEqual(record["settled"], 2)


class TaskIntegrationTest(unittest.TestCase):
    def test_scope_descriptions_exist_on_shipped_tasks(self):
        from src.tasks.AutoCoffeeTask import AutoCoffeeTask
        from src.tasks.AutoHotelTask import AutoHotelTask
        from src.tasks.AutoTrainingTask import AutoTrainingTask

        for task in (AutoCoffeeTask, AutoHotelTask, AutoTrainingTask):
            self.assertTrue(callable(getattr(task, "run_scope", None)))
            self.assertTrue(callable(getattr(task, "run_mode", None)))
        self.assertIsInstance(AutoTrainingTask.run, object)


class RunStatsPageTest(unittest.TestCase):
    def test_page_builds_and_refreshes_offscreen(self):
        # The page is a custom tab created at app startup; constructing it used
        # to pass the action bar as the Button icon and crash the main window.
        # Run Qt in a child process: ok-script's theme singleton cannot be
        # rebuilt in-process after the QApplication is destroyed.
        script = textwrap.dedent("""\
            import tempfile
            from pathlib import Path
            from PySide6.QtWidgets import QApplication
            from src import run_stats
            from src.run_stats_page import RunStatsPage

            app = QApplication([])
            store = run_stats.RunStatsStore(Path(tempfile.mkdtemp()))
            page = RunStatsPage(store=store)
            try:
                assert page.refresh_button.parent() is page.status.parent()
                assert page.refresh_button.text(), 'refresh button has no text'
                assert page.export_button.text(), 'export button has no text'
                page.refresh()
                assert page.table.rowCount() == 0, page.table.rowCount()
                assert page.status.text(), 'status stays empty'
                assert page.detail_export_button.text(), 'detail export button has no text'
                page.refresh()
                assert page.detail_table.rowCount() == 0, page.detail_table.rowCount()
                record = run_stats.RunRecord(task="Auto Training", scope="A/B",
                                             started_ts=1.0)
                record.add_detail("training_dungeon", "A/B", count=2,
                                  unit="runs", seconds=None)
                assert store.append(record.payload(run_stats.RESULT_COMPLETED, ended_ts=2.0))
                page.refresh()
                assert page.table.rowCount() == 1, page.table.rowCount()
                assert page.table.item(0, 0).text() == "Auto Training"
                assert page.detail_table.rowCount() == 1, page.detail_table.rowCount()
                assert page.detail_table.item(0, 3).text() == "A/B"
                assert page.detail_table.item(0, 6).text() == "—"
                target = page.export_details()
                assert target is not None and Path(target).is_file(), 'detail export failed'
            finally:
                page.deleteLater()
                app.processEvents()
        """)
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()


class RunDetailsTest(unittest.TestCase):
    def test_record_detail_rows_keep_known_values_and_unknown_as_none(self):
        record = run_stats.RunRecord(task="Auto Training", task_id="m.AutoTrainingTask",
                                     started_ts=1000.0)
        record.add_detail("training_dungeon", "Category/Dungeon", count=2,
                          unit="runs", seconds=12.5, ts=1001.0)
        record.add_detail("training_material", "Category/Dungeon", count="bad",
                          unit="items", seconds=-1, ts=1002.0)
        payload = record.payload(run_stats.RESULT_COMPLETED, ended_ts=1010.0)
        details = payload["details"]
        self.assertEqual(len(details), 2)
        self.assertEqual(details[0]["kind"], "training_dungeon")
        self.assertEqual(details[0]["name"], "Category/Dungeon")
        self.assertEqual(details[0]["count"], 2.0)
        self.assertEqual(details[0]["seconds"], 12.5)
        self.assertEqual(details[0]["unit"], "runs")
        self.assertEqual(details[0]["task"], "Auto Training")
        self.assertIsNone(details[1]["count"])
        self.assertIsNone(details[1]["seconds"])
        self.assertIn("T", details[0]["time"])

    def test_detail_labels_drop_private_paths_and_account_fields(self):
        record = run_stats.RunRecord(task="Auto Hotel")
        record.add_detail(
            "hotel_room", "C:\\Users\\alice\\ok-spa\\room",
            count=1, unit="rooms", seconds=5,
        )
        row = record.payload(run_stats.RESULT_COMPLETED)["details"][0]
        text = json.dumps(row, ensure_ascii=False)
        self.assertNotIn("\\", text)
        self.assertNotIn("alice", text)
        self.assertNotIn("uid", text)
        self.assertNotIn("account", text)

    def test_recent_details_keeps_the_newest_five_hundred(self):
        records = [
            {"task": "T", "details": [
                {"time": f"2026-01-01T00:00:{i % 60:02d}", "kind": "hotel_room",
                 "name": f"room-{i}", "count": 1, "unit": "rooms", "seconds": i}
                for i in range(400)
            ]},
            {"task": "T", "details": [
                {"time": f"2026-01-02T00:00:{i % 60:02d}", "kind": "training_dungeon",
                 "name": f"dungeon-{i}", "count": 1, "unit": "runs", "seconds": None}
                for i in range(300)
            ]},
        ]
        rows = run_stats.recent_details(records)
        self.assertEqual(len(rows), 500)
        self.assertEqual(rows[0]["name"], "room-200")
        self.assertEqual(rows[-1]["name"], "dungeon-299")
        self.assertIsNone(rows[-1]["seconds"])
        self.assertEqual([r["name"] for r in run_stats.recent_details(records, limit=2)],
                         ["dungeon-298", "dungeon-299"])

    def test_detail_csv_marks_unknown_and_escapes_formulas(self):
        text = run_stats.detail_csv_text([
            {"time": "2026-01-01T00:00:00+08:00", "task": "T",
             "kind": "hotel_room", "name": "=cmd|x", "count": None,
             "unit": "rooms", "seconds": None, "uid": "123", "path": "C:/a"},
        ])
        rows = list(csv.reader(io.StringIO(text)))
        self.assertEqual(rows[0], list(run_stats.DETAIL_CSV_COLUMNS))
        self.assertEqual(rows[1][3], "'=cmd|x")
        self.assertEqual(rows[1][4], "unknown")
        self.assertEqual(rows[1][6], "unknown")
        self.assertNotIn("123", text)
        self.assertNotIn("C:/a", text)

    def test_detail_export_tolerates_bad_folder(self):
        with TemporaryDirectory() as temp:
            target = run_stats.export_detail_csv(
                [{"kind": "hotel_room", "name": "1/3"}],
                Path(temp) / "details.csv",
            )
            self.assertIsNotNone(target)
            self.assertTrue(target.read_bytes().startswith(b"\xef\xbb\xbf"))
            blocked = Path(temp) / "blocked"
            blocked.write_text("", encoding="utf-8")
            self.assertIsNone(
                run_stats.export_detail_csv([], blocked / "details.csv")
            )


class _DetailTask(run_stats.RunStatsMixin):
    name = "Detail Task"

    def __init__(self, store, behaviour="ok"):
        self.run_stats_store = store
        self.behaviour = behaviour

    def run(self):
        self.record_detail("training_dungeon", "Cat/Dungeon", count=2,
                           unit="runs", seconds=9.5)
        if self.behaviour == "false":
            return False
        if self.behaviour == "raise":
            raise RuntimeError("boom")
        if self.behaviour == "stop":
            raise TaskDisabledException()
        return True


class DetailMixinTest(unittest.TestCase):
    def setUp(self):
        self._temp = TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.store = run_stats.RunStatsStore(Path(self._temp.name))

    def test_details_are_persisted_for_completed_failed_and_stopped_runs(self):
        for behaviour, expected in (("ok", "completed"), ("false", "failed"),
                                    ("raise", "failed"), ("stop", "stopped")):
            with self.subTest(behaviour=behaviour):
                store = run_stats.RunStatsStore(Path(self._temp.name) / behaviour)
                task = _DetailTask(store, behaviour)
                if behaviour in ("raise", "stop"):
                    with self.assertRaises(Exception):
                        task.run()
                else:
                    task.run()
                record = store.records()[0]
                self.assertEqual(record["result"], expected)
                self.assertEqual(len(record["details"]), 1)
                self.assertEqual(record["details"][0]["name"], "Cat/Dungeon")
                self.assertEqual(record["details"][0]["seconds"], 9.5)

    def test_detail_store_failure_never_breaks_the_task(self):
        blocker = Path(self._temp.name) / "blocked"
        blocker.write_text("", encoding="utf-8")
        task = _DetailTask(run_stats.RunStatsStore(blocker), "ok")
        self.assertTrue(task.run())


class TrainingDetailRowsTest(unittest.TestCase):
    def test_standalone_training_records_dungeon_and_unknown_materials(self):
        from types import SimpleNamespace
        from src.training import TrainingReport, record_training_details

        rows = []

        class Task:
            def record_detail(self, kind, name, **kwargs):
                rows.append((kind, name, kwargs))

        report = TrainingReport(
            outcome="partial", mode="fixed", dungeon="Cat/Dungeon",
            confirmed_runs=2, confirmed_points=60, elapsed_seconds=12.5,
        )
        record_training_details(Task(), report)
        self.assertEqual([r[0] for r in rows],
                         ["training_dungeon", "training_material"])
        self.assertEqual(rows[0][1], "Cat/Dungeon")
        self.assertEqual(rows[0][2], {"count": 2, "unit": "runs", "seconds": 12.5})
        self.assertEqual(rows[1][2], {"count": None, "unit": "items"})

    def test_queue_training_records_one_dungeon_row_per_confirmed_entry(self):
        from src.training import record_training_details
        from src.training_queue import TrainingQueueReport

        rows = []

        class Task:
            def record_detail(self, kind, name, **kwargs):
                rows.append((kind, name, kwargs))

        report = TrainingQueueReport(
            outcome="partial", mode="queue", returned_home=True,
            queue_items=[
                {"category": "A", "dungeon": "D1", "confirmed_runs": 1,
                 "seconds": 4.0, "outcome": "completed"},
                {"category": "B", "dungeon": "D2", "confirmed_runs": 0,
                 "seconds": None, "outcome": "failed"},
            ],
        )
        record_training_details(Task(), report)
        dungeons = [r for r in rows if r[0] == "training_dungeon"]
        materials = [r for r in rows if r[0] == "training_material"]
        self.assertEqual([(r[1], r[2]) for r in dungeons], [
            ("A/D1", {"count": 1, "unit": "runs", "seconds": 4.0}),
            ("B/D2", {"count": 0, "unit": "runs", "seconds": None}),
        ])
        self.assertEqual(len(materials), 2)
        self.assertTrue(all(m[2] == {"count": None, "unit": "items"} for m in materials))


class HotelDetailRowsTest(unittest.TestCase):
    def test_hotel_engine_timing_tracks_room_door_renew_and_stamina(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from src.hotel.engine import HotelEngine

        clock = SimpleNamespace(now=100.0)
        session = SimpleNamespace(
            task=Mock(), now=lambda: clock.now, log=Mock(), _ensure_running=Mock(),
        )
        engine = HotelEngine(session, clock=lambda: clock.now)
        engine._timing_start_room((1, 3))
        clock.now = 110.0
        engine._timing_start_door()
        clock.now = 112.0
        engine._timing_pause_door(clock.now)
        engine._timing_start_renew()
        clock.now = 115.0
        engine._timing_pause_renew(clock.now)
        engine._room_timing_active["stamina"] = 60
        clock.now = 118.0
        result = engine._stop("测试停止")
        self.assertFalse(result.ok)
        self.assertEqual(len(result.room_details), 1)
        detail = result.room_details[0]
        self.assertEqual(detail.progress, (1, 3))
        self.assertEqual(detail.seconds, 18.0)
        self.assertEqual(detail.door_seconds, 2.0)
        self.assertEqual(detail.renew_seconds, 3.0)
        self.assertEqual(detail.stamina, 60)

    def test_hotel_task_records_room_door_renew_stamina_and_fallback(self):
        from src.hotel.engine import HotelResult, HotelRoomDetail
        from src.tasks.AutoHotelTask import record_hotel_details

        rows = []

        class Task:
            def record_detail(self, kind, name, **kwargs):
                rows.append((kind, name, kwargs))

        result = HotelResult(
            True, "done", ((1, 3),), 4, 60,
            room_details=(
                HotelRoomDetail((1, 3), seconds=20.0, door_seconds=5.0,
                                renew_seconds=2.0, stamina=60),
                HotelRoomDetail((2, 3), seconds=None, door_seconds=None,
                                renew_seconds=None, stamina=None),
            ),
            unattributed_stamina=60,
        )
        record_hotel_details(Task(), result)
        by_kind = {}
        for kind, name, kwargs in rows:
            by_kind.setdefault(kind, []).append((name, kwargs))
        self.assertEqual(by_kind["hotel_room"][0],
                         ("1/3", {"count": 1, "unit": "rooms", "seconds": 20.0}))
        self.assertEqual(by_kind["hotel_room"][1],
                         ("2/3", {"count": 1, "unit": "rooms", "seconds": None}))
        self.assertEqual(by_kind["hotel_door"],
                         [("1/3", {"count": 1, "unit": "times", "seconds": 5.0})])
        self.assertEqual(by_kind["hotel_renew"],
                         [("1/3", {"count": 1, "unit": "times", "seconds": 2.0})])
        self.assertEqual(by_kind["hotel_stamina"], [
            ("1/3", {"count": 60, "unit": "points"}),
            ("unattributed", {"count": 60, "unit": "points"}),
        ])
        rows.clear()
        record_hotel_details(Task(), HotelResult(False, "stopped", ((1, 3),), 2))
        self.assertEqual(rows, [(
            "hotel_room", "1/3",
            {"count": 1, "unit": "rooms", "seconds": None},
        )])

    def test_page_detail_rows_show_unknown_as_dash(self):
        from src.run_stats_page import display_detail_rows

        rows = display_detail_rows([{
            "time": "2026-01-01T00:00:00+08:00", "task": "Auto Hotel",
            "kind": "hotel_room", "name": "1/3", "count": 1,
            "unit": "rooms", "seconds": None,
        }])
        self.assertIn(rows[0][2], ("旅馆房间", "Hotel room"))
        self.assertEqual(rows[0][4], "1")
        self.assertIn(rows[0][5], ("间", "rooms"))
        self.assertEqual(rows[0][6], UNKNOWN)
