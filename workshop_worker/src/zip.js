import { ValidationFailed, MAX_PLUGIN_BYTES, MAX_UNPACKED_BYTES, MAX_ARCHIVE_MEMBERS } from './validation.js';

const SIG_EOCD = 0x06054b50;
const SIG_CENTRAL = 0x02014b50;
const SIG_LOCAL = 0x04034b50;

function u16(view, offset) { return view.getUint16(offset, true); }
function u32(view, offset) { return view.getUint32(offset, true); }

function decodeName(bytes, utf8) {
  try {
    return new TextDecoder(utf8 ? 'utf-8' : 'latin1', { fatal: utf8 }).decode(bytes);
  } catch {
    throw new ValidationFailed('插件包不是有效的 ZIP');
  }
}

export function parseZip(bytes) {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const minEocd = Math.max(0, bytes.length - 65557);
  let eocd = -1;
  for (let i = bytes.length - 22; i >= minEocd; i -= 1) {
    if (i >= 0 && u32(view, i) === SIG_EOCD) {
      const commentLength = u16(view, i + 20);
      if (i + 22 + commentLength === bytes.length) { eocd = i; break; }
    }
  }
  if (eocd < 0) throw new ValidationFailed('插件包不是有效的 ZIP');
  const disk = u16(view, eocd + 4);
  const centralDisk = u16(view, eocd + 6);
  const diskEntries = u16(view, eocd + 8);
  const totalEntries = u16(view, eocd + 10);
  const centralSize = u32(view, eocd + 12);
  const centralOffset = u32(view, eocd + 16);
  if (disk !== 0 || centralDisk !== 0 || diskEntries !== totalEntries
      || totalEntries === 0xffff || centralOffset === 0xffffffff || centralSize === 0xffffffff
      || centralOffset + centralSize > eocd) {
    throw new ValidationFailed('插件包不是有效的 ZIP');
  }
  if (totalEntries > MAX_ARCHIVE_MEMBERS) throw new ValidationFailed('插件包不符合公共插件要求');
  const entries = [];
  let pos = centralOffset;
  for (let index = 0; index < totalEntries; index += 1) {
    if (pos + 46 > centralOffset + centralSize || u32(view, pos) !== SIG_CENTRAL) {
      throw new ValidationFailed('插件包不是有效的 ZIP');
    }
    const madeBy = u16(view, pos + 4);
    const flags = u16(view, pos + 8);
    const method = u16(view, pos + 10);
    const compressedSize = u32(view, pos + 20);
    const uncompressedSize = u32(view, pos + 24);
    const nameLength = u16(view, pos + 28);
    const extraLength = u16(view, pos + 30);
    const commentLength = u16(view, pos + 32);
    const startDisk = u16(view, pos + 34);
    const externalAttr = u32(view, pos + 38);
    const localOffset = u32(view, pos + 42);
    const end = pos + 46 + nameLength + extraLength + commentLength;
    if (end > centralOffset + centralSize || compressedSize === 0xffffffff
        || uncompressedSize === 0xffffffff || localOffset === 0xffffffff) {
      throw new ValidationFailed('插件包不是有效的 ZIP');
    }
    if (startDisk !== 0) throw new ValidationFailed('插件包不是有效的 ZIP');
    const rawName = decodeName(bytes.subarray(pos + 46, pos + 46 + nameLength), Boolean(flags & 0x800));
    entries.push({
      name: rawName,
      dir: rawName.endsWith('/'),
      flags,
      method,
      compressedSize,
      uncompressedSize,
      externalAttr,
      madeBy,
      localOffset,
    });
    pos = end;
  }
  if (pos !== centralOffset + centralSize) throw new ValidationFailed('插件包不是有效的 ZIP');
  return entries;
}

async function readLimited(stream, limit) {
  const reader = stream.getReader();
  const chunks = [];
  let total = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > limit) {
      await reader.cancel();
      throw new ValidationFailed('插件包不符合公共插件要求');
    }
    chunks.push(value);
  }
  const out = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) { out.set(chunk, offset); offset += chunk.byteLength; }
  return out;
}

export async function readZipEntry(bytes, entry, limit = MAX_UNPACKED_BYTES) {
  if (entry.flags & 1) throw new ValidationFailed('插件包不是有效的 ZIP');
  if (entry.uncompressedSize > limit) throw new ValidationFailed('插件包不符合公共插件要求');
  if (entry.method !== 0 && entry.method !== 8) throw new ValidationFailed('插件包不符合公共插件要求');
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  if (entry.localOffset + 30 > bytes.length || u32(view, entry.localOffset) !== SIG_LOCAL) {
    throw new ValidationFailed('插件包不是有效的 ZIP');
  }
  const nameLength = u16(view, entry.localOffset + 26);
  const extraLength = u16(view, entry.localOffset + 28);
  const dataStart = entry.localOffset + 30 + nameLength + extraLength;
  const dataEnd = dataStart + entry.compressedSize;
  if (dataEnd > bytes.length) throw new ValidationFailed('插件包不是有效的 ZIP');
  const compressed = bytes.subarray(dataStart, dataEnd);
  let result;
  if (entry.method === 0) {
    result = compressed;
  } else {
    try {
      const stream = new Blob([compressed]).stream().pipeThrough(new DecompressionStream('deflate-raw'));
      result = await readLimited(stream, limit);
    } catch (error) {
      if (error instanceof ValidationFailed) throw error;
      throw new ValidationFailed('插件包不是有效的 ZIP');
    }
  }
  if (result.byteLength > limit) throw new ValidationFailed('插件包不符合公共插件要求');
  return result;
}
