"""Daily-only stabilizer use. All geometry refers to the normalized 1280x720 client."""
import hmac
import re
import secrets
import time
from dataclasses import dataclass

import cv2
import numpy as np

from src import keybindings
from src.accounts import mask_uid
from src.click_timing import click_task_relative
from src.daily_rewards import STOPPED_MESSAGE, DailyRewardsRunner, RewardsError
from src.daily_rewards_reader import HEIGHT, WIDTH, gray
from src.frame_geometry import REFERENCE_SIZE, geometry_of, map_reference_point, resize_reference
from src.pending_charges import PendingChargeError
from src.runtime_clock import clock_of, timing_paused
from src.training_energy import STABILIZER_ENERGY, USE_STABILIZER, StabilizerReceipt
from src.training_flow import RefillView

_KIND = "training_stabilizer"
_PLUS = (1121, 41)
_TARGET = 150
_OBJECTIVE = "累计消耗150点精力"


def daily_remaining(words):
    """Associate the counter and +60 reward with the same incomplete row."""
    titles = [(x, y) for text, x, y in words if text == _OBJECTIVE]
    if len(titles) != 1:
        return None
    x, y = titles[0]
    progress = [int(match[1]) for text, u, v in words
                if abs(x - u) < 96 and 26 <= v - y <= 68
                and (match := re.fullmatch(r"进度(0|[1-9][0-9]{0,2})/150", text))]
    points = [text for text, u, v in words if u - x > 300 and 4 <= v - y <= 45 and text == "+60"]
    if len(progress) == len(points) == 1 and progress[0] < _TARGET:
        return _TARGET - progress[0]
    return None


def refill_button(image):
    """Require the bright plus itself, not just the digits next to it."""
    patch = gray(image[29:53, 1109:1133])
    if patch.shape != (24, 24):
        return False
    arms = np.minimum(patch[11:13, 6:18], patch[6:18, 11:13].T)
    corners = patch[np.ix_([7, 8, 15, 16], [7, 8, 15, 16])]
    return bool(arms.mean() > 130 and corners.max() < 72)


def _selected(image, compact=False):
    """Require the outlined inventory card on the left, never the currency card."""
    if compact:
        top, bottom = 270, 337
        left, center, right = 548, 637, 733
        item, money = image[294:336, 558:616], image[294:336, 656:715]
    else:
        top, bottom = 234, 309
        left, center, right = 503, 630, 769
        item, money = image[296:326, 519:604], image[296:326, 662:747]
    purple = cv2.inRange(cv2.cvtColor(item, cv2.COLOR_BGR2HSV), (118, 51, 45), (161, 255, 255))
    gold = cv2.inRange(cv2.cvtColor(money, cv2.COLOR_BGR2HSV), (10, 54, 45), (40, 255, 255))
    if purple.mean() < 90 or gold.mean() < 90:
        return None
    lines = (image[top:bottom, :, :3].min(axis=2) > 165).mean(axis=0)

    def edge(x):
        return lines[x - 5:x + 6].max() > .84 if compact else lines[x - 11:x + 12].max() > .84

    return edge(left) and edge(center) and not edge(right)


@dataclass(frozen=True)
class Offer:
    bottles: int | None = None
    confirm: tuple | None = None
    cancel: tuple | None = None
    balance: int | None = None


def _single_digit(task, image, compact=False):
    """OnnxOCR's text detector often omits a single digit on the dark stock strip."""
    if compact:
        # The strip inside the outlined card is only 15 px high.
        band = image[340:355, 555:631, :3]
    else:
        # On the larger dialog, selection moves the card vertically.
        lip = gray(image[320:341, 518:614])
        rows = np.flatnonzero((lip > 120).mean(axis=1) > .6)
        if len(rows) < 3:
            return None
        top = 322 + int(rows[-1])
        band = image[top:top + 20, 518:614, :3]
    y, x = np.nonzero(gray(band) >= 150)
    if not 16 <= len(x) <= 190:
        return None
    w, h = np.ptp(x) + 1, np.ptp(y) + 1
    if not (4 <= w <= (11 if compact else 18) and (10 if compact else 12) <= h <= 20
            and abs(int(x.min() + x.max()) - band.shape[1]) <= (8 if compact else 24)):
        return None
    crop = np.ascontiguousarray(band[:, x.min() - 5:x.max() + 6])
    values = []
    for frame in (crop, 255 - crop):
        try:
            boxes = task.ocr(frame=frame, det=False, threshold=.96,
                             log=False, screenshot=False) or ()
        except (TypeError, ValueError):  # a backend without recognition-only OCR
            return None
        if len(boxes) != 1 or not re.fullmatch("[0-9]", boxes[0].name or ""):
            return None
        values.append(int(boxes[0].name))
    return values[0] if values[0] == values[1] else None


