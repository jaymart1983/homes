// Tests of the Email Worker rules (PLAN.md row M2, subsystem-mail.md section 5.1).
// The tests use a mock R2 bucket, a mock FixedLengthStream and a mock message. They send no request.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { describe, test } from "node:test";

import {
  encodeMetaValue,
  envelopeSender,
  handleEmail,
  normalizeAddress,
  objectKey,
  parseAddressList,
  REJECT_REASON,
} from "../src/edge.ts";
import worker, { runtimeDeps } from "../src/index.ts";
import {
  ADDRESSES,
  BACKUP,
  contract,
  DOMAIN,
  MiB,
  MockBucket,
  messageBytes,
  mockMessage,
  sha256,
  T0,
  testDeps,
  testEnv,
} from "./helpers.ts";

const KEY_RE = new RegExp(contract.key.regex);

function onlyObject(bucket: MockBucket) {
  assert.equal(bucket.objects.size, 1, "The bucket must hold exactly one object.");
  return [...bucket.objects.values()][0];
}

describe("address rules", () => {
  test("normalizeAddress uses lower case and removes the +tag", () => {
    assert.equal(normalizeAddress("Owner+Zillow@ScoutGuide.NET"), "owner@scoutguide.net");
    assert.equal(normalizeAddress(" <owner+a+b@scoutguide.net> "), "owner@scoutguide.net");
    assert.equal(normalizeAddress("owner@scoutguide.net"), "owner@scoutguide.net");
  });

  test("normalizeAddress refuses a value that is not an address", () => {
    for (const bad of ["", "owner", "@scoutguide.net", "owner@", "+tag@scoutguide.net", "a b@x.net", 7, null]) {
      assert.equal(normalizeAddress(bad), null, `value ${String(bad)}`);
    }
  });

  test("parseAddressList reads a JSON array", () => {
    const set = parseAddressList(JSON.stringify(ADDRESSES));
    assert.deepEqual([...(set ?? [])].sort(), [...ADDRESSES].sort());
  });

  test("parseAddressList accepts upper case and spaces around an address", () => {
    assert.deepEqual([...(parseAddressList('[" Owner@ScoutGuide.net "]') ?? [])], ["owner@scoutguide.net"]);
  });

  test("parseAddressList gives null for a missing or bad list", () => {
    for (const bad of [
      undefined,
      "",
      "  ",
      "not json",
      "{}",
      "[]",
      '["owner@scoutguide.net", 3]',
      '["owner+tag@scoutguide.net"]',
      '["<owner@scoutguide.net>"]',
      '["no-at-sign"]',
    ]) {
      assert.equal(parseAddressList(bad), null, `value ${String(bad)}`);
    }
  });

  test("a null sender is <>", () => {
    assert.equal(envelopeSender(""), "<>");
    assert.equal(envelopeSender("<>"), "<>");
    assert.equal(envelopeSender(" <> "), "<>");
    assert.equal(envelopeSender(undefined), "<>");
    assert.equal(envelopeSender("pat@example.org"), "pat@example.org");
  });
});

describe("contract", () => {
  test("the metadata value encoding matches each contract vector", () => {
    for (const v of contract.vectors) assert.equal(encodeMetaValue(v.value), v.encoded, v.value);
    for (const v of contract.vectors) assert.equal(decodeURIComponent(v.encoded), v.value);
  });

  test("a lone surrogate does not stop the encoding", () => {
    assert.equal(encodeMetaValue("a\ud800b"), "a%EF%BF%BDb");
  });

  test("the object key matches the contract form", () => {
    const key = objectKey(T0, new Uint8Array(16).fill(0xab));
    assert.equal(key, `inbound/20261114T183005123Z-${"ab".repeat(16)}.eml`);
    assert.match(key, KEY_RE);
    assert.match(contract.key.example, KEY_RE);
    assert.throws(() => objectKey(T0, new Uint8Array(8)));
  });

  test("keys sort in time order", () => {
    const a = objectKey(T0, new Uint8Array(16).fill(0xff));
    const b = objectKey(T0 + 1, new Uint8Array(16));
    assert.ok(a < b);
  });
});

