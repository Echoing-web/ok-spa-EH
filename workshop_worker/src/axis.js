const MAX_TEXT = 8000;
const MAX_LINES = 120;
const MAX_STEPS = 200;
const MAX_NAME = 40;
const MAX_MEMBER = 16;
const NAME_LIMIT = 30;
const TEAM_LIMIT = 4;
const TEAM_NAME_LIMIT = 20;
const SECTION_LIMIT = 256;
const TEXT_LIMIT = 65536;
const LINE_LIMIT = 1000;
const LINES_LIMIT = 500;
const EMPTY = '空';

const KINDS = {
  switch: { name: '切人', seconds: 0, longest: 0, lit: false },
  skill: { name: '技能', seconds: 0, longest: 0, lit: true },
  hold_skill: { name: '长按技能', seconds: 1, longest: 10, lit: true },
  ultimate: { name: '绝技', seconds: 0, longest: 0, lit: true },
  attack: { name: '普攻', seconds: 1.5, longest: 90, lit: false },
  charge: { name: '长按普攻', seconds: 1, longest: 10, lit: false },
  gauge: { name: '普攻到充满', seconds: 15, longest: 90, lit: false },
  dodge: { name: '闪避', seconds: 0, longest: 0, lit: false },
  wait: { name: '等待', seconds: 0.5, longest: 30, lit: false },
};

const NAME_ALIASES = {
  '技能': 'skill', 'e': 'skill', '战技': 'skill', '点按技能': 'skill',
  '长按技能': 'hold_skill', '长按e': 'hold_skill',
  '绝技': 'ultimate', 'q': 'ultimate', '大招': 'ultimate', '终结技': 'ultimate',
  '普攻': 'attack', 'a': 'attack', '平a': 'attack', '点按普攻': 'attack',
  '长按普攻': 'charge', '重击': 'charge', '蓄力': 'charge', '长按a': 'charge',
  '普攻到充满': 'gauge', '充满': 'gauge', '攒满': 'gauge',
  '闪避': 'dodge', 'shift': 'dodge',
  '等待': 'wait', '等': 'wait',
};

const SECTIONS = {
  '启动': ['opening', 'steps'], '开场': ['opening', 'steps'], '起手': ['opening', 'steps'],
  '循环': ['loop', 'steps'],
  '脚本': ['script', 'script'], '出招表': ['script', 'script'],
  '启动脚本': ['opening_script', 'script'], '开场脚本': ['opening_script', 'script'],
};

const ITEM_RE = /^(?<name>[^\d?？\s][^?？\s\d]*)\s*(?<skip>[?？])?\s*(?:(?<sec>\d+(?:\.\d+)?)\s*(?:秒|s)?)?\s*(?<late>[?？])?$/i;
const FILE_UNSAFE = /[\\/:*?"<>|\r\n\t]/g;

export class ScriptError extends Error {}

/** Python str.splitlines for already-newline-normalised text. */
function splitLines(text) {
  return text.split(/\r\n|\r|\n/);
}

function badControls(text) {
  const bad = new Set();
  for (const ch of text) {
    if (ch === '\n' || ch === '\r' || ch === '\t' || ch === '\uFEFF') continue;
    if (/[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}]/u.test(ch)) {
      bad.add('U+' + ch.codePointAt(0).toString(16).toUpperCase().padStart(4, '0'));
    }
  }
  return [...bad].sort();
}

function cpLength(value) {
  let n = 0;
  for (const _ of value) n += 1;
  return n;
}

function isPrintable(value) {
  for (const ch of value) {
    if (/[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}]/u.test(ch)) return false;
  }
  return true;
}

// ---- script DSL ----------------------------------------------------------

const MAX_SCRIPT = 1200;
const MAX_DSL_STEPS = 128;
const MAX_DEPTH = 3;
const DEFAULT_DROP = 15;
const LIT = new Set(['E', 'Q']);
const LEVELS = new Set(['full', 'empty']);
const SLOT_NAMES = ['ammo', 'charge', 'gauge', 'lance'];
const SCRIPT_KEYS = ['W', 'A', 'S', 'D', 'E', 'Q', 'F', 'SHIFT', 'SPACE', '1', '2', '3', '4'];
const WALK_KEYS = { W: 'w', S: 's', A: 'a', D: 'd' };
const MAX_ARG = {
  E: 0.8, Q: 0.8, holdE: 6, attack: 20, wait: 10, spend: 8,
  l_click: 3, r_click: 3, l_hold: 8, r_hold: 8, walk: 8, slot: 100,
};
const COMMAND_NAMES = new Set([
  'E', 'Q', 'holdE', 'attack', 'wait', 'switch', 'if_', 'until', 'full', 'empty',
  'slot', 'spend', 'keydown', 'keyup', 'mousedown', 'mouseup', 'l_click',
  'r_click', 'l_hold', 'r_hold', 'jump', 'walk', 'arc',
]);
const PYTHON_STATEMENT_WORDS = new Set([
  'import', 'from', 'def', 'class', 'for', 'while', 'if', 'elif', 'else', 'with',
  'try', 'except', 'finally', 'return', 'pass', 'lambda', 'assert', 'global',
  'nonlocal', 'del', 'raise', 'yield', 'async', 'await',
]);

