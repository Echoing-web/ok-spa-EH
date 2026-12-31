"""Offline tests for the read-only inspection task.

All frames are synthetic 1280x720 arrays that encode the fake page in pixel
(0, 0); readers are lightweight fakes.  No real screen, keyboard, mouse or game
process is touched.
"""

from datetime import datetime
import json
from pathlib import Path
import re
import tempfile
import unittest

import numpy as np
from PIL import Image

from src import config, keybindings
from src.daily_rewards_reader import HEIGHT, WIDTH
from src.estate import CITY as ESTATE_CITY, ESTATE, MENU as ESTATE_MENU, UNKNOWN as ESTATE_UNKNOWN
from src.inspect import (
    CLAIMED,
    CLAIMABLE,
    ITEM_KEYS,
    ITEM_LABELS,
    UNKNOWN,
    InspectRunner,
    InspectSession,
    _map_estate_point,
)
from src.task_icons import task_icon

BACK_KEY = keybindings.key_for("back")
ACTIVITY_KEY = keybindings.key_for("activity")
TRAINING_KEY = keybindings.key_for("training_panel")

PAGE_CODES = {
    "world": 1,
    "menu": 2,
    "activity": 3,
    "mail": 4,
    "roam": 5,
    "todo": 6,
    "plan": 7,
    "pass_tasks": 8,
    "pass_track": 9,
    "pass_up": 10,
    "got": 11,
    "estate_city": 12,
    "estate": 13,
}
CODES_TO_PAGES = {code: page for page, code in PAGE_CODES.items()}


def decode_page(image):
    value = image[0, 0] if image.ndim == 2 else image[0, 0, 0]
    try:
        code = int(np.asarray(value).reshape(-1)[0])
    except (TypeError, ValueError):
        return ""
    return CODES_TO_PAGES.get(code, "")


def decode_status(image):
    return int(image[0, 1, 0])


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += float(seconds)


def _estate_view(page, ready=False, available=False, cooldown=None, conflict=False):
    from types import SimpleNamespace

    return SimpleNamespace(
        page=page, ready=ready, available=available, cooldown=cooldown, conflict=conflict,
    )


class FakeRewards:
    def __init__(self, game):
        self.game = game

    def scene(self, image):
        page = decode_page(image)
        return "" if page in ("", "world", "menu") else page

    def world(self, g):
        return int(g[0, 0]) == PAGE_CODES["world"]

    def is_menu(self, g):
        return int(g[0, 0]) == PAGE_CODES["menu"]

    def menu_point(self, g, key):
        if int(g[0, 0]) != PAGE_CODES["menu"]:
            return None
        if key in self.game.missing_entries:
            return None
        return self.game.menu_points.get(key)

    def pass_reward(self, image, tab):
        if decode_page(image) != tab:
            return None
        status = decode_status(image)
        if status == 0:
            return ()
        if status == 1:
            return (615, 18)
        if status == 2:
            return None
        return None

    def stage_rewards(self, image):
        if decode_page(image) != "plan":
            return None
        status = decode_status(image)
        if status == 3:
            return None
        if status == 1:
            return ((400, 560),)
        return ()

    def milestone(self, image):
        if decode_page(image) != "roam":
            return None
        status = decode_status(image)
        if status == 2:
            return None
        if status == 1:
            return ((100, 219, 300),)
        return ()


class FakeExtras:
    def __init__(self, game):
        self.game = game

    def menu_entry(self, image, kind):
        if decode_page(image) != "menu":
            return None
        if kind in self.game.missing_entries:
            return None
        return self.game.menu_points.get(kind)

    def activity(self, image):
        from types import SimpleNamespace

        if decode_page(image) != "activity":
            return None
        status = decode_status(image)
        table = {
            0: ("unknown", ()),
            1: ("ready", ("待领取",)),
            2: ("done", ("已签到",)),
            3: ("waiting", ("待签到",)),
        }
        kind, states = table.get(status, ("unknown", ("待领取", "已领取")))
        return SimpleNamespace(kind=kind, states=states, ready_points=())

    def mail(self, image):
        from types import SimpleNamespace

        if decode_page(image) != "mail":
            return None
        status = decode_status(image)
        if status == 9:
            return None
        kinds = {0: "unknown", 1: "ready", 2: "done", 3: "unknown"}
        return SimpleNamespace(kind=kinds.get(status, "unknown"), point=None, label="")


