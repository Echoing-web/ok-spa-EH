"""Read-only team-wheel recognition for the axis reminder and later auto assist.

The adapter is deliberately small: it reads the four fixed wheel slots from a
normalized 1920x1080 battle frame with the real upstream templates and the
upstream measured thresholds.  It never clicks or sends keys, and it never
guesses an unrecognized slot.  Missing templates, an unsupported frame, a
hidden/switching wheel, or a character without a wheel template all come back
as an explained failure instead of a silent pass.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from src.frame_geometry import FrameGeometryError, client_area

from .model import EMPTY

logger = logging.getLogger(__name__)

WHEEL_DIR = Path(__file__).resolve().parent / 'wheel'
TAGS_FILE = 'sp_auto_wheel_tags_1920x1080_0_0.png'

REFERENCE_SIZE = (1920, 1080)
MIN_SIZE = (1280, 720)
MAX_SIZE = (3840, 2160)
ASPECT_DENOMINATOR = 200

# Upstream measured 1920x1080 positions (top-left of the 28x28 number tags).
TAGS = {1: (172, 816), 2: (94, 924), 3: (198, 999), 4: (270, 899)}
TAG_SIZE = 28
TAG_DRIFT = 8
TAG_SEEN = 0.75
TAG_GONE = 0.60
DISC = (209, 894, 27)  # 中间圆盘中心与半径（1080p）

# (name, center x, center y, half box, mask bottom-left keycap)
WHEEL_SLOTS = (
    ('active', 196, 800, 34, False),
    ('slot2', 118, 902, 30, True),
    ('slot3', 222, 982, 30, True),
    ('slot4', 296, 882, 30, True),
)
TEMPLATE_SIZES = (54, 60, 68)
MIN_SCORE = 0.85
MIN_MARGIN = 0.08
CIRCLE_RADIUS = 0.42

ZH_BY_SLUG = {
    'detective-muninn': '侦探',
    'tinsley': '汀思黎',
    'cynthia-ii': '馨西亚二世',
    'firtho': '法索',
}
IDENTIFIED_TEXT = '侦探、汀思黎、馨西亚二世、法索'
_ALIASES = {
    'detective-muninn': ('detective-muninn', 'detective', '侦探', '雾宁', '海基', '主角',
                         'muninn', 'munin', 'huginn'),
    'tinsley': ('tinsley', '汀思黎', '汀思梨'),
    'cynthia-ii': ('cynthia-ii', 'cynthia ii', 'cynthia', '馨西亚二世', '馨西亚'),
    'firtho': ('firtho', '法索'),
}


def _key(text):
    return ' '.join(str(text).split()).casefold()


_ALIAS_TO_SLUG = {_key(alias): slug for slug, aliases in _ALIASES.items() for alias in aliases}


class _AssetsUnavailable(Exception):
    pass


class _FrameProblem(Exception):
    pass


@dataclass(frozen=True)
class TeamReading:
    """One frame's team reading; ``problem`` stops guidance with its reason."""

    members: tuple[str | None, ...] = ()
    problem: str = ''
    active: int | None = None  # 当前亮起编号的槽位（1..4）；只有轮盘清晰时才有值


def resolve_identified(name):
    """Return the canonical zh name for one of the four identifiable characters."""
    slug = _ALIAS_TO_SLUG.get(_key(name))
    return ZH_BY_SLUG.get(slug) if slug else None


def _imread(path, *, unchanged=False):
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
        if data.size == 0:
            return None
        return cv2.imdecode(data, cv2.IMREAD_UNCHANGED if unchanged else cv2.IMREAD_COLOR)
    except (OSError, ValueError, cv2.error):
        return None


@lru_cache(maxsize=4)
def _load_assets(directory):
    """Load the upstream tag sheet and four avatars, cached per directory."""
    base = Path(directory)
    sheet = _imread(base / TAGS_FILE, unchanged=True)
    if sheet is None or sheet.shape != (TAG_SIZE, TAG_SIZE * 4, 4):
        raise _AssetsUnavailable('队伍角标模板')
    tags = {
        slot: (
            sheet[:, (slot - 1) * TAG_SIZE:slot * TAG_SIZE, 0].copy(),
            sheet[:, (slot - 1) * TAG_SIZE:slot * TAG_SIZE, 3].copy(),
        )
        for slot in TAGS
    }
    templates = {}
    for slug in ZH_BY_SLUG:
        img = _imread(base / f'{slug}.png')
        if img is None or img.ndim != 3 or img.shape[2] < 3 or min(img.shape[:2]) < 10:
            raise _AssetsUnavailable(f'队伍轮盘头像模板 {slug}.png')
        templates[slug] = img[:, :, :3]
    banks = {
        size: {
            slug: cv2.resize(img, (size, size), interpolation=cv2.INTER_AREA)
            for slug, img in templates.items()
        }
        for size in TEMPLATE_SIZES
    }
    return tags, banks, len(templates)


