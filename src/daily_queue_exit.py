"""Conservative, page-verified handoff adapters for daily-queue manual tasks.

The queue always asks for exactly one leave attempt after a borrowed task
finishes.  Each adapter here either observes a positively recognised page and
uses that feature's own foreground session (which keeps the project's standard
click timing and input guards), or returns ``returned_home=False`` without
sending any input.  Unknown pages never receive a guessed Esc/click, every
loop is bounded, and a skip/exit click is sent at most once with a fresh-frame
check afterwards - an unchanged page stops instead of retrying.
"""
from __future__ import annotations

import time

from src import daily_navigation
from src.daily_navigation import NavigationResult, NavigationStep, UNKNOWN
from src.queue_policy import (
    QueueHandoff, coffee_reward_skip_allowed, red_vine_loss_skip_allowed,
)
from src.task_control import is_task_cancel

_COFFEE_SKIP_POINT = (621, 988)
_QUIT_MAX_STEPS = 8
_HOTEL_QUIT_MAX_STEPS = 8


def _result(returned_home, start_page, end_page, reason="", detail="", steps=()):
    return NavigationResult(
        bool(returned_home), str(start_page or UNKNOWN), str(end_page or UNKNOWN),
        tuple(steps), str(reason or ""), str(detail or ""),
    )


def _guard_allows(task) -> bool:
    if task is None:
        return False
    if getattr(task, "enabled", True) is not True:
        return False
    stop = getattr(task, "exit_is_set", None)
    if callable(stop) and bool(stop()):
        return False
    foreground = getattr(task, "_is_foreground", None)
    if callable(foreground) and not bool(foreground()):
        return False
    return True


def _coffee_reward_image(image) -> bool:
    from src.coffee import vision

    try:
        return float(vision.match(image, "claim3")) > 0.75
    except Exception:
        return False


def _coffee_is_reward(task) -> tuple[bool | None, str]:
    """Return (reward-page?, error).  None means the frame was unreadable."""
    try:
        raw = task.next_frame()
    except Exception as error:
        if is_task_cancel(error):
            raise
        return None, f"capture_error: {type(error).__name__}"
    if raw is None:
        return None, "capture_error: empty frame"
    try:
        from src.coffee.adapter import reference_frame

        image = reference_frame(raw)
    except Exception as error:
        if is_task_cancel(error):
            raise
        return None, f"coffee_frame_unavailable: {str(error) or type(error).__name__}"
    return _coffee_reward_image(image), ""


def _leave_coffee(task, context: QueueHandoff | None) -> NavigationResult:
    from src.coffee.navigation import leave_workshop

    if context is None:
        # Legacy direct seam: no handoff facts means no skip authorization.
        return leave_workshop(task)
    is_reward, error = _coffee_is_reward(task)
    if is_reward is None:
        return _result(False, UNKNOWN, UNKNOWN, "capture_error", error)
    if not is_reward:
        # Receipt/menu/world pages keep the existing fail-closed adapter.
        try:
            return leave_workshop(task)
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            return _result(False, UNKNOWN, UNKNOWN, "handoff_error",
                           f"{type(exc).__name__}: {exc}")
    if not coffee_reward_skip_allowed(context):
        return _result(
            False, "coffee_reward", "coffee_reward", "coffee_reward_preserved",
            "Coffee reward page was left untouched; no skip click was authorized or eligible.",
        )

    from src.coffee.adapter import CoffeeSession

    session = None
    try:
        session = CoffeeSession(task)
        image = session.screen()
        if not _coffee_reward_image(image):
            return _result(
                False, "coffee_reward", "coffee_reward", "coffee_page_changed",
                "Coffee reward page changed before the skip click; no input was sent.",
            )
        session.click(*_COFFEE_SKIP_POINT, delay=0.8)
        after = session.screen()
        if _coffee_reward_image(after):
            # Exactly one attempt; an unchanged page is not retried.
            return _result(
                False, "coffee_reward", "coffee_reward", "coffee_skip_unconfirmed",
                "Coffee reward page did not change after one skip click; no retry was made.",
                [NavigationStep("skip", "coffee_reward", _COFFEE_SKIP_POINT)],
            )
    except Exception as exc:
        if is_task_cancel(exc):
            raise
        return _result(
            False, "coffee_reward", "coffee_reward", "input_error",
            f"{type(exc).__name__}: {exc}",
        )
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
    try:
        return leave_workshop(task)
    except Exception as exc:
        if is_task_cancel(exc):
            raise
        return _result(False, "coffee_reward", UNKNOWN, "handoff_error",
                       f"{type(exc).__name__}: {exc}")


