"""角色方案：按角色/外观设置化解与闪避规则，并可保存本机校准头像模板。

适配自上游 Els00Qan/ok-sp 的 ``combat_profiles.py``（AGPL-3.0）：只在本机保存
43x42 主控头像模板（不保存整帧截图），匹配不确定时沿用调用方原化解/闪避开关，
方案只允许关闭或保留，不改变编队。匹配顺序为本机校准模板 -> 指定外观 ->
角色通用规则。文件读写为原子写入，默认关闭。
"""
from __future__ import annotations

import base64
import json
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from . import roster
from .resources import prepare

FILE = 'axis_profiles.json'
DEFAULT_PATH = Path(__file__).resolve().parents[2] / 'configs' / FILE
PORTRAIT_SLICE = (slice(513, 556), slice(109, 151))
PORTRAIT_SHAPE = (43, 42, 3)
_RY, _RX = np.nonzero((np.abs(np.hypot(*np.ogrid[-27:28, -27:28]) - 25) < 1.8))
_RY, _RX = _RY - 27, _RX - 27

ACTIONS = {'all': '保留全部', 'guard': '仅化解', 'dodge': '仅闪避', 'none': '二者关闭'}
ALLOW = {'all': (True, True), 'guard': (True, False), 'dodge': (False, True), 'none': (False, False)}
ACTION_ALIASES = {
    'keep': 'all', 'guard_only': 'guard', 'dodge_only': 'dodge',
    'off': 'none', 'both_off': 'none',
}
MIN_SCORE = .90
MIN_MARGIN = .06
MAX_NAME = 32
MAX_TEMPLATES = 64
MAX_FILE = 2_000_000
_NAME_BAD = re.compile(r'[\x00-\x1f\x7f]')


def normalize_action(action):
    if isinstance(action, str):
        if action in ACTIONS:
            return action
        if action in ACTION_ALIASES:
            return ACTION_ALIASES[action]
        for key, title in ACTIONS.items():
            if action == title:
                return key
    raise ValueError('请选择有效的角色方案（保留全部/仅化解/仅闪避/二者关闭）')


def crop_portrait(small):
    """Crop the 43x42 active-portrait patch from a 1280x720 battle frame."""
    if (not isinstance(small, np.ndarray) or small.shape != (720, 1280, 3)
            or small.dtype != np.uint8):
        return None

    def rim(x, y):
        return (small[y + _RY, x + _RX].min(axis=1) > 154).mean()

    if rim(196, 589) > .43 and rim(130, 534) < .20:
        return small[568:611, 175:217].copy()
    return np.ascontiguousarray(small[PORTRAIT_SLICE].copy())


def similarity(first, second):
    """Conservative colour + luminance-structure similarity in [0, 1]."""
    if (not isinstance(first, np.ndarray) or not isinstance(second, np.ndarray)
            or first.shape != PORTRAIT_SHAPE or second.shape != PORTRAIT_SHAPE):
        return 0.
    x = first.astype(np.float32)
    y = second.astype(np.float32)
    colour = max(0., 1. - float(np.abs(x - y).mean() / 255.))
    gx = x[..., 0] * .114 + x[..., 1] * .587 + x[..., 2] * .299
    gy = y[..., 0] * .114 + y[..., 1] * .587 + y[..., 2] * .299
    dx = gx - gx.mean()
    dy = gy - gy.mean()
    denominator = float(np.sqrt((dx * dx).sum() * (dy * dy).sum()))
    correlation = colour if denominator < 1e-3 else max(0., float((dx * dy).sum() / denominator))
    return min(colour, correlation)


@dataclass(frozen=True)
class ProfileTemplate:
    name: str
    action: str
    image: np.ndarray

    def __repr__(self):
        return f'ProfileTemplate(name={self.name!r}, action={self.action!r})'


def _encode(image):
    ok, data = cv2.imencode('.png', image)
    if not ok:
        raise ValueError('头像编码失败')
    return base64.b64encode(data.tobytes()).decode('ascii')


def _decode(text):
    if not isinstance(text, str):
        return None
    try:
        raw = base64.b64decode(text, validate=True)
        image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    except Exception:
        return None
    if image is None or image.shape != PORTRAIT_SHAPE or image.dtype != np.uint8:
        return None
    return np.ascontiguousarray(image)


