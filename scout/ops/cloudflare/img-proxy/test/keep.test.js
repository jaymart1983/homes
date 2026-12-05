// R2 copy tests (PLAN.md row L10b) with a mock origin, a fake cache and a mock R2 bucket.
// No test sends a request to the network and no test uses a real bucket.
//
// Acceptance checks:
// - A keep request reads R2, then the cache, then the origin, and writes R2.
// - A request without keep writes nothing to R2.
// - The bucket has no public URL (wrangler.toml check).

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { beforeEach, describe, test } from "node:test";

import { KEPT, createHandler } from "../lib/handler.js";
import {
  ENV,
  clock,
  context,
  contract,
  fakeCache,
  fakeR2,
  jpeg,
  memoryBreaker,
  mockOrigin,
  signedUrl,
} from "./helpers.js";

const PATH = "/photo/48/islphoto/123/genIslnoResize.12345678_0_1.jpg";
const LARGE = "/photo/48/bigphoto/123/12345678_0_1.jpg";

let clk;
let order;
let cache;
let bucket;
let breaker;

/** A cache that writes each read to the shared order log. */
function loggedCache(inner, log) {
  return {
    store: inner.store,
    puts: inner.puts,
    match: async (request) => {
      log.push("cache.match");
      return inner.match(request);
    },
    put: (request, response) => inner.put(request, response),
  };
}

function make(originReply) {
  const origin = mockOrigin((url, init) => {
    order.push("origin");
    return originReply(url, init);
  });
  const handler = createHandler({ fetch: origin, cache, breaker: () => breaker.client, now: clk.now });
  return { origin, handler };
}

async function call(handler, url, { env = { ...ENV, PHOTOS: bucket }, ...init } = {}) {
  const ctx = context();
  const response = await handler(new Request(url, init), env, ctx);
  await ctx.settle();
  return response;
}

function exp(days = 7) {
  return Math.floor(clk.now() / 1000) + days * 86400;
}

const keepUrl = (size, path) => signedUrl(size, path, exp(), "keep");
const viewUrl = (size, path) => signedUrl(size, path, exp(), "view");

beforeEach(() => {
  clk = clock();
  order = [];
  cache = loggedCache(fakeCache(clk), order);
  bucket = fakeR2(order);
  breaker = memoryBreaker(clk);
});

