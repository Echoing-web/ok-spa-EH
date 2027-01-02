"""Conservative readings for the optional daily activity and mail pages.

The activity page (城中大事) is read from visible Chinese labels.  Its former
separate 开幕签到 and 十四日推演 pages are one page in the current client: the
same 待领取 label marks every claimable reward there.  Only an explicit
「待领取」 in the reward grid offers a click target; already claimed, future
（待签到 / 明日可领） and unrecognized cards never do.  The 待签到 label is only
a waiting marker, never a claim button.

The mailbox has no reliable OCR label on its Esc-menu envelope shortcut, and
its greyed-out "领取全部" is still read by OCR as actionable.  Mailbox
navigation and button state therefore use small grayscale crops calibrated
against real 1920x1080 frames.  A template must be the unique sufficiently
strong match in its expected region; additionally the claim-all tone has to
agree with the matched state and with a bright per-mail indicator remaining
after all-mail claims.  Otherwise the reading is unknown and no input is
authorized.  The runner still captures fresh frames and asks for stable
agreement before clicking.
"""
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
import re

import cv2
import numpy as np

from src.daily_rewards_reader import HEIGHT, RewardsReader, WIDTH, gray
from src.image_io import safe_imread

ACTIVITY_TITLE = "城中大事"
ACTIVITY_READY = "待领取"
ACTIVITY_DONE = ("已领取", "已签到")
ACTIVITY_WAITING = ("待签到", "明日可领")
ACTIVITY_STATES = (ACTIVITY_READY, *ACTIVITY_DONE, *ACTIVITY_WAITING)

_TEMPLATE_DIR = Path(__file__).resolve().parent.parent / "assets" / "daily" / "templates"
_MAIL_TEMPLATES = {
    "mail_anchor": "sp_auto_mail_anchor_1920x1080_107_46.png",
    "mail_footer": "sp_auto_mail_footer_1920x1080_114_962.png",
    "all_text": "sp_auto_all_text_1920x1080_333_966.png",
    "all_off": "sp_auto_all_off_1920x1080_333_966.png",
    "all_dim": "sp_auto_all_dim_1920x1080_337_967.png",
    "single_on": "sp_auto_single_on_1920x1080_1658_968.png",
    "rep_title": "sp_auto_rep_title_1920x1080_108_51.png",
    "rep_current": "sp_auto_rep_current_1920x1080_106_147.png",
    "rep_tick": "sp_auto_rep_tick_1920x1080_1742_687.png",
    "rep_entry": "sp_auto_rep_entry_1920x1080_935_266.png",
    "achievement_title": "sp_auto_achievement_title_1920x1080_108_51.png",
    "achievement_total": "sp_auto_achievement_total_1920x1080_125_943.png",
    "achievement_entry": "sp_auto_achievement_entry_1920x1080_1442_413.png",
    "menu_arrow": "sp_auto_menu_arrow_1920x1080_226_503.png",
    "sign_anchor": "sp_auto_sign_anchor_1920x1080_1700_168.png",
    "sign_entry": "sp_auto_sign_entry_1920x1080_81_307.png",
    "sign_ready": "sp_auto_sign_ready_1920x1080_968_924.png",
    "sign_done": "sp_auto_sign_done_1920x1080_973_922.png",
    "sign_wait": "sp_auto_sign_wait_1920x1080_1165_922.png",
    "events_anchor": "sp_auto_events_anchor_1920x1080_107_49.png",
    "events_entry": "sp_auto_events_entry_1920x1080_407_466.png",
    "calendar": "sp_auto_calendar_1920x1080_1613_211.png",
    "calendar_ready": "sp_auto_calendar_ready_1920x1080_1534_560.png",
    "calendar_done": "sp_auto_calendar_done_1920x1080_1534_560.png",
    "calendar_wait": "sp_auto_calendar_wait_1920x1080_1036_831.png",
    "calendar_menu": "sp_auto_calendar_menu_1920x1080_78_196.png",
}

OPENING_CELLS = (.325, .424, .526, .627, .728, .829, .930)
OPENING_DAY_STATES = ("待领取", "已领取", "待签到", "明日可领")
REWARD_OVERLAY = ("已获得", "获得物品")
MONTHLY_DAYS_REGION = (800, 262, 1140, 345)
MONTHLY_BUTTON_REGION = (870, 815, 1050, 885)
MONTHLY_CLAIM_POINT = (960, 850)
MONTHLY_CLOSE_POINT = (960, 910)
MONTHLY_BLOCKED = ("续订", "续费", "购买", "充值", "支付", "确认")
ACHIEVEMENT_FORBIDDEN = ("商城", "破幕", "购买", "消耗", "确认", "取消")
ACHIEVEMENT_CLAIM_ALL = ("全部领取", "一键领取")

