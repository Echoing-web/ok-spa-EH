"""Offline replay core for issue #22: feed recorded frames through the real readers/runners.

The replay tool never sends mouse/keyboard input, never launches the game and never
writes ``configs/``.  It reuses existing recognition and decision code by injecting
fake sessions that only record what *would* have been done:

* ``estate``   - :class:`src.estate_reader.EstateReader` + pure :class:`src.estate.EstateRun`
* ``rewards``  - :class:`src.daily_rewards.DailyRewardsRunner` with an offline session
* ``extras``   - :class:`src.daily_extras.DailyExtrasRunner` with an offline session
* ``cardgame`` - :class:`src.cardgame.runner.CardGameRunner` with an offline session

Input formats
-------------
* Image directory: ``*.png`` / ``*.jpg`` / ``*.jpeg`` / ``*.bmp`` / ``*.webp`` sorted by
  file name.  Frame ``i`` gets time ``i * --frame-interval`` (default 0.5 s).  Time is
  simulated, so the runner's real polling/stability rules are exercised without waiting.
* Video file: decoded with ``cv2.VideoCapture`` when the installed OpenCV build has it,
  otherwise by piping raw BGR frames from an external ``ffmpeg`` executable (``ffprobe``
  supplies size/fps).  Timestamps are frame index / fps.  ``ok-opencv-minimal`` in this
  repository's venv has no video decoder, so external ffmpeg is the normal path here.

Output
------
For each frame: frame index, simulated time, recognised page, key readings, and the
actions the existing runner proposed while that frame was current.  JSON is the primary
format (``--output``); ``--text`` prints a compact human-readable report.  OCR text is
not dumped: only page ids, readings and action targets are emitted, so baselines do not
carry whole-frame screenshots, video or account text.

Baseline regression workflow
----------------------------
1. Produce a baseline JSON once from an approved, de-identified recording::

       python tools/replay.py shots/ --flow cardgame --output tests/baselines/cardgame.json

   Frame files themselves stay outside the repository.  Review the JSON before commit.
2. Run the same command again with ``--baseline tests/baselines/cardgame.json``.  Any
   recognition or decision change alters page ids, readings or proposed actions, so the
   tool exits with code 1 and prints a path-based diff.
3. To accept an intentional change, re-run with ``--update-baseline PATH`` (or
   ``--output PATH``), review the diff, then commit only the small JSON baseline.
   Never update a baseline blindly; discuss recognition changes with a reviewer first.

Replay proves recognition/decision reproducibility on the given frames only.  It is not
live-game verification: it cannot prove that a click lands, that input guards hold on a
real window, or that the game accepts an action.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from contextlib import redirect_stdout
from dataclasses import asdict, dataclass, is_dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

import cv2
import numpy as np

SCHEMA_VERSION = 1
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".bmp", ".webp")
VIDEO_EXTENSIONS = (".mp4", ".avi", ".mkv", ".mov", ".webm", ".m4v", ".flv", ".wmv")
DEFAULT_IMAGE_INTERVAL = 0.5
FLOWS = ("estate", "rewards", "extras", "cardgame")
REWARD_SECTIONS = ("roam", "pass", "plan")
EXTRAS_SECTIONS = (
    "signin", "forecast", "reputation", "achievement", "exploration",
    "monthly", "mail",
)
CARDGAME_MODES = ("campaign", "single", "pilot")


class ReplayError(RuntimeError):
    """A replay input or configuration problem suitable for showing to the user."""


# --------------------------------------------------------------------------- frames
@dataclass
class Frame:
    index: int
    time: float
    image: np.ndarray
    source: str = ""
    duration: float | None = None


def _imread(path: Path) -> np.ndarray:
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
    except OSError as exc:
        raise ReplayError(f"Cannot read image {path.name}: {exc}") from exc
    image = cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None
    if image is None:
        raise ReplayError(f"Cannot decode image {path.name}")
    return image


def _round_time(value: float) -> float:
    return round(float(value), 3)


class ImageDirectorySource:
    """Sorted image directory where each image is one frame on a simulated clock."""

    def __init__(self, directory: str | Path, *, interval: float = DEFAULT_IMAGE_INTERVAL,
                 start: int = 0, count: int | None = None):
        self.directory = Path(directory)
        if not self.directory.is_dir():
            raise ReplayError(f"Not an image directory: {self.directory}")
        if isinstance(interval, bool) or not float(interval) > 0:
            raise ReplayError("--frame-interval must be a positive number")
        self.interval = float(interval)
        files = sorted(
            (p for p in self.directory.iterdir()
             if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS),
            key=lambda p: p.name,
        )
        if not files:
            raise ReplayError(
                "No images found (supported: " + ", ".join(IMAGE_EXTENSIONS) + ")"
            )
        if start < 0 or start >= len(files):
            raise ReplayError(f"--start-index {start} is outside 0..{len(files) - 1}")
        if count is not None and count <= 0:
            raise ReplayError("--count must be a positive integer")
        files = files[start:] if count is None else files[start:start + count]
        if not files:
            raise ReplayError("The selected image range is empty")
        self.files = files

    def __iter__(self) -> Iterator[Frame]:
        for position, path in enumerate(self.files):
            yield Frame(position, _round_time(position * self.interval),
                        _imread(path), path.name, self.interval)


def _ffmpeg_exe() -> str | None:
    return shutil.which("ffmpeg")


def _ffprobe_exe(ffmpeg: str | None) -> str | None:
    found = shutil.which("ffprobe")
    if found or not ffmpeg:
        return found
    sibling = Path(ffmpeg).with_name("ffprobe.exe" if ffmpeg.lower().endswith(".exe") else "ffprobe")
    return str(sibling) if sibling.is_file() else None


def _parse_fraction(value: Any) -> float | None:
    try:
        text = str(value)
        if "/" in text:
            num, den = text.split("/", 1)
            result = float(num) / float(den)
        else:
            result = float(text)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return result if result > 0 else None


def _probe_video(path: Path) -> tuple[int, int, float | None]:
    ffmpeg = _ffmpeg_exe()
    ffprobe = _ffprobe_exe(ffmpeg)
    if not ffprobe:
        raise ReplayError("ffprobe is required for video replay without cv2.VideoCapture")
    cmd = [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
           "stream=width,height,avg_frame_rate,r_frame_rate", "-of", "json", str(path)]
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ReplayError(f"Could not run ffprobe: {exc}") from exc
    if done.returncode != 0:
        raise ReplayError(f"ffprobe failed for {path.name}: {done.stderr.strip()[:300]}")
    try:
        stream = (json.loads(done.stdout).get("streams") or [None])[0]
    except (ValueError, AttributeError):
        stream = None
    if not isinstance(stream, dict):
        raise ReplayError(f"No video stream found in {path.name}")
    try:
        width, height = int(stream["width"]), int(stream["height"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ReplayError(f"ffprobe did not report video size for {path.name}") from exc
    fps = _parse_fraction(stream.get("avg_frame_rate")) or _parse_fraction(stream.get("r_frame_rate"))
    return width, height, fps


class VideoFileSource:
    """Video file decoded frame by frame (cv2.VideoCapture, else external ffmpeg)."""

    def __init__(self, path: str | Path, *, fps: float | None = None,
                 start_time: float = 0.0):
        self.path = Path(path)
        if not self.path.is_file():
            raise ReplayError(f"Not a file: {self.path}")
        if start_time < 0:
            raise ReplayError("--start-time must not be negative")
        if fps is not None and not float(fps) > 0:
            raise ReplayError("--video-fps must be a positive number")
        self.fps_override = float(fps) if fps is not None else None
        self.start_time = float(start_time)

    def __iter__(self) -> Iterator[Frame]:
        capture = getattr(cv2, "VideoCapture", None)
        if capture is not None:
            yield from self._iter_cv2(capture)
            return
        ffmpeg = _ffmpeg_exe()
        if not ffmpeg:
            raise ReplayError(
                "Video replay needs an OpenCV build with cv2.VideoCapture or an ffmpeg "
                "executable on PATH; this environment has neither."
            )
        yield from self._iter_ffmpeg(ffmpeg)

    def _iter_cv2(self, capture) -> Iterator[Frame]:
        cap = capture(str(self.path))
        if not cap.isOpened():
            raise ReplayError(f"OpenCV could not open video {self.path.name}")
        try:
            fps = self.fps_override or float(cap.get(cv2.CAP_PROP_FPS) or 0) or 30.0
            index = 0
            frame_duration = 1.0 / fps
            while True:
                ok, image = cap.read()
                if not ok or image is None:
                    break
                time = index / fps
                if time + 1e-9 >= self.start_time:
                    yield Frame(index, _round_time(time), image, self.path.name,
                                frame_duration)
                index += 1
        finally:
            cap.release()

    def _iter_ffmpeg(self, ffmpeg: str) -> Iterator[Frame]:
        width, height, probed_fps = _probe_video(self.path)
        fps = self.fps_override or probed_fps or 30.0
        cmd = [ffmpeg, "-v", "error", "-i", str(self.path), "-map", "0:v:0",
               "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as exc:
            raise ReplayError(f"Could not run ffmpeg: {exc}") from exc
        frame_bytes = width * height * 3
        index = 0
        frame_duration = 1.0 / fps
        try:
            while True:
                raw = proc.stdout.read(frame_bytes)
                if not raw or len(raw) < frame_bytes:
                    break
                image = np.frombuffer(raw, dtype=np.uint8).reshape(height, width, 3).copy()
                time = index / fps
                if time + 1e-9 >= self.start_time:
                    yield Frame(index, _round_time(time), image, self.path.name,
                                frame_duration)
                index += 1
        finally:
            try:
                proc.stdout.close()
            except Exception:
                pass
            try:
                proc.stderr.close()
            except Exception:
                pass
            code = proc.wait()
        if index == 0:
            raise ReplayError(
                f"ffmpeg decoded no frames from {self.path.name} (exit {code}); the file "
                "may not be a supported video."
            )


class Playback:
    """Random-access-by-simulated-clock view with a minimal buffered look-ahead.

    ``frame_at(t)`` returns the latest frame whose time is <= ``t``.  The last frame
    stays on screen for its ``duration`` (the image interval or video frame period)
    and is then gone; without a duration it is valid only at its own timestamp.
    Once the playback is over ``frame_at`` returns ``None``; runners interpret that
    as end of input.

    ``start_time`` is the simulated clock time at which the replay begins.  The
    screen at that moment is the latest frame at or before it (frames strictly
    before ``start_time`` are not skipped as long as they are still on screen).
    When ``start_time`` is before the first frame, playback starts at the first
    frame's own time.  A ``start_time`` after every frame has expired raises
    :class:`ReplayError`.
    """

    def __init__(self, frames: Iterable[Frame], start_time: float = 0.0):
        self._iter = iter(frames)
        self._next: Frame | None = None
        self.current: Frame | None = None
        self._pull()
        if self._next is None:
            raise ReplayError("The replay input contains no frames")
        start = float(start_time)
        while self._next is not None and self._next.time <= start + 1e-9:
            self.current = self._next
            self._pull()
        if self.current is None:
            # start_time is before the first frame: begin at that frame's time.
            self.start_time = float(self._next.time)
        elif self._next is None and start > self._last_limit():
            raise ReplayError("--start-time is after the end of the replay input")
        else:
            self.start_time = start

    def _last_limit(self) -> float:
        assert self.current is not None
        return self.current.time + (self.current.duration or 0.0)

    def _pull(self) -> None:
        try:
            self._next = next(self._iter)
        except StopIteration:
            self._next = None

    def _advance(self, t: float) -> None:
        while self._next is not None and self._next.time <= t + 1e-9:
            self.current = self._next
            self._pull()

    def begin(self) -> Frame:
        self._advance(self.start_time)
        return self.current  # type: ignore[return-value]

    def frame_at(self, t: float) -> Frame | None:
        self._advance(t)
        current = self.current
        if current is None:
            return None
        if self._next is None:
            # The last frame stays available for its duration (image interval or
            # video frame period).  Without a duration it is valid only at its
            # own timestamp.
            limit = current.time + (current.duration or 0.0)
            if t > limit + 1e-9:
                return None
        return current

    @property
    def current_index(self) -> int:
        return self.current.index if self.current is not None else -1


# ------------------------------------------------------------------------------ OCR
def _default_ocr_engine():
    import logging

    from onnxocr.onnx_paddleocr import ONNXPaddleOcr

    logging.getLogger("replay.ocr").setLevel(logging.ERROR)
    return ONNXPaddleOcr(use_angle_cls=False, logger=logging.getLogger("replay.ocr"))


class LocalOcrTask:
    """Task-shaped OCR adapter (``ocr(frame=..., threshold=...)``) for offline replay.

    The engine is created lazily so ``--help`` and unit tests never load OCR models.
    Box construction mirrors the offline OCR wrapper used by ``tests/TestEstateReader.py``
    and the repository's OnnxOCR adapter: axis-aligned extent of every polygon corner.
    """

    def __init__(self, engine_factory: Callable[[], Any] | None = None):
        self._engine = None
        self._factory = engine_factory or _default_ocr_engine

    def _get_engine(self):
        if self._engine is None:
            self._engine = self._factory()
        return self._engine

    def ocr(self, frame=None, threshold: float = 0.0, **kwargs):
        if frame is None:
            return []
        from ok.feature.Box import Box

        engine = self._get_engine()
        result = engine.ocr(frame, det=True, rec=True, cls=False)
        rows = result[0] if result else []
        boxes = []
        for row in rows or ():
            try:
                corners, (text, score) = row
                score = float(score)
            except (TypeError, ValueError):
                continue
            if score < float(threshold):
                continue
            xs = [float(point[0]) for point in corners]
            ys = [float(point[1]) for point in corners]
            width, height = max(xs) - min(xs), max(ys) - min(ys)
            if width <= 0 or height <= 0:
                continue
            boxes.append(Box(min(xs), min(ys), width, height, score, str(text)))
        return boxes


def _plain(value: Any) -> Any:
    """Convert tuples/dataclasses/numpy scalars into JSON-friendly values."""
    if is_dataclass(value) and not isinstance(value, type):
        value = asdict(value)
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_plain(item) for item in value]
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, Path):
        return str(value)
    return value


# ------------------------------------------------------------------------- actions
class _RecordedSession:
    """Common fake-session surface: simulated clock + recorded, never-sent input."""

    def __init__(self, playback: Playback):
        self.playback = playback
        self.clock = float(playback.start_time)
        self.actions: list[dict[str, Any]] = []
        self.notes: list[str] = []
        playback.begin()

    def now(self) -> float:
        return self.clock

    def sleep(self, seconds) -> None:
        try:
            seconds = float(seconds)
        except (TypeError, ValueError):
            return
        if seconds > 0 and seconds == seconds:  # ignore negatives/NaN
            self.clock += seconds

    def _record(self, kind: str, **fields: Any) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "frame": self.playback.current_index,
            "time": _round_time(self.clock),
            "kind": kind,
        }
        for key, value in fields.items():
            if value is not None:
                entry[key] = value
        self.actions.append(entry)
        return entry

    def log(self, *args: Any) -> None:
        self.notes.append(" ".join(str(arg) for arg in args))


class DailyReplaySession(_RecordedSession):
    """Fake :class:`TaskRewardsSession` for DailyRewardsRunner / DailyExtrasRunner.

    ``click``/``press``/``scroll`` only append to ``actions``; no backend is imported or
    called.  ``task`` exists solely so readers can call ``task.ocr(...)``.
    """

    def __init__(self, playback: Playback, ocr_task: Any):
        self.task = ocr_task
        self._geometry = None
        super().__init__(playback)

    def _frame(self) -> Frame | None:
        return self.playback.frame_at(self.clock)

    def stopped(self) -> bool:
        return self._frame() is None

    def foreground(self) -> bool:
        return True

    def input_ready(self, *, owned_controls=()):
        return True, "", ""

    def capture(self):
        frame = self._frame()
        return None if frame is None else frame.image

    def set_frame_geometry(self, geometry) -> None:
        self._geometry = geometry

    def click(self, x, y) -> None:
        self._record("click", x=int(x), y=int(y))

    def press(self, key) -> None:
        self._record("press", key=str(key))

    def scroll(self, x, y, count) -> None:
        self._record("scroll", x=int(x), y=int(y), count=int(count))


def _cardgame_lines(boxes: Iterable[Any]) -> list[dict[str, Any]]:
    """Map OCR boxes to CardGameRunner's line shape (same rules as CardSession.ocr)."""
    from src.cardgame.adapter import clean_ocr_text

    lines: list[dict[str, Any]] = []
    for box in boxes or ():
        name = clean_ocr_text(getattr(box, "name", "") or "")
        if not name or "UID" in name.upper():
            continue
        x = int(round(float(getattr(box, "x", 0))))
        y = int(round(float(getattr(box, "y", 0))))
        width = float(getattr(box, "width", 0) or 0)
        height = float(getattr(box, "height", 0) or 0)
        cx = int(round(x + width / 2))
        cy = int(round(y + height / 2))
        # The account corner is never passed to decision code (same as CardSession.ocr).
        if cx < 420 and cy > 1035:
            continue
        lines.append({"t": name, "x": x, "y": y, "cx": cx, "cy": cy})
    return lines


