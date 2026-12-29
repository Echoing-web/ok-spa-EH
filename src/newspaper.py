"""Manual daily newspaper publishing runner (Simplified Chinese 16:9 UI)."""
from __future__ import annotations

from src import keybindings
from src.daily_rewards import RewardsError
from src.daily_rewards_reader import HEIGHT, WIDTH, RewardsReader, gray
from src.manual_flow import ManualFlowRunner
from src.newspaper_rules import (
    BOARD_STATES, CANDIDATE_CARD, CLOSE_X, DRAG_DURATION, DRAG_SETTLE,
    MENU_NEXT_PAGE, MODAL_STATES, OVERLAY_DISMISS, STRATEGY_AUTO,
    NewspaperReading, classify_rows, normalize_strategy, normalize_text,
    parse_candidates, plan_drag, slot_sequence,
)

NEWSPAPER_TASK_NAME = "AutoNewspaperTask"
NEWSPAPER_CLAIM_KIND = "newspaper_publish"
PUBLISH_EVIDENCE = (
    "每日发报交付印版/完成工作：已看到「已发行」、成功发行提示或奖励浮层"
)


class NewspaperReader(RewardsReader):
    """Read the 发报 page and its Esc-menu entry from one normalized frame."""

    OCR_THRESHOLD = 0.80

    def full_rows(self, image):
        return self.words(image, 0, 0, WIDTH, HEIGHT, self.OCR_THRESHOLD, 1.0)

    def read(self, image):
        rows = self.full_rows(image)
        reading = classify_rows(rows)
        if reading.state == "ready":
            return NewspaperReading(
                reading.state, reading.point, reading.confirm_point,
                reading.cancel_point, reading.texts, parse_candidates(rows))
        if reading.state == "unknown":
            if self.scene(image) == "got":
                return NewspaperReading("reward_overlay", texts=reading.texts)
            g = gray(image)
            if self.world(g):
                return NewspaperReading("world", texts=reading.texts)
            if self.is_menu(g):
                return NewspaperReading("menu_page1", texts=reading.texts)
        return reading


