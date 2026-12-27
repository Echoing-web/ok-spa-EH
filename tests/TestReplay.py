"""Tests for the offline replay tool (issue #22).

No real screenshots, videos or account data are committed: every frame used here is
generated in a temporary directory, and cardgame state goes to a throw-away directory.
"""
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from ok import Box

from src import replay
from src.cardgame.runner import FIX as CARD_FIX
from src.estate import CITY, ESC, ESTATE, HOME, MENU
from src.estate_reader import EstateReading, EstateView
from src.replay import (
    DailyReplaySession,
    Frame,
    ImageDirectorySource,
    Playback,
    ReplayError,
    ReplayOptions,
    VideoFileSource,
    diff_results,
    format_text,
    main,
    run_replay,
)


# --------------------------------------------------------------------- helpers
def _png_bytes(image):
    ok, encoded = cv2.imencode(".png", image)
    if not ok:
        raise RuntimeError("cv2.imencode failed")
    return encoded.tobytes()


def _write_solid_png(directory, name, bgr, size=(1920, 1080)):
    image = np.empty((size[1], size[0], 3), dtype=np.uint8)
    image[:, :] = bgr
    (Path(directory) / name).write_bytes(_png_bytes(image))


def _marker(image):
    return tuple(int(v) for v in image[0, 0][:3])


# scripted estate pages keyed by solid frame marker colour (BGR)
ESTATE_PAGE_COLORS = {
    HOME: (11, 21, 31),
    MENU: (41, 51, 61),
    CITY: (71, 81, 91),
    ESTATE: (101, 111, 121),
}


class _ScriptedEstateReader:
    """Reader stub decoding the page from the frame marker; decisions stay real."""

    def __init__(self, with_claim=False):
        self.with_claim = with_claim

    def read(self, image):
        page = {color: name for name, color in ESTATE_PAGE_COLORS.items()}[_marker(image)]
        buttons = {}
        if page == MENU:
            buttons = {"城中动向": (100, 200)}
        elif page == CITY:
            buttons = {"地产": (300, 400)}
        elif page == ESTATE and self.with_claim:
            buttons = {"当前可领取": (380, 500)}
        if page == ESTATE:
            view = EstateView(page=ESTATE, amount=(120, 300), rate=(10, 20),
                              balance=(500, 600), available=True, cooldown=None,
                              conflict=False)
        else:
            view = EstateView(page=page)
        return EstateReading(view=view, buttons=buttons)


def _estate_frames(directory, pages):
    for index, page in enumerate(pages):
        _write_solid_png(directory, f"{index:04d}.png", ESTATE_PAGE_COLORS[page])


ESTATE_WALK = [HOME, HOME, MENU, MENU, CITY, CITY, ESTATE, ESTATE,
               CITY, CITY, MENU, MENU, HOME, HOME]


# scripted cardgame pages keyed by solid frame marker colour (BGR)
CARD_CHALLENGE = (15, 25, 35)
CARD_LOBBY = (45, 55, 65)
CARD_LOADING = (75, 85, 95)


class _ScriptedCardOcr:
    """OCR stub: returns the labels the real CardGameRunner decision code expects."""

    def ocr(self, frame=None, threshold=0.0, **kwargs):
        if frame is None:
            return []
        color = _marker(frame)
        if color == CARD_CHALLENGE:
            return [Box(1660, 935, 40, 30, 0.99, "挑战")]
        if color == CARD_LOBBY:
            return [Box(1640, 980, 60, 30, 0.99, "开始竞秘")]
        if color == CARD_LOADING:
            return [Box(900, 500, 80, 30, 0.99, "加载中")]
        return []


def _write_card_frames(directory):
    _write_solid_png(directory, "0000.png", CARD_CHALLENGE)
    _write_solid_png(directory, "0001.png", CARD_CHALLENGE)
    _write_solid_png(directory, "0002.png", CARD_LOBBY)
    _write_solid_png(directory, "0003.png", CARD_LOADING)


