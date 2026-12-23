// Request signatures of the relay Worker.
// The contract is in scout/contracts/egress-relay.json. scout/scout/egress/relay.py uses the same rules.

export const SIGN_PREFIX = "scout-egress-relay/v1";
export const MIN_KEY_BYTES = 32;
// HMAC-SHA256 gives 32 bytes. 32 bytes give 43 base64url characters with no padding.
const SIGNATURE_RE = /^[A-Za-z0-9_-]{43}$/;

const encoder = new TextEncoder();
// One imported key for each key text. A Worker isolate keeps this map between requests.
const keyMemo = new Map();

/** Encode bytes as base64url with no padding. */
export function base64url(bytes) {
  let text = "";
  for (const b of bytes) text += String.fromCharCode(b);
  return btoa(text).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
}

/** Decode a key in base64 or base64url form. Return null when the text is not valid or too short. */
export function decodeKey(text) {
  if (typeof text !== "string") return null;
  const clean = text.trim().replaceAll("-", "+").replaceAll("_", "/");
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(clean)) return null;
  const padded = clean + "=".repeat((4 - (clean.length % 4)) % 4);
  let raw;
  try {
    raw = atob(padded);
  } catch {
    return null;
  }
  const bytes = Uint8Array.from(raw, (c) => c.charCodeAt(0));
  return bytes.length >= MIN_KEY_BYTES ? bytes : null;
}

/** Import the HMAC key from the secret text. Return null when the secret is missing or too short. */
export async function importKey(secretText) {
  if (!secretText) return null;
  if (keyMemo.has(secretText)) return keyMemo.get(secretText);
  const raw = decodeKey(secretText);
  if (raw === null) return null;
  const key = await crypto.subtle.importKey("raw", raw, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  keyMemo.clear();
  keyMemo.set(secretText, key);
  return key;
}

/** Return the SHA-256 of the bytes as lower-case hex. */
export async function sha256Hex(bytes) {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  return Array.from(digest, (b) => b.toString(16).padStart(2, "0")).join("");
}

function message(method, target, time, bodyHex) {
  return `${SIGN_PREFIX}\n${String(method).toUpperCase()}\n${target}\n${time}\n${bodyHex}`;
}

async function signWith(key, method, target, time, body) {
  const text = message(method, target, time, await sha256Hex(body));
  return base64url(new Uint8Array(await crypto.subtle.sign("HMAC", key, encoder.encode(text))));
}

/** Return the signature for a key text (base64). Tests and tools use this function. */
export async function signature(keyText, method, target, time, body) {
  const key = await importKey(keyText);
  if (key === null) throw new Error("The key is missing or too short.");
  return signWith(key, method, target, time, body);
}

/** Compare two strings in a time that does not depend on the first different character. */
export function safeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string") return false;
  const x = encoder.encode(a);
  const y = encoder.encode(b);
  let diff = x.length ^ y.length;
  const n = Math.max(x.length, y.length);
  for (let i = 0; i < n; i += 1) diff |= (x[i] ?? 0) ^ (y[i] ?? 0);
  return diff === 0;
}

/** Return true when the signature is correct for the method, target, time and body. */
export async function verify(key, method, target, time, body, sig) {
  if (typeof sig !== "string" || !SIGNATURE_RE.test(sig)) return false;
  return safeEqual(await signWith(key, method, target, time, body), sig);
}
