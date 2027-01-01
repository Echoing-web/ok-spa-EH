"""打轴：谁上场、依次按什么、打多久。只有数据和校验，不发送输入。

文字格式：每行一个人，后面是他上场后依次做的事。「?」表示没亮就跳过，
「+」表示紧跟上一步按、不等它放完（合轴）。

    名称: 灰姑娘队
    队伍: 灰姑娘, 考狄莱, 馨西亚二世, 库拉蒂
    [启动]
    库拉蒂 技能, 绝技?
    [循环]
    考狄莱 绝技?, 技能
    +灰姑娘 绝技, 普攻 12秒

角色名按输入原样保存（去首尾空白），不依赖外部角色名录。
轴名、队伍名、步骤数量与文本长度有上限，控制字符一律拒绝；读坏文件或未知动作
只返回校验问题，不继续保存或开打。
"""
import math
import os
import re
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path

from . import dsl

FOLDER = Path(__file__).resolve().parents[2] / 'configs' / 'axes'
EMPTY = '空'  # 队伍里还没选人的位置，留着占位，后面的人不会往前挪
SWITCH_APART = .4  # 两次切人至少隔这么久，按早了游戏不认

NAME_LIMIT = 30
TEAM_LIMIT = 4
TEAM_NAME_LIMIT = 20
SECTION_LIMIT = 256
TEXT_LIMIT = 65536
LINE_LIMIT = 1000
LINES_LIMIT = 500


@dataclass(frozen=True)
class Kind:
    name: str
    key: str            # 对应的按键：1～4 用具体位置，空表示不用按
    label: str          # 显示用的键名
    seconds: float = 0  # 默认时长；0 表示按一下
    longest: float = 0
    aliases: tuple = ()
    lit: bool = False   # 亮了才能用，可以选「没亮就跳过」


KINDS = {
    'switch': Kind('切人', '', ''),
    'skill': Kind('技能', 'e', 'E', aliases=('e', '战技', '点按技能'), lit=True),
    'hold_skill': Kind('长按技能', 'e', 'E', 1., 10., ('长按e',), True),
    'ultimate': Kind('绝技', 'q', 'Q', aliases=('q', '大招', '终结技'), lit=True),
    'click_attack': Kind('点按普攻', 'lmb', '左键', aliases=('单击普攻', '单击左键', '轻点普攻')),
    'attack': Kind('普攻', 'lmb', '左键', 1.5, 90., ('a', '平a')),
    'charge': Kind('长按普攻', 'lmb', '左键', 1., 10., ('重击', '蓄力', '长按a')),
    'gauge': Kind('普攻到充满', 'lmb', '左键', 15., 90., ('充满', '攒满')),
    'dodge': Kind('闪避', 'shift', 'Shift', aliases=('shift',)),
    'wait': Kind('等待', '', '', .5, 30., ('等',)),
}
_NAMES = {alias: kind for kind, info in KINDS.items() if kind != 'switch'
          for alias in (info.name.casefold(), *info.aliases)}
_SECTIONS = {
    '启动': ('opening', 'steps'), '开场': ('opening', 'steps'), '起手': ('opening', 'steps'),
    '循环': ('loop', 'steps'),
    '脚本': ('script', 'script'), '出招表': ('script', 'script'),
    '启动脚本': ('opening_script', 'script'), '开场脚本': ('opening_script', 'script'),
}
_ITEM = re.compile(r'(?P<name>[^\d?？\s][^?？\s\d]*)\s*(?P<skip>[?？])?\s*(?:(?P<sec>\d+(?:\.\d+)?)\s*(?:秒|s)?)?\s*(?P<late>[?？])?',
                   re.I)
_FILE_UNSAFE = re.compile(r'[\\/:*?"<>|\r\n\t]')


@dataclass(frozen=True)
class Step:
    kind: str
    slot: int = 0        # 只有切人用：队伍里第几个
    seconds: float = 0.
    optional: bool = False
    joined: bool = False  # 合轴：紧跟上一步按，不等它放完


