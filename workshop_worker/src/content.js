import {
  ValidationFailed, MAX_PLUGIN_BYTES, MAX_DATA_BYTES, MAX_UNPACKED_BYTES,
  MAX_ARCHIVE_MEMBERS, slugField, parseJsonStrictBytes, versionTuple, compareVersionTuple,
} from './validation.js';
import { parseZip, readZipEntry } from './zip.js';
import { validateAxisData } from './axis.js';

export async function sha256Hex(bytes) {
  const digest = await crypto.subtle.digest('SHA-256', bytes);
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

function pathParts(name) {
  return name.split('/').filter((part) => part !== '' && part !== '.');
}

function validateArchive(entries) {
  if (entries.length > MAX_ARCHIVE_MEMBERS) throw new ValidationFailed('插件包不符合公共插件要求');
  let total = 0;
  const seen = new Set();
  const nonDirs = new Map();
  for (const entry of entries) {
    const rawName = entry.name.replace(/\\/g, '/');
    if (!rawName || rawName.includes('\0') || rawName.startsWith('/')) {
      throw new ValidationFailed('插件包不符合公共插件要求');
    }
    const parts = pathParts(rawName);
    if (parts.some((part) => part.includes(':') || part === '..'
        || part !== part.replace(/[ .]+$/g, ''))) {
      throw new ValidationFailed('插件包不符合公共插件要求');
    }
    const identity = parts.join('/').toLowerCase();
    if (seen.has(identity)) throw new ValidationFailed('插件包不符合公共插件要求');
    seen.add(identity);
    if (((entry.externalAttr >>> 16) & 0xf000) === 0xa000) {
      throw new ValidationFailed('插件包不符合公共插件要求');
    }
    total += Math.max(0, entry.uncompressedSize);
    if (total > MAX_UNPACKED_BYTES) throw new ValidationFailed('插件包不符合公共插件要求');
    if (!entry.dir) nonDirs.set(parts.join('/'), entry);
  }
  return nonDirs;
}

function archiveManifest(nonDirs) {
  let manifestName = null;
  if (nonDirs.has('manifest.json')) {
    manifestName = 'manifest.json';
  } else {
    const candidates = [...nonDirs.keys()].filter((name) => {
      const parts = name.split('/');
      return parts.length === 2 && parts[1] === 'manifest.json';
    });
    if (candidates.length !== 1) {
      throw new ValidationFailed('插件包必须包含唯一 manifest.json');
    }
    manifestName = candidates[0];
  }
  const prefix = manifestName.slice(0, -'manifest.json'.length);
  if (prefix && [...nonDirs.keys()].some((name) => !name.startsWith(prefix))) {
    throw new ValidationFailed('插件包不符合公共插件要求');
  }
  return { manifestName, prefix };
}

function isIdentifier(value) {
  return /^[_\p{ID_Start}][_\p{ID_Continue}]*$/u.test(value);
}

export async function validateContent(kind, schema, slug, version, content) {
  const digest = await sha256Hex(content);
  if (kind === 'plugin') {
    if (content.length > MAX_PLUGIN_BYTES) throw new ValidationFailed('插件包超过 8 MiB 限制');
    const entries = parseZip(content);
    const nonDirs = validateArchive(entries);
    let manifestName;
    let prefix;
    if (nonDirs.has('manifest.json')) {
      manifestName = 'manifest.json';
    } else {
      const candidates = [...nonDirs.keys()].filter((name) => name.split('/').length === 2
        && name.endsWith('/manifest.json'));
      if (candidates.length !== 1) throw new ValidationFailed('插件包必须包含唯一 manifest.json');
      manifestName = candidates[0];
    }
    const manifestEntry = nonDirs.get(manifestName);
    if (!manifestEntry || manifestEntry.uncompressedSize > 64 * 1024) {
      throw new ValidationFailed('插件清单过大');
    }
    const manifestBytes = await readZipEntry(content, manifestEntry, 64 * 1024);
    let manifestDocument;
    try {
      manifestDocument = parseJsonStrictBytes(manifestBytes);
    } catch (error) {
      if (error instanceof ValidationFailed) throw error;
      throw new ValidationFailed('插件包不是有效的 ZIP');
    }
    const fileName = manifestDocument && typeof manifestDocument === 'object'
      && !Array.isArray(manifestDocument) ? manifestDocument.file_name : undefined;
    if (typeof fileName !== 'string') throw new ValidationFailed('插件清单缺少作品 ID');
    let manifestSlug;
    try { manifestSlug = slugField(fileName); } catch (error) {
      if (error instanceof ValidationFailed) throw error;
      throw new ValidationFailed('插件清单缺少作品 ID');
    }
    if (!slug) slug = manifestSlug;
    if (slug !== manifestSlug) throw new ValidationFailed('作品 ID 必须与插件清单 file_name 一致');

    // Full archive rules: manifest at root or inside one top-level folder.
    ({ prefix } = archiveManifest(nonDirs));
    const manifest = manifestDocument;
    if (!manifest || typeof manifest !== 'object' || Array.isArray(manifest)) {
      throw new ValidationFailed('插件包不符合公共插件要求');
    }
    if (manifest.file_name !== slug) throw new ValidationFailed('插件清单与目录不一致');
    if (typeof manifest.version !== 'string') throw new ValidationFailed('插件清单与目录不一致');
    try {
      if (compareVersionTuple(versionTuple(manifest.version), versionTuple(version)) !== 0) {
        throw new ValidationFailed('插件清单与目录不一致');
      }
    } catch (error) {
      if (error instanceof ValidationFailed) throw error;
      throw new ValidationFailed('插件清单与目录不一致');
    }
    const declared = [];
    for (const field of ['tasks', 'custom_tabs']) {
      const value = manifest[field] === undefined || manifest[field] === null ? [] : manifest[field];
      if (!Array.isArray(value)) throw new ValidationFailed('插件包不符合公共插件要求');
      declared.push(...value);
    }
    if (!declared.length) throw new ValidationFailed('插件清单没有任务或页签入口');
    for (const entry of declared) {
      if (!Array.isArray(entry) || entry.length !== 2
          || typeof entry[0] !== 'string' || typeof entry[1] !== 'string') {
        throw new ValidationFailed('插件包不符合公共插件要求');
      }
      const moduleParts = entry[0].split('.');
      if (!moduleParts.every(isIdentifier) || !isIdentifier(entry[1])) {
        throw new ValidationFailed('插件包不符合公共插件要求');
      }
      const relative = entry[0].replace(/\./g, '/');
      if (!nonDirs.has(prefix + relative + '.py') && !nonDirs.has(prefix + relative + '/__init__.py')) {
        throw new ValidationFailed('插件入口与清单不一致');
      }
    }
    return { slug, sha256: digest };
  }

  if (content.length > MAX_DATA_BYTES) throw new ValidationFailed('战斗轴数据超过 256 KiB 限制');
  const document = parseJsonStrictBytes(content);
  const keys = document && typeof document === 'object' && !Array.isArray(document)
    ? Object.keys(document).sort() : [];
  if (!document || typeof document !== 'object' || Array.isArray(document)
      || keys.length !== 3 || keys[0] !== 'data' || keys[1] !== 'kind' || keys[2] !== 'schema'
      || document.kind !== kind || typeof document.schema !== 'number'
      || !Number.isInteger(document.schema) || document.schema !== schema
      || !document.data || typeof document.data !== 'object' || Array.isArray(document.data)) {
    throw new ValidationFailed('数据作品格式与条目不一致');
  }
  try {
    validateAxisData(document.data);
  } catch (error) {
    throw new ValidationFailed(error.message || '战斗轴内容无效');
  }
  if (!slug) slug = 'axis-' + digest.slice(0, 10);
  return { slug: slugField(slug), sha256: digest };
}
