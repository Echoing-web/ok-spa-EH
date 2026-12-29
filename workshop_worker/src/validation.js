export class ServiceError extends Error {
  constructor(message, status, code) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

export class BadRequest extends ServiceError {
  constructor(message, code = 'bad_request') { super(message, 400, code); }
}

export class ValidationFailed extends BadRequest {
  constructor(message) { super(message, 'validation_failed'); }
}

export class Unauthorized extends ServiceError {
  constructor(message) { super(message, 401, 'unauthorized'); }
}

export class Forbidden extends ServiceError {
  constructor(message) { super(message, 403, 'forbidden'); }
}

export class NotFound extends ServiceError {
  constructor(message) { super(message, 404, 'not_found'); }
}

export class Conflict extends ServiceError {
  constructor(message) { super(message, 409, 'conflict'); }
}

export class PayloadTooLarge extends ServiceError {
  constructor(message) { super(message, 413, 'payload_too_large'); }
}

export class RateLimited extends ServiceError {
  constructor(message) { super(message, 429, 'rate_limited'); }
}

export const MAX_PLUGIN_BYTES = 8 * 1024 * 1024;
export const MAX_DATA_BYTES = 256 * 1024;
export const MAX_COVER_BYTES = 256 * 1024;
export const MAX_REQUEST_BYTES = 16 * 1024 * 1024;
export const MAX_COMMENT_CHARS = 500;
export const MAX_REPORT_CHARS = 200;
export const MAX_UNPACKED_BYTES = 64 * 1024 * 1024;
export const MAX_ARCHIVE_MEMBERS = 10_000;

const SLUG = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const RESERVED = /^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])$/;
const LOGIN = /^[A-Za-z0-9][A-Za-z0-9_.-]{2,23}$/;
const VERSION = /^v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})$/;
const KINDS = new Set(['plugin:1', 'axis:1']);
const ALLOWED_LICENSES = [
  'AGPL-3.0-or-later', 'Apache-2.0', 'BSD-2-Clause', 'BSD-3-Clause',
  'CC-BY-4.0', 'CC-BY-SA-4.0', 'CC0-1.0', 'GPL-3.0-or-later',
  'ISC', 'LGPL-3.0-or-later', 'MIT', 'MPL-2.0',
];
export const ALLOWED_LICENSE_SET = new Set(ALLOWED_LICENSES);
export const DEFAULT_LICENSE = 'AGPL-3.0-or-later';
export const WORK_KINDS = [['axis', 1], ['plugin', 1]];

export function cpLength(value) {
  let n = 0;
  for (const _ of value) n += 1;
  return n;
}

export function versionTuple(value) {
  const match = typeof value === 'string' ? VERSION.exec(value) : null;
  if (!match) throw new Error('invalid workshop version');
  return [Number(match[1]), Number(match[2]), Number(match[3])];
}

export function compareVersionTuple(a, b) {
  for (let i = 0; i < 3; i += 1) {
    if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1;
  }
  return 0;
}

export function decodeUtf8(bytes) {
  try {
    return new TextDecoder('utf-8', { fatal: true }).decode(bytes);
  } catch {
    throw new ValidationFailed('JSON 格式无效');
  }
}

export function parseJsonStrictBytes(bytes) {
  let text;
  try {
    text = new TextDecoder('utf-8', { fatal: true }).decode(bytes).replace(/^\uFEFF/, '');
  } catch {
    throw new ValidationFailed('JSON 格式无效');
  }
  return parseJsonStrictText(text);
}