function failNode(node, text) {
  const line = node && node.line ? node.line : 0;
  throw new ScriptError((line ? `第 ${line} 行：` : '') + text);
}

function formatG(value) {
  return Number.isInteger(value) ? String(value) : String(Number(value.toPrecision(12)));
}

function tokenizeScript(source) {
  const tokens = [];
  let i = 0;
  let line = 1;
  const push = (type, value, tokLine) => tokens.push({ type, value, line: tokLine });
  while (i < source.length) {
    const ch = source[i];
    if (ch === '\n') { push('NEWLINE', '\n', line); line += 1; i += 1; continue; }
    if (ch === '\r') { if (source[i + 1] === '\n') i += 1; push('NEWLINE', '\n', line); line += 1; i += 1; continue; }
    if (ch === ' ' || ch === '\t' || ch === '\f') { i += 1; continue; }
    if (ch === '#') { while (i < source.length && source[i] !== '\n' && source[i] !== '\r') i += 1; continue; }
    if ('(),:;=+-'.includes(ch)) {
      if (ch === '=' && source[i + 1] === '=') throw new ScriptError(`第 ${line} 行：语法错误`);
      push(ch, ch, line); i += 1; continue;
    }
    if (ch === '"' || ch === "'") {
      const quote = ch; const startLine = line; i += 1; let out = '';
      while (i < source.length && source[i] !== quote) {
        if (source[i] === '\\') {
          i += 1;
          if (i >= source.length) break;
          const esc = source[i]; i += 1;
          if (esc === 'n') out += '\n'; else if (esc === 't') out += '\t';
          else if (esc === 'r') out += '\r'; else out += esc;
        } else {
          if (source[i] === '\n' || source[i] === '\r') throw new ScriptError(`第 ${startLine} 行：语法错误`);
          out += source[i]; i += 1;
        }
      }
      if (source[i] !== quote) throw new ScriptError(`第 ${startLine} 行：语法错误`);
      i += 1; push('STRING', out, startLine); continue;
    }
    if (/[0-9]/.test(ch) || (ch === '.' && /[0-9]/.test(source[i + 1] || ''))) {
      const match = /^(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?/.exec(source.slice(i));
      if (!match) throw new ScriptError(`第 ${line} 行：语法错误`);
      push('NUMBER', match[0], line); i += match[0].length; continue;
    }
    if (/[\p{ID_Start}_]/u.test(ch)) {
      let j = i + 1;
      while (j < source.length && /[\p{ID_Continue}]/u.test(source[j])) j += 1;
      push('IDENT', source.slice(i, j), line); i = j; continue;
    }
    throw new ScriptError(`第 ${line} 行：语法错误`);
  }
  push('EOF', '', line);
  return tokens;
}

class ScriptParser {
  constructor(tokens) { this.tokens = tokens; this.pos = 0; }

  peek() { return this.tokens[this.pos]; }

  next() { const token = this.tokens[this.pos]; this.pos += 1; return token; }

  expect(type) {
    const token = this.peek();
    if (token.type !== type) throw new ScriptError(`第 ${token.line} 行：语法错误`);
    this.pos += 1;
    return token;
  }

  skipSeparators() {
    while (this.peek().type === 'NEWLINE' || this.peek().type === ';') this.next();
  }

  parseProgram() {
    const statements = [];
    this.skipSeparators();
    while (this.peek().type !== 'EOF') {
      const first = this.peek();
      if (first.type === 'IDENT' && PYTHON_STATEMENT_WORDS.has(first.value)) {
        failNode({ line: first.line }, '只允许指令表达式，不能赋值、导入或定义函数');
      }
      if (first.type === 'IDENT' && this.tokens[this.pos + 1].type === '=') {
        failNode({ line: first.line }, '只允许指令表达式，不能赋值、导入或定义函数');
      }
      const line = first.line;
      const items = [];
      let tuple = false;
      if (this.peek().type === '(') {
        items.push(this.parseExpression());
      } else {
        items.push(this.parseExpression());
      }
      while (this.peek().type === ',') {
        tuple = true;
        this.next();
        if (this.peek().type === 'NEWLINE' || this.peek().type === ';' || this.peek().type === 'EOF') break;
        items.push(this.parseExpression());
      }
      if (this.peek().type === '=') {
        failNode({ line }, '只允许指令表达式，不能赋值、导入或定义函数');
      }
      if (this.peek().type !== 'NEWLINE' && this.peek().type !== ';' && this.peek().type !== 'EOF') {
        throw new ScriptError(`第 ${this.peek().line} 行：语法错误`);
      }
      statements.push(tuple ? { type: 'tuple', elts: items, line } : items[0]);
      this.skipSeparators();
    }
    return statements;
  }

  parseExpression() {
    const token = this.peek();
    if (token.type === 'IDENT') {
      this.next();
      if (this.peek().type === '(') {
        return this.parseCall(token);
      }
      if (token.value === 'True' || token.value === 'False') {
        return { type: 'const', value: token.value === 'True', line: token.line };
      }
      if (token.value === 'None') return { type: 'const', value: null, line: token.line };
      return { type: 'name', name: token.value, line: token.line };
    }
    if (token.type === 'NUMBER') {
      this.next();
      return { type: 'number', value: Number(token.value), isInt: !/[.eE]/.test(token.value), line: token.line };
    }
    if (token.type === 'STRING') {
      this.next();
      return { type: 'string', value: token.value, line: token.line };
    }
    if (token.type === '-') {
      this.next();
      const operand = this.parseExpression();
      return { type: 'unary', op: '-', operand, line: token.line };
    }
    if (token.type === '(') {
      this.next();
      if (this.peek().type === ')') { this.next(); return { type: 'tuple', elts: [], line: token.line }; }
      const items = [this.parseExpression()];
      let tuple = false;
      while (this.peek().type === ',') {
        tuple = true;
        this.next();
        if (this.peek().type === ')') break;
        items.push(this.parseExpression());
      }
      this.expect(')');
      return tuple ? { type: 'tuple', elts: items, line: token.line } : items[0];
    }
    throw new ScriptError(`第 ${token.line} 行：语法错误`);
  }

  parseCall(funcToken) {
    this.expect('(');
    const args = [];
    let hasKeywords = false;
    if (this.peek().type === ')') {
      this.next();
      return { type: 'call', func: funcToken.value, args, hasKeywords, line: funcToken.line };
    }
    while (true) {
      if (this.peek().type === ',') throw new ScriptError(`第 ${this.peek().line} 行：语法错误`);
      if (this.peek().type === 'IDENT' && this.tokens[this.pos + 1].type === '=') {
        hasKeywords = true;
        this.next(); this.next();
        this.parseExpression();
      } else {
        args.push(this.parseExpression());
      }
      if (this.peek().type === ',') { this.next(); continue; }
      break;
    }
    this.expect(')');
    return { type: 'call', func: funcToken.value, args, hasKeywords, line: funcToken.line };
  }
}

function numValue(node, what) {
  if (node && node.type === 'number') {
    if (!Number.isFinite(node.value)) failNode(node, `${what}的数字超出范围`);
    return node.value;
  }
  if (node && node.type === 'unary' && node.op === '-') {
    return -numValue(node.operand, what);
  }
  failNode(node, `${what}需要数字参数`);
}

function nameValue(node, what) {
  if (node && node.type === 'name') return node.name.toUpperCase();
  if (node && node.type === 'string') return node.value.trim().toUpperCase();
  failNode(node, `${what}需要一个键名`);
}

function scriptKey(node) {
  let key;
  if (node && node.type === 'number' && node.isInt) key = String(node.value);
  else key = nameValue(node, 'keydown');
  if (!SCRIPT_KEYS.includes(key)) {
    failNode(node, `不支持的按键 ${key}，可用：${SCRIPT_KEYS.join('、')}`);
  }
  return key;
}

function slotValue(node) {
  const value = numValue(node, 'switch');
  if (!Number.isInteger(value) || value < 1 || value > 4) {
    failNode(node, 'switch 只接受 1 到 4 的槽位');
  }
  return value;
}

function secondsValue(node, name, defaultValue = null) {
  const limit = MAX_ARG[name];
  if (!node) {
    if (defaultValue === null) failNode(node, `${name} 需要一个秒数参数`);
    return defaultValue;
  }
  const value = numValue(node, name);
  if (value < 0 || value > limit) failNode(node, `${name} 的秒数应在 0 到 ${formatG(limit)} 之间`);
  return value;
}

function slotNameValue(node) {
  const name = nameValue(node, '资源槽').toLowerCase();
  if (!SLOT_NAMES.includes(name)) failNode(node, `资源槽名只能是 ${SLOT_NAMES.join('、')}`);
  return name;
}

function compileCondition(node) {
  if (node && node.type === 'name') {
    if (LIT.has(node.name)) return ['lit', node.name];
    if (LEVELS.has(node.name)) return [node.name];
    failNode(node, `不认识的条件 ${node.name}；可用：E、Q、full、empty、slot、spend`);
  }
  if (node && node.type === 'call') {
    const name = node.func;
    const args = node.args;
    if (node.hasKeywords) failNode(node, `${name} 不接受关键字参数`);
    if (LIT.has(name)) {
      if (args.length) failNode(node, `${name} 作为条件不接受参数`);
      return ['lit', name];
    }
    if (LEVELS.has(name)) {
      if (args.length) failNode(node, `${name} 不接受参数`);
      return [name];
    }
    if (name === 'slot') {
      if (args.length > 2) failNode(node, 'slot 最多接受两个参数');
      const limit = args.length ? numValue(args[0], 'slot') : 30;
      if (limit < 1 || limit > 100) failNode(node, 'slot 的百分比应在 1 到 100 之间');
      const which = args.length > 1 ? slotNameValue(args[1]) : null;
      return ['slot', limit, which];
    }
    if (name === 'spend') {
      if (args.length > 3) failNode(node, 'spend 最多接受三个参数');
      const window = secondsValue(args[0] || null, 'spend', 2);
      if (!window) failNode(node, 'spend 的窗口必须大于 0');
      let drop = DEFAULT_DROP;
      if (args.length > 1) {
        drop = numValue(args[1], 'spend');
        if (drop < 1 || drop > 100) failNode(node, 'spend 的下降百分点应在 1 到 100 之间');
      }
      const which = args.length > 2 ? slotNameValue(args[2]) : null;
      return ['spend', window, drop, which];
    }
    failNode(node, `${name} 不能作为条件；可用：E、Q、full、empty、slot、spend`);
  }
  if (node && (node.type === 'name' || node.type === 'const' || node.type === 'string' || node.type === 'number')) {
    failNode(node, '条件只能是 E、Q、full、empty、slot 或 spend');
  }
  if (node && node.type === 'string') failNode(node, '条件只能是 E、Q、full、empty、slot 或 spend');
  failNode(node, '无法识别这个条件');
}

function compileAction(node, depth) {
  let name;
  let args = [];
  let hasKeywords = false;
  if (node && node.type === 'name') {
    name = node.name;
  } else if (node && node.type === 'call') {
    name = node.func;
    args = node.args;
    hasKeywords = node.hasKeywords;
    if (hasKeywords) failNode(node, `${name} 不接受关键字参数`);
  } else {
    failNode(node, '只允许指令表达式');
  }
  if (!COMMAND_NAMES.has(name)) failNode(node, `未知指令 ${name}`);
  if (name === 'if_' || name === 'until') {
    if (depth >= MAX_DEPTH) failNode(node, '条件或循环嵌套过深');
    if (!args.length) failNode(node, `${name} 需要一个条件`);
    const condition = compileCondition(args[0]);
    const branch = args.slice(1).map((item) => compileAction(item, depth + 1));
    if (!branch.length) failNode(node, `${name} 至少需要一个目标指令`);
    if (name === 'until') {
      if (branch.length !== 1) failNode(node, 'until 只接受一个重复指令');
      if (!['skill', 'attack', 'hold_skill', 'click'].includes(branch[0][0])) {
        failNode(node, 'until 里只能放 E、Q、attack、holdE、l_click 或 l_hold');
      }
      return ['until', condition, branch[0]];
    }
    return ['if', condition, branch];
  }
  if (LIT.has(name)) {
    if (args.length > 1) failNode(node, `${name} 最多接受一个按下秒数参数`);
    return ['skill', name, secondsValue(args[0] || null, name, 0)];
  }
  if (name === 'holdE') {
    if (args.length > 1) failNode(node, 'holdE 最多接受一个秒数参数');
    return ['hold_skill', secondsValue(args[0] || null, name)];
  }
  if (name === 'attack') {
    if (args.length > 1) failNode(node, 'attack 最多接受一个秒数参数');
    return ['attack', secondsValue(args[0] || null, name, 1.5)];
  }
  if (name === 'wait') {
    if (args.length > 1) failNode(node, 'wait 最多接受一个秒数参数');
    return ['wait', secondsValue(args[0] || null, name)];
  }
  if (name === 'switch') {
    if (args.length !== 1) failNode(node, 'switch 需要一个槽位');
    return ['switch', slotValue(args[0])];
  }
  if (LEVELS.has(name) || name === 'slot' || name === 'spend') {
    failNode(node, `${name} 只能作为条件，不能当指令`);
  }
  if (name === 'keydown' || name === 'keyup') {
    if (args.length !== 1) failNode(node, `${name} 需要一个键名`);
    return [name, scriptKey(args[0])];
  }
  if (name === 'mousedown' || name === 'mouseup') {
    if (args.length) failNode(node, `${name} 不接受参数`);
    return [name];
  }
  if (['l_click', 'r_click', 'l_hold', 'r_hold'].includes(name)) {
    if (args.length > 1) failNode(node, `${name} 最多接受一个持续时间参数`);
    const defaultValue = name.endsWith('click') ? 0.01 : 1.5;
    const button = name.startsWith('l_') ? 'left' : 'right';
    const kind = name.endsWith('click') ? 'click' : 'hold_mouse';
    return [kind, button, secondsValue(args[0] || null, name, defaultValue)];
  }
  if (name === 'jump' || name === 'arc') {
    if (args.length) failNode(node, `${name} 不接受参数`);
    return [name];
  }
  if (name === 'walk') {
    if (args.length !== 2) failNode(node, 'walk 需要方向和秒数，例如 walk(W, 0.5)');
    const direction = nameValue(args[0], 'walk');
    if (!Object.prototype.hasOwnProperty.call(WALK_KEYS, direction)) {
      failNode(node, 'walk 的方向只能是 W、A、S、D');
    }
    return ['walk', WALK_KEYS[direction], secondsValue(args[1], 'walk')];
  }
  failNode(node, `未知指令 ${name}`);
}

function countNodes(nodes) {
  let total = 0;
  for (const node of nodes) {
    total += 1;
    if (node[0] === 'if') total += countNodes(node[2]);
    else if (node[0] === 'until') total += 1;
  }
  return total;
}

function pairProblems(nodes) {
  const active = new Map();
  const problems = [];
  const add = (key, label) => active.set(key, label);
  const del = (key) => active.delete(key);
  const walk = (items) => {
    for (const node of items) {
      const kind = node[0];
      if (kind === 'keydown') {
        const key = `key:${node[1]}`;
        if (active.has(key)) problems.push(`按键 ${node[1]} 已经按住了，不能再按一次`);
        add(key, node[1]);
      } else if (kind === 'keyup') {
        const key = `key:${node[1]}`;
        if (!active.has(key)) problems.push(`松开 ${node[1]} 之前没有对应的 keydown`);
        del(key);
      } else if (kind === 'mousedown') {
        const key = 'mouse:left';
        if (active.has(key)) problems.push('鼠标左键已经按住了，不能再按一次');
        add(key, 'left');
      } else if (kind === 'mouseup') {
        const key = 'mouse:left';
        if (!active.has(key)) problems.push('松开鼠标左键之前没有对应的 mousedown');
        del(key);
      } else if (kind === 'if') {
        problems.push(...pairProblems(node[2]));
      } else if (kind === 'until') {
        const branch = [node[2]];
        if (node[2][0] === 'if' || node[2][0] === 'until') problems.push(...pairProblems(branch));
      }
    }
  };
  walk(nodes);
  for (const [key, name] of [...active.entries()].sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))) {
    if (key.startsWith('key:')) problems.push(`keydown(${name}) 没有对应的 keyup(${name})`);
    else problems.push('mousedown 没有对应的 mouseup');
  }
  return problems;
}

