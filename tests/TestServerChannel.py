"""Offline tests for server channel profiles, schedules and account isolation."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from src import account_rotation, account_storage, accounts
from src.account_schedule import (
    SCHEDULE_DAILY,
    SCHEDULE_INTERVAL,
    SCHEDULE_OFF,
    RotationSchedule,
    ScheduleError,
    rotation_due,
)
from src.account_storage import (
    AccountStorageError,
    RotationProgress,
    RotationProgressStore,
    profile_dir_for_ledger,
    set_active_account,
    storage_key,
)
from src.account_switch import (
    CLICK_ACCOUNT,
    DONE,
    STOP,
    RotationSession,
    ScreenObservation,
)
from src.accounts import AccountBook, AccountError, AccountState, normalize_entry
from src.game_server import (
    CHANNEL_AUTO,
    CHANNEL_BILIBILI_CN,
    CHANNEL_GLOBAL,
    CHANNEL_OFFICIAL_CN,
    GameServerError,
    ServerProfile,
    detect_channel_evidence,
    format_clock_minutes,
    format_timezone_offset,
    format_weekdays_list,
    launcher_channel_error,
    normalize_channel,
    normalize_weekly_weekday,
    parse_clock_minutes,
    parse_timezone_offset,
    parse_weekdays_list,
)
from src.pending_charges import PendingChargeLedger
from src.task_profiles import parse_plan
from src.tasks.AutoLoginTask import AutoLoginTask
from src.tasks.TaskProfileTask import TaskProfileTask


def entry(label="主号", prefix="138", suffix="5678", uid="123456789", **kw):
    return normalize_entry({
        "label": label, "phone_prefix": prefix, "phone_suffix": suffix,
        "uid": uid, **kw,
    })


def _ts(year, month, day, hour, minute, offset_hours=0):
    return datetime(
        year, month, day, hour, minute,
        tzinfo=timezone(timedelta(hours=offset_hours)),
    ).timestamp()


class GameServerParsingTests(unittest.TestCase):
    def test_channel_aliases_and_rejection(self):
        self.assertEqual(normalize_channel(""), CHANNEL_AUTO)
        self.assertEqual(normalize_channel("官服"), CHANNEL_OFFICIAL_CN)
        self.assertEqual(normalize_channel("B服"), CHANNEL_BILIBILI_CN)
        self.assertEqual(normalize_channel("international"), CHANNEL_GLOBAL)
        with self.assertRaises(GameServerError):
            normalize_channel("console")

    def test_timezone_roundtrip_and_range(self):
        self.assertIsNone(parse_timezone_offset(""))
        self.assertIsNone(parse_timezone_offset("跟随系统"))
        self.assertEqual(parse_timezone_offset("UTC+08:00"), 480)
        self.assertEqual(parse_timezone_offset("GMT-05:30"), -330)
        self.assertEqual(format_timezone_offset(480), "UTC+08:00")
        self.assertEqual(format_timezone_offset(None), "")
        for value in ("UTC+14:01", "UTC-13:00", "Asia/Shanghai", True):
            with self.subTest(value=value), self.assertRaises(GameServerError):
                parse_timezone_offset(value)

    def test_clock_roundtrip_and_range(self):
        self.assertEqual(parse_clock_minutes("04:00"), 240)
        self.assertEqual(format_clock_minutes(285), "04:45")
        for value in ("24:00", "4:5", "", None):
            with self.subTest(value=value), self.assertRaises(GameServerError):
                parse_clock_minutes(value)

    def test_weekday_roundtrip_and_list(self):
        self.assertEqual(normalize_weekly_weekday(1), 0)
        self.assertEqual(normalize_weekly_weekday("7"), 6)
        self.assertEqual(normalize_weekly_weekday("周三"), 2)
        self.assertEqual(parse_weekdays_list("1, 3，5"), (0, 2, 4))
        self.assertEqual(format_weekdays_list((0, 2, 4)), "1,3,5")
        for value in (0, 8, True, "funday"):
            with self.subTest(value=value), self.assertRaises(GameServerError):
                normalize_weekly_weekday(value)


class ChannelDetectionTests(unittest.TestCase):
    def test_path_tokens_and_launcher_names(self):
        self.assertEqual(
            detect_channel_evidence(
                r"D:\Games\SilverPalaceLauncherBilibili\Launcher.exe",
                include_markers=False,
            ),
            (CHANNEL_BILIBILI_CN, (CHANNEL_BILIBILI_CN,)),
        )
        self.assertEqual(
            detect_channel_evidence(r"SilverPalaceLauncherGlobal.exe", include_markers=False),
            (CHANNEL_GLOBAL, (CHANNEL_GLOBAL,)),
        )
        self.assertEqual(
            detect_channel_evidence(r"SilverPalaceLauncherCN.exe", include_markers=False),
            (CHANNEL_OFFICIAL_CN, (CHANNEL_OFFICIAL_CN,)),
        )

    def test_sdk_markers_and_conflicts(self):
        with TemporaryDirectory() as folder:
            root = Path(folder) / "Game"
            root.mkdir()
            (root / "PCGameSDK.dll").write_bytes(b"x")
            inferred, conflicts = detect_channel_evidence(root)
            self.assertEqual(inferred, CHANNEL_BILIBILI_CN)
            self.assertEqual(conflicts, (CHANNEL_BILIBILI_CN,))
            (root / "GlobalSDK.dll").write_bytes(b"y")
            inferred, conflicts = detect_channel_evidence(root)
            self.assertIsNone(inferred)
            self.assertEqual(
                conflicts, tuple(sorted((CHANNEL_BILIBILI_CN, CHANNEL_GLOBAL))),
            )
            error = launcher_channel_error(root, CHANNEL_OFFICIAL_CN)
            self.assertIn("多个区服", error)

    def test_launcher_channel_error_matrix(self):
        self.assertEqual(launcher_channel_error("X:/anything/Launcher.exe", CHANNEL_AUTO), "")
        # A legacy CN install without an SDK marker stays usable for official CN,
        # while the other channels require positive evidence.
        neutral = "X:/Neutral/Launcher.exe"
        self.assertEqual(launcher_channel_error(neutral, CHANNEL_OFFICIAL_CN), "")
        self.assertIn("无法确认", launcher_channel_error(neutral, CHANNEL_BILIBILI_CN))
        self.assertIn("无法确认", launcher_channel_error(neutral, CHANNEL_GLOBAL))
        bili = r"D:\SilverPalaceLauncherBilibili\Launcher.exe"
        self.assertEqual(launcher_channel_error(bili, CHANNEL_BILIBILI_CN), "")
        self.assertIn("不一致", launcher_channel_error(bili, CHANNEL_GLOBAL))
        self.assertIn("不一致", launcher_channel_error(bili, CHANNEL_OFFICIAL_CN))

    def test_process_channel_matcher_uses_name_and_exe(self):
        from src.quick_launch import _process_matches_channel

        self.assertTrue(_process_matches_channel("SilverPalaceLauncherBilibili.exe", "", CHANNEL_BILIBILI_CN))
        self.assertFalse(_process_matches_channel("SilverPalaceLauncherBilibili.exe", "", CHANNEL_GLOBAL))
        self.assertTrue(_process_matches_channel("Launcher.exe", "X:/neutral/Launcher.exe", CHANNEL_AUTO))
        self.assertTrue(_process_matches_channel("Launcher.exe", "X:/neutral/Launcher.exe", CHANNEL_OFFICIAL_CN))

    def test_discover_filters_by_explicit_channel(self):
        from src import quick_launch

        with TemporaryDirectory() as folder:
            root = Path(folder) / "SilverPalaceLauncherBilibili"
            root.mkdir()
            exe = root / "Launcher.exe"
            exe.write_bytes(b"MZ")
            with patch("src.quick_launch._verify_launcher_file"), \
                    patch("src.quick_launch._registry_install_roots", return_value=[]), \
                    patch("src.quick_launch._default_install_roots", return_value=[]), \
                    patch("src.quick_launch.running_launcher_exe", return_value=None), \
                    patch("src.quick_launch.running_game_exe", return_value=None), \
                    patch.dict(os.environ, {
                        "SILVER_PALACE_LAUNCHER_PATH": "",
                        "SILVER_PALACE_GAME_PATH": "",
                    }, clear=False):
                self.assertEqual(
                    quick_launch.discover_launcher_exe(str(exe), channel=CHANNEL_BILIBILI_CN),
                    os.path.abspath(str(exe)),
                )
                self.assertIsNone(
                    quick_launch.discover_launcher_exe(str(exe), channel=CHANNEL_GLOBAL),
                )
                self.assertIsNone(
                    quick_launch.discover_launcher_exe(str(exe), channel=CHANNEL_OFFICIAL_CN),
                )

    def test_resolve_rejects_mismatched_game_path(self):
        from src import quick_launch

        with TemporaryDirectory() as folder:
            root = Path(folder) / "SilverPalaceLauncherBilibili"
            root.mkdir()
            exe = root / "Launcher.exe"
            exe.write_bytes(b"MZ")
            with patch("src.quick_launch._configured_game_path", return_value=str(exe)), \
                    patch("src.quick_launch.configured_game_channel", return_value=CHANNEL_GLOBAL):
                with self.assertRaises(quick_launch.QuickLaunchError) as caught:
                    quick_launch.resolve_launcher_exe()
                self.assertIn("不一致", str(caught.exception))


class ServerProfileTests(unittest.TestCase):
    def test_validation_masks_and_roundtrip(self):
        profile = ServerProfile(
            channel="国际服", server=" Asia-1 ", timezone_offset=480,
            daily_reset="05:15", weekly_weekday=2, bound_uid="12***89",
        )
        self.assertEqual(profile.channel, CHANNEL_GLOBAL)
        self.assertEqual(profile.server, "Asia-1")
        self.assertEqual(profile.daily_reset, 315)
        self.assertEqual(profile.weekly_weekday, 2)
        restored = ServerProfile.from_payload(profile.payload())
        self.assertEqual(restored, profile)
        with self.assertRaises(GameServerError):
            ServerProfile(bound_uid="123456789")
        with self.assertRaises(GameServerError):
            ServerProfile(weekly_weekday=7)
        with self.assertRaises(GameServerError):
            ServerProfile(server="x" * 60)

    def test_login_policy_pauses_bilibili_global_and_bound_uid(self):
        for profile in (
            ServerProfile(channel=CHANNEL_BILIBILI_CN),
            ServerProfile(channel=CHANNEL_GLOBAL),
            ServerProfile(channel=CHANNEL_OFFICIAL_CN, bound_uid="12***89"),
        ):
            with self.subTest(profile=profile):
                allowed, reason = profile.login_policy()
                self.assertFalse(allowed)
                self.assertIn("暂停", reason)
        allowed, reason = ServerProfile(channel=CHANNEL_OFFICIAL_CN).login_policy()
        self.assertTrue(allowed)
        self.assertEqual(reason, "")

    def test_game_day_respects_daily_reset_and_timezone(self):
        profile = ServerProfile(timezone_offset=480, daily_reset="04:00")
        self.assertEqual(profile.game_day(_ts(2026, 1, 1, 3, 59, 8)), date(2025, 12, 31))
        self.assertEqual(profile.game_day(_ts(2026, 1, 1, 4, 0, 8)), date(2026, 1, 1))
        self.assertEqual(profile.game_weekday(_ts(2026, 1, 1, 4, 0, 8)), 3)
        self.assertEqual(profile.game_weekday_number(_ts(2026, 1, 1, 4, 0, 8)), 4)

    def test_week_start_uses_configured_reset_weekday(self):
        profile = ServerProfile(timezone_offset=480, daily_reset="04:00", weekly_weekday=2)
        # 2026-01-01 is Thursday; the week starts on Wednesday 2025-12-31.
        self.assertEqual(profile.week_start(_ts(2026, 1, 1, 12, 0, 8)), date(2025, 12, 31))


class ScheduleTests(unittest.TestCase):
    def test_schedule_validation_and_roundtrip(self):
        schedule = RotationSchedule(
            mode="daily", interval_minutes=90, daily_time="06:45", weekdays=(0, 2, 4),
        )
        payload = schedule.payload()
        self.assertEqual(payload["weekdays"], [1, 3, 5])
        self.assertEqual(payload["time"], "06:45")
        restored = RotationSchedule.from_payload(payload)
        self.assertEqual(restored, schedule)
        self.assertEqual(RotationSchedule.from_payload({"mode": "off"}), RotationSchedule())
        self.assertEqual(
            RotationSchedule(weekdays="1,3,5").weekdays, (0, 2, 4),
        )
        for kwargs in (
            {"interval_minutes": 0},
            {"interval_minutes": True},
            {"daily_time": "25:00"},
            {"weekdays": (7,)},
            {"mode": "sometimes"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ScheduleError):
                RotationSchedule(**kwargs)

    def test_interval_first_arm_and_missed_slot(self):
        schedule = RotationSchedule(mode=SCHEDULE_INTERVAL, interval_minutes=60)
        profile = ServerProfile()
        self.assertFalse(rotation_due(schedule, profile, 1000))
        self.assertFalse(rotation_due(schedule, profile, 4599, armed_ts=1000))
        self.assertTrue(rotation_due(schedule, profile, 4600, armed_ts=1000))
        self.assertFalse(rotation_due(schedule, profile, 4700, last_triggered_ts=4600))
        self.assertTrue(rotation_due(schedule, profile, 8200, last_triggered_ts=4600))
        # A long shutdown does not replay missed intervals.
        self.assertTrue(rotation_due(schedule, profile, 10 ** 7, last_triggered_ts=4600))
        self.assertFalse(RotationSchedule(mode=SCHEDULE_OFF).enabled)

    def test_daily_time_slot_and_no_same_day_repeat(self):
        schedule = RotationSchedule(mode=SCHEDULE_DAILY, daily_time="04:30")
        profile = ServerProfile(timezone_offset=480, daily_reset="04:00")
        armed = _ts(2026, 1, 1, 4, 0, 8)
        self.assertFalse(rotation_due(schedule, profile, _ts(2026, 1, 1, 4, 29, 8), armed_ts=armed))
        slot = _ts(2026, 1, 1, 4, 30, 8)
        self.assertTrue(rotation_due(schedule, profile, slot, armed_ts=armed))
        self.assertFalse(rotation_due(schedule, profile, _ts(2026, 1, 1, 5, 0, 8),
                                     last_triggered_ts=slot))
        self.assertFalse(rotation_due(schedule, profile, _ts(2026, 1, 2, 4, 29, 8),
                                      last_triggered_ts=slot))
        self.assertTrue(rotation_due(schedule, profile, _ts(2026, 1, 2, 4, 30, 8),
                                     last_triggered_ts=slot))
        # First observation after the slot armed today does not fire until tomorrow.
        trigger = _ts(2026, 1, 1, 5, 0, 8)
        self.assertFalse(rotation_due(schedule, profile, _ts(2026, 1, 1, 6, 0, 8),
                                      last_triggered_ts=trigger))

    def test_daily_weekdays_and_timezone(self):
        monday_only = RotationSchedule(
            mode=SCHEDULE_DAILY, daily_time="04:30", weekdays=(0,),
        )
        profile = ServerProfile(timezone_offset=480)
        armed = _ts(2026, 1, 4, 5, 0, 8)  # Sunday
        self.assertTrue(rotation_due(monday_only, profile, _ts(2026, 1, 5, 5, 0, 8), armed_ts=armed))
        self.assertFalse(rotation_due(monday_only, profile, _ts(2026, 1, 6, 5, 0, 8), armed_ts=armed))
        schedule = RotationSchedule(mode=SCHEDULE_DAILY, daily_time="04:30")
        anchor = _ts(2026, 1, 1, 10, 0, 0)
        now = _ts(2026, 1, 1, 20, 0, 0)  # 04:00 Jan 2 at UTC+8, 05:00 at UTC+9
        self.assertFalse(rotation_due(
            schedule, ServerProfile(timezone_offset=480), now, armed_ts=anchor,
        ))
        self.assertTrue(rotation_due(
            schedule, ServerProfile(timezone_offset=540), now, armed_ts=anchor,
        ))


class AccountBookConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "accounts.json"

    def test_server_schedule_and_entry_channels_roundtrip(self):
        server = ServerProfile(
            channel=CHANNEL_BILIBILI_CN, server="B-01", timezone_offset=480,
            daily_reset="05:15", weekly_weekday=2, bound_uid="12***89",
        )
        schedule = RotationSchedule(
            mode=SCHEDULE_DAILY, interval_minutes=90, daily_time="06:45", weekdays=(0, 2, 4),
        )
        item = entry(channel=CHANNEL_GLOBAL, server="S1")
        book = AccountBook(self.path)
        book.save([item], enabled=True, server=server, schedule=schedule)
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(raw["server"]["bound_uid"], "12***89")
        self.assertEqual(raw["server"]["timezone"], "UTC+08:00")
        self.assertEqual(raw["server"]["weekly_weekday"], 3)
        self.assertEqual(raw["schedule"]["weekdays"], [1, 3, 5])
        loaded = AccountBook(self.path).load()
        self.assertEqual(loaded.warning, "")
        self.assertEqual(loaded.server, server)
        self.assertEqual(loaded.schedule, schedule)
        self.assertEqual(loaded.entries[0].channel, CHANNEL_GLOBAL)
        self.assertEqual(loaded.entries[0].server, "S1")

    def test_full_bound_uid_is_masked_on_save(self):
        book = AccountBook(self.path)
        book.save([entry()], server={"bound_uid": "123456789", "channel": "official_cn"})
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(raw["server"]["bound_uid"], "12***89")
        self.assertNotIn("123456789", self.path.read_text(encoding="utf-8"))

    def test_old_file_defaults_server_and_schedule(self):
        self.path.write_text(json.dumps({
            "version": 1, "enabled": True, "entries": [accounts.payload_of(entry())],
        }), encoding="utf-8")
        loaded = AccountBook(self.path).load()
        self.assertEqual(loaded.warning, "")
        self.assertEqual(loaded.server, ServerProfile())
        self.assertEqual(loaded.schedule, RotationSchedule())

    def test_invalid_server_or_schedule_marks_file_invalid(self):
        for payload in (
            {"server": {"channel": "console"}},
            {"server": {"bound_uid": "bad"}},
            {"schedule": {"mode": "daily", "weekdays": [0]}},
            {"schedule": {"mode": "interval", "interval_minutes": 0}},
        ):
            with self.subTest(payload=payload):
                self.path.write_text(json.dumps({"version": 1, **payload}), encoding="utf-8")
                state = AccountBook(self.path).load()
                self.assertEqual(state.warning, "invalid")
                self.assertEqual(state.entries, ())

    def test_entry_channel_and_server_validation(self):
        with self.assertRaises(AccountError):
            entry(channel="xbox")
        with self.assertRaises(AccountError):
            entry(server="a" * 50)
        item = entry(channel="B服", server="B-01")
        self.assertEqual(item.channel, CHANNEL_BILIBILI_CN)
        self.assertEqual(item.with_metadata("B").server, "B-01")

    def test_apply_account_reports_refused_write(self):
        class RefusingConfig(dict):
            def __setitem__(self, key, value):
                pass

        config = RefusingConfig({accounts.PROFILE_KEY: "A"})
        with self.assertRaises(AccountError):
            accounts.apply_account(config, entry(profile="B"))


class PolicyAndRotationTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.path = self.folder / "accounts.json"

    def test_channel_policy_blocks_switch_before_any_click(self):
        item = entry()
        for server in (
            ServerProfile(channel=CHANNEL_BILIBILI_CN),
            ServerProfile(channel=CHANNEL_GLOBAL),
            ServerProfile(channel=CHANNEL_OFFICIAL_CN, bound_uid="12***89"),
        ):
            state = AccountState((item,), True, (item.label,), server=server)
            decision = RotationSession(state).step(ScreenObservation("saved_list", (("138", "5678"),)))
            self.assertEqual(decision.action, STOP)
            self.assertIn("暂停", decision.reason)

    def test_entry_channel_and_server_mismatch_blocks_switch(self):
        blocked = entry(label="小号", prefix="139", suffix="1234", uid="987654321",
                        channel=CHANNEL_BILIBILI_CN)
        state = AccountState((blocked,), True, (blocked.label,))
        decision = RotationSession(state).step(ScreenObservation("saved_list", (("139", "1234"),)))
        self.assertEqual(decision.action, STOP)
        self.assertIn("区服", decision.reason)

        mismatch = entry(label="小号", prefix="139", suffix="1234", uid="987654321",
                         server="B-02")
        state = AccountState((mismatch,), True, (mismatch.label,),
                             server=ServerProfile(server="B-01"))
        decision = RotationSession(state).step(ScreenObservation("saved_list", (("139", "1234"),)))
        self.assertEqual(decision.action, STOP)
        self.assertIn("区服名称", decision.reason)

        allowed = entry(channel=CHANNEL_AUTO)
        state = AccountState((allowed,), True, (allowed.label,),
                             server=ServerProfile(channel=CHANNEL_OFFICIAL_CN))
        decision = RotationSession(state).step(ScreenObservation("saved_list", (("138", "5678"),)))
        self.assertEqual(decision.action, CLICK_ACCOUNT)

    def test_policy_blocks_from_disk(self):
        book = AccountBook(self.path)
        book.save([entry()], enabled=True, server=ServerProfile(channel=CHANNEL_BILIBILI_CN))
        self.assertIsNone(account_rotation.LoginRotation.from_disk(
            book=book, now=1000, active_root=self.folder / "data",
        ))
        self.assertFalse((self.folder / "data" / "rotation_state.json").exists())

    def test_schedule_arms_then_selects_next_account_and_records_progress(self):
        first = entry(label="主号", prefix="138", suffix="5678", uid="123456789")
        second = entry(label="小号", prefix="139", suffix="1234", uid="987654321")
        book = AccountBook(self.path)
        schedule = RotationSchedule(mode=SCHEDULE_INTERVAL, interval_minutes=60)
        book.save([first, second], enabled=True, server=ServerProfile(), schedule=schedule)
        with patch("src.account_rotation.default_ledger", return_value=None):
            self.assertIsNone(account_rotation.LoginRotation.from_disk(book=book, now=1000))
            progress = RotationProgressStore(
                self.folder / "account_data" / "rotation_state.json",
            ).load()
            self.assertEqual(progress.armed_ts, 1000.0)
            self.assertTrue(progress.has_anchor)
            self.assertIsNone(account_rotation.LoginRotation.from_disk(book=book, now=4599))
            rotation = account_rotation.LoginRotation.from_disk(book=book, now=4600)
            self.assertIsNotNone(rotation)
            self.assertEqual(rotation.session.target.label, "主号")
            rotation.session.phase = "confirmed"
            rotation.session.current = first
            rotation.session.uid_verified = True
            decision = Mock(action=DONE, stopped=False, entry=first)
            rotation.driver = Mock(advance=Mock(return_value=decision))
            task = Mock()
            task.executor = Mock(get_all_tasks=Mock(return_value=[]))
            with patch("src.account_rotation.apply_to_tasks", return_value=[]):
                self.assertEqual(rotation.advance(task), account_rotation.ROTATION_IDLE)
            self.assertTrue(rotation.done)
            progress = RotationProgressStore(
                self.folder / "account_data" / "rotation_state.json",
            ).load()
            self.assertEqual(progress.last_key, storage_key(first))
            self.assertEqual(progress.last_triggered_ts, 4600.0)
            active = json.loads(
                (self.folder / "account_data" / "active.json").read_text(encoding="utf-8"),
            )
            self.assertEqual(active["key"], storage_key(first))
            self.assertEqual(active["label"], "主号")
            self.assertNotIn("123456789", json.dumps(active))
            self.assertIsNone(account_rotation.LoginRotation.from_disk(book=book, now=4600))
            next_rotation = account_rotation.LoginRotation.from_disk(book=book, now=8200)
            self.assertEqual(next_rotation.session.target.label, "小号")
            self.assertTrue(account_rotation.LoginRotation(AccountState(
                (first, second), True, (first.label, second.label), schedule=schedule,
            )).progress_store is None)

    def test_daily_schedule_does_not_replay_after_downtime(self):
        book = AccountBook(self.path)
        schedule = RotationSchedule(mode=SCHEDULE_DAILY, daily_time="04:30")
        profile = ServerProfile(timezone_offset=480)
        book.save([entry()], enabled=True, server=profile, schedule=schedule)
        with patch("src.account_rotation.default_ledger", return_value=None):
            self.assertIsNone(account_rotation.LoginRotation.from_disk(
                book=book, now=_ts(2026, 1, 1, 4, 0, 8),
            ))
            self.assertIsNone(account_rotation.LoginRotation.from_disk(
                book=book, now=_ts(2026, 1, 1, 4, 29, 8),
            ))
            due = account_rotation.LoginRotation.from_disk(
                book=book, now=_ts(2026, 1, 1, 4, 30, 8),
            )
            self.assertIsNotNone(due)


class AccountStorageTests(unittest.TestCase):
    def test_profile_directory_isolated_by_active_account(self):
        with TemporaryDirectory() as folder:
            root = Path(folder) / "account_data"
            legacy = Path(folder) / "recovery"
            legacy.mkdir()
            item = entry()
            self.assertEqual(profile_dir_for_ledger(legacy, root=root), legacy)
            marker = set_active_account(item, root=root, now=1000)
            self.assertEqual(marker["key"], storage_key(item))
            isolated = profile_dir_for_ledger(legacy, root=root)
            self.assertEqual(isolated, root / storage_key(item) / "profiles")
            self.assertTrue(isolated.is_dir())
            raw = (root / "active.json").read_text(encoding="utf-8")
            self.assertNotIn("123456789", raw)

    def test_corrupt_active_marker_fails_closed_with_backup(self):
        with TemporaryDirectory() as folder:
            root = Path(folder) / "account_data"
            root.mkdir()
            (root / "active.json").write_text("{broken", encoding="utf-8")
            with self.assertRaises(AccountStorageError):
                profile_dir_for_ledger(Path(folder) / "recovery", root=root)
            self.assertEqual(len(list(root.glob("active.corrupt-*.json"))), 1)

    def test_rotation_progress_roundtrip_and_bad_data(self):
        store = RotationProgressStore(Path(self.id().replace(".", "_") + ".json"))
        self.addCleanup(lambda: store.path.unlink(missing_ok=True))
        progress = RotationProgress().with_armed(100).with_triggered("0123456789abcdef", 200, "ok")
        store.save(progress)
        loaded = store.load()
        self.assertEqual(loaded.last_key, "0123456789abcdef")
        self.assertEqual(loaded.last_triggered_ts, 200.0)
        self.assertEqual(loaded.armed_ts, 0.0)
        bad = RotationProgress.from_payload({"last_key": "../../x", "armed_ts": -5})
        self.assertEqual(bad.last_key, "")
        self.assertEqual(bad.armed_ts, 0.0)

    def test_task_profile_uses_active_account_dir_and_server_day(self):
        import numpy as np

        from src.tasks.AutoEstateTask import AutoEstateTask

        class FixedProfile:
            def game_day(self):
                return date(2026, 1, 5)  # Monday

        with TemporaryDirectory() as folder:
            ledger = PendingChargeLedger(Path(folder) / "recovery" / "pending_charges.json")
            base = ledger.path.parent.parent / "account_data"
            item = entry()
            set_active_account(item, root=base)
            executor = Mock()
            estate = AutoEstateTask(executor, None)
            estate.config = dict(estate.default_config)
            executor.onetime_tasks = [estate]
            task = TaskProfileTask(executor, None)
            task.config = dict(task.default_config)
            task._enabled = True
            task.config.update({"Plan A": "estate", "Profile Action": "Start"})
            session = Mock()
            session.stopped.return_value = False
            session.input_ready.return_value = True, "", ""
            session.capture.return_value = np.zeros((720, 1280, 3), np.uint8)
            with patch("src.tasks.TaskProfileTask.default_ledger", return_value=ledger), \
                    patch("src.tasks.TaskProfileTask.TaskRewardsSession", return_value=session), \
                    patch("src.tasks.TaskProfileTask.RewardsReader"), \
                    patch("src.tasks.TaskProfileTask.default_server_profile",
                          return_value=FixedProfile()), \
                    patch("src.tasks.TaskProfileTask.execute", return_value="The plan is complete.") as execute:
                self.assertTrue(task.run())
            expected_dir = base / storage_key(item) / "profiles"
            args, kwargs = execute.call_args
            self.assertEqual(args[0], expected_dir / "profile-A.json")
            self.assertEqual(kwargs["ledger"].path, expected_dir / "profile-A-resources.json")
            self.assertEqual(kwargs["weekday"], 0)


class AutoLoginPolicyTests(unittest.TestCase):
    def make_task(self):
        task = AutoLoginTask(Mock(), None)
        task.config = dict(task.default_config)
        task.move_relative = Mock()
        task.sleep = Mock()
        task.click_relative = Mock()
        task.info_set = Mock()
        task.log_info = Mock()
        task._is_foreground = lambda: True
        task._input_guard_check = Mock(return_value=Mock(ok=True, code="", detail=""))
        return task

    def test_bilibili_channel_pauses_login_and_logs_once(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "accounts.json"
            AccountBook(path).save(
                [entry()], enabled=True,
                server=ServerProfile(channel=CHANNEL_BILIBILI_CN),
            )
            task = self.make_task()
            task.find_one = Mock(return_value=Mock(confidence=0.99))
            with patch("src.tasks.AutoLoginTask.default_book_path", return_value=path), \
                    patch("src.tasks.AutoLoginTask.time.monotonic", return_value=100.0):
                self.assertFalse(task.run())
                self.assertFalse(task.run())
            task.find_one.assert_not_called()
            task.click_relative.assert_not_called()
            self.assertEqual(task.log_info.call_count, 1)

    def test_bound_uid_pauses_launch_login(self):
        from src import launch_login

        with patch("src.launch_login.default_server_profile",
                   return_value=ServerProfile(server="B-01", bound_uid="12***89")):
            result = launch_login.handle_launch_login(Mock())
        self.assertEqual(result, launch_login.LOGIN_PAUSED)

    def test_timed_schedule_arms_then_creates_due_rotation(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "accounts.json"
            AccountBook(path).save(
                [entry()], enabled=True,
                schedule=RotationSchedule(mode=SCHEDULE_INTERVAL, interval_minutes=60),
            )
            task = self.make_task()
            with patch("src.tasks.AutoLoginTask.default_book_path", return_value=path), \
                    patch("src.account_rotation.default_ledger", return_value=None):
                task._refresh_rotation()
                self.assertTrue(task._schedule_enabled)
                self.assertIsNone(task._rotation)
                store = RotationProgressStore(path.parent / "account_data" / "rotation_state.json")
                progress = store.load()
                self.assertGreater(progress.armed_ts, 0)
                store.save(progress.with_armed(100.0))
                with patch("src.tasks.AutoLoginTask.time.time", return_value=5000.0):
                    task._refresh_rotation()
            self.assertIsNotNone(task._rotation)
            self.assertEqual(task._rotation.session.target.label, "主号")


if __name__ == "__main__":
    unittest.main()
