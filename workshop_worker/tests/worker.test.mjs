import test from 'node:test';
import assert from 'node:assert/strict';
import { deflateRawSync, crc32 } from 'node:zlib';
import { fileURLToPath } from 'node:url';
import { handleRequest } from '../src/index.js';
import { createEnv, MockKV } from './mock_env.mjs';
import { RateLimiter } from '../src/security.js';
import { compileScript, validateScript } from '../src/axis.js';

const SCHEMA = fileURLToPath(new URL('../schema.sql', import.meta.url));
const PNG = Uint8Array.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, ...new TextEncoder().encode('fake')]);
const AXIS_TEXT = [
  '名称: 测试轴',
  '队伍: 灰姑娘, 库拉蒂',
  '[启动]',
  '库拉蒂 技能',
  '[循环]',
  '灰姑娘 技能, 普攻 2秒',
].join('\n') + '\n';

function makeZip(entries, { method = 0 } = {}) {
  const parts = [];
  const central = [];
  let offset = 0;
  for (const entry of entries) {
    const name = Buffer.from(entry.name, 'utf8');
    const raw = typeof entry.data === 'string' ? Buffer.from(entry.data, 'utf8') : Buffer.from(entry.data);
    const compressed = method === 8 ? deflateRawSync(raw) : raw;
    const crc = crc32(raw);
    const external = entry.externalAttr ?? (0o644 << 16);
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50, 0);
    local.writeUInt16LE(20, 4);
    local.writeUInt16LE(0, 6);
    local.writeUInt16LE(method, 8);
    local.writeUInt16LE(0, 10);
    local.writeUInt16LE(0, 12);
    local.writeUInt32LE(crc >>> 0, 14);
    local.writeUInt32LE(compressed.length, 18);
    local.writeUInt32LE(raw.length, 22);
    local.writeUInt16LE(name.length, 26);
    local.writeUInt16LE(0, 28);
    parts.push(local, name, compressed);
    const cd = Buffer.alloc(46);
    cd.writeUInt32LE(0x02014b50, 0);
    cd.writeUInt16LE(20, 4);
    cd.writeUInt16LE(20, 6);
    cd.writeUInt16LE(0, 8);
    cd.writeUInt16LE(method, 10);
    cd.writeUInt16LE(0, 12);
    cd.writeUInt16LE(0, 14);
    cd.writeUInt32LE(crc >>> 0, 16);
    cd.writeUInt32LE(compressed.length, 20);
    cd.writeUInt32LE(raw.length, 24);
    cd.writeUInt16LE(name.length, 28);
    cd.writeUInt16LE(0, 30);
    cd.writeUInt16LE(0, 32);
    cd.writeUInt16LE(0, 34);
    cd.writeUInt16LE(0, 36);
    cd.writeUInt32LE(external >>> 0, 38);
    cd.writeUInt32LE(offset, 42);
    central.push(cd, name);
    offset += local.length + name.length + compressed.length;
  }
  const centralBuffer = Buffer.concat(central);
  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  eocd.writeUInt16LE(0, 4);
  eocd.writeUInt16LE(0, 6);
  eocd.writeUInt16LE(entries.length, 8);
  eocd.writeUInt16LE(entries.length, 10);
  eocd.writeUInt32LE(centralBuffer.length, 12);
  eocd.writeUInt32LE(offset, 16);
  eocd.writeUInt16LE(0, 20);
  return new Uint8Array(Buffer.concat([...parts, centralBuffer, eocd]));
}

function pluginArchive(pluginId = 'helper', version = '1.0.0', options = {}) {
  const module = pluginId.replace(/-/g, '_');
  const manifest = {
    file_name: pluginId,
    script_name: pluginId,
    version,
    tasks: [[`${module}_tasks`, 'MainTask']],
    custom_tabs: [],
    ...(options.manifest || {}),
  };
  const entries = [
    { name: 'manifest.json', data: JSON.stringify(manifest) },
    { name: `${module}_tasks.py`, data: 'class MainTask:\n    pass\n' },
    ...(options.entries || []),
  ];
  return makeZip(entries, options);
}

function axisBlob(text = AXIS_TEXT) {
  return new TextEncoder().encode(JSON.stringify({ kind: 'axis', schema: 1, data: { text } }));
}

function toBase64(bytes) {
  return Buffer.from(bytes).toString('base64');
}