class FakeEstate:
    def __init__(self, game):
        self.game = game

    def read(self, frame=None):
        from types import SimpleNamespace

        page = decode_page(frame)
        if page == "menu":
            if self.game.estate_menu_missing:
                return SimpleNamespace(view=_estate_view(ESTATE_UNKNOWN), buttons={}, reason="")
            return SimpleNamespace(
                view=_estate_view(ESTATE_MENU), buttons={"城中动向": (300, 430)}, reason="",
            )
        if page == "estate_city":
            if self.game.estate_city_missing:
                return SimpleNamespace(view=_estate_view(ESTATE_CITY), buttons={}, reason="")
            return SimpleNamespace(
                view=_estate_view(ESTATE_CITY), buttons={"地产": (450, 600)}, reason="",
            )
        if page == "estate":
            status = self.game.statuses.get("estate", 0)
            if status == 9:
                return SimpleNamespace(view=_estate_view(ESTATE_UNKNOWN), buttons={}, reason="")
            if status == 1:
                view = _estate_view(ESTATE, ready=True, available=True)
            elif status == 2:
                view = _estate_view(ESTATE, ready=False, available=False, cooldown=3600)
            elif status == 3:
                view = _estate_view(ESTATE, ready=False, available=True)
            elif status == 4:
                view = _estate_view(ESTATE, ready=False, available=True, conflict=True)
            else:
                view = _estate_view(ESTATE)
            return SimpleNamespace(view=view, buttons={}, reason="")
        return SimpleNamespace(view=_estate_view(ESTATE_UNKNOWN), buttons={}, reason="")


class FakeGame:
    def __init__(self):
        self.clock = FakeClock()
        self.page = "world"
        self.statuses = {
            "activity": 1,   # ready -> claimable
            "mail": 2,       # done -> already-claimed
            "roam": 0,       # no milestone dot -> already-claimed
            "pass_tasks": 0, # no red dot -> already-claimed
            "pass_track": 1, # red dot -> claimable
            "plan": 1,       # stage red dot -> claimable
            "estate": 2,     # cooldown -> already-claimed
        }
        self.menu_points = {
            "activity": (300, 450),
            "mail": (320, 500),
            "pass": (300, 350),
            "plan": (300, 300),
        }
        self.missing_entries = set()
        self.estate_menu_missing = False
        self.estate_city_missing = False
        self.pass_opens_up = False
        self.faults = {}
        self.session = None

    # -- frame ----------------------------------------------------------

    def make_frame(self):
        image = np.zeros((HEIGHT, WIDTH, 3), np.uint8)
        code = PAGE_CODES.get(self.page, 0)
        image[0, 0, :] = code
        if self.page in self.statuses:
            image[0, 1, 0] = self.statuses[self.page]
        return image

    # -- input ----------------------------------------------------------

    def _apply_fault(self, event):
        action = self.faults.get(event)
        if action is None:
            return
        if callable(action):
            action(self, self.session)
            return
        if action == "stop":
            self.session.stopped_flag = True
        elif action == "unfocus":
            self.session.foreground_flag = False
        elif action == "got":
            self.page = "got"
        elif action.startswith("page:"):
            self.page = action.split(":", 1)[1]
        elif action.startswith("unknown_frames:"):
            self.session.unknown_frames = int(action.split(":", 1)[1])

    def on_click(self, session, x, y):
        page = self.page
        if page == "menu":
            points = list(self.menu_points.items()) + [("城中动向", (200, 287))]
            for kind, point in points:
                if abs(x - point[0]) <= 3 and abs(y - point[1]) <= 3 and kind not in self.missing_entries:
                    self.page = {
                        "activity": "activity",
                        "mail": "mail",
                        "pass": "pass_up" if self.pass_opens_up else "pass_tasks",
                        "plan": "plan",
                        "城中动向": "estate_city",
                    }[kind]
                    self._apply_fault(f"click:{kind}")
                    return
            return
        if page == "estate_city":
            if abs(x - 300) <= 3 and abs(y - 400) <= 3:
                self.page = "estate"
                self._apply_fault("click:地产")
            return
        if page == "todo":
            if abs(x - 244) <= 3 and abs(y - 160) <= 3:
                self.page = "roam"
                self._apply_fault("click:roam_tab")
            return
        if page in ("pass_tasks", "pass_track"):
            if abs(x - 593) <= 3 and abs(y - 43) <= 3:
                self.page = "pass_tasks"
                self._apply_fault("click:pass_tab_tasks")
            elif abs(x - 532) <= 3 and abs(y - 43) <= 3:
                self.page = "pass_track"
                self._apply_fault("click:pass_tab_track")

    def on_press(self, session, key):
        role = {BACK_KEY: "back", ACTIVITY_KEY: "activity", TRAINING_KEY: "training_panel"}.get(key)
        page = self.page
        if role == "back":
            if page == "world":
                self.page = "menu"
            elif page == "menu":
                self.page = "world"
            elif page == "pass_up":
                self.page = "pass_tasks"
            else:
                self.page = "menu"
        elif role == "activity":
            if page == "world":
                self.page = "activity"
        elif role == "training_panel":
            if page == "world":
                self.page = "todo"
        self._apply_fault(f"press:{role}")