def _offer(reader, image):
    """Use one layout throughout. A timer is never a price or a stock count."""
    titles = [(x, y) for text, x, y in reader.words(image, 111, 80, 528, 218, .85, 2)
              if text in ("补充精力", "精力补充")]
    if len(titles) != 1:
        return None
    x, y = titles[0]
    compact = 333 <= x <= 394 and 182 <= y <= 207
    if not compact and not (160 <= x <= 328 and 96 <= y <= 153):
        return None
    if compact:
        buttons = reader.words(image, 383, 480, 896, 537, .86, 3)
        left, right, level = 525, 754, 508
    else:
        buttons = reader.words(image, 293, 538, 983, 623, .86, 2)
        left, right, level = 465, 796, 580
    dx, dy = (8, 6) if compact else (28, 18)
    cancel = [(x, y) for t, x, y in buttons
              if t == "取消" and abs(x - left) <= dx and abs(y - level) <= dy]
    if len(cancel) != 1:
        return None
    back = cancel[0] if compact else None
    selected = _selected(image, compact)
    if selected is None:
        return Offer(cancel=back)
    box = (551, 335, 634, 367) if compact else (508, 326, 624, 373)
    amounts = reader.words(image, *box, .87, 4 if compact else 3)
    if not amounts:
        count = _single_digit(reader.task, image, compact)
    elif len(amounts) == 1 and re.fullmatch(r"(0|[1-9][0-9]{0,3})", amounts[0][0]):
        count = int(amounts[0][0])
    else:
        count = None
    # The card can change to currency after the final bottle. Its stock is
    # still useful for verification, never as authorization to press Confirm.
    inspect_only = Offer(count, cancel=back)
    confirm = [(x, y) for t, x, y in buttons
               if t == "确认" and abs(x - right) <= dx and abs(y - level) <= dy]
    # The larger dialog has no verified stamina region. Inventory alone is
    # still useful for receipts, but a natural tick can remove the deficit.
    if not compact or not count or not selected or len(confirm) != 1 or len(buttons) != 2:
        return inspect_only
    # The compact panel shows a second row for natural recovery at y=463.
    # Read the full quote and any quantity controls above that row together.
    rows = reader.words(image, 306, 367, 973, 445, .83, 3)
    if len(rows) != 1 or not re.fullmatch(
            r"(?:消耗|使用)1(?:个|瓶)?稳定剂[,，]?(?:可)?(?:补充|恢复)60(?:点)?精力[。.]?", rows[0][0]):
        return inspect_only
    x, y = confirm[0]
    text = gray(image[y - 13:y + 14, x - 27:x + 28])
    if text.mean() < 145 or (text < 105).mean() < .04:
        return inspect_only
    # Opening the compact dialog shifts stamina to the right of the plus.
    wallet = reader.words(image, 1050, 19, 1158, 61, .86, 3)
    if len(wallet) != 1:
        return inspect_only
    value = re.fullmatch(r"(0|[1-9][0-9]{0,2})/240", wallet[0][0])
    if not value or int(value[1]) > 240:
        return inspect_only
    return Offer(count, (x, y), back, int(value[1]))


def _day_start():
    # Mainland reset at 04:00 UTC+8, independent of the machine's time zone.
    return (int(time.time()) + 14400) // 86400 * 86400 - 14400