async function call(env, method, path, {
  token = '', admin = '', body, headers = {}, ip = '127.0.0.1',
} = {}) {
  const requestHeaders = { ...headers };
  if (token) requestHeaders.Authorization = `Bearer ${token}`;
  if (admin) requestHeaders['X-Admin-Token'] = admin;
  if (ip) requestHeaders['CF-Connecting-IP'] = ip;
  let payload;
  if (body !== undefined) {
    requestHeaders['Content-Type'] = requestHeaders['Content-Type'] || 'application/json';
    payload = typeof body === 'string' ? body : JSON.stringify(body);
  }
  const request = new Request(`https://workshop.test${path}`, {
    method, headers: requestHeaders, body: payload,
  });
  const response = await handleRequest(request, env);
  return response;
}

async function jsonResponse(response) {
  return { status: response.status, body: await response.json() };
}

async function register(env, login = 'alice', password = 'password123') {
  const response = await call(env, 'POST', '/api/v1/auth/register', {
    body: { username: login, password }, ip: `ip-${login}`,
  });
  assert.equal(response.status, 200);
  return await response.json();
}

function pluginMeta(pluginId = 'helper', version = '1.0.0', overrides = {}) {
  return {
    kind: 'plugin',
    schema: 1,
    slug: pluginId,
    title: `${pluginId} title`,
    description: 'Test plugin description',
    category: 'utility',
    version,
    minimum: '1.0.0',
    tags: ['utility'],
    notes: 'Initial release',
    license: 'AGPL-3.0-or-later',
    ...overrides,
  };
}

async function submitPlugin(env, token, pluginId = 'helper', version = '1.0.0', overrides = {}) {
  const blob = pluginArchive(pluginId, version, overrides.archive || {});
  const payload = pluginMeta(pluginId, version, overrides.meta || {});
  payload.content_base64 = toBase64(blob);
  if (overrides.cover) {
    payload.cover_base64 = toBase64(overrides.cover);
    payload.cover_type = overrides.coverType || '';
  }
  const response = await call(env, 'POST', '/api/v1/works', { token, body: payload });
  return { response, blob, body: await response.json() };
}

async function publish(env, number, revision) {
  const response = await call(env, 'POST', `/api/v1/admin/works/${number}/review`, {
    admin: 'admin-secret', body: { revision, action: 'publish' },
  });
  assert.equal(response.status, 200);
  return await response.json();
}

test('axis script DSL parser matches validation rules', () => {
  assert.deepEqual(compileScript('').nodes, []);
  assert.ok(compileScript('switch(2), E, attack(0.5)').nodes.length >= 3);
  assert.ok(compileScript('if_(full, switch(2), if_(empty, switch(4))), switch(1)').nodes.length >= 1);
  assert.ok(compileScript('keydown(W), wait(0.2), keyup(W), walk(D, 0.4), mousedown, mouseup').nodes.length >= 5);
  const cases = [
    ['import os', '只允许指令表达式'],
    ['x = E', '只允许指令表达式'],
    ['def f(): pass', '只允许指令表达式'],
    ['__import__("os")', '未知指令'],
    ['dance', '未知指令'],
    ['E(1, 2)', '最多接受一个'],
    ['attack(999)', '秒数应在'],
    ['wait', '需要一个秒数参数'],
    ['switch(5)', '1 到 4'],
    ['if_(slot(0), E)', '1 到 100'],
    ['if_(slot(30, mana), E)', '资源槽名'],
    ['if_(spend(0), E)', '窗口必须大于 0'],
    ['if_(full, )', '语法错误'],
    ['if_(full)', '至少需要一个目标指令'],
    ['until(empty, switch(1))', 'until 里只能放'],
    ['until(empty, E, Q)', '只接受一个重复指令'],
    ['walk(Q, 1)', '方向只能是'],
    ['walk(W)', '需要方向和秒数'],
    ['keydown(Z)', '不支持的按键'],
    ['keydown(W)', '没有对应的 keyup'],
    ['keyup(W)', '没有对应的 keydown'],
    ['mousedown', '没有对应的 mouseup'],
    ['mouseup', '没有对应的 mousedown'],
    ['full', '只能作为条件'],
    ['E; import os', '只允许指令表达式'],
  ];
  for (const [text, fragment] of cases) {
    const message = validateScript(text);
    assert.ok(message && message.includes(fragment), `${text} -> ${message}`);
  }
});