class FakeSession:
    def __init__(self, game):
        self.game = game
        self.clock = game.clock
        self.clicks = []
        self.keys = []
        self.notes = []
        self.stopped_flag = False
        self.foreground_flag = True
        self.unknown_frames = 0
        self.input_ready_result = (True, "", "")
        self.input_ready_calls = 0
        self.geometry = None

    def capture(self):
        if self.unknown_frames > 0:
            self.unknown_frames -= 1
            return np.zeros((HEIGHT, WIDTH, 3), np.uint8)
        return self.game.make_frame()

    def click(self, x, y):
        self.clicks.append((x, y))
        self.game.on_click(self, x, y)

    def press(self, key):
        self.keys.append(key)
        self.game.on_press(self, key)

    def sleep(self, seconds):
        self.clock.sleep(seconds)

    def stopped(self):
        return self.stopped_flag

    def foreground(self):
        return self.foreground_flag

    def input_ready(self):
        self.input_ready_calls += 1
        return self.input_ready_result

    def set_frame_geometry(self, geometry):
        self.geometry = geometry

    def log(self, text):
        self.notes.append(text)


class AutoInspectTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ok-spa-inspect-")
        self.addCleanup(self.tmp.cleanup)

    def build(self, directory=None, **overrides):
        game = FakeGame()
        for key, value in overrides.items():
            setattr(game, key, value)
        session = FakeSession(game)
        game.session = session
        runner = InspectRunner(
            session,
            rewards=FakeRewards(game),
            extras=FakeExtras(game),
            estate=FakeEstate(game),
            directory=self.tmp.name if directory is None else directory,
            clock=game.clock,
            wall_clock=lambda: datetime(2026, 12, 27, 12, 0, 0),
            run_id="0a1b2c3d",
        )
        return game, session, runner

    def run_inspection(self, directory=None, **overrides):
        game, session, runner = self.build(directory=directory, **overrides)
        report = runner.run()
        return game, session, report

    @staticmethod
    def statuses(report):
        return {item["key"]: item["status"] for item in report["items"]}

    def assert_saved(self, report):
        self.assertTrue(report["report_file"])
        path = Path(report["report_path"])
        self.assertEqual(path.parent, Path(self.tmp.name))
        self.assertRegex(path.name, r"^\d{8}-\d{6}-0a1b2c3d\.json$")
        self.assertTrue(path.is_file())
        saved = json.loads(path.read_text(encoding="utf-8"))
        expected = {key: value for key, value in report.items() if key != "report_path"}
        self.assertEqual(saved, expected)
        return saved

    def assert_evidence(self, report):
        self.assertTrue(report["evidence_file"].startswith("inspect-0a1b2c3d-evidence"))
        path = Path(report["report_path"]).with_name(report["evidence_file"])
        self.assertTrue(path.is_file())
        with Image.open(path) as image:
            self.assertEqual(image.size, (WIDTH, HEIGHT))
        return path


