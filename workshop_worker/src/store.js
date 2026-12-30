import {
  ALLOWED_LICENSE_SET, DEFAULT_LICENSE, MAX_COMMENT_CHARS, MAX_COVER_BYTES,
  MAX_DATA_BYTES, MAX_PLUGIN_BYTES, MAX_REPORT_CHARS, WORK_KINDS,
  Conflict, Forbidden, NotFound, Unauthorized, ValidationFailed,
  commentBody, coverContent, decodeBase64, loginField, passwordField, reportReason,
  textField, validateMetadata, versionTuple,
} from './validation.js';
import {
  PBKDF2_ITERATIONS, hashPassword, newToken, tokenHash, validTokenShape, verifyPassword,
} from './security.js';
import { sha256Hex, validateContent } from './content.js';

export const SERVICE_VERSION = '1.0.0';
export const API_VERSION = 1;
export const SCHEMA_VERSION = 1;
const SESSION_TTL = 30 * 24 * 3600;
const ROLES = ['user', 'admin'];

const VERSION_SELECT = `SELECT v.revision, v.work_number, v.version, v.title, v.description,
  v.category, v.minimum, v.tags, v.notes, v.license, v.status, v.reason, v.bytes,
  v.hash, v.author, v.downloads, v.created, v.updated, w.slug, w.owner_id, w.kind, w.schema
  FROM versions v JOIN works w ON w.number = v.work_number`;

function nowSeconds(clock) { return Math.floor(clock()); }

function publicUser(row) {
  return {
    id: row.id,
    login: row.login,
    display_name: row.display_name || row.login,
    bio: row.bio || '',
    role: row.role,
    created: row.created,
  };
}

function parseTags(value) {
  try {
    const parsed = JSON.parse(value);
    return Array.isArray(parsed) ? parsed : [];
  } catch { return []; }
}

function compareVersionRows(left, right) {
  let a;
  let b;
  try { a = versionTuple(left.version); } catch { a = [0, 0, 0]; }
  try { b = versionTuple(right.version); } catch { b = [0, 0, 0]; }
  for (let i = 0; i < 3; i += 1) {
    if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1;
  }
  return left.revision === right.revision ? 0 : (left.revision < right.revision ? -1 : 1);
}

function isUniqueError(error) {
  return /UNIQUE|constraint/i.test(String(error && error.message ? error.message : error));
}

class R2BlobStore {
  constructor(bucket) { this.bucket = bucket; }

  async get(key) { return await this.bucket.get(key); }

  async put(key, value, options) { return await this.bucket.put(key, value, options); }

  async delete(key) { return await this.bucket.delete(key); }
}

class KvBlobStore {
  constructor(namespace) { this.namespace = namespace; }

  async get(key) {
    const buffer = await this.namespace.get(key, { type: 'arrayBuffer' });
    if (buffer === null || buffer === undefined) return null;
    let bytes;
    if (buffer instanceof ArrayBuffer) bytes = buffer;
    else if (ArrayBuffer.isView(buffer)) {
      bytes = buffer.buffer.slice(buffer.byteOffset, buffer.byteOffset + buffer.byteLength);
    } else bytes = new TextEncoder().encode(String(buffer)).buffer;
    return { async arrayBuffer() { return bytes; } };
  }

  async put(key, value) {
    const bytes = value instanceof ArrayBuffer
      ? value
      : value.buffer.slice(value.byteOffset, value.byteOffset + value.byteLength);
    return await this.namespace.put(key, bytes);
  }

  async delete(key) { return await this.namespace.delete(key); }
}

class Db {
  constructor(d1) { this.d1 = d1; }

  async first(sql, params = []) {
    return await this.d1.prepare(sql).bind(...params).first();
  }

  async all(sql, params = []) {
    const result = await this.d1.prepare(sql).bind(...params).all();
    return result && Array.isArray(result.results) ? result.results : [];
  }

  async run(sql, params = []) {
    return await this.d1.prepare(sql).bind(...params).run();
  }

  async batch(statements) {
    if (!statements.length) return [];
    return await this.d1.batch(statements.map(([sql, params = []]) => this.d1.prepare(sql).bind(...params)));
  }
}

export class WorkshopStore {
  constructor(env, { clock = () => Date.now() / 1000, version = SERVICE_VERSION } = {}) {
    this.db = new Db(env.DB);
    if (env.BLOBS) this.blobs = new R2BlobStore(env.BLOBS);
    else if (env.BLOB_KV) this.blobs = new KvBlobStore(env.BLOB_KV);
    else throw new Error('workshop service has no blob storage binding');
    this.clock = clock;
    this.version = version;
    this.githubLogin = Boolean(env.GITHUB_CLIENT_ID && env.GITHUB_CLIENT_SECRET);
  }

  async _userByLogin(login) {
    return await this.db.first('SELECT * FROM users WHERE login = ? COLLATE NOCASE', [login]);
  }