class CardgameReplaySession(_RecordedSession):
    """Fake CardSession driving CardGameRunner without any foreground input."""

    def __init__(self, playback: Playback, ocr_task: Any, state_dir: str | Path):
        self.state_dir = Path(state_dir)
        self._ocr_task = ocr_task
        super().__init__(playback)

    def screen(self) -> np.ndarray:
        from src.cardgame.adapter import reference_frame
        from src.cardgame.errors import CardGameExit

        frame = self.playback.frame_at(self.clock)
        if frame is None:
            raise CardGameExit("回放输入已结束，停止")
        return reference_frame(frame.image)

    def ocr(self, frame) -> list[dict[str, Any]]:
        return _cardgame_lines(self._ocr_task.ocr(frame=frame))

    def click(self, x, y, delay: float = 0.7) -> None:
        self._record("click", x=int(round(float(x))), y=int(round(float(y))))
        self.sleep(delay)

    def save(self, frame, tag=None):
        # Privacy: debug frames are never persisted by replay.
        return None


# ------------------------------------------------------------------------- analysis
def _frame_row(frame: Frame, page: str, readings: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "frame": frame.index,
        "time": _round_time(frame.time),
        "page": page,
        "readings": _plain(readings or {}),
        "actions": [],
    }


def _attach_actions(rows: list[dict[str, Any]], actions: list[dict[str, Any]]) -> None:
    by_index = {row["frame"]: row for row in rows}
    for action in actions:
        row = by_index.get(action.get("frame"))
        if row is not None:
            row["actions"].append(action)


