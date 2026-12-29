"""Read-only scene inspection for duration-based patrol playback.

Playback does not localise the minimap, estimate camera yaw or rely on
landmark patches: the repository has no verified native 16:9 minimap
calibration for route correction, so routes are labelled experimental and
duration-based.  This module only answers three conservative questions on a
16:9 reference frame:

* is the simplified-combat HUD (or the red fight objective) visible?
* is the open-world minimap ring visible (used only as a "still in world"
  indicator, never for position correction)?
* did the scene change since the previous sample (for stuck detection)?

Anything that cannot be confirmed as open world or combat is ``unknown`` and
stops playback without sending more input.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

from src import battle_vision
from src.street_hunt import fight_icon, street_vision
from src.street_hunt.vision import StreetVision

STATE_WORLD = "world"
STATE_COMBAT = "combat"
STATE_UNKNOWN = "unknown"

MOTION_THRESHOLD = 3.0
MOTION_SIZE = (64, 32)


@dataclass(frozen=True)
class Observation:
    state: str
    frame: Optional[np.ndarray] = None
    motion: object = None


def motion_signature(reference):
    """Downsampled grayscale side bands used to tell whether the scene moved."""
    if reference is None or not hasattr(reference, "shape"):
        return None
    frame = np.asarray(reference)
    if frame.ndim < 2 or frame.shape[0] < 2 or frame.shape[1] < 2:
        return None
    if frame.ndim == 3:
        if frame.shape[2] == 1:
            gray = frame[:, :, 0]
        else:
            gray = cv2.cvtColor(frame[:, :, :3], cv2.COLOR_BGR2GRAY)
    else:
        gray = frame
    height, width = gray.shape[:2]
    side = max(1, int(width * 0.22))
    bands = np.concatenate((gray[:, :side], gray[:, width - side:]), axis=1)
    small = cv2.resize(bands, MOTION_SIZE, interpolation=cv2.INTER_AREA)
    return small.astype(np.float32)


def scene_changed(before, after):
    """Whether two motion signatures differ enough to count as movement."""
    if before is None or after is None:
        return True
    if isinstance(before, np.ndarray) and isinstance(after, np.ndarray):
        if before.shape != after.shape:
            return True
        difference = float(
            np.mean(np.abs(before.astype(np.float32) - after.astype(np.float32)))
        )
        return difference >= MOTION_THRESHOLD
    try:
        return bool(before != after)
    except Exception:
        return True


class PatrolVision:
    """Reference-frame inspection using the shared, existing recognisers."""

    def __init__(self, task=None):
        self.task = task

    def inspect(self, frame):
        reference = StreetVision.reference(frame)
        if reference is None:
            return Observation(STATE_UNKNOWN)
        try:
            if (
                battle_vision.find_combat_hud(reference) is not None
                or fight_icon.visible(reference)
            ):
                return Observation(STATE_COMBAT, reference)
            if street_vision.read_ring(reference) is None:
                return Observation(STATE_UNKNOWN, reference)
        except Exception:
            return Observation(STATE_UNKNOWN, reference)
        return Observation(STATE_WORLD, reference, motion_signature(reference))
