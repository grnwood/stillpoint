// Synthetic app-record encryption proof; separate from SPHB1 wire encryption.
// No browser key lifecycle, key persistence, IDB, OPFS, or device protection.
const utf8 = new TextEncoder();
const decoder = new TextDecoder("utf-8", {fatal: true});
const DOMAIN = "stillpoint:mobile:local-record:v1";

// JSON array avoids ambiguous separators. Scope components are caller-supplied
// canonical identifiers, not plaintext names or paths persisted in an index.
function aad(scope) {
  const parts = [scope.server, scope.account, scope.vault, scope.kind, scope.id];
  if (parts.some(p => typeof p !== "string" || !p.length)) throw new Error("incomplete scope");
  return utf8.encode(JSON.stringify([DOMAIN, ...parts]));
}

export async function newKey() {
  return crypto.subtle.generateKey({name:"AES-GCM", length:256}, false, ["encrypt", "decrypt"]);
}

export async function seal(key, scope, value) {
  const nonce = crypto.getRandomValues(new Uint8Array(12));
  const ciphertext = await crypto.subtle.encrypt({name:"AES-GCM", iv:nonce, additionalData:aad(scope)},
    key, utf8.encode(JSON.stringify(value)));
  return {version:1, nonce, ciphertext};
}

export async function open(key, scope, record) {
  if (record.version !== 1 || record.nonce.length !== 12) throw new Error("invalid envelope");
  const plaintext = await crypto.subtle.decrypt({name:"AES-GCM", iv:record.nonce, additionalData:aad(scope)},
    key, record.ciphertext);
  return JSON.parse(decoder.decode(plaintext));
}