def _estate_readings(reading: Any) -> dict[str, Any]:
    view = reading.view
    return {
        "amount": list(view.amount),
        "rate": list(view.rate),
        "balance": list(view.balance),
        "available": bool(view.available),
        "cooldown": view.cooldown,
        "conflict": bool(view.conflict),
        "ready": bool(view.ready),
        "buttons": {str(key): list(point) for key, point in (reading.buttons or {}).items()},
        "reason": reading.reason or "",
    }


def _replay_estate(frames_factory, ocr_task, options, reader_factory=None) -> dict[str, Any]:
    from src.estate_reader import EstateReader
    from src.estate import EstateRun

    frames = [frame for frame in frames_factory()
              if frame.time + 1e-9 >= options.start_time]
    if not frames:
        return _result("estate", [], [], {
            "outcome": None, "finished": False, "confirmed": False,
            "returned_home": False, "notes": [],
        })
    reader = reader_factory(ocr_task) if reader_factory is not None else EstateReader(ocr_task)
    run = EstateRun(frames[0].time, read_only=options.estate_read_only,
                    accept_one_extra=options.estate_accept_one_extra)
    rows: list[dict[str, Any]] = []
    actions: list[dict[str, Any]] = []
    for frame in frames:
        reading = reader.read(frame.image)
        action = run.tick(reading, frame.time)
        row = _frame_row(frame, reading.view.page, _estate_readings(reading))
        if reading.view.page == "UNKNOWN" and reading.reason:
            row["readings"]["reader_reason"] = reading.reason
        if action is not None:
            entry = {
                "frame": frame.index,
                "time": _round_time(frame.time),
                "kind": action.kind,
                "target": action.target,
                "source": action.source,
            }
            if action.point is not None:
                entry["point"] = list(action.point)
            actions.append(entry)
            row["actions"].append(entry)
        rows.append(row)
    summary = {
        "outcome": run.outcome,
        "finished": bool(run.finished),
        "confirmed": bool(run.confirmed),
        "returned_home": bool(run.home),
        "notes": list(run.notes),
    }
    return _result("estate", rows, actions, summary)


