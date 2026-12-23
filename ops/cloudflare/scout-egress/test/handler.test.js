// Handler tests with a mocked fetch. No test sends a request to the network.

import assert from "node:assert/strict";
import { test } from "node:test";

import { createHandler } from "../lib/handler.js";
import { contract, ENV, logLines, mockUpstream, RELAY, signedRequest, T0 } from "./helpers.js";

function handlerWith(upstream, now = () => T0) {
  return createHandler({ fetch: upstream.fetch, now });
}

async function expectRefusal(response, status, reason, upstream) {
  assert.equal(response.status, status);
  assert.equal(response.headers.get("x-scout-relay"), "refused");
  assert.equal(response.headers.get("x-scout-relay-reason"), reason);
  assert.deepEqual(await response.json(), { error: reason });
  assert.ok(contract.reasons.includes(reason), reason);
  if (upstream) assert.equal(upstream.calls.length, 0);
}

test("a signed GET goes to the target and the answer streams back", async () => {
  const upstream = mockUpstream(
    () => new Response('{"rows":2}', { status: 200, headers: { "content-type": "application/json", "set-cookie": "a=b" } }),
  );
  const request = await signedRequest("https://api.neutral.invalid/v1/rows?page=1", {
    headers: { accept: "application/json", "x-api-key": "fake-key-js-0002", "cf-connecting-ip": "198.51.100.7" },
  });
  const response = await handlerWith(upstream)(request, ENV);
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("x-scout-relay"), "ok");
  assert.equal(response.headers.get("set-cookie"), null);
  assert.deepEqual(await response.json(), { rows: 2 });
  assert.equal(upstream.calls.length, 1);
  const call = upstream.calls[0];
  assert.equal(call.url, "https://api.neutral.invalid/v1/rows?page=1");
  assert.equal(call.init.method, "GET");
  assert.equal(call.init.redirect, "manual");
  assert.equal(call.body, null);
  assert.equal(call.headers.get("x-api-key"), "fake-key-js-0002");
  assert.equal(call.headers.get("accept"), "application/json");
  assert.equal(call.headers.get("cf-connecting-ip"), null);
  assert.equal(call.headers.get("x-scout-relay-target"), null);
  assert.equal(call.headers.get("x-scout-relay-signature"), null);
});

test("a signed POST forwards the exact body", async () => {
  const upstream = mockUpstream(() => new Response("created", { status: 201 }));
  const body = new TextEncoder().encode('{"model":"x","max_tokens":5}');
  const request = await signedRequest("https://api.neutral.invalid/v1/messages", {
    method: "POST",
    body,
    headers: { "content-type": "application/json" },
  });
  const response = await handlerWith(upstream)(request, ENV);
  assert.equal(response.status, 201);
  assert.equal(response.headers.get("x-scout-relay"), "ok");
  assert.deepEqual(upstream.calls[0].body, body);
  assert.equal(upstream.calls[0].headers.get("content-type"), "application/json");
});

test("each contract vector passes the handler", async () => {
  for (const vector of contract.vectors) {
    const upstream = mockUpstream(() => new Response(null, { status: 204 }));
    const body = Uint8Array.from(Buffer.from(vector.body_base64, "base64"));
    const request = await signedRequest(vector.target, {
      method: vector.method,
      body,
      time: vector.time,
      signature: vector.signature,
    });
    const env = { ...ENV, ALLOWED_HOSTS: "api.neutral.invalid,data.neutral.invalid,r2.neutral.invalid" };
    const response = await handlerWith(upstream, () => vector.time * 1000)(request, env);
    assert.equal(response.headers.get("x-scout-relay"), "ok", vector.name);
    assert.equal(upstream.calls.length, 1, vector.name);
  }
});