test('KV storage fallback supports upload, cover and download', async () => {
  const { env } = createEnv(SCHEMA);
  env.BLOB_KV = new MockKV();
  delete env.BLOBS;
  const alice = await register(env, 'kvuser');
  const submitted = await submitPlugin(env, alice.token, 'kvhelper', '1.0.0', { cover: PNG });
  assert.equal(submitted.response.status, 200);
  await publish(env, submitted.body.work.id, submitted.body.work.revision);
  const download = await call(env, 'GET', `/api/v1/download/${submitted.body.work.revision}`);
  assert.equal(download.status, 200);
  assert.deepEqual(new Uint8Array(await download.arrayBuffer()), submitted.blob);
  const cover = await call(env, 'GET', `/api/v1/cover/${submitted.body.work.revision}`);
  assert.equal(cover.status, 200);
  assert.deepEqual(new Uint8Array(await cover.arrayBuffer()), PNG);
});

test('health, meta and hardened response headers', async () => {
  const { env } = createEnv(SCHEMA);
  const health = await call(env, 'GET', '/api/v1/health');
  assert.equal(health.status, 200);
  assert.equal(health.headers.get('Cache-Control'), 'no-store');
  assert.equal(health.headers.get('X-Content-Type-Options'), 'nosniff');
  assert.equal(health.headers.get('X-Frame-Options'), 'DENY');
  assert.deepEqual(await health.json(), { status: 'ok', service_version: '1.0.0', api: 1 });
  const meta = await jsonResponse(await call(env, 'GET', '/api/v1/meta'));
  assert.equal(meta.body.api, 1);
  assert.equal(meta.body.capabilities.auth, true);
  assert.equal(meta.body.limits.plugin_bytes, 8 * 1024 * 1024);
  assert.deepEqual(meta.body.capabilities.kinds, [{ kind: 'axis', schema: 1 }, { kind: 'plugin', schema: 1 }]);
  const head = await call(env, 'HEAD', '/api/v1/health');
  assert.equal(await head.text(), '');
  const missing = await jsonResponse(await call(env, 'GET', '/api/v1/nope'));
  assert.equal(missing.status, 404);
  assert.equal(missing.body.error, 'not_found');
});

test('register, login, sessions and registration switch', async () => {
  const { env } = createEnv(SCHEMA);
  const first = await register(env, 'alice');
  assert.equal(first.user.login, 'alice');
  assert.equal(first.user.role, 'user');
  assert.match(first.token, /^[0-9a-f]{64}$/);

  const duplicate = await jsonResponse(await call(env, 'POST', '/api/v1/auth/register', {
    body: { username: 'alice', password: 'password123' }, ip: 'other',
  }));
  assert.equal(duplicate.status, 409);
  assert.equal(duplicate.body.error, 'conflict');

  const badName = await jsonResponse(await call(env, 'POST', '/api/v1/auth/register', {
    body: { username: 'bad name', password: 'password123' }, ip: 'other2',
  }));
  assert.equal(badName.status, 400);
  assert.equal(badName.body.error, 'validation_failed');

  const me = await jsonResponse(await call(env, 'GET', '/api/v1/me', { token: first.token }));
  assert.equal(me.status, 200);
  assert.equal(me.body.user.login, 'alice');

  const wrong = await jsonResponse(await call(env, 'POST', '/api/v1/auth/login', {
    body: { username: 'alice', password: 'wrong-password' }, ip: 'login-ip',
  }));
  assert.equal(wrong.status, 401);
  assert.equal(wrong.body.error, 'unauthorized');

  const login = await jsonResponse(await call(env, 'POST', '/api/v1/auth/login', {
    body: { username: 'alice', password: 'password123' }, ip: 'login-ip2',
  }));
  assert.equal(login.status, 200);
  assert.match(login.body.token, /^[0-9a-f]{64}$/);
  assert.equal(login.body.user.login, 'alice');

  const logout = await jsonResponse(await call(env, 'POST', '/api/v1/auth/logout', {
    token: first.token, body: {},
  }));
  assert.equal(logout.status, 200);
  assert.equal((await jsonResponse(await call(env, 'GET', '/api/v1/me', { token: first.token }))).status, 401);
  const stale = await jsonResponse(await call(env, 'GET', '/api/v1/works?tab=all', { token: first.token }));
  assert.equal(stale.status, 200);

  const locked = createEnv(SCHEMA, { ALLOW_REGISTER: 'false' }).env;
  const refused = await jsonResponse(await call(locked, 'POST', '/api/v1/auth/register', {
    body: { username: 'newuser', password: 'password123' }, ip: 'locked',
  }));
  assert.equal(refused.status, 403);
  assert.equal(refused.body.error, 'forbidden');

  const malformed = await jsonResponse(await call(env, 'GET', '/api/v1/works', {
    headers: { Authorization: 'Basic abc' },
  }));
  assert.equal(malformed.status, 401);
});