export function compileScript(text, label = '脚本') {
  if (typeof text !== 'string') throw new ScriptError(`${label}必须是文本`);
  const source = text.trim();
  if (!source) return { nodes: [], source: '' };
  if (cpLength(source) > MAX_SCRIPT) throw new ScriptError(`${label}不能超过 ${MAX_SCRIPT} 个字符`);
  let statements;
  try {
    statements = new ScriptParser(tokenizeScript(source)).parseProgram();
  } catch (error) {
    if (error instanceof ScriptError) throw error;
    throw new ScriptError(`第 1 行：语法错误`);
  }
  const nodes = [];
  for (const statement of statements) {
    if (statement.type === 'tuple') {
      for (const item of statement.elts) nodes.push(compileAction(item, 0));
    } else if (statement.type === 'name' && PYTHON_STATEMENT_WORDS.has(statement.name)) {
      failNode(statement, '只允许指令表达式，不能赋值、导入或定义函数');
    } else {
      nodes.push(compileAction(statement, 0));
    }
  }
  if (countNodes(nodes) > MAX_DSL_STEPS) throw new ScriptError('指令过多');
  const pairs = pairProblems(nodes);
  if (pairs.length) throw new ScriptError(pairs.slice(0, 4).join('；'));
  return { nodes, source };
}