test("upstream 403, 429 and redirects pass through unchanged", async () => {
  for (const [status, headers] of [
    [403, {}],
    [429, { "retry-after": "60" }],
    [302, { location: "https://other.neutral.invalid/" }],
  ]) {
    const upstream = mockUpstream(() => new Response(null, { status, headers }));
    const request = await signedRequest("https://api.neutral.invalid/x");
    const response = await handlerWith(upstream)(request, ENV);
    assert.equal(response.status, status);
    assert.equal(response.headers.get("x-scout-relay"), "ok");
    for (const [name, value] of Object.entries(headers)) assert.equal(response.headers.get(name), value);
    // The relay follows no redirect.
    assert.equal(upstream.calls.length, 1);
  }
});

test("a portal target is refused before any fetch, also with a valid signature", async () => {
  const env = { ...ENV, ALLOWED_HOSTS: ENV.ALLOWED_HOSTS + ",www.redfin.com,photos.zillowstatic.com" };
  for (const target of [
    "https://www.redfin.com/",
    "https://redfin.com/x",
    "https://photos.zillowstatic.com/a.jpg",
    "https://ap.rdcpix.com/a.jpg",
    "https://www.trulia.com/",
    "https://www.homes.com/",
    "https://www.realtor.com/",
    "https://ssl.cdn-redfin.com/photo/1.jpg",
  ]) {
    const upstream = mockUpstream();
    const response = await handlerWith(upstream)(await signedRequest(target), env);
    await expectRefusal(response, 403, "denied_host", upstream);
  }
});

test("a host outside the allowlist is refused before any fetch", async () => {
  const upstream = mockUpstream();
  const response = await handlerWith(upstream)(await signedRequest("https://other.neutral.invalid/"), ENV);
  await expectRefusal(response, 403, "not_allowed", upstream);
});

test("a bad target form is refused before any fetch", async () => {
  for (const target of ["http://api.neutral.invalid/", "https://192.0.2.1/", "https://api.neutral.invalid:8443/"]) {
    const upstream = mockUpstream();
    const response = await handlerWith(upstream)(await signedRequest(target), ENV);
    await expectRefusal(response, 400, "bad_target", upstream);
  }
});

test("a missing, wrong or stale signature is refused before the target check", async () => {
  const now = Math.floor(T0 / 1000);
  const cases = [
    [{ signature: null }, "no_signature"],
    [{ signature: "A".repeat(43) }, "bad_signature"],
    [{ key: Buffer.alloc(32, 7).toString("base64") }, "bad_signature"],
    [{ signedTarget: "https://data.neutral.invalid/" }, "bad_signature"],
    [{ time: now - 61 }, "stale_time"],
    [{ time: now + 61 }, "stale_time"],
    [{ time: "12x" }, "stale_time"],
  ];
  for (const [options, reason] of cases) {
    const upstream = mockUpstream();
    // The target is a portal host. A bad caller must learn nothing about the target rules.
    const target = reason === "stale_time" || reason === "no_signature" ? "https://www.redfin.com/" : "https://api.neutral.invalid/";
    const response = await handlerWith(upstream)(await signedRequest(target, options), ENV);
    await expectRefusal(response, 401, reason, upstream);
  }
  const upstream = mockUpstream();
  const noTarget = await signedRequest(null, { signature: "A".repeat(43) });
  await expectRefusal(await handlerWith(upstream)(noTarget, ENV), 401, "no_signature", upstream);
});

test("a time inside 60 seconds passes", async () => {
  for (const delta of [-60, 60]) {
    const upstream = mockUpstream();
    const request = await signedRequest("https://api.neutral.invalid/", { time: Math.floor(T0 / 1000) + delta });
    const response = await handlerWith(upstream)(request, ENV);
    assert.equal(response.headers.get("x-scout-relay"), "ok");
  }
});

