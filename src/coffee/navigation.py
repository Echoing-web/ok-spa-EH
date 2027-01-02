"""Fail-closed exit adapter for a Coffee Workshop task re-used by a daily queue.

The manual coffee engine deliberately stops on the receipt page once its claim
limit is reached.  The generic daily page classifier does not know the coffee
receipt or workshop-menu screens, so queued coffee runs need their own page
evidence before the shared recovery driver may send the back key.

This module classifies coffee pages and delegates normal back-key recovery and
fresh-frame confirmation to :func:`src.daily_navigation.return_home`.  When
leaving the workshop lands on the exact ``结束经营 / 是否退出咖啡工坊？``
confirmation modal, it verifies the modal across two fresh frames under the
input guards, clicks the unique ``退出`` button, and hands verification back
to :func:`src.daily_navigation.return_home`.  It never runs or rewrites the
coffee engine and never clicks claim/start/purchase controls.
"""
from __future__ import annotations

import re
from types import MappingProxyType

from src import daily_navigation
from src.click_timing import click_task_relative
from src.coffee import vision
from src.coffee.adapter import reference_frame
from src.coffee.engine import CoffeeExit
from src.frame_geometry import REF_HEIGHT, REF_WIDTH, geometry_of, map_reference_point
from src.task_control import is_task_cancel, task_is_disabled

COFFEE_RECEIPT = "coffee_receipt"
COFFEE_MENU = "coffee_menu"
COFFEE_EXIT_CONFIRM = "coffee_exit_confirm"

# Verified on live 1920x1080 Coffee Workshop exit confirmation modal.
EXIT_CONFIRM_REGION = (600, 340, 1320, 710)
_EXIT_FORBIDDEN_WORDS = (
    "购买", "充值", "支付", "付费", "续订", "续费", "抽卡", "招募",
    "兑换", "补充", "消耗", "¥", "￥", "$", "体力", "行程", "银币",
)

# Only these two coffee pages may receive input, and only the semantic back key.
# return_home itself knows the two resting pages (world / main menu) by name;
# they end recovery without any input.  Other default actions are unreachable
# because the classifier below never reports their pages.
WORKSHOP_ACTIONS = MappingProxyType({
    COFFEE_RECEIPT: daily_navigation.BACK,
    COFFEE_MENU: daily_navigation.BACK,
})

# Pages that show an operation is still in progress, a reward is pending, or a
# result/failure overlay is present.  Their calibrated scores are the same ones
# the engine uses for those states.  They must never inherit a menu's back key.
_UNSAFE_MARKERS = (
    ("failed", 0.84),
    ("done", 0.8),
    ("rating", 0.8),
    ("again", 0.78),
    ("claim3", 0.75),
    ("claim", 0.75),
    ("refill", 0.8),
    ("beans", 0.78),
    ("mix", 0.78),
    ("heat", 0.75),
    ("foam", 0.69),
    ("paused", 0.75),
)


def _safe_back_page(scores) -> bool:
    """Return False when an engine-calibrated busy/result marker is present."""
    for key, limit in _UNSAFE_MARKERS:
        if scores(key) > limit:
            return False
    return True


def _receipt(scores) -> bool:
    """The engine's receipt predicate (CoffeeEngine._receipt), unchanged."""
    return (
        scores("exit") > 0.8
        and scores("again") > 0.78
        and scores("claim") <= 0.75
        and scores("claim3") <= 0.75
        and scores("refill") <= 0.8
    )


def _receipt_is_resting(scores) -> bool:
    """Require the receipt predicate and no unrelated busy/result marker.

    ``again`` is part of the receipt itself (it is the exit button), so it is
    the one calibrated marker that cannot also be used as a rejection guard.
    """
    if not _receipt(scores):
        return False
    for key, limit in _UNSAFE_MARKERS:
        if key != "again" and scores(key) > limit:
            return False
    return True