def _daily_page(reader, image) -> tuple[str, dict[str, Any]]:
    from src.daily_rewards_reader import gray, normalize_frame

    normalized = normalize_frame(image)
    if normalized is None:
        return "invalid_frame", {"error": "not a usable 16:9 BGR frame"}
    g = gray(normalized)
    scene = reader.scene(normalized)
    world = bool(reader.world(g))
    menu = bool(reader.is_menu(g))
    if scene:
        page = scene
    elif world:
        page = "world"
    elif menu:
        page = "menu"
    else:
        page = "unknown"
    readings: dict[str, Any] = {"scene": scene, "world": world, "menu": menu}
    if not scene and not world and not menu:
        readings["world_keycaps_only"] = False
    return page, readings


def _rewards_readings(reader, picture, page: str, readings: dict[str, Any]) -> None:
    if page == "roam":
        for key, call in (
            ("finished_task", lambda: reader.finished_task(picture)),
            ("milestone", lambda: reader.milestone(picture)),
            ("activity_step", lambda: reader.activity_step(picture)),
        ):
            try:
                value = call()
            except Exception as exc:  # OCR missing or reader error: keep the row usable
                readings[key] = {"error": f"{type(exc).__name__}: {exc}"}
            else:
                readings[key] = value
    elif page in ("pass_tasks", "pass_track"):
        try:
            readings["pass_reward"] = reader.pass_reward(picture, page)
        except Exception as exc:
            readings["pass_reward"] = {"error": f"{type(exc).__name__}: {exc}"}
    elif page == "plan":
        try:
            readings["stage_rewards"] = reader.stage_rewards(picture)
        except Exception as exc:
            readings["stage_rewards"] = {"error": f"{type(exc).__name__}: {exc}"}


