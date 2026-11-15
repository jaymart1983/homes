// Rules of the Email Worker scout-mail-edge (subsystem-mail.md section 5.1, PLAN.md row M2).
//
// The Worker stores each accepted message in R2 before any home step. Rules:
//   1. Normalize the envelope recipient for the check only: lower case, no text after "+".
//   2. Reject an unknown recipient with a permanent error.
//   3. Pipe the raw bytes through a FixedLengthStream and put them in R2. Do not parse MIME.
//      Do not decode the bytes as text.
//   4. If the R2 write fails, forward the message to the backup address.
//   5. If the forward also fails, throw.
// The Worker never calls the home server. It has no HTTP route and no fetch().
// The object key and the metadata follow scout/contracts/mail-edge-object.json.

import type { EdgeDeps, EdgeEmailMessage, EdgeEnv, EdgeOutcome, R2BucketLike } from "./types.ts";

export const CONTRACT_VERSION = "1";
export const KEY_PREFIX = "inbound/";
export const REJECT_REASON = "No such user";
export const NULL_SENDER = "<>";
export const CONTENT_TYPE = "message/rfc822";
/** The longest wait for an aborted pipe after a failed R2 write, in milliseconds. */
export const PIPE_STOP_WAIT_MS = 2000;

/**
 * Return the address in the form for the check: lower case, no "+tag", no angle brackets.
 * Return null if the value is not an address.
 */
export function normalizeAddress(value: unknown): string | null {
  if (typeof value !== "string") return null;
  let text = value.trim();
  if (text.startsWith("<") && text.endsWith(">")) text = text.slice(1, -1).trim();
  const at = text.lastIndexOf("@");
  if (at <= 0 || at === text.length - 1) return null;
  const local = text.slice(0, at).split("+")[0].toLowerCase();
  const domain = text.slice(at + 1).toLowerCase();
  if (local === "" || /\s/.test(local) || /\s|@/.test(domain)) return null;
  return `${local}@${domain}`;
}

/**
 * Read the secret VALID_ADDRESSES (a JSON array of addresses).
 * Return null if the value is missing or not valid. The caller then stores each message.
 */
export function parseAddressList(value: unknown): Set<string> | null {
  if (typeof value !== "string" || value.trim() === "") return null;
  let data: unknown;
  try {
    data = JSON.parse(value);
  } catch {
    return null;
  }
  if (!Array.isArray(data) || data.length === 0) return null;
  const result = new Set<string>();
  for (const item of data) {
    if (typeof item !== "string" || item.includes("+")) return null;
    const address = normalizeAddress(item);
    if (address === null || address !== item.trim().toLowerCase()) return null;
    result.add(address);
  }
  return result;
}

/** Encode a metadata value as in the contract (value_encoding). Printable ASCII except "%" stays. */
export function encodeMetaValue(value: string): string {
  let out = "";
  for (const ch of value.toWellFormed()) {
    const code = ch.codePointAt(0) ?? 0;
    out += code >= 0x21 && code <= 0x7e && ch !== "%" ? ch : encodeURIComponent(ch);
  }
  return out;
}

function toHex(bytes: Uint8Array): string {
  let out = "";
  for (const b of bytes) out += b.toString(16).padStart(2, "0");
  return out;
}

/** Return the object key: the UTC time and 16 random bytes. */
export function objectKey(nowMs: number, random: Uint8Array): string {
  if (random.length !== 16) throw new Error("The key needs exactly 16 random bytes.");
  const iso = new Date(nowMs).toISOString(); // 2026-11-14T18:30:05.123Z
  const stamp = iso.replace(/[-:]/g, "").replace(".", ""); // 20261114T183005123Z
  return `${KEY_PREFIX}${stamp}-${toHex(random)}.eml`;
}

/** Return the envelope sender for the metadata. A null sender is "<>". */
export function envelopeSender(from: unknown): string {
  const text = typeof from === "string" ? from.trim() : "";
  return text === "" || text === NULL_SENDER ? NULL_SENDER : text;
}

/** Return the custom metadata of the object (contract custom_metadata). */
export function objectMetadata(message: EdgeEmailMessage, nowMs: number): Record<string, string> {
  return {
    "edge-version": CONTRACT_VERSION,
    "mail-from": encodeMetaValue(envelopeSender(message.from)),
    "rcpt-to": encodeMetaValue(typeof message.to === "string" ? message.to.trim() : ""),
    "raw-size": String(message.rawSize),
    "received-at": new Date(nowMs).toISOString(),
  };
}

function errorText(err: unknown): string {
  if (err instanceof Error) return `${err.name}: ${err.message}`;
  return String(err);
}