export function parseJsonStrictText(text) {
  let pos = 0;
  const fail = (message = 'JSON 格式无效') => { throw new ValidationFailed(message); };
  const skip = () => {
    while (pos < text.length && ' \t\r\n'.includes(text[pos])) pos += 1;
  };
  const stringToken = () => {
    if (text[pos] !== '"') fail();
    pos += 1;
    let out = '';
    while (pos < text.length) {
      const ch = text[pos];
      if (ch === '"') { pos += 1; return out; }
      if (ch.charCodeAt(0) < 0x20) fail();
      if (ch === '\\') {
        pos += 1;
        if (pos >= text.length) fail();
        const esc = text[pos];
        pos += 1;
        if (esc === '"' || esc === '\\' || esc === '/') out += esc;
        else if (esc === 'b') out += '\b';
        else if (esc === 'f') out += '\f';
        else if (esc === 'n') out += '\n';
        else if (esc === 'r') out += '\r';
        else if (esc === 't') out += '\t';
        else if (esc === 'u') {
          const hex = text.slice(pos, pos + 4);
          if (!/^[0-9a-fA-F]{4}$/.test(hex)) fail();
          pos += 4;
          out += String.fromCharCode(parseInt(hex, 16));
        } else fail();
      } else {
        out += ch;
        pos += 1;
      }
    }
    return fail();
  };
  const value = () => {
    skip();
    if (pos >= text.length) fail();
    const ch = text[pos];
    if (ch === '{') {
      pos += 1;
      const obj = Object.create(null);
      skip();
      if (text[pos] === '}') { pos += 1; return obj; }
      while (true) {
        skip();
        const key = stringToken();
        if (Object.prototype.hasOwnProperty.call(obj, key)) fail('JSON 含有重复字段');
        skip();
        if (text[pos] !== ':') fail();
        pos += 1;
        obj[key] = value();
        skip();
        if (text[pos] === ',') { pos += 1; continue; }
        if (text[pos] === '}') { pos += 1; return obj; }
        fail();
      }
    }
    if (ch === '[') {
      pos += 1;
      const arr = [];
      skip();
      if (text[pos] === ']') { pos += 1; return arr; }
      while (true) {
        arr.push(value());
        skip();
        if (text[pos] === ',') { pos += 1; continue; }
        if (text[pos] === ']') { pos += 1; return arr; }
        fail();
      }
    }
    if (ch === '"') return stringToken();
    if (text.startsWith('true', pos)) { pos += 4; return true; }
    if (text.startsWith('false', pos)) { pos += 5; return false; }
    if (text.startsWith('null', pos)) { pos += 4; return null; }
    if (text.startsWith('NaN', pos) || text.startsWith('Infinity', pos) || text.startsWith('-Infinity', pos)) {
      fail('JSON 含有无效数字');
    }
    const match = /^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?/.exec(text.slice(pos));
    if (!match) fail();
    pos += match[0].length;
    const number = Number(match[0]);
    if (!Number.isFinite(number)) fail('JSON 含有无效数字');
    return number;
  };
  const result = value();
  skip();
  if (pos !== text.length) fail();
  return result;
}

function hasForbiddenChars(value, multiline) {
  for (const ch of value) {
    const code = ch.codePointAt(0);
    if (ch === '<' || ch === '>' || code === 0 || code === 127) return true;
    if (code < 32 && !(multiline && (ch === '\n' || ch === '\r' || ch === '\t'))) return true;
  }
  return false;
}

export function isPrintable(value) {
  for (const ch of value) {
    if (/[\p{Cc}\p{Cf}\p{Cs}\p{Co}\p{Cn}\p{Zl}\p{Zp}]/u.test(ch)) return false;
  }
  return true;
}

export function textField(value, name, maximum, options = {}) {
  const { required = true, multiline = false, defaultValue = undefined } = options;
  if (value === undefined) value = null;
  if (value === null && defaultValue !== undefined) value = defaultValue;
  if (typeof value !== 'string') throw new ValidationFailed(`${name}必须是文本`);
  if (cpLength(value) > maximum) throw new ValidationFailed(`${name}最多 ${maximum} 个字符`);
  if (required && !value.trim()) throw new ValidationFailed(`${name}不能为空`);
  if (hasForbiddenChars(value, multiline)) throw new ValidationFailed(`${name}含有不允许的字符`);
  return value.trim();
}

export function slugField(value, { required = true } = {}) {
  if (!required && (value === null || value === undefined || value === '')) return '';
  const text = textField(value, '作品 ID', 64);
  const lowered = text.toLowerCase();
  if (!SLUG.test(lowered) || lowered.startsWith('oksp-') || RESERVED.test(lowered)) {
    throw new ValidationFailed('作品 ID 只能用小写字母、数字、下划线和连字符，且不能使用保留名');
  }
  return lowered;
}

export function loginField(value) {
  const text = textField(value, '用户名', 24);
  if (!LOGIN.test(text)) throw new ValidationFailed('用户名需为 3–24 位字母、数字、点、下划线或连字符');
  return text;
}

export function versionField(value, name = '版本') {
  const text = textField(value, name, 22);
  if (!VERSION.test(text)) throw new ValidationFailed(`${name}格式应为 1.2.3`);
  versionTuple(text);
  return text;
}

export function tagsField(value) {
  if (value === null || value === undefined) return [];
  if (!Array.isArray(value) || value.length > 8) throw new ValidationFailed('标签最多 8 个');
  const seen = [];
  for (const tag of value) {
    if (typeof tag !== 'string') throw new ValidationFailed('标签必须是文本');
    const cleaned = tag.trim();
    if (!cleaned || cpLength(cleaned) > 16 || hasForbiddenChars(cleaned, false) || !isPrintable(cleaned)) {
      throw new ValidationFailed('标签无效');
    }
    if (!seen.includes(cleaned)) seen.push(cleaned);
  }
  return seen;
}