export function validateScript(text, label = '脚本') {
  try {
    compileScript(text, label);
    return null;
  } catch (error) {
    return error instanceof ScriptError ? error.message : String(error);
  }
}

export function switchSlots(nodes) {
  const result = [];
  for (const node of nodes) {
    if (node[0] === 'switch') result.push(node[1]);
    else if (node[0] === 'if') result.push(...switchSlots(node[2]));
    else if (node[0] === 'until' && node[2][0] === 'switch') result.push(node[2][1]);
  }
  return result;
}

// ---- axis model ----------------------------------------------------------

function nameProblem(name) {
  if (typeof name !== 'string') return '轴名必须是文字';
  if (!name || !name.trim()) return '轴名不能为空';
  if (name !== name.trim()) return '轴名前后不能有空格';
  const bad = badControls(name);
  if (bad.length) return `轴名里有不能用的控制字符（${bad.join('、')}）`;
  if (cpLength(name) > NAME_LIMIT) return `轴名最多 ${NAME_LIMIT} 个字`;
  const stem = name.replace(FILE_UNSAFE, '_').replace(/^[ .]+|[ .]+$/g, '');
  if (!stem) return '轴名里要有能保存成文件名的文字';
  return '';
}

function teamProblems(team) {
  const found = [];
  if (!Array.isArray(team)) return ['队伍必须是按顺序排列的名字'];
  if (team.length > TEAM_LIMIT) found.push(`队伍最多 ${TEAM_LIMIT} 个人`);
  team.forEach((name, index) => {
    const n = index + 1;
    if (typeof name !== 'string') { found.push(`${n} 号位的名字必须是文字`); return; }
    const bad = badControls(name);
    if (bad.length) found.push(`${n} 号位里有不能用的控制字符（${bad.join('、')}）`);
    else if (name !== name.trim() || !name) found.push(`${n} 号位的名字不能为空，前后也不能有空格`);
    else if (name !== EMPTY && cpLength(name) > TEAM_NAME_LIMIT) found.push(`${n} 号位的名字最多 ${TEAM_NAME_LIMIT} 个字`);
  });
  return found;
}

