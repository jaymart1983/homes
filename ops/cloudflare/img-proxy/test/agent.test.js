// Agent photo limit tests (PLAN.md row AG-5, subsystem-ai-agents.md section 4.3 step 7).
// The tests use a mock origin, a fake cache and a mock R2 bucket. No test sends a request to the network.
//
// Acceptance checks:
// - The Worker refuses agent request 2,501 of a day and still serves a UI request.
// - A screened listing with no candidate row writes 0 R2 objects: an agent URL never writes R2.
// - The agent flag is part of the signature. A changed flag gives 403.

import assert from "node:assert/strict";
import { beforeEach, describe, test } from "node:test";

import { AGENT_DAILY_LIMIT, BreakerCore, agentLimit } from "../lib/breaker.js";
import { AGENT_MAX_EXPIRY_SECONDS, createHandler } from "../lib/handler.js";
import { ProxyBreaker, breakerClient } from "../worker.js";
import {
  ENV,
  adminUrl,
  clock,
  context,
  contract,
  fakeCache,
  fakeR2,
  jpeg,
  memoryBreaker,
  mockOrigin,
  signedUrl,
  sqlStorage,
} from "./helpers.js";

const PATH = "/photo/48/islphoto/123/genIslnoResize.12345678_0_1.jpg";
const LARGE = "/photo/48/bigphoto/123/12345678_0_1.jpg";
const DAY_MS = 86_400_000;

let clk;
let cache;
let bucket;
let breaker;

function make(originReply = () => jpeg(800)) {
  const origin = mockOrigin(originReply);
  const handler = createHandler({ fetch: origin, cache, breaker: () => breaker.client, now: clk.now });
  return { origin, handler };
}

async function call(handler, url, { env = { ...ENV, PHOTOS: bucket }, ...init } = {}) {
  const ctx = context();
  const response = await handler(new Request(url, init), env, ctx);
  await ctx.settle();
  return response;
}

/** Return an expiry in seconds. The default is the lease of a candidate run: 3 hours. */
function exp(hours = 3) {
  return Math.floor(clk.now() / 1000) + hours * 3600;
}

/** Return a signed agent URL, as the app makes it: the purpose "agent" and the flag a=1. */
async function agentUrl(size, path, expiry = exp()) {
  return `${await signedUrl(size, path, expiry, "agent")}&a=1`;
}

beforeEach(() => {
  clk = clock();
  cache = fakeCache(clk);
  bucket = fakeR2();
  breaker = memoryBreaker(clk);
});

