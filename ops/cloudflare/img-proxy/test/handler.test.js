// Handler tests with a mock origin and a fake cache. No test sends a request to the network.

import assert from "node:assert/strict";
import { beforeEach, describe, test } from "node:test";

import { createHandler, ERROR_MAX_AGE, IMAGE_MAX_AGE } from "../lib/handler.js";
import { ENV, adminUrl, clock, context, fakeCache, jpeg, memoryBreaker, mockOrigin, signedUrl } from "./helpers.js";

const PATH = "/photo/48/islphoto/123/genIslnoResize.12345678_0_1.jpg";
const LARGE = "/photo/48/bigphoto/123/12345678_0_1.jpg";

let clk;
let cache;
let breaker;

function make(originReply) {
  const origin = mockOrigin(originReply);
  const handler = createHandler({ fetch: origin, cache, breaker: () => breaker.client, now: clk.now });
  return { origin, handler };
}

async function call(handler, url, init = {}) {
  const ctx = context();
  const response = await handler(new Request(url, init), ENV, ctx);
  await ctx.settle();
  return response;
}

function exp(days = 7) {
  return Math.floor(clk.now() / 1000) + days * 86400;
}

beforeEach(() => {
  clk = clock();
  cache = fakeCache(clk);
  breaker = memoryBreaker(clk);
});

describe("signed URLs", () => {
  test("a valid signed URL returns the image from the mock origin", async () => {
    const { origin, handler } = make(() => jpeg(1234));
    const r = await call(handler, await signedUrl("m", PATH, exp()));
    assert.equal(r.status, 200);
    assert.equal(r.headers.get("content-type"), "image/jpeg");
    assert.equal(r.headers.get("cache-control"), `public, max-age=${IMAGE_MAX_AGE}, immutable`);
    assert.equal(r.headers.get("x-scout-cache"), "miss");
    assert.equal(r.headers.get("x-content-type-options"), "nosniff");
    assert.equal((await r.arrayBuffer()).byteLength, 1234);
    assert.equal(origin.calls.length, 1);
    assert.equal(origin.calls[0].url, `https://ssl.cdn-redfin.com${PATH}`);
  });

  test("the origin request carries no client header, no cookie and no referrer", async () => {
    const { origin, handler } = make(() => jpeg());
    await call(handler, await signedUrl("l", LARGE, exp()), {
      headers: { Cookie: "a=b", Referer: "https://app.scoutguide.net/l/1", Authorization: "x", "User-Agent": "phone" },
    });
    const init = origin.calls[0].init;
    const headers = new Headers(init.headers);
    assert.deepEqual([...headers.keys()], ["accept"]);
    assert.equal(init.redirect, "manual");
    assert.equal(init.method, "GET");
    assert.equal(init.referrer, undefined);
  });

  test("a second request is a cache hit, also with a new expiry and signature", async () => {
    const { origin, handler } = make(() => jpeg());
    assert.equal((await call(handler, await signedUrl("m", PATH, exp()))).headers.get("x-scout-cache"), "miss");
    const second = await call(handler, await signedUrl("m", PATH, exp()));
    assert.equal(second.status, 200);
    assert.equal(second.headers.get("x-scout-cache"), "hit");
    clk.advance(3600_000);
    const third = await call(handler, await signedUrl("m", PATH, exp(6)));
    assert.equal(third.headers.get("x-scout-cache"), "hit");
    assert.equal(origin.calls.length, 1);
    assert.deepEqual(
      cache.puts.map((p) => p.url),
      [`https://img.scoutguide.net/k/m${PATH}`],
    );
  });

  test("the size is part of the cache key", async () => {
    const { origin, handler } = make(() => jpeg());
    await call(handler, await signedUrl("m", LARGE, exp()));
    await call(handler, await signedUrl("l", LARGE, exp()));
    assert.equal(origin.calls.length, 2);
  });

  test("HEAD gives the headers with no body", async () => {
    const { handler } = make(() => jpeg());
    const r = await call(handler, await signedUrl("m", PATH, exp()), { method: "HEAD" });
    assert.equal(r.status, 200);
    assert.equal(r.body, null);
  });
});