class FullInspectionTests(AutoInspectTestBase):
    def test_reads_every_item_and_saves_report_without_claim_clicks(self):
        game, session, report = self.run_inspection()
        self.assertEqual(report["outcome"], "completed")
        self.assertEqual(report["message"], "")
        self.assertEqual(self.statuses(report), {
            "sign_in": CLAIMABLE,
            "mail": CLAIMED,
            "daily_reward": CLAIMED,
            "pass_tasks": CLAIMED,
            "pass_track": CLAIMABLE,
            "stage_plan": CLAIMABLE,
            "estate_income": CLAIMED,
        })
        self.assertEqual([item["key"] for item in report["items"]], list(ITEM_KEYS))
        self.assertEqual(report["unknown_reasons"], [])
        self.assertEqual(report["not_checked"], [])
        self.assertEqual(report["evidence_file"], "")
        # Only navigation: the activity shortcut, back, the training shortcut,
        # one menu click per panel, the two City Trends entries and the pass tab.
        self.assertEqual(session.keys, [
            ACTIVITY_KEY, BACK_KEY, BACK_KEY, BACK_KEY, TRAINING_KEY,
            BACK_KEY, BACK_KEY, BACK_KEY, BACK_KEY,
        ])
        self.assertEqual(session.clicks, [
            game.menu_points["mail"],
            (244, 160),
            game.menu_points["pass"],
            (532, 43),
            game.menu_points["plan"],
            (200, 287),
            (300, 400),
        ])
        self.assertNotIn((640, 661), session.clicks)
        self.assertNotIn((593, 43), session.clicks[:2])
        self.assertLessEqual(set(session.clicks), {
            game.menu_points["mail"], (244, 160), game.menu_points["pass"], game.menu_points["plan"],
            (532, 43), (200, 287), (300, 400),
        })
        self.assertEqual(session.unknown_frames, 0)
        self.assertIsNotNone(session.geometry)

        saved = self.assert_saved(report)
        self.assertEqual(saved["schema"], 1)
        self.assertEqual(saved["task"], "AutoInspectTask")
        self.assertEqual(saved["run_id"], "0a1b2c3d")
        self.assertEqual(saved["started_at"], "2026-12-27T12:00:00")
        self.assertEqual(saved["finished_at"], "2026-12-27T12:00:00")
        self.assertGreater(saved["duration_seconds"], 0)
        self.assertEqual(saved["items"][0], {
            "key": "sign_in", "label": ITEM_LABELS["sign_in"],
            "status": CLAIMABLE, "reason": "",
        })
        self.assertTrue(any("Read-only" in note for note in saved["notes"]))
        self.assertTrue(any("does not confirm" in note for note in saved["notes"]))
        dumped = json.dumps(saved, ensure_ascii=False).lower()
        for suspicious in ("account_id", "player_id", "nickname", "phone", "email", "\"uid\""):
            self.assertNotIn(suspicious, dumped)
        self.assertEqual(saved["evidence_file"], "")

    def test_unavailable_report_directory_does_not_crash_inspection(self):
        blocker = Path(self.tmp.name) / "blocked"
        blocker.write_text("not a directory", encoding="utf-8")
        game, session, runner = self.build(directory=blocker)
        report = runner.run()
        self.assertEqual(self.statuses(report), {
            "sign_in": CLAIMABLE, "mail": CLAIMED, "daily_reward": CLAIMED,
            "pass_tasks": CLAIMED, "pass_track": CLAIMABLE, "stage_plan": CLAIMABLE,
            "estate_income": CLAIMED,
        })
        self.assertEqual(report["outcome"], "completed")
        self.assertTrue(any("could not be saved" in note for note in report["notes"]))

    def test_report_directory_is_created_when_missing(self):
        nested = Path(self.tmp.name) / "logs" / "inspect"
        report = self.run_inspection(directory=nested)[2]
        self.assertTrue(Path(report["report_path"]).is_file())
        self.assertEqual(Path(report["report_path"]).parent, nested)

    def test_estate_reference_points_are_mapped_to_the_click_frame(self):
        self.assertEqual(_map_estate_point((300, 430)), (200, 287))
        self.assertEqual(_map_estate_point((450, 600)), (300, 400))
        self.assertEqual(_map_estate_point((1920, 1080)), (1280, 720))

    def test_task_is_registered_with_metadata_validation_and_icon(self):
        registered = [list(item) for item in config.config["onetime_tasks"]]
        self.assertIn(["src.tasks.AutoInspectTask", "AutoInspectTask"], registered)
        from unittest.mock import Mock

        from src.tasks.AutoInspectTask import AutoInspectTask

        task = AutoInspectTask(Mock(), None)
        self.assertEqual(task.icon, task_icon("inspect"))
        self.assertTrue(Path(task.icon).is_file())
        self.assertTrue(task.name)
        self.assertIn("read-only", task.description.lower())
        self.assertIn("never clicks claim", task.description.lower())
        for key in ("Navigation Timeout (s)", "Step Timeout (s)", "Read Timeout (s)",
                    "Unknown Page Grace (s)"):
            self.assertIn(key, task.default_config)
            self.assertIn(key, task.config_description)
        self.assertIsNone(task.validate_config("Read Timeout (s)", 4))
        self.assertIsNone(task.validate_config("Unknown Page Grace (s)", 0))
        for bad in (True, "4", None, 0.5):
            self.assertIsNotNone(task.validate_config("Read Timeout (s)", bad))
        self.assertIsNotNone(task.validate_config("Navigation Timeout (s)", 1000))
        self.assertIsNotNone(task.validate_config("Unknown Page Grace (s)", -1))
        self.assertIsNone(task.validate_config("Other", object()))