def _check_size(width, height):
    if (width < MIN_SIZE[0] or height < MIN_SIZE[1]
            or width > MAX_SIZE[0] or height > MAX_SIZE[1]):
        return False
    return ASPECT_DENOMINATOR * abs(REFERENCE_SIZE[1] * width - REFERENCE_SIZE[0] * height) <= REFERENCE_SIZE[0] * height


def _normalize(frame):
    if (not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] < 3
            or frame.dtype != np.uint8 or frame.size == 0):
        raise _FrameProblem('看不清战斗画面，确认不了游戏里当前的队伍，先别照着按')
    try:
        area = client_area(frame)
    except FrameGeometryError:
        raise _FrameProblem('看不清战斗画面（尺寸或比例不支持），确认不了游戏里当前的队伍，先别照着按')
    height, width = area.shape[:2]
    if not _check_size(width, height):
        raise _FrameProblem(
            f'游戏画面 {width}×{height} 不支持队伍轮盘识别（需 16:9、1280×720 至 3840×2160），'
            '确认不了游戏里当前的队伍，先别照着按')
    img = np.ascontiguousarray(area[:, :, :3])
    if (width, height) == REFERENCE_SIZE:
        return img
    if width > REFERENCE_SIZE[0]:
        out = cv2.resize(img, REFERENCE_SIZE, interpolation=cv2.INTER_AREA)
        sigma = 0.5 * min(1.0, width / REFERENCE_SIZE[0] - 1.0)
        if sigma > 0:
            out = cv2.GaussianBlur(out, (0, 0), sigma)
        return out
    return cv2.resize(img, REFERENCE_SIZE, interpolation=cv2.INTER_CUBIC)


def normalize_frame(frame):
    """Validate a live frame and normalize its 16:9 client area to 1920x1080."""
    return _normalize(frame)


def _tag_score(img, slot, tag, mask):
    x, y = TAGS[slot]
    area = cv2.cvtColor(
        img[y - TAG_DRIFT:y + TAG_SIZE + TAG_DRIFT, x - TAG_DRIFT:x + TAG_SIZE + TAG_DRIFT, :3],
        cv2.COLOR_BGR2GRAY)
    found = cv2.matchTemplate(area, tag, cv2.TM_CCOEFF_NORMED, mask=mask)
    return float(np.where(np.isfinite(found), found, -1.0).max())


def wheel_active(img, tags):
    """Return the active slot (1..4) when the wheel is clearly visible, else None."""
    scores = {slot: _tag_score(img, slot, *tags[slot]) for slot in range(1, 5)}
    gone = [slot for slot, value in scores.items() if value < TAG_GONE]
    if len(gone) != 1 or any(value < TAG_SEEN for slot, value in scores.items() if slot != gone[0]):
        return None
    return gone[0]


@lru_cache(maxsize=32)
def _circle_mask(size, nokey):
    yy, xx = np.ogrid[:size, :size]
    center = (size - 1) / 2.0
    mask = ((xx - center) ** 2 + (yy - center) ** 2) <= (size * CIRCLE_RADIUS) ** 2
    if nokey:
        mask &= ~((xx < size * 0.36) & (yy > size * 0.60))
    return mask.astype(np.uint8) * 255


def _unique_assign(candidates_by_cell, *, min_score):
    pairs = []
    for idx, scores in enumerate(candidates_by_cell):
        for slug, score in scores.items():
            if score >= min_score:
                pairs.append((float(score), idx, slug))
    pairs.sort(reverse=True)
    assigned = {}
    used = set()
    for score, idx, slug in pairs:
        if idx in assigned or slug in used:
            continue
        others = [value for key, value in candidates_by_cell[idx].items() if key != slug]
        second = max(others) if others else 0.0
        assigned[idx] = (slug, score, second)
        used.add(slug)
        if len(assigned) == len(candidates_by_cell):
            break
    return assigned


def _recognize_slugs(img, banks):
    template_count = len(banks[TEMPLATE_SIZES[0]])
    candidates = []
    for _, cx, cy, half, nokey in WHEEL_SLOTS:
        hw = half + 8
        patch = img[max(0, cy - hw):min(REFERENCE_SIZE[1], cy + hw),
                    max(0, cx - hw):min(REFERENCE_SIZE[0], cx + hw)]
        if patch.size == 0:
            candidates.append({})
            continue
        black_rows = patch.max(axis=(1, 2)) == 0
        if black_rows.any() and int(np.argmax(black_rows)) < 48:
            candidates.append({})
            continue
        scores = {}
        for slug in banks[TEMPLATE_SIZES[0]]:
            best = -1.0
            for size in TEMPLATE_SIZES:
                if patch.shape[0] < size or patch.shape[1] < size:
                    continue
                found = cv2.matchTemplate(
                    patch, banks[size][slug], cv2.TM_CCOEFF_NORMED, mask=_circle_mask(size, nokey))
                value = float(np.where(np.isfinite(found), found, -1.0).max())
                if value > best:
                    best = value
            scores[slug] = best
        candidates.append(scores)
    assigned = _unique_assign(candidates, min_score=MIN_SCORE)
    members = []
    for idx in range(len(WHEEL_SLOTS)):
        match = assigned.get(idx)
        if match and (match[1] - match[2] >= MIN_MARGIN or template_count == 1):
            members.append(match[0])
        else:
            members.append(None)
    return tuple(members)


