import {
  BadRequest, Forbidden, NotFound, PayloadTooLarge, RateLimited, ServiceError,
  Unauthorized, ValidationFailed, MAX_REQUEST_BYTES, loginField, passwordField,
  parseJsonStrictBytes, textField,
} from './validation.js';
import { RateLimiter, constantTimeEqual, newToken, validTokenShape } from './security.js';
import {
  API_VERSION, SERVICE_VERSION, WorkshopStore,
} from './store.js';
import { SITE_CSS, SITE_HTML, SITE_JS } from './site.js';

const DEFAULT_LIMITS = {
  auth: [20, 60],
  register: [10, 3600],
  submit: [20, 3600],
  comment: [20, 60],
  vote: [120, 60],
  report: [20, 3600],
  pair_poll: [60, 60],
};

const SESSION_COOKIE = 'oksp_session';
const OAUTH_STATE_COOKIE = 'oksp_oauth_state';
const SESSION_COOKIE_AGE = 30 * 24 * 3600;
const SITE_CSP = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
  + "img-src 'self' data:; base-uri 'none'; form-action 'self'";

const globalRateLimiter = new RateLimiter();

function jsonBytes(document) {
  return new TextEncoder().encode(JSON.stringify(document));
}

function send(method, status, body, contentType, extraHeaders = {}) {
  const bytes = body instanceof Uint8Array ? body : new Uint8Array(body);
  const headers = new Headers({
    'Content-Type': contentType,
    'Content-Length': String(bytes.byteLength),
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff',
    'Referrer-Policy': 'no-referrer',
    'Content-Security-Policy': "default-src 'none'",
    'X-Frame-Options': 'DENY',
    'Vary': 'Authorization, X-Workshop-Types',
  });
  for (const [key, value] of Object.entries(extraHeaders)) headers.set(key, value);
  return new Response(method === 'HEAD' ? null : bytes, { status, headers });
}

function sendJson(method, status, document) {
  return send(method, status, jsonBytes(document), 'application/json; charset=utf-8');
}

function sendError(method, status, code, detail) {
  return sendJson(method, status, { error: code, detail });
}

function queryParams(query) {
  const params = new URLSearchParams(query);
  const result = Object.create(null);
  for (const [key, value] of params.entries()) {
    if (Object.prototype.hasOwnProperty.call(result, key) || value.length > 200) {
      throw new ValidationFailed('查询参数无效');
    }
    result[key] = value;
  }
  return result;
}

function positiveIntText(value, name) {
  if (typeof value !== 'string' || !/^[1-9][0-9]{0,11}$/.test(value)) {
    throw new ValidationFailed(`${name}无效`);
  }
  return Number(value);
}

async function readBody(request, limit) {
  if (request.headers.get('Transfer-Encoding')) throw new BadRequest('不支持分块传输请求');
  const rawLength = request.headers.get('Content-Length');
  let declaredLength = null;
  if (rawLength !== null) {
    if (!/^\d+$/.test(rawLength.trim())) throw new BadRequest('请求体长度无效');
    declaredLength = Number(rawLength.trim());
    if (declaredLength > limit) throw new PayloadTooLarge('请求体超过大小限制');
  }
  let buffer;
  try { buffer = await request.arrayBuffer(); } catch { throw new BadRequest('请求体不完整'); }
  let data = new Uint8Array(buffer);
  if (declaredLength !== null && data.byteLength !== declaredLength) throw new BadRequest('请求体不完整');
  if (data.byteLength > limit) throw new PayloadTooLarge('请求体超过大小限制');
  if (!data.byteLength) return new Uint8Array(0);
  return data;
}

async function jsonBody(request, limit = 64 * 1024) {
  const contentType = ((request.headers.get('Content-Type') || '').split(';')[0]).trim().toLowerCase();
  if (contentType !== 'application/json') throw new BadRequest('请求内容类型必须为 application/json');
  const body = await readBody(request, limit);
  const document = parseJsonStrictBytes(body);
  if (!document || typeof document !== 'object' || Array.isArray(document)) {
    throw new BadRequest('请求体必须是 JSON 对象');
  }
  return document;
}

function parseCookies(request) {
  const header = request.headers.get('Cookie') || '';
  const result = Object.create(null);
  for (const part of header.split(';')) {
    const index = part.indexOf('=');
    if (index < 0) continue;
    const name = part.slice(0, index).trim();
    if (!name || name in result) continue;
    result[name] = part.slice(index + 1).trim();
  }
  return result;
}

