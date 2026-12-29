"""Local storage, validation and sharing for recorded patrol routes.

Routes are plain JSON files under the app's runtime ``configs/routes`` folder.
A route stores only movement directions and durations recorded from the
player's W/A/S/D presses; it never stores pixels, screenshots, window or file
paths, credentials, or anything else observed from the game.  Writes are
atomic and never overwrite an existing route.  Shared exports use a strict
allowlist so local-only fields such as completion timestamps cannot leak.
"""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import re
import tempfile

VERSION = 1
MAX_STEPS = 3000
MAX_STEP_MS = 5000
MAX_TOTAL_MS = 180_000
MAX_FILE_BYTES = 384 * 1024
MAX_START_LENGTH = 120
MAX_NAME_LENGTH = 32
KEYS = ("W", "A", "S", "D")
_NAME_RE = re.compile(r"^[0-9A-Za-z_\-\u4e00-\u9fff ]{1,32}$")
_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
_RESERVED_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
})
_SHARE_FIELDS = frozenset({
    "version", "name", "duration_ms", "steps", "segments", "start",
})
_LOCAL_FIELDS = _SHARE_FIELDS | {"last_completed"}


class RouteError(ValueError):
    """A route document or operation is invalid."""


class RouteExistsError(RouteError):
    """A route with this name already exists; the existing file is untouched."""


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def clean_name(value):
    """Return a validated route name, or raise :class:`RouteError`."""
    if not isinstance(value, str):
        raise RouteError("路线名称必须是文本")
    name = value.strip()
    if not name:
        raise RouteError("路线名称不能为空")
    if len(name) > MAX_NAME_LENGTH:
        raise RouteError("路线名称不能超过 32 个字符")
    if not _NAME_RE.fullmatch(name):
        raise RouteError("路线名称只能包含中文、英文字母、数字、空格、下划线和连字符")
    if name.upper() in _RESERVED_NAMES:
        raise RouteError("路线名称不能使用 Windows 保留名称")
    return name