def _card_ocr(task, image):
    ocr = getattr(task, "ocr", None)
    if not callable(ocr):
        return []
    boxes = ocr(frame=image) or ()
    lines = []
    for box in boxes:
        raw = getattr(box, "name", "") or getattr(box, "text", "") or ""
        text = " ".join(str(raw).splitlines()).strip()
        if not text or "UID" in text.upper():
            continue
        x = int(round(float(getattr(box, "x", 0) or 0)))
        y = int(round(float(getattr(box, "y", 0) or 0)))
        width = float(getattr(box, "width", 0) or 0)
        height = float(getattr(box, "height", 0) or 0)
        cx = int(round(x + width / 2))
        cy = int(round(y + height / 2))
        if cx < 420 and cy > 1035:
            continue
        lines.append({"t": text, "x": x, "y": y, "cx": cx, "cy": cy})
    return lines


def _card_text(lines) -> str:
    return " ".join(str(line.get("t", "") or "") for line in (lines or ()))


def _card_loss_exit(lines):
    """Return the left exit word on a verified Red Vine loss-reward page.

    The page must positively read 失败 and a settlement marker.  Only a single
    「退出」 label inside the left button region is accepted; retry/claim labels
    anywhere on the page make it ambiguous and no input is sent.
    """
    if not lines:
        return None
    text = _card_text(lines)
    if "失败" not in text:
        return None
    if not any(token in text for token in ("领取奖励", "重新挑战", "跳过")):
        return None
    matches = []
    for line in lines:
        word = str(line.get("t", "") or "")
        if "退出" not in word:
            continue
        cx = float(line.get("cx", -1))
        cy = float(line.get("cy", -1))
        if 500 <= cx <= 760 and 930 <= cy <= 1050:
            matches.append(line)
    if len(matches) != 1:
        return None
    hit = matches[0]
    # Never accept a point overlapping the retry/claim columns.
    if any(
        token in str(line.get("t", "") or "")
        and abs(float(line.get("cx", 0)) - float(hit.get("cx", 0))) < 90
        and token != "退出"
        for line in lines
        for token in ("重新挑战", "领取奖励", "跳过")
    ):
        return None
    return hit


def _card_is_loss_page(lines) -> bool:
    text = _card_text(lines)
    return "失败" in text and any(
        token in text for token in ("领取奖励", "重新挑战", "跳过", "退出")
    )


def _classify_cardgame(task, image, session=None) -> daily_navigation.PageObservation:
    try:
        base = daily_navigation.classify_frame(image, task=task)
    except Exception as error:
        if is_task_cancel(error):
            raise
        base = daily_navigation.PageObservation(UNKNOWN)
    if getattr(base, "page", UNKNOWN) in daily_navigation.RESTING_PAGES:
        return base
    try:
        lines = _card_ocr(task, image)
    except Exception as error:
        if is_task_cancel(error):
            raise
        return daily_navigation.PageObservation(UNKNOWN, "card_ocr_error")
    text = _card_text(lines)
    if _card_is_loss_page(lines):
        return daily_navigation.PageObservation("card_result", "loss")
    if any(token in text for token in ("领取奖励", "重新挑战", "跳过")):
        return daily_navigation.PageObservation("card_result", "result")
    if any(token in text for token in ("开始竞秘", "继续游戏", "关卡选择")):
        return daily_navigation.PageObservation("card_select")
    if "挑战" in text and any(token in text for token in ("红藤", "难度", "角色")):
        return daily_navigation.PageObservation("card_select", "character")
    return daily_navigation.PageObservation(UNKNOWN)


def _leave_cardgame_after(task, session=None) -> NavigationResult:
    def classify(image):
        return _classify_cardgame(task, image, session)

    try:
        return daily_navigation.return_home(
            task=task,
            session=session,
            classify=classify,
            actions={"card_select": daily_navigation.BACK},
        )
    except Exception as exc:
        if is_task_cancel(exc):
            raise
        return _result(False, UNKNOWN, UNKNOWN, "handoff_error",
                       f"{type(exc).__name__}: {exc}")