  async createUser(login, password, {
    role = 'user', displayName = '', bio = '', now = null,
  } = {}) {
    login = loginField(login);
    password = passwordField(password);
    if (!ROLES.includes(role)) throw new ValidationFailed('用户角色无效');
    displayName = textField(displayName || login, '显示名称', 32, {
      required: false, defaultValue: login,
    });
    bio = textField(bio, '个人简介', 200, {
      required: false, multiline: true, defaultValue: '',
    });
    const { digest, salt } = await hashPassword(password);
    const stamp = now === null ? nowSeconds(this.clock) : Math.trunc(now);
    try {
      await this.db.run(
        'INSERT INTO users(login, display_name, bio, password_hash, password_salt, role, created) '
        + 'VALUES(?,?,?,?,?,?,?)',
        [login, displayName, bio, digest, salt, role, stamp],
      );
    } catch (error) {
      if (isUniqueError(error)) throw new Conflict('用户名已被占用');
      throw error;
    }
    return publicUser(await this._userByLogin(login));
  }

  async createSession(user, { now = null } = {}) {
    const stamp = now === null ? nowSeconds(this.clock) : Math.trunc(now);
    const token = newToken();
    const digest = await tokenHash(token);
    await this.db.batch([
      ['DELETE FROM sessions WHERE expires <= ?', [stamp]],
      ['INSERT INTO sessions(token_hash, user_id, created, expires) VALUES(?,?,?,?)',
        [digest, user.id, stamp, stamp + SESSION_TTL]],
    ]);
    return token;
  }

  async login(login, password, { now = null } = {}) {
    if (typeof login !== 'string' || typeof password !== 'string') {
      throw new Unauthorized('用户名或密码错误');
    }
    const stamp = now === null ? nowSeconds(this.clock) : Math.trunc(now);
    const row = await this._userByLogin(login.trim());
    if (!row || row.disabled) {
      await verifyPassword(password, '00'.repeat(32), '00'.repeat(16), PBKDF2_ITERATIONS);
      throw new Unauthorized('用户名或密码错误');
    }
    if (!await verifyPassword(password, row.password_hash, row.password_salt, PBKDF2_ITERATIONS)) {
      throw new Unauthorized('用户名或密码错误');
    }
    const token = await this.createSession(row, { now: stamp });
    return [token, publicUser(row)];
  }

  async loginGithub(profile, { now = null } = {}) {
    const githubId = profile && profile.id;
    if (typeof githubId !== 'number' || !Number.isInteger(githubId) || githubId <= 0) {
      throw new ValidationFailed('GitHub 账号信息无效');
    }
    const existing = await this.db.first('SELECT * FROM users WHERE github_id = ?', [githubId]);
    if (existing) {
      if (existing.disabled) throw new Forbidden('该账号已被停用');
      return publicUser(existing);
    }
    const stamp = now === null ? nowSeconds(this.clock) : Math.trunc(now);
    const rawLogin = typeof profile.login === 'string' ? profile.login.trim() : '';
    let login = /^[A-Za-z0-9][A-Za-z0-9_.-]{2,23}$/.test(rawLogin) ? rawLogin : `gh-${githubId}`;
    if (login.length > 24 || await this._userByLogin(login)) login = `gh-${githubId}`;
    if (login.length > 24) login = `gh-${githubId}`.slice(0, 24);
    if (await this._userByLogin(login)) throw new Conflict('GitHub 账号对应的工坊用户名已被占用');
    const displaySource = String(profile.name || profile.login || login).trim().slice(0, 32) || login;
    const displayName = textField(displaySource, '显示名称', 32, {
      required: false, defaultValue: login,
    });
    await this.db.run(
      'INSERT INTO users(login, display_name, bio, password_hash, password_salt, role, disabled, created, github_id) '
      + 'VALUES(?,?,?,?,?,?,?,?,?)',
      [login, displayName, '', '', '', 'user', 0, stamp, githubId],
    );
    const row = await this._userByLogin(login);
    if (!row) throw new Error('GitHub 登录失败');
    return publicUser(row);
  }

  async createPairing(user, challenge, { now = null, ttl = 300 } = {}) {
    if (typeof challenge !== 'string' || !/^[a-f0-9]{64}$/.test(challenge)) {
      throw new ValidationFailed('配对码无效');
    }
    if (!user || typeof user.id !== 'number' || user.id <= 0) {
      throw new Unauthorized('请先登录工坊账号');
    }
    const stamp = now === null ? nowSeconds(this.clock) : Math.trunc(now);
    await this.db.batch([
      ['DELETE FROM pairings WHERE expires <= ?', [stamp]],
      ['INSERT INTO pairings(challenge, user_id, expires) VALUES(?,?,?) '
        + 'ON CONFLICT(challenge) DO UPDATE SET user_id = excluded.user_id, expires = excluded.expires',
        [challenge, user.id, stamp + ttl]],
    ]);
    return true;
  }

