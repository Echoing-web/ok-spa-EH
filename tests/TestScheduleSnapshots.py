import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src import schedule_snapshots as snapshots
from src.butler_cli import _DummyExecutor


class SnapshotStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.folder = Path(self._tmp.name) / "configs"
        self.folder.mkdir()

    def test_token_is_stable_and_safe_for_command_line(self):
        one = snapshots.snapshot_token(
            "src.tasks.AutoHotelTask.AutoHotelTask", "Night Hotel")
        two = snapshots.snapshot_token(
            "src.tasks.AutoHotelTask.AutoHotelTask", "Night Hotel")
        other = snapshots.snapshot_token(
            "src.tasks.AutoHotelTask.AutoHotelTask", "Other Hotel")
        self.assertEqual(one, two)
        self.assertNotEqual(one, other)
        self.assertRegex(one, r"^[0-9a-f]{16}$")

    def test_capture_uses_whitelist_and_json_roundtrip(self):
        from src.tasks.AutoCoffeeTask import AutoCoffeeTask

        task = AutoCoffeeTask(_DummyExecutor(), None)
        settings = snapshots.capture_settings(task, {
            "Mode": "Peak", "Reward Claim Limit": 4, "Reserve Idle Stamina": 20,
            "Max Runs": 2, "Allow Travel Plan Refill": True,
            "secret_path": "C:/private/file",
        })
        self.assertEqual(settings, {
            "Mode": "Peak", "Reward Claim Limit": 4, "Reserve Idle Stamina": 20,
            "Max Runs": 2,
        })
        self.assertNotIn("Allow Travel Plan Refill", settings)

    def test_capture_rejects_unserializable_value(self):
        from src.tasks.AutoCoffeeTask import AutoCoffeeTask

        task = AutoCoffeeTask(_DummyExecutor(), None)
        with self.assertRaises(snapshots.SnapshotError):
            snapshots.capture_settings(task, {"Mode": object()})

    def test_save_load_and_remove_roundtrip(self):
        token = snapshots.save_snapshot(
            "src.tasks.AutoCardGameTask.AutoCardGameTask", "Vine Night", {
                "Claim Rewards": True, "Reward Claim Limit": 3, "Runs": 2,
                "Shop Enabled": False, "Refresh Shop": False,
            }, config_folder=self.folder,
        )
        entry = snapshots.load_snapshot(token, config_folder=self.folder)
        self.assertEqual(entry.task, "src.tasks.AutoCardGameTask.AutoCardGameTask")
        self.assertEqual(entry.name, "Vine Night")
        self.assertEqual(entry.settings["Reward Claim Limit"], 3)
        stored = json.loads((self.folder / snapshots.SNAPSHOT_FILENAME).read_text("utf-8"))
        self.assertEqual(stored["version"], snapshots.SNAPSHOT_VERSION)
        snapshots.remove_snapshot_name("Vine Night", config_folder=self.folder)
        with self.assertRaises(snapshots.SnapshotError):
            snapshots.load_snapshot(token, config_folder=self.folder)

    def test_previous_rollback_restores_old_snapshot(self):
        identifier = "src.tasks.AutoCoffeeTask.AutoCoffeeTask"
        token = snapshots.save_snapshot(
            identifier, "Coffee", {"Mode": "Daily"}, config_folder=self.folder)
        previous = snapshots.previous_snapshot(token, config_folder=self.folder)
        snapshots.save_snapshot(
            identifier, "Coffee", {"Mode": "Peak"}, config_folder=self.folder)
        self.assertEqual(
            snapshots.load_snapshot(token, config_folder=self.folder).settings["Mode"], "Peak")
        snapshots.restore_snapshot_entry(token, previous, config_folder=self.folder)
        self.assertEqual(
            snapshots.load_snapshot(token, config_folder=self.folder).settings["Mode"], "Daily")
        snapshots.restore_snapshot_entry(token, None, config_folder=self.folder)
        with self.assertRaises(snapshots.SnapshotError):
            snapshots.load_snapshot(token, config_folder=self.folder)

    def test_missing_or_corrupt_store_fails_closed(self):
        with self.assertRaises(snapshots.SnapshotError):
            snapshots.load_snapshot("abcdef12", config_folder=self.folder)
        (self.folder / snapshots.SNAPSHOT_FILENAME).write_text("{broken", encoding="utf-8")
        with self.assertRaises(snapshots.SnapshotError):
            snapshots.load_snapshot("abcdef12", config_folder=self.folder)
        with self.assertRaises(snapshots.SnapshotError):
            snapshots.save_snapshot(
                "src.tasks.AutoCoffeeTask.AutoCoffeeTask", "Coffee",
                {"Mode": "Peak"}, config_folder=self.folder)
        self.assertEqual(
            (self.folder / snapshots.SNAPSHOT_FILENAME).read_text("utf-8"), "{broken")

    def test_apply_snapshot_validates_whitelist_and_values(self):
        from src.tasks.AutoCoffeeTask import AutoCoffeeTask

        task = AutoCoffeeTask(_DummyExecutor(), None)
        self.assertEqual(
            snapshots.apply_snapshot_to_config(task, {"Mode": "Peak", "Reward Claim Limit": 2}),
            {"Mode": "Peak", "Reward Claim Limit": 2},
        )
        with self.assertRaises(snapshots.SnapshotError):
            snapshots.apply_snapshot_to_config(task, {"Allow Travel Plan Refill": True})
        with self.assertRaises(snapshots.SnapshotError):
            snapshots.apply_snapshot_to_config(task, {"Reward Claim Limit": 100})
        with self.assertRaises(snapshots.SnapshotError):
            snapshots.apply_snapshot_to_config(task, {"No Such Key": 1})

    def test_inject_snapshot_argument_adds_token_once(self):
        xml = (
            "<Task><Actions Context=\"Author\"><Exec>"
            "<Command>python.exe</Command>"
            "<Arguments>main.py -t src.tasks.AutoHotelTask.AutoHotelTask -e</Arguments>"
            "<WorkingDirectory>C:\\app</WorkingDirectory>"
            "</Exec></Actions></Task>"
        )
        injected = snapshots.inject_snapshot_argument(xml, "abcdef1234567890")
        self.assertIn(
            "<Arguments>main.py -t src.tasks.AutoHotelTask.AutoHotelTask -e "
            "--schedule-snapshot abcdef1234567890</Arguments>", injected)
        self.assertEqual(
            snapshots.inject_snapshot_argument(injected, "abcdef1234567890"), injected)
        self.assertEqual(
            snapshots.inject_snapshot_argument("<Task></Task>", "abcdef1234567890"),
            "<Task></Task>",
        )

    def test_generator_wrapper_injects_context_token(self):
        self.assertTrue(snapshots.install_schedule_snapshots())
        from ok.util.windows_schedule import TriggerType, WindowsScheduleManager

        fake = SimpleNamespace(
            _resolve_current_user_id=lambda: "TEST\\User",
            _get_trigger_xml=lambda *args, **kwargs: "<CalendarTrigger/>",
        )
        with patch.object(snapshots._CONTEXT, "token", "abcdef1234567890", create=True):
            xml = WindowsScheduleManager._generate_task_xml(
                fake, "Hotel", 8, TriggerType.DAILY, 0, "", 9, 0,
                auto_exit=True, task_identifier="src.tasks.AutoHotelTask.AutoHotelTask",
            )
        self.assertIn(
            "main.py -t src.tasks.AutoHotelTask.AutoHotelTask -e "
            "--schedule-snapshot abcdef1234567890", xml)
        with patch.object(snapshots._CONTEXT, "token", None, create=True):
            plain = WindowsScheduleManager._generate_task_xml(
                fake, "Hotel", 8, TriggerType.DAILY, 0, "", 9, 0,
                auto_exit=True, task_identifier="src.tasks.AutoHotelTask.AutoHotelTask",
            )
        self.assertNotIn("--schedule-snapshot", plain)


if __name__ == "__main__":
    unittest.main()
