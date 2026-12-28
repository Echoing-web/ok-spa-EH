"""打轴脚本 DSL：条件、循环、资源槽与运动指令的安全解析器。

语法与指令集适配自上游 Els00Qan/ok-sp 的 ``combo_engine.py``（AGPL-3.0，与本项目
AGPL-3.0-or-later 兼容）：只接受白名单指令表达式，不执行 Python 代码，不发送输入。
这里扩展为可保存进 ``.axis`` 文件的文本脚本，并把资源槽条件留给运行时判断。

支持的命令：
    E, E(0.5), Q, holdE(1.5), attack(2), wait(0.5), switch(3)
    keydown(W), keyup(W), mousedown, mouseup
    l_click, l_click(0.3), r_click, l_hold(1.5), r_hold(1)
    jump, walk(W, 0.5), arc
    if_(条件, 命令...), until(条件, 命令)
条件：E、Q、full、empty、slot(30)、slot(30, lance)、spend(2, 10, charge)。

``compile_script`` 返回不可变的嵌套步骤元组；``ScriptError`` 带中文行号说明。
任何未知命令、参数越界、未配对的按下/松开都会在编译期拒绝。
"""
from __future__ import annotations

import ast
import math
from dataclasses import dataclass

MAX_SCRIPT = 1200
MAX_STEPS = 128
MAX_DEPTH = 3
DEFAULT_DROP = 15.
LIT = frozenset({'E', 'Q'})
LEVELS = frozenset({'full', 'empty'})
SLOT_NAMES = ('ammo', 'charge', 'gauge', 'lance')
SCRIPT_KEYS = ('W', 'A', 'S', 'D', 'E', 'Q', 'F', 'SHIFT', 'SPACE', '1', '2', '3', '4')
WALK_KEYS = {'W': 'w', 'S': 's', 'A': 'a', 'D': 'd'}
MAX_ARG = {
    'E': .8, 'Q': .8, 'holdE': 6., 'attack': 20., 'wait': 10., 'spend': 8.,
    'l_click': 3., 'r_click': 3., 'l_hold': 8., 'r_hold': 8., 'walk': 8.,
    'slot': 100.,
}
REQUIRED = {'holdE', 'wait', 'switch', 'keydown', 'keyup', 'walk'}

COMMANDS = (
    ('E', '按下秒数，默认即时', '技能亮起时释放技能', 'E, E(0.5)'),
    ('Q', '按下秒数，默认即时', '绝技亮起时释放终结技', 'Q'),
    ('holdE', '持续时间(s)，必填', '长按 E', 'holdE(1.5)'),
    ('attack', '持续时间(s)，选填', '持续普攻', 'attack, attack(2)'),
    ('wait', '等待时间(s)，必填', '停顿', 'wait(0.5)'),
    ('switch', '槽位 1-4，必填', '切到指定槽位', 'switch(1)'),
    ('if_', '条件、一个或多个命令', '条件执行', 'if_(full, switch(1))'),
    ('until', '条件、一个命令', '重复一个动作直到条件成立', 'until(empty, E)'),
    ('full', '—', '反应釜已满（仅作条件）', 'if_(full, E)'),
    ('empty', '—', '反应釜为空（仅作条件）', 'if_(empty, switch(1))'),
    ('slot', '百分比、资源槽名，选填', '在场角色资源条不高于该百分比', 'if_(slot(30, lance), E)'),
    ('spend', '窗口(s)、下降百分比、资源槽名，选填', '窗口内资源条下降', 'if_(spend(2, 10, charge), switch(1))'),
    ('keydown', '按键名，必填', '按住一个键', 'keydown(W), wait(0.5), keyup(W)'),
    ('keyup', '按键名，必填', '松开一个键', 'keyup(W)'),
    ('mousedown', '—', '按住鼠标左键', 'mousedown, wait(0.5), mouseup'),
    ('mouseup', '—', '松开鼠标左键', 'mouseup'),
    ('l_click', '持续秒数，选填', '左键点按', 'l_click, l_click(0.3)'),
    ('r_click', '持续秒数，选填', '右键点按', 'r_click'),
    ('l_hold', '持续秒数，选填', '左键长按', 'l_hold(1.5)'),
    ('r_hold', '持续秒数，选填', '右键长按', 'r_hold(1.0)'),
    ('jump', '—', '跳跃', 'jump'),
    ('walk', '方向、持续秒数，必填', '移动', 'walk(W, 0.5)'),
    ('arc', '—', '释放弧盘技能（兼容映射为 E）', 'arc'),
)
COMMAND_NAMES = frozenset(name for name, *_ in COMMANDS)


