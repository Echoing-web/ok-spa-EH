import { spawnSync } from 'node:child_process';
import { pbkdf2Sync, randomBytes } from 'node:crypto';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const DATABASE_NAME = 'ok-spa-workshop';
// Keep in sync with PBKDF2_ITERATIONS in workshop_worker/src/security.js
// (Workers Web Crypto caps PBKDF2 at 100,000 iterations).
const ITERATIONS = 100_000;

function fail(message) {
  console.error(`error: ${message}`);
  process.exit(2);
}

const args = process.argv.slice(2);
const flags = new Set(args.filter((arg) => arg.startsWith('--')));
const positional = args.filter((arg) => !arg.startsWith('--'));
const username = positional[0];
if (!username) fail('用法：node workshop_worker/scripts/create-admin.mjs <用户名> [--local|--remote] [--display-name 名称] [--bio 简介]');

function option(name) {
  const index = args.indexOf(name);
  return index >= 0 ? args[index + 1] || '' : '';
}

if (!/^[A-Za-z0-9][A-Za-z0-9_.-]{2,23}$/.test(username)) {
  fail('用户名需为 3–24 位字母、数字、点、下划线或连字符');
}
let password = option('--password') || process.env.ADMIN_PASSWORD || '';
if (!password) {
  const chunks = [];
  for await (const chunk of process.stdin) chunks.push(chunk);
  password = Buffer.concat(chunks).toString('utf8').split(/\r?\n/)[0];
}
if (password.length < 8 || password.length > 128 || /[\x00-\x1f\x7f]/.test(password)) {
  fail('密码长度需为 8–128 个字符，且不能包含控制字符');
}
const displayName = option('--display-name') || username;
const bio = option('--bio') || '';
if (displayName.length > 32 || bio.length > 200) fail('显示名称或简介过长');

const salt = randomBytes(16);
const digest = pbkdf2Sync(password, salt, ITERATIONS, 32, 'sha256');
const quote = (value) => `'${String(value).replace(/'/g, "''")}'`;
const now = Math.floor(Date.now() / 1000);
const sql = `INSERT INTO users(login, display_name, bio, password_hash, password_salt, role, created) `
  + `VALUES(${quote(username)}, ${quote(displayName)}, ${quote(bio)}, ${quote(digest.toString('hex'))}, `
  + `${quote(salt.toString('hex'))}, 'admin', ${now}) `
  + `ON CONFLICT(login) DO UPDATE SET display_name = excluded.display_name, bio = excluded.bio, `
  + `password_hash = excluded.password_hash, password_salt = excluded.password_salt, `
  + `role = 'admin', disabled = 0`;

if (!flags.has('--local') && !flags.has('--remote')) {
  console.log(sql);
  process.exit(0);
}
const folder = mkdtempSync(path.join(os.tmpdir(), 'okspa-admin-'));
const sqlFile = path.join(folder, 'admin.sql');
writeFileSync(sqlFile, `${sql};\n`, 'utf8');
const result = spawnSync(
  'npx',
  ['--yes', 'wrangler', 'd1', 'execute', DATABASE_NAME,
    flags.has('--remote') ? '--remote' : '--local', '--file', `"${sqlFile}"`],
  {
    cwd: root,
    stdio: 'inherit',
    shell: process.platform === 'win32',
    env: { ...process.env, NODE_NO_WARNINGS: '1' },
  },
);
rmSync(folder, { recursive: true, force: true });
if (result.error) fail(result.error.message);
process.exit(result.status || 0);