# 城区探索 (district exploration milestones/chests).  These OCR regions are
# converted from the 1280x720 flow to the project's 1920x1080
# canonical space.  They are deliberately prompt/region based: no live-game
# capture has confirmed the chest ready-state highlight yet, so a missing or
# ambiguous reading must stop instead of clicking.
EXPLORATION_HEADER_REGION = (55, 18, 310, 105)
EXPLORATION_DISTRICTS_REGION = (40, 115, 390, 970)
EXPLORATION_SUBDISTRICTS_REGION = (385, 115, 1840, 455)
EXPLORATION_OVERVIEW_REGION = (45, 120, 225, 200)
EXPLORATION_CHEST_REGION = (105, 760, 835, 1055)
EXPLORATION_MENU_REGION = (200, 380, 1750, 790)
EXPLORATION_CLAIM_PROMPTS = ("待领取", "可领取")
EXPLORATION_DONE_PROMPTS = ("已领取", "已开启", "已领取奖励")
EXPLORATION_DISTRICTS = ("莫戈街", "四冠街", "白日大道")
EXPLORATION_SUBDISTRICTS = ("临河区", "福荣区", "丰草区", "桥前区")
EXPLORATION_FORBIDDEN = ("商城", "购买", "充值", "支付", "扣费", "消耗", "价格")

# Single envelope shortcut in the top bar of the Esc menu: 1920x1080 crop.
MAIL_ENTRY_TEMPLATE = (
    Path(__file__).resolve().parent.parent
    / "assets" / "daily" / "mail_entry_1920x1080.png"
)
MAIL_ENTRY_THRESHOLD = .86
MAIL_ENTRY_BOX = (.7109, .2639, .7735, .3403)  # x1, y1, x2, y2 as frame fractions


@lru_cache(maxsize=8)
def _mail_entry_template(width, height):
    raw = safe_imread(MAIL_ENTRY_TEMPLATE, cv2.IMREAD_GRAYSCALE)
    if raw is None or raw.size == 0 or width <= 0 or height <= 0:
        return None
    tw = max(1, round(raw.shape[1] * width / 1920))
    th = max(1, round(raw.shape[0] * height / 1080))
    if (tw, th) == (raw.shape[1], raw.shape[0]):
        return np.ascontiguousarray(raw)
    return cv2.resize(raw, (tw, th), interpolation=cv2.INTER_AREA)


@lru_cache(maxsize=64)
def _template(key, width, height):
    raw = safe_imread(_TEMPLATE_DIR / _MAIL_TEMPLATES[key], cv2.IMREAD_GRAYSCALE)
    if raw is None or raw.size == 0 or min(raw.shape) < 4 or width <= 0 or height <= 0:
        return None
    tw = max(1, round(raw.shape[1] * width / 1920))
    th = max(1, round(raw.shape[0] * height / 1080))
    if (tw, th) == (raw.shape[1], raw.shape[0]):
        return np.ascontiguousarray(raw)
    template = cv2.resize(raw, (tw, th), interpolation=cv2.INTER_AREA)
    return template if min(template.shape) >= 4 else None


def _region(values, width, height):
    """Convert a canonical 1920x1080 region to clipped frame pixels."""
    x1, y1, x2, y2 = values
    return (max(0, round(x1 * width / 1920)), max(0, round(y1 * height / 1080)),
            min(width, round(x2 * width / 1920)), min(height, round(y2 * height / 1080)))


