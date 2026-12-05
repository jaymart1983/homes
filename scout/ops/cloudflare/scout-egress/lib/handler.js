// Request handler of the relay Worker scout-egress (optional part OPT-RELAY, PLAN.md section 13.9).
//
// Order of the checks. A refused request sends nothing to a target:
// 1. Path /v1/fetch and a known method.
// 2. The key and the host allowlist exist.
// 3. The target header and the signature header exist.
// 4. The time header is inside 60 seconds of the Worker clock.
// 5. The body is not larger than the limit. A GET or HEAD has no body.
// 6. The signature is correct for the method, the target, the time and the body.
// 7. The target is https on port 443 with a host name, not on the deny list, and on the allowlist.
// Then the Worker sends the request with no redirect and streams the answer back with "x-scout-relay: ok".
//
// Each log line is one JSON object. It holds the host, the method, the status and the time.
// It never holds a path, a query, a header value or the key.

import { checkTarget, forwardHeaders, parseAllowedHosts, responseHeaders } from "./rules.js";
import { importKey, verify } from "./signing.js";

export const RELAY_PATH = "/v1/fetch";
export const MAX_BODY_BYTES = 10 * 1024 * 1024;
export const MAX_SKEW_S = 60;
const METHODS = new Set(["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]);
const NO_BODY = new Set(["GET", "HEAD"]);
const TIME_RE = /^\d{1,12}$/;

function logLine(entry) {
  console.log(JSON.stringify({ worker: "scout-egress", ...entry }));
}

function relayAnswer(state, status, reason) {
  return new Response(JSON.stringify({ error: reason }), {
    status,
    headers: {
      "content-type": "application/json",
      "cache-control": "no-store",
      "x-scout-relay": state,
      "x-scout-relay-reason": reason,
    },
  });
}

function refuse(status, reason, host) {
  logLine(host ? { event: "refused", reason, host } : { event: "refused", reason });
  return relayAnswer("refused", status, reason);
}

/** Read the body with a size limit. Return null when the body is too large. */
async function readBody(request) {
  const declared = Number(request.headers.get("content-length") ?? "0");
  if (Number.isFinite(declared) && declared > MAX_BODY_BYTES) return null;
  if (request.body === null) return new Uint8Array(0);
  const reader = request.body.getReader();
  const chunks = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > MAX_BODY_BYTES) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  const body = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return body;
}

/**
 * Make the fetch handler. deps.fetch sends the request to the target. deps.now gives the time in ms.
 * Tests give a mock fetch and a test clock.
 */
export function createHandler(deps) {
  return async function handle(request, env) {
    const relayUrl = new URL(request.url);
    if (relayUrl.pathname !== RELAY_PATH) return refuse(404, "not_found");
    const method = request.method.toUpperCase();
    if (!METHODS.has(method)) return refuse(405, "bad_method");

    const key = await importKey(env.RELAY_KEY);
    if (key === null) return refuse(503, "no_key");
    const allowed = parseAllowedHosts(env.ALLOWED_HOSTS);
    if (allowed.size === 0) return refuse(503, "no_allowlist");

    const target = request.headers.get("x-scout-relay-target");
    const time = request.headers.get("x-scout-relay-time") ?? "";
    const sig = request.headers.get("x-scout-relay-signature");
    if (!target || !sig) return refuse(401, "no_signature");
    const nowS = Math.floor(deps.now() / 1000);
    if (!TIME_RE.test(time) || Math.abs(nowS - Number(time)) > MAX_SKEW_S) return refuse(401, "stale_time");

    if (NO_BODY.has(method) && Number(request.headers.get("content-length") ?? "0") > 0) {
      return refuse(400, "bad_method");
    }
    const body = await readBody(request);
    if (body === null) return refuse(413, "too_large");
    if (NO_BODY.has(method) && body.length > 0) return refuse(400, "bad_method");

    if (!(await verify(key, method, target, time, body, sig))) return refuse(401, "bad_signature");

    const checked = checkTarget(target, allowed, relayUrl.hostname);
    if (!checked.ok) {
      const status = checked.reason === "bad_target" ? 400 : 403;
      return refuse(status, checked.reason);
    }

    const init = { method, headers: forwardHeaders(request.headers), redirect: "manual" };
    if (!NO_BODY.has(method)) init.body = body;
    const started = deps.now();
    let upstream;
    try {
      upstream = await deps.fetch(checked.url, init);
    } catch (error) {
      // The error text can hold the URL. The log keeps the error name only.
      logLine({ event: "upstream_failed", host: checked.host, method, error: error?.name ?? "Error" });
      return relayAnswer("error", 502, "upstream_failed");
    }
    logLine({ event: "sent", host: checked.host, method, status: upstream.status, ms: deps.now() - started });
    return new Response(upstream.body, {
      status: upstream.status,
      statusText: upstream.statusText,
      headers: responseHeaders(upstream.headers),
    });
  };
}