test('submission, cover, download and version workflow', async () => {
  const { env } = createEnv(SCHEMA);
  const alice = await register(env);
  const bob = await register(env, 'bob');
  const submitted = await submitPlugin(env, alice.token, 'helper', '1.0.0', { cover: PNG });
  assert.equal(submitted.response.status, 200);
  assert.equal(submitted.body.status, 'pending');
  assert.equal(submitted.body.work.id, 1);
  assert.equal(submitted.body.work.slug, 'helper');
  assert.equal(submitted.body.work.cover, 1);
  assert.equal(submitted.body.work.kind, 'plugin');
  assert.equal(submitted.body.work.license, 'AGPL-3.0-or-later');
  assert.equal(submitted.body.work.hash.length, 64);
  assert.equal(submitted.body.work.bytes, submitted.blob.length);

  const listing = await jsonResponse(await call(env, 'GET', '/api/v1/works?tab=all'));
  assert.deepEqual(listing.body.items, []);
  const hiddenDetail = await call(env, 'GET', `/api/v1/works/${submitted.body.work.id}`);
  assert.equal(hiddenDetail.status, 404);
  const hiddenDownload = await call(env, 'GET', `/api/v1/download/${submitted.body.work.revision}`);
  assert.equal(hiddenDownload.status, 404);
  const myWorks = await jsonResponse(await call(env, 'GET', '/api/v1/me/works', { token: alice.token }));
  assert.equal(myWorks.body.items.length, 1);
  assert.equal(myWorks.body.items[0].status, 'pending');

  const coverWhilePending = await call(env, 'GET', `/api/v1/cover/${submitted.body.work.revision}`);
  assert.equal(coverWhilePending.status, 404);

  const blocked = await submitPlugin(env, alice.token, 'helper', '1.1.0');
  assert.equal(blocked.response.status, 409);

  await publish(env, 1, submitted.body.work.revision);
  const publicListing = await jsonResponse(await call(env, 'GET', '/api/v1/works?tab=all'));
  assert.equal(publicListing.body.items.length, 1);
  assert.equal(publicListing.body.items[0].status, 'published');
  assert.equal(publicListing.body.user, null);

  const download = await call(env, 'GET', `/api/v1/download/${submitted.body.work.revision}`);
  assert.equal(download.status, 200);
  assert.equal(download.headers.get('Content-Type'), 'application/zip');
  assert.deepEqual(new Uint8Array(await download.arrayBuffer()), submitted.blob);

  const detailAfter = await jsonResponse(await call(env, 'GET', '/api/v1/works/1'));
  assert.equal(detailAfter.body.versions[0].downloads, 1);
  assert.equal(detailAfter.body.versions[0].cover, 1);

  const cover = await call(env, 'GET', `/api/v1/cover/${submitted.body.work.revision}`);
  assert.equal(cover.status, 200);
  assert.equal(cover.headers.get('Content-Type'), 'image/png');
  assert.equal((cover.headers.get('X-Content-SHA256') || '').length, 64);
  assert.deepEqual(new Uint8Array(await cover.arrayBuffer()), PNG);

  const newer = await submitPlugin(env, alice.token, 'helper', '1.1.0');
  assert.equal(newer.response.status, 200);
  const older = await submitPlugin(env, alice.token, 'helper', '1.0.5');
  assert.equal(older.response.status, 409);
  const foreign = await submitPlugin(env, bob.token, 'helper', '2.0.0');
  assert.equal(foreign.response.status, 403);
  await publish(env, 1, newer.body.work.revision);
  const detail = await jsonResponse(await call(env, 'GET', '/api/v1/works/1'));
  assert.equal(detail.body.versions[0].version, '1.1.0');
  assert.equal(detail.body.versions.length, 2);

  const byCodeSearch = await jsonResponse(await call(env, 'GET', '/api/v1/works?q=SP-1&sort=name'));
  assert.equal(byCodeSearch.body.items.length, 1);
  const author = await jsonResponse(await call(env, 'GET', '/api/v1/authors/alice'));
  assert.equal(author.body.works_count, 1);
  assert.equal(author.body.published_count, 1);
});