def _extras_readings(reader, picture, readings: dict[str, Any]) -> None:
    for key, call in (
        ("signin", reader.signin), ("forecast", reader.forecast),
        ("reputation", reader.reputation), ("achievement", reader.achievement),
        ("exploration", reader.exploration),
        ("monthly", reader.monthly), ("mail", reader.mail),
    ):
        try:
            value = call(picture)
        except Exception as exc:
            readings[key] = {"error": f"{type(exc).__name__}: {exc}"}
        else:
            if value is not None:
                readings[key] = value


def _report_summary(report: Any, notes: list[str]) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "outcome": getattr(report, "outcome", None),
        "sections": getattr(report, "sections", None),
        "reasons": getattr(report, "reasons", None),
        "returned_home": getattr(report, "returned_home", None),
        "runner_notes": list(getattr(report, "notes", []) or []),
        "session_notes": list(notes),
    }
    confirmed = getattr(report, "claim_confirmed", None)
    if confirmed is not None:
        summary["claim_confirmed"] = bool(confirmed)
    return _plain(summary)


def _replay_daily(frames_factory, ocr_task, options, *, extras: bool) -> dict[str, Any]:
    from src.daily_rewards import DailyRewardsRunner, RewardsError
    from src.daily_rewards_reader import normalize_frame
    from src.daily_extras import DailyExtrasRunner
    from src.daily_extras_reader import DailyExtrasReader
    from src.daily_rewards_reader import RewardsReader
    from src.pending_charges import PendingChargeLedger

    flow = "extras" if extras else "rewards"
    reader_cls = DailyExtrasReader if extras else RewardsReader
    runner_cls = DailyExtrasRunner if extras else DailyRewardsRunner

    # Pass 1: independent per-frame readings (same readers as the runner).
    reader = reader_cls(task=ocr_task)
    rows: list[dict[str, Any]] = []
    for frame in frames_factory():
        if frame.time + 1e-9 < options.start_time:
            continue
        page, readings = _daily_page(reader, frame.image)
        row = _frame_row(frame, page, readings)
        if page != "invalid_frame":
            picture = normalize_frame(frame.image)
            try:
                if extras:
                    _extras_readings(reader, picture, row["readings"])
                else:
                    _rewards_readings(reader, picture, page, row["readings"])
            except Exception as exc:
                row["error"] = f"{type(exc).__name__}: {exc}"
        else:
            row["error"] = readings.get("error", "")
        rows.append(row)

    # Pass 2: drive the real runner over the same frames with a fake session.
    playback = Playback(frames_factory(), options.start_time)
    session = DailyReplaySession(playback, ocr_task)
    runner_reader = reader_cls(task=ocr_task)
    runner_kwargs: dict[str, Any] = {
        "reader": runner_reader,
        "sections": options.sections,
        "clock": session.now,
        "ledger": PendingChargeLedger(),
    }
    runner = runner_cls(session, **runner_kwargs)
    error = None
    try:
        report = runner.run()
    except RewardsError as exc:
        report = runner.report
        error = f"{type(exc).__name__}: {exc}"
    except Exception as exc:  # unexpected runner crash: record it, do not hide frames
        report = runner.report
        error = f"{type(exc).__name__}: {exc}"
    actions = session.actions
    _attach_actions(rows, actions)
    summary = _report_summary(report, session.notes)
    if error:
        summary["error"] = error
    return _result(flow, rows, actions, summary)