describe("accepted message", () => {
  test("a known address stores the raw bytes with the contract metadata", async () => {
    const bucket = new MockBucket();
    const bytes = messageBytes(200_000, 7);
    const msg = mockMessage({ bytes, from: "Pat@Example.org", to: `owner@${DOMAIN}` });
    const deps = testDeps();
    assert.equal(await handleEmail(msg, testEnv(bucket), deps), "stored");

    const obj = onlyObject(bucket);
    assert.match(obj.key, KEY_RE);
    assert.equal(obj.sha256, sha256(bytes));
    assert.equal(obj.options?.httpMetadata?.contentType, contract.content_type);
    assert.deepEqual(obj.options?.customMetadata, {
      "edge-version": "1",
      "mail-from": "Pat@Example.org",
      "rcpt-to": `owner@${DOMAIN}`,
      "raw-size": "200000",
      "received-at": "2026-11-14T18:30:05.123Z",
    });
    assert.deepEqual(Object.keys(obj.options?.customMetadata ?? {}).sort(), Object.keys(contract.custom_metadata).sort());
    assert.deepEqual(msg.rejects, []);
    assert.deepEqual(msg.forwards, []);
  });

  test("name+tag@ is accepted and the metadata keeps +tag and the case", async () => {
    const bucket = new MockBucket();
    const msg = mockMessage({ to: `Owner+Zillow@${DOMAIN}` });
    assert.equal(await handleEmail(msg, testEnv(bucket), testDeps()), "stored");
    assert.equal(onlyObject(bucket).options?.customMetadata?.["rcpt-to"], `Owner+Zillow@${DOMAIN}`);
  });

  test("a null sender is stored as <>", async () => {
    for (const from of ["", "<>"]) {
      const bucket = new MockBucket();
      assert.equal(await handleEmail(mockMessage({ from }), testEnv(bucket), testDeps()), "stored");
      assert.equal(onlyObject(bucket).options?.customMetadata?.["mail-from"], "<>");
    }
  });

  test("a non-ASCII sender is percent-encoded in the metadata", async () => {
    const bucket = new MockBucket();
    await handleEmail(mockMessage({ from: "josé@example.org" }), testEnv(bucket), testDeps());
    assert.equal(onlyObject(bucket).options?.customMetadata?.["mail-from"], "jos%C3%A9@example.org");
  });

  test("an empty message (0 bytes) is stored", async () => {
    const bucket = new MockBucket();
    const msg = mockMessage({ bytes: new Uint8Array(0) });
    assert.equal(await handleEmail(msg, testEnv(bucket), testDeps()), "stored");
    assert.equal(onlyObject(bucket).body.byteLength, 0);
  });

  test("two messages in the same millisecond get two keys", async () => {
    const bucket = new MockBucket();
    const deps = testDeps();
    await handleEmail(mockMessage(), testEnv(bucket), deps);
    await handleEmail(mockMessage(), testEnv(bucket), deps);
    assert.equal(bucket.objects.size, 2);
  });

  // Local form of test T2. The live T2 runs on Cloudflare (runbook mail-edge.md).
  for (const mib of [1, 10, 20, 24]) {
    test(`T2 local: a ${mib} MiB message is stored with the same SHA-256`, async () => {
      const bucket = new MockBucket();
      const bytes = messageBytes(mib * MiB, mib);
      const msg = mockMessage({ bytes, chunk: 64 * 1024 });
      assert.equal(await handleEmail(msg, testEnv(bucket), testDeps()), "stored");
      const obj = onlyObject(bucket);
      assert.equal(obj.body.byteLength, mib * MiB);
      assert.equal(obj.sha256, sha256(bytes));
    });
  }

  test("a missing address list stores the message and logs an error", async () => {
    for (const list of [undefined, "", "not json"]) {
      const bucket = new MockBucket();
      const deps = testDeps();
      const msg = mockMessage({ to: `unknown@${DOMAIN}` });
      assert.equal(await handleEmail(msg, testEnv(bucket, { VALID_ADDRESSES: list }), deps), "stored");
      assert.deepEqual(msg.rejects, []);
      assert.ok(deps.logs.some((l) => l.outcome === "no-address-list" && l.level === "error"));
    }
  });
});