function cookieHeader(name, value, maxAge) {
  return `${name}=${value}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=${maxAge}`;
}

function clearCookieHeader(name) {
  return `${name}=; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=0`;
}

function githubConfig(env) {
  const id = env.GITHUB_CLIENT_ID || '';
  const secret = env.GITHUB_CLIENT_SECRET || '';
  return id && secret ? { id, secret } : null;
}

function redirectResponse(location, cookies = []) {
  const headers = new Headers({
    Location: location,
    'Cache-Control': 'no-store',
    'Referrer-Policy': 'no-referrer',
    'X-Content-Type-Options': 'nosniff',
  });
  for (const value of cookies) headers.append('Set-Cookie', value);
  return new Response(null, { status: 302, headers });
}

function siteResponse(method, text, contentType) {
  return send(method, 200, new TextEncoder().encode(text), contentType, {
    'Content-Security-Policy': SITE_CSP,
    'Vary': 'Accept-Encoding',
  });
}

async function authToken(request) {
  const value = request.headers.get('Authorization') || '';
  if (value) {
    if (!value.startsWith('Bearer ')) throw new Unauthorized('认证信息格式无效');
    const token = value.slice(7).trim();
    if (!validTokenShape(token)) throw new Unauthorized('登录状态无效或已过期');
    return { token, cookie: false };
  }
  const cookieToken = parseCookies(request)[SESSION_COOKIE] || '';
  if (!cookieToken) return { token: '', cookie: false };
  return { token: validTokenShape(cookieToken) ? cookieToken : '', cookie: true };
}

async function optionalUser(request, store) {
  const { token } = await authToken(request);
  if (!token) return null;
  return await store.authenticate(token);
}

async function requireUser(request, store) {
  const { token, cookie } = await authToken(request);
  if (!token) throw new Unauthorized('请先登录工坊账号');
  if (cookie && request.method !== 'GET' && request.method !== 'HEAD'
      && request.headers.get('X-Workshop') !== '1') {
    throw new Forbidden('请求来源无效');
  }
  const user = await store.authenticate(token);
  if (!user) throw new Unauthorized('登录状态无效或已过期');
  return [user, token];
}

async function requireAdmin(request, env, store) {
  const header = request.headers.get('X-Admin-Token') || '';
  const expected = env.ADMIN_TOKEN || '';
  if (expected && header && constantTimeEqual(header, expected)) {
    return { id: 0, login: 'admin-token', role: 'admin', display_name: 'admin' };
  }
  const [user] = await requireUser(request, store);
  if (user.role !== 'admin') throw new Forbidden('需要管理员权限');
  return user;
}

function clientIp(request) {
  return request.headers.get('CF-Connecting-IP')
    || (request.headers.get('X-Forwarded-For') || '').split(',')[0].trim()
    || 'unknown';
}

function allowRegister(env) {
  const value = env.ALLOW_REGISTER;
  if (value === undefined || value === null) return true;
  const text = String(value).toLowerCase();
  return !(text === 'false' || text === '0' || text === 'no');
}

function checkLimit(env, bucket, identity) {
  const limits = { ...DEFAULT_LIMITS, ...(env.RATE_LIMITS || {}) };
  const [limit, window] = limits[bucket];
  const limiter = env.RATE_LIMITER || globalRateLimiter;
  const result = limiter.allow(bucket, identity, { limit, window });
  if (!result.allowed) throw new RateLimited(`请求过于频繁，请 ${result.retry} 秒后再试`);
}

