import json
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

from src import gacha_analysis
from src.gacha_import import (
    BACK_POINT,
    BUSY_TEXT,
    FIELD_POINT,
    MENU_FIRST_POINT,
    NEXT_POINT,
    OPTION_AREA,
    RECORD_ICON_POINT,
    GachaImportError,
    GachaImportResult,
    GachaImportRunner,
    GachaRow,
    GachaScreen,
    GachaScreenReader,
    OcrWord,
    validate_pool_reading,
)
from src.gacha_poster import (
    GachaImageError,
    render_summary_image,
    save_summary_image,
)
from src.gacha_store import GachaStore, GachaStoreError

UID = "123456789"
OPTION_POINTS = {
    "2001": (420, 300),
    "3001": (420, 320),
    "1001": (420, 340),
    "1002": (420, 360),
    "4001": (420, 380),
}
ENTRY_POINT = (600, 300)


def _row(name, time_text, rarity=3, is_up=False):
    return GachaRow(name=name, time=time_text, rarity=rarity, is_up=is_up)


def _game_rows():
    return {
        "2001": [
            [_row("角色甲", "2026-01-05 10:00:03", 5, True),
             _row("角色乙", "2026-01-05 10:00:02", 4)],
            [_row("角色丙", "2026-01-05 10:00:01", 3),
             _row("角色丁", "2026-01-05 10:00:00", 3)],
        ],
        "3001": [
            [_row("动机甲", "2026-01-04 09:00:02", 5, True),
             _row("动机乙", "2026-01-04 09:00:01", 3)],
        ],
        "1001": [
            [_row("常驻甲", "2026-01-03 08:00:03", 5),
             _row("常驻乙", "2026-01-03 08:00:02", 4),
             _row("常驻丙", "2026-01-03 08:00:01", 3)],
        ],
        "1002": [[]],
        "4001": [
            [_row("首演甲", "2026-01-02 07:00:01", 4)],
        ],
    }


class FakeGame:
    """State machine for the safe navigation points used by the importer."""

    ALLOWED_CLICKS = {
        FIELD_POINT, NEXT_POINT, RECORD_ICON_POINT, MENU_FIRST_POINT, ENTRY_POINT,
        *OPTION_POINTS.values(),
    }

    def __init__(self, pages=None):
        self.pages = pages if pages is not None else _game_rows()
        self.uid = UID
        self.layer = "world"
        self.selected = "2001"
        self.page_number = 1
        self.dropdown = False
        self.failures = {}
        self.clicks = []
        self.keys = []
        self.uid_on_pages = {}

    @property
    def expected_safe_clicks(self):
        return self.ALLOWED_CLICKS

    def screen(self):
        if self.layer == "world":
            return GachaScreen(page="world")
        if self.layer == "menu":
            return GachaScreen(
                page="menu", entry_point=ENTRY_POINT, menu_first_point=MENU_FIRST_POINT,
            )
        if self.layer == "stage":
            return GachaScreen(page="stage", record_icon_point=RECORD_ICON_POINT)
        if self.layer != "record":
            return GachaScreen()
        pages = self.pages.get(self.selected) or [[]]
        page_number = min(max(1, self.page_number), len(pages))
        rows = tuple(pages[page_number - 1])
        key = (self.selected, page_number)
        failure = self.failures.get(key, "")
        uid = self.uid_on_pages.get(key, self.uid)
        options = dict(OPTION_POINTS) if self.dropdown else {}
        return GachaScreen(
            page="record", uid=uid, pool_id=self.selected,
            page_number=page_number, total_pages=len(pages),
            rows=rows, busy=failure == "busy",
            unclear="第 2 行的星级" if failure == "unclear" else "",
            options=options, field_point=FIELD_POINT, next_point=NEXT_POINT,
            back_point=BACK_POINT,
        )

    def click(self, x, y):
        point = (int(x), int(y))
        self.clicks.append(point)
        if point not in self.ALLOWED_CLICKS:
            raise AssertionError(f"unsafe click target {point}")
        if self.layer == "menu":
            if point == MENU_FIRST_POINT:
                return
            if point == ENTRY_POINT:
                self.layer = "stage"
                return
        if self.layer == "stage" and point == RECORD_ICON_POINT:
            self.layer = "record"
            return
        if self.layer == "record":
            if point == FIELD_POINT and not self.dropdown:
                self.dropdown = True
                return
            if self.dropdown and point in OPTION_POINTS.values():
                for pool_id, option_point in OPTION_POINTS.items():
                    if option_point == point:
                        self.selected = pool_id
                        self.page_number = 1
                        self.dropdown = False
                        return
            if point == NEXT_POINT and not self.dropdown:
                pages = self.pages.get(self.selected) or [[]]
                if self.page_number < len(pages):
                    self.page_number += 1
                return
        raise AssertionError(f"unexpected click {point} on {self.layer}")

    def press(self, key):
        self.keys.append(key)
        if key != "esc":
            return
        if self.layer == "world":
            self.layer = "menu"
        elif self.layer == "menu":
            self.layer = "world"
        elif self.layer == "stage":
            self.layer = "menu"
        elif self.layer == "record":
            if self.dropdown:
                self.dropdown = False
            else:
                self.layer = "stage"


