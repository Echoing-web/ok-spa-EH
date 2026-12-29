"""内置编队自动循环触发任务（实验，默认关闭）。

读取四人战斗轮盘：先用本机已有 4 个角色模板，再用离线头像特征补全其余角色；
只有整支四人编队连续两帧确认与所选内置编队一致后才开始按内置 DSL 出招表发键。
任何一位认不出、编队不符、技能/资源状态看不清、失焦、暂停、用户接管或松开
失败都会立即停手并松开按住的输入。角色方案（:mod:`src.axis.profiles`）只在
开启后按主控头像限制化解/闪避，不改变编队。

本任务复用 :class:`src.axis.auto.AxisDrive`、``ProgramPlay``、``ForegroundGuard``、
``InputGuard``、``combat_input`` 与 ``held_inputs`` 账本，不新建调度或输入框架。
内置脚本与头像特征未经真机逐帧校准，文档明确标注为实验功能，默认关闭。
"""
from __future__ import annotations

import logging

from src.battle_vision import find_dodge_prompt, find_resolve_prompt

from . import roster, teams
from .auto import AxisAutoTask, TAP_KEYS
from .profiles import ProfileStore
from .program import FrameView

logger = logging.getLogger(__name__)

PROMPT_COOLDOWN = .8
CONFIRM_FRAMES = 2