async function handleGet(request, env, store, path, query) {
  const method = request.method;
  if (path === '/' || path === '/index.html') {
    return siteResponse(method, SITE_HTML, 'text/html; charset=utf-8');
  }
  if (path === '/site.js') return siteResponse(method, SITE_JS, 'text/javascript; charset=utf-8');
  if (path === '/style.css') return siteResponse(method, SITE_CSS, 'text/css; charset=utf-8');
  if (path === '/api/v1/auth/github') {
    const config = githubConfig(env);
    const origin = new URL(request.url).origin;
    if (!config) return redirectResponse(`${origin}/?login=unconfigured`);
    const state = newToken();
    const params = new URLSearchParams({
      client_id: config.id,
      redirect_uri: `${origin}/api/v1/auth/github/callback`,
      scope: 'read:user',
      state,
      allow_signup: 'true',
    });
    return redirectResponse(`https://github.com/login/oauth/authorize?${params.toString()}`, [
      cookieHeader(OAUTH_STATE_COOKIE, state, 600),
    ]);
  }
  if (path === '/api/v1/auth/github/callback') {
    const origin = new URL(request.url).origin;
    const config = githubConfig(env);
    const url = new URL(request.url);
    const code = url.searchParams.get('code') || '';
    const state = url.searchParams.get('state') || '';
    const cookies = parseCookies(request);
    if (!config || !code || !state || !cookies[OAUTH_STATE_COOKIE]
        || !constantTimeEqual(state, cookies[OAUTH_STATE_COOKIE])) {
      return redirectResponse(`${origin}/?login=state`, [clearCookieHeader(OAUTH_STATE_COOKIE)]);
    }
    try {
      const tokenResponse = await fetch('https://github.com/login/oauth/access_token', {
        method: 'POST',
        headers: {
          Accept: 'application/json',
          'Content-Type': 'application/json',
          'User-Agent': 'ok-spa-workshop',
        },
        body: JSON.stringify({
          client_id: config.id,
          client_secret: config.secret,
          code,
          redirect_uri: `${origin}/api/v1/auth/github/callback`,
        }),
      });
      const tokenDocument = await tokenResponse.json();
      if (!tokenResponse.ok || !tokenDocument || typeof tokenDocument.access_token !== 'string') {
        return redirectResponse(`${origin}/?login=denied`, [clearCookieHeader(OAUTH_STATE_COOKIE)]);
      }
      const profileResponse = await fetch('https://api.github.com/user', {
        headers: {
          Authorization: `Bearer ${tokenDocument.access_token}`,
          Accept: 'application/vnd.github+json',
          'User-Agent': 'ok-spa-workshop',
        },
      });
      const profile = await profileResponse.json();
      if (!profileResponse.ok || !profile || typeof profile.id !== 'number') {
        return redirectResponse(`${origin}/?login=denied`, [clearCookieHeader(OAUTH_STATE_COOKIE)]);
      }
      const user = await store.loginGithub({
        id: profile.id,
        login: typeof profile.login === 'string' ? profile.login : '',
        name: typeof profile.name === 'string' ? profile.name : '',
      });
      const token = await store.createSession(user);
      return redirectResponse(`${origin}/`, [
        cookieHeader(SESSION_COOKIE, token, SESSION_COOKIE_AGE),
        clearCookieHeader(OAUTH_STATE_COOKIE),
      ]);
    } catch (error) {
      if (error instanceof ServiceError) throw error;
      console.error('github oauth failed', error && error.message ? error.message : error);
      return redirectResponse(`${origin}/?login=error`, [clearCookieHeader(OAUTH_STATE_COOKIE)]);
    }
  }
  if (path === '/api/v1/meta') return sendJson(method, 200, store.meta());
  if (path === '/api/v1/health') {
    return sendJson(method, 200, {
      status: 'ok', service_version: store.version, api: API_VERSION,
    });
  }
  if (path === '/api/v1/works') {
    const params = queryParams(query);
    const tab = params.tab ?? 'all';
    if (tab !== 'all') throw new ValidationFailed('当前接口只支持公开目录');
    const q = textField(params.q ?? '', '搜索词', 80, {
      required: false, defaultValue: '',
    });
    const category = textField(params.category ?? '', '分类', 12, {
      required: false, defaultValue: '',
    });
    const sort = params.sort ?? 'updated';
    if (!['updated', 'downloads', 'rating', 'stars', 'name'].includes(sort)) {
      throw new ValidationFailed('排序方式无效');
    }
    let limit = 150;
    if ('limit' in params) {
      limit = positiveIntText(params.limit, '条数');
      if (limit < 1 || limit > 150) throw new ValidationFailed('条数必须在 1–150 之间');
    }
    const user = await optionalUser(request, store);
    const items = await store.listWorks(user, { q, category, sort, limit });
    return sendJson(method, 200, {
      items,
      user: user ? { login: user.login } : null,
    });
  }
  let match = /^\/api\/v1\/works\/([0-9]+)\/comments$/.exec(path);
  if (match) {
    const number = positiveIntText(match[1], '分享码');
    const user = await optionalUser(request, store);
    const items = await store.listComments(number, user);
    return sendJson(method, 200, { items, total: items.length });
  }
  match = /^\/api\/v1\/works\/([0-9]+)$/.exec(path);
  if (match) {
    const number = positiveIntText(match[1], '分享码');
    const user = await optionalUser(request, store);
    return sendJson(method, 200, await store.getDetail(number, user));
  }
  match = /^\/api\/v1\/download\/([0-9]+)$/.exec(path);
  if (match) {
    const revision = positiveIntText(match[1], '版本编号');
    const result = await store.getDownload(revision);
    return send(method, 200, result.body, result.contentType);
  }
  match = /^\/api\/v1\/cover\/([0-9]+)$/.exec(path);
  if (match) {
    const revision = positiveIntText(match[1], '版本编号');
    const result = await store.getCover(revision);
    return send(method, 200, result.body, result.contentType, { 'X-Content-SHA256': result.digest });
  }
  match = /^\/api\/v1\/authors\/([A-Za-z0-9][A-Za-z0-9_.-]{2,23})$/.exec(path);
  if (match) return sendJson(method, 200, await store.authorProfile(match[1]));
  if (path === '/api/v1/me') {
    const [user] = await requireUser(request, store);
    return sendJson(method, 200, { user });
  }
  if (path === '/api/v1/me/works') {
    const [user] = await requireUser(request, store);
    return sendJson(method, 200, { items: await store.myWorks(user) });
  }
  if (path === '/api/v1/me/collections') {
    const [user] = await requireUser(request, store);
    const params = queryParams(query);
    const key = params.key ?? 'save';
    if (!['save', 'follow', 'like'].includes(key)) throw new ValidationFailed('收藏类型无效');
    return sendJson(method, 200, { items: await store.collections(user, key) });
  }
  if (path === '/api/v1/admin/reports') {
    const admin = await requireAdmin(request, env, store);
    const params = queryParams(query);
    const status = params.status ?? 'open';
    return sendJson(method, 200, { items: await store.listReports(admin, status) });
  }
  throw new NotFound('接口不存在');
}