@dataclass(frozen=True)
class Axis:
    """n 从 0 数起，是整场里的第几步：启动只打一遍，之后循环一直重复，所以 n 可以超过步骤总数。

    ``script`` / ``opening_script`` 是脚本 DSL 的循环与启动段；有脚本时普通步骤
    必须为空。老轴不填这两个字段，行为完全不变。
    """
    name: str = '新的轴'
    team: tuple = ()     # 按队伍 1～4 的顺序
    opening: tuple = ()
    loop: tuple = ()
    script: str = ''
    opening_script: str = ''

    @property
    def is_script(self):
        return bool(self.script) or bool(self.opening_script)

    @property
    def steps(self):
        return self.opening + self.loop

    def at(self, n):
        steps = self.steps
        if not steps:
            raise IndexError('轴里没有步骤')
        if n < len(steps):
            return steps[n]
        if not self.loop:
            raise IndexError('循环里还没有步骤')
        return self.loop[(n - len(self.opening)) % len(self.loop)]

    def entry(self, n):
        """第 n 步的人是在第几步上场的；没写谁上场时为 None。"""
        return next((i for i in range(n, -1, -1) if self.at(i).kind == 'switch'), None)

    def slot(self, n):
        """第 n 步该由谁在场。"""
        entry = self.entry(n)
        return 0 if entry is None else self.at(entry).slot

    def group(self, n):
        """和第 n 步连着按的是第几步到第几步；没有合轴时就是它自己。"""
        first = last = n
        while first > 0 and self.at(first).joined and n - first < len(self.steps):
            first -= 1
        while last + 1 < len(self.steps) or self.loop:
            if not self.at(last + 1).joined or last - n >= len(self.steps):
                break
            last += 1
        return first, last


class AxisError(ValueError):
    def __init__(self, problems):
        problems = list(problems)
        super().__init__('；'.join(problems))
        self.problems = problems


def make(kind, slot=0):
    return Step(kind, slot, KINDS[kind].seconds)


def number(value):
    return f'{value:.1f}'.rstrip('0').rstrip('.')


def describe(step, team=()):
    """一步的短说明，如「切到汀思黎」「普攻 1.5秒」。"""
    if step.kind == 'switch':
        return f'切到{team[step.slot - 1] if 0 < step.slot <= len(team) else f" {step.slot} 号位"}'
    info = KINDS.get(step.kind)
    if info is None:
        return f'未知动作（{step.kind}）'
    return info.name + (f' {number(step.seconds)}秒' if step.seconds else '')


def how(step, team=()):
    """照着做的一句话，先说按什么：「按 3 · 换库拉蒂」「按住 E 1.8 秒 · 技能」。"""
    info = KINDS.get(step.kind)
    if info is None:
        return f'未知动作（{step.kind}）'
    time = f' {number(step.seconds)} 秒' if step.seconds else ''
    if step.kind == 'switch':
        name = team[step.slot - 1] if 0 < step.slot <= len(team) else '人'
        return f'按 {step.slot} · 换{name}'
    return {'hold_skill': f'按住 E{time} · 技能', 'attack': f'连点左键{time} · 普攻',
            'click_attack': '点按一下左键 · 点按普攻',
            'charge': f'按住左键{time} · 蓄力', 'gauge': '连点左键 · 打到圆盘变金色',
            'wait': f'先停手{time}'}.get(step.kind) or f'按 {info.label} · {info.name}'


def official(name):
    """角色名的统一写法。本地没有角色名录，只去掉首尾空白。"""
    return name.strip() if isinstance(name, str) else name


def _bad_controls(text):
    bad = set()
    for ch in text:
        if ch in '\n\r\t' or ch == '\ufeff':
            continue
        if unicodedata.category(ch) in ('Cc', 'Cf', 'Cs', 'Co', 'Cn', 'Zl', 'Zp'):
            bad.add(f'U+{ord(ch):04X}')
    return sorted(bad)