test('axis data works validate, publish and download', async () => {
  const { env } = createEnv(SCHEMA);
  const alice = await register(env);
  const blob = axisBlob();
  const response = await call(env, 'POST', '/api/v1/works', {
    token: alice.token,
    body: {
      ...pluginMeta('', '1.0.0', {
        kind: 'axis', schema: 1, slug: '', title: '测试轴', tags: [],
      }),
      content_base64: toBase64(blob),
    },
  });
  const submitted = await response.json();
  assert.equal(response.status, 200);
  assert.match(submitted.work.slug, /^axis-[0-9a-f]{10}$/);
  assert.equal(submitted.work.kind, 'axis');
  await publish(env, submitted.work.id, submitted.work.revision);
  const download = await call(env, 'GET', `/api/v1/download/${submitted.work.revision}`);
  assert.equal(download.headers.get('Content-Type'), 'application/json; charset=utf-8');
  assert.deepEqual(new Uint8Array(await download.arrayBuffer()), blob);

  const invalid = await call(env, 'POST', '/api/v1/works', {
    token: alice.token,
    body: {
      ...pluginMeta('', '1.0.0', { kind: 'axis', schema: 1, slug: '' }),
      content_base64: toBase64(axisBlob('名称: 坏轴\n[循环]\n灰姑娘 不存在动作\n')),
    },
  });
  assert.equal(invalid.status, 400);
  const scriptBlob = axisBlob('名称: 脚本轴\n队伍: 灰姑娘, 库拉蒂\n[启动脚本]\nwait(0.2)\n[脚本]\nswitch(2), E, attack(0.5)\n');
  const scriptResponse = await call(env, 'POST', '/api/v1/works', {
    token: alice.token,
    body: {
      ...pluginMeta('', '1.0.0', { kind: 'axis', schema: 1, slug: '', title: '脚本轴' }),
      content_base64: toBase64(scriptBlob),
    },
  });
  assert.equal(scriptResponse.status, 200);
  const badShape = await call(env, 'POST', '/api/v1/works', {
    token: alice.token,
    body: {
      ...pluginMeta('', '1.0.0', { kind: 'axis', schema: 1, slug: '' }),
      content_base64: toBase64(new TextEncoder().encode(JSON.stringify({ kind: 'axis', schema: 1, data: { text: AXIS_TEXT, x: 1 } }))),
    },
  });
  assert.equal(badShape.status, 400);
});

test('plugin archive validation rejects unsafe or inconsistent packages', async () => {
  const { env } = createEnv(SCHEMA);
  const alice = await register(env, 'validator', 'password123');
  const post = async (blob, overrides = {}) => {
    const payload = pluginMeta('helper', '1.0.0', overrides);
    payload.content_base64 = toBase64(blob);
    return await call(env, 'POST', '/api/v1/works', { token: alice.token, body: payload });
  };
  assert.equal((await post(pluginArchive('helper', '1.0.0', { method: 8 }))).status, 200);
  const cases = [
    pluginArchive('helper', '1.0.0', { manifest: { version: '1.0.1' } }),
    pluginArchive('helper', '1.0.0', { manifest: { tasks: [['missing_tasks', 'MainTask']] } }),
    pluginArchive('helper', '1.0.0', { manifest: { tasks: [] } }),
    pluginArchive('helper', '1.0.0', { manifest: { file_name: '../bad' } }),
    makeZip([{ name: 'manifest.json', data: '{}' }, { name: 'helper_tasks.py', data: 'x' }]),
    pluginArchive('helper', '1.0.0', { entries: [{ name: '../evil.py', data: 'x' }] }),
    pluginArchive('helper', '1.0.0', { entries: [{ name: 'helper_tasks.py', data: 'duplicate' }] }),
    pluginArchive('helper', '1.0.0', { entries: [{ name: 'link.py', data: 'x', externalAttr: 0o120777 << 16 }] }),
    makeZip([{ name: 'manifest.json', data: JSON.stringify({ file_name: 'helper', version: '1.0.0', tasks: [['helper_tasks', 'MainTask']] }) }]),
    pluginArchive('helper', '1.0.0', { entries: [{ name: 'outside.txt', data: 'x' }] }).slice(0, 100),
  ];
  for (const blob of cases) {
    const response = await post(blob);
    assert.equal(response.status, 400);
    const body = await response.json();
    assert.equal(body.error, 'validation_failed');
  }
  const folderArchive = pluginArchive('foldered', '1.0.0', { entries: [] });
  // Wrap inside a single top-level folder.
  const module = 'foldered_tasks';
  const wrapped = makeZip([
    { name: 'foldered/manifest.json', data: JSON.stringify({ file_name: 'foldered', version: '1.0.0', tasks: [[module, 'MainTask']] }) },
    { name: `foldered/${module}.py`, data: 'class MainTask: pass\n' },
  ]);
  assert.equal((await post(wrapped, { slug: 'foldered', title: 'foldered' })).status, 200);
  void folderArchive;
});

