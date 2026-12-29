"""角色名录、头像识别与技能图标读取（供内置自动循环与角色方案使用）。

头像特征与技能图标轮廓保存在 ``assets/axis/silver_heads.npz`` /
``silver_skill_icons.npz``。头像匹配阈值、裁剪位置与技能图标判定按当前标定值，
不新增未经实测的阈值；识别不确定或素材缺失一律返回 ``None``，由调用方保守停手。
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from .model import EMPTY

ASSET_DIR = Path(__file__).resolve().parents[2] / 'assets' / 'axis'
HEADS_FILE = 'silver_heads.npz'
ICONS_FILE = 'silver_skill_icons.npz'

# 20 位可识别角色：角色编号 -> (显示名, 别名, 皮肤标题)
# 皮肤键统一为 ``10<rid><3 位皮肤序号>``，与头像特征键一致。
_ROLE_ROWS = (
    ('1001', '侦探', ('雾宁', '主角', 'detective', 'muninn', 'munin', 'huginn', 'detective-muninn'), ('侦探',)),
    ('1002', '海基', ('haiji',), ('侦探',)),
    ('1003', '法索', ('firtho',), ('医生',)),
    ('1004', '阿芙', ('alf',), ('女仆',)),
    ('1005', '格林', ('grimm',), ('记者',)),
    ('1006', '劳伦', ('lorin',), ('警长',)),
    ('1007', '尔阁', ('argos',), ('酒保',)),
    ('1008', '边沁', ('bentham',), ('秘书',)),
    ('1009', '咯噔队长', ('咯噔', 'captain-kaboom', 'captain kaboom'), ('维修工',)),
    ('1010', '蓝舌', ('skink',), ('军师',)),
    ('1011', '考狄莱', ('cordelia',), ('坏学生',)),
    ('1013', '梭闪', ('susan',), ('信使',)),
    ('1014', '菲斯', ('feys',), ('招待',)),
    ('1016', '古科', ('gucia',), ('学徒',)),
    ('1501', '灰姑娘', ('厄什栗', 'cinderella'), ('灰姑娘', '魔法一夜', '新任助手')),
    ('1502', '库拉蒂', ('gratia',), ('骑士',)),
    ('1503', '雷可司', ('rex',), ('督察',)),
    ('1504', '红蔷薇', ('red-rose', 'red rose'), ('舞者',)),
    ('1505', '馨西亚二世', ('馨西亚', 'cynthia', 'cynthia-ii', 'cynthia ii'), ('千金',)),
    ('1507', '摩戈', ('morgane',), ('守墓人',)),
    ('1509', '汀思黎', ('汀思梨', 'tinsley'), ('优等生',)),
)

ROLES = {}
SKINS = {}
_ALIASES = {}
for _rid, _name, _aliases, _skin_titles in _ROLE_ROWS:
    _skins = {
        f'10{_rid}{index:03d}': title
        for index, title in enumerate(_skin_titles)
    }
    ROLES[_rid] = {'id': _rid, 'name': _name, 'aliases': _aliases, 'skins': _skins}
    SKINS.update(_skins)
    for _alias in (_name, *_aliases):
        _ALIASES[_alias.casefold()] = _name


def canonical(name):
    """Return the canonical display name for a known alias, else stripped input."""
    if not isinstance(name, str):
        return name
    text = name.strip()
    return _ALIASES.get(text.casefold(), text)


def role_id(name):
    canonical_name = canonical(name)
    for rid, info in ROLES.items():
        if info['name'] == canonical_name:
            return rid
    return None


def role_info(name):
    rid = role_id(name)
    return ROLES.get(rid) if rid else None


def skin_title(skin_id):
    return SKINS.get(skin_id)


def builtin_titles():
    """Every selectable built-in rule key: role and per-skin rows."""
    found = {}
    for info in ROLES.values():
        name = info['name']
        found[name] = f'{name} · 全部皮肤'
        for title in info['skins'].values():
            found[f'{name} · {title}'] = f'{name} · {title}'
    return found


BUILTINS = builtin_titles()


# --------------------------------------------------------------------------
# Offline feature loading

def _imread_bytes(path):
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
        return cv2.imdecode(data, cv2.IMREAD_UNCHANGED) if data.size else None
    except (OSError, ValueError, cv2.error):
        return None


@lru_cache(maxsize=4)
def _heads(directory):
    path = Path(directory) / HEADS_FILE
    try:
        with np.load(path, allow_pickle=False) as archive:
            return {key: archive[key] for key in archive.files}
    except (OSError, ValueError, EOFError):
        return {}


@lru_cache(maxsize=4)
def _icon_bank(directory):
    path = Path(directory) / ICONS_FILE
    try:
        with np.load(path, allow_pickle=False) as archive:
            return {key: cv2.resize(archive[key], (38, 38), interpolation=cv2.INTER_AREA)
                    for key in archive.files}
    except (OSError, ValueError, EOFError, cv2.error):
        return {}


# --------------------------------------------------------------------------
# Portrait matching

def portrait_hint(crop, *, runtime=False, asset_dir=None):
    """Rank known skins for a 43x42 portrait crop; return ``(rid, skin_id)`` or None."""
    if (not isinstance(crop, np.ndarray) or crop.shape != (43, 42, 3)
            or crop.dtype != np.uint8 or crop.std() < 10):
        return None
    heads = _heads(str(asset_dir or ASSET_DIR))
    if not heads:
        return None
    variants = [cv2.resize(crop, (width, width + 1), interpolation=cv2.INTER_AREA)
                for width in (21, 23)]
    scores = []
    for rid, info in ROLES.items():
        for skin_id in info['skins']:
            reference = heads.get(skin_id)
            if reference is None or reference.shape != (15, 15, 3) or reference.dtype != np.uint8:
                return None
            best = -2.
            for small in variants:
                _, correlation, _, (x, y) = cv2.minMaxLoc(
                    cv2.matchTemplate(small, reference, cv2.TM_CCOEFF_NORMED))
                delta = cv2.absdiff(small[y:y + 15, x:x + 15], reference).mean()
                best = max(best, correlation - delta / 255)
            scores.append((best, rid, skin_id))
    if len(scores) < 2:
        return None
    first, second = sorted(scores, reverse=True)[:2]
    threshold, margin = (.56, .12) if runtime else (.46, .10)
    if first[0] < threshold or first[0] - second[0] < margin:
        return None
    return first[1], first[2]


# 720p portrait slot centers (top, left, bottom, right).
CENTRES = ((130, 534), (78, 606), (149, 659), (196, 589))


def _small(frame):
    if (isinstance(frame, np.ndarray) and frame.shape == (720, 1280, 3)
            and frame.dtype == np.uint8):
        return frame
    try:
        from .resources import prepare
        return prepare(frame)
    except Exception:
        return None


def read_portraits(frame, *, runtime=True, asset_dir=None):
    """Return ``((rid, skin_id) or None, ...)`` for the four wheel slots."""
    small = _small(frame)
    if small is None:
        return (None, None, None, None)
    found = []
    for x, y in CENTRES:
        hit = None
        for radius in (21, 17, 15):
            crop = small[y - radius:y + radius + 1, x - radius:x + radius]
            if crop.shape[:2] != (2 * radius + 1, 2 * radius):
                continue
            hit = portrait_hint(cv2.resize(crop, (42, 43), interpolation=cv2.INTER_CUBIC),
                                runtime=runtime, asset_dir=asset_dir)
            if hit:
                break
        found.append(hit)
    return tuple(found)


def read_enhanced_team(frame):
    """Read the wheel with local templates first and full-roster portrait hints second.

    Only the four existing template characters are matched against wheel PNGs;
    unknown slots fall back to the offline portrait features.  Any slot still
    unconfirmed stays ``None`` so callers fail closed; unreadable wheel keeps the
    wheel adapter's explanation.
    """
    from . import team_wheel
    reading = team_wheel.read_team(frame)
    members = list(reading.members or ())
    if len(members) != 4:
        return reading
    if any(name is None for name in members):
        hints = read_portraits(frame)
        for index, hit in enumerate(hints):
            if members[index] is None and hit and hit[0] in ROLES:
                members[index] = ROLES[hit[0]]['name']
    members = tuple(canonical(name) if name else None for name in members)
    problem = reading.problem
    if problem and any(members):
        problem = ''
    return team_wheel.TeamReading(members=members, active=reading.active, problem=problem)


def lineup_check(axis, reading):
    """Return ``(status, message)`` for an observed lineup.

    ``status`` is ``'ok'``, ``'unconfirmed'`` (wheel hidden/unreadable or a
    slot could not be recognized — often temporary during ultimate
    animations) or ``'mismatch'`` (a readable character differs).
    """
    if reading.problem:
        return 'unconfirmed', reading.problem
    members = tuple(reading.members or ())
    declared = [(index, name) for index, name in enumerate(axis.team, 1) if name != EMPTY]
    if not declared:
        return 'ok', ''
    for slot, name in declared:
        observed = members[slot - 1] if 0 < slot <= len(members) else None
        if not observed:
            return 'unconfirmed', (
                f'认不出游戏里 {slot} 号位当前是谁（轴里写的是「{name}」），'
                '确认不了队伍，先别照着按')
        wanted = canonical(name)
        seen = canonical(observed)
        if wanted != seen:
            return 'mismatch', (
                f'{slot} 号位是{seen}，轴里写的是「{name}」，'
                '和这套轴不一样，先核对队伍，别照着按')
    return 'ok', ''


def lineup_problem(axis, reading):
    """Explain why the observed lineup does not match; empty when it does."""
    return lineup_check(axis, reading)[1]


# --------------------------------------------------------------------------
# Skill icon readings

_RING_BAND = (16, 29)
_RING_SAT = 110
_RING_SHARE = .72
_DIST = np.hypot(*np.ogrid[-37:38, -37:38])
_BAND = (_DIST >= _RING_BAND[0]) & (_DIST < _RING_BAND[1])
_OUTER = (_DIST >= 31) & (_DIST <= 36)
_CENTRE = _DIST <= 13
_Y_RING, _X_RING = np.ogrid[-37:38, -37:38]
_QUARTERS = tuple(_BAND & (i * _Y_RING > 0) & (j * _X_RING > 0)
                  for i in (-1, 1) for j in (-1, 1))


def _ring_ready(small, x, y):
    patch = small[y - 37:y + 38, x - 37:x + 38]
    if patch.shape != (75, 75, 3):
        return False
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    lit = (hsv[..., 1] >= _RING_SAT) & (hsv[..., 2] >= 60)
    share = lit[_BAND].mean()
    return bool(share >= _RING_SHARE and share - lit[_OUTER].mean() >= .30
                and share - lit[_CENTRE].mean() >= .12
                and all(lit[q].mean() >= .48 for q in _QUARTERS))


def skill_icon_lit(frame, role, key, *, use_ring=False, asset_dir=None):
    """Return whether a role's E/Q icon is lit, or ``None`` when uncalibrated/missing."""
    if key not in ('E', 'Q'):
        return None
    small = _small(frame)
    rid = role_id(role)
    if small is None or rid is None:
        return None
    bank = _icon_bank(str(asset_dir or ASSET_DIR))
    template = bank.get(rid + ('2' if key == 'E' else '3'))
    if template is None or template.shape != (38, 38):
        return None
    x, y = (1202, 589) if key == 'E' else (1130, 651)
    patch = cv2.cvtColor(small[y - 22:y + 22, x - 22:x + 22], cv2.COLOR_BGR2GRAY)
    if patch.shape != (44, 44):
        return None
    _, score, _, (u, v) = cv2.minMaxLoc(cv2.matchTemplate(patch, template, cv2.TM_CCOEFF_NORMED))
    if score < .56:
        return bool(use_ring and _ring_ready(small, x, y))
    glyph = patch[v:v + 38, u:u + 38]
    if glyph.shape != template.shape:
        return None
    return bool(np.mean(glyph[template > 180] > 180) > .52)


__all__ = [
    'ASSET_DIR', 'BUILTINS', 'CENTRES', 'ICONS_FILE', 'HEADS_FILE', 'ROLES', 'SKINS',
    'builtin_titles', 'canonical', 'lineup_check', 'lineup_problem', 'portrait_hint',
    'read_enhanced_team', 'read_portraits', 'role_id', 'role_info', 'skin_title',
    'skill_icon_lit',
]
