"""Template + OCR vision for the street werewolf hunt.

``StreetVision.observe`` turns one captured frame into an ``Observation``.
All coordinates it returns are in the 1920x1080 16:9 logical space the
session maps onto the real client area; the frame itself is only resized to
that reference for matching (never stretched from another aspect ratio --
the session rejects non-16:9 frames before vision sees them).
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Tuple

import cv2
import numpy as np

from src.frame_geometry import resize_reference
from src.template_vision import best_template_match

from .calibration import (
    BUTTON_CLAIM_TEMPLATE,
    PATROL_TEMPLATES,
    PROMPT_EXPOSE_TEMPLATE,
    SCREEN_TEMPLATES,
    TARGET_TEMPLATES,
    ProfileSpec,
    patrol_template,
)
from .model import (
    ButtonSignal,
    Observation,
    PatrolPin,
    REFERENCE_HEIGHT,
    REFERENCE_WIDTH,
    SCREEN_CLAIM_OFFER,
    SCREEN_UNKNOWN,
    SCREEN_WORLD,
    TargetSignal,
)

DEFAULT_THRESHOLD = 0.86
# Two screen templates closer than this are treated as ambiguous -> unknown.
SCREEN_MARGIN = 0.03

_COST_RE = re.compile(r"(\d{1,3})\s*空闲行程")
_IDLE_RE = re.compile(r"(\d{1,3})\s*[/／]\s*300")


def _load_template(path: Path) -> np.ndarray:
    try:
        raw = np.fromfile(path, dtype=np.uint8)
        image = cv2.imdecode(raw, cv2.IMREAD_COLOR) if raw.size else None
    except Exception as exc:  # pragma: no cover - unreadable asset
        raise FileNotFoundError(f"无法读取街巷狼人模板 {path}：{exc}") from exc
    if image is None or image.size == 0:
        raise FileNotFoundError(f"无法解码街巷狼人模板 {path}")
    return image


def _unique_number(pattern: re.Pattern, texts: Iterable[str]) -> Optional[int]:
    values = set()
    for text in texts:
        for match in pattern.finditer(text or ""):
            values.add(int(match.group(1)))
    if len(values) != 1:
        return None
    return values.pop()


class StreetVision:
    """Recognise the street hunt screens and the signals each one offers."""

    def __init__(
        self,
        profile: ProfileSpec,
        *,
        task: Any = None,
        ocr: Optional[Callable[..., Iterable[Any]]] = None,
        threshold: float = DEFAULT_THRESHOLD,
        directory: Optional[Path] = None,
    ):
        self.profile = profile
        self.task = task
        self._ocr = ocr
        self.threshold = float(threshold)
        self.directory = Path(directory) if directory is not None else profile.template_dir
        self._templates: Dict[str, np.ndarray] = {}
        for key, filename in profile.templates.items():
            self._templates[key] = _load_template(self.directory / filename)

    # ---- matching helpers -------------------------------------------------
    def _best(self, key: str, image: np.ndarray):
        template = self._templates.get(key)
        if template is None:
            return None
        match = best_template_match(image, template, threshold=self.threshold)
        if match is None or not math.isfinite(match.score) or match.score < self.threshold:
            return None
        return match

    @staticmethod
    def _center(match) -> Tuple[int, int]:
        x = int(match.x + match.width / 2.0)
        y = int(match.y + match.height / 2.0)
        x = max(0, min(REFERENCE_WIDTH - 1, x))
        y = max(0, min(REFERENCE_HEIGHT - 1, y))
        return x, y

    def _screen(self, image: np.ndarray) -> str:
        scores: Dict[str, float] = {}
        for screen, key in SCREEN_TEMPLATES.items():
            match = self._best(key, image)
            if match is not None:
                scores[screen] = float(match.score)
        if not scores:
            return SCREEN_UNKNOWN
        best_screen, best_score = max(scores.items(), key=lambda item: item[1])
        for screen, score in scores.items():
            if screen != best_screen and best_score - score < SCREEN_MARGIN:
                return SCREEN_UNKNOWN
        return best_screen

    # ---- public recognition ----------------------------------------------
    def find_patrol(self, frame: Any, points: Iterable[int]) -> Tuple[PatrolPin, ...]:
        """Locate the patrol pins for the wanted point numbers on a map frame."""
        image = self._reference(frame)
        if image is None:
            return ()
        pins = []
        for point in points:
            key = patrol_template(point)
            if key not in PATROL_TEMPLATES or key not in self._templates:
                continue
            match = self._best(key, image)
            if match is None:
                continue
            x, y = self._center(match)
            pins.append(PatrolPin(point=int(point), x=x, y=y, score=float(match.score)))
        return tuple(pins)

    def _reference(self, frame: Any) -> Optional[np.ndarray]:
        if frame is None:
            return None
        try:
            array = np.asarray(frame)
        except Exception:
            return None
        if array.ndim not in (2, 3) or array.size == 0:
            return None
        try:
            # Template matching needs uint8 BGR on both sides: a grayscale or
            # BGRA capture would otherwise crash OpenCV instead of being
            # treated as an unknown frame.
            if array.ndim == 2:
                array = cv2.cvtColor(np.ascontiguousarray(array), cv2.COLOR_GRAY2BGR)
            elif array.shape[2] == 1:
                array = cv2.cvtColor(np.ascontiguousarray(array[:, :, 0]), cv2.COLOR_GRAY2BGR)
            elif array.shape[2] == 4:
                array = cv2.cvtColor(np.ascontiguousarray(array), cv2.COLOR_BGRA2BGR)
            elif array.shape[2] != 3:
                return None
            if array.dtype != np.uint8:
                array = np.clip(array, 0, 255).astype(np.uint8)
            return resize_reference(array)
        except Exception:
            return None

    def _read_texts(self, image: np.ndarray) -> Tuple[str, ...]:
        if self._ocr is not None:
            boxes = self._ocr(image)
        elif self.task is not None:
            from src.compat.ok_script.onnx_ocr import read_onnx_ocr_boxes

            rgb = image[:, :, :3] if image.ndim == 3 else image
            boxes = read_onnx_ocr_boxes(self.task, rgb)
            if boxes is None:
                boxes = self.task.ocr(frame=rgb, threshold=0.8, log=False, screenshot=False)
        else:
            return ()
        texts = []
        for box in boxes or ():
            text = getattr(box, "name", None)
            if text is None:
                text = getattr(box, "text", None)
            if text is None and isinstance(box, Mapping):
                text = box.get("name", box.get("text"))
            if isinstance(text, str) and text.strip():
                texts.append(text)
        return tuple(texts)

    def observe(self, frame: Any) -> Observation:
        image = self._reference(frame)
        if image is None:
            return Observation()
        screen = self._screen(image)
        if screen == SCREEN_UNKNOWN:
            return Observation()
        if screen == SCREEN_WORLD:
            return self._observe_world(image)
        if screen == SCREEN_CLAIM_OFFER:
            return self._observe_claim_offer(image)
        return Observation(screen=screen)

    def _observe_world(self, image: np.ndarray) -> Observation:
        best = None
        best_kind = "werewolf"
        for kind, key in TARGET_TEMPLATES.items():
            match = self._best(key, image)
            if match is None:
                continue
            if best is None or match.score > best.score:
                best = match
                best_kind = kind
        target = None
        if best is not None:
            x, y = self._center(best)
            target = TargetSignal(x=x, y=y, kind=best_kind, score=float(best.score))
        prompt = self._best(PROMPT_EXPOSE_TEMPLATE, image)
        return Observation(screen=SCREEN_WORLD, target=target, expose_prompt=prompt is not None)

    def _observe_claim_offer(self, image: np.ndarray) -> Observation:
        button = self._best(BUTTON_CLAIM_TEMPLATE, image)
        signal = None
        if button is not None:
            x, y = self._center(button)
            signal = ButtonSignal(x=x, y=y, score=float(button.score))
        texts = self._read_texts(image)
        return Observation(
            screen=SCREEN_CLAIM_OFFER,
            claim_button=signal,
            claim_cost=_unique_number(_COST_RE, texts),
            idle_remaining=_unique_number(_IDLE_RE, texts),
        )