function structureProblems(axis) {
  const found = [];
  const problem = nameProblem(axis.name);
  if (problem) found.push(problem);
  found.push(...teamProblems(axis.team));
  let scriptFound = false;
  for (const [title, text] of [['启动脚本', axis.opening_script || ''], ['脚本', axis.script || '']]) {
    if (text === '' || text === null) continue;
    scriptFound = true;
    if (typeof text !== 'string') { found.push(`「${title}」必须是文本`); continue; }
    const bad = badControls(text);
    if (bad.length) { found.push(`「${title}」里有不能用的控制字符（${bad.join('、')}）`); continue; }
    if (cpLength(text) > TEXT_LIMIT) { found.push(`「${title}」太长了（最多 ${TEXT_LIMIT} 个字符）`); continue; }
    try { compileScript(text, title); } catch (error) { found.push(`「${title}」：${error.message}`); }
  }
  if (scriptFound && ((axis.opening && axis.opening.length) || (axis.loop && axis.loop.length))) {
    found.push('脚本和普通步骤不能写在同一套轴里');
  }
  for (const [title, steps] of [['启动', axis.opening], ['循环', axis.loop]]) {
    if (!Array.isArray(steps)) { found.push(`「${title}」的步骤格式不对`); continue; }
    if (steps.length > SECTION_LIMIT) found.push(`「${title}」最多 ${SECTION_LIMIT} 步`);
    steps.forEach((step, index) => {
      const i = index + 1;
      if (!step || typeof step !== 'object') { found.push(`「${title}」第 ${i} 步：步骤格式不对`); return; }
      const info = KINDS[step.kind];
      if (!info) { found.push(`「${title}」第 ${i} 步：不认识的动作「${step.kind}」`); return; }
      if (typeof step.seconds !== 'number' || !Number.isFinite(step.seconds) || step.seconds < 0) {
        found.push(`「${title}」第 ${i} 步：${info.name}的时间不对`);
      } else if (!info.longest && step.seconds !== 0) {
        found.push(`「${title}」第 ${i} 步：${info.name}不能设置持续时间`);
      }
      if (typeof step.optional !== 'boolean' || typeof step.joined !== 'boolean') {
        found.push(`「${title}」第 ${i} 步：可选/合轴必须是开关值`);
      }
      if (step.kind === 'switch') {
        if (!Number.isInteger(step.slot) || step.slot < 1 || step.slot > TEAM_LIMIT) {
          found.push(`「${title}」第 ${i} 步：切人位置只能是 1～${TEAM_LIMIT}`);
        }
        if (step.seconds !== 0 || step.optional) {
          found.push(`「${title}」第 ${i} 步：切人不能带时间或「没亮就跳过」`);
        }
      }
    });
  }
  return found;
}

