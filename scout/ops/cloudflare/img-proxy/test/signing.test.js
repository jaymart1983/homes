// Contract tests: the Worker and scout/scout/api/photos.py make the same signatures.

import assert from "node:assert/strict";
import { test } from "node:test";

import { alertSignature, decodeKey, importKey, safeEqual, urlSignature, verifyUrl } from "../lib/signing.js";
import { groupKey, isPhotoPath, sourceUrl } from "../lib/route.js";
import { KEY, contract } from "./helpers.js";

test("URL signatures agree with the contract vectors", async () => {
  const key = await importKey(KEY);
  for (const v of contract.vectors) {
    assert.equal(await urlSignature(key, v.purpose, v.size, v.path, v.expiry), v.signature);
    assert.equal(await verifyUrl(key, v.purpose, v.size, v.path, String(v.expiry), v.signature), true);
  }
});

test("a signature for one purpose does not verify for another purpose", async () => {
  const key = await importKey(KEY);
  const v = contract.vectors[1];
  assert.equal(await verifyUrl(key, "keep", v.size, v.path, String(v.expiry), v.signature), false);
  assert.equal(await verifyUrl(key, v.purpose, "m", v.path, String(v.expiry), v.signature), false);
  assert.equal(await verifyUrl(key, v.purpose, v.size, v.path, String(v.expiry + 1), v.signature), false);
});

test("alert signatures agree with the contract vectors", async () => {
  const key = await importKey(KEY);
  for (const v of contract.alert_vectors) {
    assert.equal(await alertSignature(key, String(v.timestamp), v.body), v.signature);
  }
});

test("a short or missing key is refused", async () => {
  assert.equal(await importKey(undefined), null);
  assert.equal(await importKey(""), null);
  assert.equal(await importKey(btoa("short key")), null);
  assert.equal(decodeKey("not base64 !"), null);
  assert.equal(decodeKey(KEY).length, 32);
});

test("safeEqual compares the full text", () => {
  assert.equal(safeEqual("abc", "abc"), true);
  assert.equal(safeEqual("abc", "abd"), false);
  assert.equal(safeEqual("abc", "abcd"), false);
  assert.equal(safeEqual("abc", undefined), false);
});

test("path rules agree with the contract", () => {
  for (const p of contract.valid_paths) {
    assert.equal(isPhotoPath(p), true, p);
    assert.equal(new URL(sourceUrl(p)).hostname, "ssl.cdn-redfin.com");
  }
  for (const p of contract.invalid_paths) {
    assert.equal(isPhotoPath(p), false, p);
    assert.equal(sourceUrl(p), null, p);
  }
  assert.equal(isPhotoPath(`/photo/${"a".repeat(400)}.jpg`), false);
});

test("group keys put the photos of one listing in one group", () => {
  for (const g of contract.group_keys) assert.equal(groupKey(g.path), g.group, g.path);
});
