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
// R2 copy (PLAN.md row L10b, research/photo-strategy.md 8.1 with fix 1):
// - The binding PHOTOS is the private R2 bucket scout-photos. The R2 key is "<size><path>".
// - The app signs a "keep" URL only for a listing that it keeps: a favorite, a candidate or the photo filter set.
// - Each request reads R2 first. A request without "keep" then reads the cache, then the origin.
//   It writes nothing to R2.
// - A "keep" request reads R2, then the cache, then the origin. It writes the image to R2.
//   A cache hit thus fills R2 with no request to the image host (fix 1).
// - Each "keep" response has the header X-Scout-Kept: stored, exists, none, failed or no_bucket.
//
// Agent URLs (PLAN.md row AG-5, subsystem-ai-agents.md section 4.3 step 7):
// - An agent URL has the flag a=1 and the purpose "agent" in its signature. The flag selects the purpose.
//   A URL with the flag and a view or keep signature gives 403. An agent signature without the flag gives 403.
// - The Worker counts each agent request with a correct signature in the breaker object.
//   It refuses each agent request after 2,500 in one UTC day with 429. UI requests are not counted.
// - An agent request reads R2, then the cache, then the origin. It never writes R2.
//
// Dependencies come in through deps, so that the tests can use a mock origin and a fake cache.
// The R2 binding comes in through env.PHOTOS. The tests give a mock bucket.

import { importKey, verifyUrl } from "./signing.js";
import { createMailHandler, isMailPath } from "./mail.js";
import { SIZES, groupKey, isPhotoPath, parseRoute, shortHash, sourceUrl } from "./route.js";

export const IMAGE_MAX_AGE = 2_592_000; // 30 days
export const ERROR_MAX_AGE = 300; // 5 minutes
// The app signs URLs for 7 days and rounds the expiry up to the next day. 9 days leaves a margin.
export const MAX_EXPIRY_SECONDS = 9 * 24 * 60 * 60;
export const ADMIN_MAX_EXPIRY_SECONDS = 15 * 60;
// An agent URL expires with the lease (3 hours or less) or after 6 hours (get_listing_photos). 7 hours leaves a margin.
export const AGENT_MAX_EXPIRY_SECONDS = 7 * 60 * 60;
export const ORIGIN_TIMEOUT_MS = 15_000;
export const MAX_IMAGE_BYTES = 15 * 1024 * 1024;
// The Worker asks the breaker for its status at most once in this time for each isolate.
export const STATUS_MEMO_MS = 10_000;

// Values of the response header X-Scout-Kept.
export const KEPT = Object.freeze({
  STORED: "stored", // The Worker wrote the image to R2 in this request.
  EXISTS: "exists", // R2 had the image before this request.
  NONE: "none", // The answer is not an image. Nothing to keep.
  FAILED: "failed", // The R2 write failed. The Worker still served the image.
  NO_BUCKET: "no_bucket", // The Worker has no R2 binding.
});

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

function withCacheHeader(response, value, method, kept = null) {
  const headers = new Headers(response.headers);
  headers.set("X-Scout-Cache", value);
  if (kept !== null) headers.set("X-Scout-Kept", kept);
  return new Response(method === "HEAD" ? null : response.body, { status: response.status, headers });
}

function imageHeaders(type, length) {
  return {
    ...BASE_HEADERS,
    "Content-Type": type,
    "Content-Length": String(length),
    "Cache-Control": `public, max-age=${IMAGE_MAX_AGE}, immutable`,
  };
}