describe("rejected message", () => {
  test("an unknown address gets the reject and no object", async () => {
    const bucket = new MockBucket();
    const msg = mockMessage({ to: `nobody@${DOMAIN}` });
    const deps = testDeps();
    assert.equal(await handleEmail(msg, testEnv(bucket), deps), "rejected");
    assert.deepEqual(msg.rejects, [REJECT_REASON]);
    assert.equal(bucket.puts, 0);
    assert.equal(msg.bytesRead, 0, "The Worker must not read the body of a rejected message.");
    // The log keeps the domain only.
    assert.ok(!JSON.stringify(deps.logs).includes("nobody"));
  });

  test("a known local part at another domain is rejected", async () => {
    const msg = mockMessage({ to: "owner@example.org" });
    assert.equal(await handleEmail(msg, testEnv(new MockBucket()), testDeps()), "rejected");
  });

  test("a recipient that is not an address is rejected", async () => {
    const msg = mockMessage({ to: "+tag@scoutguide.net" });
    assert.equal(await handleEmail(msg, testEnv(new MockBucket()), testDeps()), "rejected");
  });
});

describe("failed R2 write", () => {
  test("a put that fails at once forwards to the backup address", async () => {
    const bucket = new MockBucket({ kind: "immediate" });
    const msg = mockMessage();
    const deps = testDeps();
    assert.equal(await handleEmail(msg, testEnv(bucket), deps), "forwarded");
    assert.deepEqual(msg.forwards, [BACKUP]);
    assert.equal(msg.rawCanceled, false, "The Worker must not cancel message.raw before the forward.");
    assert.ok(deps.logs.some((l) => l.outcome === "store-failed"));
  });

  test("a pipe that never settles after the abort does not stop the forward", async () => {
    // The Workers runtime can leave an aborted pipeTo with no result. Node streams do not show this.
    const bucket = new MockBucket({ kind: "immediate" });
    const base = mockMessage();
    let aborted = false;
    const raw = {
      pipeTo(_dest: unknown, options: { signal: AbortSignal }) {
        options.signal.addEventListener("abort", () => {
          aborted = true;
        });
        return new Promise<void>(() => {});
      },
    } as unknown as ReadableStream<Uint8Array>;
    const msg = { ...base, raw, forward: async (rcptTo: string) => void base.forwards.push(rcptTo) };
    const deps = { ...testDeps(), pipeStopWaitMs: 20 };
    const started = Date.now();
    assert.equal(await handleEmail(msg, testEnv(bucket), deps), "forwarded");
    assert.ok(aborted, "The Worker must abort the pipe.");
    assert.deepEqual(base.forwards, [BACKUP]);
    assert.ok(Date.now() - started < 1500, "The Worker must not wait for the pipe longer than the limit.");
    assert.deepEqual(
      deps.logs.map((l) => l.outcome),
      ["pipe-stop-timeout", "store-failed", "forwarded"],
    );
  });

  test("a pipe that settles after the abort leaves no timer and no timeout log", async () => {
    const bucket = new MockBucket({ kind: "immediate" });
    const msg = mockMessage();
    const deps = testDeps();
    const started = Date.now();
    assert.equal(await handleEmail(msg, testEnv(bucket), deps), "forwarded");
    assert.ok(Date.now() - started < 1500, "The Worker must not wait for the full limit.");
    assert.ok(!deps.logs.some((l) => l.outcome === "pipe-stop-timeout"));
  });

  for (const cancel of [true, false]) {
    test(`a put that fails after a partial read forwards (reader ${cancel ? "canceled" : "released"})`, async () => {
      const bucket = new MockBucket({ kind: "after-bytes", bytes: 256 * 1024, cancel });
      const msg = mockMessage({ bytes: messageBytes(2 * MiB), chunk: 64 * 1024 });
      assert.equal(await handleEmail(msg, testEnv(bucket), testDeps()), "forwarded");
      assert.deepEqual(msg.forwards, [BACKUP]);
      assert.equal(msg.rawCanceled, false);
      assert.ok(msg.bytesRead < 2 * MiB, "The test must stop the read before the end.");
      assert.equal(bucket.objects.size, 0);
    });
  }

  test("a raw size larger than the bytes fails the write and forwards", async () => {
    const bucket = new MockBucket();
    const msg = mockMessage({ bytes: messageBytes(1000), rawSize: 1001 });
    assert.equal(await handleEmail(msg, testEnv(bucket), testDeps()), "forwarded");
    assert.equal(bucket.objects.size, 0);
  });

  test("a raw size smaller than the bytes fails the write and forwards", async () => {
    const bucket = new MockBucket();
    const msg = mockMessage({ bytes: messageBytes(1000), rawSize: 999 });
    assert.equal(await handleEmail(msg, testEnv(bucket), testDeps()), "forwarded");
    assert.equal(bucket.objects.size, 0);
  });

  test("a stored size that is not rawSize deletes the object and forwards", async () => {
    const bucket = new MockBucket({ kind: "wrong-size" });
    const msg = mockMessage();
    assert.equal(await handleEmail(msg, testEnv(bucket), testDeps()), "forwarded");
    assert.equal(bucket.deleted.length, 1);
    assert.equal(bucket.objects.size, 0);
  });

  test("a put that gives no object forwards", async () => {
    const bucket = new MockBucket({ kind: "null" });
    assert.equal(await handleEmail(mockMessage(), testEnv(bucket), testDeps()), "forwarded");
  });

  test("a bad raw size forwards", async () => {
    for (const rawSize of [-1, 1.5, Number.NaN]) {
      const bucket = new MockBucket();
      const msg = mockMessage({ rawSize });
      assert.equal(await handleEmail(msg, testEnv(bucket), testDeps()), "forwarded");
      assert.equal(bucket.puts, 0);
    }
  });

  test("a failed write and a failed forward throw", async () => {
    const bucket = new MockBucket({ kind: "immediate" });
    const msg = mockMessage({ forwardFails: true });
    const deps = testDeps();
    await assert.rejects(handleEmail(msg, testEnv(bucket), deps), /forward to the backup address failed/);
    assert.ok(deps.logs.some((l) => l.outcome === "forward-failed"));
  });

  test("a failed write with no backup address throws", async () => {
    for (const backup of [undefined, "", "  "]) {
      const bucket = new MockBucket({ kind: "immediate" });
      const msg = mockMessage();
      await assert.rejects(
        handleEmail(msg, testEnv(bucket, { BACKUP_ADDRESS: backup }), testDeps()),
        /BACKUP_ADDRESS is not set/,
      );
      assert.deepEqual(msg.forwards, []);
    }
  });

  test("the real put rule: a stream with no known length is refused", async () => {
    const bucket = new MockBucket();
    await assert.rejects(bucket.put("k", new ReadableStream()), TypeError);
  });
});