def classify_workshop(frame, *, task=None) -> daily_navigation.PageObservation:
    """Decode one frame into a resting page, a coffee menu/receipt, or unknown.

    Coffee templates need the calibrated 1920x1080 reference, so every frame is
    first converted with the same ``reference_frame`` adapter used by the
    running coffee session.  Invalid frames are unknown.  A frame that matches
    neither a safely backable coffee page nor the shared resting classifier is
    unknown; no default/non-coffee page is accepted as actionable.
    """
    try:
        image = reference_frame(frame)
    except CoffeeExit as error:
        return daily_navigation.PageObservation(daily_navigation.UNKNOWN,
                                                f"invalid_frame: {error}")

    cache = {}

    def scores(key):
        if key not in cache:
            cache[key] = float(vision.match(image, key))
        return cache[key]

    # A receipt is accepted only when it is the engine's receipt and no other
    # busy, reward, result, or failure overlay is readable.  The unsafe loop
    # below then rejects every non-receipt marker before either menu.
    if _receipt_is_resting(scores):
        return daily_navigation.PageObservation(COFFEE_RECEIPT)
    if not _safe_back_page(scores):
        return daily_navigation.PageObservation(daily_navigation.UNKNOWN,
                                                "coffee_busy_or_result")
    if scores("daily") > 0.79:
        return daily_navigation.PageObservation(COFFEE_MENU, "daily")
    if scores("peak") > 0.85 and scores("peakstart") > 0.85:
        return daily_navigation.PageObservation(COFFEE_MENU, "peak")

    # Already home needs no input.  Only the shared resting pages are accepted
    # from the generic classifier; other pages remain unknown here and can
    # never reach a default action through this adapter.
    try:
        observation = daily_navigation.classify_frame(frame, task=task)
    except Exception as error:
        if is_task_cancel(error):
            raise
        return daily_navigation.PageObservation(daily_navigation.UNKNOWN,
                                                "resting_classifier_error")
    page = str(getattr(observation, "page", observation) or "").strip().lower()
    if page in daily_navigation.RESTING_PAGES:
        return daily_navigation.PageObservation(page)
    return daily_navigation.PageObservation(daily_navigation.UNKNOWN)


def _norm_modal_text(raw) -> str:
    return re.sub(r"\s+", "", str(raw or ""))


def detect_exit_confirm(frame, *, task=None) -> tuple[int, int] | None:
    """Return ``(cx, cy)`` of the ``退出`` button on the Coffee exit dialog, else None.

    Accepts only the exact ``结束经营 / 是否退出咖啡工坊？ / 返回 / 退出`` dialog
    with zero purchase/refill/spending keywords.
    """
    ocr = getattr(task, "ocr", None)
    if task is None or not callable(ocr) or frame is None:
        return None
    try:
        image = reference_frame(frame)
    except CoffeeExit:
        return None
    x0, y0, x1, y1 = EXIT_CONFIRM_REGION
    crop = image[y0:y1, x0:x1, :3]
    if crop.size == 0:
        return None
    try:
        try:
            boxes = ocr(frame=crop, threshold=0.75, log=False, screenshot=False) or ()
        except TypeError:
            boxes = ocr(frame=crop) or ()
    except Exception as error:
        if is_task_cancel(error):
            raise
        return None
    items = []
    for box in boxes:
        if isinstance(box, dict):
            text = _norm_modal_text(box.get("name", box.get("text", box.get("t", ""))))
            bx = float(box.get("x", 0))
            by = float(box.get("y", 0))
            bw = float(box.get("width", box.get("w", 0)) or 0)
            bh = float(box.get("height", box.get("h", 0)) or 0)
            cx = float(box["cx"]) if "cx" in box else bx + bw / 2.0
            cy = float(box["cy"]) if "cy" in box else by + bh / 2.0
        else:
            text = _norm_modal_text(getattr(box, "name", getattr(box, "text", "")))
            bx = float(getattr(box, "x", 0))
            by = float(getattr(box, "y", 0))
            bw = float(getattr(box, "width", 0) or 0)
            bh = float(getattr(box, "height", 0) or 0)
            cx = bx + bw / 2.0
            cy = by + bh / 2.0
        if not text:
            continue
        items.append((text, x0 + cx, y0 + cy))
    if not items:
        return None
    joined = "".join(text for text, _cx, _cy in items)
    if any(word in joined for word in _EXIT_FORBIDDEN_WORDS):
        return None
    has_title = any("结束经营" in text and 360 <= cy <= 470 for text, _cx, cy in items)
    has_body = any("是否退出咖啡工坊" in text and 480 <= cy <= 580 for text, _cx, cy in items)
    has_back = any("返回" in text and 620 <= cx <= 950 and 590 <= cy <= 690 for text, cx, cy in items)
    exits = [
        (round(cx), round(cy))
        for text, cx, cy in items
        if text == "退出" and 970 <= cx <= 1300 and 590 <= cy <= 690
    ]
    if has_title and has_body and has_back and len(exits) == 1:
        return exits[0]
    return None