class ScriptError(ValueError):
    """One Chinese explanation for a script that cannot be compiled."""


@dataclass(frozen=True)
class Program:
    """Compiled immutable steps and the original source text."""

    nodes: tuple
    source: str = ''


def _fail(node, text):
    line = getattr(node, 'lineno', None)
    prefix = f'第 {line} 行：' if line else ''
    raise ScriptError(prefix + text)


def _num(node, what):
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        value = float(node.value)
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        value = -_num(node.operand, what)
    else:
        _fail(node, f'{what}需要数字参数')
    if not math.isfinite(value):
        _fail(node, f'{what}的数字超出范围')
    return value


def _name(node, what):
    if isinstance(node, ast.Name):
        return node.id.upper()
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.strip().upper()
    _fail(node, f'{what}需要一个键名')


def _script_key(node):
    key = (str(node.value) if isinstance(node, ast.Constant) and type(node.value) is int
           else _name(node, 'keydown'))
    if key not in SCRIPT_KEYS:
        _fail(node, f'不支持的按键 {key}，可用：' + '、'.join(SCRIPT_KEYS))
    return key


def _slot(node):
    value = _num(node, 'switch')
    if not value.is_integer() or not 1 <= value <= 4:
        _fail(node, 'switch 只接受 1 到 4 的槽位')
    return int(value)


def _seconds(node, name, default=None):
    limit = MAX_ARG[name]
    if node is None:
        if default is None:
            _fail(node, f'{name} 需要一个秒数参数')
        return default
    value = _num(node, name)
    if not 0 <= value <= limit:
        _fail(node, f'{name} 的秒数应在 0 到 {limit:g} 之间')
    return value


def _slot_name(node):
    name = _name(node, '资源槽').lower()
    if name not in SLOT_NAMES:
        _fail(node, '资源槽名只能是 ' + '、'.join(sorted(SLOT_NAMES)))
    return name


def _literal(node):
    """Return a plain seconds/percent/name argument or None when absent."""
    return node


def _condition(node, depth=0):
    """Compile one condition expression into a tuple."""
    if isinstance(node, ast.Name):
        name = node.id
        if name in LIT:
            return ('lit', name)
        if name in LEVELS:
            return (name,)
        _fail(node, f'不认识的条件 {name}；可用：E、Q、full、empty、slot、spend')
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        name, args = node.func.id, node.args
        if node.keywords:
            _fail(node, f'{name} 不接受关键字参数')
        if name in LIT:
            if args:
                _fail(node, f'{name} 作为条件不接受参数')
            return ('lit', name)
        if name in LEVELS:
            if args:
                _fail(node, f'{name} 不接受参数')
            return (name,)
        if name == 'slot':
            if len(args) > 2:
                _fail(node, 'slot 最多接受两个参数')
            limit = _num(args[0], 'slot') if args else 30.
            if not 1 <= limit <= 100:
                _fail(node, 'slot 的百分比应在 1 到 100 之间')
            which = _slot_name(args[1]) if len(args) > 1 else None
            return ('slot', limit, which)
        if name == 'spend':
            if len(args) > 3:
                _fail(node, 'spend 最多接受三个参数')
            window = _seconds(args[0] if args else None, 'spend', 2.)
            if not window:
                _fail(node, 'spend 的窗口必须大于 0')
            drop = DEFAULT_DROP
            if len(args) > 1:
                drop = _num(args[1], 'spend')
                if not 1 <= drop <= 100:
                    _fail(node, 'spend 的下降百分点应在 1 到 100 之间')
            which = _slot_name(args[2]) if len(args) > 2 else None
            return ('spend', window, drop, which)
        _fail(node, f'{name} 不能作为条件；可用：E、Q、full、empty、slot、spend')
    if isinstance(node, (ast.Name, ast.Constant)):
        _fail(node, '条件只能是 E、Q、full、empty、slot 或 spend')
    _fail(node, '无法识别这个条件')


