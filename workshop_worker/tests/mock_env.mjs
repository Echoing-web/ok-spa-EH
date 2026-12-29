import { readFileSync } from 'node:fs';
import { DatabaseSync } from 'node:sqlite';
import { RateLimiter } from '../src/security.js';

class MockStatement {
  constructor(db, sql, params = []) {
    this.db = db;
    this.sql = sql;
    this.params = params;
  }

  bind(...params) {
    return new MockStatement(this.db, this.sql, params);
  }

  async first() {
    const row = this.db.prepare(this.sql).get(...this.params);
    return row === undefined ? null : row;
  }

  async all() {
    const results = this.db.prepare(this.sql).all(...this.params);
    return { success: true, results };
  }

  async run() {
    const info = this.db.prepare(this.sql).run(...this.params);
    return {
      success: true,
      results: [],
      meta: {
        last_row_id: Number(info.lastInsertRowid),
        changes: Number(info.changes),
      },
    };
  }
}

export class MockD1 {
  constructor(schemaPath) {
    this.db = new DatabaseSync(':memory:');
    this.db.exec('PRAGMA foreign_keys = ON');
    this.db.exec(readFileSync(schemaPath, 'utf8'));
  }

  prepare(sql) {
    return new MockStatement(this.db, sql);
  }

  async batch(statements) {
    const results = [];
    this.db.exec('BEGIN');
    try {
      for (const statement of statements) results.push(await statement.run());
      this.db.exec('COMMIT');
    } catch (error) {
      this.db.exec('ROLLBACK');
      throw error;
    }
    return results;
  }

  close() { this.db.close(); }
}

export class MockR2 {
  constructor() { this.objects = new Map(); }

  async put(key, value, options = {}) {
    const bytes = typeof value === 'string' ? new TextEncoder().encode(value) : new Uint8Array(value);
    this.objects.set(key, { bytes: bytes.slice(), options });
    return { key };
  }

  async get(key) {
    const stored = this.objects.get(key);
    if (!stored) return null;
    const bytes = stored.bytes;
    return {
      key,
      size: bytes.byteLength,
      httpMetadata: stored.options.httpMetadata,
      async arrayBuffer() { return bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength); },
      async text() { return new TextDecoder().decode(bytes); },
    };
  }

  async delete(key) { this.objects.delete(key); }
}

export class MockKV {
  constructor() { this.values = new Map(); }

  async put(key, value) {
    let bytes;
    if (typeof value === 'string') bytes = new TextEncoder().encode(value);
    else if (value instanceof ArrayBuffer) bytes = new Uint8Array(value);
    else bytes = new Uint8Array(value.buffer, value.byteOffset, value.byteLength);
    this.values.set(key, bytes.slice());
  }

  async get(key, options = {}) {
    const stored = this.values.get(key);
    if (!stored) return null;
    const type = typeof options === 'string' ? options : options.type;
    if (type === 'arrayBuffer') {
      return stored.buffer.slice(stored.byteOffset, stored.byteOffset + stored.byteLength);
    }
    if (type === 'json') return JSON.parse(new TextDecoder().decode(stored));
    if (type === 'stream') return new Blob([stored]).stream();
    return new TextDecoder().decode(stored);
  }

  async delete(key) { this.values.delete(key); }
}

export function createEnv(schemaPath, overrides = {}) {
  const d1 = new MockD1(schemaPath);
  const r2 = new MockR2();
  const env = {
    DB: d1,
    BLOBS: r2,
    ADMIN_TOKEN: 'admin-secret',
    RATE_LIMITER: new RateLimiter(),
  };
  Object.assign(env, overrides);
  return { env, d1, r2 };
}