describe("keep requests", () => {
  test("a keep request reads R2, then the cache, then the origin, and writes R2", async () => {
    const { origin, handler } = make(() => jpeg(2048));
    const r = await call(handler, await keepUrl("l", LARGE));
    assert.equal(r.status, 200);
    assert.equal(r.headers.get("x-scout-kept"), KEPT.STORED);
    assert.equal(r.headers.get("x-scout-cache"), "miss");
    assert.equal((await r.arrayBuffer()).byteLength, 2048);
    assert.deepEqual(order, ["r2.get", "cache.match", "origin", "r2.put"]);
    assert.equal(origin.calls.length, 1);
    assert.equal(origin.calls[0].url, `https://ssl.cdn-redfin.com${LARGE}`);
    // R2 key: size and path. The stored type and size are the image values.
    const stored = bucket.objects.get(`l${LARGE}`);
    assert.ok(stored);
    assert.equal(stored.bytes.byteLength, 2048);
    assert.equal(stored.httpMetadata.contentType, "image/jpeg");
    // The cache also gets the image.
    assert.deepEqual(
      cache.puts.map((p) => p.url),
      [`https://img.scoutguide.net/k/l${LARGE}`],
    );
  });

  test("a keep request with a cache hit writes R2 and sends no origin fetch (fix 1)", async () => {
    const { origin, handler } = make(() => jpeg(900));
    // The screen pass opens the photo without keep. Only the cache gets it.
    assert.equal((await call(handler, await viewUrl("m", PATH))).status, 200);
    assert.equal(bucket.puts().length, 0);
    assert.equal(origin.calls.length, 1);
    order.length = 0;
    // The candidate then gets a keep URL for the same photo.
    const r = await call(handler, await keepUrl("m", PATH));
    assert.equal(r.status, 200);
    assert.equal(r.headers.get("x-scout-cache"), "hit");
    assert.equal(r.headers.get("x-scout-kept"), KEPT.STORED);
    assert.equal((await r.arrayBuffer()).byteLength, 900);
    assert.deepEqual(order, ["r2.get", "cache.match", "r2.put"]);
    assert.equal(origin.calls.length, 1);
    assert.equal(bucket.objects.get(`m${PATH}`).bytes.byteLength, 900);
  });

  test("a keep request with an R2 hit reads no cache, sends no origin fetch and writes nothing", async () => {
    const { origin, handler } = make(() => jpeg(500));
    await call(handler, await keepUrl("m", PATH));
    cache.store.clear();
    order.length = 0;
    const r = await call(handler, await keepUrl("m", PATH));
    assert.equal(r.status, 200);
    assert.equal(r.headers.get("x-scout-cache"), "r2");
    assert.equal(r.headers.get("x-scout-kept"), KEPT.EXISTS);
    assert.equal(r.headers.get("content-type"), "image/jpeg");
    assert.equal((await r.arrayBuffer()).byteLength, 500);
    assert.deepEqual(order, ["r2.get"]);
    assert.equal(origin.calls.length, 1);
    assert.equal(bucket.puts().length, 1);
  });

  test("a HEAD keep request writes R2 and returns no body. A second HEAD reads only the metadata", async () => {
    const { origin, handler } = make(() => jpeg(700));
    const first = await call(handler, await keepUrl("l", LARGE), { method: "HEAD" });
    assert.equal(first.status, 200);
    assert.equal(first.body, null);
    assert.equal(first.headers.get("x-scout-kept"), KEPT.STORED);
    assert.equal(origin.calls[0].init.method, "GET");
    order.length = 0;
    const second = await call(handler, await keepUrl("l", LARGE), { method: "HEAD" });
    assert.equal(second.status, 200);
    assert.equal(second.body, null);
    assert.equal(second.headers.get("x-scout-kept"), KEPT.EXISTS);
    assert.equal(second.headers.get("content-length"), "700");
    assert.deepEqual(order, ["r2.head"]);
    assert.equal(origin.calls.length, 1);
  });

  test("a keep request for a missing photo writes nothing to R2", async () => {
    const { handler } = make(() => new Response("no", { status: 404 }));
    const r = await call(handler, await keepUrl("m", PATH));
    assert.equal(r.status, 404);
    assert.equal(r.headers.get("x-scout-kept"), KEPT.NONE);
    // The cached 404 also gives no R2 write.
    const again = await call(handler, await keepUrl("m", PATH));
    assert.equal(again.status, 404);
    assert.equal(again.headers.get("x-scout-cache"), "hit");
    assert.equal(again.headers.get("x-scout-kept"), KEPT.NONE);
    assert.equal(bucket.puts().length, 0);
  });

  test("a keep request for a non-image, a 429 or a network error writes nothing to R2", async () => {
    const html = make(() => new Response("<html>", { status: 200, headers: { "Content-Type": "text/html" } }));
    assert.equal((await call(html.handler, await keepUrl("m", PATH))).status, 502);
    const limited = make(() => new Response("slow down", { status: 429 }));
    const r429 = await call(limited.handler, await keepUrl("m", PATH));
    assert.equal(r429.status, 502);
    assert.equal(r429.headers.get("x-scout-origin"), "429");
    assert.equal(r429.headers.get("x-scout-kept"), KEPT.NONE);
    const down = make(() => {
      throw new TypeError("network");
    });
    const rNet = await call(down.handler, await keepUrl("m", PATH));
    assert.equal(rNet.status, 502);
    assert.equal(rNet.headers.get("x-scout-kept"), KEPT.NONE);
    assert.equal(bucket.puts().length, 0);
  });

  test("while the breaker is open, a keep request with no R2 copy and no cache entry gets 503", async () => {
    const { origin, handler } = make(() => jpeg());
    breaker.core.set("open_until", clk.now() + 3600_000);
    const r = await call(handler, await keepUrl("l", LARGE));
    assert.equal(r.status, 503);
    assert.equal(r.headers.get("x-scout-origin"), "paused");
    assert.equal(r.headers.get("x-scout-kept"), KEPT.NONE);
    assert.ok(Number(r.headers.get("retry-after")) <= 3600);
    assert.equal(origin.calls.length, 0);
    assert.equal(bucket.puts().length, 0);
  });

  test("a stored copy still works while the breaker is open", async () => {
    const { origin, handler } = make(() => jpeg());
    await call(handler, await keepUrl("l", LARGE));
    cache.store.clear();
    breaker.core.set("open_until", clk.now() + 3600_000);
    clk.advance(20_000);
    for (const url of [await keepUrl("l", LARGE), await viewUrl("l", LARGE)]) {
      const r = await call(handler, url);
      assert.equal(r.status, 200);
      assert.equal(r.headers.get("x-scout-cache"), "r2");
    }
    assert.equal(origin.calls.length, 1);
  });

  test("an R2 write error still serves the image and reports failed", async () => {
    const { handler } = make(() => jpeg());
    bucket.fail.put = true;
    const r = await call(handler, await keepUrl("m", PATH));
    assert.equal(r.status, 200);
    assert.equal(r.headers.get("x-scout-kept"), KEPT.FAILED);
    assert.equal(bucket.objects.size, 0);
  });

  test("an R2 read error falls back to the cache and the origin", async () => {
    const { origin, handler } = make(() => jpeg());
    bucket.fail.get = true;
    const r = await call(handler, await keepUrl("m", PATH));
    assert.equal(r.status, 200);
    assert.equal(r.headers.get("x-scout-kept"), KEPT.STORED);
    assert.equal(origin.calls.length, 1);
  });

  test("a stored object that is not an image counts as a miss", async () => {
    const { origin, handler } = make(() => jpeg(321));
    await bucket.put(`m${PATH}`, new TextEncoder().encode("<svg/>"), { httpMetadata: { contentType: "image/svg+xml" } });
    order.length = 0;
    const r = await call(handler, await keepUrl("m", PATH));
    assert.equal(r.status, 200);
    assert.equal(r.headers.get("x-scout-cache"), "miss");
    assert.equal(r.headers.get("x-scout-kept"), KEPT.STORED);
    assert.equal(origin.calls.length, 1);
    assert.equal(bucket.objects.get(`m${PATH}`).httpMetadata.contentType, "image/jpeg");
  });

  test("with no R2 binding a keep request serves the image and reports no_bucket", async () => {
    const { origin, handler } = make(() => jpeg());
    const r = await call(handler, await keepUrl("m", PATH), { env: { ...ENV } });
    assert.equal(r.status, 200);
    assert.equal(r.headers.get("x-scout-kept"), KEPT.NO_BUCKET);
    assert.equal(origin.calls.length, 1);
  });
});