async function deleteQuietly(bucket: R2BucketLike, key: string, deps: EdgeDeps): Promise<void> {
  try {
    await bucket.delete(key);
  } catch (err) {
    deps.log({ level: "error", outcome: "delete-failed", key, error: errorText(err) });
  }
}

/** Wait for the promise, but not longer than the limit. Return false if the limit came first. */
async function settledWithin(promise: Promise<unknown>, limitMs: number): Promise<boolean> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const limit = new Promise<boolean>((resolve) => {
    timer = setTimeout(() => resolve(false), limitMs);
  });
  try {
    return await Promise.race([promise.then(() => true), limit]);
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Write the raw message to R2 through a FixedLengthStream.
 * Throw if the write fails or if the stored size is not rawSize.
 */
export async function storeMessage(
  message: EdgeEmailMessage,
  env: EdgeEnv,
  key: string,
  nowMs: number,
  deps: EdgeDeps,
): Promise<void> {
  const size = message.rawSize;
  if (!Number.isSafeInteger(size) || size < 0) {
    throw new RangeError(`The raw size ${String(size)} is not a valid byte count.`);
  }
  // R2 put() needs a stream with a known length. FixedLengthStream gives it.
  const fixed = new deps.FixedLengthStream(size);
  const stop = new AbortController();
  // preventCancel keeps message.raw open after a failed write. The forward step can then use it.
  const piped: Promise<unknown> = message.raw
    .pipeTo(fixed.writable, { signal: stop.signal, preventCancel: true })
    .then(
      () => null,
      (err: unknown) => err ?? new Error("The pipe to R2 stopped with no reason."),
    );

  let stored;
  try {
    stored = await env.INBOUND.put(key, fixed.readable, {
      httpMetadata: { contentType: CONTENT_TYPE },
      customMetadata: objectMetadata(message, nowMs),
    });
  } catch (err) {
    // Stop the pipe. A failed put can leave the pipe in a wait for a reader.
    stop.abort(err);
    // Do not let the forward step depend on the pipe. An aborted pipe can stay with no result.
    if (!(await settledWithin(piped, deps.pipeStopWaitMs ?? PIPE_STOP_WAIT_MS))) {
      deps.log({ level: "warn", outcome: "pipe-stop-timeout", key, rawSize: size });
    }
    throw err;
  }
  const pipeError = await piped;
  if (pipeError !== null) {
    await deleteQuietly(env.INBOUND, key, deps);
    throw pipeError;
  }
  if (stored === null || stored.size !== size) {
    await deleteQuietly(env.INBOUND, key, deps);
    throw new Error(`R2 stored ${stored === null ? "no object" : `${stored.size} bytes`}, not ${size} bytes.`);
  }
}

/** Handle one Email Routing event. Return the outcome. Throw only if the message is not safe. */
export async function handleEmail(
  message: EdgeEmailMessage,
  env: EdgeEnv,
  deps: EdgeDeps,
): Promise<EdgeOutcome> {
  const nowMs = deps.now();
  const recipient = normalizeAddress(message.to);
  const valid = parseAddressList(env.VALID_ADDRESSES);
  const domain = recipient === null ? null : recipient.slice(recipient.indexOf("@") + 1);

  if (valid === null) {
    // A missing list is a setup error. Store the message. Do not reject good mail.
    deps.log({
      level: "error",
      outcome: "no-address-list",
      error: "The secret VALID_ADDRESSES is missing or not valid. The Worker stores each message.",
    });
  } else if (recipient === null || !valid.has(recipient)) {
    message.setReject(REJECT_REASON);
    // Log the domain only. The log does not keep the full address.
    deps.log({ level: "info", outcome: "rejected", domain, rawSize: message.rawSize });
    return "rejected";
  }

  const key = objectKey(nowMs, deps.randomBytes(16));
  try {
    await storeMessage(message, env, key, nowMs, deps);
    deps.log({ level: "info", outcome: "stored", key, rawSize: message.rawSize });
    return "stored";
  } catch (storeErr) {
    deps.log({ level: "error", outcome: "store-failed", key, rawSize: message.rawSize, error: errorText(storeErr) });
    const backup = typeof env.BACKUP_ADDRESS === "string" ? env.BACKUP_ADDRESS.trim() : "";
    if (backup === "") {
      throw new Error("The R2 write failed and the secret BACKUP_ADDRESS is not set. The message is not stored.", {
        cause: storeErr,
      });
    }
    try {
      await message.forward(backup);
    } catch (forwardErr) {
      deps.log({ level: "error", outcome: "forward-failed", key, error: errorText(forwardErr) });
      throw new Error("The R2 write failed and the forward to the backup address failed.", { cause: forwardErr });
    }
    deps.log({ level: "warn", outcome: "forwarded", key, rawSize: message.rawSize });
    return "forwarded";
  }
}