def _cardgame_page(lines: list[dict[str, Any]]) -> str:
    from src.cardgame.shared import (
        _btn,
        _campaign_page,
        _table_round_start,
        _table_victory_reward,
        _text,
    )

    text = _text(lines)
    if _campaign_page(lines, text):
        return "campaign"
    if "桌边服务" in text and "下一回合" in text:
        return "shop"
    if _table_round_start(text):
        return "round_start"
    if _table_victory_reward(text):
        return "reward"
    if ("出牌" in text or "弃牌" in text) and ("对方" in text or "火漆" in text) and "回合" in text:
        return "table"
    if any(word in text for word in ("购买铁币", "补充", "行程不足", "铁币不足")) or _btn(lines, "取消"):
        return "refill_prompt"
    return "unknown"


def _replay_cardgame(frames_factory, ocr_task, options) -> dict[str, Any]:
    import tempfile

    from src.cardgame.adapter import reference_frame
    from src.cardgame.errors import CardGameExit
    from src.cardgame.runner import CardGameRunner

    # Pass 1: per-frame page / readings using the same OCR-line mapping as the session.
    rows: list[dict[str, Any]] = []
    for frame in frames_factory():
        if frame.time + 1e-9 < options.start_time:
            continue
        try:
            picture = reference_frame(frame.image)
        except Exception as exc:
            row = _frame_row(frame, "invalid_frame")
            row["error"] = str(exc)
            rows.append(row)
            continue
        try:
            lines = _cardgame_lines(ocr_task.ocr(frame=picture))
            status, _joined = CardGameRunner._status(lines)
        except Exception as exc:
            row = _frame_row(frame, "error")
            row["error"] = f"{type(exc).__name__}: {exc}"
            rows.append(row)
            continue
        readings = {"status": status, "ocr_lines": len(lines)}
        row = _frame_row(frame, _cardgame_page(lines), readings)
        rows.append(row)

    # Pass 2: real CardGameRunner with a fake session and a throw-away state dir.
    actions: list[dict[str, Any]] = []
    notes: list[str] = []
    result_value = None
    error = None
    with tempfile.TemporaryDirectory(prefix="ok_spa_replay_") as state_dir:
        try:
            playback = Playback(frames_factory(), options.start_time)
        except ReplayError as exc:
            summary = {"result": None, "error": str(exc), "session_notes": []}
            return _result("cardgame", rows, actions, summary)
        session = CardgameReplaySession(playback, ocr_task, state_dir)
        runner = CardGameRunner(
            session,
            rewards=options.cardgame_rewards,
            mode=options.mode,
            state_dir=state_dir,
        )
        try:
            result_value = runner.run()
        except CardGameExit as exc:
            error = str(exc)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
        actions = session.actions
        notes = session.notes
    _attach_actions(rows, actions)
    summary = {
        "result": result_value,
        "outcome": "replayed" if result_value is not None else "stopped",
        "error": error,
        "session_notes": notes,
    }
    return _result("cardgame", rows, actions, summary)


def _result(flow: str, rows: list[dict[str, Any]], actions: list[dict[str, Any]],
            summary: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": SCHEMA_VERSION,
        "flow": flow,
        "frames": _plain(rows),
        "actions": _plain(actions),
        "summary": _plain(summary),
    }


# ---------------------------------------------------------------------------- output
def frame_counts(result: dict[str, Any]) -> int:
    return len(result.get("frames", []) or [])


def run_replay(flow: str, frames_factory: Callable[[], Iterator[Frame]], ocr_task: Any,
               options: "ReplayOptions", *, estate_reader_factory=None) -> dict[str, Any]:
    """Run one flow.  ``estate_reader_factory`` lets tests inject a scripted reader."""
    if flow == "estate":
        return _replay_estate(frames_factory, ocr_task, options, estate_reader_factory)
    if flow == "rewards":
        return _replay_daily(frames_factory, ocr_task, options, extras=False)
    if flow == "extras":
        return _replay_daily(frames_factory, ocr_task, options, extras=True)
    if flow == "cardgame":
        return _replay_cardgame(frames_factory, ocr_task, options)
    raise ReplayError(f"Unknown flow: {flow!r}")


def _action_text(action: dict[str, Any]) -> str:
    kind = action.get("kind")
    if kind == "click":
        target = action.get("target")
        x, y = action.get("x"), action.get("y")
        point = action.get("point")
        if x is None and isinstance(point, (list, tuple)) and len(point) == 2:
            x, y = point
        coord = f"({x},{y})"
        return f"click {target} {coord}" if target else f"click {coord}"
    if kind == "press":
        target = action.get("target")
        return f"press {target or action.get('key')}"
    if kind == "scroll":
        return f"scroll ({action.get('x')},{action.get('y')}) x{action.get('count')}"
    if kind == "key":
        return f"key {action.get('target')} ({action.get('source', '')})"
    return json.dumps(action, ensure_ascii=False, sort_keys=True)