function checkAxis(axis) {
  const found = structureProblems(axis);
  const people = axis.team.filter((name) => name !== EMPTY);
  if (!people.length) found.push('还没选队伍');
  if (new Set(people).size !== people.length) found.push('队伍里有重复的角色');
  const scriptAxis = Boolean(axis.opening_script || axis.script);
  if (scriptAxis) {
    if (!String(axis.script || '').trim()) found.push('脚本里还没有循环步骤');
    else {
      let program = null;
      try { program = compileScript(axis.script, '脚本'); } catch { program = null; }
      if (program) {
        if (!program.nodes.length) found.push('脚本里还没有步骤');
        for (const slot of switchSlots(program.nodes)) {
          if (!(slot > 0 && slot <= axis.team.length && axis.team[slot - 1] !== EMPTY)) {
            found.push(`脚本：队伍里没有 ${slot} 号位`);
          }
        }
      }
    }
    const openingText = axis.opening_script || '';
    if (openingText.trim()) {
      let openingNodes = [];
      try { openingNodes = compileScript(openingText, '启动脚本').nodes; } catch { openingNodes = []; }
      for (const slot of switchSlots(openingNodes)) {
        if (!(slot > 0 && slot <= axis.team.length && axis.team[slot - 1] !== EMPTY)) {
          found.push(`启动脚本：队伍里没有 ${slot} 号位`);
        }
      }
    }
    return found;
  }
  if (!Array.isArray(axis.loop) || !axis.loop.length) found.push('循环里还没有步骤');
  for (const [title, steps] of [['启动', axis.opening], ['循环', axis.loop]]) {
    if (!Array.isArray(steps)) continue;
    if (steps.length && steps[0].kind !== 'switch') found.push(`「${title}」的第一步要先选谁上场`);
    steps.forEach((step, index) => {
      const i = index + 1;
      const info = KINDS[step.kind];
      if (!info) return;
      if (step.kind === 'switch') {
        if (!(step.slot > 0 && step.slot <= axis.team.length && axis.team[step.slot - 1] !== EMPTY)) {
          found.push(`「${title}」第 ${i} 步：队伍里没有 ${step.slot} 号位`);
        }
      } else if (info.longest && !(step.seconds > 0 && step.seconds <= info.longest)) {
        found.push(`「${title}」第 ${i} 步：${info.name}的时间要在 0 到 ${formatG(info.longest)} 秒之间`);
      }
    });
  }
  const loop = Array.isArray(axis.loop) ? axis.loop : [];
  if (loop.length && loop.every((s) => s && s.kind in KINDS)) {
    if (!loop.some((s) => s.seconds || (KINDS[s.kind].lit && !s.optional))) {
      found.push('循环里至少要有一步普攻、等待，或必须放出来的技能');
    }
  }
  return found;
}