class AxisLoopTask(AxisAutoTask):
    """Built-in team automatic loop (experimental; opt-in and off by default)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = 'Axis Loop'
        self.description = (
            'Experimental built-in team loop: confirms the four-slot battle wheel against '
            'a built-in team (Cinderella, Detective or four-role Detective rotation), then '
            'drives its DSL rotation with skill/ultimate icons, reactor and resource bars, '
            'switch keys and optional guard/dodge prompt answers. Off by default. Stops '
            'and releases held input whenever the lineup or combat state cannot be '
            'confirmed; character profiles can only limit guard/dodge and never change '
            'the lineup.'
        )
        self.instructions = (
            'Pick a built-in team in the task settings and make sure the four-role lineup '
            'matches it. Automatic combat is turned off on enable because both drive the '
            'same keys. Pausing, stopping, focus loss or touching the keyboard/mouse yields '
            'and releases input. Built-in scripts and portrait features are not calibrated '
            'on live fights; use at your own risk.'
        )
        self.default_config.update({
            'Built-in Team': teams.TEAMS['cinderella'].title,
            'Auto Resolve': True,
            'Auto Dodge': True,
            'Resolve Key': 'space',
            'Dodge Key': 'shift',
        })
        self.config_description.update({
            'Built-in Team': 'Built-in team rotation to run: Cinderella team (any slot order), '
                             'Detective team or four-role Detective rotation.',
            'Auto Resolve': 'Answer the resolve prompt with Resolve Key while the lineup is '
                            'confirmed. Character profiles can disable this per role/skin.',
            'Auto Dodge': 'Answer the dodge prompt with Dodge Key while the lineup is '
                          'confirmed. Character profiles can disable this per role/skin.',
            'Resolve Key': 'Key sent for the resolve prompt (default: space).',
            'Dodge Key': 'Key sent for the dodge prompt (default: shift).',
        })
        self.config_type.update({
            'Built-in Team': {'options': [info.title for info in teams.TEAMS.values()]},
        })
        self._profiles = ProfileStore()
        self._roster_cache = None
        self._pending_lineup = None
        self._pending_key = None
        self._confirm_frames = 0
        self._loop_lineup = None
        self._loop_key = None
        self._loop_axis = None
        self._last_resolve_press = -1e9
        self._last_dodge_press = -1e9

    # ------------------------------------------------------------ config
    def validate_config(self, key, value):
        if key == 'Built-in Team':
            if teams.resolve(value) is None:
                return 'Built-in Team must be one of the built-in team names.'
            return None
        if key in ('Auto Resolve', 'Auto Dodge'):
            if not isinstance(value, bool):
                return f'{key} must be true or false.'
            return None
        if key in ('Resolve Key', 'Dodge Key'):
            if not isinstance(value, str) or value.strip().lower() not in TAP_KEYS:
                return f'{key} must be one of: ' + ', '.join(sorted(TAP_KEYS))
            return None
        return super().validate_config(key, value)

    def _team_key(self):
        return teams.resolve(self.config.get('Built-in Team', teams.TEAMS['cinderella'].title))

    # ------------------------------------------------------------ roster
    def _read_roster(self, frame):
        cache = self._roster_cache
        if cache is not None and cache[0] is frame:
            return cache[1]
        reading = roster.read_enhanced_team(frame)
        self._roster_cache = (frame, reading)
        return reading

    def _read_team(self, frame):
        return self._read_roster(frame)

    def _lineup_problem(self, axis, team):
        if getattr(team, 'problem', ''):
            return team.problem
        members = tuple(team.members or ())
        if not members or len(members) != len(axis.team):
            return '认不出游戏里当前四人编队，已停止自动循环'
        canonical = tuple(roster.canonical(name) if name else None for name in members)
        if canonical != tuple(axis.team):
            shown = '、'.join(name or '认不出' for name in canonical)
            return f'游戏里当前队伍（{shown}）和已确认的内置编队不一样，已停止自动循环'
        return ''

    def _reset_confirmation(self):
        self._pending_lineup = None
        self._pending_key = None
        self._confirm_frames = 0
        self._loop_lineup = None
        self._loop_key = None
        self._loop_axis = None

    def _reset_loop(self):
        self._reset_confirmation()
        self._roster_cache = None

    def _resolve_axis(self, frame):
        key = self._team_key()
        if key is None:
            self._reset_confirmation()
            return None, '内置编队设置无效，请重新选择'
        reading = self._read_roster(frame)
        if reading.problem:
            self._reset_confirmation()
            return None, reading.problem + '；未确认编队前不会自动出招'
        raw = tuple(reading.members or ())
        if len(raw) != 4 or any(not name for name in raw):
            self._reset_confirmation()
            detail = teams.problem(key, raw)
            return None, detail + '；未确认编队前不会自动出招'
        members = tuple(roster.canonical(name) for name in raw)
        lineup = teams.match(key, members)
        if lineup is None:
            self._reset_confirmation()
            return None, teams.problem(key, members) + '；未确认编队前不会自动出招'
        if (self._loop_lineup == lineup and self._loop_key == key
                and self._loop_axis is not None):
            return self._loop_axis, ''
        if self._pending_lineup == lineup and self._pending_key == key:
            self._confirm_frames += 1
        else:
            self._pending_lineup, self._pending_key = lineup, key
            self._confirm_frames = 1
        if self._confirm_frames < CONFIRM_FRAMES:
            title = teams.TEAMS[key].title
            return None, f'正在确认内置编队「{title}」（{self._confirm_frames}/{CONFIRM_FRAMES}）…'
        self._loop_lineup, self._loop_key = lineup, key
        self._loop_axis = teams.build_axis(key, lineup)
        self._pending_lineup = self._pending_key = None
        self._confirm_frames = 0
        return self._loop_axis, ''

    # ------------------------------------------------------------- vision
    def _read_view(self, frame, axis, observation, slot):
        view = super()._read_view(frame, axis, observation, slot)
        role = axis.team[slot - 1] if slot and 0 < slot <= len(axis.team) else ''
        if not role:
            return view
        skill = roster.skill_icon_lit(frame, role, 'E', use_ring=True)
        ultimate = roster.skill_icon_lit(frame, role, 'Q', use_ring=True)
        if skill is True and not view.skill_lit:
            view = FrameView(
                slot=view.slot, skill_lit=True, skill_dark=False,
                ultimate_lit=view.ultimate_lit, ultimate_dark=view.ultimate_dark,
                reactor=view.reactor, resources=view.resources)
        if ultimate is True and not view.ultimate_lit:
            view = FrameView(
                slot=view.slot, skill_lit=view.skill_lit, skill_dark=view.skill_dark,
                ultimate_lit=True, ultimate_dark=False,
                reactor=view.reactor, resources=view.resources)
        return view

    # ------------------------------------------------------------- prompts
    def _priority_move(self, frame, now):
        guard = bool(self.config.get('Auto Resolve', True))
        dodge = bool(self.config.get('Auto Dodge', True))
        if not guard and not dodge:
            return None
        profiles = getattr(self, '_profiles', None)
        if profiles is not None and profiles.enabled:
            try:
                guard, dodge = profiles.filter_frame(frame, guard, dodge)
            except Exception:
                logger.debug('axis profile filter failed; keeping current switches', exc_info=True)
        if guard and now - self._last_resolve_press >= PROMPT_COOLDOWN:
            try:
                hit = find_resolve_prompt(frame)
            except Exception:
                hit = None
            if hit is not None:
                key = str(self.config.get('Resolve Key', 'space')).strip().lower()
                if key in TAP_KEYS:
                    self._last_resolve_press = now
                    try:
                        self.log_info('Auto loop answered resolve prompt with ' + key + '.', notify=False)
                    except Exception:
                        pass
                    return key
        if dodge and now - self._last_dodge_press >= PROMPT_COOLDOWN:
            try:
                hit = find_dodge_prompt(frame)
            except Exception:
                hit = None
            if hit is not None:
                key = str(self.config.get('Dodge Key', 'shift')).strip().lower()
                if key in TAP_KEYS:
                    self._last_dodge_press = now
                    try:
                        self.log_info('Auto loop answered dodge prompt with ' + key + '.', notify=False)
                    except Exception:
                        pass
                    return key
        return None

    # ----------------------------------------------------------- lifecycle
    def finish(self):
        self._reset_loop()
        super().finish()

    def disable(self):
        self._reset_loop()
        super().disable()


__all__ = ['AxisLoopTask', 'CONFIRM_FRAMES', 'PROMPT_COOLDOWN']
