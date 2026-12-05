// Breaker rules and the Durable Object glue. The alert goes to a mock app only.

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  ALERT_MAX_ATTEMPTS,
  ALERT_RETRY_MS,
  BreakerCore,
  KNOWN_KEEP_MS,
  PAUSE_MS,
  WINDOW_MS,
} from "../lib/breaker.js";
import { alertSignature, importKey } from "../lib/signing.js";
import { ProxyBreaker, breakerClient } from "../worker.js";
import { ENV, KEY, T0, clock, mockOrigin, sqlStorage } from "./helpers.js";

function core() {
  return new BreakerCore(sqlStorage());
}

function known(b, now, n, groups) {
  for (let i = 0; i < n; i += 1) b.report({ hash: `h${i}`, group: `g${i % groups}`, status: 200 }, now);
}

describe("trip rules", () => {
  test("5 known 403 in 3 groups trip the breaker for 1 hour", () => {
    const b = core();
    known(b, T0, 6, 6);
    const t = T0 + WINDOW_MS + 1000;
    const results = [0, 1, 2, 3, 4].map((i) => b.report({ hash: `h${i}`, group: `g${i % 3}`, status: 403 }, t));
    assert.deepEqual(results.map((r) => r.tripped), [false, false, false, false, true]);
    const s = b.status(t);
    assert.equal(s.open, true);
    assert.equal(s.openUntil, t + PAUSE_MS);
    assert.equal(s.trips, 1);
    assert.equal(s.lastTrip.rule, "known_403");
    assert.equal(b.status(t + PAUSE_MS - 1).open, true);
    assert.equal(b.status(t + PAUSE_MS).open, false);
  });

  test("the gallery of one removed listing does not trip the breaker", () => {
    const b = core();
    known(b, T0, 28, 1);
    const t = T0 + WINDOW_MS + 1000;
    for (let i = 0; i < 28; i += 1) {
      assert.equal(b.report({ hash: `h${i}`, group: "g0", status: 403 }, t).tripped, false);
    }
    assert.equal(b.status(t).open, false);
  });

  test("known 403 among many good responses do not trip the breaker", () => {
    const b = core();
    known(b, T0, 6, 6);
    const t = T0 + 1000;
    // The 6 good responses of the first load are in the window. 5 of 11 is less than half.
    for (let i = 0; i < 5; i += 1) b.report({ hash: `h${i}`, group: `g${i}`, status: 403 }, t);
    assert.equal(b.status(t).open, false);
  });

  test("403 for unknown URLs below the bulk rule do not trip the breaker", () => {
    const b = core();
    for (let i = 0; i < 19; i += 1) b.report({ hash: `u${i}`, group: `g${i}`, status: 403 }, T0);
    assert.equal(b.status(T0).open, false);
  });

  test("20 unknown 403 in 5 groups trip the bulk rule", () => {
    const b = core();
    let last;
    for (let i = 0; i < 20; i += 1) last = b.report({ hash: `u${i}`, group: `g${i % 5}`, status: 403 }, T0);
    assert.equal(last.tripped, true);
    assert.equal(b.status(T0).lastTrip.rule, "bulk_403");
  });

  test("a 429 counts as a block signal for any URL", () => {
    const b = core();
    let last;
    for (let i = 0; i < 5; i += 1) last = b.report({ hash: `u${i}`, group: `g${i}`, status: 429 }, T0);
    assert.equal(last.tripped, true);
    assert.equal(b.status(T0).lastTrip.rule, "known_403");
  });

  test("404 and network errors do not trip the breaker", () => {
    const b = core();
    known(b, T0, 30, 10);
    const t = T0 + WINDOW_MS + 1000;
    for (let i = 0; i < 30; i += 1) b.report({ hash: `h${i}`, group: `g${i % 10}`, status: i % 2 ? 404 : 0 }, t);
    assert.equal(b.status(t).open, false);
  });

  test("outcomes outside the 10-minute window do not count", () => {
    const b = core();
    known(b, T0, 6, 6);
    let t = T0 + WINDOW_MS + 1000;
    for (let i = 0; i < 4; i += 1) b.report({ hash: `h${i}`, group: `g${i}`, status: 403 }, t);
    t += WINDOW_MS + 1;
    assert.equal(b.report({ hash: "h4", group: "g4", status: 403 }, t).tripped, false);
  });

  test("a good response resets the count of consecutive trips", () => {
    const b = core();
    for (let i = 0; i < 5; i += 1) b.report({ hash: `u${i}`, group: `g${i}`, status: 429 }, T0);
    let t = T0 + PAUSE_MS;
    for (let i = 0; i < 5; i += 1) b.report({ hash: `v${i}`, group: `g${i}`, status: 429 }, t);
    assert.equal(b.status(t).consecutiveTrips, 2);
    assert.equal(b.pendingAlert().consecutive_trips, 2);
    t += PAUSE_MS;
    b.report({ hash: "ok", group: "g", status: 200 }, t);
    assert.equal(b.status(t).consecutiveTrips, 0);
    assert.equal(b.status(t).trips, 2);
  });

  test("reset closes the breaker at once", () => {
    const b = core();
    for (let i = 0; i < 5; i += 1) b.report({ hash: `u${i}`, group: `g${i}`, status: 429 }, T0);
    assert.equal(b.status(T0).open, true);
    assert.equal(b.reset(T0 + 1).open, false);
  });

  test("known URLs older than 120 days are removed", () => {
    const b = core();
    b.report({ hash: "old", group: "g", status: 200 }, T0);
    const later = T0 + KNOWN_KEEP_MS + 2 * 86_400_000;
    b.report({ hash: "new", group: "g", status: 200 }, later);
    const hashes = b.rows("SELECT h FROM known ORDER BY h").map((r) => r.h);
    assert.deepEqual(hashes, ["new"]);
  });
});