def format_text(result: dict[str, Any]) -> str:
    frames = result.get("frames", []) or []
    actions = result.get("actions", []) or []
    lines = [
        f"replay flow={result.get('flow')} frames={len(frames)} actions={len(actions)}"
    ]
    for row in frames:
        parts = [f"#{int(row['frame']):04d}", f"t={float(row['time']):.3f}",
                 f"page={row.get('page')}"]
        readings = row.get("readings") or {}
        if readings:
            parts.append("readings=" + json.dumps(readings, ensure_ascii=False,
                                                 sort_keys=True, separators=(",", ":")))
        for action in row.get("actions", []) or []:
            parts.append("action=" + _action_text(action))
        if row.get("error"):
            parts.append("error=" + str(row["error"]))
        lines.append(" ".join(parts))
    summary = result.get("summary") or {}
    lines.append("summary=" + json.dumps(summary, ensure_ascii=False, sort_keys=True))
    return "\n".join(lines)


def diff_results(expected: Any, actual: Any, *, path: str = "result",
                 limit: int = 50) -> list[str]:
    """Return readable path-based differences between a baseline and a new result."""
    diffs: list[str] = []

    def walk(want: Any, got: Any, where: str) -> None:
        if len(diffs) >= limit:
            return
        if type(want) is not type(got) and not (
            isinstance(want, (int, float)) and isinstance(got, (int, float))
            and not isinstance(want, bool) and not isinstance(got, bool)
        ):
            diffs.append(f"{where}: baseline={want!r} actual={got!r}")
            return
        if isinstance(want, dict):
            for key in sorted(set(want) | set(got), key=str):
                if key not in want:
                    diffs.append(f"{where}.{key}: missing in baseline, actual={got[key]!r}")
                elif key not in got:
                    diffs.append(f"{where}.{key}: missing in actual, baseline={want[key]!r}")
                else:
                    walk(want[key], got[key], f"{where}.{key}")
                if len(diffs) >= limit:
                    return
            return
        if isinstance(want, list):
            if len(want) != len(got):
                diffs.append(f"{where}: length baseline={len(want)} actual={len(got)}")
            for index in range(min(len(want), len(got))):
                walk(want[index], got[index], f"{where}[{index}]")
                if len(diffs) >= limit:
                    return
            return
        if want != got:
            diffs.append(f"{where}: baseline={want!r} actual={got!r}")

    walk(expected, actual, path)
    return diffs[:limit]


def load_baseline(path: str | Path) -> Any:
    baseline_path = Path(path)
    try:
        text = baseline_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ReplayError(f"Cannot read baseline {baseline_path}: {exc}") from exc
    try:
        return json.loads(text)
    except ValueError as exc:
        raise ReplayError(f"Baseline {baseline_path} is not valid JSON: {exc}") from exc