def read_team(frame):
    """Read the four wheel slots; problems are returned, never raised to callers."""
    try:
        img = _normalize(frame)
    except _FrameProblem as error:
        return TeamReading(problem=str(error))
    return read_normalized(img)


def read_normalized(img):
    """Read a normalized 1920x1080 battle frame (assets + wheel + four avatars)."""
    try:
        tags, banks, _ = _load_assets(str(WHEEL_DIR))
    except _AssetsUnavailable as error:
        return TeamReading(problem=(
            f'缺少队伍轮盘识别素材（{error}），确认不了游戏里当前的队伍，先别照着按'))
    except Exception:
        logger.warning('axis team wheel assets could not be loaded', exc_info=True)
        return TeamReading(problem='缺少队伍轮盘识别素材，确认不了游戏里当前的队伍，先别照着按')
    try:
        active_slot = wheel_active(img, tags)
        if active_slot is None:
            return TeamReading(problem=(
                '战斗画面里看不清队伍轮盘（可能被挡住、不在场或正在切换），'
                '确认不了游戏里当前的队伍，先别照着按'))
        slugs = _recognize_slugs(img, banks)
    except Exception:
        logger.warning('axis team wheel recognition failed', exc_info=True)
        return TeamReading(problem='队伍轮盘识别出错，确认不了游戏里当前的队伍，先别照着按')
    members = tuple(ZH_BY_SLUG.get(slug) if slug else None for slug in slugs)
    if not any(members):
        return TeamReading(members=members, problem=(
            '战斗画面里认出了队伍轮盘，但认不出上面的角色，确认不了游戏里当前的队伍，先别照着按'))
    return TeamReading(members=members, problem='', active=active_slot)


def charged(img):
    """中间圆盘是否已攒满（金色）；``img`` 须为归一化 1920x1080 画面。

    阈值沿用上游 team_wheel.charged 实测（满 47～117，没满最多 14）。
    """
    x, y, r = DISC
    patch = img[y - r:y + r + 1, x - r:x + r + 1, :3].astype(np.float32)
    if patch.shape[:2] != (2 * r + 1, 2 * r + 1):
        return False
    yy, xx = np.ogrid[-r:r + 1, -r:r + 1]
    inside = yy * yy + xx * xx <= r * r
    blue, green, red = (float(patch[..., i][inside].mean()) for i in range(3))
    return bool(red - blue >= 35 and .6 <= green / max(red, 1.) <= .93)


def lineup_problem(axis, reading):
    """Explain why the observed lineup does not match; empty when it does.

    Only the four characters with real wheel templates can be confirmed.  Any
    declared slot that is unrecognized, or whose axis name is outside those
    four, stops guidance instead of being ignored.
    """
    if reading.problem:
        return reading.problem
    members = tuple(reading.members or ())
    declared = [(index, name) for index, name in enumerate(axis.team, 1) if name != EMPTY]
    if not declared:
        return ''
    for slot, name in declared:
        observed = members[slot - 1] if 0 < slot <= len(members) else None
        if not observed:
            return (f'认不出游戏里 {slot} 号位当前是谁（轴里写的是「{name}」），'
                    '确认不了队伍，先别照着按')
        wanted = resolve_identified(name)
        if wanted is None:
            return (f'{slot} 号位是{observed}，轴里写的是「{name}」，'
                    f'对不上（目前轮盘头像只能确认{IDENTIFIED_TEXT}），先核对队伍，别照着按')
        if wanted != observed:
            return (f'{slot} 号位是{observed}，轴里写的是「{name}」，'
                    '和这套轴不一样，先核对队伍，别照着按')
    return ''


__all__ = [
    'TeamReading', 'WHEEL_DIR', 'WHEEL_SLOTS', 'TAGS', 'TAG_SIZE', 'TAG_DRIFT',
    'TAG_SEEN', 'TAG_GONE', 'TEMPLATE_SIZES', 'MIN_SCORE', 'MIN_MARGIN',
    'CIRCLE_RADIUS', 'REFERENCE_SIZE', 'MIN_SIZE', 'MAX_SIZE', 'ZH_BY_SLUG',
    'IDENTIFIED_TEXT', 'DISC', 'resolve_identified', 'read_team',
    'read_normalized', 'normalize_frame', 'charged', 'lineup_problem', 'wheel_active',
]
