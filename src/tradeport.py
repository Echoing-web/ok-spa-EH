"""Manual Silver-Coin exchange runner for Trade Port / Insider Exchange."""
from __future__ import annotations

from src import keybindings
from src.daily_rewards import RewardsError
from src.daily_rewards_reader import RewardsReader, gray
from src.manual_flow import ManualFlowRunner
from src.tradeport_rules import (
    DEFAULT_RESERVE, ITEMS_RECOMMENDED, MAX_PURCHASES_DEFAULT, MODAL_CANCEL,
    MODAL_CONFIRM, MODAL_CONFIRM_WORDS, MODAL_CANCEL_WORDS, MODAL_TITLE_ROI,
    MODAL_TITLE_WORDS, MODAL_ITEM_NAME_ROI, MODAL_PRICE_ROI, MODAL_STOCK_ROI,
    MODAL_BUTTON_ROI, PAID_GUARD_ROI, PAGE_TITLE_ROI, PAGE_TITLE_WORDS,
    REWARD_OVERLAY_ROI, REWARD_OVERLAY_WORDS, SILVER_BALANCE_MODAL_ROI,
    SILVER_BALANCE_ROI, TAB_GIFTS, TAB_MATERIALS, OVERLAY_DISMISS, ENTRY_ROI,
    TradePortModal, TradePortReading, WHITELIST, categories_for, evaluate_offer,
    grid_targets, has_gifts, min_reserve_value, normalize_text,
    paid_redline_hit, parse_non_negative_int,
)

TRADEPORT_TASK_NAME = "AutoTradePortTask"
TRADEPORT_CLAIM_KIND = "tradeport_purchase"
PURCHASE_EVIDENCE = (
    "银河商港道具详情购买：弹窗关闭且刷新后银币余额正好减少商品价格，"
    "保留银币不低于设置下限"
)


def _joined(rows):
    return "".join(text for text, _, _ in sorted(
        rows, key=lambda row: (row[2], row[1])))


def _inside(roi, x, y):
    left, top, right, bottom = roi
    return left <= x <= right and top <= y <= bottom


def _matches(rows, words, roi):
    wanted = tuple(normalize_text(word) for word in words)
    return [row for row in rows
            if _inside(roi, row[1], row[2])
            and any(word in normalize_text(row[0]) for word in wanted)]


def _unique_label_point(rows, words):
    wanted = {normalize_text(word) for word in words}
    matches = [(int(x), int(y)) for text, x, y in rows
               if normalize_text(text) in wanted]
    if not matches:
        return None
    anchor = matches[0]
    if any(abs(x - anchor[0]) > 24 or abs(y - anchor[1]) > 24
           for x, y in matches[1:]):
        return None
    return anchor


