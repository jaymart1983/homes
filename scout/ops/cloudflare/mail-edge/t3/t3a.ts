// Test Worker for test T3 (a) (subsystem-mail.md section 5.5). Do not use it for real mail.
// It throws for each message. The owner records what the sender sees: a retry or a bounce.
// Deploy steps: scout/ops/runbooks/mail-edge.md section 8.

import type { EdgeEmailMessage } from "../src/types.ts";

export default {
  async email(message: EdgeEmailMessage): Promise<void> {
    console.error(JSON.stringify({ worker: "scout-mail-t3a", outcome: "throw", rawSize: message.rawSize }));
    throw new Error("Test T3 (a): this Worker throws on purpose.");
  },
};