  async consumePairing(secret, { now = null } = {}) {
    if (typeof secret !== 'string' || !/^[a-f0-9]{64}$/.test(secret)) {
      throw new ValidationFailed('登录请求无效');
    }
    const stamp = now === null ? nowSeconds(this.clock) : Math.trunc(now);
    const challenge = await sha256Hex(new TextEncoder().encode(secret));
    const pairing = await this.db.first(
      'SELECT * FROM pairings WHERE challenge = ? AND expires > ?', [challenge, stamp],
    );
    if (!pairing) return null;
    await this.db.run('DELETE FROM pairings WHERE challenge = ?', [challenge]);
    const row = await this.db.first('SELECT * FROM users WHERE id = ? AND disabled = 0', [pairing.user_id]);
    if (!row) return null;
    const token = await this.createSession(row, { now: stamp });
    return { token, user: publicUser(row) };
  }

  async authenticate(token, { now = null } = {}) {
    if (!validTokenShape(token)) return null;
    const stamp = now === null ? nowSeconds(this.clock) : Math.trunc(now);
    const digest = await tokenHash(token);
    const row = await this.db.first(
      'SELECT users.* FROM sessions JOIN users ON users.id = sessions.user_id '
      + 'WHERE sessions.token_hash = ? AND sessions.expires > ? AND users.disabled = 0',
      [digest, stamp],
    );
    return row ? publicUser(row) : null;
  }

  async logout(token) {
    if (!validTokenShape(token)) return;
    await this.db.run('DELETE FROM sessions WHERE token_hash = ?', [await tokenHash(token)]);
  }

  async setPassword(login, password) {
    password = passwordField(password);
    const { digest, salt } = await hashPassword(password);
    const row = await this._userByLogin(login);
    if (!row) throw new NotFound('用户不存在');
    await this.db.batch([
      ['UPDATE users SET password_hash = ?, password_salt = ? WHERE id = ?', [digest, salt, row.id]],
      ['DELETE FROM sessions WHERE user_id = ?', [row.id]],
    ]);
  }

  async _statsFor(workNumbers, user) {
    const numbers = [...new Set(workNumbers)];
    const stats = new Map();
    if (!numbers.length) return stats;
    const encoded = JSON.stringify(numbers);
    const rows = await this.db.all(
      `SELECT work_number,
        COALESCE(SUM(CASE WHEN key = 'like' AND value = 1 THEN 1 ELSE 0 END), 0) AS likes,
        COALESCE(SUM(CASE WHEN key = 'star' AND value > 0 THEN 1 ELSE 0 END), 0) AS ratings,
        COALESCE(AVG(CASE WHEN key = 'star' AND value > 0 THEN value END), 0) AS rating
       FROM votes WHERE work_number IN (SELECT value FROM json_each(?)) GROUP BY work_number`,
      [encoded],
    );
    const downloadsRows = await this.db.all(
      'SELECT work_number, COALESCE(SUM(downloads), 0) AS downloads FROM versions '
      + 'WHERE work_number IN (SELECT value FROM json_each(?)) GROUP BY work_number',
      [encoded],
    );
    const mineByWork = new Map();
    if (user) {
      const mineRows = await this.db.all(
        'SELECT work_number, key, value FROM votes WHERE user_id = ? '
        + 'AND work_number IN (SELECT value FROM json_each(?))',
        [user.id, encoded],
      );
      for (const row of mineRows) {
        if (!mineByWork.has(row.work_number)) mineByWork.set(row.work_number, {});
        const mine = mineByWork.get(row.work_number);
        if (['like', 'save', 'follow', 'star'].includes(row.key)) mine[row.key] = Number(row.value || 0);
      }
    }
    const byNumber = new Map(rows.map((row) => [row.work_number, row]));
    const downloadsByNumber = new Map(downloadsRows.map((row) => [row.work_number, row.downloads]));
    for (const number of numbers) {
      const row = byNumber.get(number) || {};
      const mine = mineByWork.get(number) || { like: 0, save: 0, follow: 0, star: 0 };
      const ratings = Math.trunc(row.ratings || 0);
      const rating = Number(row.rating || 0);
      stats.set(number, {
        likes: Math.trunc(row.likes || 0),
        ratings,
        rating: Math.round(rating * 10000) / 10000,
        downloads: Math.trunc(downloadsByNumber.get(number) || 0),
        stars: ratings ? Math.min(5, Math.max(0, Math.floor(rating + 0.5))) : 0,
        liked: mine.like === 1 ? 1 : 0,
        saved: mine.save === 1 ? 1 : 0,
        follow: mine.follow === 1 ? 1 : 0,
        my_rating: mine.star || 0,
      });
    }
    return stats;
  }

  async _coverRevisions(revisions) {
    const unique = [...new Set(revisions)];
    if (!unique.length) return new Set();
    const rows = await this.db.all(
      'SELECT revision FROM covers WHERE revision IN (SELECT value FROM json_each(?))',
      [JSON.stringify(unique)],
    );
    return new Set(rows.map((row) => row.revision));
  }