class FakeSession:
    def __init__(self, game):
        self.game = game
        self.foreground_flag = True
        self.stopped_flag = False
        self.input_ready_flag = True
        self.lose_on_click = None
        self.stop_on_click = None
        self.attempted_clicks = []

    def capture(self):
        return object()

    def click(self, x, y):
        self.attempted_clicks.append((int(x), int(y)))
        if not self.foreground_flag:
            raise AssertionError("click attempted without foreground")
        if self.stop_on_click == (int(x), int(y)):
            self.stopped_flag = True
        self.game.click(x, y)
        if self.lose_on_click == (int(x), int(y)):
            self.lose_on_focus = False
            self.foreground_flag = False

    def press(self, key):
        if not self.foreground_flag:
            raise AssertionError("press attempted without foreground")
        self.game.press(key)

    def sleep(self, seconds):
        time.sleep(min(float(seconds), 0.001))

    def stopped(self):
        return self.stopped_flag

    def foreground(self):
        return self.foreground_flag

    def input_ready(self):
        return self.input_ready_flag

    def log(self, _text):
        pass


class FakeReader:
    def __init__(self, game):
        self.game = game

    def read(self, _frame):
        return self.game.screen()


class GachaScreenReaderTests(unittest.TestCase):
    def test_parses_record_screen_rows_uid_pool_page_and_up(self):
        words = [
            OcrWord("破幕记录", 500, 160, 120, 26),
            OcrWord("破幕时间", 760, 330, 110, 22),
            OcrWord("限时剧目", 400, 245, 90, 22),
            OcrWord("角色甲", 450, 350, 80, 22, rarity=5),
            OcrWord("UP", 740, 350, 24, 22),
            OcrWord("2026-01-02 12:00:00", 850, 350, 150, 22),
            OcrWord("1/2", 620, 522, 50, 24),
            OcrWord("UID123456789", 20, 700, 120, 18),
        ]
        screen = GachaScreenReader().parse_words(words)
        self.assertEqual(screen.page, "record")
        self.assertEqual(screen.uid, UID)
        self.assertEqual(screen.pool_id, "2001")
        self.assertEqual((screen.page_number, screen.total_pages), (1, 2))
        self.assertEqual(screen.unclear, "")
        self.assertEqual(len(screen.rows), 1)
        row = screen.rows[0]
        self.assertEqual((row.name, row.rarity, row.is_up), ("角色甲", 5, True))
        self.assertEqual(row.time, "2026-01-02 12:00:00")
        self.assertEqual(screen.field_point, FIELD_POINT)
        self.assertEqual(screen.next_point, NEXT_POINT)

    def test_parses_dropdown_options_and_busy(self):
        words = [
            OcrWord("破幕记录", 500, 160, 120, 26),
            OcrWord("破幕时间", 760, 330, 110, 22),
            OcrWord("限时剧目", 400, 245, 90, 22),
            OcrWord("限时剧目", 400, 290, 90, 22),
            OcrWord("固定剧目", 400, 310, 90, 22),
            OcrWord("限时独白", 400, 330, 90, 22),
            OcrWord("固定独白", 400, 350, 90, 22),
            OcrWord("首演剧目", 400, 370, 90, 22),
            OcrWord("2/3", 620, 522, 50, 24),
            OcrWord(BUSY_TEXT + "，请稍后再试", 600, 330, 180, 24),
            OcrWord("2026-01-02 12:00:00", 850, 400, 150, 22),
            OcrWord("角色乙", 450, 400, 80, 22, rarity=4),
            OcrWord("UID 123456789", 20, 700, 120, 18),
        ]
        screen = GachaScreenReader().parse_words(words)
        self.assertEqual(screen.page, "record")
        self.assertTrue(screen.busy)
        self.assertEqual(set(screen.options), set(OPTION_POINTS))
        self.assertEqual(screen.pool_id, "2001")
        self.assertEqual((screen.page_number, screen.total_pages), (2, 3))

    def test_unclear_row_page_and_too_many_rows_are_reported_not_guessed(self):
        base = [
            OcrWord("破幕记录", 500, 160, 120, 26),
            OcrWord("破幕时间", 760, 330, 110, 22),
            OcrWord("限时剧目", 400, 245, 90, 22),
            OcrWord("UID123456789", 20, 700, 120, 18),
        ]
        missing_name = [OcrWord("2026-01-02 12:00:00", 850, 350, 150, 22),
                        OcrWord("1/1", 620, 522, 50, 24)] + base
        self.assertIn("名字", GachaScreenReader().parse_words(missing_name).unclear)
        missing_stars = [OcrWord("角色甲", 450, 350, 80, 22),
                         OcrWord("2026-01-02 12:00:00", 850, 350, 150, 22),
                         OcrWord("1/1", 620, 522, 50, 24)] + base
        self.assertIn("星级", GachaScreenReader().parse_words(missing_stars).unclear)
        missing_page = [OcrWord("角色甲", 450, 350, 80, 22, rarity=5),
                        OcrWord("2026-01-02 12:00:00", 850, 350, 150, 22)] + base
        self.assertEqual(GachaScreenReader().parse_words(missing_page).unclear, "页码")
        six_rows = list(base) + [OcrWord("1/1", 620, 522, 50, 24)]
        for index in range(6):
            six_rows.extend([
                OcrWord(f"角色{index}", 450, 360 + index * 24, 80, 20, rarity=5),
                OcrWord(f"2026-01-02 12:00:{index:02d}", 850, 360 + index * 24, 150, 20),
            ])
        self.assertEqual(GachaScreenReader().parse_words(six_rows).unclear, "行数")

    def test_menu_stage_world_and_unknown_recognition(self):
        reader = GachaScreenReader()
        self.assertEqual(reader.parse_words([]).page, "unknown")
        self.assertEqual(reader.parse_words([OcrWord("无关画面", 100, 100, 80, 20)]).page, "unknown")
        menu = reader.parse_words([OcrWord("破幕", 600, 300, 60, 22)])
        self.assertEqual(menu.page, "menu")
        self.assertEqual(menu.entry_point, (630, 311))
        stage = reader.parse_words([
            OcrWord("破幕", 100, 50, 60, 22),
            OcrWord("破幕1次", 700, 500, 100, 22),
            OcrWord("破幕10次", 800, 500, 100, 22),
        ])
        self.assertEqual(stage.page, "stage")
        self.assertEqual(stage.record_icon_point, RECORD_ICON_POINT)

    def test_pixel_rarity_inference_uses_colour_without_guessing_unknown(self):
        from src.gacha_import import _infer_rarity_from_pixels

        word = OcrWord("角色", 100, 100, 80, 20)
        for bgr, expected in (
            ((10, 20, 200), 5),
            ((200, 20, 120), 4),
            ((50, 50, 50), 3),
        ):
            frame = np.full((720, 1280, 3), (150, 150, 150), dtype=np.uint8)
            cell = frame[100:120, 100:180]
            cell[:6, :] = bgr
            self.assertEqual(_infer_rarity_from_pixels(frame, word), expected)
        self.assertEqual(_infer_rarity_from_pixels(None, word), 0)

    def test_row_record_type_and_up_only_on_limited_pools(self):
        row = _row("动机甲", "2026-01-02 12:00:00", 5, True)
        motive = row.to_record("3001")
        self.assertEqual(motive["item_type"], "动机")
        self.assertTrue(motive["is_up"])
        character = row.to_record("2001")
        self.assertEqual(character["item_type"], "角色")
        self.assertTrue(character["is_up"])
        standard = row.to_record("1001")
        self.assertFalse(standard["is_up"])


