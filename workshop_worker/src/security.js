// Workers Web Crypto rejects PBKDF2 iteration counts above 100,000.
export const PBKDF2_ITERATIONS = 100_000;
export const TOKEN_BYTES = 32;

const encoder = new TextEncoder();

export function bytesToHex(bytes) {
  return [...bytes].map((b) => b.toString(16).padStart(2, '0')).join('');
}

export function hexToBytes(hex) {
  if (typeof hex !== 'string' || hex.length % 2 !== 0 || !/^[0-9a-f]*$/i.test(hex)) {
    throw new Error('invalid hex');
  }
  const out = new Uint8Array(hex.length / 2);
  for (let i = 0; i < out.length; i += 1) out[i] = parseInt(hex.slice(i * 2, i * 2 + 2), 16);
  return out;
}

export async function hashPassword(password, salt = null, iterations = PBKDF2_ITERATIONS) {
  const saltBytes = salt ? (salt instanceof Uint8Array ? salt : hexToBytes(salt)) : crypto.getRandomValues(new Uint8Array(16));
  const key = await crypto.subtle.importKey('raw', encoder.encode(password), 'PBKDF2', false, ['deriveBits']);
  const bits = await crypto.subtle.deriveBits(
    { name: 'PBKDF2', hash: 'SHA-256', salt: saltBytes, iterations }, key, 256,
  );
  return { digest: bytesToHex(new Uint8Array(bits)), salt: bytesToHex(saltBytes) };
}

export async function verifyPassword(password, digestHex, saltHex, iterations = PBKDF2_ITERATIONS) {
  if (typeof password !== 'string') return false;
  try {
    const salt = hexToBytes(saltHex);
    const expected = hexToBytes(digestHex);
    if (expected.length !== 32) return false;
    const key = await crypto.subtle.importKey('raw', encoder.encode(password), 'PBKDF2', false, ['deriveBits']);
    const bits = new Uint8Array(await crypto.subtle.deriveBits(
      { name: 'PBKDF2', hash: 'SHA-256', salt, iterations }, key, 256,
    ));
    let diff = 0;
    for (let i = 0; i < 32; i += 1) diff |= bits[i] ^ expected[i];
    return diff === 0;
  } catch {
    return false;
  }
}

export function newToken() {
  return bytesToHex(crypto.getRandomValues(new Uint8Array(TOKEN_BYTES)));
}

export async function tokenHash(token) {
  if (typeof token !== 'string') throw new Error('token must be text');
  const digest = await crypto.subtle.digest('SHA-256', encoder.encode(token));
  return bytesToHex(new Uint8Array(digest));
}

export function validTokenShape(token) {
  return typeof token === 'string' && token.length === TOKEN_BYTES * 2 && /^[0-9a-f]+$/.test(token);
}

export function constantTimeEqual(a, b) {
  const left = encoder.encode(String(a));
  const right = encoder.encode(String(b));
  if (left.length !== right.length) return false;
  let diff = 0;
  for (let i = 0; i < left.length; i += 1) diff |= left[i] ^ right[i];
  return diff === 0;
}

export class RateLimiter {
  constructor({ clock = () => Date.now() / 1000 } = {}) {
    this.clock = clock;
    this.events = new Map();
  }

  allow(bucket, identity, { limit, window }) {
    const now = Number(this.clock());
    const key = `${bucket}\0${identity}`;
    const events = this.events.get(key) || [];
    const cutoff = now - window;
    while (events.length && events[0] <= cutoff) events.shift();
    if (events.length >= Math.max(1, Math.trunc(limit))) {
      const retry = Math.max(1, Math.trunc(window - (now - events[0])));
      this.events.set(key, events);
      return { allowed: false, retry };
    }
    events.push(now);
    this.events.set(key, events);
    if (this.events.size > 4096) {
      for (const [name, items] of this.events) {
        if (!items.length) this.events.delete(name);
      }
    }
    return { allowed: true, retry: 0 };
  }
}