describe("Worker shape", () => {
  test("the default export has only an email handler", () => {
    assert.deepEqual(Object.keys(worker), ["email"]);
  });

  test("runtimeDeps needs the Workers FixedLengthStream", () => {
    assert.throws(() => runtimeDeps(), /FixedLengthStream is missing/);
  });

  test("the email handler uses FixedLengthStream from the runtime", async () => {
    const { MockFixedLengthStream } = await import("./helpers.ts");
    const g = globalThis as unknown as { FixedLengthStream?: unknown };
    g.FixedLengthStream = MockFixedLengthStream;
    const logs: string[] = [];
    const original = console.log;
    console.log = (line: string) => logs.push(line);
    try {
      const bucket = new MockBucket();
      await worker.email(mockMessage(), testEnv(bucket));
      assert.match(onlyObject(bucket).key, KEY_RE);
      assert.equal(JSON.parse(logs[0]).outcome, "stored");
      assert.equal(JSON.parse(logs[0]).worker, "scout-mail-edge");
    } finally {
      console.log = original;
      delete g.FixedLengthStream;
    }
  });

  test("the source has no fetch, no text decode and no MIME parse", () => {
    for (const file of ["edge.ts", "index.ts", "types.ts"]) {
      const text = readFileSync(new URL(`../src/${file}`, import.meta.url), "utf8");
      const code = text
        .split("\n")
        .filter((line) => !/^\s*(\/\/|\*|\/\*\*)/.test(line))
        .join("\n");
      for (const word of [/\bfetch\b/, /TextDecoder/, /\.text\(\)/, /\.json\(\)/, /mime/i, /\bconnect\(/]) {
        assert.doesNotMatch(code, word, `${file} has ${word}`);
      }
    }
  });
});