class ValidateReadingTests(unittest.TestCase):
    @staticmethod
    def _same(count, second=0, prefix="角色"):
        return [
            GachaRow(f"{prefix}{index}", f"2026-01-02 12:00:{second:02d}", 3)
            for index in range(count)
        ]

    def test_single_pulls_and_ten_pull_groups_are_accepted(self):
        singles = [
            GachaRow("甲", "2026-01-02 12:00:05", 3),
            GachaRow("乙", "2026-01-02 12:00:04", 4),
        ]
        self.assertEqual(validate_pool_reading(singles), "")
        self.assertEqual(validate_pool_reading([]), "")
        self.assertEqual(validate_pool_reading(self._same(10)), "")
        split = [
            GachaRow(f"新{index}", "2026-01-02 12:00:00", 3) for index in range(6)
        ] + [
            GachaRow(f"旧{index}", "2026-01-02 11:59:59", 3) for index in range(4)
        ]
        self.assertEqual(validate_pool_reading(split), "")

    def test_incomplete_or_out_of_order_groups_are_rejected(self):
        bad_count = [
            GachaRow(f"新{index}", "2026-01-02 12:00:00", 3) for index in range(5)
        ] + [
            GachaRow(f"旧{index}", "2026-01-02 11:59:59", 3) for index in range(4)
        ]
        self.assertIn("十连只看到 9 条", validate_pool_reading(bad_count))
        out_of_order = [
            GachaRow("旧", "2026-01-02 12:00:00", 3),
            GachaRow("新", "2026-01-02 12:00:01", 3),
        ]
        self.assertIn("时间", validate_pool_reading(out_of_order))
        self.assertIn(
            "不完整",
            validate_pool_reading([{"name": "", "time": "2026-01-02 12:00:00", "rarity": 3}]),
        )


class GachaImportRunnerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)
        self.store = GachaStore(self.folder)

    def tearDown(self):
        self._tmp.cleanup()

    def _runner(self, game, session=None, **kwargs):
        session = session or FakeSession(game)
        options = dict(
            progress=lambda *_args: None,
            navigation_timeout=2.0, page_timeout=0.03, poll=0.001,
            page_retries=0, stable_frames=1,
        )
        options.update(kwargs)
        return GachaImportRunner(
            session, self.store, FakeReader(game),
            sleep=lambda seconds: time.sleep(min(float(seconds), 0.001)),
            **options,
        ), session

    def test_reads_all_pools_merges_records_and_is_idempotent(self):
        game = FakeGame()
        runner, session = self._runner(game)
        result = runner.run()
        self.assertEqual(result.status, "complete", result.message)
        self.assertEqual(result.uid, UID)
        self.assertFalse(result.has_partial)
        self.assertEqual(result.total_read, 10)
        self.assertEqual(result.total_added, 10)
        self.assertEqual(result.problems, [])
        self.assertNotIn(UID, result.message)
        stored = self.store.load(UID)
        self.assertEqual(len(stored), 10)
        self.assertEqual(self.store.partial(UID), {})
        names = {record["name"] for record in stored}
        self.assertIn("角色甲", names)
        self.assertIn("动机甲", names)
        motive = next(record for record in stored if record["name"] == "动机甲")
        self.assertEqual(motive["item_type"], "动机")
        self.assertTrue(motive["is_up"])
        # Only safe navigation points were clicked.
        self.assertTrue(set(session.attempted_clicks) <= FakeGame.ALLOWED_CLICKS)
        self.assertIn(FIELD_POINT, session.attempted_clicks)
        self.assertIn(NEXT_POINT, session.attempted_clicks)
        self.assertIn(RECORD_ICON_POINT, session.attempted_clicks)
        self.assertNotIn(BACK_POINT, session.attempted_clicks)
        self.assertEqual(game.clicks, session.attempted_clicks)

        # Second import uses already-known pages and adds nothing.
        game2 = FakeGame()
        runner2, _session2 = self._runner(game2)
        again = runner2.run()
        self.assertEqual(again.status, "complete", again.message)
        self.assertEqual(again.total_added, 0)
        self.assertEqual(len(self.store.load(UID)), 10)

    def test_partial_pool_is_marked_incomplete_then_finished_next_import(self):
        game = FakeGame()
        game.failures[("2001", 2)] = "unclear"
        runner, _session = self._runner(game)
        first = runner.run()
        self.assertEqual(first.status, "partial", first.message)
        self.assertIn("没读全", first.message)
        self.assertIn("2001", first.partial)
        self.assertIn("第 2", "；".join(first.problems))
        complete = self.store.load(UID)
        self.assertNotIn("角色丙", {row["name"] for row in complete})
        loaded, partial = self.store.load_with_partial(UID)
        self.assertEqual(set(partial), {"2001"})
        self.assertEqual(partial["2001"]["gap"]["page"], 2)
        self.assertEqual(partial["2001"]["gap"]["reason"], "第 2 行的星级")
        self.assertIn("角色甲", {row["name"] for row in loaded})
        self.assertNotIn("角色丙", {row["name"] for row in loaded})
        self.assertEqual(len(partial["2001"]["records"]), 2)
        raw = json.loads((self.folder / f"records_{UID}.json").read_text(encoding="utf-8"))
        self.assertIn("partial", raw)

        # Next import clears the failure, re-reads the whole pool from page 1
        # and clears the incomplete marker without duplicating rows.
        game.failures.clear()
        runner2, _session2 = self._runner(game)
        second = runner2.run()
        self.assertEqual(second.status, "complete", second.message)
        self.assertNotIn("没读全", second.message)
        self.assertFalse(second.has_partial)
        self.assertEqual(self.store.partial(UID), {})
        records = self.store.load(UID)
        self.assertEqual(len(records), 10)
        self.assertEqual(len({record["id"] for record in records}), 10)
        self.assertIn("角色丙", {row["name"] for row in records})
        game.failures.clear()
        third_runner, _session3 = self._runner(game)
        third = third_runner.run()
        self.assertEqual(third.status, "complete", third.message)
        self.assertEqual(third.total_added, 0)
        self.assertEqual(len(self.store.load(UID)), 10)

    def test_page_one_failure_marks_partial_and_other_pools_still_complete(self):
        game = FakeGame()
        game.failures[("3001", 1)] = "unclear"
        runner, _session = self._runner(game)
        result = runner.run()
        self.assertEqual(result.status, "partial", result.message)
        self.assertIn("没读全", result.message)
        self.assertIn("3001", result.partial)
        self.assertNotIn("3001", result.read)
        # Other pools are still stored completely; the failed pool has no
        # fabricated rows.
        complete = self.store.load(UID)
        self.assertIn("角色甲", {row["name"] for row in complete})
        self.assertNotIn("动机甲", {row["name"] for row in complete})
        self.assertNotIn("3001", self.store.partial(UID))

    def test_focus_loss_stops_input_immediately_and_keeps_partial(self):
        game = FakeGame()
        session = FakeSession(game)
        session.lose_on_click = NEXT_POINT
        runner, _session = self._runner(game, session)
        result = runner.run()
        self.assertEqual(result.status, "focus_lost", result.message)
        self.assertIn("失去焦点", result.message)
        self.assertNotIn(UID, result.message)
        self.assertFalse(session.foreground_flag)
        self.assertEqual(session.attempted_clicks.count(NEXT_POINT), 1)
        self.assertEqual(game.clicks, session.attempted_clicks)
        self.assertTrue(self.store.partial(UID))
        partial = self.store.partial(UID)["2001"]
        self.assertEqual(partial["gap"]["page"], 2)
        self.assertEqual(len(partial["records"]), 2)
        self.assertEqual(self.store.load(UID), [])

    def test_stop_guard_stops_without_further_clicks(self):
        game = FakeGame()
        session = FakeSession(game)
        session.stop_on_click = FIELD_POINT
        runner, _session = self._runner(game, session)
        result = runner.run()
        self.assertEqual(result.status, "stopped", result.message)
        self.assertIn("已停止", result.message)
        self.assertEqual(session.attempted_clicks[-1], FIELD_POINT)
        self.assertEqual(game.clicks, session.attempted_clicks)
        # The already-complete first pool is kept; no partial pool or later
        # pool is fabricated after the stop.
        stored = self.store.load(UID)
        self.assertEqual(len(stored), 4)
        self.assertTrue(all(record["pool_id"] == "2001" for record in stored))
        self.assertEqual(self.store.partial(UID), {})

    def test_uid_change_mid_import_fails_without_saving(self):
        game = FakeGame()
        game.uid_on_pages[("2001", 2)] = "987654321"
        runner, _session = self._runner(game)
        result = runner.run()
        self.assertEqual(result.status, "failed", result.message)
        self.assertIn("UID", result.message)
        self.assertNotIn(UID, result.message)
        self.assertNotIn("987654321", result.message)
        self.assertEqual(self.store.load(UID), [])
        self.assertEqual(self.store.partial(UID), {})

    def test_unrecognized_screen_fails_conservatively_without_clicks(self):
        class OtherGame(FakeGame):
            def screen(self):
                return GachaScreen(page="unknown")

        game = OtherGame()
        runner, session = self._runner(game)
        result = runner.run()
        self.assertEqual(result.status, "failed")
        self.assertEqual(session.attempted_clicks, [])
        self.assertEqual(self.store.accounts(), [])

    def test_busy_page_never_saves_a_complete_pool(self):
        game = FakeGame()
        game.failures[("1001", 1)] = "busy"
        runner, _session = self._runner(game)
        result = runner.run()
        self.assertEqual(result.status, "partial", result.message)
        self.assertIn("1001", result.partial)
        self.assertNotIn("常驻甲", {row["name"] for row in self.store.load(UID)})

    def test_missing_uid_stops_before_writing_anything(self):
        class NoUidGame(FakeGame):
            def screen(self):
                screen = super().screen()
                if screen.page == "record":
                    screen.uid = ""
                return screen

        game = NoUidGame()
        runner, session = self._runner(
            game, navigation_timeout=0.1, page_timeout=0.01,
        )
        result = runner.run()
        self.assertEqual(result.status, "failed")
        self.assertIn("UID", result.message)
        self.assertEqual(self.store.accounts(), [])
        self.assertEqual(game.clicks, session.attempted_clicks)


class GachaStorePartialTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)
        self.store = GachaStore(self.folder)

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def _record(name, time_text):
        return GachaRow(name, time_text, 4).to_record("2001")

    def test_partial_roundtrip_preserves_complete_merge_and_clear(self):
        gap = {"page": 2, "total": 3, "reason": "第 2 行的名字",
               "missing_min": 5, "missing_max": 10, "cut": True}
        staged = [self._record("角色甲", "2026-01-02 12:00:02")]
        self.assertEqual(self.store.set_partial(UID, "2001", staged, gap), (1, 1))
        # A complete merge keeps the staged partial pool intact.
        self.store.merge(UID, [self._record("角色乙", "2026-01-01 12:00:00")])
        self.assertEqual(len(self.store.load(UID)), 1)
        self.assertEqual(len(self.store.partial_records(UID)), 1)
        records, partial = self.store.load_with_partial(UID)
        self.assertEqual(len(records), 2)
        self.assertEqual(partial["2001"]["gap"]["reason"], "第 2 行的名字")
        # Saving complete records without an explicit partial map preserves it.
        self.store.save(UID, self.store.load(UID))
        self.assertIn("2001", self.store.partial(UID))
        self.assertTrue(self.store.clear_partial(UID, "2001"))
        self.assertEqual(self.store.partial(UID), {})
        self.assertFalse(self.store.clear_partial(UID, "2001"))
        self.assertEqual(len(self.store.load(UID)), 1)

    def test_partial_rejects_bad_shape_records_and_gap_without_touching_disk(self):
        path = self.folder / f"records_{UID}.json"
        self.store.set_partial(UID, "2001", [self._record("角色甲", "2026-01-02 12:00:00")],
                               {"page": 1, "total": 2})
        before = path.read_text(encoding="utf-8")
        with self.assertRaises(GachaStoreError):
            self.store.set_partial(UID, "", [], {"page": 1, "total": 1})
        with self.assertRaises(GachaStoreError):
            self.store.set_partial(UID, "2001", [self._record("角色甲", "2026-01-02 12:00:00")],
                                   {"page": 0, "total": 1})
        with self.assertRaises(GachaStoreError):
            self.store.set_partial(UID, "2001", [
                GachaRow("角色甲", "2026-01-02 12:00:00", 4).to_record("1001"),
            ], {"page": 1, "total": 1})
        self.assertEqual(path.read_text(encoding="utf-8"), before)
        path.write_text(json.dumps({
            "version": 1, "uid": UID, "records": [],
            "partial": {"2001": {"records": [], "gap": {"page": True, "total": 1}}},
        }), encoding="utf-8")
        raw = path.read_text(encoding="utf-8")
        with self.assertRaises(GachaStoreError):
            self.store.load(UID)
        self.assertEqual(path.read_text(encoding="utf-8"), raw)


