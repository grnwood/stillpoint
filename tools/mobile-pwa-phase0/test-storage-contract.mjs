import test from "node:test";
import assert from "node:assert/strict";
import {newKey, seal, open} from "./storage-contract.mjs";

const scope = {server:"fixture-server", account:"fixture-account", vault:"fixture-vault", kind:"draft", id:"opaque-1"};
const value = {markdown:"Private synthetic draft café", pending:true};
test("encrypted envelope roundtrip and nonextractable local key", async () => {
  const key = await newKey();
  const record = await seal(key, scope, value);
  assert.deepEqual(await open(key, scope, record), value);
  await assert.rejects(crypto.subtle.exportKey("raw", key));
  assert.deepEqual(Object.keys(record).sort(), ["ciphertext","nonce","version"]);
});
test("wrong account, vault, server, record kind or record id rejects", async () => {
  const key = await newKey(), record = await seal(key, scope, value);
  for (const field of Object.keys(scope)) {
    await assert.rejects(open(key, {...scope, [field]:"different"}, record));
  }
});
test("random nonce produces distinct ciphertext for identical record", async () => {
  const key = await newKey();
  const a = await seal(key, scope, value), b = await seal(key, scope, value);
  assert.notDeepEqual(a.nonce, b.nonce);
  assert.notDeepEqual(new Uint8Array(a.ciphertext), new Uint8Array(b.ciphertext));
});
test("tampering, wrong key and unknown format reject", async () => {
  const key = await newKey(), record = await seal(key, scope, value);
  const bytes = new Uint8Array(record.ciphertext.slice(0));
  bytes[0] ^= 1;
  await assert.rejects(open(key, scope, {...record, ciphertext:bytes}));
  await assert.rejects(open(await newKey(), scope, record));
  await assert.rejects(open(key, scope, {...record, version:2}));
});
test("same-origin key possession still permits decryption (threat model)", async () => {
  const key = await newKey(), record = await seal(key, scope, value);
  assert.deepEqual(await open(key, scope, record), value);
});