export function licenseField(value) {
  if (value === null || value === undefined || value === '') return DEFAULT_LICENSE;
  const text = textField(value, '许可证', 40);
  if (!ALLOWED_LICENSE_SET.has(text)) throw new ValidationFailed('许可证不在支持的 SPDX 列表内');
  return text;
}

export function passwordField(value) {
  if (typeof value !== 'string' || cpLength(value) < 8 || cpLength(value) > 128) {
    throw new ValidationFailed('密码长度需为 8–128 个字符');
  }
  for (const ch of value) {
    const code = ch.codePointAt(0);
    if (code < 32 || code === 127) throw new ValidationFailed('密码不能包含控制字符');
  }
  return value;
}

export function commentBody(value) {
  const body = textField(value, '评论', MAX_COMMENT_CHARS, { multiline: true });
  if (body.split(/\r\n|\r|\n/).length > 12) throw new ValidationFailed('评论最多 12 行');
  return body;
}

export function reportReason(value) {
  return textField(value, '举报原因', MAX_REPORT_CHARS);
}

export function decodeBase64(value, name, maximum) {
  if (typeof value !== 'string' || !value) throw new ValidationFailed(`${name}不能为空`);
  if (value.length > 4 * Math.floor((maximum + 2) / 3) + 4) throw new ValidationFailed(`${name}超过大小限制`);
  if (value.length % 4 !== 0 || !/^[A-Za-z0-9+/]*={0,2}$/.test(value)) {
    throw new ValidationFailed(`${name}不是有效的 Base64`);
  }
  let binary;
  try { binary = atob(value); } catch { throw new ValidationFailed(`${name}不是有效的 Base64`); }
  if (!binary.length) throw new ValidationFailed(`${name}不能为空`);
  if (binary.length > maximum) throw new ValidationFailed(`${name}超过大小限制`);
  const out = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) out[i] = binary.charCodeAt(i);
  return out;
}

export function detectImageType(data) {
  const b = data;
  if (b.length >= 8 && b[0] === 0x89 && b[1] === 0x50 && b[2] === 0x4e && b[3] === 0x47
      && b[4] === 0x0d && b[5] === 0x0a && b[6] === 0x1a && b[7] === 0x0a) return 'image/png';
  if (b.length >= 3 && b[0] === 0xff && b[1] === 0xd8 && b[2] === 0xff) return 'image/jpeg';
  if (b.length >= 12 && String.fromCharCode(b[0], b[1], b[2], b[3]) === 'RIFF'
      && String.fromCharCode(b[8], b[9], b[10], b[11]) === 'WEBP') return 'image/webp';
  return null;
}

export function coverContent(contentB64, contentType) {
  if (contentB64 === null || contentB64 === undefined || contentB64 === '') return null;
  const data = decodeBase64(contentB64, '封面', MAX_COVER_BYTES);
  const detected = detectImageType(data);
  if (!detected) throw new ValidationFailed('封面仅支持 PNG、JPEG 或 WebP 图片');
  if (contentType && !['image/png', 'image/jpeg', 'image/webp'].includes(contentType)) {
    throw new ValidationFailed('封面类型无效');
  }
  return { data, contentType: detected };
}

export function validateMetadata(payload) {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
    throw new ValidationFailed('请求体必须是 JSON 对象');
  }
  const kind = payload.kind === undefined ? 'plugin' : payload.kind;
  const schema = payload.schema === undefined ? 1 : payload.schema;
  if (typeof kind !== 'string' || !Number.isInteger(schema) || typeof schema !== 'number'
      || !KINDS.has(`${kind}:${schema}`)) {
    throw new ValidationFailed('不支持的作品类型或格式');
  }
  return {
    kind,
    schema,
    slug: slugField(payload.slug ?? '', { required: false }),
    title: textField(payload.title, '标题', 48),
    description: textField(payload.description, '说明', 1600, { multiline: true }),
    category: textField(payload.category, '分类', 12),
    version: versionField(payload.version, '版本'),
    minimum: versionField(payload.minimum ?? '1.0.0', '最低助手版本'),
    notes: textField(payload.notes ?? '', '更新说明', 500, {
      required: false, multiline: true, defaultValue: '',
    }),
    tags: tagsField(payload.tags ?? null),
    license: licenseField(payload.license ?? null),
  };
}