def _guard_passed(result) -> bool:
    if isinstance(result, tuple):
        return bool(result[0]) if result else False
    return bool(result)


def _guard_ok(task) -> bool:
    if task_is_disabled(task):
        return False
    exit_is_set = getattr(task, "exit_is_set", None)
    if callable(exit_is_set) and exit_is_set():
        return False
    fg = getattr(task, "_is_foreground", None)
    if callable(fg) and not fg():
        return False
    check = getattr(task, "_input_guard_check", None)
    if callable(check) and not _guard_passed(check()):
        return False
    return True


def _try_confirm_exit_modal(task, result):
    capture = getattr(task, "next_frame", None)
    if not callable(capture) or not callable(getattr(task, "ocr", None)):
        return result
    if not _guard_ok(task):
        return result
    first = capture()
    if detect_exit_confirm(first, task=task) is None:
        return result
    fresh = capture()
    point = detect_exit_confirm(fresh, task=task)
    if point is None:
        return result
    if not _guard_ok(task):
        return daily_navigation.NavigationResult(
            False, COFFEE_EXIT_CONFIRM, COFFEE_EXIT_CONFIRM, (),
            "guard", "退出确认框前输入守卫拒绝",
        )
    try:
        geometry = geometry_of(reference_frame(fresh))
    except CoffeeExit:
        return result
    rx, ry = map_reference_point(point[0], point[1], (REF_WIDTH, REF_HEIGHT), geometry)
    sent = click_task_relative(task, rx, ry, recheck=lambda: _guard_ok(task))
    if not sent:
        return daily_navigation.NavigationResult(
            False, COFFEE_EXIT_CONFIRM, COFFEE_EXIT_CONFIRM, (),
            "guard", "退出确认框点击未执行",
        )
    sleep = getattr(task, "sleep", None)
    if callable(sleep):
        sleep(0.6)
    return daily_navigation.return_home(
        task=task,
        classify=lambda image: classify_workshop(image, task=task),
        actions=WORKSHOP_ACTIONS,
    )


def leave_workshop(task):
    """Safely back out of the Coffee Workshop using the shared recovery driver.

    Returns the shared ``NavigationResult`` (``returned_home`` and ``reason``
    included).  Success is reported only after the driver observes a fresh
    world/main-menu frame; an unrecognised or busy coffee page receives no
    input except confirming the exact ``结束经营 / 是否退出咖啡工坊？`` modal.
    Task cancellation exceptions propagate unchanged.
    """
    result = daily_navigation.return_home(
        task=task,
        classify=lambda image: classify_workshop(image, task=task),
        actions=WORKSHOP_ACTIONS,
    )
    if result.returned_home or result.reason != "unrecognized_page":
        return result
    return _try_confirm_exit_modal(task, result)


__all__ = [
    "COFFEE_RECEIPT",
    "COFFEE_MENU",
    "COFFEE_EXIT_CONFIRM",
    "EXIT_CONFIRM_REGION",
    "WORKSHOP_ACTIONS",
    "classify_workshop",
    "detect_exit_confirm",
    "leave_workshop",
]
