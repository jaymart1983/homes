// Test helpers: the contract, a signed request builder, a mock upstream and a guard against real network use.
// No test sends a request to the network. The guard replaces globalThis.fetch with a function that fails.

import { readFileSync } from "node:fs";

import { signature } from "../lib/signing.js";

export const contract = JSON.parse(
  readFileSync(new URL("../../../../contracts/egress-relay.json", import.meta.url), "utf8"),
);
// The Worker secret holds the key as base64.
export const KEY = Buffer.from(contract.test_hmac_hex, "hex").toString("base64");
export const RELAY = "https://egress.relay.invalid";
export const ENV = {
  RELAY_KEY: KEY,
  ALLOWED_HOSTS: "api.neutral.invalid, data.neutral.invalid,R2.Neutral.invalid.",
};
export const T0 = Date.UTC(2026, 0, 1, 0, 0, 0); // 1767225600000

// Guard: a test that reaches the real fetch fails at once.
globalThis.fetch = async (input) => {
  throw new Error(`A test tried a real network request to ${String(input)}.`);
};

// The Worker writes one JSON log line for each request. Set RELAY_TEST_LOGS=1 to see them.
export const logLines = [];
const quiet = process.env.RELAY_TEST_LOGS !== "1";
const realLog = console.log;
console.log = (line) => {
  logLines.push(String(line));
  if (!quiet) realLog(line);
};

/** Make a signed relay request. Options can change each part, to make a bad request. */
export async function signedRequest(target, options = {}) {
  const method = options.method ?? "GET";
  const body = options.body ?? new Uint8Array(0);
  const time = options.time ?? Math.floor(T0 / 1000);
  const key = options.key ?? KEY;
  const headers = new Headers(options.headers ?? {});
  if (target !== null) headers.set("x-scout-relay-target", target);
  headers.set("x-scout-relay-time", String(time));
  // signature: null means "no signature header". The ?? operator cannot express that.
  const sig =
    "signature" in options
      ? options.signature
      : await signature(key, method, options.signedTarget ?? target, time, body);
  if (sig !== null) headers.set("x-scout-relay-signature", sig);
  const init = { method, headers };
  if (body.length > 0) init.body = body;
  return new Request(options.url ?? `${RELAY}/v1/fetch`, init);
}

/** A mock upstream. It records each call and answers with the given function. */
export function mockUpstream(answer = () => new Response("upstream", { status: 200 })) {
  const calls = [];
  async function fetchFn(input, init = {}) {
    const body = init.body === undefined ? null : new Uint8Array(await new Response(init.body).arrayBuffer());
    calls.push({ url: String(input), init, body, headers: new Headers(init.headers) });
    return answer(String(input), init);
  }
  return { calls, fetch: fetchFn };
}
