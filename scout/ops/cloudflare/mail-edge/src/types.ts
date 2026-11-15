// Minimal types for the Email Worker. They describe only the parts of the Workers runtime that the
// Worker uses. Node strips these types in the tests. Wrangler (esbuild) strips them at deploy.

/** The inbound message of the Email Routing event (ForwardableEmailMessage). */
export interface EdgeEmailMessage {
  /** The envelope sender (SMTP MAIL FROM). A null sender can be "" or "<>". */
  readonly from: string;
  /** The envelope recipient (SMTP RCPT TO). */
  readonly to: string;
  /** The raw message bytes. The runtime gives a stream that you can read one time. */
  readonly raw: ReadableStream<Uint8Array>;
  /** The raw message size in bytes. */
  readonly rawSize: number;
  /** Reject the message with a permanent SMTP error. */
  setReject(reason: string): void;
  /** Forward the message to a verified destination address. */
  forward(rcptTo: string, headers?: Headers): Promise<unknown>;
}

export interface R2PutOptionsLike {
  httpMetadata?: { contentType?: string };
  customMetadata?: Record<string, string>;
}

export interface R2ObjectLike {
  readonly key: string;
  readonly size: number;
}

/** The part of the R2 bucket binding that the Worker uses. */
export interface R2BucketLike {
  put(
    key: string,
    value: ReadableStream<Uint8Array>,
    options?: R2PutOptionsLike,
  ): Promise<R2ObjectLike | null>;
  delete(key: string): Promise<void>;
}

/** The bindings of the Worker (wrangler.toml and secrets). */
export interface EdgeEnv {
  /** R2 bucket scout-mail-inbound. */
  INBOUND: R2BucketLike;
  /** Secret. A JSON array of the valid addresses. sync-addresses.py makes it. */
  VALID_ADDRESSES?: string;
  /** Secret. The verified backup address for a failed R2 write. */
  BACKUP_ADDRESS?: string;
}

export interface FixedLengthStreamLike {
  readonly readable: ReadableStream<Uint8Array>;
  readonly writable: WritableStream<Uint8Array>;
}

export type FixedLengthStreamCtor = new (length: number) => FixedLengthStreamLike;

/** Runtime parts that the tests replace. */
export interface EdgeDeps {
  FixedLengthStream: FixedLengthStreamCtor;
  now(): number;
  randomBytes(count: number): Uint8Array;
  log(entry: Record<string, unknown>): void;
  /** The longest wait for an aborted pipe, in milliseconds. The default is PIPE_STOP_WAIT_MS. */
  pipeStopWaitMs?: number;
}

export type EdgeOutcome = "stored" | "rejected" | "forwarded";
