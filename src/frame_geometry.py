"""Shared capture geometry for the 16:9 reference-frame features.

The game features are calibrated on a 1920x1080 client area, while ok-script
may return the raw 16:9 capture (for example 1280x720 or 2304x1296) or a
full-window capture that includes the Windows title bar.  This module owns the
title-bar shape and aspect-ratio policy once; callers keep their own
interpolation, dtype and error-reporting choices because those are part of the
individual vision pipelines.
"""
from __future__ import annotations

from dataclasses import dataclass
import os

import cv2
import numpy as np

REF_WIDTH = 1920
REF_HEIGHT = 1080
REFERENCE_SIZE = (REF_WIDTH, REF_HEIGHT)

# Observed full-window WGC shape: 52 px title bar + 2 px left/right frame.
CAPTURE_WITH_TITLE_BAR = (1134, 1924)
CLIENT_TOP = 52
CLIENT_BOTTOM = 1132
CLIENT_LEFT = 2
CLIENT_RIGHT = 1922

# The 16:9 tolerance is shared by the calibrated readers and adapters.
ASPECT_RATIO = 16 / 9
ASPECT_TOLERANCE = 0.015

# Dynamic title-bar fallback bounds (used only when no hwnd/chrome insets exist).
# Strictly below 16:10's 10% excess height (e.g. 1280x800 has excess=80px=10%)
# while covering scaled Windows 10/11 title bars (e.g. 1298x767 ~4.8%,
# 1924x1134 ~4.6%, 2564x1509 ~4.4%, 2560x1490 ~3.4%, 1280x759 ~5.1%).
_CHROME_MIN_TOP_PX = 20
_CHROME_MAX_TOP_PX = 96
_CHROME_MAX_EXCESS_FRACTION = 0.065
_CHROME_MAX_SIDE_BORDER_PX = 12
_CHROME_MAX_BOTTOM_BORDER_PX = 16


def _is_valid_16_9_rect(rect: tuple[int, int, int, int]) -> bool:
    left, top, right, bottom = rect
    out_w = right - left
    out_h = bottom - top
    return out_w > 0 and out_h > 0 and abs(out_w / out_h - ASPECT_RATIO) <= ASPECT_TOLERANCE


def window_chrome_insets(hwnd) -> tuple[int, int, int, int] | None:
    """Return ``(left, top, right, bottom)`` frame/title-bar insets via Win32.

    Uses read-only ``GetWindowRect``, ``GetClientRect`` and ``ClientToScreen``.
    Returns ``None`` off Windows, for invalid handles, or when Win32 fails.
    """
    if os.name != "nt" or hwnd is None:
        return None
    try:
        handle = int(hwnd)
    except (TypeError, ValueError):
        return None
    if handle <= 0:
        return None
    try:
        import win32gui

        if not win32gui.IsWindow(handle):
            return None
        win_left, win_top, win_right, win_bottom = win32gui.GetWindowRect(handle)
        cli_left, cli_top, cli_right, cli_bottom = win32gui.GetClientRect(handle)
        origin_x, origin_y = win32gui.ClientToScreen(handle, (cli_left, cli_top))
    except Exception:
        return None
    cli_w = cli_right - cli_left
    cli_h = cli_bottom - cli_top
    if cli_w <= 0 or cli_h <= 0:
        return None
    left = origin_x - win_left
    top = origin_y - win_top
    right = win_right - (origin_x + cli_w)
    bottom = win_bottom - (origin_y + cli_h)
    if min(left, top, right, bottom) < 0:
        return None
    if not (left or top or right or bottom):
        return None
    return int(left), int(top), int(right), int(bottom)