async function handlePost(request, env, store, path) {
  if (path === '/api/v1/auth/register') {
    checkLimit(env, 'register', clientIp(request));
    const body = await jsonBody(request);
    if (!allowRegister(env)) throw new Forbidden('当前工坊未开放自助注册');
    const login = loginField(body.username || body.login);
    const password = passwordField(body.password);
    await store.createUser(login, password, {
      displayName: body.display_name || login,
      bio: body.bio || '',
    });
    const [token, user] = await store.login(login, password);
    return sendJson('POST', 200, { token, user });
  }
  if (path === '/api/v1/auth/login') {
    checkLimit(env, 'auth', clientIp(request));
    const body = await jsonBody(request);
    const login = body.username || body.login;
    if (typeof login !== 'string' || typeof body.password !== 'string') {
      throw new ValidationFailed('请输入用户名和密码');
    }
    const [token, user] = await store.login(login.trim(), body.password);
    return sendJson('POST', 200, { token, user });
  }
  if (path === '/api/v1/auth/logout') {
    const { token } = await authToken(request);
    if (token) await store.logout(token);
    const response = sendJson('POST', 200, { ok: true });
    response.headers.append('Set-Cookie', clearCookieHeader(SESSION_COOKIE));
    return response;
  }
  if (path === '/api/v1/auth/pair') {
    const [user] = await requireUser(request, store);
    const body = await jsonBody(request);
    await store.createPairing(user, body.challenge);
    return sendJson('POST', 200, { ok: true });
  }
  if (path === '/api/v1/auth/poll') {
    checkLimit(env, 'pair_poll', clientIp(request));
    const body = await jsonBody(request);
    const result = await store.consumePairing(body.secret);
    if (!result) return sendJson('POST', 200, { pending: true });
    return sendJson('POST', 200, { token: result.token, user: result.user });
  }
  if (path === '/api/v1/works') {
    const [user] = await requireUser(request, store);
    checkLimit(env, 'submit', String(user.id));
    const body = await jsonBody(request, MAX_REQUEST_BYTES);
    const row = await store.createSubmission(user, body);
    return sendJson('POST', 200, { work: row, status: row.status });
  }
  let match = /^\/api\/v1\/vote\/([0-9]+)$/.exec(path);
  if (match) {
    const number = positiveIntText(match[1], '分享码');
    const [user] = await requireUser(request, store);
    checkLimit(env, 'vote', String(user.id));
    const body = await jsonBody(request);
    if (!Object.prototype.hasOwnProperty.call(body, 'key')
        || !Object.prototype.hasOwnProperty.call(body, 'value')) {
      throw new ValidationFailed('缺少投票类型或数值');
    }
    const row = await store.vote(user, number, body.key, body.value);
    return sendJson('POST', 200, { ok: true, work: row });
  }
  match = /^\/api\/v1\/works\/([0-9]+)\/comments$/.exec(path);
  if (match) {
    const number = positiveIntText(match[1], '分享码');
    const [user] = await requireUser(request, store);
    checkLimit(env, 'comment', String(user.id));
    const body = await jsonBody(request);
    const comment = await store.addComment(user, number, body.body);
    return sendJson('POST', 200, { ok: true, comment });
  }
  if (path === '/api/v1/report') {
    const [user] = await requireUser(request, store);
    checkLimit(env, 'report', String(user.id));
    const body = await jsonBody(request);
    const targetType = body.target_type || body.target;
    const targetId = body.target_id;
    if (typeof targetId !== 'number' || !Number.isInteger(targetId)) {
      throw new ValidationFailed('举报对象编号无效');
    }
    const result = await store.report(user, targetType, targetId, body.reason);
    return sendJson('POST', 200, result);
  }
  match = /^\/api\/v1\/admin\/works\/([0-9]+)\/review$/.exec(path);
  if (match) {
    const number = positiveIntText(match[1], '分享码');
    const admin = await requireAdmin(request, env, store);
    const body = await jsonBody(request);
    const revision = body.revision;
    if (revision !== null && revision !== undefined
        && (typeof revision !== 'number' || !Number.isInteger(revision) || revision < 1)) {
      throw new ValidationFailed('版本编号无效');
    }
    const result = await store.reviewWork(
      admin, number, revision ?? null, body.action ?? '', body.reason ?? '',
    );
    return sendJson('POST', 200, { ok: true, work: result });
  }
  match = /^\/api\/v1\/admin\/reports\/([0-9]+)$/.exec(path);
  if (match) {
    const reportId = positiveIntText(match[1], '举报编号');
    const admin = await requireAdmin(request, env, store);
    const body = await jsonBody(request);
    const result = await store.resolveReport(
      admin, reportId, body.action ?? '', body.note ?? '',
    );
    return sendJson('POST', 200, result);
  }
  throw new NotFound('接口不存在');
}