describe("alert queue", () => {
  test("a trip queues one alert. Delivery clears it. Failures retry 12 times", () => {
    const b = core();
    for (let i = 0; i < 5; i += 1) b.report({ hash: `u${i}`, group: `g${i}`, status: 429 }, T0);
    const alert = b.pendingAlert();
    assert.equal(alert.kind, "photo_proxy.paused");
    assert.equal(alert.trip_id, `trip-${T0}`);
    assert.equal(alert.paused_until, new Date(T0 + PAUSE_MS).toISOString());
    for (let i = 1; i < ALERT_MAX_ATTEMPTS; i += 1) assert.equal(b.alertFailed(T0), T0 + ALERT_RETRY_MS);
    assert.equal(b.alertFailed(T0), null);
    assert.equal(b.pendingAlert(), null);
    b.queueTestAlert(T0);
    b.alertSent();
    assert.equal(b.pendingAlert(), null);
  });
});

describe("Durable Object glue", () => {
  function durable(appReply) {
    const clk = clock();
    const alarms = [];
    const app = mockOrigin(appReply);
    const state = { storage: { sql: sqlStorage(), setAlarm: async (t) => alarms.push(t) } };
    const object = new ProxyBreaker(state, ENV, { fetch: app, now: clk.now });
    const env = {
      BREAKER: {
        idFromName: (name) => name,
        get: () => ({ fetch: (url, init) => object.fetch(new Request(url, init)) }),
      },
    };
    return { clk, alarms, app, object, client: breakerClient(env) };
  }

  test("a trip sets an alarm. The alarm sends one signed alert to the app", async () => {
    const d = durable(() => new Response("ok", { status: 200 }));
    let result;
    for (let i = 0; i < 5; i += 1) result = await d.client.report({ hash: `u${i}`, group: `g${i}`, status: 429 });
    assert.equal(result.tripped, true);
    assert.deepEqual(d.alarms, [T0]);
    assert.equal((await d.client.status()).open, true);

    await d.object.alarm();
    assert.equal(d.app.calls.length, 1);
    const { url, init } = d.app.calls[0];
    assert.equal(url, ENV.ALERT_URL);
    assert.equal(init.method, "POST");
    assert.equal(init.redirect, "manual");
    const timestamp = init.headers["X-Scout-Timestamp"];
    assert.equal(timestamp, String(T0 / 1000));
    const expected = await alertSignature(await importKey(KEY), timestamp, init.body);
    assert.equal(init.headers["X-Scout-Signature"], expected);
    assert.equal(JSON.parse(init.body).kind, "photo_proxy.paused");
    assert.equal(d.object.core.pendingAlert(), null);
    await d.object.alarm();
    assert.equal(d.app.calls.length, 1);
  });

  test("a failed delivery sets a new alarm 5 minutes later", async () => {
    const d = durable(() => new Response("down", { status: 502 }));
    await d.client.testAlert();
    await d.object.alarm();
    assert.deepEqual(d.alarms, [T0, T0 + ALERT_RETRY_MS]);
    assert.equal(d.object.core.pendingAlert().kind, "photo_proxy.test");
  });

  test("no alert leaves when ALERT_URL is not https", async () => {
    const d = durable(() => new Response("ok"));
    d.object.env = { ...ENV, ALERT_URL: "http://app.example.test/alert" };
    await d.client.testAlert();
    await d.object.alarm();
    assert.equal(d.app.calls.length, 0);
  });

  test("the object refuses unknown paths", async () => {
    const d = durable(() => new Response("ok"));
    const r = await d.object.fetch(new Request("https://breaker.internal/other", { method: "POST" }));
    assert.equal(r.status, 404);
    assert.equal((await d.client.reset()).open, false);
  });
});