describe("agent URLs", () => {
  test("the contract file has an agent vector, and the Worker serves it", async () => {
    assert.ok(contract.signature.purposes.includes("agent"));
    const vector = contract.vectors.find((v) => v.purpose === "agent");
    assert.ok(vector, "The contract file has no agent vector.");
    assert.equal(contract.agent.flag, "a=1");
    assert.equal(contract.agent.daily_limit, AGENT_DAILY_LIMIT);
    clk.set((vector.expiry - 3600) * 1000);
    const { origin, handler } = make();
    const url = `https://img.scoutguide.net/r/${vector.size}${vector.path}?e=${vector.expiry}&s=${vector.signature}&a=1`;
    const r = await call(handler, url);
    assert.equal(r.status, 200);
    assert.equal(origin.calls.length, 1);
    assert.equal(origin.calls[0].url, `https://ssl.cdn-redfin.com${vector.path}`);
  });

  test("an agent request reads R2, the cache and the origin, and writes 0 R2 objects", async () => {
    const { origin, handler } = make();
    // Origin miss, then cache hit, in both sizes. HEAD too.
    for (const [size, path] of [
      ["m", PATH],
      ["l", LARGE],
    ]) {
      const first = await call(handler, await agentUrl(size, path));
      assert.equal(first.status, 200);
      assert.equal(first.headers.get("x-scout-cache"), "miss");
      assert.equal(first.headers.get("x-scout-kept"), null);
      const second = await call(handler, await agentUrl(size, path));
      assert.equal(second.headers.get("x-scout-cache"), "hit");
      assert.equal(second.headers.get("x-scout-kept"), null);
      assert.equal((await call(handler, await agentUrl(size, path), { method: "HEAD" })).status, 200);
    }
    assert.equal(origin.calls.length, 2);
    assert.equal(bucket.puts().length, 0);
    assert.equal(bucket.objects.size, 0);
  });

  test("an agent request gets a kept photo from R2 with no origin fetch", async () => {
    const { origin, handler } = make();
    // The listing is a candidate. Its keep URL stored the photo.
    await call(handler, await signedUrl("m", PATH, exp(), "keep"));
    cache.store.clear();
    const r = await call(handler, await agentUrl("m", PATH));
    assert.equal(r.status, 200);
    assert.equal(r.headers.get("x-scout-cache"), "r2");
    assert.equal(origin.calls.length, 1);
    assert.equal(bucket.puts().length, 1);
  });

  test("the flag is part of the signature", async () => {
    const { origin, handler } = make();
    const agent = await signedUrl("m", PATH, exp(), "agent");
    // An agent signature without the flag is not a view URL.
    assert.equal((await call(handler, agent)).status, 403);
    // A view signature or a keep signature with the flag is not an agent URL.
    assert.equal((await call(handler, `${await signedUrl("m", PATH, exp(), "view")}&a=1`)).status, 403);
    assert.equal((await call(handler, `${await signedUrl("m", PATH, exp(), "keep")}&a=1`)).status, 403);
    // Only the value 1 is a flag.
    for (const value of ["0", "true", "", "11"]) {
      assert.equal((await call(handler, `${agent}&a=${value}`)).status, 403, `a=${value}`);
    }
    assert.equal(origin.calls.length, 0);
    // A refused request does not count.
    assert.equal(breaker.core.status(clk.now()).agent.count, 0);
  });

  test("an agent URL cannot live longer than the agent maximum", async () => {
    const { origin, handler } = make();
    const far = Math.floor(clk.now() / 1000) + AGENT_MAX_EXPIRY_SECONDS + 60;
    assert.equal((await call(handler, await agentUrl("m", PATH, far))).status, 403);
    const past = Math.floor(clk.now() / 1000) - 1;
    assert.equal((await call(handler, await agentUrl("m", PATH, past))).status, 403);
    assert.equal(origin.calls.length, 0);
    const good = Math.floor(clk.now() / 1000) + AGENT_MAX_EXPIRY_SECONDS - 60;
    assert.equal((await call(handler, await agentUrl("m", PATH, good))).status, 200);
  });
});

