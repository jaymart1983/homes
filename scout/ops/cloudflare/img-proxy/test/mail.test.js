// Mail image route tests (PLAN.md row M6). A mock origin answers each fetch. No test uses the network.

import assert from "node:assert/strict";
import { beforeEach, describe, test } from "node:test";

import { createHandler } from "../lib/handler.js";
import { MAIL_MAX_EXPIRY_SECONDS, MAIL_MAX_IMAGE_BYTES, decodeTarget, mailTarget } from "../lib/mail.js";
import { importKey, urlSignature } from "../lib/signing.js";
import { ENV, KEY, clock, context, contract, fakeCache, fakeR2, memoryBreaker, mockOrigin } from "./helpers.js";

let clk;
let breaker;
let bucket;

function make(reply) {
  const origin = mockOrigin(reply);
  const handler = createHandler({ fetch: origin, cache: fakeCache(clk), breaker: () => breaker.client, now: clk.now });
  return { origin, handler };
}

function b64(text) {
  return Buffer.from(text, "utf8").toString("base64url");
}

async function mailUrl(target, expiry, purpose = "mail") {
  const path = `/m/${b64(target)}`;
  const sig = await urlSignature(await importKey(KEY), purpose, "-", path, expiry);
  return `https://img.scoutguide.net${path}?e=${expiry}&s=${sig}`;
}

async function call(handler, url, init = {}) {
  const ctx = context();
  const response = await handler(new Request(url, init), { ...ENV, PHOTOS: bucket }, ctx);
  await ctx.settle();
  return response;
}

function image(type = "image/png", bytes = 500, extra = {}) {
  return new Response(new Uint8Array(bytes).fill(1), {
    status: 200,
    headers: { "Content-Type": type, "Content-Length": String(bytes), "Set-Cookie": "track=1", ...extra },
  });
}

const exp = (seconds = 3600) => Math.floor(clk.now() / 1000) + seconds;
const TARGET = "https://news.example.org/img/cafe.jpg?x=1";

beforeEach(() => {
  clk = clock();
  breaker = memoryBreaker(clk);
  bucket = fakeR2();
});

