#!/usr/bin/env python3
"""Offline Golden Screenshot Replay Harness for ok-spa.

Replays real or fixture screenshots through deterministic offline visual probes
(Unicode-safe image decode, resolution/aspect bucket classification, 16:9 frame
geometry normalization, and optional EstateReader / nav_hub smoke checks) without
requiring a live game client.

Usage:
    python tools/golden_replay.py
    python tools/golden_replay.py --dir D:\\ok-spa-http-update\\data\\apps\\ok-spa\\working\\screenshots
    python tools/golden_replay.py --record cache/golden_manifest.json
    python tools/golden_replay.py --verify cache/golden_manifest.json
    python tools/golden_replay.py --json-out cache/golden_report.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from typing import Any

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import cv2
import numpy as np

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def resolution_bucket(width: int, height: int) -> str:
    """Classify frame dimensions into a canonical resolution bucket."""
    if width <= 0 or height <= 0:
        return "invalid"
    if (width, height) == (1280, 720):
        return "720p"
    if (width, height) == (1920, 1080):
        return "1080p"
    if (width, height) == (2560, 1440):
        return "1440p"
    if (width, height) == (3840, 2160):
        return "4k"
    if width >= 2560:
        return "ultrawide_or_high"
    if height >= 1080:
        return "1080p_other"
    if height >= 720:
        return "720p_other"
    return "crop_or_small"


def is_aspect_16_9(width: int, height: int, *, tolerance: float = 0.02) -> bool:
    if width <= 0 or height <= 0:
        return False
    return abs((width / height) - (16.0 / 9.0)) <= tolerance


def imread_unicode_safe(path: Path) -> np.ndarray | None:
    """Decode an image from any UTF-8 / non-ASCII Windows path safely."""
    try:
        from src.image_io import imread_unicode  # type: ignore

        return imread_unicode(str(path), cv2.IMREAD_COLOR)
    except Exception:
        try:
            raw = np.fromfile(str(path), dtype=np.uint8)
            if raw.size == 0:
                return None
            return cv2.imdecode(raw, cv2.IMREAD_COLOR)
        except Exception:
            return None


def _sha256_prefix(path: Path, length: int = 12) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:length]


def discover_images(dirs: list[Path]) -> list[tuple[Path, str]]:
    """Return sorted ``(abs_path, stable_key)`` pairs for all images under *dirs*."""
    found: list[tuple[Path, str]] = []
    seen: set[Path] = set()
    for base in dirs:
        if not base.exists():
            continue
        if base.is_file():
            if base.suffix.lower() in IMAGE_EXTENSIONS:
                resolved = base.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    found.append((resolved, base.name))
            continue
        for p in sorted(base.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in IMAGE_EXTENSIONS:
                continue
            resolved = p.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            try:
                rel = resolved.relative_to(Path(ROOT).resolve()).as_posix()
            except ValueError:
                rel = f"{base.name}/{resolved.relative_to(base.resolve()).as_posix()}"
            found.append((resolved, rel))
    found.sort(key=lambda item: item[1])
    return found


def _probe_geometry(frame: np.ndarray) -> dict[str, Any]:
    h, w = frame.shape[:2]
    out: dict[str, Any] = {
        "width": int(w),
        "height": int(h),
        "bucket": resolution_bucket(w, h),
        "aspect_16_9": is_aspect_16_9(w, h),
        "estate_client_norm": None,
        "error": None,
    }
    try:
        from src import estate_reader  # type: ignore

        fn = getattr(estate_reader, "_normalize_client_frame", None)
        if callable(fn):
            norm = fn(frame)
            out["estate_client_norm"] = "ok" if norm is not None else "rejected"
    except Exception as exc:
        out["error"] = f"estate_reader: {type(exc).__name__}: {exc}"
    return out


def _probe_nav_hub(frame: np.ndarray) -> dict[str, Any]:
    """Run optional nav_hub.classify_screen with a zero-OCR deterministic stub."""
    try:
        from src import nav_hub  # type: ignore
    except ImportError:
        return {"available": False, "screen": None, "error": None}
    classify = getattr(nav_hub, "classify_screen", None)
    if not callable(classify):
        return {"available": False, "screen": None, "error": None}
    try:
        kind = classify(
            frame,
            ocr_fn=lambda _f: [],
            template_fn=lambda _name, _f: None,
        )
        return {
            "available": True,
            "screen": getattr(kind, "value", str(kind)),
            "error": None,
        }
    except Exception as exc:
        return {
            "available": True,
            "screen": None,
            "error": f"{type(exc).__name__}: {exc}",
        }


def replay_images(dirs: list[Path]) -> dict[str, Any]:
    t0 = time.monotonic()
    items = discover_images(dirs)
    records: list[dict[str, Any]] = []
    bucket_counts: dict[str, int] = {}
    failures: list[dict[str, str]] = []

    for abs_path, key in items:
        s0 = time.monotonic()
        frame = imread_unicode_safe(abs_path)
        if frame is None or frame.size == 0 or frame.ndim != 3:
            rec = {
                "key": key,
                "decode_ok": False,
                "sha256": _sha256_prefix(abs_path),
                "elapsed_ms": round((time.monotonic() - s0) * 1000.0, 2),
                "error": "decode_failed",
            }
            records.append(rec)
            failures.append({"key": key, "reason": "decode_failed"})
            continue

        geom = _probe_geometry(frame)
        nav = _probe_nav_hub(frame)
        bucket = geom["bucket"]
        bucket_counts[bucket] = bucket_counts.get(bucket, 0) + 1

        err = geom.get("error") or nav.get("error")
        rec = {
            "key": key,
            "decode_ok": True,
            "sha256": _sha256_prefix(abs_path),
            "width": geom["width"],
            "height": geom["height"],
            "bucket": bucket,
            "aspect_16_9": geom["aspect_16_9"],
            "estate_client_norm": geom["estate_client_norm"],
            "nav_screen": nav["screen"] if nav["available"] else None,
            "elapsed_ms": round((time.monotonic() - s0) * 1000.0, 2),
            "error": err,
        }
        records.append(rec)
        if err:
            failures.append({"key": key, "reason": str(err)})

    return {
        "total": len(records),
        "passed": len(records) - len(failures),
        "failed": len(failures),
        "bucket_counts": dict(sorted(bucket_counts.items())),
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "failures": failures,
        "records": records,
    }


def _manifest_entry(rec: dict[str, Any]) -> dict[str, Any]:
    return {
        "decode_ok": rec.get("decode_ok"),
        "width": rec.get("width"),
        "height": rec.get("height"),
        "bucket": rec.get("bucket"),
        "aspect_16_9": rec.get("aspect_16_9"),
        "estate_client_norm": rec.get("estate_client_norm"),
        "nav_screen": rec.get("nav_screen"),
    }


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix="golden_", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, ensure_ascii=False)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def verify_against_manifest(report: dict[str, Any], manifest: dict[str, Any]) -> list[str]:
    """Compare *report* against a recorded *manifest*, catching missing, extra, and mutated entries."""
    diffs: list[str] = []
    expected_map: dict[str, dict[str, Any]] = manifest.get("entries", {})
    actual_map = {rec["key"]: _manifest_entry(rec) for rec in report.get("records", [])}

    for key, exp in sorted(expected_map.items()):
        if key not in actual_map:
            diffs.append(f"MISSING: {key}")
            continue
        act = actual_map[key]
        for field, exp_val in exp.items():
            if act.get(field) != exp_val:
                diffs.append(
                    f"MISMATCH {key}.{field}: expected={exp_val!r} actual={act.get(field)!r}"
                )
    for key in sorted(set(actual_map) - set(expected_map)):
        diffs.append(f"EXTRA: {key}")
    return diffs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline Golden Screenshot Replay Harness")
    parser.add_argument(
        "--dir",
        dest="dirs",
        action="append",
        default=[],
        help="directory or image file to replay (repeatable; defaults to tests/images + tests/fixtures)",
    )
    parser.add_argument(
        "--record",
        default=None,
        help="write deterministic golden manifest JSON to this path atomically",
    )
    parser.add_argument(
        "--verify",
        default=None,
        help="verify replay results against a recorded golden manifest JSON",
    )
    parser.add_argument(
        "--json-out",
        default=None,
        help="write full replay report JSON to this path atomically",
    )
    parser.add_argument(
        "--allow-empty",
        action="store_true",
        help="allow 0 discovered images without returning exit code 2",
    )
    args = parser.parse_args(argv)

    explicit_dirs: list[str] = list(args.dirs)
    env_dir = os.environ.get("OK_SPA_SCREENSHOTS_DIR", "").strip()
    if env_dir:
        explicit_dirs.append(env_dir)

    if explicit_dirs:
        dirs = [Path(d) for d in explicit_dirs]
        missing_dirs = [str(p) for p in dirs if not p.exists()]
        if missing_dirs:
            print(f"[golden] path not found: {', '.join(missing_dirs)}", file=sys.stderr)
            return 2
    else:
        dirs = [
            Path(ROOT) / "tests" / "images",
            Path(ROOT) / "tests" / "fixtures",
        ]

    report = replay_images(dirs)

    if report["total"] == 0 and not args.allow_empty:
        print("[golden] no images found in target directories", file=sys.stderr)
        return 2

    if args.json_out:
        _atomic_write_json(Path(args.json_out), report)

    if args.record:
        manifest = {
            "version": 1,
            "total": report["total"],
            "entries": {rec["key"]: _manifest_entry(rec) for rec in report["records"]},
        }
        rec_p = Path(args.record)
        _atomic_write_json(rec_p, manifest)
        print(f"[golden] recorded {report['total']} entries -> {rec_p}", flush=True)

    print(
        f"[golden] total={report['total']} passed={report['passed']} "
        f"failed={report['failed']} buckets={report['bucket_counts']} "
        f"elapsed={report['elapsed_sec']}s",
        flush=True,
    )

    if report["failed"] > 0:
        for fail in report["failures"]:
            print(f"  FAIL {fail['key']}: {fail['reason']}", file=sys.stderr)
        return 1

    if args.verify:
        manifest_path = Path(args.verify)
        if not manifest_path.is_file():
            print(f"[golden] manifest not found: {manifest_path}", file=sys.stderr)
            return 2
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        diffs = verify_against_manifest(report, manifest)
        if diffs:
            for d in diffs:
                print(f"  {d}", file=sys.stderr)
            print(f"[golden] VERIFY FAILED ({len(diffs)} diffs)", file=sys.stderr)
            return 1
        print(f"[golden] VERIFY OK ({len(manifest.get('entries', {}))} entries matched)", flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