def _make_ffmpeg_video(path, colors, fps=10, size=(320, 180)):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False, "ffmpeg executable not on PATH"
    raw = b"".join(
        np.full((size[1], size[0], 3), color, dtype=np.uint8).tobytes() for color in colors
    )
    cmd = [ffmpeg, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
           "-s", f"{size[0]}x{size[1]}", "-r", str(fps), "-i", "-", "-an",
           "-c:v", "mpeg4", "-q:v", "2", str(path)]
    try:
        done = subprocess.run(cmd, input=raw, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    if done.returncode != 0 or not Path(path).is_file():
        return False, done.stderr.decode("utf-8", "replace")[:200]
    return True, ""


# ------------------------------------------------------------------------ tests
class TestReplayCliSurface(unittest.TestCase):
    def test_help_lists_options_and_privacy_warning(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            with self.assertRaises(SystemExit) as caught:
                main(["--help"])
        self.assertEqual(caught.exception.code, 0)
        text = out.getvalue()
        for needle in ("--flow", "--sections", "--baseline", "--update-baseline",
                       "--output", "--frame-interval", "--start-index", "Offline replay",
                       "No real mouse/keyboard input", "Never commit"):
            self.assertIn(needle, text)
        self.assertEqual(err.getvalue(), "")

    def test_missing_input_exits_with_usage_error(self):
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as caught:
                main([])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("input", err.getvalue().lower())

    def test_sections_are_validated_per_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            err = io.StringIO()
            with redirect_stderr(err):
                with self.assertRaises(SystemExit) as caught:
                    main([tmp, "--flow", "estate", "--sections", "roam"])
            self.assertEqual(caught.exception.code, 2)
            self.assertIn("--sections", err.getvalue())
            err = io.StringIO()
            with redirect_stderr(err):
                with self.assertRaises(SystemExit) as caught:
                    main([tmp, "--flow", "rewards", "--sections", "activity"])
            self.assertEqual(caught.exception.code, 2)
            err = io.StringIO()
            with redirect_stderr(err):
                with self.assertRaises(SystemExit) as caught:
                    main([tmp, "--flow", "rewards", "--sections", "roam,roam"])
            self.assertEqual(caught.exception.code, 2)

    def test_baseline_and_update_baseline_are_mutually_exclusive(self):
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as caught:
                main(["x", "--baseline", "a.json", "--update-baseline", "b.json"])
        self.assertEqual(caught.exception.code, 2)

    def test_invalid_input_path_is_reported_as_replay_error(self):
        err = io.StringIO()
        with redirect_stderr(err):
            with self.assertRaises(SystemExit) as caught:
                main(["does-not-exist.frames", "--flow", "estate"])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("neither an image directory", err.getvalue())

    def test_replay_error_from_missing_directory(self):
        with self.assertRaises(ReplayError):
            ImageDirectorySource("definitely-missing-dir-12345")


class TestReplayFrameSources(unittest.TestCase):
    def test_image_directory_sorted_and_timed(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_solid_png(tmp, "b.png", (2, 2, 2), size=(64, 36))
            _write_solid_png(tmp, "a.png", (1, 1, 1), size=(64, 36))
            _write_solid_png(tmp, "c.jpg", (3, 3, 3), size=(64, 36))
            (Path(tmp) / "notes.txt").write_text("ignored", encoding="utf-8")
            frames = list(ImageDirectorySource(tmp, interval=0.25))
            self.assertEqual([frame.source for frame in frames], ["a.png", "b.png", "c.jpg"])
            self.assertEqual([frame.index for frame in frames], [0, 1, 2])
            self.assertEqual([frame.time for frame in frames], [0.0, 0.25, 0.5])
            self.assertEqual(frames[0].image.shape, (36, 64, 3))
            picked = list(ImageDirectorySource(tmp, interval=1.0, start=1, count=1))
            self.assertEqual([frame.source for frame in picked], ["b.png"])
            self.assertEqual(picked[0].index, 0)
            self.assertEqual(picked[0].time, 0.0)

    def test_image_directory_rejects_empty_and_bad_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ReplayError):
                ImageDirectorySource(tmp)
            _write_solid_png(tmp, "a.png", (0, 0, 0), size=(8, 8))
            with self.assertRaises(ReplayError):
                ImageDirectorySource(tmp, interval=0)
            with self.assertRaises(ReplayError):
                ImageDirectorySource(tmp, start=5)
            with self.assertRaises(ReplayError):
                ImageDirectorySource(tmp, count=0)

    def test_image_directory_rejects_corrupt_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "bad.png").write_bytes(b"not an image")
            frames = ImageDirectorySource(tmp)
            with self.assertRaises(ReplayError):
                list(frames)

    def test_video_source_decodes_frames_and_applies_start_time(self):
        colors = [(0, 0, 255), (0, 255, 0), (255, 0, 0), (0, 255, 255)]
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.avi"
            ok, reason = _make_ffmpeg_video(clip, colors, fps=10)
            if not ok:
                self.skipTest(f"video fixture could not be produced: {reason}")
            frames = list(VideoFileSource(clip))
            self.assertEqual(len(frames), 4)
            self.assertEqual([frame.time for frame in frames], [0.0, 0.1, 0.2, 0.3])
            for frame, color in zip(frames, colors):
                self.assertEqual(frame.image.shape, (180, 320, 3))
                self.assertEqual(frame.image.dtype, np.uint8)
                centre = frame.image[90, 160].astype(int)
                self.assertLess(int(np.abs(centre - np.array(color)).max()), 70)
            # start-time skips earlier frames; frame indices stay absolute
            late = list(VideoFileSource(clip, start_time=0.15))
            self.assertEqual([frame.time for frame in late], [0.2, 0.3])
            self.assertEqual([frame.index for frame in late], [2, 3])
            # fps override changes simulated timestamps
            fast = list(VideoFileSource(clip, fps=20))
            self.assertEqual([frame.time for frame in fast], [0.0, 0.05, 0.1, 0.15])

    def test_video_source_rejects_missing_file(self):
        with self.assertRaises(ReplayError):
            VideoFileSource("no-such-video.mp4")

    def test_playback_clock_semantics_and_end_of_input(self):
        frames = [Frame(0, 0.0, np.zeros((4, 4, 3), np.uint8), "a", 0.5),
                  Frame(1, 0.5, np.zeros((4, 4, 3), np.uint8), "b", 0.5),
                  Frame(2, 1.0, np.zeros((4, 4, 3), np.uint8), "c", 0.5)]
        playback = Playback(frames)
        self.assertEqual(playback.begin().index, 0)
        self.assertEqual(playback.frame_at(0.2).index, 0)
        self.assertEqual(playback.frame_at(0.5).index, 1)
        self.assertEqual(playback.frame_at(1.0).index, 2)
        self.assertEqual(playback.frame_at(1.2).index, 2)  # last frame stays current for its duration
        self.assertIsNone(playback.frame_at(1.51))         # past it: input is over
        # A frame without a duration is valid only at its own timestamp.
        undated = Playback([Frame(0, 0.0, np.zeros((4, 4, 3), np.uint8), "a")])
        self.assertEqual(undated.frame_at(0.0).index, 0)
        self.assertIsNone(undated.frame_at(0.1))
        late = Playback(frames, start_time=0.6)
        self.assertEqual(late.begin().index, 1)
        with self.assertRaises(ReplayError):
            Playback(frames, start_time=5.0)

    def test_daily_replay_session_records_actions_without_real_input(self):
        frames = [Frame(0, 0.0, np.full((8, 8, 3), 7, np.uint8), "a"),
                  Frame(1, 0.5, np.full((8, 8, 3), 9, np.uint8), "b"),
                  Frame(2, 1.0, np.full((8, 8, 3), 11, np.uint8), "c")]
        session = DailyReplaySession(Playback(frames), ocr_task=None)
        self.assertFalse(session.stopped())
        self.assertEqual(int(session.capture()[0, 0, 0]), 7)
        session.click(12.9, 34.2)
        session.sleep(0.5)
        self.assertEqual(int(session.capture()[0, 0, 0]), 9)
        session.press("Esc")
        session.scroll(5, 6, 2)
        self.assertEqual(session.actions, [
            {"frame": 0, "time": 0.0, "kind": "click", "x": 12, "y": 34},
            {"frame": 1, "time": 0.5, "kind": "press", "key": "Esc"},
            {"frame": 1, "time": 0.5, "kind": "scroll", "x": 5, "y": 6, "count": 2},
        ])
        self.assertTrue(session.foreground())
        self.assertEqual(session.input_ready(), (True, "", ""))
        session.sleep(1.0)  # t=1.5 is past the last frame (1.0)
        self.assertTrue(session.stopped())
        self.assertIsNone(session.capture())


class TestReplayEstateRegression(unittest.TestCase):
    def _run(self, tmp, pages, *, with_claim=False, **options):
        _estate_frames(tmp, pages)
        frames_factory = lambda: iter(ImageDirectorySource(tmp))
        opts = ReplayOptions(flow="estate", **options)
        return run_replay("estate", frames_factory, None, opts,
                          estate_reader_factory=lambda task: _ScriptedEstateReader(with_claim))

    def test_walkthrough_actions_and_summary_are_stable(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(tmp, ESTATE_WALK)
            self.assertEqual([row["page"] for row in result["frames"]], ESTATE_WALK)
            self.assertEqual([row["frame"] for row in result["frames"]], list(range(14)))
            actions = result["actions"]
            self.assertEqual([a["frame"] for a in actions], [1, 3, 5, 7, 9, 11])
            self.assertEqual(
                [(a["kind"], a["target"], a.get("source")) for a in actions],
                [
                    ("key", ESC, HOME),
                    ("click", "城中动向", MENU),
                    ("click", "地产", CITY),
                    ("key", ESC, ESTATE),
                    ("key", ESC, CITY),
                    ("key", ESC, MENU),
                ],
            )
            self.assertEqual(actions[1]["point"], [100, 200])
            self.assertEqual(actions[2]["point"], [300, 400])
            # actions are attached to the frame that was current when proposed
            for frame, action in zip([1, 3, 5, 7, 9, 11], actions):
                self.assertEqual(result["frames"][frame]["actions"], [action])
            # the estate page reading exposes amount/rate/balance as numbers
            self.assertEqual(result["frames"][6]["readings"]["amount"], [120, 300])
            self.assertEqual(result["frames"][6]["readings"]["rate"], [10, 20])
            self.assertEqual(result["frames"][6]["readings"]["balance"], [500, 600])
            summary = result["summary"]
            self.assertTrue(summary["finished"])
            self.assertTrue(summary["returned_home"])
            self.assertEqual(summary["outcome"], "read_only")
            self.assertFalse(summary["confirmed"])

    def test_claim_mode_proposes_click_without_sending_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = self._run(tmp, ESTATE_WALK, with_claim=True,
                               estate_read_only=False)
            actions = results["actions"]
            self.assertEqual(
                [(a["frame"], a["kind"], a["target"], a.get("source")) for a in actions],
                [
                    (1, "key", ESC, HOME),
                    (3, "click", "城中动向", MENU),
                    (5, "click", "地产", CITY),
                    (7, "click", "当前可领取", ESTATE),
                ],
            )
            self.assertEqual(actions[3]["time"], 3.5)
            self.assertEqual(actions[3]["point"], [380, 500])
            self.assertEqual(results["frames"][7]["actions"], [actions[3]])
            # The synthetic frames after the click never show a cleared
            # receipt, so the run must not claim confirmation.
            self.assertFalse(results["summary"]["finished"])
            self.assertFalse(results["summary"]["confirmed"])
            # Proposed actions are only recorded; nothing was clicked.
            self.assertTrue(all(a["source"] in {HOME, MENU, CITY, ESTATE}
                                for a in actions))

    def test_single_frame_is_not_stable_and_proposes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(tmp, [MENU])
            self.assertEqual(result["actions"], [])
            self.assertEqual(result["frames"][0]["actions"], [])

    def test_baseline_diff_detects_recognition_and_decision_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(tmp, ESTATE_WALK)
            baseline = json.loads(json.dumps(result, ensure_ascii=False))
            self.assertEqual(diff_results(baseline, result), [])

            changed_decision = json.loads(json.dumps(result))
            changed_decision["actions"][1]["target"] = "待办事项"
            diffs = diff_results(baseline, changed_decision)
            self.assertTrue(diffs)
            self.assertTrue(any("actions[1].target" in line for line in diffs))

            changed_recognition = json.loads(json.dumps(result))
            changed_recognition["frames"][6]["page"] = "CITY"
            diffs = diff_results(baseline, changed_recognition)
            self.assertTrue(any("frames[6].page" in line for line in diffs))

            changed_count = json.loads(json.dumps(result))
            changed_count["actions"].append({"frame": 13, "kind": "key"})
            self.assertTrue(diff_results(baseline, changed_count))

    def test_text_report_is_compact_and_includes_actions(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self._run(tmp, ESTATE_WALK)
            text = format_text(result)
            self.assertIn("replay flow=estate frames=14 actions=6", text)
            self.assertIn("#0001 t=0.500 page=HOME", text)
            self.assertIn("action=key Esc (HOME)", text)
            self.assertIn("action=click 城中动向 (100,200)", text)
            self.assertIn("summary=", text)
            # OCR text/account strings are never part of the output schema
            self.assertNotIn("UID", text)


class TestReplayCardgameRegression(unittest.TestCase):
    def _result(self, tmp):
        frames_factory = lambda: iter(ImageDirectorySource(tmp))
        return run_replay("cardgame", frames_factory, _ScriptedCardOcr(),
                          ReplayOptions(flow="cardgame"))

    def test_campaign_runner_proposes_clicks_and_stops_at_input_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_card_frames(tmp)
            result = self._result(tmp)
            self.assertEqual([row["page"] for row in result["frames"]],
                             ["campaign", "campaign", "campaign", "unknown"])
            self.assertEqual(result["frames"][0]["readings"]["ocr_lines"], 1)
            self.assertEqual(result["frames"][0]["readings"]["status"], {})
            actions = result["actions"]
            self.assertEqual([a["frame"] for a in actions], [0, 2])
            self.assertEqual(
                [(a["kind"], a["x"], a["y"]) for a in actions],
                [("click", CARD_FIX["挑战"][0], CARD_FIX["挑战"][1]),
                 ("click", CARD_FIX["开始竞秘"][0], CARD_FIX["开始竞秘"][1])],
            )
            self.assertEqual(actions[0]["time"], 0.0)
            self.assertEqual(actions[1]["time"], 1.2)
            self.assertIn("回放输入已结束", result["summary"]["error"])
            self.assertEqual(result["summary"]["outcome"], "stopped")
            self.assertIsNone(result["summary"]["result"])
            self.assertEqual(result["frames"][0]["actions"], [actions[0]])
            self.assertEqual(result["frames"][2]["actions"], [actions[1]])

    def test_cardgame_replay_does_not_create_configs(self):
        with tempfile.TemporaryDirectory() as tmp:
            frames_dir = Path(tmp) / "frames"
            frames_dir.mkdir()
            _write_card_frames(frames_dir)
            work = Path(tmp) / "cwd"
            work.mkdir()
            previous = os.getcwd()
            os.chdir(work)
            try:
                result = self._result(frames_dir)
            finally:
                os.chdir(previous)
            self.assertEqual(len(result["actions"]), 2)
            self.assertFalse((work / "configs").exists())
            self.assertEqual(list(work.iterdir()), [])

    def test_baseline_diff_detects_cardgame_decision_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            _write_card_frames(tmp)
            result = self._result(tmp)
            baseline = json.loads(json.dumps(result, ensure_ascii=False))
            self.assertEqual(diff_results(baseline, result), [])
            changed = json.loads(json.dumps(result))
            changed["actions"][0]["x"] = 1
            diffs = diff_results(baseline, changed)
            self.assertTrue(any("actions[0].x" in line for line in diffs))

    def test_cli_outputs_json_text_and_enforces_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            frames_dir = Path(tmp) / "frames"
            frames_dir.mkdir()
            _write_card_frames(frames_dir)
            output = Path(tmp) / "replay.json"
            bad = Path(tmp) / "bad.json"
            updated = Path(tmp) / "updated.json"
            fake = _ScriptedCardOcr()

            out, err = io.StringIO(), io.StringIO()
            with mock.patch("src.replay.LocalOcrTask", return_value=fake), \
                    redirect_stdout(out), redirect_stderr(err):
                code = main([str(frames_dir), "--flow", "cardgame",
                             "--output", str(output)])
            self.assertEqual(code, 0, err.getvalue())
            self.assertTrue(output.is_file())
            data = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(data["flow"], "cardgame")
            self.assertEqual(len(data["frames"]), 4)
            self.assertEqual(len(data["actions"]), 2)
            self.assertIn("#0000", out.getvalue())  # text report printed alongside --output

            out, err = io.StringIO(), io.StringIO()
            with mock.patch("src.replay.LocalOcrTask", return_value=fake), \
                    redirect_stdout(out), redirect_stderr(err):
                code = main([str(frames_dir), "--flow", "cardgame", "--text",
                             "--baseline", str(output)])
            self.assertEqual(code, 0, err.getvalue())
            self.assertIn("baseline matches", err.getvalue())
            self.assertIn("replay flow=cardgame frames=4 actions=2", out.getvalue())
            self.assertIn("action=click (1680,950)", out.getvalue())

            tampered = json.loads(output.read_text(encoding="utf-8"))
            tampered["actions"][1]["x"] = 123
            bad.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with mock.patch("src.replay.LocalOcrTask", return_value=fake), \
                    redirect_stdout(out), redirect_stderr(err):
                code = main([str(frames_dir), "--flow", "cardgame",
                             "--baseline", str(bad)])
            self.assertEqual(code, 1)
            self.assertIn("baseline mismatch", err.getvalue())
            self.assertIn("actions[1].x", err.getvalue())

            out, err = io.StringIO(), io.StringIO()
            with mock.patch("src.replay.LocalOcrTask", return_value=fake), \
                    redirect_stdout(out), redirect_stderr(err):
                code = main([str(frames_dir), "--flow", "cardgame",
                             "--update-baseline", str(updated)])
            self.assertEqual(code, 0, err.getvalue())
            self.assertTrue(updated.is_file())
            self.assertEqual(diff_results(data,
                                          json.loads(updated.read_text(encoding="utf-8"))), [])
            self.assertFalse((Path(tmp) / "configs").exists())

    def test_cli_rejects_unreadable_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            frames_dir = Path(tmp) / "frames"
            frames_dir.mkdir()
            _write_card_frames(frames_dir)
            bad = Path(tmp) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            fake = _ScriptedCardOcr()
            out, err = io.StringIO(), io.StringIO()
            with mock.patch("src.replay.LocalOcrTask", return_value=fake), \
                    redirect_stdout(out), redirect_stderr(err):
                code = main([str(frames_dir), "--flow", "cardgame",
                             "--baseline", str(bad)])
            self.assertEqual(code, 2)
            self.assertIn("not valid JSON", err.getvalue())


if __name__ == "__main__":
    unittest.main()