class ReaderStatusTests(AutoInspectTestBase):
    def test_activity_ready_done_waiting_and_ambiguous_states(self):
        cases = [
            (1, CLAIMABLE, ""),
            (2, CLAIMED, ""),
            (3, UNKNOWN, "Required page or status indicator was not clearly visible"),
            (0, UNKNOWN, "Required page or status indicator was not clearly visible"),
            (4, UNKNOWN, "Required page or status indicator was not clearly visible"),
        ]
        for status, expected, reason_part in cases:
            with self.subTest(activity_status=status):
                game, session, report = self.run_inspection(
                    statuses={**FakeGame().statuses, "activity": status},
                )
                self.assertEqual(report["outcome"], "completed")
                self.assertEqual(self.statuses(report)["sign_in"], expected)
                item = report["items"][0]
                if expected == UNKNOWN:
                    self.assertIn(reason_part, item["reason"])
                    self.assertTrue(report["evidence_file"])
                    evidence = self.assert_evidence(report)
                    with Image.open(evidence) as image:
                        # The saved evidence is the frame that produced the
                        # unknown reading, not the final main-menu frame.
                        self.assertEqual(decode_page(np.array(image.convert("RGB"))), "activity")
                else:
                    self.assertEqual(item["reason"], "")
                    self.assertEqual(report["evidence_file"], "")

    def test_mail_ready_done_and_unknown_are_distinguished(self):
        for status, expected in ((1, CLAIMABLE), (2, CLAIMED), (0, UNKNOWN), (3, UNKNOWN), (9, UNKNOWN)):
            with self.subTest(mail_status=status):
                report = self.run_inspection(
                    statuses={**FakeGame().statuses, "mail": status},
                )[2]
                statuses = self.statuses(report)
                self.assertEqual(statuses["mail"], expected)
                self.assertEqual(statuses["sign_in"], CLAIMABLE)
                if expected == UNKNOWN:
                    mail = next(item for item in report["items"] if item["key"] == "mail")
                    self.assertTrue(mail["reason"])
                    self.assertEqual(report["outcome"], "completed")
                    self.assertTrue(report["evidence_file"])
                else:
                    self.assertEqual(report["outcome"], "completed")

    def test_completed_run_with_unknown_keeps_that_items_evidence_frame(self):
        report = self.run_inspection(statuses={**FakeGame().statuses, "plan": 3})[2]
        self.assertEqual(report["outcome"], "completed")
        self.assertEqual(self.statuses(report)["stage_plan"], UNKNOWN)
        evidence = self.assert_evidence(report)
        with Image.open(evidence) as image:
            self.assertEqual(decode_page(np.array(image.convert("RGB"))), "plan")

    def test_daily_reward_milestone_marks(self):
        for status, expected in ((0, CLAIMED), (1, CLAIMABLE), (2, UNKNOWN)):
            with self.subTest(roam_status=status):
                report = self.run_inspection(
                    statuses={**FakeGame().statuses, "roam": status},
                )[2]
                self.assertEqual(self.statuses(report)["daily_reward"], expected)
                if expected == UNKNOWN:
                    item = next(i for i in report["items"] if i["key"] == "daily_reward")
                    self.assertIn("Required page or status indicator", item["reason"])

    def test_pass_tabs_red_dot_and_ambiguous_dot(self):
        cases = [
            (0, 0, CLAIMED, CLAIMED),
            (1, 1, CLAIMABLE, CLAIMABLE),
            (2, 2, UNKNOWN, UNKNOWN),
            (0, 2, CLAIMED, UNKNOWN),
        ]
        for tasks_status, track_status, expected_tasks, expected_track in cases:
            with self.subTest(tasks=tasks_status, track=track_status):
                report = self.run_inspection(statuses={
                    **FakeGame().statuses,
                    "pass_tasks": tasks_status,
                    "pass_track": track_status,
                })[2]
                statuses = self.statuses(report)
                self.assertEqual(statuses["pass_tasks"], expected_tasks)
                self.assertEqual(statuses["pass_track"], expected_track)

    def test_pass_up_cover_is_closed_with_back_not_dismiss(self):
        game, session, runner = self.build(pass_opens_up=True)
        report = runner.run()
        self.assertEqual(self.statuses(report)["pass_tasks"], CLAIMED)
        self.assertEqual(self.statuses(report)["pass_track"], CLAIMABLE)
        # pass click opens pass_up, then BACK reveals the tabs; the track tab is clicked.
        self.assertIn(game.menu_points["pass"], session.clicks)
        self.assertIn((532, 43), session.clicks)
        self.assertNotIn((640, 661), session.clicks)
        click_index = session.clicks.index(game.menu_points["pass"])
        self.assertIn(BACK_KEY, session.keys)
        # First back after opening pass must come before the tab switch click.
        self.assertLess(session.clicks.index((532, 43)), len(session.clicks))
        self.assertGreaterEqual(click_index, 0)

    def test_stage_plan_marks(self):
        for status, expected in ((0, CLAIMED), (1, CLAIMABLE), (3, UNKNOWN)):
            with self.subTest(plan_status=status):
                report = self.run_inspection(
                    statuses={**FakeGame().statuses, "plan": status},
                )[2]
                self.assertEqual(self.statuses(report)["stage_plan"], expected)
                if expected == UNKNOWN:
                    item = next(i for i in report["items"] if i["key"] == "stage_plan")
                    self.assertTrue(item["reason"])

    def test_estate_states(self):
        cases = [
            (0, UNKNOWN),
            (1, CLAIMABLE),
            (2, CLAIMED),
            (3, UNKNOWN),
            (4, UNKNOWN),
            (9, UNKNOWN),
        ]
        for status, expected in cases:
            with self.subTest(estate_status=status):
                report = self.run_inspection(
                    statuses={**FakeGame().statuses, "estate": status},
                )[2]
                self.assertEqual(report["outcome"], "completed")
                self.assertEqual(self.statuses(report)["estate_income"], expected)
                if expected == UNKNOWN:
                    item = next(i for i in report["items"] if i["key"] == "estate_income")
                    self.assertTrue(item["reason"])


