// Request handler of the photo Worker scout-img-proxy (subsystem-listings.md section 7.1).
//
// Rules:
// - The Worker serves only signed URLs: /r/<size>/photo/...?e=<expiry>&s=<signature>.
// - A wrong signature, a past expiry or a path outside /photo/ gives 403. The Worker then sends no fetch.
// - The Worker builds the source URL on ssl.cdn-redfin.com only. It forwards no client header.
// - The cache key is the size and the path, without e and s.
// - The Worker caches a 200 image for 30 days. It caches 403, 404 and 410 for 5 minutes. It caches nothing else.
// - The block breaker can stop origin fetches. Cache hits still work during the pause.
//
// Dependencies come in through deps, so that the tests can use a mock origin and a fake cache.

import { importKey, verifyUrl } from "./signing.js";
import { SIZES, groupKey, isPhotoPath, parseRoute, shortHash, sourceUrl } from "./route.js";

export const IMAGE_MAX_AGE = 2_592_000; // 30 days
export const ERROR_MAX_AGE = 300; // 5 minutes
// The app signs URLs for 7 days and rounds the expiry up to the next day. 9 days leaves a margin.
export const MAX_EXPIRY_SECONDS = 9 * 24 * 60 * 60;
export const ADMIN_MAX_EXPIRY_SECONDS = 15 * 60;
export const ORIGIN_TIMEOUT_MS = 15_000;
export const MAX_IMAGE_BYTES = 15 * 1024 * 1024;
// The Worker asks the breaker for its status at most once in this time for each isolate.
export const STATUS_MEMO_MS = 10_000;

const IMAGE_TYPES = new Set(["image/jpeg", "image/png", "image/webp", "image/avif", "image/gif"]);
const CACHED_ERRORS = new Set([403, 404, 410]);

const BASE_HEADERS = {
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "no-referrer",
  "Content-Security-Policy": "default-src 'none'; sandbox",
  // AI clients show the photos in their own pages. Thus the policy allows a cross-origin load.
  "Cross-Origin-Resource-Policy": "cross-origin",
};

function textResponse(status, text, extra = {}) {
  return new Response(`${text}\n`, {
    status,
    headers: { ...BASE_HEADERS, "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store", ...extra },
  });
}

function jsonResponse(status, value) {
  return new Response(JSON.stringify(value), {
    status,
    headers: { ...BASE_HEADERS, "Content-Type": "application/json", "Cache-Control": "no-store" },
  });
}

function withCacheHeader(response, value, method) {
  const headers = new Headers(response.headers);
  headers.set("X-Scout-Cache", value);
  return new Response(method === "HEAD" ? null : response.body, { status: response.status, headers });
}

function log(event, fields = {}) {
  // The log line has no signature and no key. The path is a source photo path, not a secret.
  console.log(JSON.stringify({ event, ...fields }));
}

/** Check the expiry text. Return the reason of a refusal, or null when the expiry is good. */
function expiryProblem(text, nowSeconds, maxAhead) {
  if (typeof text !== "string" || !/^[0-9]{1,12}$/.test(text)) return "expiry_format";
  const expiry = Number(text);
  if (expiry <= nowSeconds) return "expired";
  if (expiry > nowSeconds + maxAhead) return "expiry_too_far";
  return null;
}

/**
 * Make the fetch handler.
 * deps = { fetch, cache, breaker(env), now() } where breaker(env) returns { status(), report(r), reset(), testAlert() }.
 */