def name_problem(name):
    """轴名的问题；没有问题时为空。"""
    if not isinstance(name, str):
        return '轴名必须是文字'
    if not name or not name.strip():
        return '轴名不能为空'
    if name != name.strip():
        return '轴名前后不能有空格'
    bad = _bad_controls(name)
    if bad:
        return '轴名里有不能用的控制字符（' + '、'.join(bad) + '）'
    if len(name) > NAME_LIMIT:
        return f'轴名最多 {NAME_LIMIT} 个字'
    stem = _FILE_UNSAFE.sub('_', name).strip(' .')
    if not stem:
        return '轴名里要有能保存成文件名的文字'
    return ''


def _team_problems(team):
    found = []
    if not isinstance(team, (tuple, list)):
        return ['队伍必须是按顺序排列的名字']
    if len(team) > TEAM_LIMIT:
        found.append(f'队伍最多 {TEAM_LIMIT} 个人')
    for n, name in enumerate(team, 1):
        if not isinstance(name, str):
            found.append(f'{n} 号位的名字必须是文字')
            continue
        bad = _bad_controls(name)
        if bad:
            found.append(f'{n} 号位里有不能用的控制字符（' + '、'.join(bad) + '）')
        elif name != name.strip() or not name:
            found.append(f'{n} 号位的名字不能为空，前后也不能有空格')
        elif name != EMPTY and len(name) > TEAM_NAME_LIMIT:
            found.append(f'{n} 号位的名字最多 {TEAM_NAME_LIMIT} 个字')
    return found


def structure_problems(axis):
    """不依赖队伍是否齐全的硬校验：保存和读取都必须通过。"""
    found = []
    problem = name_problem(axis.name)
    if problem:
        found.append(problem)
    found.extend(_team_problems(axis.team))
    script_found = False
    for title, text in (('启动脚本', getattr(axis, 'opening_script', '')),
                        ('脚本', getattr(axis, 'script', ''))):
        if text in ('', None):
            continue
        script_found = True
        if not isinstance(text, str):
            found.append(f'「{title}」必须是文本')
            continue
        bad = _bad_controls(text)
        if bad:
            found.append(f'「{title}」里有不能用的控制字符（' + '、'.join(bad) + '）')
            continue
        if len(text) > TEXT_LIMIT:
            found.append(f'「{title}」太长了（最多 {TEXT_LIMIT} 个字符）')
            continue
        try:
            dsl.compile_script(text, label=title)
        except dsl.ScriptError as error:
            found.append(f'「{title}」：{error}')
            continue
    if script_found and (getattr(axis, 'opening', ()) or getattr(axis, 'loop', ())):
        found.append('脚本和普通步骤不能写在同一套轴里')
    for title, steps in (('启动', axis.opening), ('循环', axis.loop)):
        if not isinstance(steps, (tuple, list)):
            found.append(f'「{title}」的步骤格式不对')
            continue
        if len(steps) > SECTION_LIMIT:
            found.append(f'「{title}」最多 {SECTION_LIMIT} 步')
        for i, step in enumerate(steps, 1):
            if not isinstance(step, Step):
                found.append(f'「{title}」第 {i} 步：步骤格式不对')
                continue
            info = KINDS.get(step.kind)
            if info is None:
                found.append(f'「{title}」第 {i} 步：不认识的动作「{step.kind}」')
                continue
            if not isinstance(step.seconds, (int, float)) or isinstance(step.seconds, bool) or not math.isfinite(step.seconds) or step.seconds < 0:
                found.append(f'「{title}」第 {i} 步：{info.name}的时间不对')
            elif not info.longest and step.seconds != 0:
                found.append(f'「{title}」第 {i} 步：{info.name}不能设置持续时间')
            if not isinstance(step.optional, bool) or not isinstance(step.joined, bool):
                found.append(f'「{title}」第 {i} 步：可选/合轴必须是开关值')
            if step.kind == 'switch':
                if not isinstance(step.slot, int) or isinstance(step.slot, bool) or not 0 < step.slot <= TEAM_LIMIT:
                    found.append(f'「{title}」第 {i} 步：切人位置只能是 1～{TEAM_LIMIT}')
                if step.seconds != 0 or step.optional:
                    found.append(f'「{title}」第 {i} 步：切人不能带时间或「没亮就跳过」')
    return found