class _DummySummary:
    pass


def _summary_with_records(count=4):
    records = []
    for index in range(count):
        records.append({
            "pool_id": "2001", "name": f"角色{index}",
            "item_type": "角色", "time": f"2026-01-{index + 1:02d} 12:00:00",
            "rarity": 5 if index == 0 else (4 if index == 1 else 3),
            "is_up": index == 0, "uid": UID,
        })
    normalised = gacha_analysis.normalise_records(UID, records)
    return gacha_analysis.summarise(normalised)


class GachaPosterTests(unittest.TestCase):
    def test_offscreen_poster_png_light_dark_and_partial_marker(self):
        import os
        import subprocess
        import sys
        import textwrap

        script = textwrap.dedent(
            """
            import os
            import tempfile
            from pathlib import Path
            from PySide6.QtCore import QCoreApplication
            from PySide6.QtGui import QImage
            from ok.ui.qt.common.config import Language, cfg
            cfg.language = Language.CHINESE_SIMPLIFIED
            from PySide6.QtWidgets import QApplication
            app = QApplication([])
            from src import gacha_analysis
            from src.gacha_poster import GachaImageError, render_summary_image, save_summary_image
            from src.gacha_store import GachaStore

            uid = "123456789"
            rows = []
            for index in range(5):
                rows.append({
                    "pool_id": "2001", "name": f"角色{index}", "item_type": "角色",
                    "time": f"2026-01-{index + 1:02d} 12:00:00",
                    "rarity": 5 if index == 0 else (4 if index == 1 else 3),
                    "is_up": index == 0, "uid": uid,
                })
            records = gacha_analysis.normalise_records(uid, rows)
            summary = gacha_analysis.summarise(records)
            partial = {"2001": {"page": 2, "total": 3, "reason": "第 2 行的星级"}}
            with tempfile.TemporaryDirectory() as folder:
                folder = Path(folder)
                for dark in (False, True):
                    image = render_summary_image(summary, dark=dark, partial=partial)
                    assert isinstance(image, QImage) and not image.isNull()
                    assert image.width() == 1080 and image.height() > 300
                    target = save_summary_image(
                        summary, folder / f"poster-{dark}.png", dark=dark, partial=partial,
                    )
                    assert target.exists() and target.stat().st_size > 2000
                    loaded = QImage(str(target))
                    assert not loaded.isNull() and loaded.width() == 1080
                plain = save_summary_image(summary, folder / "plain.png", dark=False)
                assert plain.exists()
                assert render_summary_image(summary, dark=False) != render_summary_image(
                    summary, dark=False, partial=partial)
                blocked = folder / "blocked"
                blocked.write_text("x", encoding="utf-8")
                try:
                    save_summary_image(summary, blocked / "x.png", dark=False)
                except (GachaImageError, OSError):
                    pass
                else:
                    raise AssertionError("unwritable target must fail")

                # Page export uses the safe filename only in the visible status.
                store = GachaStore(folder)
                store.save(uid, records)
                from PySide6.QtCore import QSettings
                from src.gacha_page import GachaPage
                from src.gacha_art_ui import GachaArtBridge
                from src.gacha_preferences import GachaPreferences
                settings = QSettings(str(folder / "page.ini"), QSettings.Format.IniFormat)
                page = GachaPage(
                    store, settings=settings, preferences=GachaPreferences(folder / "prefs.json"),
                    art_bridge=GachaArtBridge(None),
                )
                page.show()
                app.processEvents()
                page.refresh()
                saved = page.save_image(folder / "page-output.png")
                assert saved and Path(saved).exists() and Path(saved).stat().st_size > 1000, (
                    saved, page.status.text())
                assert "page-output.png" in page.status.text(), page.status.text()
                assert uid not in page.status.text(), page.status.text()
                assert str(folder) not in page.status.text(), page.status.text()
                # No records: save_image refuses without creating a file.
                empty_store = GachaStore(folder / "empty")
                empty_page = GachaPage(
                    empty_store, settings=settings,
                    preferences=GachaPreferences(folder / "prefs-empty.json"),
                    art_bridge=GachaArtBridge(None),
                )
                empty_page.show()
                app.processEvents()
                assert empty_page.save_image(folder / "should-not-exist.png") is None
                assert not (folder / "should-not-exist.png").exists()
                page.shutdown()
                empty_page.shutdown()
            print("POSTER-OK", flush=True)
            """
        )
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        with tempfile.TemporaryDirectory() as sandbox:
            env["APPDATA"] = sandbox
            env["XDG_CONFIG_HOME"] = sandbox
            result = subprocess.run(
                [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
                env=env, capture_output=True, text=True, encoding="utf-8", timeout=90,
            )
        output = f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("POSTER-OK", result.stdout, output)

    def test_poster_api_has_no_uid_or_path_input_and_privacy_copy(self):
        import inspect

        self.assertEqual(
            set(inspect.signature(render_summary_image).parameters),
            {"summary", "dark", "partial"},
        )
        self.assertEqual(
            set(inspect.signature(save_summary_image).parameters),
            {"summary", "target", "dark", "partial"},
        )
        source = (Path(__file__).resolve().parents[1] / "src" / "gacha_poster.py").read_text(
            encoding="utf-8",
        )
        self.assertIn("不含 UID 与本机路径", source)
        self.assertNotIn("account", inspect.signature(render_summary_image).parameters)
        self.assertNotIn("uid", inspect.signature(render_summary_image).parameters)
        # Summary data is the only source of painted pool/event content.
        summary = _summary_with_records()
        self.assertEqual(summary["total_pulls"], 4)
        self.assertNotIn("account", summary)


class GachaPageImportUiTests(unittest.TestCase):
    def test_page_game_import_worker_partial_marker_and_cancel_offscreen(self):
        import os
        import subprocess
        import sys
        import textwrap

        script = textwrap.dedent(
            """
            import tempfile
            import threading
            import time
            from pathlib import Path
            from PySide6.QtCore import QSettings
            from PySide6.QtWidgets import QApplication

            app = QApplication([])
            from ok.ui.qt.common.config import Language, cfg
            cfg.language = Language.CHINESE_SIMPLIFIED
            from src.gacha_art_ui import GachaArtBridge
            from src.gacha_import import GachaImportResult, GachaRow
            from src.gacha_page import GachaPage
            from src.gacha_preferences import GachaPreferences
            from src.gacha_store import GachaStore

            def pump(seconds=0.01):
                end = time.monotonic() + seconds
                while time.monotonic() < end:
                    app.processEvents()
                    time.sleep(0.002)

            def wait_idle(page, seconds=5.0):
                end = time.monotonic() + seconds
                while page._game_worker is not None and time.monotonic() < end:
                    pump(0.01)
                assert page._game_worker is None, "worker did not finish"
                pump(0.01)

            uid = "123456789"

            def partial_importer(store, progress, stop):
                progress("2001", 1, 1)
                record = GachaRow(
                    "角色甲", "2026-01-02 12:00:00", 5, True,
                ).to_record("2001")
                gap = {
                    "page": 2, "total": 3, "reason": "第 2 行的星级",
                    "missing_min": 5, "missing_max": 10, "cut": True,
                }
                store.set_partial(uid, "2001", [record], gap)
                return GachaImportResult(
                    uid=uid, read={"2001": 1}, added={"2001": 0},
                    partial={"2001": gap},
                    problems=["「限时剧目」（2001）第 2/3 页没读全（第 2 行的星级），已保留读到的 1 条，下次导入会补全"],
                    status="partial",
                    message="「限时剧目」（2001）第 2/3 页没读全（第 2 行的星级），已保留读到的 1 条，下次导入会补全",
                )

            with tempfile.TemporaryDirectory() as folder:
                folder = Path(folder)
                store = GachaStore(folder)
                settings = QSettings(str(folder / "page.ini"), QSettings.Format.IniFormat)
                page = GachaPage(
                    store, settings=settings,
                    preferences=GachaPreferences(folder / "prefs.json"),
                    art_bridge=GachaArtBridge(None),
                    game_importer=partial_importer,
                )
                page.show()
                pump(0.02)
                worker = page.start_game_import()
                assert worker is not None
                wait_idle(page)
                status = page.status.text()
                assert "没读全" in status, status
                assert "2001" in page._partial, page._partial
                assert "没读全" in page._partial_marker()
                assert "角色甲" in {row["name"] for row in page._records}
                assert "一键导入" in page.game_import_button.text(), page.game_import_button.text()
                assert page.save_image_button.isEnabled() or not page._records

                started = threading.Event()
                def blocking_importer(store, progress, stop):
                    started.set()
                    stop.wait(5.0)
                    return GachaImportResult(status="stopped", message="已取消导入。")

                page2 = GachaPage(
                    GachaStore(folder / "second"), settings=settings,
                    preferences=GachaPreferences(folder / "prefs2.json"),
                    art_bridge=GachaArtBridge(None),
                    game_importer=blocking_importer,
                )
                page2.show()
                pump(0.02)
                page2.start_game_import()
                deadline = time.monotonic() + 3.0
                while not started.is_set() and time.monotonic() < deadline:
                    pump(0.01)
                assert started.is_set()
                assert page2.cancel_game_import()
                wait_idle(page2)
                assert "取消" in page2.status.text() or "已停止" in page2.status.text(), page2.status.text()
                assert "一键导入" in page2.game_import_button.text()
                page.shutdown()
                page2.shutdown()
            print("GACHA-IMPORT-UI-OK", flush=True)
            """
        )
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["PYTHONIOENCODING"] = "utf-8"
        with tempfile.TemporaryDirectory() as sandbox:
            env["APPDATA"] = sandbox
            env["XDG_CONFIG_HOME"] = sandbox
            result = subprocess.run(
                [sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
                env=env, capture_output=True, text=True, encoding="utf-8", timeout=90,
            )
        output = f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        self.assertEqual(result.returncode, 0, output)
        self.assertIn("GACHA-IMPORT-UI-OK", result.stdout, output)


if __name__ == "__main__":
    unittest.main()