test('community votes, comments, collections, reports and moderation', async () => {
  const { env } = createEnv(SCHEMA);
  const alice = await register(env, 'alice');
  const bob = await register(env, 'bob');
  const submitted = await submitPlugin(env, alice.token, 'helper', '1.0.0');
  await publish(env, 1, submitted.body.work.revision);

  const like = await jsonResponse(await call(env, 'POST', '/api/v1/vote/1', {
    token: bob.token, body: { key: 'like', value: 1 },
  }));
  assert.equal(like.status, 200);
  assert.equal(like.body.work.likes, 1);
  assert.equal(like.body.work.liked, 1);
  const star = await jsonResponse(await call(env, 'POST', '/api/v1/vote/1', {
    token: bob.token, body: { key: 'star', value: 4 },
  }));
  assert.equal(star.body.work.ratings, 1);
  assert.equal(star.body.work.rating, 4);
  assert.equal(star.body.work.stars, 4);
  assert.equal(star.body.work.my_rating, 4);
  const saved = await jsonResponse(await call(env, 'POST', '/api/v1/vote/1', {
    token: bob.token, body: { key: 'save', value: 1 },
  }));
  assert.equal(saved.body.work.saved, 1);
  const collections = await jsonResponse(await call(env, 'GET', '/api/v1/me/collections?key=save', { token: bob.token }));
  assert.equal(collections.body.items.length, 1);
  const invalidVote = await call(env, 'POST', '/api/v1/vote/1', {
    token: bob.token, body: { key: 'star', value: 6 },
  });
  assert.equal(invalidVote.status, 400);

  const comment = await jsonResponse(await call(env, 'POST', '/api/v1/works/1/comments', {
    token: bob.token, body: { body: '很好用' },
  }));
  assert.equal(comment.status, 200);
  assert.equal(comment.body.comment.mine, true);
  const commentId = comment.body.comment.id;
  const list = await jsonResponse(await call(env, 'GET', '/api/v1/works/1/comments', { token: bob.token }));
  assert.equal(list.body.total, 1);
  assert.equal(list.body.items[0].mine, true);
  assert.equal((await call(env, 'DELETE', `/api/v1/comments/${commentId}`, { token: alice.token })).status, 403);
  assert.equal((await call(env, 'DELETE', `/api/v1/comments/${commentId}`, { token: bob.token })).status, 200);
  assert.equal((await jsonResponse(await call(env, 'GET', '/api/v1/works/1/comments'))).body.total, 0);

  const report = await jsonResponse(await call(env, 'POST', '/api/v1/report', {
    token: bob.token, body: { target_type: 'work', target_id: 1, reason: '测试举报' },
  }));
  assert.equal(report.status, 200);
  assert.equal(report.body.status, 'open');
  assert.equal((await call(env, 'GET', '/api/v1/admin/reports', { token: bob.token })).status, 403);
  const reports = await jsonResponse(await call(env, 'GET', '/api/v1/admin/reports', { admin: 'admin-secret' }));
  assert.equal(reports.body.items.length, 1);
  const resolved = await jsonResponse(await call(env, 'POST', `/api/v1/admin/reports/${report.body.id}`, {
    admin: 'admin-secret', body: { action: 'dismiss', note: '无问题' },
  }));
  assert.equal(resolved.body.status, 'dismissed');
  const detail = await jsonResponse(await call(env, 'GET', '/api/v1/works/1'));
  assert.equal(detail.body.versions[0].status, 'published');

  const second = await submitPlugin(env, alice.token, 'other', '1.0.0');
  await publish(env, second.body.work.id, second.body.work.revision);
  const report2 = await jsonResponse(await call(env, 'POST', '/api/v1/report', {
    token: bob.token, body: { target: 'work', target_id: second.body.work.id, reason: '违规' },
  }));
  const removed = await jsonResponse(await call(env, 'POST', `/api/v1/admin/reports/${report2.body.id}`, {
    admin: 'admin-secret', body: { action: 'remove', note: '' },
  }));
  assert.equal(removed.body.status, 'resolved');
  assert.equal((await call(env, 'GET', `/api/v1/works/${second.body.work.id}`)).status, 404);
});

