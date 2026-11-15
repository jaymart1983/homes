// Email Worker scout-mail-edge (subsystem-mail.md section 5.1, PLAN.md row M2).
//
// Email Routing gives each inbound message to this Worker. The Worker stores the raw bytes in the R2
// bucket scout-mail-inbound, or rejects an unknown address. The worker container at home pulls the
// objects later (M3). This Worker has only an email handler. It has no HTTP route.
// The deploy steps are in scout/ops/runbooks/mail-edge.md.

import { handleEmail } from "./edge.ts";
import type { EdgeDeps, EdgeEmailMessage, EdgeEnv, FixedLengthStreamCtor } from "./types.ts";

function writeLog(entry: Record<string, unknown>): void {
  const line = JSON.stringify({ worker: "scout-mail-edge", ...entry });
  if (entry.level === "error") console.error(line);
  else console.log(line);
}

/** Return the runtime parts. FixedLengthStream exists only in the Workers runtime. */
export function runtimeDeps(): EdgeDeps {
  const ctor = (globalThis as unknown as { FixedLengthStream?: FixedLengthStreamCtor }).FixedLengthStream;
  if (ctor === undefined) throw new Error("FixedLengthStream is missing. Run this Worker in the Workers runtime.");
  return {
    FixedLengthStream: ctor,
    now: () => Date.now(),
    randomBytes: (count: number) => crypto.getRandomValues(new Uint8Array(count)),
    log: writeLog,
  };
}

export default {
  async email(message: EdgeEmailMessage, env: EdgeEnv): Promise<void> {
    await handleEmail(message, env, runtimeDeps());
  },
};