function axisSlot(word, team) {
  if (['1', '2', '3', '4'].includes(word)) return Number(word);
  const name = word.trim();
  const index = team.indexOf(name);
  return index >= 0 ? index + 1 : 0;
}

function parseAxisText(text, draft = false) {
  if (typeof text !== 'string') throw new Error('轴的文字必须是字符串');
  if (cpLength(text) > TEXT_LIMIT) throw new Error(`轴的文字太长了（最多 ${TEXT_LIMIT} 个字符）`);
  const bad = badControls(text);
  if (bad.length) throw new Error(`轴里有不能用的控制字符（${bad.join('、')}）`);
  const rawLines = splitLines(text.replace(/\uFEFF/g, ''));
  if (rawLines.length > LINES_LIMIT) throw new Error(`轴最多 ${LINES_LIMIT} 行`);
  let name = '';
  let team = [];
  const parts = { opening: [], loop: [] };
  const scripts = { script: [], opening_script: [] };
  let section = 'loop';
  let mode = 'steps';
  let problems = [];
  rawLines.forEach((raw, idx) => {
    const n = idx + 1;
    if (cpLength(raw) > LINE_LIMIT) {
      problems.push(`第 ${n} 行：太长了（最多 ${LINE_LIMIT} 个字符）`);
      return;
    }
    const line = raw.split('#')[0].trim();
    if (!line) return;
    const title = /^[\[【]\s*(.+?)\s*[\]】]$/.exec(line);
    if (title) {
      const found = SECTIONS[title[1]];
      if (!found) {
        problems.push(`第 ${n} 行：不认识的段落「${title[1]}」，只有「启动」「循环」「脚本」和「启动脚本」`);
        section = 'loop'; mode = 'steps';
      } else {
        [section, mode] = found;
      }
      return;
    }
    const head = /^(名称|队伍)\s*[:：]\s*(.*)$/.exec(line);
    if (head && head[1] === '名称') { name = head[2].trim(); return; }
    if (head) {
      team = head[2].split(/[,，、/]/).map((v) => v.trim()).filter(Boolean);
      if (team.length > TEAM_LIMIT) problems.push(`第 ${n} 行：队伍最多 ${TEAM_LIMIT} 个人`);
      return;
    }
    if (mode === 'script') { scripts[section].push(line); return; }
    const person = /^([+＋]?)\s*([^\s:：+＋]+)[\s:：]*(.*)$/.exec(line);
    if (!person) { problems.push(`第 ${n} 行：看不懂「${line}」`); return; }
    const steps = parts[section];
    const who = person[2];
    if (who !== EMPTY) {
      const slot = axisSlot(who, team);
      if (!slot) {
        problems.push(team.length ? `第 ${n} 行：队伍里没有「${who}」` : `第 ${n} 行：要先写「队伍: …」`);
        return;
      }
      steps.push({ kind: 'switch', slot, seconds: 0, optional: false, joined: Boolean(person[1]) });
    }
    const rest = ',' + person[3];
    const pieces = rest.split(/([+＋,，、;；])/);
    for (let p = 1; p < pieces.length; p += 2) {
      const mark = pieces[p];
      const item = (pieces[p + 1] || '').trim();
      if (!item) continue;
      const found = ITEM_RE.exec(item);
      const kind = found && NAME_ALIASES[(found.groups.name || '').toLowerCase()];
      if (!kind) { problems.push(`第 ${n} 行：不认识的动作「${item}」`); continue; }
      const info = KINDS[kind];
      let seconds;
      try {
        seconds = found.groups.sec && info.seconds ? Number(found.groups.sec) : info.seconds;
      } catch {
        problems.push(`第 ${n} 行：看不懂的时间「${item}」`); continue;
      }
      if (!Number.isFinite(seconds)) { problems.push(`第 ${n} 行：看不懂的时间「${item}」`); continue; }
      steps.push({
        kind, slot: 0, seconds,
        optional: Boolean(info.lit && (found.groups.skip || found.groups.late)),
        joined: mark === '+' || mark === '＋',
      });
    }
  });
  const axis = {
    name: name || '新的轴',
    team,
    opening: parts.opening,
    loop: parts.loop,
    script: scripts.script.join('\n'),
    opening_script: scripts.opening_script.join('\n'),
  };
  if (!problems.length) problems = structureProblems(axis);
  if (!problems.length && !draft) problems = checkAxis(axis);
  if (problems.length) {
    const error = new Error(problems.join('；'));
    error.problems = problems;
    throw error;
  }
  return axis;
}