def infer_title_bar_rect(
    width: int,
    height: int,
    *,
    hwnd=None,
    chrome_insets: tuple[int, int, int, int] | None = None,
    inset_sides: bool = False,
) -> tuple[int, int, int, int] | None:
    """Return ``(left, top, right, bottom)`` 16:9 client rect inside a window capture.

    Priority:
    1. Explicit ``chrome_insets`` or read-only Win32 ``window_chrome_insets(hwnd)``.
    2. Exact legacy 1924x1134 shape (preserving historical constants).
    3. Dynamic Windows title-bar / border derivation for scaled 16:9 captures
       (e.g. 1298x767 or 2560x1440 @ 125% DPI full-window WGC frames).

    Every candidate is validated against ``ASPECT_RATIO`` using the final
    returned rectangle so callers never receive an out-of-tolerance crop.
    """
    if width <= 0 or height <= 0:
        return None

    insets = chrome_insets if chrome_insets is not None else window_chrome_insets(hwnd)
    if insets is not None:
        left, top, right, bottom = (int(v) for v in insets)
        if min(left, top, right, bottom) >= 0 and (left or top or right or bottom):
            candidate = (
                (left, top, width - right, height - bottom)
                if inset_sides
                else (0, top, width, height - bottom)
            )
            if _is_valid_16_9_rect(candidate):
                return candidate
        return None

    if (height, width) == CAPTURE_WITH_TITLE_BAR:
        if inset_sides:
            return CLIENT_LEFT, CLIENT_TOP, CLIENT_RIGHT, CLIENT_BOTTOM
        return 0, CLIENT_TOP, width, CLIENT_BOTTOM

    # Dynamic fallback when neither hwnd nor insets are supplied.
    expected_full_h = width / ASPECT_RATIO
    excess_full_h = height - expected_full_h
    if excess_full_h < _CHROME_MIN_TOP_PX or excess_full_h > min(
        _CHROME_MAX_TOP_PX, height * _CHROME_MAX_EXCESS_FRACTION
    ):
        return None

    max_side = min(_CHROME_MAX_SIDE_BORDER_PX, (width - 1) // 2)
    for side in range(0, max_side + 1):
        cw = width - 2 * side
        target_h = round(cw / ASPECT_RATIO)
        excess = height - target_h
        if target_h <= 0 or excess < _CHROME_MIN_TOP_PX or excess > _CHROME_MAX_TOP_PX:
            continue
        bottom = side if excess - side >= _CHROME_MIN_TOP_PX and side <= _CHROME_MAX_BOTTOM_BORDER_PX else 0
        top = excess - bottom
        if top < _CHROME_MIN_TOP_PX or top > _CHROME_MAX_TOP_PX:
            continue
        candidate = (
            (side, top, width - side, height - bottom)
            if inset_sides
            else (0, top, width, height - bottom)
        )
        if _is_valid_16_9_rect(candidate):
            return candidate
    return None


class ClientFrame(np.ndarray):
    """An ndarray view that carries its source client size and content rect."""

    def __array_finalize__(self, obj):
        if obj is None:
            return
        self.client_size = getattr(obj, "client_size", None)
        self.content_rect = getattr(obj, "content_rect", None)


@dataclass(frozen=True)
class FrameGeometry:
    """Where a normalized frame came from inside the full client area.

    ``client_size`` is the full client area ``(width, height)``; ``content_rect``
    is ``(left, top, right, bottom)`` of the 16:9 content inside it.
    """

    client_size: tuple[int, int]
    content_rect: tuple[int, int, int, int]


def attach_geometry(array, geometry):
    """Return ``array`` as a ClientFrame carrying ``geometry`` (or None)."""
    view = array.view(ClientFrame)
    if geometry is None:
        view.client_size = None
        view.content_rect = None
    else:
        view.client_size = geometry.client_size
        view.content_rect = geometry.content_rect
    return view


def geometry_of(frame):
    """Return the FrameGeometry attached to a frame, or None."""
    size = getattr(frame, "client_size", None)
    rect = getattr(frame, "content_rect", None)
    if size is None or rect is None:
        return None
    return FrameGeometry(tuple(size), tuple(rect))


def map_reference_point(x, y, reference_size, geometry):
    """Map a reference-frame point to relative coordinates of the full client.

    Without letterbox cropping this is simply ``x / ref_width, y / ref_height``.
    With a content rect, the point is mapped into the full client area so
    ``click_relative`` still lands on the recognized element.
    """
    ref_width, ref_height = reference_size
    if geometry is None:
        return x / ref_width, y / ref_height
    left, top, right, bottom = geometry.content_rect
    client_width, client_height = geometry.client_size
    content_x = left + (x / ref_width) * (right - left)
    content_y = top + (y / ref_height) * (bottom - top)
    return content_x / client_width, content_y / client_height


_DARK_BAND_MAX_VALUE = 24
_DARK_BAND_MIN_PIXELS = 2
_DARK_BAND_FRACTION = 0.002


def _dark_band_depth(lines, minimum):
    depth = 0
    for line in lines:
        if line.size == 0:
            break
        try:
            if float(np.max(line)) > _DARK_BAND_MAX_VALUE:
                break
        except (TypeError, ValueError):
            break
        depth += 1
    return depth if depth >= minimum else 0


def detect_letterbox(frame):
    """Return ``(left, top, right, bottom)`` content rect after dark bars, or None.

    Only solid dark bands on the outer edges (same threshold as the screenshot
    privacy guard) are removed.  Frames with no bars, or entirely dark frames,
    return None so the caller keeps its normal aspect-ratio rejection.
    """
    rgb = frame[..., :3] if frame.ndim == 3 else frame
    height, width = rgb.shape[:2]
    rows = min(height, max(_DARK_BAND_MIN_PIXELS, round(height * _DARK_BAND_FRACTION)))
    columns = min(width, max(_DARK_BAND_MIN_PIXELS, round(width * _DARK_BAND_FRACTION)))
    top = _dark_band_depth(rgb, rows)
    bottom = _dark_band_depth(rgb[::-1], rows)
    columns_view = rgb.swapaxes(0, 1)
    left = _dark_band_depth(columns_view, columns)
    right = _dark_band_depth(columns_view[::-1], columns)
    if not (top or bottom or left or right):
        return None
    if top + bottom >= height or left + right >= width:
        return None
    return left, top, width - right, height - bottom


class FrameGeometryError(ValueError):
    """The capture cannot be mapped to a 16:9 client area.

    ``reason`` is one of ``missing`` (no frame), ``invalid`` (not an image
    shape) or ``aspect`` (not a usable 16:9 viewport).
    """

    def __init__(self, reason: str, message: str = ""):
        self.reason = reason
        super().__init__(message or reason)


def client_area(
    frame,
    *,
    inset_sides: bool = False,
    hwnd=None,
    chrome_insets: tuple[int, int, int, int] | None = None,
):
    """Return the 16:9 client portion of ``frame`` without resizing it.

    ``inset_sides`` also removes the window side frame.  Priority:
    legacy ``1924x1134`` (when no explicit ``hwnd``/``chrome_insets``) ->
    explicit Win32/``chrome_insets`` -> dark letterbox bars -> dynamic scaled
    title-bar fallback.
    Raises :class:`FrameGeometryError` when the input is unusable.
    """
    if frame is None:
        raise FrameGeometryError("missing", "未捕获到游戏画面")
    shape = getattr(frame, "shape", None)
    if shape is None or len(shape) < 2:
        raise FrameGeometryError("invalid", "游戏画面格式无效")
    orig_height, orig_width = int(shape[0]), int(shape[1])
    if orig_width <= 0 or orig_height <= 0:
        raise FrameGeometryError("aspect", "游戏客户区不是 16:9")

    if tuple(shape[:2]) == CAPTURE_WITH_TITLE_BAR and chrome_insets is None and hwnd is None:
        rows = slice(CLIENT_TOP, CLIENT_BOTTOM)
        if inset_sides:
            frame = frame[rows, CLIENT_LEFT:CLIENT_RIGHT]
        else:
            frame = frame[rows]
        height, width = frame.shape[:2]
        return attach_geometry(frame, FrameGeometry((width, height), (0, 0, width, height)))

    height, width = orig_height, orig_width
    ratio_ok = abs(width / height - ASPECT_RATIO) <= ASPECT_TOLERANCE
    content = (0, 0, width, height)
    if not ratio_ok:
        if hwnd is not None or chrome_insets is not None:
            chrome_rect = infer_title_bar_rect(
                width,
                height,
                hwnd=hwnd,
                chrome_insets=chrome_insets,
                inset_sides=inset_sides,
            )
            if chrome_rect is not None:
                left, top, right, bottom = chrome_rect
                crop = frame[top:bottom, left:right]
                ch, cw = crop.shape[:2]
                if cw > 0 and ch > 0 and abs(cw / ch - ASPECT_RATIO) <= ASPECT_TOLERANCE:
                    return attach_geometry(crop, FrameGeometry((orig_width, orig_height), chrome_rect))
        detected = detect_letterbox(frame)
        if detected is not None:
            left, top, right, bottom = detected
            content_width, content_height = right - left, bottom - top
            if content_width > 0 and content_height > 0 and (
                abs(content_width / content_height - ASPECT_RATIO) <= ASPECT_TOLERANCE
            ):
                frame = frame[top:bottom, left:right]
                return attach_geometry(frame, FrameGeometry((orig_width, orig_height), detected))
        if hwnd is None and chrome_insets is None:
            chrome_rect = infer_title_bar_rect(width, height, inset_sides=inset_sides)
            if chrome_rect is not None:
                left, top, right, bottom = chrome_rect
                crop = frame[top:bottom, left:right]
                ch, cw = crop.shape[:2]
                if cw > 0 and ch > 0 and abs(cw / ch - ASPECT_RATIO) <= ASPECT_TOLERANCE:
                    return attach_geometry(crop, FrameGeometry((orig_width, orig_height), chrome_rect))
        raise FrameGeometryError("aspect", "游戏客户区不是 16:9")
    return attach_geometry(frame, FrameGeometry((orig_width, orig_height), content))


def resize_reference(
    frame,
    size: tuple[int, int] = REFERENCE_SIZE,
    *,
    interpolation: int = cv2.INTER_LINEAR,
    always: bool = False,
):
    """Resize an already validated client frame to ``size``.

    ``size`` is ``(width, height)`` like ``cv2.resize``.  With ``always=False``
    an already calibrated frame is returned unchanged; ``always=True`` keeps
    the historical always-resize behaviour of the estate reader.
    """
    height, width = frame.shape[:2]
    if not always and (width, height) == size:
        return frame
    resized = cv2.resize(frame, size, interpolation=interpolation)
    geometry = geometry_of(frame)
    if geometry is not None:
        return attach_geometry(resized, geometry)
    return resized
