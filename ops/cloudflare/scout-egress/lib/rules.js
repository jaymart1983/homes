// Target rules of the relay Worker: the deny list in code, the host allowlist and the URL form.
// The Python egress client runs the same checks first (scout/scout/egress/http.py). These rules are a second guard.

// Keep this list equal to EGRESS_DENIED_DOMAINS in scout/scout/egress/deny.py. A test compares the two lists.
// No setting can change this list. Each subdomain is denied too.
export const DENIED_DOMAINS = new Set([
  "redfin.com",
  "zillow.com",
  "realtor.com",
  "homes.com",
  "trulia.com",
  "cdn-redfin.com",
  "rdcpix.com",
  "zillowstatic.com",
  "truliacdn.com",
  "move.com",
  "accela.com",
]);

const MAX_TARGET_LENGTH = 8192;
// Space, control characters and the backslash. The URL parser treats them in special ways.
const BAD_CHARS_RE = /[\s\u0000-\u001f\u007f\\]/;
const IPV4_RE = /^\d{1,3}(\.\d{1,3}){3}$/;

function normalizeHost(host) {
  return String(host ?? "")
    .trim()
    .toLowerCase()
    .replace(/\.+$/, "");
}

/** Return true when the host is a denied domain or a subdomain of one. */
export function isDenied(host) {
  const parts = normalizeHost(host).split(".");
  for (let i = 0; i < parts.length; i += 1) {
    if (DENIED_DOMAINS.has(parts.slice(i).join("."))) return true;
  }
  return false;
}

/** Parse the ALLOWED_HOSTS value (host names separated by commas). A denied host is dropped. */
export function parseAllowedHosts(text) {
  const hosts = new Set();
  for (const part of String(text ?? "").split(",")) {
    const host = normalizeHost(part);
    if (host && !isDenied(host)) hosts.add(host);
  }
  return hosts;
}

/**
 * Check one target URL. Return { ok: true, url, host } or { ok: false, reason }.
 * The reason is bad_target, denied_host or not_allowed.
 */
export function checkTarget(target, allowed, relayHost) {
  if (typeof target !== "string" || target.length === 0 || target.length > MAX_TARGET_LENGTH) {
    return { ok: false, reason: "bad_target" };
  }
  if (BAD_CHARS_RE.test(target) || !target.startsWith("https://")) return { ok: false, reason: "bad_target" };
  let url;
  try {
    url = new URL(target);
  } catch {
    return { ok: false, reason: "bad_target" };
  }
  const host = normalizeHost(url.hostname);
  if (url.protocol !== "https:" || url.username || url.password || url.port !== "") {
    return { ok: false, reason: "bad_target" };
  }
  if (!host || host.startsWith("[") || IPV4_RE.test(host)) return { ok: false, reason: "bad_target" };
  if (isDenied(host)) return { ok: false, reason: "denied_host" };
  // The relay never calls itself.
  if (host === normalizeHost(relayHost)) return { ok: false, reason: "bad_target" };
  if (!allowed.has(host)) return { ok: false, reason: "not_allowed" };
  return { ok: true, url: url.href, host };
}

// The relay does not forward these request headers. The runtime sets host and content-length again.
// The address headers can carry the home address. The Cloudflare headers describe the caller.
const DROP_REQUEST = new Set([
  "host",
  "content-length",
  "connection",
  "keep-alive",
  "te",
  "trailer",
  "transfer-encoding",
  "upgrade",
  "cookie",
  "cookie2",
  "proxy-authorization",
  "proxy-connection",
  "x-forwarded-for",
  "x-forwarded-host",
  "x-forwarded-proto",
  "x-real-ip",
  "true-client-ip",
  "forwarded",
  "via",
  "cdn-loop",
]);

/** Return the headers to send to the target. */
export function forwardHeaders(incoming) {
  const out = new Headers();
  for (const [name, value] of incoming) {
    const lower = name.toLowerCase();
    if (DROP_REQUEST.has(lower) || lower.startsWith("cf-") || lower.startsWith("x-scout-relay")) continue;
    out.append(lower, value);
  }
  return out;
}

/** Return the headers of the relay answer: the target headers with no cookie, plus the relay state "ok". */
export function responseHeaders(upstream) {
  const out = new Headers();
  for (const [name, value] of upstream) {
    const lower = name.toLowerCase();
    if (lower === "set-cookie" || lower === "set-cookie2" || lower.startsWith("x-scout-relay")) continue;
    out.append(lower, value);
  }
  out.set("x-scout-relay", "ok");
  return out;
}