describe("agent daily limit", () => {
  test("the Worker refuses agent request 2,501 of a day and still serves a UI request", async () => {
    assert.equal(AGENT_DAILY_LIMIT, 2500);
    const { origin, handler } = make();
    const url = await agentUrl("m", PATH);
    for (let i = 1; i <= AGENT_DAILY_LIMIT; i += 1) {
      const r = await call(handler, url);
      assert.equal(r.status, 200, `agent request ${i}`);
      await r.arrayBuffer();
    }
    assert.equal(origin.calls.length, 1);
    const refused = await call(handler, url);
    assert.equal(refused.status, 429);
    assert.equal(refused.headers.get("x-scout-agent"), "limit");
    assert.equal(refused.headers.get("cache-control"), "no-store");
    const retry = Number(refused.headers.get("retry-after"));
    assert.ok(retry >= 1 && retry <= 86_400, `Retry-After ${retry}`);
    // The refusal is before each read. A new path gets no origin fetch.
    assert.equal((await call(handler, await agentUrl("l", LARGE))).status, 429);
    assert.equal(origin.calls.length, 1);

    // A UI request for a cached photo and for a new photo still works.
    const ui = await call(handler, await signedUrl("m", PATH, exp(24 * 7), "view"));
    assert.equal(ui.status, 200);
    const fresh = await call(handler, await signedUrl("l", LARGE, exp(24 * 7), "view"));
    assert.equal(fresh.status, 200);
    assert.equal(fresh.headers.get("x-scout-cache"), "miss");
    assert.equal(origin.calls.length, 2);
    // A keep request of the keep job also works.
    assert.equal((await call(handler, await signedUrl("l", LARGE, exp(24 * 7), "keep"))).status, 200);
    assert.equal(breaker.core.status(clk.now()).agent.count, AGENT_DAILY_LIMIT);
  });

  test("the count starts again at the next UTC day", async () => {
    const core = new BreakerCore(sqlStorage());
    const t = Date.UTC(2026, 10, 15, 23, 59, 0);
    assert.deepEqual(core.agentRequest(t, 2), { allowed: true, count: 1, limit: 2, resetAt: Date.UTC(2026, 10, 16) });
    assert.equal(core.agentRequest(t, 2).allowed, true);
    const refused = core.agentRequest(t + 30_000, 2);
    assert.deepEqual(refused, { allowed: false, count: 2, limit: 2, resetAt: Date.UTC(2026, 10, 16) });
    // A refused request does not increase the count.
    assert.equal(core.status(t + 30_000).agent.count, 2);
    const next = core.agentRequest(t + 60_000, 2);
    assert.deepEqual(next, { allowed: true, count: 1, limit: 2, resetAt: Date.UTC(2026, 10, 17) });
    assert.equal(core.status(t + DAY_MS + 60_000).agent.count, 0);
  });

  test("UI requests do not use the agent count", async () => {
    const { handler } = make();
    for (let i = 0; i < 5; i += 1) await call(handler, await signedUrl("m", PATH, exp(24), "view"));
    await call(handler, await signedUrl("m", PATH, exp(24), "keep"));
    assert.equal(breaker.core.status(clk.now()).agent.count, 0);
    await call(handler, await agentUrl("m", PATH));
    assert.equal(breaker.core.status(clk.now()).agent.count, 1);
  });

  test("the variable AGENT_DAILY_LIMIT can only lower the limit", () => {
    assert.equal(agentLimit({}), 2500);
    assert.equal(agentLimit({ AGENT_DAILY_LIMIT: "100" }), 100);
    assert.equal(agentLimit({ AGENT_DAILY_LIMIT: 0 }), 0);
    assert.equal(agentLimit({ AGENT_DAILY_LIMIT: "0" }), 0);
    for (const bad of ["9000", "-1", "abc", "1.5", "", null, 2501]) {
      assert.equal(agentLimit({ AGENT_DAILY_LIMIT: bad }), 2500, `value ${bad}`);
    }
  });

  test("an agent request fails closed when the counter does not answer", async () => {
    const origin = mockOrigin(() => jpeg(800));
    const broken = {
      ...breaker.client,
      agentRequest: async () => {
        throw new Error("The counter is down.");
      },
    };
    const handler = createHandler({ fetch: origin, cache, breaker: () => broken, now: clk.now });
    const r = await call(handler, await agentUrl("m", PATH));
    assert.equal(r.status, 503);
    assert.equal(origin.calls.length, 0);
    // A UI request does not need the counter.
    assert.equal((await call(handler, await signedUrl("m", PATH, exp(24), "view"))).status, 200);
  });

  test("the admin status shows the agent count of the day", async () => {
    const { handler } = make();
    await call(handler, await agentUrl("m", PATH));
    await call(handler, await agentUrl("l", LARGE));
    const r = await call(handler, await adminUrl("status", Math.floor(clk.now() / 1000) + 300));
    assert.equal(r.status, 200);
    const body = await r.json();
    assert.equal(body.agent.count, 2);
    assert.equal(body.agent.limit, 2500);
  });
});

describe("agent count in the Durable Object", () => {
  function durable(vars = {}) {
    const clk2 = clock();
    const state = { storage: { sql: sqlStorage(), setAlarm: async () => {} } };
    const object = new ProxyBreaker(state, { ...ENV, ...vars }, { fetch: mockOrigin(() => new Response("ok")), now: clk2.now });
    const env = {
      BREAKER: {
        idFromName: (name) => name,
        get: () => ({ fetch: (url, init) => object.fetch(new Request(url, init)) }),
      },
    };
    return { clk: clk2, client: breakerClient(env) };
  }

  test("the client counts requests and the object applies the variable AGENT_DAILY_LIMIT", async () => {
    const d = durable({ AGENT_DAILY_LIMIT: "2" });
    assert.equal((await d.client.agentRequest()).count, 1);
    assert.equal((await d.client.agentRequest()).allowed, true);
    const refused = await d.client.agentRequest();
    assert.equal(refused.allowed, false);
    assert.equal(refused.limit, 2);
    assert.deepEqual((await d.client.status()).agent, { count: 2, limit: 2, resetAt: refused.resetAt });
    d.clk.advance(DAY_MS);
    assert.equal((await d.client.agentRequest()).count, 1);
  });

  test("with no variable the limit is 2,500", async () => {
    const d = durable();
    assert.equal((await d.client.agentRequest()).limit, 2500);
  });
});