def clean_start(value):
    """Return a validated optional start note (empty string when unset)."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise RouteError("起点说明必须是文本")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise RouteError("起点说明不能包含控制字符")
    text = " ".join(value.split())
    if len(text) > MAX_START_LENGTH:
        raise RouteError("起点说明不能超过 120 个字符")
    return text


def clean_completion_time(value):
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or not _TIME_RE.fullmatch(value):
        raise RouteError("上次完成时间格式必须为 YYYY-MM-DD HH:MM:SS")
    try:
        datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except ValueError as exc:
        raise RouteError("上次完成时间无效") from exc
    return value


def canonical_keys(keys):
    """Normalize a key collection to canonical W, A, S, D order."""
    if isinstance(keys, str):
        raw = list(keys)
    else:
        try:
            raw = list(keys)
        except TypeError as exc:
            raise RouteError("路段按键必须是列表") from exc
    selected = set()
    for item in raw:
        if not isinstance(item, str):
            raise RouteError("路段按键必须是 W、A、S、D")
        key = item.strip().upper()
        if key not in KEYS:
            raise RouteError(f"不支持的移动方向：{item}")
        selected.add(key)
    return [key for key in KEYS if key in selected]


def clean_steps(steps, *, max_steps=MAX_STEPS, max_step_ms=MAX_STEP_MS,
                max_total_ms=MAX_TOTAL_MS):
    """Validate and canonicalize steps, merging adjacent identical directions."""
    if not isinstance(steps, (list, tuple)) or not steps:
        raise RouteError("路线至少需要一个移动路段")
    merged = []
    total_ms = 0
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            raise RouteError(f"第 {index + 1} 段格式无效")
        if set(step) != {"keys", "ms"}:
            raise RouteError(f"第 {index + 1} 段只能包含 keys 和 ms")
        keys = canonical_keys(step["keys"])
        ms = step["ms"]
        if not _is_int(ms) or not 1 <= ms <= max_step_ms:
            raise RouteError(f"第 {index + 1} 段时长必须在 1 到 {max_step_ms} 毫秒之间")
        total_ms += ms
        if total_ms > max_total_ms:
            raise RouteError("路线总时长不能超过 180 秒")
        if merged and merged[-1]["keys"] == keys and merged[-1]["ms"] + ms <= max_step_ms:
            merged[-1]["ms"] += ms
        else:
            merged.append({"keys": keys, "ms": ms})
    if not merged[0]["keys"] or not merged[-1]["keys"]:
        raise RouteError("路线的首尾路段不能是空等待")
    if len(merged) > max_steps:
        raise RouteError(f"路线路段数不能超过 {max_steps}")
    return merged


def route_segments(steps):
    """Return the 1-based segments exposed to the UI and shared exports."""
    segments = []
    offset = 0
    for index, step in enumerate(steps, start=1):
        ms = step["ms"]
        segments.append({
            "index": index,
            "start_ms": offset,
            "duration_ms": ms,
            "keys": list(step["keys"]),
        })
        offset += ms
    return segments


def duration_ms(steps):
    return sum(int(step["ms"]) for step in steps)


def route_document(name, steps, *, start="", last_completed=""):
    """Build a canonical local route document (validates every field)."""
    clean = clean_name(name)
    clean_steps_value = clean_steps(steps)
    clean_start_value = clean_start(start)
    completed = clean_completion_time(last_completed)
    document = {
        "version": VERSION,
        "name": clean,
        "duration_ms": duration_ms(clean_steps_value),
        "steps": clean_steps_value,
        "segments": route_segments(clean_steps_value),
    }
    if clean_start_value:
        document["start"] = clean_start_value
    if completed:
        document["last_completed"] = completed
    return document


def _segments_match(steps, segments):
    expected = route_segments(steps)
    if not isinstance(segments, (list, tuple)) or len(segments) != len(expected):
        return False
    for raw, canonical in zip(segments, expected):
        if not isinstance(raw, dict) or set(raw) != set(canonical):
            return False
        if raw["index"] != canonical["index"] or raw["start_ms"] != canonical["start_ms"]:
            return False
        if raw["duration_ms"] != canonical["duration_ms"]:
            return False
        if raw["keys"] != canonical["keys"]:
            return False
    return True


def validate_document(raw, *, local=False, expected_name=None):
    """Validate a route document; returns a canonical copy without extras.

    Local files may contain ``last_completed``.  Shared/imported documents are
    checked against the strict share allowlist and reject any unknown field,
    so local metadata or media paths can never be accepted through sharing.
    """
    if not isinstance(raw, dict):
        raise RouteError("路线文件格式无效")
    allowed = _LOCAL_FIELDS if local else _SHARE_FIELDS
    unknown = set(raw) - allowed
    if unknown:
        names = "、".join(sorted(str(key) for key in unknown))
        raise RouteError(f"路线文件包含不支持的字段：{names}")
    missing = {"version", "name", "duration_ms", "steps", "segments"} - set(raw)
    if missing:
        names = "、".join(sorted(missing))
        raise RouteError(f"路线文件缺少字段：{names}")
    if raw["version"] != VERSION or not _is_int(raw["version"]):
        raise RouteError("不支持的路线文件版本")
    name = clean_name(raw["name"])
    if expected_name is not None and name != expected_name:
        raise RouteError("路线文件名与路线名称不一致")
    steps = clean_steps(raw["steps"])
    expected_duration = duration_ms(steps)
    if not _is_int(raw["duration_ms"]) or raw["duration_ms"] != expected_duration:
        raise RouteError("路线总时长与路段之和不一致")
    if not _segments_match(steps, raw["segments"]):
        raise RouteError("路线分段与路段不一致")
    start = clean_start(raw.get("start", ""))
    completed = clean_completion_time(raw.get("last_completed", "")) if local else ""
    document = {
        "version": VERSION,
        "name": name,
        "duration_ms": expected_duration,
        "steps": steps,
        "segments": route_segments(steps),
    }
    if start:
        document["start"] = start
    if completed:
        document["last_completed"] = completed
    return document


def default_config_folder():
    folder = ""
    try:
        from ok import og

        config = getattr(getattr(og, "app", None), "config", None)
        if isinstance(config, dict):
            folder = str(config.get("config_folder") or "")
    except Exception:
        folder = ""
    if not folder:
        try:
            from ok.util.config import Config

            folder = str(getattr(Config, "config_folder", "") or "")
        except Exception:
            folder = ""
    return Path(folder or "configs")


def default_route_folder():
    """Return the local route directory beside the app's runtime configs."""
    return default_config_folder() / "routes"


def route_path(folder, name):
    return Path(folder) / f"{clean_name(name)}.json"


def _find_existing(folder, name):
    folder = Path(folder)
    if not folder.is_dir():
        return None
    target = name.casefold()
    try:
        for path in folder.iterdir():
            if path.is_file() and path.suffix.lower() == ".json" and path.stem.casefold() == target:
                return path
    except OSError:
        return None
    return None


def route_exists(folder, name):
    try:
        cleaned = clean_name(name)
    except RouteError:
        return False
    return _find_existing(folder, cleaned) is not None


def unique_route_name(folder, base):
    """Return ``base`` or a numbered suffix that does not collide."""
    cleaned = clean_name(base)
    if not route_exists(folder, cleaned):
        return cleaned
    stem = cleaned[:MAX_NAME_LENGTH - 4].rstrip()
    if not stem:
        stem = "Route"
    for number in range(2, 1000):
        candidate = clean_name(f"{stem}-{number}"[:MAX_NAME_LENGTH].rstrip())
        if not route_exists(folder, candidate):
            return candidate
    raise RouteError("无法生成不重复的路线名称")