describe("requests without keep", () => {
  test("a view request writes nothing to R2: origin miss, cache hit and HEAD", async () => {
    const { origin, handler } = make(() => jpeg());
    const first = await call(handler, await viewUrl("m", PATH));
    assert.equal(first.status, 200);
    assert.equal(first.headers.get("x-scout-kept"), null);
    assert.deepEqual(order, ["r2.get", "cache.match", "origin"]);
    const second = await call(handler, await viewUrl("m", PATH));
    assert.equal(second.headers.get("x-scout-cache"), "hit");
    await call(handler, await viewUrl("l", LARGE), { method: "HEAD" });
    assert.equal(origin.calls.length, 2);
    assert.equal(bucket.puts().length, 0);
    assert.equal(bucket.objects.size, 0);
  });

  test("a view request reads R2 first and serves a stored copy with no origin fetch", async () => {
    const { origin, handler } = make(() => jpeg(640));
    await call(handler, await keepUrl("m", PATH));
    cache.store.clear();
    order.length = 0;
    const r = await call(handler, await viewUrl("m", PATH));
    assert.equal(r.status, 200);
    assert.equal(r.headers.get("x-scout-cache"), "r2");
    assert.equal(r.headers.get("x-scout-kept"), null);
    assert.equal((await r.arrayBuffer()).byteLength, 640);
    assert.deepEqual(order, ["r2.get"]);
    assert.equal(origin.calls.length, 1);
  });

  test("a view request with no R2 binding works as before", async () => {
    const { origin, handler } = make(() => jpeg());
    const r = await call(handler, await viewUrl("m", PATH), { env: { ...ENV } });
    assert.equal(r.status, 200);
    assert.equal(origin.calls.length, 1);
  });
});

describe("keep signatures", () => {
  test("a keep signature is valid only for its size, path and expiry", async () => {
    const { origin, handler } = make(() => jpeg());
    const good = new URL(await keepUrl("m", PATH));
    const moved = `https://img.scoutguide.net/r/m${LARGE}?${good.searchParams}`;
    assert.equal((await call(handler, moved)).status, 403);
    const resized = good.toString().replace("/r/m/", "/r/l/");
    assert.equal((await call(handler, resized)).status, 403);
    const later = new URL(good);
    later.searchParams.set("e", String(Number(good.searchParams.get("e")) + 86400));
    assert.equal((await call(handler, later.toString())).status, 403);
    assert.equal(origin.calls.length, 0);
    assert.equal(bucket.ops.length, 0);
  });

  test("a refused keep URL reads no R2 object and writes none", async () => {
    const { handler } = make(() => jpeg());
    const url = await keepUrl("m", PATH);
    clk.advance(8 * 86_400_000);
    assert.equal((await call(handler, url)).status, 403);
    assert.equal(bucket.ops.length, 0);
  });
});

describe("bucket configuration", () => {
  const toml = readFileSync(new URL("../wrangler.toml", import.meta.url), "utf8");
  const active = toml
    .split("\n")
    .map((line) => line.replace(/#.*$/, "").trim())
    .filter(Boolean)
    .join("\n");

  test("the contract names the binding, the bucket and the result values", () => {
    assert.equal(contract.keep.r2_binding, "PHOTOS");
    assert.equal(contract.keep.r2_bucket, "scout-photos");
    assert.deepEqual(contract.keep.result_values, Object.values(KEPT));
  });

  test("the Worker binds the private bucket scout-photos as PHOTOS", () => {
    assert.match(active, /\[\[r2_buckets\]\]\nbinding = "PHOTOS"\nbucket_name = "scout-photos"/);
  });

  test("the configuration gives the bucket no public URL", () => {
    // R2 public access is a bucket setting. The runbook keeps it off. The Worker file must not add a
    // public path: no r2.dev URL, no bucket domain, no preview bucket and no workers.dev or preview URL.
    assert.doesNotMatch(active, /r2\.dev/);
    assert.doesNotMatch(active, /preview_bucket_name/);
    assert.match(active, /^workers_dev = false$/m);
    assert.match(active, /^preview_urls = false$/m);
    const routes = /routes = \[([\s\S]*?)\]/.exec(active)?.[1] ?? "";
    assert.deepEqual(
      [...routes.matchAll(/pattern = "([^"]+)"/g)].map((m) => m[1]),
      ["img.scoutguide.net"],
    );
  });
});