describe("refusals before any origin fetch", () => {
  const origin403 = () => {
    throw new Error("The origin must not get this request.");
  };

  test("a wrong signature returns 403", async () => {
    const { origin, handler } = make(origin403);
    const good = new URL(await signedUrl("m", PATH, exp()));
    const sig = good.searchParams.get("s");
    good.searchParams.set("s", (sig[0] === "A" ? "B" : "A") + sig.slice(1));
    assert.equal((await call(handler, good.toString())).status, 403);
    const none = new URL(good);
    none.searchParams.delete("s");
    assert.equal((await call(handler, none.toString())).status, 403);
    assert.equal(origin.calls.length, 0);
  });

  test("a signature for another path, size or purpose returns 403", async () => {
    const { origin, handler } = make(origin403);
    const other = new URL(await signedUrl("m", LARGE, exp()));
    const moved = `https://img.scoutguide.net/r/m${PATH}?${other.searchParams}`;
    assert.equal((await call(handler, moved)).status, 403);
    const resized = (await signedUrl("m", PATH, exp())).replace("/r/m/", "/r/l/");
    assert.equal((await call(handler, resized)).status, 403);
    // An admin signature cannot open a photo path. test/keep.test.js checks the "keep" purpose.
    assert.equal((await call(handler, await signedUrl("m", PATH, exp(), "admin"))).status, 403);
    assert.equal((await call(handler, await signedUrl("m", PATH, exp(), "other"))).status, 403);
    assert.equal(origin.calls.length, 0);
  });

  test("a past expiry returns 403", async () => {
    const { origin, handler } = make(origin403);
    const url = await signedUrl("m", PATH, exp(1));
    clk.advance(86_400_000 + 1000);
    assert.equal((await call(handler, url)).status, 403);
    assert.equal(origin.calls.length, 0);
  });

  test("an expiry more than 9 days ahead returns 403", async () => {
    const { origin, handler } = make(origin403);
    assert.equal((await call(handler, await signedUrl("m", PATH, exp(10)))).status, 403);
    assert.equal(origin.calls.length, 0);
  });

  test("a path outside /photo/ returns 403, also with a correct signature", async () => {
    const { origin, handler } = make(origin403);
    for (const path of ["/other/48/a.jpg", "/photos/48/a.jpg", "//evil.example/photo/a.jpg", "/photo/48/a%2fb.jpg"]) {
      const r = await call(handler, await signedUrl("m", path, exp()));
      assert.equal(r.status, 403, path);
    }
    // The URL parser removes dot segments. The result is outside /photo/.
    const dots = (await signedUrl("m", PATH, exp())).replace("/photo/48/", "/photo/../../48/");
    assert.equal((await call(handler, dots)).status, 403);
    assert.equal(origin.calls.length, 0);
  });

  test("a size other than m or l returns 403", async () => {
    const { origin, handler } = make(origin403);
    assert.equal((await call(handler, await signedUrl("x", PATH, exp()))).status, 403);
    assert.equal((await call(handler, "https://img.scoutguide.net/r/")).status, 403);
    assert.equal(origin.calls.length, 0);
  });

  test("a missing signing key returns 500 and sends no fetch", async () => {
    const { origin, handler } = make(origin403);
    const ctx = context();
    const r = await handler(new Request(await signedUrl("m", PATH, exp())), { ...ENV, SIGNING_KEY: "" }, ctx);
    assert.equal(r.status, 500);
    assert.equal(origin.calls.length, 0);
  });

  test("other methods and other paths are refused", async () => {
    const { origin, handler } = make(origin403);
    assert.equal((await call(handler, await signedUrl("m", PATH, exp()), { method: "POST" })).status, 405);
    assert.equal((await call(handler, "https://img.scoutguide.net/")).status, 404);
    assert.equal((await call(handler, `https://img.scoutguide.net${PATH}`)).status, 404);
    assert.equal(origin.calls.length, 0);
  });
});

