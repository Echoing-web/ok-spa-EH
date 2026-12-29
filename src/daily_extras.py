"""Optional activity, monthly card, menu-reward and mailbox modules for Daily Automation.

The former merged activity step is split into independent 开幕签到 and
十四日推演 sections.  Both open the 城中大事 page (F1 from the world or the
single 城中大事 entry in the Esc menu) and switch between the two views only
through their calibrated menu templates.  Each claims only explicit 待领取
labels and confirms a receipt or a stable state change.

声望 (履迹) and 成就 (总览) are reached from the Esc menu first/second page.
Their readers require the calibrated page title, explicit button text, a
unique target and a ready/grey button tone; any conflicting wording stops
without input.  The small monthly-card popup is handled only when it is
currently visible: one ledgered claim click, then a receipt/flipped-card check
and dismissal; absent popups do nothing.

All claim clicks are written to the durable pending-charge ledger before they
are sent (see ``src.daily_rewards``).  Sign-in and forecast share the original
``daily_activity`` group so an unresolved older activity claim still blocks
both; other sections have separate blocking groups.
"""

from src import keybindings
from src.daily_extras_reader import (
    ActivitySnapshot, DailyExtrasReader, ExplorationSnapshot, same_activity_cell,
)
from src.daily_rewards import (
    STOPPED_MESSAGE, DailyRewardsRunner, RewardsError, _is_stopped_error,
)
from src.daily_rewards_reader import gray
from src.pending_charges import PendingChargeError


def _same_done_cell(first, second):
    return all(same_activity_cell(a, b) for a in first for b in second)


def _same_cells(first, second, match=same_activity_cell):
    """Require a unique match both ways, allowing the existing 24px OCR jitter."""
    if len(first) != len(second):
        return False
    for source, targets in ((first, second), (second, first)):
        for point in source:
            if sum(match(point, other) for other in targets) != 1:
                return False
    return True


def _stable_extra(current, previous):
    if current != previous:
        # Exploration snapshots' OCR label text may jitter harmlessly; compare
        # the classified state and target cells instead.
        if not (isinstance(current, ExplorationSnapshot)
                and isinstance(previous, ExplorationSnapshot)):
            return False
        if current.kind != previous.kind:
            return False
        if not (_same_cells(current.ready_points, previous.ready_points)
                and _same_cells(current.done_points, previous.done_points)):
            return False
    return not isinstance(current, ActivitySnapshot) or (
        _same_cells(current.ready_points, previous.ready_points)
        and _same_cells(current.done_cells, previous.done_cells, _same_done_cell)
    )


def _activity_updated(before, after, receipt):
    """A smaller count alone cannot identify which card disappeared."""
    point = before.ready_points[0]
    if (len(after.ready_points) >= len(before.ready_points)
            or any(same_activity_cell(point, other) for other in after.ready_points)):
        return False
    others_match = _same_cells(before.ready_points[1:], after.ready_points)
    expected = before.done_cells + ((point,),)
    target_claimed = _same_cells(expected, after.done_cells, _same_done_cell)
    if receipt:
        # A receipt can cover several cards, and the remaining row may reflow.
        return not after.ready_points or others_match or target_claimed
    return others_match and target_claimed


