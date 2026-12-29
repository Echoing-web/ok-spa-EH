import { spawnSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const configPath = path.join(root, 'wrangler.toml');
const tokenDir = path.join(root, 'configs');
const tokenPath = path.join(tokenDir, 'workshop-admin-token.txt');
const DATABASE_NAME = 'ok-spa-workshop';
const BUCKET_NAME = 'ok-spa-workshop';

function npx(args, options = {}) {
  return spawnSync('npx', ['--yes', 'wrangler', ...args], {
    cwd: root,
    encoding: 'utf8',
    shell: process.platform === 'win32',
    env: { ...process.env, NODE_NO_WARNINGS: '1' },
    ...options,
  });
}

function output(result) {
  return `${result.stdout || ''}\n${result.stderr || ''}`;
}

function run(args, options = {}) {
  const result = npx(args, { stdio: 'inherit', ...options });
  if (result.status !== 0) {
    console.error(`命令失败：npx wrangler ${args.join(' ')}`);
    process.exit(result.status || 1);
  }
  return result;
}

function findDatabaseId(text) {
  const match = /database_id\s*=\s*"([0-9a-f-]{36})"/i.exec(text);
  if (match) return match[1];
  const uuid = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i.exec(text);
  return uuid ? uuid[0] : null;
}

function listDatabaseId() {
  const result = npx(['d1', 'list', '--json'], { stdio: ['ignore', 'pipe', 'pipe'] });
  const text = output(result);
  const start = text.indexOf('[');
  const end = text.lastIndexOf(']');
  if (start >= 0 && end > start) {
    try {
      const rows = JSON.parse(text.slice(start, end + 1));
      const row = rows.find((item) => item.name === DATABASE_NAME);
      if (row) return row.uuid || row.database_id || null;
    } catch { /* fall through */ }
  }
  return null;
}

const whoami = npx(['whoami'], { stdio: ['ignore', 'pipe', 'pipe'] });
if (whoami.status !== 0 || /not logged in|not authenticated/i.test(output(whoami))) {
  console.error('尚未登录 Cloudflare。请先运行：npx wrangler login');
  process.exit(1);
}

let config = readFileSync(configPath, 'utf8');
if (config.includes('00000000-0000-0000-0000-000000000000')) {
  console.log(`创建 D1 数据库 ${DATABASE_NAME} ...`);
  const created = npx(['d1', 'create', DATABASE_NAME, '--location', 'apac'], {
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let databaseId = findDatabaseId(output(created));
  if (created.status !== 0 || !databaseId) {
    databaseId = listDatabaseId();
    if (!databaseId) {
      console.error('创建或查找 D1 数据库失败：');
      console.error(output(created).trim());
      console.error('请运行 `npx wrangler d1 list` 查看数据库 ID，并手动写入 wrangler.toml。');
      process.exit(1);
    }
  }
  config = config.replace('00000000-0000-0000-0000-000000000000', databaseId);
  writeFileSync(configPath, config, 'utf8');
  console.log(`D1 database_id 已写入 wrangler.toml：${databaseId}`);
}

function removeSection(text, name) {
  const pattern = new RegExp(`\\r?\\n?\\[\\[${name}\\]\\][\\s\\S]*?(?=\\r?\\n\\[\\[|\\r?\\n\\[|$)`);
  return text.replace(pattern, '').replace(/\n{3,}/g, '\n\n').trimEnd();
}

function setStorageSection(text, section) {
  let next = removeSection(text, 'r2_buckets');
  next = removeSection(next, 'kv_namespaces');
  return `${next}\n\n${section.trim()}\n`;
}

function findKvId(text) {
  const match = /binding\s*=\s*"BLOB_KV"[\s\S]{0,80}?id\s*=\s*"([0-9a-f]+)"/i.exec(text);
  return match ? match[1] : null;
}

function listKvId() {
  const result = npx(['kv', 'namespace', 'list'], { stdio: ['ignore', 'pipe', 'pipe'] });
  const text = output(result);
  try {
    const rows = JSON.parse(text.slice(text.indexOf('['), text.lastIndexOf(']') + 1));
    const row = rows.find((item) => item.title === 'ok-spa-workshop-blobs');
    return row ? row.id : null;
  } catch { return null; }
}

let storageMode = 'r2';
console.log(`创建 R2 存储桶 ${BUCKET_NAME} ...`);
const bucket = npx(['r2', 'bucket', 'create', BUCKET_NAME, '--location', 'apac'], {
  stdio: ['ignore', 'pipe', 'pipe'],
});
const bucketOutput = output(bucket);
const r2Unavailable = /10042|enable R2|Please enable R2/i.test(bucketOutput);
if (bucket.status !== 0 && !/already exists|10004|bucket.*exist/i.test(bucketOutput) && !r2Unavailable) {
  console.error('创建 R2 存储桶失败：');
  console.error(bucketOutput.trim());
  process.exit(bucket.status || 1);
}

if (r2Unavailable) {
  storageMode = 'kv';
  let kvId = findKvId(config) || listKvId();
  if (!kvId) {
    console.log('创建 KV 命名空间 ok-spa-workshop-blobs ...');
    const createdKv = npx(['kv', 'namespace', 'create', 'ok-spa-workshop-blobs'], {
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    const match = /id\s*=\s*"([0-9a-f]+)"/i.exec(output(createdKv));
    kvId = match ? match[1] : listKvId();
    if (!kvId) {
      console.error('创建 KV 命名空间失败：');
      console.error(output(createdKv).trim());
      process.exit(1);
    }
  }
  config = setStorageSection(config, `[[kv_namespaces]]\nbinding = "BLOB_KV"\nid = "${kvId}"`);
  writeFileSync(configPath, config, 'utf8');
  console.log('R2 尚未在 Cloudflare 账号中开通，已改用 Workers KV 存储文件（10 万次读取/天、1000 次写入/天、1 GB 免费额度）。');
} else {
  config = setStorageSection(config, `[[r2_buckets]]\nbinding = "BLOBS"\nbucket_name = "${BUCKET_NAME}"`);
  writeFileSync(configPath, config, 'utf8');
}

console.log('初始化 D1 表结构 ...');
run(['d1', 'execute', DATABASE_NAME, '--remote', '--file', 'workshop_worker/schema.sql']);

let adminToken = process.env.ADMIN_TOKEN || '';
if (!adminToken) {
  if (existsSync(tokenPath)) {
    adminToken = readFileSync(tokenPath, 'utf8').trim();
  } else {
    mkdirSync(tokenDir, { recursive: true });
    adminToken = randomBytes(32).toString('hex');
    writeFileSync(tokenPath, `${adminToken}\n`, 'utf8');
  }
}
console.log('写入管理员令牌 Secret ADMIN_TOKEN ...');
const secret = npx(['secret', 'put', 'ADMIN_TOKEN'], {
  input: `${adminToken}\n`,
  stdio: ['pipe', 'pipe', 'pipe'],
});
if (secret.status !== 0) {
  console.error('写入 Secret 失败：');
  console.error(output(secret).trim());
  process.exit(secret.status || 1);
}

console.log('部署 Worker ...');
const deployed = npx(['deploy'], { stdio: ['ignore', 'pipe', 'pipe'] });
const deployOutput = output(deployed);
process.stdout.write(deployOutput);
if (deployed.status !== 0) process.exit(deployed.status || 1);
const urlMatch = /https:\/\/[A-Za-z0-9.-]+\.workers\.dev/.exec(deployOutput);
console.log('\n部署完成。');
console.log(`文件存储：${storageMode === 'r2' ? 'R2' : 'KV 兜底（开通 R2 后重新运行本脚本可切换）'}`);
if (urlMatch) {
  console.log(`工坊地址：${urlMatch[0]}`);
  console.log('PowerShell 中启用：');
  console.log(`  $env:OK_SPA_WORKSHOP_URL = "${urlMatch[0]}"`);
}
console.log(`管理员令牌保存在：${tokenPath}（请勿提交到 git）`);
console.log('创建管理员账号：node workshop_worker/scripts/create-admin.mjs <用户名> --remote');
