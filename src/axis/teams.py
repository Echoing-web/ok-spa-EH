"""内置自动循环编队与出招脚本。

参考上游 Els00Qan/ok-sp「自动循环（测试）」的三套内置编队（灰姑娘队按头像集合
匹配、站位可调；侦探队与四人轮换队按 1-4 号位固定顺序），并用本地 DSL 写出
带技能/绝技、资源槽条件与切人的实验出招表。这里的脚本是未经真机逐帧校准的
起点，任务默认关闭，只在整支四人编队被保守确认后才会使用，看不清即停手。
"""
from __future__ import annotations

from dataclasses import dataclass

from . import roster
from .model import Axis, check, structure_problems


@dataclass(frozen=True)
class BuiltinTeam:
    key: str
    title: str
    members: tuple
    ordered: bool
    opening: str
    loop: str
    summary: str


def _axis_name(title):
    return f'内置·{title}'


TEAMS = {
    'cinderella': BuiltinTeam(
        key='cinderella', title='灰姑娘队',
        members=('灰姑娘', '考狄莱', '馨西亚二世', '库拉蒂'),
        ordered=False,
        opening=(
            'switch({k}), E, Q, attack(0.6), switch({x}), E, Q, attack(0.6), '
            'switch({c}), E, Q, attack(0.6), switch({g}), E, Q, attack(1.2)'
        ),
        loop=(
            'switch({k}), if_(slot(70, gauge), E), Q, attack(0.8), '
            'switch({c}), E, Q, attack(0.8), '
            'switch({x}), E, Q, attack(0.8), '
            'switch({g}), if_(slot(60, gauge), E), Q, attack(3.0)'
        ),
        summary='灰姑娘/考狄莱/馨西亚二世/库拉蒂，按头像集合确认，站位可调。',
    ),
    'detective': BuiltinTeam(
        key='detective', title='侦探队',
        members=('侦探', '汀思黎', '考狄莱', '馨西亚二世'),
        ordered=True,
        opening='switch(1), if_(slot(30, charge), E), E, attack(1.2), switch(2), E, Q, attack(1.5)',
        loop=(
            'switch(1), if_(slot(30, charge), E), if_(full, Q), attack(2.0), '
            'switch(2), if_(slot(70, lance), E), Q, attack(3.0)'
        ),
        summary='1~4 号位依次为侦探、汀思黎、考狄莱、馨西亚二世；使用子弹/势能与长枪弹匣条件。',
    ),
    'longwind': BuiltinTeam(
        key='longwind', title='侦探队四人轮换',
        members=('侦探', '汀思黎', '梭闪', '菲斯'),
        ordered=True,
        opening=(
            'switch(1), if_(slot(30, charge), E), attack(1.2), switch(2), E, Q, attack(1.2), '
            'switch(3), E, Q, attack(1.0), switch(4), E, Q, attack(1.0)'
        ),
        loop=(
            'switch(1), if_(slot(30, charge), E), if_(full, Q), attack(1.6), '
            'switch(2), if_(slot(70, lance), E), Q, attack(2.2), '
            'switch(3), E, Q, attack(1.2), switch(4), E, Q, attack(1.2)'
        ),
        summary='1~4 号位依次为侦探、汀思黎、梭闪、菲斯，四人轮换。',
    ),
}
TITLES = {info.title: key for key, info in TEAMS.items()}


def resolve(value):
    """Resolve a config value (key or Chinese title) to a built-in team key."""
    text = str(value or '').strip()
    if text in TEAMS:
        return text
    if text in TITLES:
        return TITLES[text]
    for key, info in TEAMS.items():
        if text.casefold() == info.title.casefold() or text.casefold() == key.casefold():
            return key
    return None


def match(key, members):
    """Return canonical observed lineup if it matches the built-in team, else None."""
    key = resolve(key)
    if key is None:
        return None
    info = TEAMS[key]
    if not members or len(members) != 4 or any(not name for name in members):
        return None
    lineup = tuple(roster.canonical(name) for name in members)
    if any(name not in info.members for name in lineup):
        return None
    if len(set(lineup)) != 4:
        return None
    if info.ordered:
        return lineup if lineup == info.members else None
    return lineup if set(lineup) == set(info.members) else None


def build_axis(key, lineup):
    """Build the DSL axis for a confirmed lineup, mapping role names to real slots."""
    key = resolve(key)
    if key is None:
        raise ValueError('未知的内置编队')
    info = TEAMS[key]
    confirmed = match(key, lineup)
    if confirmed is None:
        raise ValueError('当前编队与内置编队不符')
    slots = {name: index for index, name in enumerate(confirmed, 1)}
    if key == 'cinderella':
        mapping = {
            'k': slots['库拉蒂'], 'c': slots['考狄莱'],
            'x': slots['馨西亚二世'], 'g': slots['灰姑娘'],
        }
        opening = info.opening.format(**mapping)
        loop = info.loop.format(**mapping)
    else:
        opening, loop = info.opening, info.loop
    return Axis(
        name=_axis_name(info.title), team=confirmed, opening=(), loop=(),
        script=loop, opening_script=opening,
    )


def problem(key, lineup):
    """Explain in Chinese why a lineup does not match the selected built-in team."""
    key = resolve(key)
    if key is None:
        return '没有选择可用的内置编队'
    info = TEAMS[key]
    if not lineup or any(not name for name in lineup):
        shown = '、'.join(name or '认不出' for name in (lineup or ())) or '看不清'
        return f'确认不了「{info.title}」的四号位头像（{shown}），先核对队伍'
    if match(key, lineup) is None:
        shown = '、'.join(roster.canonical(name) for name in lineup)
        order = '顺序必须是 ' + '、'.join(
            f'{index} 号位 {name}' for index, name in enumerate(info.members, 1)
        ) if info.ordered else '成员为 ' + '、'.join(info.members) + '（站位可调）'
        return f'当前编队（{shown}）不是「{info.title}」（{order}）'
    return ''


def validate_builtins():
    """Return a list of structural problems in the shipped built-in scripts."""
    found = []
    for key, info in TEAMS.items():
        try:
            lineup = info.members
            axis = build_axis(key, lineup)
        except Exception as error:
            found.append(f'{info.title}: {error}')
            continue
        found.extend(f'{info.title}: {problem}' for problem in structure_problems(axis))
        found.extend(f'{info.title}: {problem}' for problem in check(axis))
    return found


__all__ = [
    'BuiltinTeam', 'TEAMS', 'TITLES', 'build_axis', 'match', 'problem', 'resolve',
    'validate_builtins',
]
