// Mail image route of the photo Worker (PLAN.md row M6, subsystem-mail.md section 11).
//
// URL form: /m/<base64url of the image address>?e=<expiry>&s=<signature>
// The signature has the purpose "mail", the size "-" and the path "/m/<base64url>".
// scout/scout/api/content.py makes these URLs. scout/scout/mail/sanitize.py has the same address rules.
//
// Rules:
// - A wrong signature or a past expiry gives 403. The Worker then sends no fetch.
// - The image address must use http or https, a DNS name with a dot and the default port.
//   No IP address, no user name, no listing portal, no portal image host and no zone of the owner.
// - The fetch carries no client header, no cookie and no referrer. The sender sees a Cloudflare address.
// - The Worker follows 3 redirects at most. Each hop must pass the address rules.
// - Only a raster image of 10 MB or less passes. SVG is refused. No response header of the image host
//   passes, so no Set-Cookie header reaches the browser.
// - This route does not use the block breaker and the R2 bucket. They belong to the listing photos.

import { importKey, verifyUrl } from "./signing.js";

export const MAIL_PURPOSE = "mail";
export const MAIL_PREFIX = "/m/";
export const MAIL_MAX_EXPIRY_SECONDS = 3 * 60 * 60;
export const MAIL_MAX_IMAGE_BYTES = 10 * 1024 * 1024;
export const MAIL_MAX_URL_CHARS = 2000;
export const MAIL_MAX_REDIRECTS = 3;
export const MAIL_TIMEOUT_MS = 10_000;
export const MAIL_MAX_AGE = 3600;

const RASTER_TYPES = new Set(["image/jpeg", "image/png", "image/gif", "image/webp", "image/avif"]);
// The deny list of scout/scout/egress/deny.py, plus the zones of the owner.
const DENIED_ZONES = [
  "redfin.com", "zillow.com", "realtor.com", "homes.com", "trulia.com",
  "cdn-redfin.com", "rdcpix.com", "zillowstatic.com",
  "scoutguide.net", "iamjason.net",
];
const DENIED_SUFFIXES = [".local", ".localhost", ".internal", ".lan", ".arpa", ".test"];
const HOST_RE = /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$/;

const HEADERS = {
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "no-referrer",
  "Content-Security-Policy": "default-src 'none'; sandbox",
  // The mail frame has an opaque origin. Thus the policy allows a cross-origin load.
  "Cross-Origin-Resource-Policy": "cross-origin",
};

function text(status, message, extra = {}) {
  return new Response(`${message}\n`, {
    status,
    headers: { ...HEADERS, "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store", ...extra },
  });
}

/** Decode base64url text to a string. Return null when the text is not valid base64url or not UTF-8. */
export function decodeTarget(encoded) {
  if (typeof encoded !== "string" || !/^[A-Za-z0-9_-]{8,2800}$/.test(encoded)) return null;
  try {
    const raw = atob(encoded.replaceAll("-", "+").replaceAll("_", "/") + "=".repeat((4 - (encoded.length % 4)) % 4));
    const bytes = Uint8Array.from(raw, (c) => c.charCodeAt(0));
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    return null;
  }
}

/** Return the parsed image address when the Worker can fetch it. Else return null. */
export function mailTarget(address) {
  if (typeof address !== "string" || address.length === 0 || address.length > MAIL_MAX_URL_CHARS) return null;
  // No control character, no space and no backslash. A URL parser changes some of them without a notice.
  if (/[\u0000- \u007f-\u009f\\]/.test(address)) return null;
  let url;
  try {
    url = new URL(address);
  } catch {
    return null;
  }
  if (url.protocol !== "https:" && url.protocol !== "http:") return null;
  if (url.username || url.password || url.port) return null;
  const host = url.hostname.toLowerCase().replace(/\.$/, "");
  if (host.length > 253 || !HOST_RE.test(host)) return null;
  if (DENIED_ZONES.some((zone) => host === zone || host.endsWith(`.${zone}`))) return null;
  if (DENIED_SUFFIXES.some((suffix) => host.endsWith(suffix))) return null;
  url.hash = "";
  return url;
}

function imageType(value) {
  const type = (value ?? "").split(";")[0].trim().toLowerCase();
  return RASTER_TYPES.has(type) ? type : null;
}