class TradePortReader(RewardsReader):
    """Read Trade Port list/modal pages and menu entries from normalized frames."""

    OCR_THRESHOLD = 0.80

    def _rows(self, image, roi, threshold=None):
        return self.words(
            image, *roi, threshold=self.OCR_THRESHOLD if threshold is None else threshold,
            scale=1.0)

    def _balance(self, image, *, modal):
        primary = SILVER_BALANCE_MODAL_ROI if modal else SILVER_BALANCE_ROI
        value = parse_non_negative_int(_joined(self._rows(image, primary)))
        if value is None and modal:
            value = parse_non_negative_int(
                _joined(self._rows(image, SILVER_BALANCE_ROI)))
        return value

    def read(self, image):
        full = self._rows(image, PAID_GUARD_ROI, threshold=0.78)
        rows = tuple((text, int(x), int(y)) for text, x, y in full)
        texts = tuple(text for text, _, _ in rows)
        hit = paid_redline_hit(texts)
        if hit:
            return TradePortReading("paid_redline", rows=rows, texts=texts, paid_hit=hit)
        if _matches(rows, REWARD_OVERLAY_WORDS, REWARD_OVERLAY_ROI):
            return TradePortReading("reward_overlay", rows=rows, texts=texts)

        title_rows = self._rows(image, MODAL_TITLE_ROI, threshold=0.82)
        title_text = _joined(title_rows)
        folded_title = normalize_text(title_text)
        if any(normalize_text(word) in folded_title for word in MODAL_TITLE_WORDS):
            item_rows = self._rows(image, MODAL_ITEM_NAME_ROI, threshold=0.82)
            price_rows = self._rows(image, MODAL_PRICE_ROI, threshold=0.82)
            stock_rows = self._rows(image, MODAL_STOCK_ROI, threshold=0.82)
            button_rows = self._rows(image, MODAL_BUTTON_ROI, threshold=0.82)
            balance = self._balance(image, modal=True)
            modal_texts = tuple(
                text for text, _, _ in
                (*title_rows, *item_rows, *price_rows, *stock_rows, *button_rows))
            modal = TradePortModal(
                title=title_text,
                item=_joined(item_rows),
                price_text=_joined(price_rows),
                stock_text=_joined(stock_rows),
                balance_text=str(balance) if balance is not None else "",
                confirm_point=_unique_label_point(button_rows, MODAL_CONFIRM_WORDS),
                cancel_point=_unique_label_point(button_rows, MODAL_CANCEL_WORDS),
                texts=modal_texts,
            )
            modal_hit = paid_redline_hit(
                (*modal_texts, modal.title, modal.item, modal.price_text,
                 modal.stock_text, modal.balance_text))
            if modal_hit:
                return TradePortReading(
                    "paid_redline", rows=rows, texts=texts, paid_hit=modal_hit,
                    modal=modal, balance=balance)
            return TradePortReading(
                "modal", rows=rows, texts=texts, modal=modal, balance=balance)

        page_rows = self._rows(image, PAGE_TITLE_ROI, threshold=0.82)
        page_text = normalize_text(_joined(page_rows))
        if any(normalize_text(word) in page_text for word in PAGE_TITLE_WORDS):
            balance = self._balance(image, modal=False)
            return TradePortReading(
                "page", rows=rows, texts=texts, balance=balance)

        entry = [
            (normalize_text(text), int(x), int(y))
            for text, x, y in rows
            if _inside(ENTRY_ROI, x, y) and "银河商港" in normalize_text(text)
        ]
        if entry:
            point = _unique_label_point(
                [(text, x, y) for text, x, y in entry], ("银河商港",))
            # The label may include decoration; keep the unique OCR centre
            # whenever all matches cluster together.
            if point is None and entry:
                anchor = entry[0]
                if all(abs(x - anchor[1]) <= 24 and abs(y - anchor[2]) <= 24
                       for _, x, y in entry[1:]):
                    point = (anchor[1], anchor[2])
            return TradePortReading(
                "menu_entry", rows=rows, texts=texts, entry_point=point)

        g = gray(image)
        if self.world(g):
            return TradePortReading("world", rows=rows, texts=texts)
        if self.is_menu(g):
            return TradePortReading("menu", rows=rows, texts=texts)
        return TradePortReading("unknown", rows=rows, texts=texts)


