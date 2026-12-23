// Signature tests against the shared contract scout/contracts/egress-relay.json.

import assert from "node:assert/strict";
import { test } from "node:test";

import { contract, KEY } from "./helpers.js";
import { decodeKey, importKey, safeEqual, sha256Hex, signature, SIGN_PREFIX, verify } from "../lib/signing.js";

function bodyOf(vector) {
  return Uint8Array.from(Buffer.from(vector.body_base64, "base64"));
}

test("the prefix matches the contract", () => {
  assert.equal(SIGN_PREFIX, contract.signature.prefix);
});

test("each contract vector gives the contract signature", async () => {
  for (const vector of contract.vectors) {
    const body = bodyOf(vector);
    assert.equal(await sha256Hex(body), vector.body_sha256_hex, vector.name);
    assert.equal(await signature(KEY, vector.method, vector.target, vector.time, body), vector.signature, vector.name);
  }
});

test("verify accepts each contract vector and refuses a change", async () => {
  const key = await importKey(KEY);
  for (const vector of contract.vectors) {
    const body = bodyOf(vector);
    assert.equal(await verify(key, vector.method, vector.target, vector.time, body, vector.signature), true);
    assert.equal(await verify(key, vector.method, vector.target + "x", vector.time, body, vector.signature), false);
    assert.equal(await verify(key, vector.method, vector.target, vector.time + 1, body, vector.signature), false);
    assert.equal(await verify(key, "DELETE", vector.target, vector.time, body, vector.signature), false);
    const other = Uint8Array.from([...body, 1]);
    assert.equal(await verify(key, vector.method, vector.target, vector.time, other, vector.signature), false);
  }
});

test("verify refuses a signature with a bad form", async () => {
  const key = await importKey(KEY);
  const vector = contract.vectors[0];
  for (const bad of ["", "x", vector.signature + "=", vector.signature.slice(1), null, undefined, 42]) {
    assert.equal(await verify(key, vector.method, vector.target, vector.time, new Uint8Array(0), bad), false);
  }
});

test("a short or bad key is refused", async () => {
  assert.equal(decodeKey(Buffer.alloc(31).toString("base64")), null);
  assert.equal(decodeKey("not base64 !!"), null);
  assert.equal(decodeKey(""), null);
  assert.equal(decodeKey(undefined), null);
  assert.equal(await importKey(""), null);
  assert.equal(await importKey(undefined), null);
  assert.equal(decodeKey(KEY).length, 32);
});

test("safeEqual compares the full text", () => {
  assert.equal(safeEqual("abc", "abc"), true);
  assert.equal(safeEqual("abc", "abd"), false);
  assert.equal(safeEqual("abc", "abcd"), false);
  assert.equal(safeEqual("abc", null), false);
});