test("a body that changed after the signature is refused", async () => {
  const upstream = mockUpstream();
  const signed = await signedRequest("https://api.neutral.invalid/x", {
    method: "POST",
    body: new TextEncoder().encode("one"),
  });
  const changed = new Request(signed.url, { method: "POST", headers: signed.headers, body: "two" });
  await expectRefusal(await handlerWith(upstream)(changed, ENV), 401, "bad_signature", upstream);
});

test("a body over the limit is refused", async () => {
  const upstream = mockUpstream();
  const big = new Uint8Array(contract.max_body_bytes + 1);
  const request = await signedRequest("https://api.neutral.invalid/x", { method: "POST", body: big });
  await expectRefusal(await handlerWith(upstream)(request, ENV), 413, "too_large", upstream);
});

test("a GET with a body is refused", async () => {
  const upstream = mockUpstream();
  const signed = await signedRequest("https://api.neutral.invalid/x", { method: "POST", body: new Uint8Array([1]) });
  // A Request object cannot carry a GET body. A content-length header on a GET is refused.
  const headers = new Headers(signed.headers);
  headers.set("content-length", "1");
  const request = new Request(signed.url, { method: "GET", headers });
  await expectRefusal(await handlerWith(upstream)(request, ENV), 400, "bad_method", upstream);
});

test("other paths and methods are refused", async () => {
  const upstream = mockUpstream();
  const handler = handlerWith(upstream);
  await expectRefusal(await handler(new Request(`${RELAY}/`), ENV), 404, "not_found", upstream);
  await expectRefusal(await handler(new Request(`${RELAY}/v1/fetch/x`), ENV), 404, "not_found", upstream);
  await expectRefusal(await handler(new Request(`${RELAY}/v1/fetch`, { method: "OPTIONS" }), ENV), 405, "bad_method", upstream);
});

test("a missing key or an empty allowlist refuses each request", async () => {
  const request = async () => signedRequest("https://api.neutral.invalid/");
  let upstream = mockUpstream();
  await expectRefusal(await handlerWith(upstream)(await request(), { ...ENV, RELAY_KEY: "" }), 503, "no_key", upstream);
  upstream = mockUpstream();
  await expectRefusal(await handlerWith(upstream)(await request(), { ...ENV, RELAY_KEY: "c2hvcnQ=" }), 503, "no_key", upstream);
  upstream = mockUpstream();
  await expectRefusal(await handlerWith(upstream)(await request(), { ...ENV, ALLOWED_HOSTS: "" }), 503, "no_allowlist", upstream);
});

test("an upstream network failure gives state error and reason upstream_failed", async () => {
  const upstream = mockUpstream(() => {
    throw new TypeError("connection refused to https://api.neutral.invalid/secret?key=fake-key-js-0003");
  });
  const response = await handlerWith(upstream)(await signedRequest("https://api.neutral.invalid/secret?key=fake-key-js-0003"), ENV);
  assert.equal(response.status, 502);
  assert.equal(response.headers.get("x-scout-relay"), "error");
  assert.equal(response.headers.get("x-scout-relay-reason"), "upstream_failed");
  const text = await response.text();
  assert.ok(!text.includes("fake-key-js-0003"));
});

test("log lines hold the host, never a path, a query or a key", async () => {
  logLines.length = 0;
  const upstream = mockUpstream();
  await handlerWith(upstream)(
    await signedRequest("https://api.neutral.invalid/secret-path?key=fake-key-js-0004", {
      headers: { "x-api-key": "fake-key-js-0005" },
    }),
    ENV,
  );
  await handlerWith(upstream)(await signedRequest("https://other.neutral.invalid/secret-path?key=fake-key-js-0004"), ENV);
  assert.ok(logLines.length >= 2);
  const text = logLines.join("\n");
  assert.ok(text.includes("api.neutral.invalid"));
  for (const secret of ["secret-path", "fake-key-js-0004", "fake-key-js-0005", ENV.RELAY_KEY]) {
    assert.ok(!text.includes(secret), secret);
  }
  for (const line of logLines) JSON.parse(line);
});
