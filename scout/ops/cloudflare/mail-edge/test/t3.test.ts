// Tests of the T3 test Workers (subsystem-mail.md section 5.5). They use mock bindings only.

import assert from "node:assert/strict";
import { test } from "node:test";

import t3a from "../t3/t3a.ts";
import t3b, { failingBucket } from "../t3/t3b.ts";
import { BACKUP, MiB, MockFixedLengthStream, messageBytes, mockMessage } from "./helpers.ts";

function withRuntime<T>(run: () => Promise<T>): Promise<T> {
  const g = globalThis as unknown as { FixedLengthStream?: unknown };
  g.FixedLengthStream = MockFixedLengthStream;
  const original = { log: console.log, error: console.error };
  console.log = () => {};
  console.error = () => {};
  return run().finally(() => {
    delete g.FixedLengthStream;
    console.log = original.log;
    console.error = original.error;
  });
}

test("T3 (a): the test Worker throws", async () => {
  await withRuntime(async () => {
    await assert.rejects(t3a.email(mockMessage()), /throws on purpose/);
  });
});

test("T3 (b): the test Worker reads part of the message, then forwards it", async () => {
  await withRuntime(async () => {
    const msg = mockMessage({ to: "m2-t3b@scoutguide.net", bytes: messageBytes(MiB), chunk: 16 * 1024 });
    await t3b.email(msg, { VALID_ADDRESSES: '["m2-t3b@scoutguide.net"]', BACKUP_ADDRESS: BACKUP });
    assert.deepEqual(msg.forwards, [BACKUP]);
    assert.ok(msg.bytesRead >= 64 * 1024, "The bucket must read part of the message.");
    assert.ok(msg.bytesRead < MiB, "The bucket must not read the full message.");
    assert.equal(msg.rawCanceled, false);
  });
});

test("T3 (b): the failing bucket stores nothing", async () => {
  const stream = new MockFixedLengthStream(10);
  const writer = stream.writable.getWriter();
  void writer.write(new Uint8Array(10)).then(() => writer.close());
  await assert.rejects(failingBucket(4).put("k", stream.readable), /failed after 10 bytes/);
});