  _row(versionRow, stats, cover) {
    const tags = parseTags(versionRow.tags);
    return {
      id: versionRow.work_number,
      slug: versionRow.slug,
      title: versionRow.title,
      description: versionRow.description,
      category: versionRow.category,
      version: versionRow.version,
      minimum: versionRow.minimum,
      author: versionRow.author,
      tags,
      updated: versionRow.updated,
      downloads: stats.downloads,
      likes: stats.likes,
      ratings: stats.ratings,
      rating: stats.rating,
      stars: stats.stars,
      liked: stats.liked,
      saved: stats.saved,
      follow: stats.follow,
      my_rating: stats.my_rating,
      notes: versionRow.notes,
      status: versionRow.status,
      reason: versionRow.reason,
      bytes: versionRow.bytes,
      hash: versionRow.hash,
      revision: versionRow.revision,
      cover: cover ? 1 : 0,
      kind: versionRow.kind,
      schema: versionRow.schema,
      license: versionRow.license,
    };
  }

  async _hydrate(versions, user) {
    if (!versions.length) return [];
    const stats = await this._statsFor(versions.map((row) => row.work_number), user);
    const covers = await this._coverRevisions(versions.map((row) => row.revision));
    return versions.map((version) => this._row(
      version,
      stats.get(version.work_number),
      covers.has(version.revision),
    ));
  }

  async _versionByRevision(revision) {
    return await this.db.first(`${VERSION_SELECT} WHERE v.revision = ?`, [revision]);
  }

  async _rowByRevision(revision, user) {
    const version = await this._versionByRevision(revision);
    if (!version) return null;
    return (await this._hydrate([version], user))[0];
  }

  async _publishedVersions(number) {
    return await this.db.all(
      `${VERSION_SELECT} WHERE v.work_number = ? AND v.status = 'published' ORDER BY v.revision DESC`,
      [number],
    );
  }

  async _latestPublished(number) {
    const rows = await this._publishedVersions(number);
    if (!rows.length) return null;
    return rows.reduce((best, row) => (compareVersionRows(row, best) > 0 ? row : best), rows[0]);
  }

  async _canSeeWork(number, user) {
    const work = await this.db.first('SELECT * FROM works WHERE number = ?', [number]);
    if (!work) return null;
    const published = await this.db.first(
      "SELECT 1 AS has FROM versions WHERE work_number = ? AND status = 'published' LIMIT 1", [number],
    );
    if (published) return work;
    if (user && (user.role === 'admin' || work.owner_id === user.id)) return work;
    return null;
  }