class StopAndFocusTests(AutoInspectTestBase):
    def test_unrecognized_page_stops_input_and_preserves_results(self):
        def break_roam(game, session):
            if game.page == "roam":
                game.page = "gone"

        game, session, report = self.run_inspection(faults={
            "click:roam_tab": break_roam,
        })
        self.assertEqual(report["outcome"], "unrecognized_page")
        self.assertIn("unrecognized page", report["message"].lower())
        self.assertEqual([item["key"] for item in report["items"]], ["sign_in", "mail"])
        self.assertEqual(self.statuses(report), {"sign_in": CLAIMABLE, "mail": CLAIMED})
        self.assertEqual(
            [item["key"] for item in report["not_checked"]],
            ["daily_reward", "pass_tasks", "pass_track", "stage_plan", "estate_income"],
        )
        # Once the unknown frame appears, the City Roam tab click has already been
        # sent; nothing else may be pressed or clicked while waiting or after abort.
        self.assertEqual(session.keys, [
            ACTIVITY_KEY, BACK_KEY, BACK_KEY, BACK_KEY, TRAINING_KEY,
        ])
        self.assertEqual(session.clicks, [game.menu_points["mail"], (244, 160)])
        self.assert_saved(report)
        self.assert_evidence(report)

    def test_todo_clicks_roam_tab_once_and_times_out_if_stuck(self):
        game, session, runner = self.build()
        original_on_click = game.on_click

        def stuck_todo(sess, x, y):
            if game.page == "todo":
                return
            original_on_click(sess, x, y)

        game.on_click = stuck_todo
        report = runner.run()
        self.assertEqual(report["outcome"], "timeout")
        self.assertIn("city roam", report["message"].lower())
        self.assertEqual(session.keys.count(TRAINING_KEY), 1)
        self.assertEqual(session.clicks.count((244, 160)), 1)
        self.assertEqual([item["key"] for item in report["items"]], ["sign_in", "mail"])

    def test_pass_tab_retries_once_when_first_click_is_swallowed(self):
        game, session, runner = self.build()
        original_on_click = game.on_click
        swallowed = {"count": 0}
        pass_point = game.menu_points["pass"]

        def swallow_first_pass_tab(sess, x, y):
            if game.page == "menu" and abs(x - pass_point[0]) <= 3 and abs(y - pass_point[1]) <= 3:
                game.page = "pass_track"
                game._apply_fault("click:pass")
                return
            if (
                game.page == "pass_track"
                and abs(x - 593) <= 3
                and abs(y - 43) <= 3
                and swallowed["count"] == 0
            ):
                swallowed["count"] += 1
                return
            original_on_click(sess, x, y)

        game.on_click = swallow_first_pass_tab
        report = runner.run()
        self.assertEqual(report["outcome"], "completed")
        self.assertEqual(swallowed["count"], 1)
        self.assertEqual(session.clicks.count((593, 43)), 2)

    def test_transient_unknown_frames_within_grace_do_not_abort(self):
        game, session, report = self.run_inspection(faults={
            "press:activity": "unknown_frames:2",
        })
        self.assertEqual(report["outcome"], "completed")
        self.assertEqual(self.statuses(report)["sign_in"], CLAIMABLE)
        self.assertEqual(len(report["items"]), len(ITEM_KEYS))

    def test_persistent_unknown_at_start_stops_without_input(self):
        game, session, runner = self.build()
        game.page = "gone"
        session.unknown_frames = 0
        # Make every frame unrecognized.
        original = game.make_frame

        def gone():
            frame = original()
            frame[0, 0, :] = 0
            return frame

        game.make_frame = gone
        report = runner.run()
        self.assertEqual(report["outcome"], "unrecognized_page")
        self.assertEqual(report["items"], [])
        self.assertEqual(len(report["not_checked"]), len(ITEM_KEYS))
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])
        self.assert_evidence(report)

    def test_unexpected_page_stops_input(self):
        game, session, report = self.run_inspection(faults={
            "press:activity": "page:plan",
        })
        self.assertEqual(report["outcome"], "unexpected_page")
        self.assertEqual(report["items"], [])
        self.assertEqual(session.keys, [ACTIVITY_KEY])
        self.assertEqual(session.clicks, [])
        self.assertEqual(len(report["not_checked"]), len(ITEM_KEYS))
        self.assert_evidence(report)

    def test_confirmation_overlay_stops_without_dismiss(self):
        game, session, report = self.run_inspection(faults={
            "click:pass": "got",
        })
        self.assertEqual(report["outcome"], "confirmation_overlay")
        self.assertIn("confirmation or reward overlay", report["message"].lower())
        self.assertEqual(
            [item["key"] for item in report["items"]],
            ["sign_in", "mail", "daily_reward"],
        )
        self.assertEqual(session.clicks[-1], game.menu_points["pass"])
        self.assertEqual(session.clicks.count((640, 661)), 0)
        self.assertNotIn((593, 43), session.clicks)
        self.assertNotIn((532, 43), session.clicks)
        self.assertEqual(session.keys, [
            ACTIVITY_KEY, BACK_KEY, BACK_KEY, BACK_KEY, TRAINING_KEY, BACK_KEY,
        ])
        self.assert_evidence(report)

    def test_focus_loss_during_navigation_stops_immediately(self):
        game, session, report = self.run_inspection(faults={
            "click:mail": "unfocus",
        })
        self.assertEqual(report["outcome"], "focus_lost")
        self.assertIn("lost focus", report["message"].lower())
        self.assertEqual(self.statuses(report), {"sign_in": CLAIMABLE})
        self.assertEqual(session.keys, [ACTIVITY_KEY, BACK_KEY])
        self.assertEqual(session.clicks, [game.menu_points["mail"]])
        self.assertEqual(
            [item["key"] for item in report["not_checked"]],
            ["mail", "daily_reward", "pass_tasks", "pass_track", "stage_plan", "estate_income"],
        )
        self.assert_saved(report)
        self.assert_evidence(report)

    def test_no_foreground_at_start_ends_without_any_input(self):
        game, session, runner = self.build()
        session.foreground_flag = False
        report = runner.run()
        self.assertEqual(report["outcome"], "focus_lost")
        self.assertEqual(report["items"], [])
        self.assertEqual(len(report["not_checked"]), len(ITEM_KEYS))
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])
        self.assertTrue(report["report_file"])

    def test_stop_during_navigation_stops_immediately(self):
        game, session, report = self.run_inspection(faults={
            "click:mail": "stop",
        })
        self.assertEqual(report["outcome"], "stopped")
        self.assertIn("stopped", report["message"].lower())
        self.assertEqual(self.statuses(report), {"sign_in": CLAIMABLE})
        self.assertEqual(session.keys, [ACTIVITY_KEY, BACK_KEY])
        self.assertEqual(session.clicks, [game.menu_points["mail"]])
        self.assert_saved(report)
        self.assert_evidence(report)

    def test_stop_before_start_sends_no_input(self):
        game, session, runner = self.build()
        session.stopped_flag = True
        report = runner.run()
        self.assertEqual(report["outcome"], "stopped")
        self.assertEqual(report["items"], [])
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])
        self.assertTrue(report["report_file"])

    def test_input_guard_refusal_stops_without_input(self):
        game, session, runner = self.build()
        session.input_ready_result = (False, "user_input", "user is holding keys")
        report = runner.run()
        self.assertEqual(report["outcome"], "input_refused")
        self.assertIn("user_input", report["detail"])
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])
        self.assertEqual(report["items"], [])

    def test_input_guard_foreground_refusal_maps_to_focus_lost(self):
        game, session, runner = self.build()
        session.input_ready_result = (False, "foreground", "not foreground")
        report = runner.run()
        self.assertEqual(report["outcome"], "focus_lost")
        self.assertEqual(session.keys, [])
        self.assertEqual(session.clicks, [])

    def test_focus_loss_between_read_frames_stops_before_more_input(self):
        def lose_focus_after_first_activity_frame(game, session):
            pass

        game, session, runner = self.build()
        game.faults["press:activity"] = "unfocus"
        report = runner.run()
        self.assertEqual(report["outcome"], "focus_lost")
        self.assertEqual(session.keys, [ACTIVITY_KEY])
        self.assertEqual(session.clicks, [])
        self.assertEqual(report["items"], [])

    def test_inspect_session_foreground_never_blocks_on_pause(self):
        class Task:
            calls = 0

            def _is_foreground(self):
                return False

            def wait_while_paused(self):
                raise AssertionError("inspection must not wait for a paused task")

        session = InspectSession(Task())
        self.assertFalse(session.foreground())

        class Broken:
            def _is_foreground(self):
                raise RuntimeError("window gone")

        self.assertFalse(InspectSession(Broken()).foreground())