test('validation, strict JSON, query checks and rate limiting', async () => {
  const { env } = createEnv(SCHEMA);
  const duplicateJson = await call(env, 'POST', '/api/v1/auth/login', {
    body: '{"username":"a","username":"b","password":"password123"}', ip: 'dup',
  });
  assert.equal(duplicateJson.status, 400);
  assert.equal((await duplicateJson.json()).detail, 'JSON 含有重复字段');
  const badType = await call(env, 'POST', '/api/v1/auth/login', {
    headers: { 'Content-Type': 'text/plain' }, body: '{}', ip: 'type',
  });
  assert.equal(badType.status, 400);
  const repeatedQuery = await call(env, 'GET', '/api/v1/works?sort=name&sort=updated');
  assert.equal(repeatedQuery.status, 400);
  const badSort = await call(env, 'GET', '/api/v1/works?sort=bad');
  assert.equal(badSort.status, 400);
  const badLimit = await call(env, 'GET', '/api/v1/works?limit=0');
  assert.equal(badLimit.status, 400);
  const pathAttack = await call(env, 'GET', '/api/v1/works/..%2F..%2F');
  assert.equal(pathAttack.status, 404);

  const limited = createEnv(SCHEMA, {
    RATE_LIMITER: new RateLimiter({ clock: () => 100 }),
    RATE_LIMITS: { auth: [2, 60] },
  }).env;
  for (let i = 0; i < 2; i += 1) {
    const response = await call(limited, 'POST', '/api/v1/auth/login', {
      body: { username: 'nobody', password: 'password123' }, ip: 'same',
    });
    assert.equal(response.status, 401);
  }
  const blocked = await call(limited, 'POST', '/api/v1/auth/login', {
    body: { username: 'nobody', password: 'password123' }, ip: 'same',
  });
  assert.equal(blocked.status, 429);
  assert.equal((await blocked.json()).error, 'rate_limited');
});

test('admin publish, reject and withdraw flows', async () => {
  const { env } = createEnv(SCHEMA);
  const alice = await register(env, 'alice');
  const submitted = await submitPlugin(env, alice.token, 'helper', '1.0.0');
  const rejected = await call(env, 'POST', '/api/v1/admin/works/1/review', {
    admin: 'admin-secret', body: { revision: submitted.body.work.revision, action: 'reject' },
  });
  assert.equal(rejected.status, 400);
  const published = await publish(env, 1, submitted.body.work.revision);
  assert.equal(published.work.status, 'published');
  const next = await submitPlugin(env, alice.token, 'helper', '1.1.0');
  assert.equal(next.response.status, 200);
  const withdrawn = await jsonResponse(await call(env, 'POST', '/api/v1/admin/works/1/review', {
    admin: 'admin-secret', body: { action: 'withdraw', reason: '下架' },
  }));
  assert.equal(withdrawn.body.work.status, 'pending');
  assert.equal((await call(env, 'GET', '/api/v1/works/1')).status, 404);
  const adminWorks = await jsonResponse(await call(env, 'GET', '/api/v1/admin/reports?status=all', { admin: 'admin-secret' }));
  assert.equal(adminWorks.status, 200);
});