def template_point(image, key, region, threshold, mirror=False):
    """Return a unique template centre inside ``region``, otherwise ``None``.

    A second non-overlapping peak above the same threshold makes the reading
    ambiguous and therefore unusable for either a click or a state decision.
    ``mirror=True`` matches the left-pointing template against a flipped frame
    (used for the right-side next-page arrow) and maps the point back.
    """
    if image is None or getattr(image, "ndim", 0) not in (2, 3):
        return None
    height, width = image.shape[:2]
    template = _template(key, width, height)
    if template is None:
        return None
    th, tw = template.shape
    x1, y1, x2, y2 = _region(region, width, height)
    full_gray = gray(image)
    if mirror:
        full_gray = full_gray[:, ::-1]
    roi = full_gray[y1:y2, x1:x2]
    if roi.shape[0] < th or roi.shape[1] < tw:
        return None
    scores = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED)
    scores = np.nan_to_num(scores, nan=-1.0, posinf=-1.0, neginf=-1.0)
    covered = np.zeros(scores.shape, dtype=bool)
    peak = None
    for flat in np.argsort(scores.ravel())[::-1]:
        if float(scores.flat[flat]) < threshold:
            break
        y, x = np.unravel_index(int(flat), scores.shape)
        if covered[y, x]:
            continue
        if peak is not None:
            return None
        peak = (x, y)
        covered[
            max(0, y - th // 2):min(scores.shape[0], y + th // 2 + 1),
            max(0, x - tw // 2):min(scores.shape[1], x + tw // 2 + 1),
        ] = True
    if peak is None:
        return None
    x, y = peak
    cx = round(x1 + x + tw / 2)
    cy = round(y1 + y + th / 2)
    if mirror:
        cx = width - 1 - round(x1 + x + tw // 2)
    return (cx, cy)


def _hit(image, key, region, threshold):
    return template_point(image, key, region, threshold) is not None


def mail_entry_point(image):
    """Return the envelope shortcut centre in the Esc menu, or ``None``.

    The template is matched in grayscale over a narrow top-bar region. A
    missing asset, a weak peak, a ROI too small for the template, or a second
    non-overlapping peak above the same threshold all fail closed.
    """
    if image is None or getattr(image, "ndim", 0) not in (2, 3):
        return None
    height, width = image.shape[:2]
    template = _mail_entry_template(width, height)
    if template is None:
        return None
    th, tw = template.shape
    x1 = max(0, round(width * MAIL_ENTRY_BOX[0]))
    y1 = max(0, round(height * MAIL_ENTRY_BOX[1]))
    x2 = min(width, round(width * MAIL_ENTRY_BOX[2]))
    y2 = min(height, round(height * MAIL_ENTRY_BOX[3]))
    roi = gray(image)[y1:y2, x1:x2]
    if roi.shape[0] < th or roi.shape[1] < tw:
        return None
    scores = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED)
    scores = np.nan_to_num(scores, nan=-1.0, posinf=-1.0, neginf=-1.0)
    covered = np.zeros(scores.shape, dtype=bool)
    peak = None
    for flat in np.argsort(scores.ravel())[::-1]:
        if float(scores.flat[flat]) < MAIL_ENTRY_THRESHOLD:
            break
        y, x = np.unravel_index(int(flat), scores.shape)
        if covered[y, x]:
            continue
        if peak is not None:
            return None
        peak = (x, y)
        covered[
            max(0, y - th // 2):min(scores.shape[0], y + th // 2 + 1),
            max(0, x - tw // 2):min(scores.shape[1], x + tw // 2 + 1),
        ] = True
    if peak is None:
        return None
    x, y = peak
    return (round(x1 + x + tw / 2), round(y1 + y + th / 2))


def same_activity_cell(a, b):
    return abs(a[0] - b[0]) <= 24 and abs(a[1] - b[1]) <= 24


def _scaled_point(width, height, x, y):
    return (round(x * width / 1920), round(y * height / 1080))


def words_1920(reader, image, region, threshold=.75, scale=1.0):
    """OCR one canonical 1920x1080 region and return ``(text, x, y)`` in 1920 coords."""
    height, width = image.shape[:2]
    x1, y1, x2, y2 = _region(region, width, height)
    rows = reader.words(image, x1, y1, x2, y2, threshold=threshold, scale=scale)
    return [
        (text, round(x * 1920 / width), round(y * 1080 / height))
        for text, x, y in rows
    ]


def button_state(image, x, y):
    """Return ready/grey/unknown from the background on both sides of a button."""
    height, width = image.shape[:2]
    px = round(x * width / 1920)
    py = round(y * height / 1080)
    if not (round(80 * width / 1920) <= px < round(1840 * width / 1920)
            and round(14 * height / 1080) <= py < round(1066 * height / 1080)):
        return "unknown"
    half = max(1, round(10 * height / 1080))
    span = max(1, round(16 * width / 1920))
    sides = []
    for offset in (x - 76, x + 60):
        left = round(offset * width / 1920)
        part = image[max(0, py - half):py + half, max(0, left):left + span, :3]
        if part.size == 0:
            return "unknown"
        sides.append(part.mean(axis=(0, 1)))
    if all(float(color.mean()) > 160 for color in sides):
        return "ready"
    if all(float(color.mean()) < 92 and float(color.max() - color.min()) < 25
           for color in sides):
        return "grey"
    return "unknown"


@dataclass(frozen=True)
class MonthlySnapshot:
    kind: str
    days: str = ""
    point: tuple[int, int] | None = None
    label: str = ""


@dataclass(frozen=True)
class ReputationSnapshot:
    kind: str
    level: int | None = None
    selected: int | None = None
    lower: int | None = None
    claim_point: tuple[int, int] | None = None
    lower_point: tuple[int, int] | None = None


@dataclass(frozen=True)
class AchievementSnapshot:
    kind: str
    point: tuple[int, int] | None = None
    label: str = ""


@dataclass(frozen=True)
class ExplorationSnapshot:
    """Conservative 城区探索 chest reading.

    ``ready_points`` contains only OCR targets whose visible prompt explicitly
    says claimable.  ``done_points`` records explicit already-claimed prompts.
    No prompt, conflicting prompts or duplicated overlapping targets classify
    the page as ``unknown`` and never authorize a click.
    """

    kind: str
    ready_points: tuple[tuple[int, int], ...] = field(default=(), compare=False)
    done_points: tuple[tuple[int, int], ...] = field(default=(), compare=False)
    labels: tuple[str, ...] = ()

    @property
    def point(self):
        return self.ready_points[0] if self.ready_points else None


def _activity_cells(labels):
    """Group identical done labels only when every pair fits the same cell."""
    cells = []
    for text, x, y in labels:
        point = (x, y)
        nearby = [
            (name, points) for name, points in cells
            if (text in ACTIVITY_DONE or name in ACTIVITY_DONE)
            and any(same_activity_cell(point, other) for other in points)
        ]
        if not nearby:
            cells.append((text, [point]))
            continue
        name, points = nearby[0]
        if (len(nearby) != 1 or text != name
                or not all(same_activity_cell(point, other) for other in points)):
            return None
        points.append(point)
    return cells


@dataclass(frozen=True)
class ActivitySnapshot:
    """A stable-looking activity-page reading; ``unknown`` never authorizes input.

    ``states`` carries only the ordered label texts, so harmless OCR jitter in
    pixel positions cannot prevent two frames from agreeing.  ``ready_points``
    and ``done_cells`` are excluded from equality. Preserve all OCR centres in
    each done cell so grouping cannot widen the tolerance for a receipt.
    """

    kind: str
    ready_points: tuple[tuple[int, int], ...] = field(default=(), compare=False)
    states: tuple[str, ...] = ()
    done_cells: tuple[tuple[tuple[int, int], ...], ...] = field(default=(), compare=False)


@dataclass(frozen=True)
class MailSnapshot:
    """Mailbox state.  ``ready`` is the only value that offers a click target."""

    kind: str
    point: tuple[int, int] | None = None
    label: str = ""


class DailyExtrasReader(RewardsReader):
    """Read the activity page by OCR and the mailbox by calibrated visual evidence."""

    def __init__(self, task=None, templates=None, templates_path=None, *,
                 exploration_claim_prompts=None, exploration_done_prompts=None,
                 exploration_districts=None, exploration_subdistricts=None):
        kwargs = {"task": task, "templates": templates}
        if templates_path is not None:
            kwargs["templates_path"] = templates_path
        super().__init__(**kwargs)
        config = getattr(task, "config", None)
        if not isinstance(config, dict):
            config = {}

        def _prompts(explicit, key, default):
            value = explicit if explicit is not None else config.get(key, default)
            if isinstance(value, str):
                value = [item.strip() for item in value.replace("，", ",").split(",")]
            if not isinstance(value, (list, tuple)):
                value = default
            return tuple(str(item).strip() for item in value if str(item).strip())

        self.exploration_claim_prompts = _prompts(
            exploration_claim_prompts, "Exploration Claim Prompts", EXPLORATION_CLAIM_PROMPTS)
        self.exploration_done_prompts = _prompts(
            exploration_done_prompts, "Exploration Done Prompts", EXPLORATION_DONE_PROMPTS)
        self.exploration_districts = _prompts(
            exploration_districts, "Exploration Districts", EXPLORATION_DISTRICTS)
        self.exploration_subdistricts = _prompts(
            exploration_subdistricts, "Exploration Subdistricts", EXPLORATION_SUBDISTRICTS)

    def full_rows(self, image):
        return self.words(image, 0, 0, WIDTH, HEIGHT, .76, 1.0)

    @staticmethod
    def _opening_header(rows):
        title = [row for row in rows if row[0] == ACTIVITY_TITLE
                 and row[1] <= .24 * WIDTH and row[2] <= .14 * HEIGHT]
        sign = [row for row in rows if row[0] == "开幕签到"
                and .88 * WIDTH < row[1] < .96 * WIDTH
                and .15 * HEIGHT < row[2] < .20 * HEIGHT]
        return len(title) == 1 and len(sign) == 1

    def signin(self, image):
        """Read 开幕签到 only when the dedicated header and seven-day grid agree."""
        rows = self.full_rows(image)
        if any(text in REWARD_OVERLAY for text, _, _ in rows):
            return None
        if not self._opening_header(rows):
            return None
        digits = sorted(
            ((text, x, y) for text, x, y in rows
             if text in tuple(f"{day:02}" for day in range(1, 8))
             and .50 * HEIGHT < y < .63 * HEIGHT
             and .26 * WIDTH < x < .98 * WIDTH),
            key=lambda item: item[1],
        )
        foot = [row for row in rows if row[0] in OPENING_DAY_STATES
                and .82 * HEIGHT < row[2] < .93 * HEIGHT
                and .26 * WIDTH < row[1] < .98 * WIDTH]
        if len(digits) != 7 or len(foot) != 7:
            return ActivitySnapshot("unknown")
        states = []
        for day, (digit, x, _) in enumerate(digits, 1):
            if digit != f"{day:02}" or abs(x - OPENING_CELLS[day - 1] * WIDTH) > .035 * WIDTH:
                return ActivitySnapshot("unknown")
            labels = [text for text, fx, _ in foot
                      if abs(fx - x) <= .038 * WIDTH]
            if len(labels) != 1 or labels[0] not in ("待领取", "已领取", "待签到"):
                return ActivitySnapshot("unknown")
            tomorrow = [text for text, fx, _ in rows if text == "明日可领"
                        and abs(fx - x) <= .038 * WIDTH]
            if tomorrow and labels[0] != "待签到":
                return ActivitySnapshot("unknown")
            states.append(labels[0])
        if states.count("待领取") > 1:
            return ActivitySnapshot("unknown")
        phase = 0
        for state in states:
            next_phase = {"已领取": 0, "待领取": 1, "待签到": 2}[state]
            if next_phase < phase:
                return ActivitySnapshot("unknown")
            phase = next_phase
        if "待领取" in states:
            day = states.index("待领取") + 1
            point = (round(OPENING_CELLS[day - 1] * WIDTH),
                     round(772 * HEIGHT / 1080))
            return ActivitySnapshot("ready", ready_points=(point,), states=tuple(states))
        kind = ("waiting" if "待签到" in states else
                "done" if "已领取" in states else "unknown")
        return ActivitySnapshot(kind, states=tuple(states))

    def _activity_from_rows(self, rows):
        if not any(text == ACTIVITY_TITLE and x <= 350 and y <= 100
                   for text, x, y in rows):
            return None
        labels = sorted(
            ((text, x, y) for text, x, y in rows
             if text in ACTIVITY_STATES and 640 <= x <= 1260 and 240 <= y <= 700),
            key=lambda item: (item[2], item[1]),
        )
        ready = [(x, y) for text, x, y in labels if text == ACTIVITY_READY]
        cells = _activity_cells(labels)
        if cells is None or any(abs(x - other_x) <= 30 and abs(y - other_y) <= 30
                                for index, (x, y) in enumerate(ready)
                                for other_x, other_y in ready[index + 1:]):
            return ActivitySnapshot("unknown", states=tuple(text for text, _, _ in labels))
        states = tuple(text for text, _ in cells)
        done = tuple(tuple(points) for text, points in cells if text in ACTIVITY_DONE)
        if not ready:
            if any(text in ACTIVITY_WAITING for text in states):
                kind = "waiting"
            elif any(text in ACTIVITY_DONE for text in states):
                kind = "done"
            else:
                kind = "unknown"
            return ActivitySnapshot(kind, states=states, done_cells=done)
        return ActivitySnapshot("ready", ready_points=tuple(ready), states=states, done_cells=done)

    def activity(self, image):
        """Return an activity-page snapshot, or ``None`` when this is not that page.

        The title must sit in the top-left header of the 城中大事 page (the
        same wording is also an Esc-menu entry elsewhere, so coordinates are
        required).  Reward labels are read only from the right-hand reward
        grid.  Every explicit 待领取 label there is a target, in reading
        order; duplicated/overlapping targets make the whole reading unknown.
        """
        return self._activity_from_rows(self.full_rows(image))

    def forecast(self, image):
        """Read only the 十四日推演 layout; the opening sign-in page is excluded."""
        rows = self.full_rows(image)
        if self._opening_header(rows):
            return None
        return self._activity_from_rows(rows)

    def monthly(self, image):
        """Read the small monthly-card popup from its two text regions."""
        days_rows = words_1920(self, image, MONTHLY_DAYS_REGION, threshold=.75)
        days_text = "".join(text for text, _, _ in days_rows)
        if "剩余天数" not in days_text:
            return None
        digits = "".join(char for char in days_text if char.isdigit())
        button_rows = words_1920(self, image, MONTHLY_BUTTON_REGION, threshold=.75)
        button_text = "".join(text for text, _, _ in button_rows)
        if any(term in days_text + button_text for term in MONTHLY_BLOCKED):
            return MonthlySnapshot("unknown")
        if not digits:
            return MonthlySnapshot("unknown")
        height, width = image.shape[:2]
        if button_text == "点击领取":
            return MonthlySnapshot("claim", days=digits,
                                   point=_scaled_point(width, height, *MONTHLY_CLAIM_POINT),
                                   label=button_text)
        if "点击空白区域关闭" in button_text or ("点击" in button_text
                                              and "空白" in button_text
                                              and "关闭" in button_text):
            return MonthlySnapshot("close", days=digits,
                                   point=_scaled_point(width, height, *MONTHLY_CLOSE_POINT),
                                   label=button_text)
        return MonthlySnapshot("unknown", days=digits)

    def _level_1920(self, image, region):
        rows = words_1920(self, image, region, threshold=.75)
        if len(rows) == 1 and re.fullmatch(r"[1-9][0-9]{0,2}", rows[0][0]):
            return int(rows[0][0])
        return None

    def menu_state(self, image):
        """Classify the Esc menu as first page, second page or unknown."""
        if not self.is_menu(gray(image)):
            return None
        back = template_point(image, "menu_arrow", (214, 490, 268, 544), .85)
        entry = template_point(image, "achievement_entry", (1420, 398, 1514, 510), .85)
        if back is not None and entry is not None:
            return "second"
        rep = template_point(image, "rep_entry", (914, 251, 1006, 300), .85)
        nxt = template_point(image, "menu_arrow", (214, 490, 268, 544), .85, mirror=True)
        if rep is not None or nxt is not None:
            return "first"
        return "unknown"

    def menu_back_point(self, image):
        if not self.is_menu(gray(image)):
            return None
        return template_point(image, "menu_arrow", (214, 490, 268, 544), .85)

    def menu_next_point(self, image):
        if not self.is_menu(gray(image)):
            return None
        return template_point(image, "menu_arrow", (214, 490, 268, 544), .85, mirror=True)

    def menu_achievement_point(self, image):
        if not self.is_menu(gray(image)):
            return None
        return template_point(image, "achievement_entry", (1420, 398, 1514, 510), .85)

    def menu_reputation_point(self, image):
        if not self.is_menu(gray(image)):
            return None
        if template_point(image, "rep_entry", (914, 251, 1006, 300), .85) is None:
            return None
        height, width = image.shape[:2]
        return _scaled_point(width, height, 960, 210)

    def signin_switch_point(self, image):
        """Entry on the forecast page that switches to the opening sign-in view."""
        return template_point(image, "sign_entry", (46, 221, 332, 362), .84)

    def forecast_switch_point(self, image):
        """Entry on the opening sign-in view that switches to the forecast view."""
        return template_point(image, "calendar_menu", (47, 161, 318, 246), .82)

    def reputation(self, image):
        """Read 履迹 reputation page state and at most one lower level."""
        if template_point(image, "rep_title", (94, 37, 183, 96), .82) is None:
            return None
        if template_point(image, "rep_current", (89, 133, 260, 183), .82) is None:
            return ReputationSnapshot("unknown")
        level = self._level_1920(image, (103, 177, 206, 249))
        selected = self._level_1920(image, (1734, 552, 1864, 655))
        rows = words_1920(self, image, (1380, 960, 1700, 1020), threshold=.75)
        if not level or not selected or len(rows) != 1:
            return ReputationSnapshot("unknown")
        label = rows[0][0]
        if label == "未达到该等级" and selected > level:
            return ReputationSnapshot("locked", level=level, selected=selected)
        if selected > level:
            return ReputationSnapshot("unknown")
        state = button_state(image, 1540, 990)
        if label == "已领取" and state == "grey":
            kind = "done"
            claim = None
        elif label in ("领取", "一键领取") and state == "ready":
            kind = "ready"
            height, width = image.shape[:2]
            claim = _scaled_point(width, height, 1540, 990)
        else:
            return ReputationSnapshot("unknown")
        lower = lower_point = None
        for y in (698, 758, 818, 878):
            if template_point(image, "rep_tick", (1734, y - 17, 1770, y + 17), .84):
                continue
            number = self._level_1920(image, (1765, y - 28, 1836, y + 28))
            if number and number < selected:
                lower = number
                height, width = image.shape[:2]
                lower_point = _scaled_point(width, height, 1798, y)
                break
        return ReputationSnapshot(kind, level=level, selected=selected,
                                  lower=lower, claim_point=claim,
                                  lower_point=lower_point)

    def _achievement_words(self, image):
        result = []
        height, width = image.shape[:2]
        for x, y in ((0, 440), (760, 440), (760, 0)):
            for text, cx, cy in words_1920(
                    self, image, (x, y, x + 1160, y + 640), threshold=.75):
                if (cx >= 960) == bool(x) and (cy >= 540) == bool(y):
                    result.append((text, cx, cy))
        return tuple(result)

    def achievement(self, image):
        """Read the 成就 overview claim-all button or explicit gone/grey state."""
        if template_point(image, "achievement_title", (94, 37, 183, 96), .82) is None:
            return None
        if template_point(image, "achievement_total", (102, 920, 249, 986), .82) is None:
            return AchievementSnapshot("unknown")
        words = self._achievement_words(image)
        forbidden = {"商城", "破幕", "购买", "消耗", "确认", "取消"}
        if any(text and any(term in text for term in forbidden) for text, _, _ in words):
            return AchievementSnapshot("unknown")
        if not any(text == "达成总数" and x < 288 and y > 864 for text, x, y in words):
            return AchievementSnapshot("unknown")
        buttons = [row for row in words if "领取" in row[0]]
        if not buttons:
            return AchievementSnapshot("done", label="gone")
        if len(buttons) != 1 or buttons[0][0] not in ACHIEVEMENT_CLAIM_ALL:
            return AchievementSnapshot("unknown")
        text, x, y = buttons[0]
        if any(other is not buttons[0] and other[0]
               and abs(other[1] - x) < 170 and abs(other[2] - y) < 40
               for other in words):
            return AchievementSnapshot("unknown")
        state = button_state(image, x, y)
        if state == "grey":
            return AchievementSnapshot("done", label="grey")
        if state != "ready":
            return AchievementSnapshot("unknown")
        local = words_1920(self, image, (x - 160, y - 30, x + 160, y + 30), threshold=.75)
        if len(local) != 1 or local[0][0] != text:
            return AchievementSnapshot("unknown")
        height, width = image.shape[:2]
        return AchievementSnapshot("ready", point=_scaled_point(width, height, x, y), label=text)

    def _exploration_forbidden(self, rows):
        return any(term in text for text, _, _ in rows for term in EXPLORATION_FORBIDDEN)

    def exploration_page(self, image):
        """Classify 城区探索 as ``overview``, ``inner``, ``unknown`` or ``None``.

        The page header must be a unique visible 城区探索 label.  The districts
        list identifies the overview and 进度总览 identifies a subdistrict chest
        page.  A header without either marker is reported as unknown so the
        runner stops instead of treating it as some other page.
        """
        header = words_1920(self, image, EXPLORATION_HEADER_REGION, threshold=.75)
        if not any(text == "城区探索" for text, _, _ in header):
            return None
        if self._exploration_forbidden(header):
            return "unknown"
        inner = words_1920(self, image, EXPLORATION_OVERVIEW_REGION, threshold=.75)
        if any("进度总览" in text for text, _, _ in inner):
            return "inner" if not self._exploration_forbidden(inner) else "unknown"
        districts = words_1920(self, image, EXPLORATION_DISTRICTS_REGION, threshold=.75)
        if any(any(name in text for name in self.exploration_districts)
               for text, _, _ in districts):
            return "overview" if not self._exploration_forbidden(districts) else "unknown"
        return "unknown"

    def exploration(self, image):
        """Read explicit 城区探索 chest prompts on the current inner page."""
        if self.exploration_page(image) != "inner":
            return None
        rows = words_1920(self, image, EXPLORATION_CHEST_REGION, threshold=.75)
        if self._exploration_forbidden(rows):
            return ExplorationSnapshot("unknown")
        ready, done, labels = [], [], []
        for text, x, y in rows:
            claim = any(prompt in text for prompt in self.exploration_claim_prompts)
            finished = any(prompt in text for prompt in self.exploration_done_prompts)
            if claim and finished:
                return ExplorationSnapshot("unknown")
            if claim:
                ready.append((x, y))
                labels.append(text)
            elif finished:
                done.append((x, y))
                labels.append(text)
        if not labels:
            return ExplorationSnapshot("unknown")
        for index, point in enumerate(ready):
            if any(same_activity_cell(point, other) for other in ready[index + 1:]):
                return ExplorationSnapshot("unknown")
            if any(same_activity_cell(point, other) for other in done):
                return ExplorationSnapshot("unknown")
        if ready:
            return ExplorationSnapshot("ready", ready_points=tuple(ready),
                                       done_points=tuple(done), labels=tuple(labels))
        # Collapse duplicate OCR boxes for the same already-claimed prompt.
        unique_done = []
        for point in done:
            if not any(same_activity_cell(point, other) for other in unique_done):
                unique_done.append(point)
        return ExplorationSnapshot("done", done_points=tuple(unique_done),
                                   labels=tuple(labels))

    def menu_exploration_point(self, image):
        """Locate the unique 城区探索 tile on the Esc menu's second page."""
        if not self.is_menu(gray(image)):
            return None
        rows = words_1920(self, image, EXPLORATION_MENU_REGION, threshold=.75)
        if self._exploration_forbidden(rows):
            return None
        hits = [(x, y) for text, x, y in rows if text == "城区探索"]
        if len(hits) != 1:
            return None
        height, width = image.shape[:2]
        return _scaled_point(width, height, *hits[0])

    def exploration_subdistrict_point(self, image):
        """Return the unique visible subdistrict card centre on the overview."""
        if self.exploration_page(image) != "overview":
            return None
        rows = words_1920(self, image, EXPLORATION_SUBDISTRICTS_REGION, threshold=.75)
        if self._exploration_forbidden(rows):
            return None
        hits = []
        for text, x, y in rows:
            names = [name for name in self.exploration_subdistricts if name in text]
            if len(names) == 1:
                hits.append((names[0], x, y))
            elif len(names) > 1:
                return None
        if len(hits) != 1:
            return None
        _, x, y = hits[0]
        height, width = image.shape[:2]
        return _scaled_point(width, height, x, y)

    def mail(self, image):
        """Read the mailbox from its header/footer templates and claim-all tone."""
        if not _hit(image, "mail_anchor", (48, 22, 222, 115), .88):
            return None
        if not _hit(image, "mail_footer", (79, 939, 251, 1026), .85):
            return None
        ready = template_point(image, "all_text", (286, 942, 476, 1025), .87)
        dim = template_point(image, "all_off", (286, 942, 476, 1025), .83)
        dim = dim or template_point(image, "all_dim", (291, 941, 461, 1024), .85)
        height, width = image.shape[:2]
        x1, y1, x2, y2 = _region((298, 965, 326, 999), width, height)
        if x2 <= x1 or y2 <= y1:
            return MailSnapshot("unknown")
        luminance = float(image[y1:y2, x1:x2, :3].mean())
        if ready is not None and dim is None and luminance > 160:
            return MailSnapshot("ready", point=ready, label="领取全部")
        if ready is None and dim is not None and luminance < 92:
            # A per-message claim control can remain bright after all-read only.
            if _hit(image, "single_on", (1540, 938, 1840, 1027), .87):
                return MailSnapshot("unknown")
            return MailSnapshot("done")
        return MailSnapshot("unknown")

    def menu_entry(self, image, kind):
        """Locate an unambiguous activity, mailbox or exploration menu entry.

        The real Esc menu labels the activity hub 城中大事.  Generic 活动 /
        活动中心 guesses could match an unrelated entry and are not accepted.
        """
        if kind == "exploration" and self.is_menu(gray(image)):
            return self.menu_exploration_point(image)
        if kind not in ("activity", "mail") or not self.is_menu(gray(image)):
            return None
        rows = self.full_rows(image)
        if kind == "activity":
            candidates = [
                (x, y) for text, x, y in rows
                if text == "城中大事" and 90 <= x <= 470 and 310 <= y <= 510
            ]
        else:
            return mail_entry_point(image)
        return candidates[0] if len(candidates) == 1 else None