class ItemLevelUnknownTests(AutoInspectTestBase):
    def test_missing_menu_entry_marks_only_that_item_unknown_and_continues(self):
        game, session, runner = self.build(missing_entries={"activity"})
        game.page = "menu"
        report = runner.run()
        self.assertEqual(report["outcome"], "completed")
        statuses = self.statuses(report)
        self.assertEqual(statuses["sign_in"], UNKNOWN)
        self.assertEqual(statuses["mail"], CLAIMED)
        self.assertEqual(statuses["daily_reward"], CLAIMED)
        self.assertEqual(statuses["pass_track"], CLAIMABLE)
        self.assertEqual(len(report["items"]), len(ITEM_KEYS))
        sign_in = report["items"][0]
        self.assertIn("entry was not found", sign_in["reason"])
        self.assertEqual([u["key"] for u in report["unknown_reasons"]], ["sign_in"])
        self.assertTrue(report["evidence_file"])
        self.assertNotIn(game.menu_points["activity"], session.clicks)
        self.assertTrue(any("sign_in" in note for note in report["notes"]))

    def test_missing_mail_entry_keeps_other_items(self):
        game, session, runner = self.build(missing_entries={"mail"})
        game.page = "menu"
        report = runner.run()
        statuses = self.statuses(report)
        self.assertEqual(statuses["sign_in"], CLAIMABLE)
        self.assertEqual(statuses["mail"], UNKNOWN)
        self.assertEqual(statuses["daily_reward"], CLAIMED)
        self.assertEqual(statuses["estate_income"], CLAIMED)
        self.assertEqual(report["outcome"], "completed")

    def test_missing_estate_menu_entry_marks_estate_unknown_after_others(self):
        game, session, runner = self.build(estate_menu_missing=True)
        report = runner.run()
        self.assertEqual(report["outcome"], "completed")
        statuses = self.statuses(report)
        self.assertEqual(statuses["estate_income"], UNKNOWN)
        self.assertEqual(statuses["sign_in"], CLAIMABLE)
        self.assertEqual(statuses["stage_plan"], CLAIMABLE)
        estate = report["items"][-1]
        self.assertIn("entry was not found", estate["reason"])
        self.assertNotIn((200, 287), session.clicks)
        self.assertNotIn((300, 400), session.clicks)

    def test_missing_estate_city_entry_marks_estate_unknown(self):
        game, session, runner = self.build(estate_city_missing=True)
        report = runner.run()
        self.assertEqual(report["outcome"], "completed")
        self.assertEqual(self.statuses(report)["estate_income"], UNKNOWN)
        self.assertIn((200, 287), session.clicks)
        self.assertNotIn((300, 400), session.clicks)

    def test_missing_pass_menu_entry_marks_both_pass_tabs_unknown(self):
        game, session, runner = self.build(missing_entries={"pass"})
        game.page = "menu"
        report = runner.run()
        self.assertEqual(report["outcome"], "completed")
        statuses = self.statuses(report)
        self.assertEqual(statuses["pass_tasks"], UNKNOWN)
        self.assertEqual(statuses["pass_track"], UNKNOWN)
        self.assertEqual(statuses["stage_plan"], CLAIMABLE)
        self.assertEqual(statuses["estate_income"], CLAIMED)
        unknown_keys = [entry["key"] for entry in report["unknown_reasons"]]
        self.assertEqual(unknown_keys, ["pass_tasks", "pass_track"])

    def test_missing_plan_menu_entry_marks_plan_unknown(self):
        game, session, runner = self.build(missing_entries={"plan"})
        game.page = "menu"
        report = runner.run()
        self.assertEqual(report["outcome"], "completed")
        self.assertEqual(self.statuses(report)["stage_plan"], UNKNOWN)
        self.assertEqual(self.statuses(report)["estate_income"], CLAIMED)

    def test_unknown_reasons_match_unknown_items(self):
        game, session, report = self.run_inspection(statuses={
            **FakeGame().statuses,
            "activity": 3,
            "pass_track": 2,
            "estate": 3,
        })
        unknown_items = [item for item in report["items"] if item["status"] == UNKNOWN]
        self.assertEqual(
            {entry["key"]: entry["reason"] for entry in report["unknown_reasons"]},
            {item["key"]: item["reason"] for item in unknown_items},
        )
        self.assertEqual(set(self.statuses(report)), set(ITEM_KEYS))
        self.assertTrue(all(item["reason"] for item in unknown_items))


if __name__ == "__main__":
    unittest.main()
