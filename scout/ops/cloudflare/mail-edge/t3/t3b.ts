// Test Worker for test T3 (b) (subsystem-mail.md section 5.5). Do not use it for real mail.
// It runs the real rules of src/edge.ts with a bucket that reads 64 KiB of the message and then fails.
// The rules then forward the message to BACKUP_ADDRESS. The owner checks that the full message arrives.
// Deploy steps: scout/ops/runbooks/mail-edge.md section 8.

import { handleEmail } from "../src/edge.ts";
import { runtimeDeps } from "../src/index.ts";
import type { EdgeEmailMessage, EdgeEnv, R2BucketLike, R2ObjectLike } from "../src/types.ts";

export const PARTIAL_BYTES = 64 * 1024;

/** A bucket that reads part of the stream and then fails. It stores nothing. */
export function failingBucket(partialBytes = PARTIAL_BYTES): R2BucketLike {
  return {
    async put(_key: string, value: ReadableStream<Uint8Array>): Promise<R2ObjectLike | null> {
      const reader = value.getReader();
      let seen = 0;
      while (seen < partialBytes) {
        const { done, value: chunk } = await reader.read();
        if (done) break;
        seen += chunk.byteLength;
      }
      reader.releaseLock();
      throw new Error(`Test T3 (b): the bucket failed after ${seen} bytes on purpose.`);
    },
    async delete(): Promise<void> {},
  };
}

export default {
  async email(message: EdgeEmailMessage, env: Omit<EdgeEnv, "INBOUND">): Promise<void> {
    await handleEmail(message, { ...env, INBOUND: failingBucket() }, runtimeDeps());
  },
};
