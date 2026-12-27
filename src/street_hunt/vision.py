"""Real-frame recognition adapter for the street hunt.

The 1920x1080 recognisers in ``street_ui``, ``street_vision``,
``marker_vision`` and ``fight_icon`` are the calibrated port; this adapter
normalises every captured frame to the 1920x1080 reference through the shared
frame geometry rules and exposes one small read-only surface to the flow.
Nothing here sends input.
"""
from __future__ import annotations

from typing import List, Optional, Tuple

import numpy as np

from src.frame_geometry import FrameGeometryError, client_area, resize_reference

from . import fight_icon, marker_vision, street_ui, street_vision
from .calibration import ProfileSpec
from .model import PAGE_UNKNOWN, PAGE_WORLD, REFERENCE_HEIGHT, REFERENCE_WIDTH
from .ocr import find as _find
from .ocr import read as _read


class StreetVision:
    """Read-only recognition on real frames, in the 1920x1080 reference space."""

    def __init__(self, profile: ProfileSpec, task=None):
        self.profile = profile
        self.task = task

    @staticmethod
    def reference(frame):
        """Return the 1920x1080 16:9 reference frame, or ``None`` if unusable."""
        if frame is None or not hasattr(frame, "shape"):
            return None
        try:
            # Validate the real client geometry first: a 16:10 frame is never
            # stretched into 16:9; windowed captures with a title bar are cropped.
            client = client_area(frame)
            ref = resize_reference(client)
        except FrameGeometryError:
            return None
        if ref is None or getattr(ref, "shape", ())[:2] != (REFERENCE_HEIGHT, REFERENCE_WIDTH):
            return None
        return ref

    def page(self, frame) -> Optional[str]:
        ref = self.reference(frame)
        if ref is None:
            return None
        if street_vision.read_ring(ref) is not None:
            return PAGE_WORLD
        return street_ui.page(ref, self.task)

    def ring(self, frame):
        ref = self.reference(frame)
        return street_vision.read_ring(ref) if ref is not None else None

    def alarmed(self, frame) -> bool:
        ring = self.ring(frame)
        return bool(ring is not None and ring.color == street_vision.RED)

    def golden(self, frame) -> bool:
        ring = self.ring(frame)
        return bool(ring is not None and ring.color == street_vision.GOLD)

    def watching(self, frame) -> Optional[str]:
        ref = self.reference(frame)
        return street_vision.watching(ref) if ref is not None else None

    def can_expose(self, frame) -> bool:
        ref = self.reference(frame)
        return bool(street_vision.can_expose(ref)) if ref is not None else False

    def targeted(self, frame) -> bool:
        ref = self.reference(frame)
        return bool(street_vision.targeted(ref)) if ref is not None else False

    def fight_visible(self, frame) -> bool:
        ref = self.reference(frame)
        return bool(fight_icon.visible(ref)) if ref is not None else False

    def marker(self, frame):
        ref = self.reference(frame)
        if ref is None:
            return None
        return marker_vision.find_marker(ref, self.task, kind=marker_vision.PATROL)

    def spot(self, frame):
        ref = self.reference(frame)
        return street_ui.spot(ref, self.task) if ref is not None else None

    def ready(self, frame, shown) -> bool:
        ref = self.reference(frame)
        return bool(street_ui.ready(ref, self.task, shown)) if ref is not None else False

    def tracked(self, frame) -> Optional[bool]:
        ref = self.reference(frame)
        return street_ui.tracked(ref, self.task) if ref is not None else None

    def kind(self, frame) -> Optional[str]:
        ref = self.reference(frame)
        return street_ui.kind(ref, self.task) if ref is not None else None

    def balance(self, frame, area=street_ui.BALANCE_AREA) -> Optional[int]:
        ref = self.reference(frame)
        return street_ui.balance(ref, self.task, area) if ref is not None else None

    def loot(self, frame) -> bool:
        ref = self.reference(frame)
        return bool(street_ui.loot(ref, self.task)) if ref is not None else False

    def offer(self, frame):
        ref = self.reference(frame)
        return street_ui.offer(ref, self.task) if ref is not None else None

    def give_up(self, frame):
        ref = self.reference(frame)
        return street_ui.give_up(ref, self.task) if ref is not None else None

    def receipt(self, frame, coins: int) -> bool:
        ref = self.reference(frame)
        return bool(street_ui.receipt(ref, self.task, coins)) if ref is not None else False

    def onward(self, frame, here):
        ref = self.reference(frame)
        return street_ui.onward(ref, self.task, here) if ref is not None else None

    def find(self, frame, area, name) -> Optional[Tuple[int, int]]:
        ref = self.reference(frame)
        return _find(ref, self.task, area, name) if ref is not None else None

    def words(self, frame, area) -> List[Tuple[str, Tuple[int, int]]]:
        ref = self.reference(frame)
        return _read(ref, self.task, area) if ref is not None else []

    def travel_confirm(self, frame):
        ref = self.reference(frame)
        return street_ui.travel_confirm(ref, self.task) if ref is not None else None

    def travel_dialog(self, frame):
        ref = self.reference(frame)
        return street_ui.travel_dialog(ref, self.task) if ref is not None else None


__all__ = ["StreetVision", "PAGE_UNKNOWN", "PAGE_WORLD"]
