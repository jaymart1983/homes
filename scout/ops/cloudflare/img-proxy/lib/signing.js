// URL signatures and alert signatures of the photo Worker.
// The contract is in scout/contracts/img-proxy-signing.json. scout/scout/api/photos.py uses the same rules.

export const SIGN_PREFIX = "scout-img-proxy/v1";
export const ALERT_PREFIX = "scout-img-alert/v1";
// The app cuts the HMAC to 16 bytes. 16 bytes give 22 base64url characters.
export const SIGNATURE_BYTES = 16;
export const MIN_KEY_BYTES = 32;

const encoder = new TextEncoder();
// One imported key for each key text. A Worker isolate keeps this map between requests.
const keyMemo = new Map();

/** Encode bytes as base64url with no padding. */
export function base64url(bytes) {
  let text = "";
  for (const b of bytes) text += String.fromCharCode(b);
  return btoa(text).replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
}

/** Decode a key in base64 or base64url form. Return null when the text is not valid. */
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

async function hmac(key, message) {
  return new Uint8Array(await crypto.subtle.sign("HMAC", key, encoder.encode(message)));
}

/** Return the URL signature for one purpose, size, path and expiry. */
export async function urlSignature(key, purpose, size, path, expiry) {
  const mac = await hmac(key, `${SIGN_PREFIX}\n${purpose}\n${size}\n${path}\n${expiry}`);
  return base64url(mac.subarray(0, SIGNATURE_BYTES));
}

/** Return the alert signature for one timestamp and one body text. */
export async function alertSignature(key, timestamp, body) {
  return base64url(await hmac(key, `${ALERT_PREFIX}\n${timestamp}\n${body}`));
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

/** Return true when the signature is correct for the purpose, size, path and expiry. */
export async function verifyUrl(key, purpose, size, path, expiry, signature) {
  if (typeof signature !== "string" || !/^[A-Za-z0-9_-]{22}$/.test(signature)) return false;
  return safeEqual(await urlSignature(key, purpose, size, path, expiry), signature);
}
