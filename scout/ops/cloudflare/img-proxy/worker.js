// Photo Worker scout-img-proxy on img.scoutguide.net (subsystem-listings.md section 7.1, PLAN.md rows L10
// and L10b). The R2 binding PHOTOS holds the kept photos. lib/handler.js has the R2 rules.
// The breaker object also counts the agent photo requests of each day (row AG-5).
// The route /m/ serves remote images of mail messages (row M6). lib/mail.js has its rules.
//
// Do not run this Worker with a plain "wrangler dev". The local runtime fetches from the image host
// with the home IP address (E-14). Test with the mock origin in test/ only. The deploy steps are in
// scout/ops/runbooks/img-proxy.md.

import { sendAlert } from "./lib/alert.js";
import { BreakerCore, agentLimit } from "./lib/breaker.js";
import { createHandler } from "./lib/handler.js";

const BREAKER_ORIGIN = "https://breaker.internal";

/** Return a client for the one global breaker object. The calls use the Durable Object fetch interface. */
export function breakerClient(env) {
  const stub = env.BREAKER.get(env.BREAKER.idFromName("global"));
  async function call(path, body) {
    const init = body === undefined ? { method: "GET" } : { method: "POST", body: JSON.stringify(body) };
    const response = await stub.fetch(`${BREAKER_ORIGIN}${path}`, init);
    if (!response.ok) throw new Error(`The breaker gave HTTP ${response.status}.`);
    return response.json();
  }
  return {
    status: () => call("/status"),
    report: (entry) => call("/report", entry),
    reset: () => call("/reset", {}),
    testAlert: () => call("/test-alert", {}),
    agentRequest: () => call("/agent-request", {}),
  };
}

/** Durable Object with SQLite storage. One object ("global") holds the breaker state. */
export class ProxyBreaker {
  constructor(state, env, deps = {}) {
    this.state = state;
    this.env = env;
    this.fetchFn = deps.fetch ?? ((...args) => fetch(...args));
    this.now = deps.now ?? (() => Date.now());
    this.core = new BreakerCore(state.storage.sql);
  }

  async fetch(request) {
    const { pathname } = new URL(request.url);
    const now = this.now();
    let result;
    if (pathname === "/status" && request.method === "GET") {
      result = this.core.status(now);
      result.agent = this.core.agentStatus(now, agentLimit(this.env));
    } else if (pathname === "/agent-request" && request.method === "POST") {
      // AG-5: count one agent photo request. The answer says if the request is inside the daily limit.
      result = this.core.agentRequest(now, agentLimit(this.env));
    } else if (pathname === "/report" && request.method === "POST") {
      result = this.core.report(await request.json(), now);
      if (result.tripped) await this.state.storage.setAlarm(now);
    } else if (pathname === "/reset" && request.method === "POST") {
      result = this.core.reset(now);
    } else if (pathname === "/test-alert" && request.method === "POST") {
      this.core.queueTestAlert(now);
      await this.state.storage.setAlarm(now);
      result = { queued: true };
    } else {
      return new Response("Not found.\n", { status: 404 });
    }
    return Response.json(result);
  }

  async alarm() {
    const alert = this.core.pendingAlert();
    if (alert === null) return;
    const now = this.now();
    if (await sendAlert(this.env, alert, this.fetchFn, now)) {
      this.core.alertSent();
      return;
    }
    const next = this.core.alertFailed(now);
    if (next !== null) await this.state.storage.setAlarm(next);
  }
}

const handler = createHandler({
  fetch: (...args) => fetch(...args),
  // caches.default exists only in the Workers runtime. The handler reads it on first use.
  cache: {
    match: (key) => caches.default.match(key),
    put: (key, response) => caches.default.put(key, response),
  },
  breaker: breakerClient,
  now: () => Date.now(),
});

export default { fetch: handler };
