// Test helpers: a mock origin, a fake cache, a SQLite adapter and a guard against real network use.
// No test sends a request to the network. The guard replaces globalThis.fetch with a function that fails.

import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";

import { BreakerCore, agentLimit } from "../lib/breaker.js";
import { urlSignature, importKey } from "../lib/signing.js";

export const contract = JSON.parse(
  readFileSync(new URL("../../../../contracts/img-proxy-signing.json", import.meta.url), "utf8"),
);
// The Worker secret holds the key as base64.
export const KEY = Buffer.from(contract.test_hmac_hex, "hex").toString("base64");
export const ENV = { SIGNING_KEY: KEY, ALERT_URL: "https://app.example.test/api/photo-proxy/alert" };
export const T0 = Date.UTC(2026, 0, 1, 0, 0, 0); // 1767225600000

// Guard: a test that reaches the real fetch fails at once.
globalThis.fetch = async (input) => {
  throw new Error(`A test tried a real network request to ${String(input)}.`);
};

// The Worker writes one JSON log line for each event. Set IMG_PROXY_TEST_LOGS=1 to see them.
if (process.env.IMG_PROXY_TEST_LOGS !== "1") {
  console.log = () => {};
  console.error = () => {};
}

/** A clock that the test moves. */
export function clock(start = T0) {
  let now = start;
  return { now: () => now, advance: (ms) => (now += ms), set: (ms) => (now = ms) };
}

/** A fake Cache API that honors max-age with the test clock. */
export function fakeCache(clk) {
  const store = new Map();
  return {
    store,
    puts: [],
    async match(request) {
      const entry = store.get(request.url);
      if (!entry) return undefined;
      if (clk.now() >= entry.expires) {
        store.delete(request.url);
        return undefined;
      }
      return new Response(entry.body, { status: entry.status, headers: entry.headers });
    },
    async put(request, response) {
      const control = response.headers.get("Cache-Control") ?? "";
      const maxAge = Number(/max-age=(\d+)/.exec(control)?.[1] ?? "0");
      const body = await response.arrayBuffer();
      this.puts.push({ url: request.url, status: response.status, maxAge });
      store.set(request.url, {
        body,
        status: response.status,
        headers: new Headers(response.headers),
        expires: clk.now() + maxAge * 1000,
      });
    },
  };
}

/**
 * A mock R2 bucket with the subset of the R2 binding API that the Worker uses: get, head and put.
 * Each call goes to ops (in order) and to the shared log when the test gives one.
 * fail = { get, head, put } makes that operation throw.
 */
export function fakeR2(sharedLog = null) {
  const objects = new Map();
  const ops = [];
  const fail = { get: false, head: false, put: false };
  const note = (op, key) => {
    ops.push({ op, key });
    sharedLog?.push(`r2.${op}`);
  };
  const meta = (key, entry) => ({
    key,
    size: entry.bytes.byteLength,
    httpMetadata: { ...entry.httpMetadata },
  });
  return {
    objects,
    ops,
    fail,
    puts: () => ops.filter((o) => o.op === "put"),
    async get(key) {
      note("get", key);
      if (fail.get) throw new Error("R2 get failed.");
      const entry = objects.get(key);
      if (!entry) return null;
      const body = new Response(entry.bytes.slice(0)).body;
      return { ...meta(key, entry), body, arrayBuffer: async () => entry.bytes.slice(0) };
    },
    async head(key) {
      note("head", key);
      if (fail.head) throw new Error("R2 head failed.");
      const entry = objects.get(key);
      return entry ? meta(key, entry) : null;
    },
    async put(key, value, options = {}) {
      note("put", key);
      if (fail.put) throw new Error("R2 put failed.");
      const bytes = value instanceof ArrayBuffer ? value.slice(0) : new Uint8Array(value).buffer;
      objects.set(key, { bytes, httpMetadata: { ...(options.httpMetadata ?? {}) } });
      return meta(key, objects.get(key));
    },
  };
}

/** A mock origin. Each call is recorded. reply(url, init) returns a Response or throws. */
export function mockOrigin(reply) {
  const calls = [];
  const fn = async (url, init) => {
    calls.push({ url: String(url), init });
    return reply(String(url), init);
  };
  fn.calls = calls;
  return fn;
}

export function jpeg(bytes = 1000) {
  return new Response(new Uint8Array(bytes).fill(0xff), {
    status: 200,
    headers: { "Content-Type": "image/jpeg", "Content-Length": String(bytes) },
  });
}

/** An adapter that gives node:sqlite the exec() form of the Durable Object SQL API. */
export function sqlStorage() {
  const db = new DatabaseSync(":memory:");
  return {
    db,
    exec(query, ...bindings) {
      const statement = db.prepare(query);
      const rows = statement.columns().length > 0 ? statement.all(...bindings) : (statement.run(...bindings), []);
      return { toArray: () => rows.map((r) => ({ ...r })), one: () => ({ ...rows[0] }) };
    },
  };
}

/** A breaker client over a real BreakerCore in memory. */
export function memoryBreaker(clk) {
  const core = new BreakerCore(sqlStorage());
  const reports = [];
  return {
    core,
    reports,
    client: {
      status: async () => ({ ...core.status(clk.now()), agent: core.agentStatus(clk.now(), agentLimit(ENV)) }),
      agentRequest: async () => core.agentRequest(clk.now(), agentLimit(ENV)),
      report: async (entry) => {
        reports.push(entry);
        return core.report(entry, clk.now());
      },
      reset: async () => core.reset(clk.now()),
      testAlert: async () => {
        core.queueTestAlert(clk.now());
        return { queued: true };
      },
    },
  };
}

/** A context object that collects waitUntil promises. */
export function context() {
  const tasks = [];
  return { tasks, waitUntil: (p) => tasks.push(p), settle: () => Promise.all(tasks.splice(0)) };
}

/** Return a signed proxy URL, as the app makes it. */
export async function signedUrl(size, path, expirySeconds, purpose = "view") {
  const key = await importKey(KEY);
  const sig = await urlSignature(key, purpose, size, path, expirySeconds);
  return `https://img.scoutguide.net/r/${size}${path}?e=${expirySeconds}&s=${sig}`;
}

export async function adminUrl(action, expirySeconds) {
  const key = await importKey(KEY);
  const sig = await urlSignature(key, "admin", "-", `/admin/${action}`, expirySeconds);
  return `https://img.scoutguide.net/admin/${action}?e=${expirySeconds}&s=${sig}`;
}