def _leave_cardgame(task, context: QueueHandoff | None) -> NavigationResult:
    from src.cardgame.adapter import CardSession

    session = None
    try:
        raw = task.next_frame() if callable(getattr(task, "next_frame", None)) else None
        if raw is None:
            return _result(False, UNKNOWN, UNKNOWN, "capture_error", "取帧返回空帧")
        from src.cardgame.adapter import reference_frame

        image = reference_frame(raw)
        lines = _card_ocr(task, image)
    except Exception as error:
        if is_task_cancel(error):
            raise
        return _result(False, UNKNOWN, UNKNOWN, "capture_error",
                       f"{type(error).__name__}: {error}")
    if _card_is_loss_page(lines):
        if not red_vine_loss_skip_allowed(context):
            return _result(
                False, "card_result", "card_result", "red_vine_loss_preserved",
                "Red Vine loss reward was left untouched; no exit click was authorized or eligible.",
            )
        hit = _card_loss_exit(lines)
        if hit is None:
            return _result(
                False, "card_result", "card_result", "red_vine_exit_unconfirmed",
                "Red Vine failure page exit label could not be verified; no input was sent.",
            )
        try:
            session = CardSession(task)
            fresh = session.screen()
            fresh_lines = session.ocr(fresh)
            fresh_hit = _card_loss_exit(fresh_lines)
            if fresh_hit is None:
                return _result(
                    False, "card_result", "card_result", "red_vine_page_changed",
                    "Red Vine failure page changed before the exit click; no input was sent.",
                )
            point = (int(round(float(fresh_hit["cx"]))), int(round(float(fresh_hit["cy"]))))
            session.click(*point, delay=0.8)
            after_lines = session.ocr(session.screen())
            if _card_is_loss_page(after_lines) and _card_loss_exit(after_lines) is not None:
                return _result(
                    False, "card_result", "card_result", "red_vine_exit_unconfirmed",
                    "Red Vine failure page did not change after one exit click; no retry was made.",
                    [NavigationStep("exit", "card_result", point)],
                )
        except Exception as exc:
            if is_task_cancel(exc):
                raise
            return _result(False, "card_result", "card_result", "input_error",
                           f"{type(exc).__name__}: {exc}")
    return _leave_cardgame_after(task, session=session)


def _leave_hotel(task) -> NavigationResult:
    from src.hotel import vision
    from src.hotel.adapter import HotelSession

    session = None
    try:
        session = HotelSession(task)
        steps = []
        for _ in range(_HOTEL_QUIT_MAX_STEPS):
            if not _guard_allows(task):
                return _result(False, UNKNOWN, UNKNOWN, "stopped",
                               "Task stopped, no further input was sent.")
            image = session.screen()
            view = vision.FrameView(image, task)
            if vision.returned_home(view):
                return _result(True, "hotel", "home", steps=steps)
            action = None
            for finder in (
                vision.settlement_exit_action,
                vision.abort_settlement_action,
                vision.early_settlement_exit_action,
                vision.abort_confirm_action,
                vision.early_settle_confirm_action,
                vision.pause_quit_action,
            ):
                action = finder(view)
                if action is not None:
                    break
            if action is None or getattr(action, "kind", "") != "click":
                return _result(
                    False, "hotel", UNKNOWN, "unsupported_page",
                    "Hotel page has no verified safe exit action; no input was sent.",
                    steps,
                )
            point = getattr(action, "point", None)
            if not isinstance(point, (tuple, list)) or len(point) != 2:
                return _result(False, "hotel", UNKNOWN, "unsupported_page",
                               "Hotel exit action had no verified target point.",
                               steps)
            session.click(int(point[0]), int(point[1]), delay=0.6)
            steps.append(NavigationStep("click", "hotel", (int(point[0]), int(point[1])),
                                        getattr(action, "label", "")))
        return _result(False, "hotel", UNKNOWN, "no_progress",
                       "Hotel exit did not confirm a safe page within the bounded attempts.",
                       steps)
    except Exception as exc:
        if is_task_cancel(exc):
            raise
        return _result(False, "hotel", UNKNOWN, "handoff_error",
                       f"{type(exc).__name__}: {exc}")
    finally:
        if session is not None:
            try:
                session.release_held()
            except Exception:
                pass