def _role(task, image):
    """Compare the current role locally. Never log or persist the identifier."""
    crop = cv2.resize(image[697:717, 55:138], None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
    boxes = task.ocr(frame=np.ascontiguousarray(crop), threshold=.86,
                     log=False, screenshot=False) or ()
    if len(boxes) == 1:
        digits = (boxes[0].name or "").strip()
        if re.fullmatch("[0-9]{10}", digits):
            return digits
    return None


def _actor_proof(role, marker=None):
    """Match a protected local verifier. A missing or unreadable proof cannot separate two roles."""
    if marker is not None and (not isinstance(marker, str) or not 1 <= len(marker) <= 4096):
        return None, None
    try:
        import win32crypt
        from win32cryptcon import CRYPTPROTECT_UI_FORBIDDEN as no_ui

        label = "ok-spa daily role v1"
        entropy = mask_uid(role).encode("ascii")
        if marker is None:
            # A random verifier per ledger, never the UID or an account-book key.
            key = secrets.token_bytes(32)
            data = key + hmac.digest(key, role.encode("ascii"), "sha256")
            marker = win32crypt.CryptProtectData(data, label, entropy, None, None, no_ui).hex()
        name, data = win32crypt.CryptUnprotectData(bytes.fromhex(marker), entropy, None, None, no_ui)
        if name == label and len(data) == 64:
            check = hmac.digest(data[:32], role.encode("ascii"), "sha256")
            return marker, hmac.compare_digest(check, data[32:])
    except Exception:  # the platform API is optional, including when reading a copied ledger
        pass
    return None, None


class _BeforePressVeto(RewardsError):
    """Positive refusal in this frame, distinct from loss of identity or a read error."""


class DailyStabilizer(DailyRewardsRunner):
    """Revisit Roam and re-read the bill before each item. Never retry Confirm."""

    def __init__(self, session, ledger, energy, *, daily_limit=None, authorized=None, read_refill=None):
        super().__init__(session, sections=("roam",), ledger=ledger)
        self.energy = energy
        self.daily_limit = energy.stabilizer_max if daily_limit is None else daily_limit
        self._authorized = authorized
        self._read_refill = read_refill
        self.day = _day_start()
        self.role = None
        self._actor = None
        self.spent = None
        self.prior_spending = 0
        self.objective_claimed = False

    def _verified(self, evidence, note=""):
        claim = self._active_claim or {}
        super()._verified(evidence, note)
        if claim.get("section") == "roam" and claim.get("label") == f"task {_OBJECTIVE}":
            self.objective_claimed = True

    def _actor_fields(self, snapshot=None):
        if not isinstance(self.role, str) or not re.fullmatch("[0-9]{10}", self.role):
            raise RewardsError("未确认当前角色，未继续操作。")
        if self._actor is None:
            snapshot = snapshot or self.ledger.snapshot()
            for row in reversed(snapshot.archives):
                detail = row.get("detail")
                if row["kind"] not in ("training", _KIND) or not isinstance(detail, dict):
                    continue
                key = "daily_role" if row["kind"] == "training" else "role"
                if detail.get(key) == mask_uid(self.role) and detail.get("daily_actor"):
                    marker, same = _actor_proof(self.role, detail["daily_actor"])
                    if same:
                        break
            else:
                marker, same = _actor_proof(self.role)
            self._actor = self.role, self.ledger, marker if same else None
        role, ledger, marker = self._actor
        if self.role != role or self.ledger is not ledger:
            raise RewardsError("角色或账本已变化，未继续操作。")
        return {"daily_actor": marker} if marker else {}

    def _different_actor(self, detail):
        marker = detail.get("daily_actor")
        own = self._actor_fields().get("daily_actor")
        return bool(own and marker and own != marker and _actor_proof(self.role, marker)[1] is False)

    def battle_detail(self):
        """Carry this battle's starting progress into the existing charge receipt."""
        if self.spent is None:  # an already open reward resumed without a prior Roam page
            return {}
        if self.day != _day_start():
            raise RewardsError("游戏日已变化，未点击历练奖励。")
        return {"daily_before": self.spent, "daily_role": mask_uid(self.role), **self._actor_fields()}

    def _battle_reflected(self, row):
        detail = row["detail"]
        role = detail.get("daily_role")
        if not isinstance(role, str) or not re.fullmatch(r"[0-9]{2}\*{3}[0-9]{2}", role):
            return False  # an older or standalone receipt has no attributable starting progress
        if (role != mask_uid(self.role)
                or (row["resolution"] == "confirmed" and self._different_actor(detail))):
            return True
        before, points = detail.get("daily_before"), detail.get("points")
        return (row["resolution"] == "confirmed" and type(before) is int and 0 <= before < _TARGET
                and type(points) is int and points in (30, 60) and before + points <= self.spent)

    def _require_permission(self):
        if self._authorized is not None and self._authorized() is not True:
            raise RewardsError("日常历练授权或上限已变化，未继续操作。")

    def _within_limit(self):
        self._require_permission()
        snapshot = self.ledger.snapshot()
        # Keep unresolved or unattributed use conservative, even with a protected role marker.
        if (snapshot.blocked or self.day != _day_start() or type(self.spent) is not int
                or not 0 <= self.spent < _TARGET):
            return False
        self._actor_fields(snapshot)
        role = mask_uid(self.role)
        used = 0
        for row in snapshot.archives:
            if row["kind"] == "training_energy" and row["archived_ts"] >= self.day:
                # Generic v1.0.11 receipts cannot prove a daily role or objective.
                return False
            if row["kind"] == "training" and row["archived_ts"] >= self.day:
                if row["resolution"] != "withdrawn_before_send" and not self._battle_reflected(row):
                    return False
                continue
            if row["kind"] != _KIND or row["phase"] != "dispatched" or row["created_ts"] < self.day:
                continue
            detail = row["detail"]
            if row["resolution"] == "withdrawn_before_send" and row.get("prepress_veto") is True:
                continue
            if detail["role"] != role:
                continue
            if row["resolution"] != "confirmed":
                return False
            if self._different_actor(detail):
                continue
            if detail["spent"] >= self.spent:
                return False  # the same objective progress after a restart
            used += 1
        return used < self.daily_limit

    def _wallet(self, image):
        if self.reader.scene(image) != "todo" or not refill_button(image):
            return None
        words = self.reader.words(image, 1028, 18, 1141, 62, .83, 2.5)
        if len(words) != 1:
            return None
        balance = re.fullmatch(r"(0|[1-9][0-9]{0,2})/240\+?", words[0][0])
        role = _role(self.session.task, image)
        if balance and int(balance[1]) <= 240 and role and self.role in (None, role):
            return role, int(balance[1])
        return None

    def _progress(self, image):
        if (self.reader.scene(image) != "roam" or self.reader.activity_step(image) != ()
                or self.reader.finished_task(image) != () or _role(self.session.task, image) != self.role):
            return None
        activity = [int(s) for s, x, y in self.reader.words(image, 149, 483, 327, 570, .83, 2.5)
                    if 205 <= x <= 285 and 528 <= y <= 559 and re.fullmatch(r"0|[1-9][0-9]?", s)]
        if len(activity) != 1 or any(self.reader.collected(image, tier) != (tier <= activity[0])
                                     for tier in (20, 40, 60, 80)):
            return None
        return daily_remaining(self.reader.words(image, 320, 180, 954, 576, .83, 2.5))

    def prepare(self, flow, view):
        """Return the verified list or stop with no new battle."""
        self._require_permission()
        self.role, start = self._stable(self._wallet, "未确认历练精力及当前角色。")
        if start < view.energy or self.day != _day_start():
            raise RewardsError("精力或游戏日已变化，未使用稳定剂。")
        self._check_pending("roam")
        self._click(244, 160)

        def on_roam(frame):
            if self.reader.scene(frame) == "roam" and _role(self.session.task, frame) == self.role:
                return True
            return None

        self._stable(on_roam, "未确认原角色的城中漫游。")
        self._collect_roam_rows()
        full, _ = self._collect_tiers()
        if full:
            self._note("城中漫游已达 100，停止补充精力。")
            return None
        if self.objective_claimed:
            self._note("精力任务已领取，停止补充精力。")
            return None
        remaining = self._stable(self._progress, "未核实城中漫游的精力消耗任务，未使用稳定剂。")
        budget = self.energy.budget
        self.spent = _TARGET - remaining
        # A confirmed bill survives a restart even when the previous bottle
        # left enough stamina to enter another battle without a refill.
        stale = any(row["kind"] == "training" and row["resolution"] == "confirmed"
                    and row["archived_ts"] >= self.day and row["detail"].get("daily_role") == mask_uid(self.role)
                    and not self._battle_reflected(row) for row in self.ledger.snapshot().archives)
        if stale or self.spent < self.prior_spending + budget.confirmed_points:
            raise RewardsError("日常精力进度未刷新，未进入下场历练或使用稳定剂。")
        self.prior_spending = self.spent - budget.confirmed_points
        if remaining <= budget.unit:
            budget.multiplier = "1x"  # same fallback as a final single funded by the run budget
        view = flow.goto_list()
        if view.energy < start or self.day != _day_start():
            raise RewardsError("精力或游戏日已变化，未使用稳定剂。")
        if view.energy < budget.unit:
            if not self.refill(view.energy):
                return None
            previous = view.energy
            view = flow.goto_list()
            if not previous + STABILIZER_ENERGY <= view.energy <= previous + STABILIZER_ENERGY + 1:
                raise RewardsError("补充后的历练余额未确认，未进入下一场。")
        return view

    def _checked_click(self, point, verify, *, reference_size=(WIDTH, HEIGHT)):
        self._check()
        geometry = geometry_of(self._last_frame)
        x, y = map_reference_point(*point, reference_size, geometry)

        def recheck():
            image = self._capture()
            if geometry_of(image) != geometry or self.day != _day_start():
                raise RewardsError("窗口或游戏日已变化，已停止操作。")
            self._check()
            return verify(image)

        if not click_task_relative(self.session.task, x, y, recheck=recheck):
            raise RewardsError("精力补充界面已变化，未点击。")

    def _dialog(self, image):
        """Bind every recognised dialog frame to the role that opened it."""
        offer = _offer(self.reader, image)
        if offer is not None and _role(self.session.task, image) != self.role:
            raise RewardsError("无法确认补充界面的当前角色，未继续操作。")
        return offer

    def _open(self, available):
        wallet = self._stable(self._wallet, "未确认当前精力和补充入口。")
        if wallet != (self.role, available):
            raise RewardsError("历练余额或角色变化，未打开精力补充。")
        self._checked_click(_PLUS, lambda frame: self._wallet(frame) == wallet)
        return self._stable(self._dialog, "未确认精力补充界面。")

    def _close(self, offer=None):
        if offer and offer.cancel:
            def cancel_only(image):
                current = self._dialog(image)
                return bool(current and current.cancel == offer.cancel)

            self._checked_click(offer.cancel, cancel_only)
        else:
            self._press(keybindings.key_for("back"))
        return self._stable(self._wallet, "退出精力补充后未确认原角色和余额。")[1]

    def _pause_stamp(self):
        clock = clock_of(self.session.task)
        return clock, clock.pause_serial if clock else 0, getattr(self.session, "foreground_waits", 0)

    def _recheck_offer(self, image, offer):
        """Disk writes and a pause can both outlive the hovered quote."""
        def unchanged(frame):
            if geometry_of(frame) != geometry_of(image):
                raise RewardsError("记录写入期间补充界面发生变化，未确认。")
            current = self._dialog(frame)
            if current != offer:
                if current and current.bottles == offer.bottles and not current.confirm:
                    raise _BeforePressVeto("记录写入期间补充界面发生变化，未确认。")
                raise RewardsError("记录写入期间补充界面发生变化，未确认。")
            return None if timing_paused(self.session.task) else True

        if self.session.stopped():
            raise _BeforePressVeto(STOPPED_MESSAGE, code="stopped")
        if self.day != _day_start():
            raise _BeforePressVeto("游戏日已变化，未确认补充。")
        self._check()
        waits = self._pause_stamp()
        paused = unchanged(self._capture()) is None
        self._check()  # foreground() can itself wait after the final OCR
        if self.session.stopped():
            raise _BeforePressVeto(STOPPED_MESSAGE, code="stopped")
        if paused or waits != self._pause_stamp():
            waits = self._pause_stamp()
            self._stable(unchanged, "暂停恢复后未确认原稳定剂选项。")
            self._check()
            if waits != self._pause_stamp():
                raise RewardsError("暂停恢复后未确认原稳定剂选项。")
        if self.day != _day_start():
            raise _BeforePressVeto("游戏日已变化，未确认补充。")
        return waits

    def _veto_owned(self, image, offer):
        """Do not infer the current role from an earlier frame or a masked UID."""
        if (type(self) is not DailyStabilizer or timing_paused(self.session.task)
                or not self.session.foreground()):
            return False
        frame = self._capture()
        current = self._dialog(frame)
        return bool(geometry_of(frame) == geometry_of(image) and current
                    and current.bottles == offer.bottles and self.session.foreground())

    def _send(self, offer, plan):
        """Stage once and bind any quantity check to that original dispatch."""
        dispatch = followup_guard = None

        def recheck(image):
            nonlocal dispatch, followup_guard
            if (self._dialog(image) != offer or not self._within_limit()
                    or type(offer.balance) is not int or offer.balance != plan.energy_before):
                raise RewardsError("稳定剂选项、数量、角色或日期已变化，未点击确认。")
            self._check()
            role, session, task = self.role, self.session, self.session.task
            ledger, energy, spent = self.ledger, self.energy, self.spent
            budget, limit = energy.budget, energy.stabilizer_max
            daily_limit, authorized = self.daily_limit, self._authorized
            used, budget_state = energy.stabilizers_used, vars(budget).copy()
            veto = verified_stamp = None

            def prepare():
                return ledger.begin(
                    _KIND, task="AutoDailyTask",
                    detail={"bottles": plan.bottles_before, "energy": plan.energy_before,
                            "spent": spent, "role": mask_uid(role), **self._actor_fields()},
                    expected={"bottles": plan.expected_bottles_after, "energy": plan.expected_energy},
                )

            def require_owner():
                self._require_permission()
                if (self.role != role or self.session is not session or session.task is not task
                        or self.ledger is not ledger or self.energy is not energy or self.spent != spent
                        or energy.pending_use is not plan or energy.budget is not budget or budget.pending is not None
                        or energy.allow_energy_use is not True or energy.queue is not False
                        or type(energy.stabilizer_max) is not int or energy.stabilizer_max != limit
                        or type(self.daily_limit) is not int or self.daily_limit != daily_limit
                        or self._authorized is not authorized
                        or energy.stabilizers_used != used or vars(budget) != budget_state):
                    raise RewardsError("稳定剂选项、数量、角色或日期已变化，未点击确认。")

            def verified():
                nonlocal veto, verified_stamp
                require_owner()
                try:
                    verified_stamp = self._recheck_offer(image, offer)
                except _BeforePressVeto as exc:
                    require_owner()
                    before = self._pause_stamp(), session.stopped()
                    if (timing_paused(task) or not self._veto_owned(image, offer)
                            or timing_paused(task) or before != (self._pause_stamp(), session.stopped())):
                        raise
                    require_owner()
                    veto = exc
                    return False
                require_owner()
                return True

            dispatch = ledger.stage_stabilizer(prepare, verified)
            if not dispatch:
                raise veto or PendingChargeError("未保存稳定剂发送记录。")

            # The quantity dialog, when present, belongs to this dispatch.
            # Keep the same owner, pause history and ledger revision for it.
            def before_press():
                require_owner()
                if self.day != _day_start() or timing_paused(task):
                    raise RewardsError("窗口或游戏日已变化，已停止操作。")
                self._check()
                require_owner()
                if (session.stopped() or timing_paused(task) or self.day != _day_start()
                        or verified_stamp != self._pause_stamp()
                        or geometry_of(self._last_frame) != geometry_of(image)):
                    raise RewardsError("窗口或游戏日已变化，已停止操作。")
                dispatch.before_press()

            followup_guard = before_press
            before_press()

        self._checked_click(offer.confirm, recheck)
        return dispatch, followup_guard

    def _receipt(self, plan, followup_guard=None):
        # Some versions go straight to a receipt. A quantity page may only
        # extend this live request, never a resumed or unrecognized one.
        can_confirm = followup_guard is not None and self._read_refill is not None
        can_dismiss = can_confirm

        def followup(image):
            page = self._read_refill(resize_reference(image))
            if page.followup_point is None:
                return None
            if (_role(self.session.task, image) != self.role or self.day != _day_start()
                    or (page.page == "amount" and (
                        type(page.owned) is not int or page.owned != plan.bottles_before
                        or type(page.energy) is not int or page.energy != plan.energy_before))):
                raise RewardsError("未确认原角色的稳定剂数量或精力，保留待核记录。")
            return page

        def read(image):
            nonlocal can_confirm, can_dismiss
            dialog = self._dialog(image)
            if dialog is not None:
                if dialog.bottles == plan.expected_bottles_after:
                    can_confirm = False
                    return dialog
                if (dialog.bottles != plan.bottles_before or dialog.balance != plan.energy_before
                        or not dialog.confirm):
                    can_confirm = can_dismiss = False
                return None
            if can_confirm or can_dismiss:
                page = followup(image)
                if page and page.page == "amount":
                    return page if can_confirm else None
                can_confirm = False
                if page and can_dismiss:
                    return page
                can_dismiss = False
            return self._wallet(image)

        def recheck(image):
            if self._dialog(image) is not None or followup(image) != state:
                raise RewardsError("稳定剂复核页已变化，未继续操作。")
            followup_guard()

        reason = "未确认稳定剂扣除，保留待核记录，不重试。"
        state = self._stable(read, reason)
        while isinstance(state, RefillView):
            # At most one quantity confirmation and one receipt dismissal.
            can_confirm = False
            if state.page == "obtained":
                can_dismiss = False
            self._checked_click(state.followup_point, recheck, reference_size=REFERENCE_SIZE)
            state = self._stable(read, reason)
        if isinstance(state, Offer):
            count = state.bottles
        else:
            _, balance = state
            if not plan.min_energy_after <= balance <= plan.max_energy_after:
                raise RewardsError("补充后的精力变化异常，不重试。")
            # If the game dismissed the dialog, re-open only to read inventory.
            state = self._open(balance)
            count = state.bottles
        return StabilizerReceipt(count, self._close(state))

    def refill(self, available):
        """Use one regular bottle after a verified daily deficit; return on the list."""
        budget = self.energy.budget
        if (not self.role or not self.energy.allow_energy_use or self.energy.queue
                or self.energy.stabilizers_used >= self.energy.stabilizer_max
                or self.energy.pending_use or type(available) is not int or not 0 <= available < budget.unit
                or not self._within_limit()
                or budget.preview(available + STABILIZER_ENERGY) is None):
            return False
        offer = self._open(available)
        if not offer.confirm or type(offer.balance) is not int or offer.balance != available:
            self._close(offer)
            self._note("未确认可用的背包稳定剂，未购买或使用。")
            return False
        step = self.energy.next_step(available, offer.bottles, entered=True)
        if step.action != USE_STABILIZER:
            self._close(offer)
            return False
        ledger = self.ledger
        dispatch, followup_guard = self._send(offer, step.use)
        receipt = self._receipt(step.use, followup_guard)
        self.energy.confirm_stabilizer(receipt)
        if self.ledger is not ledger or not dispatch.settle():
            raise RewardsError("稳定剂回执无法入账，请核对。", code="pending_review")
        self._note(f"背包稳定剂减少 1 瓶，精力 {available} → {receipt.energy_after}。")
        return True