def _action(node, depth):
    """Compile one command expression into a step tuple."""
    if isinstance(node, ast.Name):
        name, args = node.id, ()
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        name, args = node.func.id, node.args
        if node.keywords:
            _fail(node, f'{name} 不接受关键字参数')
    else:
        _fail(node, '只允许指令表达式')
    if name not in COMMAND_NAMES:
        _fail(node, f'未知指令 {name}')
    if name in ('if_', 'until'):
        if depth >= MAX_DEPTH:
            _fail(node, '条件或循环嵌套过深')
        if not args:
            _fail(node, f'{name} 需要一个条件')
        condition = _condition(args[0], depth + 1)
        branch = tuple(_action(item, depth + 1) for item in args[1:])
        if not branch:
            _fail(node, f'{name} 至少需要一个目标指令')
        if name == 'until':
            if len(branch) != 1:
                _fail(node, 'until 只接受一个重复指令')
            if branch[0][0] not in ('skill', 'attack', 'hold_skill', 'click'):
                _fail(node, 'until 里只能放 E、Q、attack、holdE、l_click 或 l_hold')
            return ('until', condition, branch[0])
        return ('if', condition, branch)
    if name in LIT:
        if len(args) > 1:
            _fail(node, f'{name} 最多接受一个按下秒数参数')
        return ('skill', name, _seconds(args[0] if args else None, name, 0.))
    if name == 'holdE':
        if len(args) > 1:
            _fail(node, 'holdE 最多接受一个秒数参数')
        return ('hold_skill', _seconds(args[0] if args else None, name))
    if name == 'attack':
        if len(args) > 1:
            _fail(node, 'attack 最多接受一个秒数参数')
        return ('attack', _seconds(args[0] if args else None, name, 1.5))
    if name == 'wait':
        if len(args) > 1:
            _fail(node, 'wait 最多接受一个秒数参数')
        return ('wait', _seconds(args[0] if args else None, name))
    if name == 'switch':
        if len(args) != 1:
            _fail(node, 'switch 需要一个槽位')
        return ('switch', _slot(args[0]))
    if name in LEVELS or name in ('slot', 'spend'):
        _fail(node, f'{name} 只能作为条件，不能当指令')
    if name in ('keydown', 'keyup'):
        if len(args) != 1:
            _fail(node, f'{name} 需要一个键名')
        return ('keydown' if name == 'keydown' else 'keyup', _script_key(args[0]))
    if name in ('mousedown', 'mouseup'):
        if args:
            _fail(node, f'{name} 不接受参数')
        return (name,)
    if name in ('l_click', 'r_click', 'l_hold', 'r_hold'):
        if len(args) > 1:
            _fail(node, f'{name} 最多接受一个持续时间参数')
        default = .01 if name.endswith('click') else 1.5
        button = 'left' if name.startswith('l_') else 'right'
        kind = 'click' if name.endswith('click') else 'hold_mouse'
        return (kind, button, _seconds(args[0] if args else None, name, default))
    if name in ('jump', 'arc'):
        if args:
            _fail(node, f'{name} 不接受参数')
        return (name,)
    if name == 'walk':
        if len(args) != 2:
            _fail(node, 'walk 需要方向和秒数，例如 walk(W, 0.5)')
        direction = _name(args[0], 'walk')
        if direction not in WALK_KEYS:
            _fail(node, 'walk 的方向只能是 W、A、S、D')
        return ('walk', WALK_KEYS[direction], _seconds(args[1], 'walk'))
    _fail(node, f'未知指令 {name}')