  async listWorks(user = null, {
    q = '', category = '', sort = 'updated', limit = 150,
  } = {}) {
    limit = Math.max(1, Math.min(150, Math.trunc(limit)));
    const rows = await this.db.all(
      `${VERSION_SELECT} WHERE v.status = 'published' ORDER BY v.revision DESC`,
    );
    const latest = new Map();
    for (const row of rows) {
      const existing = latest.get(row.work_number);
      if (!existing || compareVersionRows(row, existing) > 0) latest.set(row.work_number, row);
    }
    const terms = q.toLowerCase().split(/\s+/).filter(Boolean);
    const filtered = [];
    for (const version of latest.values()) {
      if (category && version.category !== category) continue;
      if (q) {
        const tags = parseTags(version.tags);
        const haystack = [
          version.slug, version.title, version.description, version.category,
          '@' + version.author, `SP-${version.work_number}`, ...tags,
        ].join(' ').toLowerCase();
        if (!terms.every((term) => haystack.includes(term.replace(/^#+/, '')))) continue;
      }
      filtered.push(version);
    }
    const hydrated = await this._hydrate(filtered, user);
    const titleKey = (row) => row.title.toLowerCase();
    if (sort === 'downloads') {
      hydrated.sort((a, b) => (b.downloads - a.downloads) || titleKey(a).localeCompare(titleKey(b)));
    } else if (sort === 'rating') {
      hydrated.sort((a, b) => (b.rating - a.rating) || (b.ratings - a.ratings)
        || titleKey(a).localeCompare(titleKey(b)));
    } else if (sort === 'stars') {
      hydrated.sort((a, b) => (b.stars - a.stars) || (b.rating - a.rating)
        || titleKey(a).localeCompare(titleKey(b)));
    } else if (sort === 'name') {
      hydrated.sort((a, b) => titleKey(a).localeCompare(titleKey(b)));
    } else {
      hydrated.sort((a, b) => (b.updated - a.updated) || titleKey(a).localeCompare(titleKey(b)));
    }
    return hydrated.slice(0, limit);
  }

  async getDetail(number, user = null) {
    const work = await this._canSeeWork(number, user);
    if (!work) throw new NotFound('未找到作品');
    const privileged = user && (user.role === 'admin' || work.owner_id === user.id);
    const versions = privileged
      ? await this.db.all(
        `${VERSION_SELECT} WHERE v.work_number = ? ORDER BY v.revision DESC`, [number],
      )
      : await this._publishedVersions(number);
    const rows = await this._hydrate(versions, user);
    const comments = await this._commentsFor(number, user);
    return {
      versions: rows,
      comments,
      user: user ? {
        login: user.login, role: user.role, display_name: user.display_name,
      } : null,
      admin: Boolean(user && user.role === 'admin'),
    };
  }

  async getDownload(revision) {
    const row = await this.db.first(
      `SELECT v.status, v.hash, w.kind FROM versions v JOIN works w ON w.number = v.work_number
       WHERE v.revision = ?`, [revision],
    );
    if (!row || row.status !== 'published') throw new NotFound('未找到可下载的版本');
    const stored = await this.blobs.get(`content/${revision}`);
    if (!stored) throw new NotFound('未找到可下载的版本');
    await this.db.run('UPDATE versions SET downloads = downloads + 1 WHERE revision = ?', [revision]);
    const body = new Uint8Array(await stored.arrayBuffer());
    const contentType = row.kind === 'plugin' ? 'application/zip' : 'application/json; charset=utf-8';
    return { body, contentType };
  }

  async getCover(revision) {
    const row = await this.db.first(
      `SELECT c.content_type, c.hash FROM covers c JOIN versions v ON v.revision = c.revision
       WHERE c.revision = ? AND v.status = 'published'`, [revision],
    );
    if (!row) throw new NotFound('未找到封面');
    const stored = await this.blobs.get(`cover/${revision}`);
    if (!stored) throw new NotFound('未找到封面');
    return {
      body: new Uint8Array(await stored.arrayBuffer()),
      contentType: row.content_type,
      digest: row.hash,
    };
  }

  async _nextWorkNumber(slug) {
    const existing = await this.db.first('SELECT number FROM works WHERE slug = ? COLLATE NOCASE', [slug]);
    return existing ? existing.number : null;
  }

  async createSubmission(user, payload, { now = null } = {}) {
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
      throw new ValidationFailed('请求体必须是 JSON 对象');
    }
    const metadata = validateMetadata(payload);
    const { kind, schema } = metadata;
    const maxBytes = kind === 'plugin' ? MAX_PLUGIN_BYTES : MAX_DATA_BYTES;
    const content = decodeBase64(payload.content_base64, '作品内容', maxBytes);
    const validated = await validateContent(kind, schema, metadata.slug, metadata.version, content);
    metadata.slug = validated.slug;
    const cover = coverContent(payload.cover_base64, payload.cover_type);
    const stamp = now === null ? nowSeconds(this.clock) : Math.trunc(now);
    const existing = await this.db.first('SELECT * FROM works WHERE slug = ? COLLATE NOCASE', [metadata.slug]);
    let number;
    let createdWork = false;
    if (existing) {
      if (existing.owner_id !== user.id) throw new Forbidden('不能更新其他作者的作品');
      if (existing.kind !== kind || existing.schema !== schema) {
        throw new Conflict('新版本的作品类型和格式必须与原作品一致');
      }
      const pending = await this.db.first(
        "SELECT COUNT(*) AS count FROM versions WHERE work_number = ? AND status = 'pending'",
        [existing.number],
      );
      if (Number(pending && pending.count)) throw new Conflict('该作品已有待审核版本，请等待审核后再提交');
      const versions = await this.db.all('SELECT version FROM versions WHERE work_number = ?', [existing.number]);
      if (versions.length) {
        let maxTuple = [0, 0, 0];
        for (const row of versions) {
          try {
            const tuple = versionTuple(row.version);
            if (tuple[0] > maxTuple[0] || (tuple[0] === maxTuple[0] && (tuple[1] > maxTuple[1]
                || (tuple[1] === maxTuple[1] && tuple[2] > maxTuple[2])))) maxTuple = tuple;
          } catch { /* ignore malformed historical versions */ }
        }
        const nextTuple = versionTuple(metadata.version);
        if (nextTuple[0] < maxTuple[0] || (nextTuple[0] === maxTuple[0] && (nextTuple[1] < maxTuple[1]
            || (nextTuple[1] === maxTuple[1] && nextTuple[2] <= maxTuple[2])))) {
          throw new Conflict('新版本号必须高于该作品已有的所有版本');
        }
      }
      number = existing.number;
      await this.db.run('UPDATE works SET updated = ? WHERE number = ?', [stamp, number]);
    } else {
      try {
        const result = await this.db.run(
          'INSERT INTO works(slug, owner_id, kind, schema, created, updated) VALUES(?,?,?,?,?,?)',
          [metadata.slug, user.id, kind, schema, stamp, stamp],
        );
        number = result && result.meta && result.meta.last_row_id
          ? Number(result.meta.last_row_id) : await this._nextWorkNumber(metadata.slug);
        createdWork = true;
      } catch (error) {
        if (isUniqueError(error)) throw new Conflict('作品 ID 已被占用');
        throw error;
      }
    }
    let revision;
    try {
      const result = await this.db.run(
        'INSERT INTO versions(work_number, version, title, description, category, minimum, tags, '
        + 'notes, license, status, bytes, hash, author, created, updated) '
        + 'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
        [
          number, metadata.version, metadata.title, metadata.description, metadata.category,
          metadata.minimum, JSON.stringify(metadata.tags), metadata.notes, metadata.license,
          'pending', content.length, validated.sha256, user.login, stamp, stamp,
        ],
      );
      revision = result && result.meta && result.meta.last_row_id
        ? Number(result.meta.last_row_id) : null;
      if (!revision) {
        const inserted = await this.db.first(
          'SELECT revision FROM versions WHERE work_number = ? AND version = ?', [number, metadata.version],
        );
        if (!inserted) throw new Conflict('该版本号已存在');
        revision = inserted.revision;
      }
    } catch (error) {
      if (isUniqueError(error)) throw new Conflict('该版本号已存在');
      if (createdWork) await this.db.run('DELETE FROM works WHERE number = ?', [number]);
      throw error;
    }
    try {
      await this.blobs.put(`content/${revision}`, content, {
        httpMetadata: { contentType: 'application/octet-stream' },
      });
      if (cover) {
        await this.blobs.put(`cover/${revision}`, cover.data, {
          httpMetadata: { contentType: cover.contentType },
        });
        await this.db.run(
          'INSERT INTO covers(revision, content_type, bytes, hash) VALUES(?,?,?,?)',
          [revision, cover.contentType, cover.data.length, await sha256Hex(cover.data)],
        );
      }
    } catch (error) {
      await this.db.run('DELETE FROM covers WHERE revision = ?', [revision]);
      await this.db.run('DELETE FROM versions WHERE revision = ?', [revision]);
      if (createdWork) await this.db.run('DELETE FROM works WHERE number = ?', [number]);
      try { await this.blobs.delete(`content/${revision}`); } catch { /* best effort */ }
      if (cover) { try { await this.blobs.delete(`cover/${revision}`); } catch { /* best effort */ } }
      throw error;
    }
    return await this._rowByRevision(revision, user);
  }

  async myWorks(user) {
    const versions = await this.db.all(
      `${VERSION_SELECT} WHERE w.owner_id = ? ORDER BY w.updated DESC, v.revision DESC`, [user.id],
    );
    return await this._hydrate(versions, user);
  }

  async reviewWork(admin, number, revision, action, reason = '', { now = null } = {}) {
    if (!admin || admin.role !== 'admin') throw new Forbidden('需要管理员权限');
    if (!['publish', 'reject', 'withdraw'].includes(action)) throw new ValidationFailed('审核动作无效');
    reason = textField(reason ?? '', '审核说明', 500, {
      required: false, multiline: true, defaultValue: '',
    });
    if (action === 'reject' && !reason) throw new ValidationFailed('驳回必须填写审核说明');
    const stamp = now === null ? nowSeconds(this.clock) : Math.trunc(now);
    const work = await this.db.first('SELECT * FROM works WHERE number = ?', [number]);
    if (!work) throw new NotFound('未找到作品');
    if (action === 'withdraw' && (revision === null || revision === undefined)) {
      await this.db.batch([
        ["UPDATE versions SET status = 'withdrawn', reason = ?, updated = ? "
          + "WHERE work_number = ? AND status = 'published'", [reason, stamp, number]],
        ['UPDATE works SET updated = ? WHERE number = ?', [stamp, number]],
      ]);
      const latest = await this.db.first(
        'SELECT revision FROM versions WHERE work_number = ? ORDER BY revision DESC LIMIT 1', [number],
      );
      if (!latest) throw new NotFound('未找到作品版本');
      return await this._rowByRevision(latest.revision, admin);
    }
    if (revision === null || revision === undefined) throw new ValidationFailed('请指定版本编号');
    const version = await this.db.first(
      'SELECT * FROM versions WHERE revision = ? AND work_number = ?', [revision, number],
    );
    if (!version) throw new NotFound('未找到作品版本');
    let status;
    let storedReason;
    if (action === 'publish') { status = 'published'; storedReason = ''; }
    else if (action === 'reject') { status = 'rejected'; storedReason = reason; }
    else { status = 'withdrawn'; storedReason = reason; }
    await this.db.batch([
      ['UPDATE versions SET status = ?, reason = ?, updated = ? WHERE revision = ?',
        [status, storedReason, stamp, revision]],
      ['UPDATE works SET updated = ? WHERE number = ?', [stamp, number]],
    ]);
    return await this._rowByRevision(revision, admin);
  }

  async vote(user, number, key, value, { now = null } = {}) {
    if (!['like', 'save', 'follow', 'star'].includes(key)) throw new ValidationFailed('投票类型无效');
    if (typeof value !== 'number' || !Number.isInteger(value)) throw new ValidationFailed('投票值必须是整数');
    if (key === 'star') {
      if (value < 0 || value > 5) throw new ValidationFailed('评分必须在 0–5 之间');
    } else if (value !== 0 && value !== 1) {
      throw new ValidationFailed('投票值必须是 0 或 1');
    }
    const stamp = now === null ? nowSeconds(this.clock) : Math.trunc(now);
    if (!await this._canSeeWork(number, user)) throw new NotFound('未找到作品');
    const published = await this.db.first(
      "SELECT 1 AS has FROM versions WHERE work_number = ? AND status = 'published' LIMIT 1", [number],
    );
    if (!published) throw new NotFound('未找到已发布作品');
    if (value === 0) {
      await this.db.run(
        'DELETE FROM votes WHERE user_id = ? AND work_number = ? AND key = ?', [user.id, number, key],
      );
    } else {
      await this.db.run(
        'INSERT INTO votes(user_id, work_number, key, value, updated) VALUES(?,?,?,?,?) '
        + 'ON CONFLICT(user_id, work_number, key) DO UPDATE SET '
        + 'value = excluded.value, updated = excluded.updated',
        [user.id, number, key, value, stamp],
      );
    }
    const latest = await this._latestPublished(number);
    return await this._rowByRevision(latest.revision, user);
  }

  async collections(user, key = 'save') {
    if (!['save', 'follow', 'like'].includes(key)) throw new ValidationFailed('收藏类型无效');
    const numbers = await this.db.all(
      'SELECT work_number FROM votes WHERE user_id = ? AND key = ? AND value = 1 ORDER BY updated DESC',
      [user.id, key],
    );
    if (!numbers.length) return [];
    const ids = numbers.map((row) => row.work_number);
    const versions = await this.db.all(
      `${VERSION_SELECT} WHERE v.work_number IN (SELECT value FROM json_each(?)) AND v.status = 'published'
       ORDER BY v.revision DESC`,
      [JSON.stringify(ids)],
    );
    const latest = new Map();
    for (const row of versions) {
      const existing = latest.get(row.work_number);
      if (!existing || compareVersionRows(row, existing) > 0) latest.set(row.work_number, row);
    }
    const rows = await this._hydrate([...latest.values()], user);
    const byNumber = new Map(rows.map((row) => [row.id, row]));
    return ids.map((id) => byNumber.get(id)).filter(Boolean);
  }

  async _commentsFor(number, user) {
    const rows = await this.db.all(
      'SELECT comments.*, users.login, users.display_name FROM comments '
      + 'JOIN users ON users.id = comments.user_id '
      + 'WHERE comments.work_number = ? AND comments.deleted = 0 '
      + 'ORDER BY comments.created ASC, comments.id ASC LIMIT 100',
      [number],
    );
    return rows.map((row) => ({
      id: row.id,
      work: number,
      author: row.login,
      display_name: row.display_name || row.login,
      body: row.body,
      created: row.created,
      updated: row.updated,
      mine: Boolean(user && user.id === row.user_id),
    }));
  }

  async listComments(number, user = null) {
    if (!await this._canSeeWork(number, user)) throw new NotFound('未找到作品');
    return await this._commentsFor(number, user);
  }

  async addComment(user, number, body, { now = null } = {}) {
    body = commentBody(body);
    const stamp = now === null ? nowSeconds(this.clock) : Math.trunc(now);
    if (!await this._canSeeWork(number, user)) throw new NotFound('未找到已发布作品');
    const published = await this.db.first(
      "SELECT 1 AS has FROM versions WHERE work_number = ? AND status = 'published' LIMIT 1", [number],
    );
    if (!published) throw new NotFound('未找到已发布作品');
    const result = await this.db.run(
      'INSERT INTO comments(work_number, user_id, body, created, updated) VALUES(?,?,?,?,?)',
      [number, user.id, body, stamp, stamp],
    );
    const id = Number(result.meta.last_row_id);
    const row = await this.db.first(
      'SELECT comments.*, users.login, users.display_name FROM comments '
      + 'JOIN users ON users.id = comments.user_id WHERE comments.id = ?', [id],
    );
    return {
      id: row.id,
      work: number,
      author: row.login,
      display_name: row.display_name || row.login,
      body: row.body,
      created: row.created,
      updated: row.updated,
      mine: true,
    };
  }

  async deleteComment(user, commentId, { now = null } = {}) {
    const stamp = now === null ? nowSeconds(this.clock) : Math.trunc(now);
    const row = await this.db.first('SELECT * FROM comments WHERE id = ?', [commentId]);
    if (!row || row.deleted) throw new NotFound('评论不存在');
    if (row.user_id !== user.id && user.role !== 'admin') throw new Forbidden('只能删除自己的评论');
    await this.db.run('UPDATE comments SET deleted = 1, updated = ? WHERE id = ?', [stamp, commentId]);
    return { ok: true, id: commentId };
  }

  async report(user, targetType, targetId, reason, { now = null } = {}) {
    if (!['work', 'comment'].includes(targetType)) throw new ValidationFailed('举报对象类型无效');
    if (typeof targetId !== 'number' || !Number.isInteger(targetId) || targetId < 1) {
      throw new ValidationFailed('举报对象编号无效');
    }
    reason = reportReason(reason);
    const stamp = now === null ? nowSeconds(this.clock) : Math.trunc(now);
    const target = targetType === 'work'
      ? await this.db.first('SELECT 1 AS ok FROM works WHERE number = ?', [targetId])
      : await this.db.first('SELECT 1 AS ok FROM comments WHERE id = ? AND deleted = 0', [targetId]);
    if (!target) throw new NotFound('举报对象不存在');
    const result = await this.db.run(
      'INSERT INTO reports(reporter_id, target_type, target_id, reason, created) VALUES(?,?,?,?,?)',
      [user.id, targetType, targetId, reason, stamp],
    );
    return { id: Number(result.meta.last_row_id), status: 'open', created: stamp };
  }

  async listReports(admin, status = 'open') {
    if (!admin || admin.role !== 'admin') throw new Forbidden('需要管理员权限');
    if (!['open', 'resolved', 'dismissed', 'all'].includes(status)) throw new ValidationFailed('举报状态无效');
    const rows = status === 'all'
      ? await this.db.all(
        'SELECT reports.*, users.login AS reporter FROM reports '
        + 'JOIN users ON users.id = reports.reporter_id ORDER BY reports.created DESC LIMIT 200',
      )
      : await this.db.all(
        'SELECT reports.*, users.login AS reporter FROM reports '
        + 'JOIN users ON users.id = reports.reporter_id WHERE reports.status = ? '
        + 'ORDER BY reports.created DESC LIMIT 200', [status],
      );
    return rows.map((row) => ({
      id: row.id,
      target_type: row.target_type,
      target_id: row.target_id,
      reason: row.reason,
      reporter: row.reporter,
      created: row.created,
      status: row.status,
      note: row.note,
    }));
  }

  async resolveReport(admin, reportId, action, note = '', { now = null } = {}) {
    if (!admin || admin.role !== 'admin') throw new Forbidden('需要管理员权限');
    if (!['dismiss', 'remove'].includes(action)) throw new ValidationFailed('处理动作无效');
    note = textField(note ?? '', '处理备注', 200, {
      required: false, multiline: true, defaultValue: '',
    });
    const stamp = now === null ? nowSeconds(this.clock) : Math.trunc(now);
    const report = await this.db.first('SELECT * FROM reports WHERE id = ?', [reportId]);
    if (!report) throw new NotFound('举报不存在');
    if (action === 'remove') {
      if (report.target_type === 'comment') {
        await this.db.run('UPDATE comments SET deleted = 1, updated = ? WHERE id = ?', [stamp, report.target_id]);
      } else {
        await this.db.batch([
          ["UPDATE versions SET status = 'withdrawn', reason = ?, updated = ? "
            + "WHERE work_number = ? AND status = 'published'", [note || '举报处理', stamp, report.target_id]],
          ['UPDATE works SET updated = ? WHERE number = ?', [stamp, report.target_id]],
        ]);
      }
    }
    const newStatus = action === 'remove' ? 'resolved' : 'dismissed';
    await this.db.run(
      'UPDATE reports SET status = ?, handled_by = ?, note = ? WHERE id = ?',
      [newStatus, admin.id || null, note, reportId],
    );
    return { ok: true, id: reportId, status: newStatus };
  }

  async authorProfile(login) {
    const row = await this._userByLogin(login);
    if (!row || row.disabled) throw new NotFound('未找到作者');
    const worksCount = await this.db.first('SELECT COUNT(*) AS count FROM works WHERE owner_id = ?', [row.id]);
    const publishedCount = await this.db.first(
      'SELECT COUNT(DISTINCT versions.work_number) AS count FROM versions '
      + 'JOIN works ON works.number = versions.work_number '
      + "WHERE works.owner_id = ? AND versions.status = 'published'", [row.id],
    );
    return {
      login: row.login,
      display_name: row.display_name || row.login,
      bio: row.bio || '',
      joined: row.created,
      works_count: Number(worksCount && worksCount.count || 0),
      published_count: Number(publishedCount && publishedCount.count || 0),
    };
  }

  meta() {
    return {
      name: 'ok-spa-workshop',
      service_version: this.version,
      api: API_VERSION,
      schema: SCHEMA_VERSION,
      license: DEFAULT_LICENSE,
      licenses: [...ALLOWED_LICENSE_SET].sort(),
      capabilities: {
        auth: true,
        vote: true,
        comments: true,
        rating: true,
        report: true,
        submit: true,
        search: true,
        cover: true,
        my_works: true,
        github_login: this.githubLogin,
        pairing: this.githubLogin,
        kinds: WORK_KINDS.map(([kind, schema]) => ({ kind, schema })),
      },
      limits: {
        plugin_bytes: MAX_PLUGIN_BYTES,
        data_bytes: MAX_DATA_BYTES,
        cover_bytes: MAX_COVER_BYTES,
        comment_chars: MAX_COMMENT_CHARS,
        report_chars: MAX_REPORT_CHARS,
        listing_rows: 150,
      },
    };
  }
}
