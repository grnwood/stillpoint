// Phase 0 only. No production UI, client persistence or network writes.
import { argon2id } from './node_modules/@noble/hashes/argon2.js';
import { blake2b } from './node_modules/@noble/hashes/blake2.js';
import { sha256 } from './node_modules/@noble/hashes/sha2.js';
import { xchacha20poly1305 } from './node_modules/@noble/ciphers/chacha.js';
const utf8 = new TextEncoder();
const magic = utf8.encode('SPHB1');
const personal = new Uint8Array(16);
personal.set(utf8.encode('sphb-nonce-v1')); // Python pads to BLAKE2b's 16-byte parameter field.
const hex = bytes => Array.from(bytes, x => x.toString(16).padStart(2, '0')).join('');
const bytes = str => Uint8Array.from(str.match(/../g) ?? [], x => parseInt(x, 16));
function check(condition, message) { if (!condition) throw new Error(message); }
function concat(...chunks) {
  const out = new Uint8Array(chunks.reduce((n, c) => n + c.length, 0));
  let offset = 0;
  for (const c of chunks) { out.set(c, offset); offset += c.length; }
  return out;
}
function derive(passphrase, vaultId) {
  check(passphrase.length > 0, 'empty passphrase');
  const salt = sha256(utf8.encode('stillpoint-homebase:' + vaultId)).subarray(0, 16);
  return argon2id(utf8.encode(passphrase), salt, { t: 3, m: 65536, p: 1, dkLen: 32 });
}
function encrypt(key, plaintext) {
  const nonce = blake2b(plaintext, { dkLen: 24, key, personalization: personal });
  return concat(magic, nonce, xchacha20poly1305(key, nonce).encrypt(plaintext));
}
function decrypt(key, envelope, expectedHash) {
  check(envelope.length >= 45 && hex(envelope.subarray(0, 5)) === hex(magic), 'invalid envelope');
  check(hex(sha256(envelope)) === expectedHash, 'object hash mismatch');
  return xchacha20poly1305(key, envelope.subarray(5, 29)).decrypt(envelope.subarray(29));
}
function rejects(fn, message) {
  let failed = false;
  try { fn(); } catch { failed = true; }
  check(failed, message);
}
export function verifyVectors(vectors) {
  const derived = new Map(), result = [];
  for (const v of vectors) {
    const scope = JSON.stringify([v.vault_id, v.passphrase]);
    if (!derived.has(scope)) {
      const started = performance.now();
      const key = derive(v.passphrase, v.vault_id);
      derived.set(scope, { key, ms: performance.now() - started });
    }
    const { key, ms } = derived.get(scope);
    const plain = bytes(v.plaintext);
    check(hex(key) === v.key, v.name + ': KDF mismatch');
    check(hex(decrypt(key, bytes(v.envelope), v.object_id)) === v.plaintext, v.name + ': Python decrypt mismatch');
    const envelope = encrypt(key, plain), id = hex(sha256(envelope));
    check(hex(envelope) === v.envelope, v.name + ': envelope mismatch');
    check(id === v.object_id, v.name + ': object ID mismatch');
    check(hex(encrypt(key, plain)) === hex(envelope), v.name + ': nondeterminism');
    const wrongKey = key.slice(); wrongKey[0] ^= 1;
    rejects(() => decrypt(wrongKey, envelope, id), 'accepted wrong key');
    const changed = envelope.slice(); changed[changed.length - 1] ^= 1;
    rejects(() => decrypt(key, changed, id), 'accepted changed object hash');
    rejects(() => decrypt(key, changed, hex(sha256(changed))), 'accepted changed AEAD payload');
    rejects(() => decrypt(key, envelope.subarray(0, 20), id), 'accepted truncated envelope');
    const wrongMagic = envelope.slice(); wrongMagic[0] ^= 1;
    rejects(() => decrypt(key, wrongMagic, hex(sha256(wrongMagic))), 'accepted wrong envelope magic');
    result.push({ name: v.name, envelope: hex(envelope), object_id: id, kdf_ms: Math.round(ms) });
  }
  check(new Set(vectors.map(v => v.key)).size === derived.size, 'unexpected cross-vault key collision');
  return result;
}