def check(axis):
    """不能开打的地方，逐条用大白话说明；没有问题时为空。"""
    found = structure_problems(axis)
    people = [name for name in axis.team if name != EMPTY]
    if not people:
        found.append('还没选队伍')
    if len(set(people)) != len(people):
        found.append('队伍里有重复的角色')
    script_axis = bool(getattr(axis, 'opening_script', '') or getattr(axis, 'script', ''))
    if script_axis:
        if not str(getattr(axis, 'script', '') or '').strip():
            found.append('脚本里还没有循环步骤')
        else:
            try:
                program = dsl.compile_script(axis.script, label='脚本')
            except dsl.ScriptError:
                program = None
            if program is not None:
                if not program.nodes:
                    found.append('脚本里还没有步骤')
                for slot in dsl.switch_slots(program.nodes):
                    if not (0 < slot <= len(axis.team) and axis.team[slot - 1] != EMPTY):
                        found.append(f'脚本：队伍里没有 {slot} 号位')
        opening_text = getattr(axis, 'opening_script', '') or ''
        if opening_text.strip():
            try:
                opening_nodes = dsl.compile_script(opening_text, label='启动脚本').nodes
            except dsl.ScriptError:
                opening_nodes = ()
            for slot in dsl.switch_slots(opening_nodes):
                if not (0 < slot <= len(axis.team) and axis.team[slot - 1] != EMPTY):
                    found.append(f'启动脚本：队伍里没有 {slot} 号位')
        return found
    if not isinstance(axis.loop, (tuple, list)) or not axis.loop:
        found.append('循环里还没有步骤')
    for title, steps in (('启动', axis.opening), ('循环', axis.loop)):
        if not isinstance(steps, (tuple, list)):
            continue
        if steps and isinstance(steps[0], Step) and steps[0].kind != 'switch':
            found.append(f'「{title}」的第一步要先选谁上场')
        for i, step in enumerate(steps, 1):
            if not isinstance(step, Step):
                continue
            info = KINDS.get(step.kind)
            if info is None:
                continue
            if step.kind == 'switch':
                if not (0 < step.slot <= len(axis.team) and axis.team[step.slot - 1] != EMPTY):
                    found.append(f'「{title}」第 {i} 步：队伍里没有 {step.slot} 号位')
            elif info.longest and isinstance(step.seconds, (int, float)) and not isinstance(step.seconds, bool) and not 0 < step.seconds <= info.longest:
                found.append(f'「{title}」第 {i} 步：{info.name}的时间要在 0 到 {info.longest:g} 秒之间')
    loop = axis.loop if isinstance(axis.loop, (tuple, list)) else ()
    if loop and all(isinstance(s, Step) for s in loop) and all(s.kind in KINDS for s in loop):
        if not any(s.seconds or s.kind == 'click_attack' or KINDS[s.kind].lit and not s.optional for s in loop):
            found.append('循环里至少要有一步普攻、等待，或必须放出来的技能')
    return found


def _slot(word, team):
    if word in ('1', '2', '3', '4'):
        return int(word)
    name = official(word)
    return team.index(name) + 1 if name in team else 0