describe("origin errors", () => {
  test("a mock 404 is cached for 5 minutes or less", async () => {
    const { origin, handler } = make(() => new Response("no", { status: 404 }));
    const r = await call(handler, await signedUrl("m", PATH, exp()));
    assert.equal(r.status, 404);
    assert.equal(r.headers.get("cache-control"), `public, max-age=${ERROR_MAX_AGE}`);
    assert.ok(ERROR_MAX_AGE <= 300);
    assert.deepEqual(cache.puts.map((p) => [p.status, p.maxAge]), [[404, ERROR_MAX_AGE]]);
    clk.advance(60_000);
    assert.equal((await call(handler, await signedUrl("m", PATH, exp()))).headers.get("x-scout-cache"), "hit");
    assert.equal(origin.calls.length, 1);
    clk.advance(ERROR_MAX_AGE * 1000);
    assert.equal((await call(handler, await signedUrl("m", PATH, exp()))).headers.get("x-scout-cache"), "miss");
    assert.equal(origin.calls.length, 2);
  });

  test("a mock 403 is cached for 5 minutes or less and reported to the breaker", async () => {
    const { handler } = make(() => new Response("no", { status: 403 }));
    const r = await call(handler, await signedUrl("m", PATH, exp()));
    assert.equal(r.status, 403);
    assert.deepEqual(cache.puts.map((p) => [p.status, p.maxAge]), [[403, ERROR_MAX_AGE]]);
    assert.equal(breaker.reports.length, 1);
    assert.equal(breaker.reports[0].status, 403);
    assert.equal(breaker.reports[0].group, "48:12345678");
    assert.match(breaker.reports[0].hash, /^[0-9a-f]{32}$/);
  });

  test("a redirect is not followed and not cached", async () => {
    const { origin, handler } = make(
      () => new Response(null, { status: 302, headers: { Location: "https://elsewhere.example/x.jpg" } }),
    );
    const r = await call(handler, await signedUrl("m", PATH, exp()));
    assert.equal(r.status, 502);
    assert.equal(origin.calls.length, 1);
    assert.equal(cache.puts.length, 0);
  });

  test("a non-image 200 is refused and not cached", async () => {
    const { handler } = make(() => new Response("<html>", { status: 200, headers: { "Content-Type": "text/html" } }));
    assert.equal((await call(handler, await signedUrl("m", PATH, exp()))).status, 502);
    const svg = make(() => new Response("<svg/>", { status: 200, headers: { "Content-Type": "image/svg+xml" } }));
    assert.equal((await call(svg.handler, await signedUrl("m", PATH, exp()))).status, 502);
    assert.equal(cache.puts.length, 0);
  });

  test("an image larger than the limit is refused", async () => {
    const { handler } = make(
      () => new Response("x", { status: 200, headers: { "Content-Type": "image/jpeg", "Content-Length": "99999999" } }),
    );
    assert.equal((await call(handler, await signedUrl("m", PATH, exp()))).status, 502);
    assert.equal(cache.puts.length, 0);
  });

  test("a 429 and a 500 are not cached", async () => {
    for (const status of [429, 500]) {
      const { handler } = make(() => new Response("x", { status }));
      assert.equal((await call(handler, await signedUrl("m", PATH, exp()))).status, 502);
    }
    assert.equal(cache.puts.length, 0);
  });

  test("a network error gives 502", async () => {
    const { handler } = make(() => {
      throw new TypeError("network");
    });
    assert.equal((await call(handler, await signedUrl("m", PATH, exp()))).status, 502);
    assert.equal(breaker.reports[0].status, 0);
  });
});