export function validateAxisData(payload) {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)
      || Object.keys(payload).length !== 1 || !Object.prototype.hasOwnProperty.call(payload, 'text')) {
    throw new Error('战斗轴数据格式不对：只能有一项文字。');
  }
  const text = payload.text;
  if (typeof text !== 'string' || !text.trim()) throw new Error('战斗轴内容是空的。');
  if (cpLength(text) > MAX_TEXT) throw new Error('战斗轴内容太长（最多 8000 字）。');
  const lines = text.split('\n');
  if (lines.length > MAX_LINES) throw new Error('战斗轴行数太多（最多 120 行）。');
  for (const line of lines) {
    if (!isPrintable(line)) throw new Error('战斗轴含有不可见的控制字符。');
  }
  let axis;
  try {
    axis = parseAxisText(text, false);
  } catch (error) {
    const detail = (error.problems || [error.message]).slice(0, 3).join('；');
    throw new Error(`这条轴不能用：${detail}`);
  }
  const name = axis.name.trim().split(/\s+/).filter(Boolean).join(' ');
  if (cpLength(name) > Math.min(MAX_NAME, NAME_LIMIT)) {
    throw new Error('战斗轴名称太长（最多 30 字）。');
  }
  const problem = nameProblem(name);
  if (problem) throw new Error(`战斗轴名称不对：${problem}`);
  const steps = axis.opening.concat(axis.loop);
  if (steps.length > MAX_STEPS) throw new Error('战斗轴步骤太多（最多 200 步）。');
  for (const member of axis.team) {
    if (typeof member === 'string' && cpLength(member) > MAX_MEMBER) {
      throw new Error('战斗轴里的角色名太长（最多 16 字）。');
    }
  }
  const cleaned = { ...axis, name };
  const problems = structureProblems(cleaned).concat(checkAxis(cleaned));
  if (problems.length) throw new Error(`这条轴不能用：${problems.slice(0, 3).join('；')}`);
  return cleaned;
}