class NewspaperRunner(ManualFlowRunner):
    """Navigate to 发报, drag four news cards, publish and return home."""

    NAVIGATION_TIMEOUT = 25.0
    TRANSITION_TIMEOUT = 7.0
    PUBLISH_TIMEOUT = 10.0

    def __init__(self, session, reader=None, ledger=None, strategy=STRATEGY_AUTO,
                 clock=None, navigation_timeout=NAVIGATION_TIMEOUT,
                 transition_timeout=TRANSITION_TIMEOUT,
                 publish_timeout=PUBLISH_TIMEOUT, poll=0.25):
        super().__init__(
            session,
            reader=reader if reader is not None else NewspaperReader(
                task=getattr(session, "task", None)),
            ledger=ledger, clock=clock, stability_timeout=transition_timeout, poll=poll,
        )
        self.strategy = normalize_strategy(strategy)
        self.navigation_timeout = float(navigation_timeout)
        self.transition_timeout = float(transition_timeout)
        self.publish_timeout = float(publish_timeout)
        self.closed = False
        self.layout_plans = []

    # ------------------------------------------------------------ reading
    def _read(self, image=None):
        return self.reader.read(self._capture() if image is None else image)

    def _wait_stable(self, states, timeout, reason, code="board_unknown"):
        deadline = self._clock() + timeout
        previous = None
        while self._clock() < deadline:
            self._check()
            reading = self._read()
            if reading.state in states:
                if reading.state == previous:
                    return reading
                previous = reading.state
            else:
                previous = None
            self._wait(self.poll)
        raise RewardsError(reason, code=code)

    def _wait_transition(self, states, timeout, reason, code="navigation"):
        deadline = self._clock() + timeout
        last = None
        while self._clock() < deadline:
            self._check()
            reading = self._read()
            last = reading
            if reading.state in states:
                return reading
            self._wait(self.poll)
        if last is not None:
            self._note(f"发报 · 等待页面状态超时，最后状态：{last.state}")
        raise RewardsError(reason, code=code)

    def _dismiss_overlay(self):
        self._click(*OVERLAY_DISMISS)
        self._wait(0.45)

    # --------------------------------------------------------- navigation
    def _goto_newspaper(self):
        deadline = self._clock() + self.navigation_timeout
        escapes = 0
        page_clicks = 0
        entry_clicks = 0
        while self._clock() < deadline:
            self._check()
            reading = self._read()
            state = reading.state
            if state in BOARD_STATES or state in MODAL_STATES:
                return reading
            if state == "reward_overlay":
                self._dismiss_overlay()
                continue
            if state == "world":
                if escapes >= 6:
                    break
                self._press_key(keybindings.key_for("back"))
                escapes += 1
                self._wait(0.55)
                continue
            if state == "menu_entry":
                if entry_clicks >= 1:
                    self._wait(self.poll)
                    continue
                if reading.point is None:
                    raise RewardsError(
                        "无法唯一确认菜单中的「发报」入口；未点击。", code="menu_entry")
                self._click(*reading.point)
                entry_clicks += 1
                self._wait(0.8)
                continue
            if state == "menu_page1":
                if page_clicks >= 1:
                    self._wait(self.poll)
                    continue
                self._click(*MENU_NEXT_PAGE)
                page_clicks += 1
                self._wait(0.7)
                continue
            if state == "unknown":
                if entry_clicks or page_clicks:
                    self._wait(self.poll)
                    continue
                if escapes >= 3:
                    break
                self._press_key(keybindings.key_for("back"))
                escapes += 1
                self._wait(0.55)
                continue
            self._wait(self.poll)
        raise RewardsError(
            "未能到达「发报」界面；未发送拖放或发布输入。", code="navigation")

    # -------------------------------------------------------------- board
    def _prepare_board(self):
        reading = self._wait_stable(
            ("ready", "no_messages", "publish_ready", "published",
             "leave_modal", "publish_confirm"),
            self.transition_timeout,
            "未能确认发报版面内容（待选讯息/暂无讯息/交付印版）；未拖放。",
        )
        if reading.state in MODAL_STATES:
            raise RewardsError(
                "发报页出现未预期确认弹窗；停止，未拖放或发布。", code="unexpected_state")
        return reading

    def _observe_drag_result(self, timeout):
        return self._wait_stable(
            ("ready", "no_messages", "publish_ready", "complete_work",
             "published", "reward_overlay"),
            timeout,
            "拖放后未能确认发报版面状态；停止后续拖放。",
        )

    def _layout_source(self):
        sources = []
        for plan in self.layout_plans:
            if plan.source not in sources:
                sources.append(plan.source)
        return "+".join(sources) if sources else "none"

    def _layout_reasons(self):
        reasons = []
        for plan in self.layout_plans:
            if plan.reason not in reasons:
                reasons.append(plan.reason)
        return "；".join(reasons)

    def _layout_detail(self):
        return {
            "layout_source": self._layout_source(),
            "layout_reasons": self._layout_reasons(),
            "layout_steps": [
                {
                    "origin": list(plan.origin) if plan.origin else None,
                    "slot": list(plan.slot) if plan.slot else None,
                    "source": plan.source,
                    "selected_text": plan.selected_text,
                    "selected_score": plan.selected_score,
                }
                for plan in self.layout_plans
            ],
        }

    @staticmethod
    def _candidate_texts(reading):
        return tuple(normalize_text(card.text) for card in reading.candidates)

    @classmethod
    def _drag_unconfirmed(cls, before, after):
        """The whole candidate list is unchanged, so the drag did not take effect."""
        if after.state != "ready":
            return False
        before_texts = cls._candidate_texts(before)
        return bool(before_texts) and before_texts == cls._candidate_texts(after)

    def _fill_slots(self, strategy):
        for index, slot in enumerate(slot_sequence(strategy)):
            self._check()
            reading = self._read()
            if reading.state not in ("ready", "page", "page_unknown"):
                return reading
            if reading.state in ("page", "page_unknown"):
                reading = self._wait_stable(
                    ("ready", "no_messages", "publish_ready", "published"),
                    2.5,
                    f"拖放第 {index + 1} 栏前版面状态无法确认；停止。",
                )
                if reading.state != "ready":
                    return reading
            plan = plan_drag(
                strategy, candidates=reading.candidates, slot=slot,
                slot_index=index, fallback_origin=CANDIDATE_CARD)
            self.layout_plans.append(plan)
            self._note(f"发报 · {plan.reason}")
            if plan.action != "drag" or plan.origin is None:
                raise RewardsError(
                    plan.reason, code="layout_uncalibrated")
            self._note(
                f"发报 · 将候选「{plan.selected_text or '顶部候选卡'}」"
                f"拖入第 {index + 1} 栏（策略 {strategy}，依据 {plan.source}）。")
            self._drag(*plan.origin, *slot,
                       duration=DRAG_DURATION, settle_time=DRAG_SETTLE)
            self._wait(0.15)
            after = self._observe_drag_result(2.5)
            if self._drag_unconfirmed(reading, after):
                self._note("发报 · 拖放后候选区未变化，判定本次拖拽未生效，重试一次。")
                self._check()
                self._drag(*plan.origin, *slot,
                           duration=DRAG_DURATION, settle_time=DRAG_SETTLE)
                self._wait(0.15)
                after = self._observe_drag_result(2.5)
                if self._drag_unconfirmed(reading, after):
                    raise RewardsError(
                        "拖放后候选区未变化，判定拖拽未生效；停止后续拖放，未发行。",
                        code="drag_refused")
            reading = after
            if reading.state in ("no_messages", "publish_ready",
                                 "complete_work", "published"):
                return reading
        return self._wait_stable(
            ("publish_ready", "published", "no_messages", "ready",
             "complete_work", "reward_overlay"),
            4.0,
            "完成拖放后未能确认发报版面状态；未点击交付。",
        )

    def _claim_publish(self, reading):
        self._check()
        if reading.state != "publish_ready" or reading.point is None:
            raise RewardsError(
                "未能唯一确认「交付印版」按钮；未点击。", code="publish_button")
        point = reading.point[0], reading.point[1]
        self._start_claim(
            kind=NEWSPAPER_CLAIM_KIND, task_name=NEWSPAPER_TASK_NAME,
            label="交付印版", point=point,
            detail={
                "strategy": self.strategy, "flow": "交付印版",
                **self._layout_detail(),
            },
            expected={"evidence": PUBLISH_EVIDENCE},
        )

    def _publish_flow(self):
        self._check()
        reading = self._read()
        if reading.state == "complete_work":
            raise RewardsError(
                "出现「完成工作」但本任务尚未点击交付印版；停止，未点击。",
                code="unexpected_state")
        self._claim_publish(reading)

        deadline = self._clock() + self.publish_timeout
        confirm_clicks = 0
        complete_clicks = 0
        last_state = ""
        while self._clock() < deadline:
            self._check()
            reading = self._read()
            last_state = reading.state
            if reading.state == "publish_confirm":
                if confirm_clicks == 0 and reading.confirm_point is not None:
                    self._click(*reading.confirm_point)
                    confirm_clicks += 1
                    self._wait(0.8)
                    continue
                self._wait(self.poll)
                continue
            if reading.state == "complete_work":
                if complete_clicks == 0 and reading.point is not None:
                    self._click(*reading.point)
                    complete_clicks += 1
                    self._wait(0.9)
                    continue
                self._wait(self.poll)
                continue
            if reading.state in ("reward_overlay", "published"):
                self._verified("newspaper receipt: " + reading.state)
                if reading.state == "reward_overlay":
                    self._dismiss_overlay()
                self._note("发报 · 已确认发行/奖励回执。")
                return
            if reading.state == "world":
                break
            if reading.state in ("leave_modal",):
                break
            self._wait(self.poll)
        self._uncertain(
            f"newspaper publish was not confirmed (last state: {last_state or 'unknown'})")
        raise RewardsError(
            "点击交付印版后未确认发行或奖励回执；待核记录保留，请人工核对，未重试。",
            code="newspaper_unconfirmed")

    # ------------------------------------------------------------ cleanup
    def _leave_to_world(self):
        close_clicks = 0
        confirm_clicks = 0
        cancel_clicks = 0
        back_presses = 0
        unknown_escapes = 0
        for _ in range(16):
            self._check()
            reading = self._read()
            state = reading.state
            if state == "world":
                self.closed = True
                return True
            if state == "reward_overlay":
                self._click(*OVERLAY_DISMISS)
                self._wait(0.45)
                continue
            if state == "leave_modal":
                if confirm_clicks < 1 and reading.confirm_point is not None:
                    self._click(*reading.confirm_point)
                    confirm_clicks += 1
                    self._wait(0.6)
                    continue
                return False
            if state == "publish_confirm":
                if cancel_clicks < 1 and reading.cancel_point is not None:
                    self._click(*reading.cancel_point)
                    cancel_clicks += 1
                    self._wait(0.5)
                    continue
                return False
            if state in BOARD_STATES:
                if close_clicks == 0:
                    self._click(*CLOSE_X)
                    close_clicks = 1
                    self._wait(0.7)
                    continue
                if close_clicks == 1:
                    close_clicks = 2
                    self._wait(0.4)
                    continue
                return False
            if state in ("menu_page1", "menu_entry"):
                if back_presses < 3:
                    self._press_key(keybindings.key_for("back"))
                    back_presses += 1
                    self._wait(0.55)
                    continue
                return False
            if state == "unknown":
                if unknown_escapes < 2:
                    self._press_key(keybindings.key_for("back"))
                    unknown_escapes += 1
                    self._wait(0.5)
                    continue
                return False
            return False
        return False

    def _run_flow(self, result):
        self._raise_if_blocked(NEWSPAPER_CLAIM_KIND)
        board = self._goto_newspaper()
        if board.state in BOARD_STATES:
            board = self._prepare_board()
        if board.state == "published":
            result["outcome"] = "already_published"
            result["published"] = True
            result["reason"] = "今日报纸已发行，无需重复发报。"
            return
        if board.state == "no_messages":
            raise RewardsError(
                "待选区显示「暂无讯息」，版面无法填满；未拖放、未发行。",
                code="incomplete")
        if board.state in ("publish_ready", "ready"):
            after = board if board.state == "publish_ready" else self._fill_slots(self.strategy)
            if after.state == "published":
                result["outcome"] = "already_published"
                result["published"] = True
                result["reason"] = "今日报纸已发行，无需重复发报。"
                return
            if after.state == "complete_work":
                raise RewardsError(
                    "出现「完成工作」但本任务尚未点击交付印版；停止，未点击。",
                    code="unexpected_state")
            if after.state == "reward_overlay":
                result["outcome"] = "published"
                result["published"] = True
                result["reason"] = "检测到发报完成奖励浮层。"
                self._dismiss_overlay()
                return
            if after.state not in ("publish_ready",):
                raise RewardsError(
                    "版面拖放后仍未出现「交付印版」（待选区暂无讯息或版面未完成）；未发行，未点击交付。",
                    code="incomplete")
            self._publish_flow()
            result["outcome"] = "published"
            result["published"] = True
            result["reason"] = "每日发报已完成并确认发行回执。"
            return
        raise RewardsError(
            f"未能确认发报版面状态（{board.state}）；未拖放或发布。",
            code="board_unknown")

    def run(self):
        self.layout_plans = []
        result = {
            "outcome": "failed",
            "reason": "",
            "published": False,
            "returned_home": False,
            "strategy": self.strategy,
            "layout_source": "none",
            "notes": self.report.notes,
        }
        error = None
        try:
            if self.strategy is None:
                raise RewardsError(
                    "Unknown newspaper strategy; no input was sent.", code="config")
            self._run_flow(result)
        except Exception as exc:
            error = exc
            code = getattr(exc, "code", "")
            if code == "stopped":
                result["outcome"] = "stopped"
            elif code == "incomplete":
                result["outcome"] = "incomplete"
            elif code == "newspaper_unconfirmed":
                result["outcome"] = "unconfirmed"
            elif code in ("pending_review", "pending_store", "capture",
                          "input_guard", "foreground", "config", "navigation",
                          "menu_entry", "publish_button", "unexpected_state",
                          "layout_uncalibrated", "drag_refused"):
                result["outcome"] = "blocked"
            else:
                result["outcome"] = "failed"
            result["reason"] = str(exc)
            if code == "newspaper_unconfirmed":
                self._uncertain("run ended before a publish receipt was verified")
        finally:
            try:
                result["returned_home"] = self._leave_to_world()
            except Exception as exc:
                if error is None:
                    result["outcome"] = "failed"
                    result["reason"] = f"发报清场异常：{type(exc).__name__}: {exc}"
                result["returned_home"] = False
            if not result["returned_home"]:
                self._note("发报 · 未能确认返回大世界/主菜单。")
        result["layout_source"] = self._layout_source()
        result["layout_reasons"] = self._layout_reasons()
        result["layout_steps"] = self._layout_detail()["layout_steps"]
        result["notes"] = list(self.report.notes)
        return result
