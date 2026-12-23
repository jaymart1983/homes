// Routes and path rules of the photo Worker (subsystem-listings.md section 7.1).
// The Worker accepts only paths that start with /photo/ and builds the source URL on one host only.

export const SOURCE_ORIGIN = "https://ssl.cdn-redfin.com";
export const SOURCE_HOST = "ssl.cdn-redfin.com";
export const SIZES = new Set(["m", "l"]);
export const MAX_PATH_LENGTH = 300;

// Each segment holds only unreserved URL characters. No percent sign, no space and no backslash.
const PATH_RE = /^\/photo(?:\/[A-Za-z0-9._~-]+)+$/;

/** Return true when the path is a safe source photo path. The contract file lists test paths. */
export function isPhotoPath(path) {
  if (typeof path !== "string" || path.length > MAX_PATH_LENGTH || !PATH_RE.test(path)) return false;
  const segments = path.split("/").slice(2);
  return segments.length >= 1 && segments.every((s) => s !== "." && s !== "..");
}

/** Return the source URL for a photo path. Return null when the path or the result is not safe. */
export function sourceUrl(path) {
  if (!isPhotoPath(path)) return null;
  const url = new URL(SOURCE_ORIGIN + path);
  // A second check on the parsed URL. The host and the path must not change in the parse.
  if (url.hostname !== SOURCE_HOST || url.pathname !== path || url.search || url.hash) return null;
  return url.toString();
}

/**
 * Return the photo group of a path: "<data source id>:<MLS id>".
 * All photos of one listing have the same group. The breaker counts groups, so the gallery of one
 * removed listing does not look like a block.
 */
export function groupKey(path) {
  const segments = path.split("/");
  const source = segments[2] ?? "";
  const last = segments[segments.length - 1] ?? "";
  const stem = last.replace(/\.[A-Za-z0-9]+$/, "");
  const name = stem.includes(".") ? stem.slice(stem.lastIndexOf(".") + 1) : stem;
  return `${source}:${name.split("_")[0]}`;
}

/**
 * Parse the request URL.
 * Return { kind: "photo", size, path, expiry, signature, agent }, { kind: "admin", action, expiry, signature }
 * or { kind: "none" }. agent is the text of the query value "a", or null when the URL has no such value.
 * A URL with more than one "a" value gives a text that is not "1".
 */
export function parseRoute(url) {
  const { pathname, searchParams } = url;
  const expiry = searchParams.get("e");
  const signature = searchParams.get("s");
  const flags = searchParams.getAll("a");
  const agent = flags.length === 0 ? null : flags.length === 1 ? flags[0] : "";
  const photo = /^\/r\/([^/]*)(\/.*)$/.exec(pathname);
  if (photo) return { kind: "photo", size: photo[1], path: photo[2], expiry, signature, agent };
  if (pathname.startsWith("/r/")) return { kind: "photo", size: "", path: "", expiry, signature, agent };
  const admin = /^\/admin\/(status|test-alert|reset)$/.exec(pathname);
  if (admin) return { kind: "admin", action: admin[1], expiry, signature };
  return { kind: "none" };
}

/** Return the first 32 hex characters of the SHA-256 of the text. */
export async function shortHash(text) {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)));
  return Array.from(digest.subarray(0, 16), (b) => b.toString(16).padStart(2, "0")).join("");
}