test('website, GitHub OAuth callback and desktop pairing login', async () => {
  const { env } = createEnv(SCHEMA, {
    GITHUB_CLIENT_ID: 'gh-client',
    GITHUB_CLIENT_SECRET: 'gh-secret',
  });
  const home = await call(env, 'GET', '/');
  assert.equal(home.status, 200);
  assert.match(home.headers.get('Content-Type'), /text\/html/);
  assert.match(await home.text(), /创意工坊/);
  assert.equal((await call(env, 'GET', '/site.js')).status, 200);
  assert.equal((await call(env, 'GET', '/style.css')).status, 200);
  const meta = await jsonResponse(await call(env, 'GET', '/api/v1/meta'));
  assert.equal(meta.body.capabilities.pairing, true);

  const start = await call(env, 'GET', '/api/v1/auth/github');
  assert.equal(start.status, 302);
  const location = start.headers.get('Location');
  assert.match(location, /^https:\/\/github\.com\/login\/oauth\/authorize\?/);
  const state = new URL(location).searchParams.get('state');
  assert.match(state, /^[0-9a-f]{64}$/);
  assert.match(start.headers.get('Set-Cookie'), new RegExp(`oksp_oauth_state=${state}`));

  const realFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    if (String(url).includes('github.com/login/oauth/access_token')) {
      return new Response(JSON.stringify({ access_token: 'gh-token' }), {
        status: 200, headers: { 'Content-Type': 'application/json' },
      });
    }
    if (String(url).includes('api.github.com/user')) {
      return new Response(JSON.stringify({ id: 4242, login: 'octocat', name: 'Octo Cat' }), {
        status: 200, headers: { 'Content-Type': 'application/json' },
      });
    }
    return new Response('{}', { status: 404 });
  };
  let callback;
  try {
    callback = await call(env, 'GET', `/api/v1/auth/github/callback?code=abc&state=${state}`, {
      headers: { Cookie: `oksp_oauth_state=${state}` },
    });
  } finally {
    globalThis.fetch = realFetch;
  }
  assert.equal(callback.status, 302);
  const setCookies = callback.headers.getSetCookie
    ? callback.headers.getSetCookie()
    : [callback.headers.get('Set-Cookie')];
  const sessionSet = setCookies.find((value) => value && value.startsWith('oksp_session='));
  assert.ok(sessionSet, 'session cookie set');
  const token = /oksp_session=([0-9a-f]{64})/.exec(sessionSet)[1];
  const me = await jsonResponse(await call(env, 'GET', '/api/v1/me', {
    headers: { Cookie: `oksp_session=${token}` },
  }));
  assert.equal(me.body.user.login, 'octocat');
  assert.equal(me.body.user.display_name, 'Octo Cat');

  const secret = 'a'.repeat(64);
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(secret));
  const challengeHex = [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('');
  const noHeader = await call(env, 'POST', '/api/v1/auth/pair', {
    headers: { Cookie: `oksp_session=${token}` }, body: { challenge: challengeHex },
  });
  assert.equal(noHeader.status, 403);
  const pair = await call(env, 'POST', '/api/v1/auth/pair', {
    headers: { Cookie: `oksp_session=${token}`, 'X-Workshop': '1' }, body: { challenge: challengeHex },
  });
  assert.equal(pair.status, 200);
  const pending = await jsonResponse(await call(env, 'POST', '/api/v1/auth/poll', {
    body: { secret: 'b'.repeat(64) }, ip: 'poll-1',
  }));
  assert.deepEqual(pending.body, { pending: true });
  const polled = await jsonResponse(await call(env, 'POST', '/api/v1/auth/poll', {
    body: { secret }, ip: 'poll-2',
  }));
  assert.equal(polled.body.user.login, 'octocat');
  assert.match(polled.body.token, /^[0-9a-f]{64}$/);
  const again = await jsonResponse(await call(env, 'POST', '/api/v1/auth/poll', {
    body: { secret }, ip: 'poll-3',
  }));
  assert.deepEqual(again.body, { pending: true });

  const plain = createEnv(SCHEMA).env;
  const plainMeta = await jsonResponse(await call(plain, 'GET', '/api/v1/meta'));
  assert.equal(plainMeta.body.capabilities.pairing, false);
  const unconfigured = await call(plain, 'GET', '/api/v1/auth/github');
  assert.equal(unconfigured.status, 302);
  assert.match(unconfigured.headers.get('Location'), /login=unconfigured/);
});