class TradePortRunner(ManualFlowRunner):
    """Preview or buy whitelisted Trade Port items with free Silver only."""

    NAVIGATION_TIMEOUT = 25.0
    TRANSITION_TIMEOUT = 7.0
    MODAL_TIMEOUT = 4.0
    BUY_TIMEOUT = 5.5

    def __init__(self, session, reader=None, ledger=None,
                 allow_purchases=False, items=ITEMS_RECOMMENDED,
                 min_reserve=DEFAULT_RESERVE, max_purchases=MAX_PURCHASES_DEFAULT,
                 clock=None, navigation_timeout=NAVIGATION_TIMEOUT,
                 transition_timeout=TRANSITION_TIMEOUT, modal_timeout=MODAL_TIMEOUT,
                 buy_timeout=BUY_TIMEOUT, poll=0.25):
        super().__init__(
            session,
            reader=reader if reader is not None else TradePortReader(
                task=getattr(session, "task", None)),
            ledger=ledger, clock=clock, stability_timeout=transition_timeout, poll=poll,
        )
        self.allow_purchases = allow_purchases
        self.categories = categories_for(items)
        self.min_reserve = min_reserve_value(min_reserve)
        self.max_purchases = max_purchases
        self.navigation_timeout = float(navigation_timeout)
        self.transition_timeout = float(transition_timeout)
        self.modal_timeout = float(modal_timeout)
        self.buy_timeout = float(buy_timeout)
        self.purchased = []
        self.previewed = []
        self.skipped = []
        self.spent = 0
        self.closed = False

    # ------------------------------------------------------------ reading
    def _read(self, image=None):
        return self.reader.read(self._capture() if image is None else image)

    def _check_redline(self, reading):
        if reading.state == "paid_redline" or reading.paid_hit:
            hit = reading.paid_hit or "付费关键词"
            raise RewardsError(
                f"检测到付费/充值关键词「{hit}」，立即中止银河商港兑换。",
                code="paid_redline")

    def _wait_stable(self, states, timeout, reason, code="page_unknown"):
        deadline = self._clock() + timeout
        previous = None
        while self._clock() < deadline:
            self._check()
            reading = self._read()
            self._check_redline(reading)
            if reading.state in states:
                if reading.state == previous:
                    return reading
                previous = reading.state
            else:
                previous = None
            self._wait(self.poll)
        raise RewardsError(reason, code=code)

    def _dismiss_overlay(self):
        self._click(*OVERLAY_DISMISS)
        self._wait(0.5)

    # --------------------------------------------------------- navigation
    def _goto_page(self):
        deadline = self._clock() + self.navigation_timeout
        escapes = 0
        entry_clicks = 0
        modal_closes = 0
        menu_wait_since = None
        while self._clock() < deadline:
            self._check()
            reading = self._read()
            self._check_redline(reading)
            state = reading.state
            if state == "page":
                return reading
            if state == "reward_overlay":
                self._dismiss_overlay()
                menu_wait_since = None
                continue
            if state == "modal":
                if modal_closes >= 1:
                    raise RewardsError(
                        "银河商港启动时道具详情弹窗无法关闭；未购买。",
                        code="unexpected_state")
                modal = reading.modal
                point = (modal.cancel_point if modal and modal.cancel_point
                         else MODAL_CANCEL)
                self._click(*point)
                modal_closes += 1
                self._wait(0.5)
                continue
            if state == "world":
                menu_wait_since = None
                if escapes >= 6:
                    break
                self._press_key(keybindings.key_for("back"))
                escapes += 1
                self._wait(0.55)
                continue
            if state == "menu_entry":
                menu_wait_since = None
                if entry_clicks >= 1:
                    self._wait(self.poll)
                    continue
                if reading.entry_point is None:
                    raise RewardsError(
                        "无法唯一确认菜单中的「银河商港」入口；未点击。",
                        code="menu_entry")
                self._click(*reading.entry_point)
                entry_clicks += 1
                self._wait(0.8)
                continue
            if state == "menu":
                if entry_clicks:
                    self._wait(self.poll)
                    continue
                if menu_wait_since is None:
                    menu_wait_since = self._clock()
                if self._clock() - menu_wait_since < 2.0:
                    self._wait(self.poll)
                    continue
                raise RewardsError(
                    "菜单已打开但未能唯一识别「银河商港」入口；未点击。",
                    code="menu_entry")
            if state == "unknown":
                menu_wait_since = None
                if entry_clicks or modal_closes:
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
            "未能到达「银河商港 / 内幕交换」界面；未扫描或购买。",
            code="navigation")

    # ------------------------------------------------------------- scanning
    def _cancel_modal(self, modal, *, fallback=MODAL_CANCEL):
        point = modal.cancel_point if modal and modal.cancel_point else fallback
        try:
            self._click(*point)
        except RewardsError:
            raise
        self._wait(0.5)
        self._wait_stable(
            ("page",), self.transition_timeout,
            "关闭道具详情弹窗后未能确认返回银河商港列表。",
            code="modal_close",
        )

    def _open_modal(self, target):
        self._click(*target.point)
        self._wait(0.45)
        try:
            reading = self._wait_stable(
                ("modal", "page", "paid_redline", "reward_overlay"),
                self.modal_timeout,
                "点击商品后未能确认「道具详情」弹窗；已停止，未继续点击。",
                code="modal_unknown",
            )
        except RewardsError:
            raise
        if reading.state == "reward_overlay":
            self._dismiss_overlay()
            raise RewardsError(
                "打开道具详情时出现奖励浮层；已停止，未继续点击。", code="reward_overlay")
        self._check_redline(reading)
        if reading.state != "modal" or reading.modal is None:
            raise RewardsError(
                "点击商品后未出现可确认的「道具详情」弹窗；已停止，未继续点击。",
                code="modal_unknown",
            )
        return reading

    def _wait_purchase_receipt(self, *, before_balance, price, item):
        deadline = self._clock() + self.buy_timeout
        last = ""
        overlay_seen = False
        mismatch = False
        while self._clock() < deadline:
            self._check()
            reading = self._read()
            last = reading.state
            if reading.state == "paid_redline" or reading.paid_hit:
                self._uncertain("paid/redline keyword appeared after purchase click")
                raise RewardsError(
                    "购买点击后检测到付费/充值关键词；待核记录保留，请人工核对。",
                    code="paid_redline")
            if reading.state == "reward_overlay":
                overlay_seen = True
                self._dismiss_overlay()
                continue
            if reading.state == "modal":
                self._wait(self.poll)
                continue
            if reading.state == "page":
                balance = reading.balance
                if balance is not None and balance == before_balance - price:
                    self._verified(
                        f"tradeport balance {before_balance}->{balance} for {item}")
                    return True
                if balance is not None and balance != before_balance:
                    mismatch = True
                    break
                self._wait(self.poll)
                continue
            if reading.state in ("world", "menu", "menu_entry"):
                break
            self._wait(self.poll)
        self._uncertain(
            f"tradeport purchase receipt not confirmed for {item} "
            f"(last state: {last or 'unknown'})")
        if mismatch:
            reason = "购买点击后银币余额变化与商品价格不一致；待核记录保留，请人工核对，未重试。"
        elif overlay_seen:
            reason = "购买点击后看到奖励浮层，但未能确认银币余额扣减；待核记录保留，请人工核对，未重试。"
        else:
            reason = "点击确认后未确认银币余额扣减回执；待核记录保留，请人工核对，未重试。"
        raise RewardsError(reason, code="purchase_unconfirmed")

    def _scan_tab(self, tab, categories):
        tab_point = TAB_MATERIALS if tab == "materials" else TAB_GIFTS
        self._check()
        self._click(*tab_point)
        self._wait(0.8)
        page = self._wait_stable(
            ("page", "modal", "paid_redline", "reward_overlay"),
            self.transition_timeout,
            "切换银河商港页签后未能确认列表页面。",
            code="tab_unknown",
        )
        if page.state == "reward_overlay":
            self._dismiss_overlay()
            page = self._wait_stable(
                ("page", "paid_redline"), self.transition_timeout,
                "关闭奖励浮层后未能确认银河商港列表。", code="tab_unknown")
        self._check_redline(page)
        if page.state != "page":
            raise RewardsError(
                "切换页签后页面状态异常；已停止，未购买。", code="tab_unknown")

        attempted = set()
        while True:
            if self.allow_purchases and len(self.purchased) >= self.max_purchases:
                self._note(
                    f"银河商港 · 已达到单次最多购买 {self.max_purchases} 件，结束扫描。")
                return
            reading = self._read()
            self._check_redline(reading)
            if reading.state == "reward_overlay":
                self._dismiss_overlay()
                continue
            if reading.state == "modal":
                raise RewardsError(
                    "扫描银河商港列表时出现未预期道具详情弹窗；停止，未购买。",
                    code="unexpected_state")
            if reading.state != "page":
                reading = self._wait_stable(
                    ("page", "paid_redline", "reward_overlay"),
                    self.transition_timeout,
                    "银河商港列表页面意外变化；停止，未购买。",
                    code="page_changed",
                )
                self._check_redline(reading)
                if reading.state == "reward_overlay":
                    self._dismiss_overlay()
                    continue
            targets = grid_targets(reading.rows, categories, attempted)
            if not targets:
                return
            target = targets[0]
            attempted.add(target.name)
            self._note(f"银河商港 · 检查商品「{target.name}」({target.category})。")
            modal_reading = self._open_modal(target)
            modal = modal_reading.modal
            attempted.add(normalize_text(modal.item))
            decision = evaluate_offer(modal, self.categories, self.min_reserve)
            if decision.reason == "paid_redline":
                raise RewardsError(
                    "道具详情命中付费红线关键词，立即中止兑换。",
                    code="paid_redline")
            if not self.allow_purchases:
                self.previewed.append({
                    "item": modal.item, "price": decision.price,
                    "balance": decision.balance, "stock": decision.remaining_stock,
                    "allowed": decision.allowed, "reason": decision.reason,
                })
                self._note(
                    f"银河商港预览 · {modal.item}：价格 {decision.price}，"
                    f"余额 {decision.balance}，库存剩余 {decision.remaining_stock}，"
                    f"结论 {decision.reason}（只读，不购买）。")
                self._cancel_modal(modal)
                continue
            if not decision.allowed:
                self.skipped.append({"item": modal.item, "reason": decision.reason})
                self._note(
                    f"银河商港跳过 · {modal.item}：{decision.reason}。")
                self._cancel_modal(modal)
                continue

            fresh = self._read()
            self._check_redline(fresh)
            if fresh.state != "modal" or fresh.modal is None:
                raise RewardsError(
                    "购买前复读时道具详情弹窗已变化；已停止，未购买。",
                    code="offer_changed")
            fresh_decision = evaluate_offer(fresh.modal, self.categories, self.min_reserve)
            if (fresh_decision.reason == "paid_redline"):
                raise RewardsError(
                    "道具详情复读命中付费红线关键词，立即中止兑换。",
                    code="paid_redline")
            if (not fresh_decision.allowed
                    or normalize_text(fresh.modal.item) != normalize_text(modal.item)
                    or fresh_decision.price != decision.price):
                self._cancel_modal(fresh.modal)
                raise RewardsError(
                    "购买前复读的道具名称、价格或预算结论发生变化；已取消，未购买。",
                    code="offer_changed")

            modal = fresh.modal
            confirm_point = modal.confirm_point or MODAL_CONFIRM
            before_balance = fresh_decision.balance
            price = fresh_decision.price
            self._start_claim(
                kind=TRADEPORT_CLAIM_KIND, task_name=TRADEPORT_TASK_NAME,
                label=normalize_text(modal.item), point=confirm_point,
                detail={
                    "item": modal.item, "price": price,
                    "balance_before": before_balance,
                    "min_reserve": self.min_reserve,
                    "category": fresh_decision.category,
                },
                expected={"evidence": PURCHASE_EVIDENCE},
            )
            self._wait_purchase_receipt(
                before_balance=before_balance, price=price, item=modal.item)
            self.purchased.append({
                "item": modal.item, "price": price, "balance_before": before_balance,
                "balance_after": before_balance - price,
                "category": fresh_decision.category,
            })
            self.spent += price
            self._note(
                f"银河商港 · 已核实购买 {modal.item}，花费 {price} 银币，"
                f"余额 {before_balance} → {before_balance - price}。")

    def _run_flow(self, result):
        if self.categories is None:
            raise RewardsError(
                "Unknown Trade Port item preset; no input was sent.", code="config")
        if self.min_reserve is None:
            raise RewardsError(
                "Invalid minimum Silver reserve; no input was sent.", code="config")
        if (isinstance(self.max_purchases, bool)
                or not isinstance(self.max_purchases, int)
                or not 1 <= self.max_purchases <= 12):
            raise RewardsError(
                "Max Purchases Per Run must be an integer from 1 to 12.",
                code="config")
        if not isinstance(self.allow_purchases, bool):
            raise RewardsError(
                "Allow Silver Purchases must be true or false.", code="config")
        self._raise_if_blocked(TRADEPORT_CLAIM_KIND)
        self._goto_page()
        page = self._wait_stable(
            ("page", "paid_redline", "reward_overlay"), self.transition_timeout,
            "未能确认「银河商港 / 内幕交换」列表页面。", code="page_unknown")
        self._check_redline(page)
        if page.state == "reward_overlay":
            self._dismiss_overlay()
            page = self._wait_stable(
                ("page", "paid_redline"), self.transition_timeout,
                "关闭奖励浮层后未能确认银河商港列表。", code="page_unknown")
        self._check_redline(page)

        categories = self.categories
        materials = tuple(
            name for name in categories
            if name in WHITELIST and WHITELIST[name]["tab"] == "materials")
        if materials:
            self._scan_tab("materials", materials)
        if has_gifts(categories) and (
                not self.allow_purchases
                or len(self.purchased) < self.max_purchases):
            self._scan_tab("gifts", ("gifts",))
        if not self.allow_purchases:
            result["outcome"] = "preview"
            result["reason"] = (
                f"只读预览完成：检查 {len(self.previewed)} 件商品，"
                f"未开启银币购买，未点击确认购买。")
        else:
            result["outcome"] = "completed"
            result["reason"] = (
                f"银河商港兑换完成：已核实购买 {len(self.purchased)} 件，"
                f"花费 {self.spent} 银币，跳过 {len(self.skipped)} 件。")

    # ------------------------------------------------------------ cleanup
    def _leave_to_world(self):
        cancel_clicks = 0
        back_presses = 0
        unknown_escapes = 0
        overlay_clicks = 0
        for _ in range(16):
            self._check()
            reading = self._read()
            state = reading.state
            if state == "world":
                self.closed = True
                return True
            if state == "reward_overlay":
                if overlay_clicks < 2:
                    self._click(*OVERLAY_DISMISS)
                    overlay_clicks += 1
                    self._wait(0.5)
                    continue
                return False
            if state == "modal":
                if cancel_clicks < 2:
                    modal = reading.modal
                    point = (modal.cancel_point if modal and modal.cancel_point
                             else MODAL_CANCEL)
                    self._click(*point)
                    cancel_clicks += 1
                    self._wait(0.5)
                    continue
                return False
            if state in ("page", "paid_redline"):
                if back_presses < 4:
                    self._press_key(keybindings.key_for("back"))
                    back_presses += 1
                    self._wait(0.6)
                    continue
                return False
            if state in ("menu", "menu_entry"):
                if back_presses < 4:
                    self._press_key(keybindings.key_for("back"))
                    back_presses += 1
                    self._wait(0.55)
                    continue
                return False
            if state == "unknown":
                if unknown_escapes < 2:
                    unknown_escapes += 1
                    self._press_key(keybindings.key_for("back"))
                    self._wait(0.5)
                    continue
                return False
            return False
        return False

    def run(self):
        result = {
            "outcome": "failed",
            "reason": "",
            "returned_home": False,
            "allow_purchases": self.allow_purchases,
            "purchased": self.purchased,
            "previewed": self.previewed,
            "skipped": self.skipped,
            "spent": self.spent,
            "notes": self.report.notes,
        }
        error = None
        try:
            self._run_flow(result)
        except Exception as exc:
            error = exc
            code = getattr(exc, "code", "")
            if code == "stopped":
                result["outcome"] = "stopped"
            elif code == "paid_redline":
                result["outcome"] = "blocked_paid"
            elif code == "purchase_unconfirmed":
                result["outcome"] = "unconfirmed"
            elif code in ("pending_review", "pending_store", "capture",
                          "input_guard", "foreground", "config", "navigation",
                          "menu_entry", "modal_unknown", "tab_unknown", "page_changed",
                          "unexpected_state", "modal_close", "offer_changed",
                          "reward_overlay", "page_unknown"):
                result["outcome"] = "blocked"
            else:
                result["outcome"] = "failed"
            result["reason"] = str(exc)
            if code == "purchase_unconfirmed":
                self._uncertain("run ended before a purchase receipt was verified")
        finally:
            try:
                result["returned_home"] = self._leave_to_world()
            except Exception as exc:
                if error is None:
                    result["outcome"] = "failed"
                    result["reason"] = f"银河商港清场异常：{type(exc).__name__}: {exc}"
                result["returned_home"] = False
            if not result["returned_home"]:
                self._note("银河商港 · 未能确认返回大世界/主菜单。")
        result["notes"] = list(self.report.notes)
        result["purchased"] = list(self.purchased)
        result["previewed"] = list(self.previewed)
        result["skipped"] = list(self.skipped)
        result["spent"] = self.spent
        return result


__all__ = ["TradePortReader", "TradePortRunner", "TRADEPORT_CLAIM_KIND"]