describe("block breaker in the handler", () => {
  const listing = (n, i = 0) => `/photo/48/bigphoto/${String(n).padStart(3, "0")}/L${n}_${i}_1.jpg`;

  test("a rise of 403 for known URLs stops origin fetches for 1 hour and queues an alert", async () => {
    let blocked = false;
    const { origin, handler } = make(() => (blocked ? new Response("no", { status: 403 }) : jpeg()));
    // Six listings load once. Their URLs become known.
    for (let n = 1; n <= 6; n += 1) await call(handler, await signedUrl("l", listing(n), exp()));
    // The cache loses the photos. Then the image host starts to refuse the Worker.
    cache.store.clear();
    blocked = true;
    clk.advance(11 * 60_000);
    for (let n = 1; n <= 5; n += 1) {
      cache.store.clear();
      assert.equal((await call(handler, await signedUrl("l", listing(n), exp()))).status, 403);
    }
    const status = breaker.core.status(clk.now());
    assert.equal(status.open, true);
    assert.equal(status.lastTrip.rule, "known_403");
    assert.equal(breaker.core.pendingAlert().kind, "photo_proxy.paused");
    const fetchesAtTrip = origin.calls.length;

    // During the pause: no origin fetch. A cache miss gives 503. A cache hit still works.
    cache.store.clear();
    const paused = await call(handler, await signedUrl("l", listing(6), exp()));
    assert.equal(paused.status, 503);
    assert.equal(paused.headers.get("x-scout-origin"), "paused");
    assert.ok(Number(paused.headers.get("retry-after")) <= 3600);
    assert.equal(origin.calls.length, fetchesAtTrip);

    // After 1 hour the Worker tries the origin again.
    blocked = false;
    clk.advance(3600_000 + 11_000);
    assert.equal((await call(handler, await signedUrl("l", listing(6), exp()))).status, 200);
    assert.equal(origin.calls.length, fetchesAtTrip + 1);
  });

  test("a cache hit works while the breaker is open", async () => {
    const { handler } = make(() => jpeg());
    await call(handler, await signedUrl("m", PATH, exp()));
    breaker.core.set("open_until", clk.now() + 3600_000);
    clk.advance(20_000);
    const r = await call(handler, await signedUrl("m", PATH, exp()));
    assert.equal(r.status, 200);
    assert.equal(r.headers.get("x-scout-cache"), "hit");
  });

  test("the handler sends no origin fetch when the breaker cannot answer", async () => {
    const origin = mockOrigin(() => jpeg());
    const handler = createHandler({
      fetch: origin,
      cache,
      breaker: () => ({
        status: async () => {
          throw new Error("down");
        },
      }),
      now: clk.now,
    });
    const r = await call(handler, await signedUrl("m", PATH, exp()));
    assert.equal(r.status, 503);
    assert.equal(origin.calls.length, 0);
  });
});

describe("admin paths", () => {
  test("status, reset and test-alert need a signed admin URL", async () => {
    const { handler } = make(() => jpeg());
    const e = Math.floor(clk.now() / 1000) + 600;
    const status = await call(handler, await adminUrl("status", e));
    assert.equal(status.status, 200);
    assert.equal((await status.json()).open, false);
    assert.equal((await call(handler, await adminUrl("test-alert", e), { method: "POST" })).status, 202);
    assert.equal(breaker.core.pendingAlert().kind, "photo_proxy.test");
    breaker.core.set("open_until", clk.now() + 3600_000);
    const reset = await call(handler, await adminUrl("reset", e), { method: "POST" });
    assert.equal((await reset.json()).open, false);
  });

  test("an unsigned, wrong or long-lived admin URL is refused", async () => {
    const { handler } = make(() => jpeg());
    const e = Math.floor(clk.now() / 1000) + 600;
    assert.equal((await call(handler, "https://img.scoutguide.net/admin/status")).status, 403);
    const wrong = (await adminUrl("status", e)).replace("/admin/status", "/admin/reset");
    assert.equal((await call(handler, wrong, { method: "POST" })).status, 403);
    assert.equal((await call(handler, await adminUrl("status", e + 3600))).status, 403);
    assert.equal((await call(handler, await adminUrl("reset", e))).status, 405);
    // A photo signature cannot open an admin path.
    const photo = new URL(await signedUrl("m", PATH, e));
    assert.equal((await call(handler, `https://img.scoutguide.net/admin/status?${photo.searchParams}`)).status, 403);
  });
});