class DailyExtrasRunner(DailyRewardsRunner):
    """Claim explicit free rewards from optional daily pages."""

    SECTIONS = (
        "signin", "forecast", "reputation", "achievement", "exploration",
        "monthly", "mail",
    )
    SECTION_LABELS = {
        "signin": "开幕签到", "forecast": "十四日推演",
        "reputation": "声望", "achievement": "成就", "exploration": "城区探索",
        "monthly": "小月卡", "mail": "邮件",
    }
    CLAIM_KINDS = {
        "signin": "daily_activity",
        "forecast": "daily_activity",
        "reputation": "daily_reputation",
        "achievement": "daily_achievement",
        "exploration": "daily_exploration",
        "monthly": "daily_monthly",
        "mail": "daily_mail",
    }
    CLAIM_EVIDENCE = {
        "signin": "开幕签到领取：已获得浮层，或连续两帧确认目标格从待领取变为已领取",
        "forecast": "十四日推演领取：已获得浮层，或连续两帧确认目标卡从待领取变为已领取或已签到",
        "reputation": "声望奖励领取：已获得浮层，或连续两帧确认同一等级从可领取变为已领取",
        "achievement": "成就奖励领取：已获得浮层，或连续两帧确认全部领取按钮变灰/消失",
        "exploration": "城区探索宝箱领取：已获得浮层，或连续两帧确认目标宝箱的可领取提示消失/变为已领取",
        "monthly": "小月卡每日奖励：已获得浮层，或连续两帧确认卡面翻为点击空白区域关闭",
        "mail": "邮件一键领取：已获得浮层，或领取按钮连续两帧保持不可领取",
    }
    ENTRY_NAMES = {
        "signin": "activity", "forecast": "activity",
        "reputation": "reputation", "achievement": "achievement",
        "exploration": "exploration",
        "monthly": "monthly", "mail": "mail",
    }
    PAGE_NAMES = {
        "signin": "开幕签到", "forecast": "十四日推演",
        "reputation": "履迹声望", "achievement": "成就",
        "exploration": "城区探索",
        "monthly": "小月卡", "mail": "邮件",
    }

    def __init__(self, session, reader=None, stability_timeout=15.0, poll=.35,
                 sections=None, report_unselected=True, clock=None,
                 navigation_timeout=60.0, unknown_grace=8.0, ledger=None):
        if reader is None:
            reader = DailyExtrasReader(task=getattr(session, "task", None))
        super().__init__(
            session, reader=reader, stability_timeout=stability_timeout, poll=poll,
            sections=sections, report_unselected=report_unselected, clock=clock,
            ledger=ledger,
        )
        self.navigation_timeout = float(navigation_timeout)
        self.unknown_grace = float(unknown_grace)
        # A missing menu label is retried briefly because OCR can miss text on
        # one loading frame, but ambiguity must still stop without input.
        self.menu_confirm_seconds = min(1.5, max(self.timeout, 0.05))

    # ---- navigation -------------------------------------------------
    def _confirmed_extra(self, read, reason):
        """Wait for a known page state to repeat; unknown is not a state."""
        deadline = self._clock() + self.timeout
        previous = None
        while self._clock() < deadline:
            self._check()
            value = read(self._capture())
            if value is not None and value.kind != "unknown":
                if _stable_extra(value, previous):
                    return value
                previous = value
            else:
                previous = None
            self._wait(self.poll)
        raise RewardsError(reason, code="extras_unknown")

    def _open_menu_page(self, kind):
        """Open 履迹, 成就 or 城区探索 from the Esc menu's first/second page."""
        detect = {
            "reputation": self.reader.reputation,
            "achievement": self.reader.achievement,
            "exploration": self.reader.exploration_page,
        }[kind]
        deadline = self._clock() + self.navigation_timeout
        entry_clicked = False
        back_sent = False
        clicked_actions = set()
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            value = detect(image)
            if value is not None:
                return
            if self._dismiss_blocking_dialog(image) is not None:
                continue
            if self.reader.scene(image) == "got":
                self._dismiss_got()
                continue
            state = self.reader.menu_state(image)
            if state is None:
                if self._is_world(image):
                    if not back_sent:
                        self._press(keybindings.key_for("back"))
                        back_sent = True
                        self._wait(.6)
                        continue
                    self._wait(self.poll)
                    continue
                if entry_clicked:
                    # Loading pages are not a reason to press Esc on top of
                    # the page that was just requested.
                    self._wait(self.poll)
                    continue
                if not back_sent:
                    self._press(keybindings.key_for("back"))
                    back_sent = True
                    self._wait(.55)
                    continue
                self._wait(self.poll)
                continue
            back_sent = False
            if entry_clicked:
                self._wait(self.poll)
                continue
            if kind == "reputation":
                if state == "second":
                    action = "menu_back"
                    point = self.reader.menu_back_point(image)
                elif state == "first":
                    action = "rep_entry"
                    point = self.reader.menu_reputation_point(image)
                else:
                    point = None
                    action = ""
            elif kind == "exploration":
                if state == "first":
                    action = "menu_next"
                    point = self.reader.menu_next_point(image)
                elif state == "second":
                    action = "exploration_entry"
                    point = self.reader.menu_exploration_point(image)
                else:
                    point = None
                    action = ""
            else:
                if state == "first":
                    action = "menu_next"
                    point = self.reader.menu_next_point(image)
                elif state == "second":
                    action = "achievement_entry"
                    point = self.reader.menu_achievement_point(image)
                else:
                    point = None
                    action = ""
            key = (state, action)
            if point is None:
                if key in clicked_actions:
                    self._wait(self.poll)
                    continue
                raise RewardsError(
                    f"The game menu is open but the {self.ENTRY_NAMES[kind]} entry "
                    "was not unambiguous; stopped without input.",
                    code="extras_menu",
                )
            if key in clicked_actions:
                self._wait(self.poll)
                continue
            self._click(*point)
            clicked_actions.add(key)
            if action in ("rep_entry", "achievement_entry", "exploration_entry"):
                entry_clicked = True
            self._wait(.6)
        raise RewardsError(
            f"Could not open the {self.PAGE_NAMES[kind]} page; stopped without claiming.",
            code=f"{kind}_page",
        )

    def _open_extra(self, kind):
        """Reach a recognized page without toggling it closed during slow loads.

        A navigation click is sent at most once.  If the old menu or an
        unrecognizable loading frame remains afterwards, the runner keeps
        observing until the navigation deadline and never presses Esc or
        repeats the entry click.  A real failure therefore leaves the failed
        page on screen for the automatic diagnostic screenshot.

        ``signin``/``forecast`` enter from the world with the activity key or
        the menu's 城中大事 entry and switch views through their calibrated
        side entries.  ``mail`` keeps its Esc-menu envelope shortcut.
        """
        if kind in ("reputation", "achievement", "exploration"):
            return self._open_menu_page(kind)
        nav_kind = "activity" if kind in ("signin", "forecast") else kind
        detect = {
            "signin": self.reader.signin,
            "forecast": self.reader.forecast,
            "mail": self.reader.mail,
        }[kind]
        deadline = self._clock() + self.navigation_timeout
        clicked = None
        back_sent = False
        switched = False
        unknown_escape_done = False
        unknown_since = None
        missing_menu_since = None
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if detect(image) is not None:
                return
            if kind in ("signin", "forecast") and not switched:
                if kind == "signin" and self.reader.forecast(image) is not None:
                    point = self.reader.signin_switch_point(image)
                    if point is not None:
                        self._click(*point)
                        switched = True
                        self._wait(.6)
                        continue
                elif kind == "forecast" and self.reader.signin(image) is not None:
                    point = self.reader.forecast_switch_point(image)
                    if point is not None:
                        self._click(*point)
                        switched = True
                        self._wait(.6)
                        continue
            if self._dismiss_blocking_dialog(image) is not None:
                unknown_since = None
                missing_menu_since = None
                continue
            now = self._clock()
            if self.reader.scene(image) == "got":
                self._dismiss_got()
                unknown_since = None
                missing_menu_since = None
                continue
            if self.reader.is_menu(gray(image)):
                unknown_since = None
                if clicked is not None:
                    # The navigation click may still be opening the page.
                    self._wait(self.poll)
                    continue
                point = self.reader.menu_entry(image, nav_kind)
                if point is None:
                    if missing_menu_since is None:
                        missing_menu_since = now
                    if self._clock() - missing_menu_since < self.menu_confirm_seconds:
                        self._wait(self.poll)
                        continue
                    raise RewardsError(
                        f"The game menu is open but the {self.ENTRY_NAMES.get(kind, kind)} "
                        "entry was not unambiguous; stopped without input.",
                        code="extras_menu",
                    )
                missing_menu_since = None
                self._click(*point)
                clicked = "entry"
                self._wait(.6)
                continue
            missing_menu_since = None
            if clicked is None and not back_sent and self._is_world(image):
                unknown_since = None
                if nav_kind == "activity":
                    # The world HUD can remain visible under a slow-loading hub,
                    # so mark the hotkey as spent before waiting for the page.
                    self._press(keybindings.key_for("activity"))
                    clicked = "hotkey"
                    self._wait(.6)
                else:
                    self._press(keybindings.key_for("back"))
                    back_sent = True
                    self._wait(.55)
                continue
            if clicked is not None or back_sent or switched:
                # In-flight navigation: loading frames are not a reason to
                # cancel the page we just asked the game to open.
                self._wait(self.poll)
                continue
            # A genuinely unrelated panel gets one blind Esc after a grace
            # period.  It is never retried in a loop.
            if unknown_since is None:
                unknown_since = now
            if self._clock() - unknown_since < self.unknown_grace:
                self._wait(self.poll)
                continue
            if unknown_escape_done:
                break
            self._press(keybindings.key_for("back"))
            unknown_escape_done = True
            unknown_since = self._clock()
            self._wait(.55)
        raise RewardsError(
            f"Could not open the {self.PAGE_NAMES.get(kind, kind)} page; "
            "stopped without claiming.",
            code=f"{kind}_page",
        )

    # ---- 开幕签到 ---------------------------------------------------
    def _signin(self):
        self._check_pending("signin")
        self._note("Daily extras · 开幕签到 (opening sign-in)")
        self._open_extra("signin")
        before = self._confirmed_extra(
            self.reader.signin,
            "开幕签到 was not confirmed twice; stopped without claiming.",
        )
        if before.kind == "ready":
            point = before.ready_points[0]
            self._check()
            self._claim("signin", "开幕签到待领取", *point)
            record_id = (self._active_claim or {}).get("record_id", "")
            outcome = self._finish_signin(before, record_id)
        else:
            outcome = "already_done" if before.kind == "done" else "waiting"
        self.report.sections["signin"] = outcome
        self._ensure_home()

    def _finish_signin(self, before, record_id):
        deadline = self._clock() + max(self.timeout, 10.0)
        previous = None
        receipt = False
        expected = tuple("已领取" if state == "待领取" else state
                         for state in before.states)
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                if not receipt:
                    self._verified("receipt_overlay", "已获得 shown after claiming 开幕签到 reward")
                    self._note("开幕签到 · 待领取 → receipt")
                    receipt = True
                    self._dismiss_got()
                previous = None
            elif receipt and self._is_world(image):
                return "claimed"
            else:
                after = self.reader.signin(image)
                if (after is not None and after.kind in ("ready", "done", "waiting")
                        and _stable_extra(after, previous)
                        and (after.states == expected
                             or (receipt and after.kind != "ready"))):
                    self._check()
                    if not receipt:
                        self._verified("signin_state_changed",
                                       "the sign-in day changed from 待领取 to 已领取")
                        self._note("开幕签到 · 待领取 → claimed")
                    return "claimed"
                previous = after
            self._wait(self.poll)
        if receipt:
            raise RewardsError(
                "开幕签到已确认本次领取，但未确认刷新后的页面，未继续点击。",
                code="signin_refresh",
            )
        raise RewardsError(
            f"开幕签到领取结果未确认：待核记录 {record_id} 保持待核；未重试、未再次点击，"
            "请先人工核对。",
            code="signin_unconfirmed",
        )

    # ---- 十四日推演 -------------------------------------------------
    def _forecast(self):
        """Claim every explicit 待领取 button on the forecast view, one at a time."""
        self._check_pending("forecast")
        self._note("Daily extras · 十四日推演 (fourteen-day forecast)")
        self._open_extra("forecast")
        before = self._confirmed_extra(
            self.reader.forecast,
            "十四日推演 was not confirmed twice; stopped without claiming.",
        )
        claimed = 0
        while before is not None and before.kind == "ready":
            point = before.ready_points[0]
            self._note(f"十四日推演 · 待领取 #{claimed + 1} ({point[0]}, {point[1]})")
            self._claim("forecast", "十四日推演待领取", *point)
            record_id = (self._active_claim or {}).get("record_id", "")
            before = self._finish_forecast(before, record_id)
            claimed += 1
        outcome = "claimed" if claimed else (
            "already_done" if before.kind == "done" else "waiting")
        self.report.sections["forecast"] = outcome
        self._ensure_home()

    def _finish_forecast(self, before, record_id):
        """Settle this claim separately from permission to click the next card."""
        deadline = self._clock() + max(self.timeout, 10.0)
        previous = None
        receipt = False
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                if not receipt:
                    self._check()
                    self._verified("receipt_overlay", "已获得 shown after claiming 十四日推演 reward")
                    self._note("十四日推演 · 待领取 → receipt")
                    receipt = True
                    self._dismiss_got()
                previous = None
            elif receipt and self._is_world(image):
                return None
            else:
                after = self.reader.forecast(image)
                if (after is not None and after.kind in ("ready", "done", "waiting")
                        and _stable_extra(after, previous)
                        and _activity_updated(before, previous, receipt)
                        and _activity_updated(before, after, receipt)):
                    self._check()
                    if not receipt:
                        self._verified("forecast_state_changed", "the targeted card changed to claimed")
                        self._note("十四日推演 · 待领取 → claimed")
                    return after
                previous = after
            self._wait(self.poll)
        if receipt:
            raise RewardsError(
                "十四日推演已确认本次领取，但未确认刷新后的页面，未继续点击。",
                code="forecast_refresh",
            )
        raise RewardsError(
            f"十四日推演领取结果未确认：待核记录 {record_id} 保持待核；未重试、未再次点击，"
            "请先人工核对。",
            code="forecast_unconfirmed",
        )

    # ---- 小月卡 -----------------------------------------------------
    def _monthly(self):
        """Handle a currently visible monthly-card popup without navigation."""
        self._note("Daily extras · 小月卡 (only a visible popup is handled)")
        deadline = self._clock() + self.timeout
        previous = None
        absent_frames = 0
        saw_popup = False
        while self._clock() < deadline:
            self._check()
            value = self.reader.monthly(self._capture())
            if value is None:
                absent_frames += 1
                previous = None
                if not saw_popup and absent_frames >= 2:
                    self.report.sections["monthly"] = "not_present"
                    return
            else:
                saw_popup = True
                absent_frames = 0
                if value.kind != "unknown":
                    if _stable_extra(value, previous):
                        break
                    previous = value
                else:
                    previous = None
            self._wait(self.poll)
        else:
            raise RewardsError(
                "A monthly-card popup was seen but its days or button text was not confirmed twice; "
                "stopped without input.",
                code="monthly_unknown",
            )
        before = value
        if before.kind == "close":
            self._click(*before.point)
            self._wait(.45)
            if self._monthly_gone():
                self.report.sections["monthly"] = "already_claimed"
                self._note("小月卡 · 已处于点击空白区域关闭状态；已关闭，未领取。")
            else:
                raise RewardsError(
                    "小月卡弹窗已点击空白处，但未确认关闭。", code="monthly_close")
            return
        self._check_pending("monthly")
        self._note(f"小月卡 · 剩余 {before.days} 天 · {before.label}")
        self._claim("monthly", "小月卡每日奖励", *before.point)
        record_id = (self._active_claim or {}).get("record_id", "")
        outcome = self._finish_monthly(before, record_id)
        self.report.sections["monthly"] = outcome
        self._ensure_home()

    def _monthly_gone(self):
        deadline = self._clock() + min(max(self.timeout, 2.0), 8.0)
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                self._dismiss_got()
                continue
            if self.reader.monthly(image) is None:
                return True
            self._wait(self.poll)
        return False

    def _finish_monthly(self, before, record_id):
        deadline = self._clock() + max(self.timeout, 10.0)
        verified = False
        close_clicked = False
        previous = None
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                if not verified:
                    self._verified("receipt_overlay", "已获得 shown after claiming 小月卡 reward")
                    self._note("小月卡 · 点击领取 → receipt")
                    verified = True
                self._dismiss_got()
                previous = None
                self._wait(.3)
                continue
            snap = self.reader.monthly(image)
            if snap is not None and snap.kind == "close":
                if _stable_extra(snap, previous) or verified:
                    if not verified:
                        self._check()
                        self._verified("monthly_state_changed",
                                       "the monthly card flipped to 点击空白区域关闭")
                        self._note("小月卡 · 点击领取 → 已翻面")
                        verified = True
                    if not close_clicked:
                        self._click(*snap.point)
                        close_clicked = True
                        self._wait(.45)
                    previous = snap
                else:
                    previous = snap
            elif snap is None:
                if verified:
                    return "claimed"
                previous = None
            else:
                previous = None
            self._wait(self.poll)
        if verified:
            raise RewardsError(
                "小月卡奖励已确认领取，但未确认弹窗关闭；待核记录已核销，请手动关闭页面。",
                code="monthly_close",
            )
        raise RewardsError(
            f"小月卡领取结果未确认：待核记录 {record_id} 保持待核；未重试、未再次点击，"
            "请先人工核对。",
            code="monthly_unconfirmed",
        )

    # ---- 声望（履迹） ----------------------------------------------
    def _reputation(self):
        self._check_pending("reputation")
        self._note("Daily extras · 声望奖励 (履迹)")
        self._open_extra("reputation")
        before = self._confirmed_extra(
            self.reader.reputation,
            "声望页面状态未连续确认；未领取。",
        )
        claimed = 0
        partial = False
        while before is not None:
            if before.kind == "ready":
                if not before.claim_point:
                    raise RewardsError("声望领取按钮位置未确认；未点击。", code="reputation_target")
                if claimed >= 10:
                    partial = True
                    break
                self._note(f"声望 · {before.selected} 级领取")
                self._claim("reputation", f"reputation level {before.selected}",
                            *before.claim_point)
                record_id = (self._active_claim or {}).get("record_id", "")
                before = self._finish_reputation_claim(before, record_id)
                claimed += 1
                continue
            if before.kind in ("done", "locked"):
                if before.lower_point and before.lower:
                    self._click(*before.lower_point)
                    before = self._wait_reputation_level(before.lower)
                    continue
                break
            raise RewardsError("声望页面状态无法确认；未继续点击。", code="reputation_unknown")
        outcome = ("claimed" if claimed and not partial else
                   "partial" if partial else "nothing_ready")
        self.report.sections["reputation"] = outcome
        if partial:
            self.report.notes.append("声望已领取 10 次，仍有较低等级未检查。")
        self._ensure_home()

    def _wait_reputation_level(self, expected):
        deadline = self._clock() + max(self.timeout, 10.0)
        previous = None
        while self._clock() < deadline:
            self._check()
            snap = self.reader.reputation(self._capture())
            if snap is not None and snap.kind in ("ready", "done", "locked") \
                    and snap.selected == expected:
                if snap == previous:
                    return snap
                previous = snap
            else:
                previous = None
            self._wait(self.poll)
        raise RewardsError(
            f"声望等级未切换到 {expected}；未继续点击。", code="reputation_level")

    def _finish_reputation_claim(self, before, record_id):
        deadline = self._clock() + max(self.timeout, 10.0)
        previous = None
        receipt = False
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                if not receipt:
                    self._verified("receipt_overlay",
                                   f"已获得 shown after claiming reputation level {before.selected}")
                    self._note(f"声望 · {before.selected} 级 → receipt")
                    receipt = True
                self._dismiss_got()
                previous = None
                self._wait(.3)
                continue
            if receipt and self._is_world(image):
                return None
            snap = self.reader.reputation(image)
            if snap is not None and snap.kind in ("done", "locked") \
                    and snap.selected == before.selected:
                if snap == previous:
                    if not receipt:
                        self._check()
                        self._verified("reputation_state_changed",
                                       f"reputation level {before.selected} changed to claimed")
                    return snap
                previous = snap
            else:
                previous = None
            self._wait(self.poll)
        if receipt:
            raise RewardsError(
                "声望奖励已确认领取，但未确认刷新后的同等级状态；未继续点击。",
                code="reputation_refresh",
            )
        raise RewardsError(
            f"声望奖励领取结果未确认：待核记录 {record_id} 保持待核；未重试、未再次点击，"
            "请先人工核对。",
            code="reputation_unconfirmed",
        )

    # ---- 成就 -------------------------------------------------------
    def _achievement(self):
        self._check_pending("achievement")
        self._note("Daily extras · 成就奖励 (achievement overview)")
        self._open_extra("achievement")
        before = self._confirmed_extra(
            self.reader.achievement,
            "成就领取按钮状态未连续确认；未领取。",
        )
        if before.kind == "ready":
            if not before.point:
                raise RewardsError("成就领取按钮位置未确认；未点击。", code="achievement_target")
            self._note("成就 · " + before.label)
            self._claim("achievement", before.label, *before.point)
            record_id = (self._active_claim or {}).get("record_id", "")
            outcome = self._finish_achievement_claim(before, record_id)
        else:
            outcome = "already_done" if before.kind == "done" else "nothing_ready"
        self.report.sections["achievement"] = outcome
        self._ensure_home()

    def _finish_achievement_claim(self, before, record_id):
        deadline = self._clock() + max(self.timeout, 10.0)
        previous = None
        receipt = False
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                if not receipt:
                    self._verified("receipt_overlay",
                                   "已获得 shown after claiming achievement reward")
                    self._note("成就 · 全部领取 → receipt")
                    receipt = True
                self._dismiss_got()
                previous = None
                self._wait(.3)
                continue
            if receipt and self._is_world(image):
                return "claimed"
            snap = self.reader.achievement(image)
            if snap is not None and snap.kind == "done":
                if snap == previous:
                    if not receipt:
                        self._check()
                        self._verified("achievement_state_changed",
                                       "the achievement claim-all control became grey or disappeared")
                    return "claimed"
                previous = snap
            elif receipt and snap is None:
                return "claimed"
            else:
                previous = None
            self._wait(self.poll)
        if receipt:
            raise RewardsError(
                "成就奖励已确认领取，但未确认按钮变灰或消失；未继续点击。",
                code="achievement_refresh",
            )
        raise RewardsError(
            f"成就奖励领取结果未确认：待核记录 {record_id} 保持待核；未重试、未再次点击，"
            "请先人工核对。",
            code="achievement_unconfirmed",
        )

    # ---- 城区探索 ---------------------------------------------------
    def _exploration_page(self, expected=None):
        deadline = self._clock() + self.timeout
        previous = None
        while self._clock() < deadline:
            self._check()
            page = self.reader.exploration_page(self._capture())
            if page in ("overview", "inner") and (expected is None or page == expected):
                if page == previous:
                    return page
                previous = page
            else:
                previous = None
            self._wait(self.poll)
        target = expected or "城区探索"
        raise RewardsError(
            f"{target} 页面状态未连续确认；未点击。", code="exploration_page")

    def _exploration(self):
        self._check_pending("exploration")
        self._note("Daily extras · 城区探索 (district exploration chests)")
        self._open_extra("exploration")
        page = self._exploration_page()
        if page == "overview":
            image = self._capture()
            point = self.reader.exploration_subdistrict_point(image)
            if point is None:
                raise RewardsError(
                    "城区探索子城区卡片未唯一确认；未点击。", code="exploration_target")
            self._click(*point)
            page = self._exploration_page(expected="inner")
        if page != "inner":
            raise RewardsError(
                "城区探索未进入已确认的子城区宝箱页；未点击。", code="exploration_page")
        before = self._confirmed_extra(
            self.reader.exploration,
            "城区探索宝箱状态未连续确认；未领取。",
        )
        claimed = 0
        partial = False
        while before is not None and before.kind == "ready":
            if claimed >= 8:
                partial = True
                break
            point = before.ready_points[0]
            self._note(f"城区探索 · 宝箱 #{claimed + 1} ({point[0]}, {point[1]})")
            self._claim("exploration", f"城区探索宝箱 #{claimed + 1}", *point)
            record_id = (self._active_claim or {}).get("record_id", "")
            after = self._finish_exploration_claim(before, point, record_id)
            claimed += 1
            if after is None:
                break
            before = after
        outcome = ("claimed" if claimed and not partial else
                   "partial" if partial else
                   "already_done" if before is not None and before.kind == "done" else
                   "nothing_ready")
        self.report.sections["exploration"] = outcome
        if partial:
            self.report.notes.append("城区探索已领取 8 个宝箱，仍有可领取提示未处理。")
        self._ensure_home()

    def _finish_exploration_claim(self, before, target, record_id):
        deadline = self._clock() + max(self.timeout, 10.0)
        previous = None
        receipt = False
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                if not receipt:
                    self._verified(
                        "receipt_overlay",
                        "已获得 shown after claiming an exploration chest",
                    )
                    self._note("城区探索 · 宝箱 → receipt")
                    receipt = True
                self._dismiss_got()
                previous = None
                self._wait(.3)
                continue
            if receipt and self._is_world(image):
                return None
            after = self.reader.exploration(image)
            if (after is not None and after.kind in ("ready", "done")
                    and all(not same_activity_cell(target, other)
                            for other in after.ready_points)):
                if _stable_extra(after, previous):
                    if not receipt:
                        self._check()
                        self._verified(
                            "exploration_state_changed",
                            "the targeted exploration chest prompt disappeared or changed to claimed",
                        )
                        self._note("城区探索 · 宝箱 → claimed")
                    return after
                previous = after
            elif receipt and after is None:
                return None
            else:
                previous = None
            self._wait(self.poll)
        if receipt:
            raise RewardsError(
                "城区探索宝箱已确认本次领取，但未确认刷新后的页面；未继续点击。",
                code="exploration_refresh",
            )
        raise RewardsError(
            f"城区探索宝箱领取结果未确认：待核记录 {record_id} 保持待核；未重试、未再次点击，"
            "请先人工核对。",
            code="exploration_unconfirmed",
        )

    # ---- 邮件 -------------------------------------------------------
    def _mail(self):
        self._check_pending("mail")
        self._note("Daily extras · 邮件 (mailbox claim-all only)")
        self._open_extra("mail")
        before = self._confirmed_extra(
            self.reader.mail,
            "Mailbox state was not confirmed twice; stopped without claiming.",
        )
        if before.kind == "ready":
            self._note("邮件 · " + before.label)
            self._claim("mail", before.label, *before.point)
            outcome = self._finish_mail()
        else:
            outcome = "already_done" if before.kind == "done" else "nothing_confirmed"
        self.report.sections["mail"] = outcome
        self._ensure_home()

    def _finish_mail(self):
        """Require a receipt or two unchanged frames with the claim action gone."""
        deadline = self._clock() + max(self.timeout, 10.0)
        previous = None
        while self._clock() < deadline:
            self._check()
            image = self._capture()
            if self.reader.scene(image) == "got":
                self._verified("receipt_overlay", "已获得 shown after mailbox claim-all")
                self._dismiss_got()
                return "claimed"
            after = self.reader.mail(image)
            if after is not None and after.kind in ("done", "idle"):
                if after == previous:
                    self._verified("claim_control_changed",
                                   f"mailbox claim control disappeared or became {after.kind}")
                    return "claimed"
                previous = after
            else:
                previous = None
            self._wait(self.poll)
        raise RewardsError(
            "邮件 claim-all was not confirmed by a receipt or a vanished claim control; "
            "no retry was made. Check the in-game mailbox before the next run.",
            code="mail_unconfirmed",
        )