describe("mail image route", () => {
  test("the contract vector has the same signature", async () => {
    const v = contract.mail.vector;
    assert.equal(v.path, `/m/${b64(v.target)}`);
    assert.equal(await urlSignature(await importKey(KEY), v.purpose, v.size, v.path, v.expiry), v.signature);
  });

  test("a signed URL returns the image with no header of the image host", async () => {
    const { origin, handler } = make(() => image("image/png", 700, { "X-Tracker": "1" }));
    const r = await call(handler, await mailUrl(TARGET, exp()), {
      headers: { Cookie: "__Host-scout_session=secret", Referer: "https://app.scoutguide.net/mail/t1", "User-Agent": "phone" },
    });
    assert.equal(r.status, 200);
    assert.equal(r.headers.get("content-type"), "image/png");
    assert.equal(r.headers.get("set-cookie"), null);
    assert.equal(r.headers.get("x-tracker"), null);
    assert.equal(r.headers.get("x-content-type-options"), "nosniff");
    assert.equal(r.headers.get("cross-origin-resource-policy"), "cross-origin");
    assert.match(r.headers.get("cache-control"), /^private, max-age=\d+$/);
    assert.equal((await r.arrayBuffer()).byteLength, 700);
    assert.equal(origin.calls.length, 1);
    assert.equal(origin.calls[0].url, TARGET);
    const init = origin.calls[0].init;
    assert.deepEqual([...new Headers(init.headers).keys()], ["accept"]);
    assert.equal(init.redirect, "manual");
    assert.equal(init.referrer, undefined);
    // The mail route does not use R2 and the breaker.
    assert.equal(bucket.ops.length, 0);
    assert.equal(breaker.reports.length, 0);
  });

  test("an unsigned URL, a wrong signature and a wrong purpose get 403 and no fetch", async () => {
    const { origin, handler } = make(() => image());
    const good = await mailUrl(TARGET, exp());
    const urls = [
      `https://img.scoutguide.net/m/${b64(TARGET)}`,
      `https://img.scoutguide.net/m/${b64(TARGET)}?e=${exp()}`,
      good.replace(/s=.{4}/, "s=AAAA"),
      good.replace(b64(TARGET), b64("https://other.example.org/a.png")),
      await mailUrl(TARGET, exp(), "view"),
      await mailUrl(TARGET, exp(), "keep"),
      await mailUrl(TARGET, exp(-10)),
      await mailUrl(TARGET, exp(MAIL_MAX_EXPIRY_SECONDS + 60)),
      good.replace("/m/", "/r/"),
    ];
    for (const url of urls) assert.equal((await call(handler, url)).status, 403, url);
    assert.equal(origin.calls.length, 0);
  });

  test("a photo signature does not open the mail route, and a mail signature does not open a photo", async () => {
    const { origin, handler } = make(() => image());
    const path = "/photo/48/bigphoto/123/12345678_0_1.jpg";
    const sig = await urlSignature(await importKey(KEY), "mail", "l", path, exp());
    assert.equal((await call(handler, `https://img.scoutguide.net/r/l${path}?e=${exp()}&s=${sig}`)).status, 403);
    assert.equal(origin.calls.length, 0);
  });

  test("each address of the contract follows the address rules", () => {
    for (const t of contract.mail.valid_targets) assert.notEqual(mailTarget(t), null, t);
    for (const t of contract.mail.invalid_targets) assert.equal(mailTarget(t), null, t);
    assert.equal(decodeTarget("!!!!!!!!"), null);
    assert.equal(decodeTarget(Buffer.from([0xff, 0xfe, 0xfd, 0xfc, 0xfb, 0xfa]).toString("base64url")), null);
  });

  test("a signed URL with a refused address gets 403 and no fetch", async () => {
    const { origin, handler } = make(() => image());
    for (const t of contract.mail.invalid_targets.filter((x) => x.length > 0)) {
      assert.equal((await call(handler, await mailUrl(t, exp()))).status, 403, t);
    }
    assert.equal(origin.calls.length, 0);
  });

  test("SVG, HTML and a large file are refused", async () => {
    for (const reply of [
      () => image("image/svg+xml"),
      () => image("text/html"),
      () => image("image/png; charset=x", 10, { "Content-Length": String(MAIL_MAX_IMAGE_BYTES + 1) }),
      () => new Response(new Uint8Array(MAIL_MAX_IMAGE_BYTES + 5), { status: 200, headers: { "Content-Type": "image/png" } }),
    ]) {
      const { handler } = make(reply);
      const r = await call(handler, await mailUrl(TARGET, exp()));
      assert.equal(r.status, 415);
      assert.equal(r.headers.get("content-type"), "text/plain; charset=utf-8");
    }
  });

  test("a redirect is followed only to an allowed address, 3 times at most", async () => {
    const hops = { [TARGET]: "https://cdn.example.org/a.png", "https://cdn.example.org/a.png": "/b.png" };
    let { origin, handler } = make((url) =>
      hops[url] ? new Response(null, { status: 302, headers: { Location: hops[url] } }) : image("image/jpeg"),
    );
    let r = await call(handler, await mailUrl(TARGET, exp()));
    assert.equal(r.status, 200);
    assert.deepEqual(origin.calls.map((c) => c.url), [TARGET, "https://cdn.example.org/a.png", "https://cdn.example.org/b.png"]);

    for (const location of ["http://192.168.1.1/x.png", "https://app.scoutguide.net/api/auth/logout", "https://ssl.cdn-redfin.com/photo/1/a.jpg", "file:///etc/passwd"]) {
      ({ origin, handler } = make(() => new Response(null, { status: 301, headers: { Location: location } })));
      r = await call(handler, await mailUrl(TARGET, exp()));
      assert.equal(r.status, 502, location);
      assert.equal(origin.calls.length, 1);
    }
    ({ origin, handler } = make((url) => new Response(null, { status: 302, headers: { Location: `${url}1` } })));
    r = await call(handler, await mailUrl(TARGET, exp()));
    assert.equal(r.status, 502);
    assert.equal(origin.calls.length, 4);
  });

  test("an origin error gives 404 or 502, and POST gives 405", async () => {
    let { handler } = make(() => new Response("no", { status: 404 }));
    assert.equal((await call(handler, await mailUrl(TARGET, exp()))).status, 404);
    ({ handler } = make(() => new Response("no", { status: 500 })));
    assert.equal((await call(handler, await mailUrl(TARGET, exp()))).status, 502);
    ({ handler } = make(() => {
      throw new Error("down");
    }));
    assert.equal((await call(handler, await mailUrl(TARGET, exp()))).status, 502);
    assert.equal((await call(handler, await mailUrl(TARGET, exp()), { method: "POST" })).status, 405);
  });
});
