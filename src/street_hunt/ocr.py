"""Local OCR / prompt adapters used by the real ``street_ui`` and ``marker_vision``.

The recognition code in ``street_ui.py`` / ``marker_vision.py`` is ported from
ok-sp xicheng ef105d9; only the OCR call and the "panel open"/"F prompt" probes
are routed to local ok-spa helpers and templates.
"""
from __future__ import annotations

import re
from pathlib import Path
from unicodedata import normalize

import cv2
import numpy as np

from src.map_travel import panel_open as _panel_open

_BASE = Path(__file__).resolve().parent.parent.parent
_KEY_TEMPLATE = _BASE / "assets" / "navigation" / "templates" / "sp_auto_training_reward_f_1920x1080_928_548.png"
_KEY_INSIDE = .93


def read_region_words(frame, task, x, y, r, b):
    """Read a small region through ``task.ocr`` and return normalized words."""
    part = frame[y:b, x:r, :3]
    if part.size == 0 or not callable(getattr(task, "ocr", None)):
        return ()
    crop = cv2.resize(part, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    words = task.ocr(frame=crop, threshold=.75, log=False, screenshot=False) or ()
    return tuple("".join(normalize("NFKC", w.name).split()) for w in words)


def read(frame, task, area, *, scale=1, tilt=0, threshold=.8):
    """Words in a region: ``[(text without spaces, (centre x, centre y))]``."""
    if frame is None or not callable(getattr(task, "ocr", None)):
        return []
    x0, y0, x1, y1 = area
    crop = frame[y0:y1, x0:x1, :3]
    if crop.size == 0:
        return []
    if scale != 1:
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    boxes = task.ocr(frame=crop, threshold=threshold, log=False, screenshot=False) or ()
    result = []
    for box in boxes:
        name = getattr(box, "name", "")
        text = re.sub(r"\s", "", normalize("NFKC", str(name)))
        x = x0 + (float(box.x) + float(box.width) / 2) / scale
        y = y0 + (float(box.y) + float(box.height) / 2) / scale
        result.append((text, (round(x), round(y))))
    return result


def find(frame, task, area, name, **options):
    """Unique position containing ``name``; ``None`` when zero or several."""
    points = [point for text, point in read(frame, task, area, **options) if name in text]
    return points[0] if len(points) == 1 else None


def panel_open(frame):
    """Whether the right-hand map detail panel is open (local shared probe)."""
    return bool(_panel_open(frame))


def _key_inside(frame, area=(896, 504, 986, 628)):
    image = cv2.imdecode(np.fromfile(str(_KEY_TEMPLATE), np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return False
    x, y, r, b = area
    crop = cv2.resize(frame[y:b, x:r, :3], None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
    inner = image[5:27, 6:28, :3]
    return any(
        float(cv2.matchTemplate(crop, cv2.resize(inner, None, fx=4 * s, fy=4 * s, interpolation=cv2.INTER_CUBIC),
                                cv2.TM_CCOEFF_NORMED).max()) >= _KEY_INSIDE
        for s in (1., 1.02, .98)
    )


def f_prompt(frame):
    """Is the isolated interaction F key shown in the middle of the screen."""
    return getattr(frame, "shape", ())[:2] == (1080, 1920) and _key_inside(frame)