def parse(text, *, draft=False):
    """读文字格式的轴。有任何看不懂的地方就抛 AxisError，列出全部行号和原因。draft：还没编完的也能读。"""
    if not isinstance(text, str):
        raise AxisError(['轴的文字必须是字符串'])
    problems = []
    if len(text) > TEXT_LIMIT:
        raise AxisError([f'轴的文字太长了（最多 {TEXT_LIMIT} 个字符）'])
    bad = _bad_controls(text)
    if bad:
        raise AxisError(['轴里有不能用的控制字符（' + '、'.join(bad) + '）'])
    raw_lines = text.replace('\ufeff', '').splitlines()
    if len(raw_lines) > LINES_LIMIT:
        raise AxisError([f'轴最多 {LINES_LIMIT} 行'])
    name, team, parts, section = '', (), {'opening': [], 'loop': []}, 'loop'
    scripts = {'script': [], 'opening_script': []}
    mode = 'steps'
    for n, raw in enumerate(raw_lines, 1):
        if len(raw) > LINE_LIMIT:
            problems.append(f'第 {n} 行：太长了（最多 {LINE_LIMIT} 个字符）')
            continue
        line = raw.split('#')[0].strip()
        if not line:
            continue
        title = re.fullmatch(r'[\[【]\s*(.+?)\s*[\]】]', line)
        if title:
            found_section = _SECTIONS.get(title[1])
            if found_section is None:
                problems.append(
                    f'第 {n} 行：不认识的段落「{title[1]}」，只有「启动」「循环」「脚本」和「启动脚本」')
                section, mode = 'loop', 'steps'
            else:
                section, mode = found_section
            continue
        head = re.fullmatch(r'(名称|队伍)\s*[:：]\s*(.*)', line)
        if head and head[1] == '名称':
            name = head[2].strip()
            continue
        if head:
            team = tuple(official(v) for v in re.split(r'[,，、/]', head[2]) if v.strip())
            if len(team) > TEAM_LIMIT:
                problems.append(f'第 {n} 行：队伍最多 {TEAM_LIMIT} 个人')
            continue
        if mode == 'script':
            scripts[section].append(line)
            continue
        person = re.fullmatch(r'([+＋]?)\s*([^\s:：+＋]+)[\s:：]*(.*)', line)
        if not person:
            problems.append(f'第 {n} 行：看不懂「{line}」')
            continue
        steps, who = parts[section], person[2]
        if who != EMPTY:  # 还没选谁上场的步骤写在「空」后面，check 会提醒
            slot = _slot(who, team)
            if not slot:
                problems.append(f'第 {n} 行：队伍里没有「{who}」' if team else f'第 {n} 行：要先写「队伍: …」')
                continue
            steps.append(Step('switch', slot, joined=bool(person[1])))
        pieces = re.split(r'([+＋,，、;；])', ',' + person[3])
        for mark, item in zip(pieces[1::2], pieces[2::2]):
            item = item.strip()
            if not item:
                continue
            found = _ITEM.fullmatch(item)
            kind = found and _NAMES.get(found['name'].casefold())
            if not kind:
                problems.append(f'第 {n} 行：不认识的动作「{item}」')
                continue
            info = KINDS[kind]
            try:
                seconds = float(found['sec']) if found['sec'] and info.seconds else info.seconds
            except ValueError:
                problems.append(f'第 {n} 行：看不懂的时间「{item}」')
                continue
            steps.append(Step(kind, 0, seconds, info.lit and bool(found['skip'] or found['late']), mark in '+＋'))
    axis = Axis(name or '新的轴', team, tuple(parts['opening']), tuple(parts['loop']),
                '\n'.join(scripts['script']), '\n'.join(scripts['opening_script']))
    problems = problems or structure_problems(axis) or ([] if draft else check(axis))
    if problems:
        raise AxisError(problems)
    return axis