class ProfileStore:
    """Local character profile rules and calibrated portrait templates.

    Disabled by default.  ``filter_frame`` only turns the caller's guard/dodge
    switches off when a confident match selects a restrictive rule; unknown or
    ambiguous portraits leave the switches unchanged.
    """

    def __init__(self, path=None):
        self.path = Path(path) if path is not None else DEFAULT_PATH
        self._lock = threading.RLock()
        self._enabled = False
        self._profiles = []
        self._rules = {}
        self.problem = ''
        self.load()

    @property
    def enabled(self):
        with self._lock:
            return self._enabled

    @property
    def profiles(self):
        with self._lock:
            return tuple(self._profiles)

    @property
    def rules(self):
        with self._lock:
            return dict(self._rules)

    def load(self):
        enabled, profiles, rules = False, [], {}
        self.problem = ''
        path = self.path
        if path is not None and path.is_file():
            try:
                if path.stat().st_size > MAX_FILE:
                    raise ValueError('file too large')
                data = json.loads(path.read_text('utf-8'))
            except (OSError, ValueError, UnicodeError):
                data = None
                self.problem = '角色方案文件无法读取，已忽略并沿用当前开关'
            if isinstance(data, dict):
                try:
                    rules = self.import_rules(data.get('rules', {}))
                except ValueError:
                    self.problem = '角色方案规则无效，已忽略这些规则'
                    rules = {}
                if type(data.get('enabled')) is bool:
                    enabled = data['enabled']
                seen = set()
                rows = data.get('profiles')
                if isinstance(rows, list):
                    for row in rows:
                        if len(profiles) >= MAX_TEMPLATES:
                            break
                        if not isinstance(row, dict):
                            continue
                        name = row.get('name')
                        name = name.strip() if isinstance(name, str) else ''
                        if not name or len(name) > MAX_NAME or name in seen:
                            continue
                        try:
                            action = normalize_action(row.get('action', 'all'))
                        except ValueError:
                            continue
                        image = _decode(row.get('image'))
                        if image is None:
                            continue
                        profiles.append(ProfileTemplate(name, action, image))
                        seen.add(name)
        with self._lock:
            self._enabled = enabled
            self._profiles = profiles
            self._rules = rules
        return not self.problem

    def save(self):
        with self._lock:
            return self._write_locked()

    def _write_locked(self):
        path = self.path
        if path is None:
            return False
        try:
            rows = [{'name': item.name, 'action': item.action, 'image': _encode(item.image)}
                    for item in self._profiles]
            data = {'version': 2, 'enabled': self._enabled, 'profiles': rows, 'rules': self._rules}
            text = json.dumps(data, ensure_ascii=False, indent=2)
            if len(text.encode('utf-8')) > MAX_FILE:
                return False
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_name(path.name + '.tmp')
            temp.write_text(text, 'utf-8')
            os.replace(temp, path)
            self.problem = ''
        except (OSError, TypeError, ValueError):
            return False
        return True

    # ------------------------------------------------------------- rules
    def export_rules(self):
        with self._lock:
            return dict(self._rules)

    def import_rules(self, data, *, save=False):
        if not isinstance(data, dict):
            raise ValueError('角色方案必须是「角色/外观 -> 操作」的映射')
        rules = {}
        builtins = roster.BUILTINS
        for name, action in data.items():
            if not isinstance(name, str) or name not in builtins:
                raise ValueError('角色方案包含未知的角色、皮肤或操作')
            if not isinstance(action, str):
                raise ValueError('角色方案包含未知的角色、皮肤或操作')
            try:
                rules[name] = normalize_action(action)
            except ValueError:
                raise ValueError('角色方案包含未知的角色、皮肤或操作') from None
        if save:
            with self._lock:
                previous = self._rules
                self._rules = rules
                if not self._write_locked():
                    self._rules = previous
                    raise ValueError('角色方案保存失败，已保留原设置')
        return rules

    def set_rule(self, name, action, *, save=True):
        """Set one role/skin rule; ``action=None`` removes it."""
        if name not in roster.BUILTINS:
            raise ValueError('未知的角色或外观')
        rules = self.export_rules()
        if action is None or action == '':
            rules.pop(name, None)
        else:
            rules[name] = normalize_action(action)
        return self.import_rules(rules, save=save)

    def rule(self, name):
        with self._lock:
            return self._rules.get(name, '')

    def set_enabled(self, enabled, *, save=True):
        with self._lock:
            self._enabled = bool(enabled)
            if save:
                return self._write_locked()
            return True

    # --------------------------------------------------------- templates
    def add_template(self, name, action='all', image=None):
        clean = name.strip() if isinstance(name, str) else ''
        if not clean:
            raise ValueError('请输入角色名称')
        if len(clean) > MAX_NAME or _NAME_BAD.search(clean):
            raise ValueError('角色名称过长或包含控制字符')
        key = normalize_action(action)
        source = image
        if (isinstance(source, np.ndarray) and source.shape == (720, 1280, 3)
                and source.dtype == np.uint8):
            source = crop_portrait(source)
        if (not isinstance(source, np.ndarray) or source.shape != PORTRAIT_SHAPE
                or source.dtype != np.uint8):
            raise ValueError('请先截取有效的 43x42 主控头像')
        item = ProfileTemplate(clean, key, np.ascontiguousarray(source.copy()))
        with self._lock:
            rows = list(self._profiles)
            index = next((i for i, row in enumerate(rows) if row.name == clean), None)
            if index is None:
                if len(rows) >= MAX_TEMPLATES:
                    raise ValueError('校准模板数量已达上限')
                rows.append(item)
            else:
                rows[index] = item
            self._profiles = rows
            if not self._write_locked():
                raise ValueError('角色方案保存失败')
        return item

    def delete_template(self, name):
        with self._lock:
            rows = [row for row in self._profiles if row.name != name]
            if len(rows) == len(self._profiles):
                return False
            self._profiles = rows
            self._write_locked()
        return True

    def set_template_action(self, name, action):
        key = normalize_action(action)
        with self._lock:
            rows = []
            changed = False
            for row in self._profiles:
                if row.name == name:
                    rows.append(ProfileTemplate(row.name, key, row.image))
                    changed = True
                else:
                    rows.append(row)
            if not changed:
                return False
            self._profiles = rows
            self._write_locked()
        return True

    # ------------------------------------------------------------- filter
    def filter(self, small, guard, dodge):
        """Filter guard/dodge switches for one 1280x720 frame."""
        with self._lock:
            if not self._enabled or not (self._profiles or self._rules):
                return bool(guard), bool(dodge)
            rows = tuple(self._profiles)
            rules = dict(self._rules)
        if not isinstance(small, np.ndarray) or small.shape != (720, 1280, 3):
            return bool(guard), bool(dodge)
        crop = crop_portrait(small)
        if crop is None:
            return bool(guard), bool(dodge)
        action = 'all'
        ranked = sorted(((similarity(crop, row.image), row.action) for row in rows),
                        reverse=True, key=lambda item: item[0])
        if ranked and ranked[0][0] >= MIN_SCORE:
            if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < MIN_MARGIN:
                return bool(guard), bool(dodge)
            action = ranked[0][1]
        elif rules:
            hit = roster.portrait_hint(crop, runtime=True)
            if not hit:
                return bool(guard), bool(dodge)
            info = roster.ROLES.get(hit[0])
            if not info:
                return bool(guard), bool(dodge)
            title = info['name'] + ' · ' + info['skins'].get(hit[1], '')
            action = rules.get(title, rules.get(info['name'], 'all'))
        else:
            return bool(guard), bool(dodge)
        allow_guard, allow_dodge = ALLOW.get(action, (True, True))
        return bool(guard and allow_guard), bool(dodge and allow_dodge)

    def filter_frame(self, frame, guard, dodge):
        small = prepare(frame)
        if small is None:
            return bool(guard), bool(dodge)
        return self.filter(small, guard, dodge)

    def summary(self):
        if not self.enabled:
            return '未启用 · 保持当前化解/闪避设置'
        count = len(self._profiles)
        builtin = len(self._rules)
        if not count and not builtin:
            return '已启用 · 尚未设置角色方案，保持当前设置'
        return f'已启用 · {builtin} 条角色/外观规则，{count} 个本机模板'


__all__ = [
    'ACTIONS', 'ALLOW', 'ACTION_ALIASES', 'BUILTINS', 'DEFAULT_PATH', 'FILE',
    'MAX_TEMPLATES', 'MIN_MARGIN', 'MIN_SCORE', 'PORTRAIT_SHAPE', 'ProfileStore',
    'ProfileTemplate', 'crop_portrait', 'normalize_action', 'similarity',
]