def _leave_bounty(task) -> NavigationResult:
    from src.bounty.frames import normalize_frame as bounty_normalize
    from src.bounty.model import Page
    from src.bounty.navigation import BountySession
    from src.bounty.vision import BountyVision

    safe_back = {
        Page.MENU_ENTRY, Page.BOARD, Page.CASE, Page.PANEL, Page.DETAIL, Page.MAP,
    }
    session = None
    try:
        session = BountySession(task)
        vision = BountyVision(task)
        steps = []
        for _ in range(_QUIT_MAX_STEPS):
            if not _guard_allows(task):
                return _result(False, UNKNOWN, UNKNOWN, "stopped",
                               "Task stopped, no further input was sent.")
            raw = task.next_frame()
            if raw is None:
                return _result(False, UNKNOWN, UNKNOWN, "capture_error",
                               "取帧返回空帧")
            obs = vision.observe(bounty_normalize(raw))
            page = obs.page
            if page in (Page.WORLD, Page.MENU):
                return _result(True, getattr(obs, "page", "bounty"), str(page),
                               steps=steps)
            if page not in safe_back:
                return _result(
                    False, str(page), str(page), "unsupported_page",
                    f"Bounty page {page!r} has no verified safe exit; no input was sent.",
                    steps,
                )
            session.press_key("esc", down_time=0.08, after_sleep=0.35)
            session.sleep(0.25)
            steps.append(NavigationStep("back", str(page)))
        return _result(False, "bounty", UNKNOWN, "no_progress",
                       "Bounty exit did not confirm a safe page within the bounded attempts.",
                       steps)
    except Exception as exc:
        if is_task_cancel(exc):
            raise
        return _result(False, "bounty", UNKNOWN, "handoff_error",
                       f"{type(exc).__name__}: {exc}")


def _leave_street(task) -> NavigationResult:
    from src.street_hunt.calibration import (
        load_calibration, resolve_profile, unverified_attempts_allowed,
    )
    from src.street_hunt.model import HuntExit
    from src.street_hunt.navigation import StreetNavigator, StreetSession
    from src.street_hunt.vision import StreetVision

    session = None
    try:
        session = StreetSession(task)
        frame = session.screen()
        shape = getattr(frame, "shape", None)
        if shape is None or len(shape) < 2:
            return _result(False, UNKNOWN, UNKNOWN, "capture_error",
                           "未取得有效的游戏画面，未发送任何输入")
        height, width = int(shape[0]), int(shape[1])
        profile = resolve_profile(
            width, height, load_calibration(),
            allow_unverified=unverified_attempts_allowed(),
        )
        navigator = StreetNavigator(
            session, StreetVision(profile, task=task), profile.actions,
        )
        navigator.home()
        return _result(True, "street", "world")
    except HuntExit as exc:
        return _result(False, "street", UNKNOWN, "street_exit_unconfirmed", str(exc))
    except (OSError, FileNotFoundError) as exc:
        return _result(False, "street", UNKNOWN, "calibration_unavailable", str(exc))
    except Exception as exc:
        if is_task_cancel(exc):
            raise
        return _result(False, "street", UNKNOWN, "handoff_error",
                       f"{type(exc).__name__}: {exc}")


def leave_after_row(task, target: str, context: QueueHandoff | None = None) -> NavigationResult:
    """Run the one bounded leave attempt for a completed queue row."""
    if target in ("AutoCoffeeTask", "AutoCoffeeIdleTask"):
        return _leave_coffee(task, context)
    if target == "AutoCardGameTask":
        return _leave_cardgame(task, context)
    if target == "AutoHotelTask":
        return _leave_hotel(task)
    if target == "AutoBountyTask":
        return _leave_bounty(task)
    if target == "AutoStreetHuntTask":
        return _leave_street(task)
    if target == "AutoTrainingTask":
        from src.daily_navigation import return_home

        return return_home(task=task)
    from src.daily_navigation import return_home

    return return_home(task=task)


__all__ = [
    "leave_after_row",
    "_card_loss_exit",
    "_coffee_reward_image",
    "_leave_bounty",
    "_leave_cardgame",
    "_leave_coffee",
    "_leave_hotel",
    "_leave_street",
]