def _count(nodes):
    total = 0
    for node in nodes:
        total += 1
        if node[0] == 'if':
            total += _count(node[2])
        elif node[0] == 'until':
            total += 1
    return total


def _pair_problems(nodes):
    """Raw key/mouse holds must be paired inside one linear branch."""
    active = set()
    problems = []
    for node in nodes:
        kind = node[0]
        if kind == 'keydown':
            key = ('key', node[1])
            if key in active:
                problems.append(f'按键 {node[1]} 已经按住了，不能再按一次')
            active.add(key)
        elif kind == 'keyup':
            key = ('key', node[1])
            if key not in active:
                problems.append(f'松开 {node[1]} 之前没有对应的 keydown')
            active.discard(key)
        elif kind == 'mousedown':
            if ('mouse', 'left') in active:
                problems.append('鼠标左键已经按住了，不能再按一次')
            active.add(('mouse', 'left'))
        elif kind == 'mouseup':
            if ('mouse', 'left') not in active:
                problems.append('松开鼠标左键之前没有对应的 mousedown')
            active.discard(('mouse', 'left'))
        elif kind == 'if':
            problems.extend(_pair_problems(node[2]))
        elif kind == 'until':
            branch = (node[2],)
            if node[2][0] in ('if', 'until'):
                problems.extend(_pair_problems(branch))
    for kind, name in sorted(active):
        if kind == 'key':
            problems.append(f'keydown({name}) 没有对应的 keyup({name})')
        else:
            problems.append('mousedown 没有对应的 mouseup')
    return problems


def compile_script(text, *, label='脚本'):
    """Compile script text into a :class:`Program` or raise :class:`ScriptError`."""
    if not isinstance(text, str):
        raise ScriptError(f'{label}必须是文本')
    source = text.strip()
    if not source:
        return Program((), '')
    if len(source) > MAX_SCRIPT:
        raise ScriptError(f'{label}不能超过 {MAX_SCRIPT} 个字符')
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        line = error.lineno or 0
        detail = error.msg or '语法错误'
        raise ScriptError(f'第 {line} 行：{detail}') from None
    except (ValueError, OverflowError, RecursionError):
        raise ScriptError(f'{label}无法解析') from None
    nodes = []
    try:
        for statement in tree.body:
            if not isinstance(statement, ast.Expr):
                _fail(statement, '只允许指令表达式，不能赋值、导入或定义函数')
            value = statement.value
            items = value.elts if isinstance(value, ast.Tuple) else [value]
            for item in items:
                nodes.append(_action(item, 0))
        if _count(nodes) > MAX_STEPS:
            raise ScriptError('指令过多')
        pairs = _pair_problems(nodes)
        if pairs:
            raise ScriptError('；'.join(pairs[:4]))
    except ScriptError:
        raise
    except (OverflowError, ValueError):
        raise ScriptError('数字参数超出范围') from None
    except RecursionError:
        raise ScriptError('条件或循环嵌套过深') from None
    return Program(tuple(nodes), source)


def validate_script(text, *, label='脚本'):
    """Return ``None`` when valid, otherwise the Chinese error message."""
    try:
        compile_script(text, label=label)
    except ScriptError as error:
        return str(error)
    return None


def switch_slots(nodes):
    """Yield every switch target slot in source order (including branches)."""
    for node in nodes:
        if node[0] == 'switch':
            yield node[1]
        elif node[0] == 'if':
            yield from switch_slots(node[2])
        elif node[0] == 'until':
            if node[2][0] == 'switch':
                yield node[2][1]


__all__ = [
    'COMMANDS', 'COMMAND_NAMES', 'MAX_ARG', 'MAX_DEPTH', 'MAX_SCRIPT', 'MAX_STEPS',
    'Program', 'ScriptError', 'compile_script', 'switch_slots', 'validate_script',
]