/** Read the body up to the limit. Return null when the body is larger. */
async function readLimited(response, limit) {
  if (!response.body) return new Uint8Array(0);
  const reader = response.body.getReader();
  const chunks = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > limit) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  const out = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return out;
}

/** Return true when the path is a mail image path. */
export function isMailPath(pathname) {
  return pathname.startsWith(MAIL_PREFIX);
}

/**
 * Make the handler of the mail image route. deps = { fetch, now() }.
 * The log line has no image address, because the address can identify the person and the message.
 */
export function createMailHandler(deps) {
  const log = (event, fields = {}) => console.log(JSON.stringify({ event, route: "mail", ...fields }));

  return async function handleMail(request, env) {
    if (request.method !== "GET" && request.method !== "HEAD") {
      return text(405, "Use GET or HEAD.", { Allow: "GET, HEAD" });
    }
    const url = new URL(request.url);
    const expiry = url.searchParams.get("e");
    const signature = url.searchParams.get("s");
    const nowSeconds = Math.floor(deps.now() / 1000);
    if (typeof expiry !== "string" || !/^[0-9]{1,12}$/.test(expiry)) return text(403, "The URL has no valid expiry.");
    if (Number(expiry) <= nowSeconds || Number(expiry) > nowSeconds + MAIL_MAX_EXPIRY_SECONDS) {
      log("refused", { reason: "expiry" });
      return text(403, "The URL expired or its expiry is not valid.");
    }
    const key = await importKey(env.SIGNING_KEY);
    if (key === null) {
      log("config_error", { reason: "SIGNING_KEY is not set or too short." });
      return text(500, "The Worker has no signing key.");
    }
    if (!(await verifyUrl(key, MAIL_PURPOSE, "-", url.pathname, expiry, signature))) {
      log("refused", { reason: "signature" });
      return text(403, "The signature is not correct.");
    }
    let target = mailTarget(decodeTarget(url.pathname.slice(MAIL_PREFIX.length)));
    if (target === null) {
      log("refused", { reason: "address" });
      return text(403, "The image address is not allowed.");
    }

    let origin = null;
    for (let hop = 0; hop <= MAIL_MAX_REDIRECTS; hop += 1) {
      try {
        // A new init object: no client header, no cookie and no referrer go to the image host.
        origin = await deps.fetch(target.toString(), {
          method: "GET",
          headers: { Accept: "image/avif,image/webp,image/png,image/jpeg,image/gif" },
          redirect: "manual",
          signal: AbortSignal.timeout(MAIL_TIMEOUT_MS),
        });
      } catch (error) {
        log("origin_error", { error: String(error?.name ?? "error") });
        return text(502, "The image host did not answer.");
      }
      if (origin.status < 300 || origin.status >= 400) break;
      const location = origin.headers.get("Location");
      await origin.body?.cancel();
      let next = null;
      try {
        next = location ? mailTarget(new URL(location, target).toString()) : null;
      } catch {
        next = null;
      }
      if (next === null || hop === MAIL_MAX_REDIRECTS) {
        log("refused", { reason: "redirect" });
        return text(502, "The image host sent a redirect that is not allowed.");
      }
      target = next;
      origin = null;
    }
    if (origin === null || origin.status !== 200) {
      await origin?.body?.cancel();
      log("origin", { status: origin?.status ?? 0 });
      return text(origin?.status === 404 || origin?.status === 410 ? 404 : 502, "The image host has no image.");
    }
    const type = imageType(origin.headers.get("Content-Type"));
    const declared = Number(origin.headers.get("Content-Length") ?? "0");
    if (type === null || declared > MAIL_MAX_IMAGE_BYTES) {
      await origin.body?.cancel();
      log("refused", { reason: type === null ? "type" : "size" });
      return text(415, "The file is not a raster image of 10 MB or less.");
    }
    const bytes = await readLimited(origin, MAIL_MAX_IMAGE_BYTES);
    if (bytes === null) {
      log("refused", { reason: "size" });
      return text(415, "The file is not a raster image of 10 MB or less.");
    }
    log("origin", { status: 200, bytes: bytes.byteLength });
    return new Response(request.method === "HEAD" ? null : bytes, {
      status: 200,
      headers: {
        ...HEADERS,
        "Content-Type": type,
        "Content-Length": String(bytes.byteLength),
        "Cache-Control": `private, max-age=${MAIL_MAX_AGE}`,
      },
    });
  };
}