async function handleDelete(request, store, path) {
  const match = /^\/api\/v1\/comments\/([0-9]+)$/.exec(path);
  if (match) {
    const commentId = positiveIntText(match[1], '评论编号');
    const [user] = await requireUser(request, store);
    return sendJson('DELETE', 200, await store.deleteComment(user, commentId));
  }
  throw new NotFound('接口不存在');
}

async function route(request, env) {
  const store = new WorkshopStore(env, {
    version: env.WORKSHOP_VERSION || SERVICE_VERSION,
  });
  const url = new URL(request.url);
  const path = url.pathname;
  if (path.includes('\\') || path.includes('..') || path.includes('%')) {
    throw new NotFound('接口不存在');
  }
  if (request.method === 'GET' || request.method === 'HEAD') {
    return await handleGet(request, env, store, path, url.search.startsWith('?') ? url.search.slice(1) : '');
  }
  if (request.method === 'POST') return await handlePost(request, env, store, path);
  if (request.method === 'DELETE') return await handleDelete(request, store, path);
  throw new NotFound('接口不存在');
}

export async function handleRequest(request, env) {
  const method = request.method === 'HEAD' ? 'HEAD' : request.method;
  try {
    return await route(request, env);
  } catch (error) {
    if (error instanceof ServiceError) {
      return sendError(method, error.status, error.code, error.message);
    }
    console.error('workshop worker request failed', error && error.stack ? error.stack : error);
    return sendError(method, 500, 'internal', '服务内部错误');
  }
}

export default {
  async fetch(request, env) {
    return await handleRequest(request, env);
  },
};