def _write_temp(folder, data):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(
        prefix=".patrol-", suffix=".tmp", dir=str(folder),
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return Path(temp_name)


def _encode(document):
    data = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(data) > MAX_FILE_BYTES:
        raise RouteError("路线文件超过 384 KiB 上限")
    return data


def write_route(folder, name, steps, *, start="", last_completed=""):
    """Atomically create a route; never overwrite an existing name."""
    document = route_document(name, steps, start=start, last_completed=last_completed)
    if _find_existing(folder, document["name"]) is not None:
        raise RouteExistsError(f"已存在同名路线「{document['name']}」，未覆盖原路线")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    data = _encode(document)
    target = folder / f"{document['name']}.json"
    temp = _write_temp(folder, data)
    try:
        if os.name == "nt":
            os.rename(temp, target)
        else:
            try:
                os.link(temp, target)
            finally:
                try:
                    os.unlink(temp)
                except OSError:
                    pass
    except FileExistsError as exc:
        raise RouteExistsError(
            f"已存在同名路线「{document['name']}」，未覆盖原路线"
        ) from exc
    finally:
        if temp.exists():
            try:
                os.unlink(temp)
            except OSError:
                pass
    return document


def load_route(folder, name):
    """Load and strictly validate one local route."""
    cleaned = clean_name(name)
    path = route_path(folder, cleaned)
    existing = _find_existing(folder, cleaned)
    if existing is None or not path.exists():
        raise RouteError(f"路线不存在：{cleaned}")
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise RouteError("路线文件超过 384 KiB 上限")
        raw_bytes = path.read_bytes()
    except OSError as exc:
        raise RouteError(f"无法读取路线「{cleaned}」：{exc}") from exc
    if len(raw_bytes) > MAX_FILE_BYTES:
        raise RouteError("路线文件超过 384 KiB 上限")
    try:
        raw = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RouteError(f"路线文件不是有效的 JSON：{cleaned}") from exc
    return validate_document(raw, local=True, expected_name=cleaned)


def scan_routes(folder):
    """Return ``(summaries, errors)``; corrupt files are reported, never deleted."""
    folder = Path(folder)
    if not folder.is_dir():
        return [], []
    summaries = []
    errors = []
    try:
        paths = sorted(folder.iterdir(), key=lambda path: path.name.casefold())
    except OSError as exc:
        return [], [f"无法读取路线目录：{exc}"]
    for path in paths:
        if not path.is_file() or path.suffix.lower() != ".json" or path.name.startswith("."):
            continue
        try:
            document = load_route(folder, path.stem)
        except RouteError as exc:
            errors.append(f"{path.name}：{exc}")
            continue
        summaries.append({
            "name": document["name"],
            "duration_ms": document["duration_ms"],
            "step_count": len(document["steps"]),
            "segment_count": len(document["segments"]),
            "start": document.get("start", ""),
            "last_completed": document.get("last_completed", ""),
        })
    return summaries, errors


def list_routes(folder):
    return scan_routes(folder)[0]


def delete_route(folder, name):
    cleaned = clean_name(name)
    existing = _find_existing(folder, cleaned)
    if existing is None:
        return False
    existing.unlink()
    return True


def mark_completed(folder, name, when=None):
    """Atomically record the last completed time without changing route steps."""
    document = load_route(folder, name)
    if when is None:
        when = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    completed = clean_completion_time(when)
    updated = dict(document)
    updated["last_completed"] = completed
    updated = validate_document(updated, local=True, expected_name=document["name"])
    folder = Path(folder)
    data = _encode(updated)
    target = folder / f"{document['name']}.json"
    temp = _write_temp(folder, data)
    try:
        os.replace(temp, target)
    finally:
        if temp.exists():
            try:
                os.unlink(temp)
            except OSError:
                pass
    return updated


def export_document(route):
    """Return a share-safe copy containing only directions, durations and start."""
    if not isinstance(route, dict):
        raise RouteError("路线文件格式无效")
    name = clean_name(route.get("name"))
    steps = clean_steps(route.get("steps"))
    start = clean_start(route.get("start", ""))
    document = {
        "version": VERSION,
        "name": name,
        "duration_ms": duration_ms(steps),
        "steps": steps,
        "segments": route_segments(steps),
    }
    if start:
        document["start"] = start
    return document


def export_route_text(route):
    return json.dumps(export_document(route), ensure_ascii=False, indent=2) + "\n"


def export_route(folder, name):
    return export_route_text(load_route(folder, name))


def import_route(folder, payload, *, name=None):
    """Import a shared route document without overwriting an existing name."""
    if isinstance(payload, bytes):
        if len(payload) > MAX_FILE_BYTES:
            raise RouteError("路线文件超过 384 KiB 上限")
        try:
            text = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RouteError("路线文件编码无效") from exc
    elif isinstance(payload, str):
        if len(payload.encode("utf-8")) > MAX_FILE_BYTES:
            raise RouteError("路线文件超过 384 KiB 上限")
        text = payload
    elif isinstance(payload, dict):
        text = None
    else:
        raise RouteError("路线文件格式无效")
    if text is not None:
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise RouteError("路线文件不是有效的 JSON") from exc
    else:
        raw = payload
    document = validate_document(raw, local=False)
    if name is not None:
        document["name"] = clean_name(name)
    return write_route(
        folder,
        document["name"],
        document["steps"],
        start=document.get("start", ""),
    )


class RecordingAccumulator:
    """Turn timed passive key samples into canonical route steps.

    Time comes from the caller (normally the pause-aware task clock), so the
    accumulator is deterministic and testable without any real keyboard input.
    """

    def __init__(self, *, max_steps=MAX_STEPS, max_step_ms=MAX_STEP_MS,
                 max_total_ms=MAX_TOTAL_MS):
        self.max_steps = int(max_steps)
        self.max_step_ms = int(max_step_ms)
        self.max_total_ms = int(max_total_ms)
        self._chunks = []
        self._started_at = None
        self._segment_start = None
        self._current_keys = []
        self._finished = False
        self._limit_reached = False

    @property
    def limit_reached(self):
        return self._limit_reached

    def _append(self, keys, milliseconds):
        if milliseconds <= 0:
            return
        if self._chunks and self._chunks[-1]["keys"] == keys:
            if self._chunks[-1]["ms"] + milliseconds <= self.max_step_ms:
                self._chunks[-1]["ms"] += milliseconds
                return
            if self._chunks[-1]["ms"] >= self.max_step_ms:
                pass
            else:
                remaining = self.max_step_ms - self._chunks[-1]["ms"]
                self._chunks[-1]["ms"] = self.max_step_ms
                milliseconds -= remaining
        while milliseconds > 0:
            if len(self._chunks) >= self.max_steps:
                self._limit_reached = True
                return
            piece = min(milliseconds, self.max_step_ms)
            self._chunks.append({"keys": list(keys), "ms": piece})
            milliseconds -= piece

    def _flush_current(self, now):
        if self._segment_start is None:
            return
        elapsed_ms = max(0.0, (float(now) - self._segment_start) * 1000.0)
        self._append(self._current_keys, elapsed_ms)

    def sample(self, now, keys):
        """Record the held movement keys at active-clock time ``now``."""
        if self._finished:
            return self._limit_reached
        now = float(now)
        canonical = canonical_keys(keys)
        if self._started_at is None:
            self._started_at = now
            self._segment_start = now
            self._current_keys = canonical
            return False
        if now < self._segment_start:
            now = self._segment_start
        if canonical != self._current_keys:
            self._flush_current(now)
            self._segment_start = now
            self._current_keys = canonical
        if (now - self._started_at) * 1000.0 >= self.max_total_ms:
            self._limit_reached = True
        return self._limit_reached

    def finish(self, now):
        """Finalize at active-clock time ``now`` and return cleaned steps."""
        if not self._finished:
            if self._started_at is not None:
                now = max(float(now), self._segment_start)
                self._flush_current(now)
            self._finished = True
        chunks = [
            {"keys": list(chunk["keys"]), "ms": float(chunk["ms"])}
            for chunk in self._chunks
        ]
        while chunks and not chunks[0]["keys"]:
            chunks.pop(0)
        while chunks and not chunks[-1]["keys"]:
            chunks.pop()
        if not chunks:
            return []
        clipped = []
        remaining = float(self.max_total_ms)
        for chunk in chunks:
            if remaining <= 0:
                break
            used = min(chunk["ms"], remaining)
            remaining -= used
            if used > 0:
                clipped.append({"keys": chunk["keys"], "ms": used})
        if not clipped:
            return []
        steps = []
        for chunk in clipped:
            steps.append({
                "keys": chunk["keys"],
                "ms": max(1, int(round(chunk["ms"]))),
            })
        total = sum(step["ms"] for step in steps)
        while total > self.max_total_ms and steps:
            excess = total - self.max_total_ms
            last = steps[-1]
            if last["ms"] > 1:
                cut = min(excess, last["ms"] - 1)
                last["ms"] -= cut
                total -= cut
            else:
                steps.pop()
                total -= 1
        if not steps:
            return []
        return clean_steps(
            steps,
            max_steps=self.max_steps,
            max_step_ms=self.max_step_ms,
            max_total_ms=self.max_total_ms,
        )