/** Return the image type of a content type text, or null when the type is not an allowed image type. */
function imageType(text) {
  const type = (text ?? "").split(";")[0].trim().toLowerCase();
  return IMAGE_TYPES.has(type) ? type : null;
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
 * Read one object from R2. Return null on a miss, on an error and when the stored type is not an image.
 * An R2 error does not stop the request. The request then reads the cache and the origin.
 * A HEAD request reads only the metadata of the object.
 */
async function readR2(bucket, key, method) {
  if (bucket === null) return null;
  let object;
  try {
    object = method === "HEAD" ? await bucket.head(key) : await bucket.get(key);
  } catch (error) {
    log("r2_error", { op: "read", error: String(error?.name ?? "error") });
    return null;
  }
  if (!object) return null;
  const type = imageType(object.httpMetadata?.contentType);
  if (type === null || !(object.size > 0) || object.size > MAX_IMAGE_BYTES) {
    await object.body?.cancel?.();
    log("r2_error", { op: "read", error: "not_an_image" });
    return null;
  }
  return {
    respond(kept) {
      const headers = new Headers(imageHeaders(type, object.size));
      headers.set("X-Scout-Cache", "r2");
      if (kept !== null) headers.set("X-Scout-Kept", kept);
      return new Response(method === "HEAD" ? null : object.body, { status: 200, headers });
    },
  };
}

/** Write one image to R2. Return the value of X-Scout-Kept. An R2 error does not stop the response. */
async function writeR2(bucket, key, bytes, type) {
  if (bucket === null) return KEPT.NO_BUCKET;
  try {
    await bucket.put(key, bytes, {
      httpMetadata: { contentType: type, cacheControl: `public, max-age=${IMAGE_MAX_AGE}, immutable` },
    });
  } catch (error) {
    log("r2_error", { op: "write", error: String(error?.name ?? "error") });
    return KEPT.FAILED;
  }
  log("r2_stored", { key, bytes: bytes.byteLength });
  return KEPT.STORED;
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

  /**
   * Count one agent request. Return null when the request is inside the daily limit.
   * Else return the refusal. The Worker fails closed: no agent photo when the counter does not answer.
   */
  async function agentRefusal(env, nowMs) {
    let result;
    try {
      result = await deps.breaker(env).agentRequest();
    } catch (error) {
      log("agent_count_error", { error: String(error?.name ?? "error") });
      return textResponse(503, "The agent request counter did not answer.", { "Retry-After": "60" });
    }
    if (result?.allowed === true) return null;
    const wait = Math.ceil((Number(result?.resetAt) - nowMs) / 1000);
    log("agent_limit", { count: result?.count, limit: result?.limit });
    return textResponse(429, "The agent photo limit of the day is reached.", {
      "Retry-After": String(Number.isFinite(wait) ? Math.min(Math.max(wait, 1), 86_400) : 3600),
      "X-Scout-Agent": "limit",
    });
  }

  async function handlePhoto(request, env, ctx, route) {
    const nowMs = deps.now();
    const { size, path } = route;
    if (!SIZES.has(size) || !isPhotoPath(path)) {
      log("refused", { reason: "path" });
      return textResponse(403, "The path is not a signed photo path.");
    }
    const agent = route.agent === "1";
    if (route.agent !== null && route.agent !== undefined && !agent) {
      log("refused", { reason: "agent_flag" });
      return textResponse(403, "The agent flag is not valid.");
    }
    const maxAhead = agent ? AGENT_MAX_EXPIRY_SECONDS : MAX_EXPIRY_SECONDS;
    const problem = expiryProblem(route.expiry, Math.floor(nowMs / 1000), maxAhead);
    if (problem) {
      log("refused", { reason: problem });
      return textResponse(403, "The URL expired or its expiry is not valid.");
    }
    const key = await importKey(env.SIGNING_KEY);
    if (key === null) {
      log("config_error", { reason: "SIGNING_KEY is not set or too short." });
      return textResponse(500, "The Worker has no signing key.");
    }
    let keep = false;
    if (agent) {
      // The flag selects the purpose. A view or keep signature with the flag is not correct.
      if (!(await verifyUrl(key, "agent", size, path, route.expiry, route.signature))) {
        log("refused", { reason: "signature" });
        return textResponse(403, "The signature is not correct.");
      }
      const refusal = await agentRefusal(env, nowMs);
      if (refusal !== null) return refusal;
    } else if (!(await verifyUrl(key, "view", size, path, route.expiry, route.signature))) {
      keep = await verifyUrl(key, "keep", size, path, route.expiry, route.signature);
      if (!keep) {
        log("refused", { reason: "signature" });
        return textResponse(403, "The signature is not correct.");
      }
    }

    // 1. R2. A stored copy needs no cache and no origin.
    const bucket = env.PHOTOS ?? null;
    const r2Key = `${size}${path}`;
    if (bucket === null && keep) log("config_error", { reason: "The R2 binding PHOTOS is not set." });
    const stored = await readR2(bucket, r2Key, request.method);
    if (stored !== null) return stored.respond(keep ? KEPT.EXISTS : null);

    // 2. The cache. A keep request copies a cached image to R2 (fix 1).
    const cacheKey = new Request(new URL(`/k/${size}${path}`, request.url).toString(), { method: "GET" });
    const hit = await deps.cache.match(cacheKey);
    if (hit) {
      if (!keep) return withCacheHeader(hit, "hit", request.method);
      const type = hit.status === 200 ? imageType(hit.headers.get("Content-Type")) : null;
      if (type === null) return withCacheHeader(hit, "hit", request.method, KEPT.NONE);
      const bytes = await hit.arrayBuffer();
      const kept = await writeR2(bucket, r2Key, bytes, type);
      const headers = imageHeaders(type, bytes.byteLength);
      return withCacheHeader(new Response(bytes, { status: 200, headers }), "hit", request.method, kept);
    }

    if (await breakerOpen(env, nowMs)) {
      const retry = Math.max(1, Math.ceil((memo.openUntil - nowMs) / 1000));
      return textResponse(503, "Origin fetches are paused. Only cached photos are available.", {
        "Retry-After": String(Number.isFinite(retry) ? Math.min(retry, 3600) : 3600),
        "X-Scout-Cache": "miss",
        "X-Scout-Origin": "paused",
        ...(keep ? { "X-Scout-Kept": KEPT.NONE } : {}),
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
      return textResponse(502, "The image host did not answer.", {
        "X-Scout-Cache": "miss",
        ...(keep ? { "X-Scout-Kept": KEPT.NONE } : {}),
      });
    }
    entry.status = origin.status;
    report(env, ctx, entry, nowMs);
    log("origin", { status: origin.status, size, path });

    const missHeaders = { "X-Scout-Cache": "miss", ...(keep ? { "X-Scout-Kept": KEPT.NONE } : {}) };
    if (origin.status === 200) {
      const type = imageType(origin.headers.get("Content-Type"));
      const length = Number(origin.headers.get("Content-Length") ?? "0");
      if (type === null || length > MAX_IMAGE_BYTES) {
        await origin.body?.cancel();
        return textResponse(502, "The image host did not send an image.", missHeaders);
      }
      const bytes = await origin.arrayBuffer();
      if (bytes.byteLength > MAX_IMAGE_BYTES) {
        return textResponse(502, "The image is too large.", missHeaders);
      }
      const headers = imageHeaders(type, bytes.byteLength);
      ctx.waitUntil(deps.cache.put(cacheKey, new Response(bytes, { status: 200, headers })));
      // Only a keep request writes R2. The write ends before the response, so X-Scout-Kept is true.
      const kept = keep ? await writeR2(bucket, r2Key, bytes, type) : null;
      return withCacheHeader(new Response(bytes, { status: 200, headers }), "miss", request.method, kept);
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
      const kept = keep ? KEPT.NONE : null;
      return withCacheHeader(new Response(text, { status: origin.status, headers }), "miss", request.method, kept);
    }
    // Redirects, 429 and server errors: no cache entry. The Worker follows no redirect.
    // X-Scout-Origin gives the origin status to the keep job. The job slows down on 429.
    return textResponse(502, "The image host gave an error.", { ...missHeaders, "X-Scout-Origin": String(origin.status) });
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

  const handleMail = createMailHandler(deps);

  return async function fetchHandler(request, env, ctx) {
    const url = new URL(request.url);
    // Mail images (row M6): a separate route with the signature purpose "mail".
    if (isMailPath(url.pathname)) return handleMail(request, env);
    const route = parseRoute(url);
    if (route.kind === "admin") return handleAdmin(request, env, route);
    if (route.kind === "none") return textResponse(404, "Not found.");
    if (request.method !== "GET" && request.method !== "HEAD") {
      return textResponse(405, "Use GET or HEAD.", { Allow: "GET, HEAD" });
    }
    return handlePhoto(request, env, ctx, route);
  };
}