export function createHandler(deps) {
  const memo = { checkedAt: -Infinity, openUntil: 0 };

  async function breakerOpen(env, now) {
    if (memo.openUntil > now) return true;
    if (now - memo.checkedAt < STATUS_MEMO_MS) return false;
    try {
      const status = await deps.breaker(env).status();
      memo.checkedAt = now;
      memo.openUntil = status.openUntil;
      return status.open;
    } catch (error) {
      // Fail closed. No origin fetch when the breaker cannot answer.
      log("breaker_error", { error: String(error?.name ?? "error") });
      return true;
    }
  }

  function report(env, ctx, entry, now) {
    const task = (async () => {
      try {
        const result = await deps.breaker(env).report(entry);
        if (result?.status) {
          memo.checkedAt = now;
          memo.openUntil = result.status.openUntil;
        }
        if (result?.tripped) log("breaker_tripped", { open_until: result.status.openUntil });
      } catch (error) {
        log("breaker_error", { error: String(error?.name ?? "error") });
      }
    })();
    ctx.waitUntil(task);
    return task;
  }

  async function handlePhoto(request, env, ctx, route) {
    const nowMs = deps.now();
    const { size, path } = route;
    if (!SIZES.has(size) || !isPhotoPath(path)) {
      log("refused", { reason: "path" });
      return textResponse(403, "The path is not a signed photo path.");
    }
    const problem = expiryProblem(route.expiry, Math.floor(nowMs / 1000), MAX_EXPIRY_SECONDS);
    if (problem) {
      log("refused", { reason: problem });
      return textResponse(403, "The URL expired or its expiry is not valid.");
    }
    const key = await importKey(env.SIGNING_KEY);
    if (key === null) {
      log("config_error", { reason: "SIGNING_KEY is not set or too short." });
      return textResponse(500, "The Worker has no signing key.");
    }
    if (!(await verifyUrl(key, "view", size, path, route.expiry, route.signature))) {
      log("refused", { reason: "signature" });
      return textResponse(403, "The signature is not correct.");
    }

    const cacheKey = new Request(new URL(`/k/${size}${path}`, request.url).toString(), { method: "GET" });
    const hit = await deps.cache.match(cacheKey);
    if (hit) return withCacheHeader(hit, "hit", request.method);

    if (await breakerOpen(env, nowMs)) {
      const retry = Math.max(1, Math.ceil((memo.openUntil - nowMs) / 1000));
      return textResponse(503, "Origin fetches are paused. Only cached photos are available.", {
        "Retry-After": String(Number.isFinite(retry) ? Math.min(retry, 3600) : 3600),
        "X-Scout-Cache": "miss",
        "X-Scout-Origin": "paused",
      });
    }

    const target = sourceUrl(path);
    if (target === null) return textResponse(403, "The path is not a signed photo path.");
    const entry = { hash: await shortHash(`${size}${path}`), group: groupKey(path), status: 0 };
    let origin;
    try {
      // A new init object: no client header, no cookie and no referrer go to the image host.
      origin = await deps.fetch(target, {
        method: "GET",
        headers: { Accept: "image/avif,image/webp,image/jpeg,image/*;q=0.8" },
        redirect: "manual",
        signal: AbortSignal.timeout(ORIGIN_TIMEOUT_MS),
      });
    } catch (error) {
      report(env, ctx, entry, nowMs);
      log("origin_error", { error: String(error?.name ?? "error") });
      return textResponse(502, "The image host did not answer.", { "X-Scout-Cache": "miss" });
    }
    entry.status = origin.status;
    report(env, ctx, entry, nowMs);
    log("origin", { status: origin.status, size, path });

    if (origin.status === 200) {
      const type = (origin.headers.get("Content-Type") ?? "").split(";")[0].trim().toLowerCase();
      const length = Number(origin.headers.get("Content-Length") ?? "0");
      if (!IMAGE_TYPES.has(type) || length > MAX_IMAGE_BYTES) {
        await origin.body?.cancel();
        return textResponse(502, "The image host did not send an image.", { "X-Scout-Cache": "miss" });
      }
      const bytes = await origin.arrayBuffer();
      if (bytes.byteLength > MAX_IMAGE_BYTES) {
        return textResponse(502, "The image is too large.", { "X-Scout-Cache": "miss" });
      }
      const headers = {
        ...BASE_HEADERS,
        "Content-Type": type,
        "Content-Length": String(bytes.byteLength),
        "Cache-Control": `public, max-age=${IMAGE_MAX_AGE}, immutable`,
      };
      ctx.waitUntil(deps.cache.put(cacheKey, new Response(bytes, { status: 200, headers })));
      return withCacheHeader(new Response(bytes, { status: 200, headers }), "miss", request.method);
    }

    await origin.body?.cancel();
    if (CACHED_ERRORS.has(origin.status)) {
      const headers = {
        ...BASE_HEADERS,
        "Content-Type": "text/plain; charset=utf-8",
        "Cache-Control": `public, max-age=${ERROR_MAX_AGE}`,
      };
      const text = "The image host has no photo at this path.\n";
      ctx.waitUntil(deps.cache.put(cacheKey, new Response(text, { status: origin.status, headers })));
      return withCacheHeader(new Response(text, { status: origin.status, headers }), "miss", request.method);
    }
    // Redirects, 429 and server errors: no cache entry. The Worker follows no redirect.
    return textResponse(502, "The image host gave an error.", { "X-Scout-Cache": "miss" });
  }

  async function handleAdmin(request, env, route) {
    const nowMs = deps.now();
    const method = route.action === "status" ? "GET" : "POST";
    if (request.method !== method) return textResponse(405, `Use ${method} for this path.`, { Allow: method });
    const problem = expiryProblem(route.expiry, Math.floor(nowMs / 1000), ADMIN_MAX_EXPIRY_SECONDS);
    const key = await importKey(env.SIGNING_KEY);
    if (key === null) return textResponse(500, "The Worker has no signing key.");
    const path = `/admin/${route.action}`;
    if (problem || !(await verifyUrl(key, "admin", "-", path, route.expiry, route.signature))) {
      log("refused", { reason: "admin_signature" });
      return textResponse(403, "The admin URL is not signed or expired.");
    }
    const breaker = deps.breaker(env);
    if (route.action === "reset") {
      memo.checkedAt = -Infinity;
      memo.openUntil = 0;
      log("breaker_reset");
      return jsonResponse(200, await breaker.reset());
    }
    if (route.action === "test-alert") return jsonResponse(202, await breaker.testAlert());
    return jsonResponse(200, await breaker.status());
  }

  return async function fetchHandler(request, env, ctx) {
    const url = new URL(request.url);
    const route = parseRoute(url);
    if (route.kind === "admin") return handleAdmin(request, env, route);
    if (route.kind === "none") return textResponse(404, "Not found.");
    if (request.method !== "GET" && request.method !== "HEAD") {
      return textResponse(405, "Use GET or HEAD.", { Allow: "GET, HEAD" });
    }
    return handlePhoto(request, env, ctx, route);
  };
}