def dump(axis):
    """写成 parse 能读回来的文字。"""
    lines = [f'名称: {axis.name}', f'队伍: {", ".join(axis.team)}']
    if getattr(axis, 'opening_script', ''):
        lines.extend(['[启动脚本]', axis.opening_script])
    if getattr(axis, 'script', ''):
        lines.extend(['[脚本]', axis.script])
    for title, steps in (('启动', axis.opening), ('循环', axis.loop)):
        if not steps:
            continue
        lines.append(f'[{title}]')
        first = None
        for step in steps:
            if step.kind == 'switch':
                name = axis.team[step.slot - 1] if 0 < step.slot <= len(axis.team) else EMPTY
                lines.append('+' * step.joined
                             + (str(step.slot) if name == EMPTY or re.search(r'[\s:：+＋]', name) else name))
                first = True
                continue
            if first is None:
                lines.append(EMPTY)
                first = True
            mark = (' ' if first else '') + '+' if step.joined else ' ' if first else ', '
            lines[-1] += mark + describe(step) + '?' * step.optional
            first = False
    return '\n'.join(lines) + '\n'


class Track:
    """打到第几步。中途换手时接着走。"""

    def __init__(self, axis):
        self.axis, self.n = axis, 0

    step = property(lambda self: self.axis.at(self.n))

    def ahead(self):
        """从下一步起往后的一整圈。"""
        return range(self.n + 1, max(self.n, len(self.axis.opening) - 1) + len(self.axis.loop) + 1)


class Store:
    """configs/axes 里的轴，一条一个文本文件；另记正在用哪一条。"""
    USING = '正在使用.txt'
    LONGEST = 40  # 文件名只取名字的前这么多字

    def __init__(self, folder=FOLDER):
        self.folder = Path(folder)

    def _file(self, name):
        return self.folder / (_FILE_UNSAFE.sub('_', name).strip(' .')[:self.LONGEST] + '.axis')

    def names(self):
        return sorted(p.stem for p in self.folder.glob('*.axis')) if self.folder.is_dir() else []

    def load(self, name, *, draft=False):
        """读不出来时抛 AxisError 或 OSError。"""
        names = self.names()
        if name not in names:
            raise FileNotFoundError(name)
        path = self.folder / (name + '.axis')
        if not path.is_file() or path.stem not in names:
            path = self._file(name)
        found = replace(parse(path.read_text('utf-8'), draft=draft), name=name)
        problems = structure_problems(found) or ([] if draft else check(found))
        if problems:
            raise AxisError(problems)
        return found

    def free(self, name):
        """不和已有的重名，按实际存成的文件名比较。

        名字有长度上限：太长时先截短，给序号留出位置，序号才不会被截掉。
        """
        if not isinstance(name, str):
            raise AxisError(['轴名必须是文字'])
        base = name.strip()
        if not base:
            raise AxisError(['轴名不能为空'])
        bad = _bad_controls(base)
        if bad:
            raise AxisError(['轴名里有不能用的控制字符（' + '、'.join(bad) + '）'])
        base = base[:NAME_LIMIT]
        names, n, found = {v.casefold() for v in self.names()}, 2, base
        while self._file(found).stem.casefold() in names:
            mark = f' {n}'
            found, n = base[:NAME_LIMIT - len(mark)] + mark, n + 1
        if name_problem(found):
            raise AxisError([name_problem(found)])
        return found

    def save(self, axis):
        problems = structure_problems(axis)
        if problems:
            raise AxisError(problems)
        path = self._file(axis.name)
        self.folder.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + '.tmp')
        temp.write_text(dump(axis), 'utf-8')
        os.replace(temp, path)
        return path.stem

    def delete(self, name):
        if name in self.names():
            (self.folder / (name + '.axis')).unlink(missing_ok=True)

    def using(self):
        path = self.folder / self.USING
        name = path.read_text('utf-8').strip() if path.is_file() else ''
        names = self.names()
        return name if name in names else names[0] if names else ''

    def use(self, name):
        if name not in self.names():
            raise AxisError([f'「{name}」这套轴不存在'])
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / self.USING
        temp = path.with_name(path.name + '.tmp')
        temp.write_text(name, 'utf-8')
        os.replace(temp, path)