# ------------------------------------------------------------------------------- CLI
@dataclass
class ReplayOptions:
    flow: str = "estate"
    sections: tuple[str, ...] | None = None
    mode: str = "campaign"
    cardgame_rewards: bool = False
    estate_read_only: bool = True
    estate_accept_one_extra: bool = False
    start_time: float = 0.0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="replay.py",
        description=(
            "Offline replay: feed an image directory or video through ok-spa's readers and "
            "runners with fake sessions. No real mouse/keyboard input, no game launch, no "
            "configs/ writes. Replay is not live-game verification."
        ),
        epilog=(
            "Baselines: run once with --output baseline.json on an approved, de-identified "
            "recording; later runs use --baseline baseline.json and exit 1 on any page, "
            "reading or proposed-action change. After reviewing an intentional change, "
            "re-run with --update-baseline PATH and commit only the JSON. Never commit "
            "whole-frame screenshots, recordings or account information.\n\n"
            "Examples:\n"
            "  python tools/replay.py frames/ --flow estate --text\n"
            "  python tools/replay.py frames/ --flow rewards --sections roam,pass\n"
            "  python tools/replay.py frames/ --flow extras --sections forecast,mail\n"
            "  python tools/replay.py frames/ --flow cardgame --mode campaign\n"
            "  python tools/replay.py run.mp4 --flow cardgame --output out.json "
            "--baseline tests/baselines/cardgame.json"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("input", nargs="?", help="image directory or video file")
    parser.add_argument("--flow", choices=FLOWS, default="estate",
                        help="which existing flow to replay (default: estate)")
    parser.add_argument("--sections", help=(
        "comma-separated starting sections: rewards roam,pass,plan; "
        "extras signin,forecast,reputation,achievement,exploration,monthly,mail"
    ))
    parser.add_argument("--mode", choices=CARDGAME_MODES, default="campaign",
                        help="cardgame runner mode (default: campaign)")
    parser.add_argument("--cardgame-rewards", action="store_true",
                        help="pass rewards=True to CardGameRunner (still only proposes claims)")
    parser.add_argument("--estate-claim", action="store_true",
                        help="estate read_only=False: propose claim clicks too (never sent)")
    parser.add_argument("--estate-accept-one-extra", action="store_true",
                        help="estate accept_one_extra=True")
    parser.add_argument("--frame-interval", type=float, default=DEFAULT_IMAGE_INTERVAL,
                        help=f"simulated seconds between images (default: {DEFAULT_IMAGE_INTERVAL})")
    parser.add_argument("--start-index", type=int, default=0,
                        help="skip the first N images of a directory")
    parser.add_argument("--count", type=int, default=None,
                        help="use at most N images from a directory")
    parser.add_argument("--images", action="store_true", help="force image-directory input")
    parser.add_argument("--video", action="store_true", help="force video-file input")
    parser.add_argument("--video-fps", type=float, default=None,
                        help="override video fps (default: read from the container)")
    parser.add_argument("--start-time", type=float, default=0.0,
                        help="skip frames with simulated time earlier than this")
    parser.add_argument("--output", "-o", help="write the JSON result to this file")
    parser.add_argument("--text", action="store_true",
                        help="print the compact text report instead of JSON")
    parser.add_argument("--baseline", help="compare against this JSON baseline; exit 1 on diff")
    parser.add_argument("--update-baseline", metavar="PATH",
                        help="write the reviewed result as a baseline JSON (use sparingly)")
    return parser


def _parse_sections(flow: str, text: str | None, parser: argparse.ArgumentParser):
    if text is None:
        return None
    if flow not in ("rewards", "extras"):
        parser.error("--sections is only valid with --flow rewards or --flow extras")
    allowed = EXTRAS_SECTIONS if flow == "extras" else REWARD_SECTIONS
    names = tuple(part.strip() for part in text.split(",") if part.strip())
    if not names:
        parser.error("--sections must name at least one section")
    unknown = [name for name in names if name not in allowed]
    if unknown:
        parser.error(f"Unknown sections for --flow {flow}: {', '.join(unknown)} "
                     f"(allowed: {', '.join(allowed)})")
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        parser.error(f"Duplicate sections: {', '.join(duplicates)}")
    return names


def _make_source(args: argparse.Namespace, parser: argparse.ArgumentParser):
    source_path = Path(args.input)
    if args.images and args.video:
        parser.error("--images and --video are mutually exclusive")
    if args.images:
        is_directory = True
    elif args.video:
        is_directory = False
    elif source_path.is_dir():
        is_directory = True
    elif source_path.suffix.lower() in VIDEO_EXTENSIONS:
        is_directory = False
    else:
        parser.error(
            f"Input {args.input!r} is neither an image directory nor a recognized video "
            f"file ({', '.join(VIDEO_EXTENSIONS)})."
        )
    if is_directory:
        return ImageDirectorySource(source_path, interval=args.frame_interval,
                                    start=args.start_index, count=args.count)
    return VideoFileSource(source_path, fps=args.video_fps, start_time=args.start_time)


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not args.input:
        parser.error("the input image directory or video file is required")
    if args.baseline and args.update_baseline:
        parser.error("--baseline and --update-baseline are mutually exclusive")
    if args.start_time < 0:
        parser.error("--start-time must not be negative")
    sections = _parse_sections(args.flow, args.sections, parser)
    try:
        source = _make_source(args, parser)
        options = ReplayOptions(
            flow=args.flow,
            sections=sections,
            mode=args.mode,
            cardgame_rewards=bool(args.cardgame_rewards),
            estate_read_only=not args.estate_claim,
            estate_accept_one_extra=bool(args.estate_accept_one_extra),
            start_time=float(args.start_time),
        )
        ocr_task = LocalOcrTask()
        # ok-script's logger attaches a stdout handler at import time; keep stdout
        # reserved for the replay result by pointing library chatter at stderr.
        with redirect_stdout(sys.stderr):
            result = run_replay(args.flow, lambda: iter(source), ocr_task, options)
    except ReplayError as exc:
        print(f"replay: {exc}", file=sys.stderr)
        return 2

    json_text = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2)
    if args.update_baseline:
        target = Path(args.update_baseline)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json_text + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"replay: cannot write baseline {target}: {exc}", file=sys.stderr)
            return 2
        print(f"replay: wrote baseline {target}", file=sys.stderr)
    elif args.output:
        target = Path(args.output)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json_text + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"replay: cannot write output {target}: {exc}", file=sys.stderr)
            return 2

    if args.baseline:
        try:
            baseline = load_baseline(args.baseline)
        except ReplayError as exc:
            print(f"replay: {exc}", file=sys.stderr)
            return 2
        diffs = diff_results(baseline, result)
        if diffs:
            print(f"replay: baseline mismatch against {args.baseline} "
                  f"({len(diffs)} difference{'s' if len(diffs) != 1 else ''}):",
                  file=sys.stderr)
            for line in diffs:
                print("  " + line, file=sys.stderr)
            if args.output:
                print(f"replay: actual result kept at {args.output}", file=sys.stderr)
            return 1
        print(f"replay: baseline matches {args.baseline}", file=sys.stderr)

    if args.text or args.output or args.update_baseline:
        print(format_text(result))
    else:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover - convenience for `python -m src.replay`
    raise SystemExit(main())
