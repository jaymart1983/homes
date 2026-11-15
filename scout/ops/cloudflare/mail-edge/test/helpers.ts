// Test helpers: a mock FixedLengthStream, a mock R2 bucket, a mock inbound message and a guard
// against real network use. No test sends a request to the network.

import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";

import type { EdgeDeps, EdgeEmailMessage, EdgeEnv, R2ObjectLike, R2PutOptionsLike } from "../src/types.ts";

export const contract = JSON.parse(
  readFileSync(new URL("../../../../contracts/mail-edge-object.json", import.meta.url), "utf8"),
);

export const DOMAIN = "scoutguide.net";
export const ADDRESSES = [`owner@${DOMAIN}`, `postmaster@${DOMAIN}`, `alerts@${DOMAIN}`, `scout@${DOMAIN}`];
export const BACKUP = "backup@example.org";
export const T0 = Date.UTC(2026, 10, 14, 18, 30, 5, 123);
export const MiB = 1024 * 1024;

// Guard: a test that reaches the real fetch fails at once.
globalThis.fetch = async (input: unknown) => {
  throw new Error(`A test tried a real network request to ${String(input)}.`);
};

/** The readable sides that a FixedLengthStream made. Only these have a known length. */
const knownLength = new WeakSet<object>();

/** Mock of the Workers FixedLengthStream. It errors on too many or too few bytes. */
export class MockFixedLengthStream {
  readonly readable: ReadableStream<Uint8Array>;
  readonly writable: WritableStream<Uint8Array>;
  constructor(length: number) {
    let seen = 0;
    const stream = new TransformStream<Uint8Array, Uint8Array>({
      transform(chunk, controller) {
        seen += chunk.byteLength;
        if (seen > length) throw new TypeError(`FixedLengthStream got more than ${length} bytes.`);
        controller.enqueue(chunk);
      },
      flush() {
        if (seen !== length) throw new TypeError(`FixedLengthStream got ${seen} bytes, not ${length}.`);
      },
    });
    this.readable = stream.readable;
    this.writable = stream.writable;
    knownLength.add(this.readable);
  }
}

export function sha256(bytes: Uint8Array): string {
  return createHash("sha256").update(bytes).digest("hex");
}

/** Deterministic bytes. A real message has CRLF lines, so the bytes include CR and LF. */
export function messageBytes(size: number, seed = 1): Uint8Array {
  const out = new Uint8Array(size);
  let x = seed >>> 0 || 1;
  for (let i = 0; i < size; i++) {
    x ^= x << 13;
    x ^= x >>> 17;
    x ^= x << 5;
    out[i] = x & 0xff;
  }
  return out;
}

export interface StoredObject {
  key: string;
  body: Uint8Array;
  sha256: string;
  options: R2PutOptionsLike | undefined;
}

export type PutFailure =
  | { kind: "immediate" }
  | { kind: "after-bytes"; bytes: number; cancel: boolean }
  | { kind: "wrong-size" }
  | { kind: "null" };

/** Mock R2 bucket. put() needs a stream with a known length, like the real binding. */
export class MockBucket {
  objects = new Map<string, StoredObject>();
  deleted: string[] = [];
  puts = 0;
  failure: PutFailure | null;
  constructor(failure: PutFailure | null = null) {
    this.failure = failure;
  }

  async put(key: string, value: ReadableStream<Uint8Array>, options?: R2PutOptionsLike): Promise<R2ObjectLike | null> {
    this.puts++;
    if (!knownLength.has(value)) {
      throw new TypeError("Provided readable stream must have a known length (request/response body or readable half of FixedLengthStream)");
    }
    const failure = this.failure;
    if (failure?.kind === "immediate") throw new Error("R2 is not available (test).");
    const reader = value.getReader();
    const chunks: Uint8Array[] = [];
    let total = 0;
    for (;;) {
      const { done, value: chunk } = await reader.read();
      if (done) break;
      chunks.push(chunk);
      total += chunk.byteLength;
      if (failure?.kind === "after-bytes" && total >= failure.bytes) {
        if (failure.cancel) await reader.cancel(new Error("R2 stopped the read (test)."));
        else reader.releaseLock();
        throw new Error("R2 failed during the upload (test).");
      }
    }
    if (failure?.kind === "null") return null;
    const body = new Uint8Array(total);
    let offset = 0;
    for (const c of chunks) {
      body.set(c, offset);
      offset += c.byteLength;
    }
    this.objects.set(key, { key, body, sha256: sha256(body), options });
    return { key, size: failure?.kind === "wrong-size" ? total - 1 : total };
  }

  async delete(key: string): Promise<void> {
    this.deleted.push(key);
    this.objects.delete(key);
  }
}

export interface MockMessage extends EdgeEmailMessage {
  rejects: string[];
  forwards: string[];
  rawCanceled: boolean;
  bytesRead: number;
}

export interface MessageOptions {
  from?: string;
  to?: string;
  bytes?: Uint8Array;
  rawSize?: number;
  chunk?: number;
  forwardFails?: boolean;
}

/** Mock inbound message. raw is one stream that the test can read one time. */
export function mockMessage(opts: MessageOptions = {}): MockMessage {
  const bytes = opts.bytes ?? messageBytes(4096);
  const chunk = opts.chunk ?? 64 * 1024;
  let offset = 0;
  const msg: MockMessage = {
    from: opts.from ?? "pat@example.org",
    to: opts.to ?? `owner@${DOMAIN}`,
    rawSize: opts.rawSize ?? bytes.byteLength,
    rejects: [],
    forwards: [],
    rawCanceled: false,
    bytesRead: 0,
    raw: new ReadableStream<Uint8Array>({
      pull(controller) {
        if (offset >= bytes.byteLength) {
          controller.close();
          return;
        }
        const part = bytes.slice(offset, offset + chunk);
        offset += part.byteLength;
        msg.bytesRead = offset;
        controller.enqueue(part);
      },
      cancel() {
        msg.rawCanceled = true;
      },
    }, { highWaterMark: 0 }),
    setReject(reason: string) {
      msg.rejects.push(reason);
    },
    async forward(rcptTo: string) {
      if (opts.forwardFails) throw new Error("The forward failed (test).");
      msg.forwards.push(rcptTo);
    },
  };
  return msg;
}

export interface TestDeps extends EdgeDeps {
  logs: Record<string, unknown>[];
}

/** Test deps with a fixed clock and a counter as the random source. */
export function testDeps(start = T0): TestDeps {
  let counter = 0;
  const logs: Record<string, unknown>[] = [];
  return {
    FixedLengthStream: MockFixedLengthStream,
    now: () => start,
    randomBytes: (count: number) => {
      counter++;
      const out = new Uint8Array(count);
      new DataView(out.buffer).setUint32(count - 4, counter);
      return out;
    },
    log: (entry) => logs.push(entry),
    logs,
  };
}

export function testEnv(bucket: MockBucket, extra: Partial<EdgeEnv> = {}): EdgeEnv {
  return {
    INBOUND: bucket,
    VALID_ADDRESSES: JSON.stringify(ADDRESSES),
    BACKUP_ADDRESS: BACKUP,
    ...extra,
  };
}
