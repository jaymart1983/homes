// Block breaker of the photo Worker (research/photo-strategy.md section 4.2, PLAN.md row L10).
//
// The image host returns 403 for a missing photo and for a block. The breaker thus counts 403
// responses for "known" URLs: URLs that returned 200 through this Worker before. A sudden rise stops
// origin fetches for 1 hour. The Worker then serves cache hits only. The breaker queues one alert.
//
// The state is in one Durable Object with SQLite storage. The SQL text uses only the subset that
// the Durable Object SQL API and node:sqlite both accept.
//
// Design values. Each value is an estimate, not a measured value.

export const WINDOW_MS = 10 * 60 * 1000;
export const PAUSE_MS = 60 * 60 * 1000;
// Rule "known_403": 403 or 429 responses for known URLs.
export const KNOWN_MIN_BLOCKS = 5;
export const KNOWN_MIN_GROUPS = 3;
export const KNOWN_MIN_SHARE = 0.5;
// Rule "bulk_403": 403 or 429 responses for all URLs. This rule covers a block that hits only new
// photos, for example an agent run. A 429 always counts as a block signal.
export const BULK_MIN_BLOCKS = 20;
export const BULK_MIN_GROUPS = 5;
export const BULK_MIN_SHARE = 0.9;
// Known URLs older than this time are removed.
export const KNOWN_KEEP_MS = 120 * 24 * 60 * 60 * 1000;
export const PRUNE_EVERY_MS = 24 * 60 * 60 * 1000;
// Alert delivery: one attempt, then retries each 5 minutes, 12 attempts in total.
export const ALERT_RETRY_MS = 5 * 60 * 1000;
export const ALERT_MAX_ATTEMPTS = 12;

// Agent photo limit (PLAN.md row AG-5, subsystem-ai-agents.md section 4.3 step 7). Design value.
// The Worker counts the agent requests of each UTC day. It refuses each agent request after the limit.
// UI requests and keep requests have no such limit.
export const AGENT_DAILY_LIMIT = 2500;
const DAY_MS = 24 * 60 * 60 * 1000;

/**
 * Return the agent limit of the day. The variable AGENT_DAILY_LIMIT can only lower the code limit.
 * A value that is not a whole number from 0 to 2,500 gives the code limit. The value 0 stops agent photos.
 */
export function agentLimit(env) {
  const raw = env?.AGENT_DAILY_LIMIT;
  const text = typeof raw === "number" ? String(raw) : raw;
  if (typeof text !== "string" || !/^[0-9]{1,4}$/.test(text)) return AGENT_DAILY_LIMIT;
  const value = Number(text);
  return value <= AGENT_DAILY_LIMIT ? value : AGENT_DAILY_LIMIT;
}

const SCHEMA = [
  "CREATE TABLE IF NOT EXISTS known (h TEXT PRIMARY KEY, seen INTEGER NOT NULL)",
  "CREATE INDEX IF NOT EXISTS known_seen ON known (seen)",
  "CREATE TABLE IF NOT EXISTS outcome (at INTEGER NOT NULL, status INTEGER NOT NULL, known INTEGER NOT NULL, grp TEXT NOT NULL)",
  "CREATE INDEX IF NOT EXISTS outcome_at ON outcome (at)",
  "CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT NOT NULL)",
];

function isBlock(status) {
  return status === 403 || status === 429;
}

export class BreakerCore {
  /** @param sql An object with exec(query, ...bindings) that returns { toArray() }. */
  constructor(sql) {
    this.sql = sql;
    for (const statement of SCHEMA) this.sql.exec(statement);
  }

  rows(query, ...bindings) {
    return this.sql.exec(query, ...bindings).toArray();
  }

  get(name, fallback = null) {
    const row = this.rows("SELECT v FROM state WHERE k = ?", name)[0];
    return row ? JSON.parse(row.v) : fallback;
  }

  set(name, value) {
    this.sql.exec(
      "INSERT INTO state (k, v) VALUES (?, ?) ON CONFLICT (k) DO UPDATE SET v = excluded.v",
      name,
      JSON.stringify(value),
    );
  }

  /** Return the breaker status at the time now (milliseconds). */
  status(now) {
    const openUntil = this.get("open_until", 0);
    return {
      open: openUntil > now,
      openUntil,
      trips: this.get("trips", 0),
      consecutiveTrips: this.get("consecutive_trips", 0),
      lastTrip: this.get("last_trip", null),
      alertPending: this.get("alert", null) !== null,
      agent: this.agentStatus(now),
    };
  }

  /** Return the agent request count of the UTC day of the time now. */
  agentStatus(now, limit = AGENT_DAILY_LIMIT) {
    const day = Math.floor(now / DAY_MS);
    const stored = this.get("agent_day", null);
    const count = stored && stored.day === day ? stored.count : 0;
    return { count, limit, resetAt: (day + 1) * DAY_MS };
  }

  /**
   * Count one agent request. Return { allowed, count, limit, resetAt }.
   * A request after the limit is not allowed and does not increase the count.
   * The Durable Object runs one call at a time. Thus the read and the write are one step.
   */
  agentRequest(now, limit = AGENT_DAILY_LIMIT) {
    const current = this.agentStatus(now, limit);
    if (current.count >= limit) return { allowed: false, ...current };
    const count = current.count + 1;
    this.set("agent_day", { day: Math.floor(now / DAY_MS), count });
    return { allowed: true, ...current, count };
  }

  /**
   * Record one origin result. report = { hash, group, status }. A status of 0 means a network error.
   * Return { tripped, status } where status is the breaker status after the record.
   */
  report(report, now) {
    const status = Number(report.status) || 0;
    const hash = String(report.hash ?? "");
    const group = String(report.group ?? "");
    let known = this.rows("SELECT 1 AS x FROM known WHERE h = ?", hash).length > 0;
    if (status === 200) {
      this.sql.exec(
        "INSERT INTO known (h, seen) VALUES (?, ?) ON CONFLICT (h) DO UPDATE SET seen = excluded.seen",
        hash,
        now,
      );
      this.set("consecutive_trips", 0);
    }
    // A 429 is a rate limit. It counts as a block signal for a known URL too.
    if (status === 429) known = true;
    this.sql.exec("INSERT INTO outcome (at, status, known, grp) VALUES (?, ?, ?, ?)", now, status, known ? 1 : 0, group);
    this.sql.exec("DELETE FROM outcome WHERE at <= ?", now - WINDOW_MS);
    this.prune(now);

    const current = this.status(now);
    if (current.open || !isBlock(status)) return { tripped: false, status: current };
    const verdict = this.evaluate(now);
    if (!verdict) return { tripped: false, status: current };
    return { tripped: true, status: this.trip(now, verdict) };
  }

  /** Apply the two rules to the outcomes in the window. Return the verdict or null. */
  evaluate(now) {
    const since = now - WINDOW_MS;
    const total = this.rows("SELECT count(*) AS n FROM outcome WHERE at > ?", since)[0].n;
    const known = this.rows(
      "SELECT count(*) AS n, count(DISTINCT grp) AS g FROM outcome WHERE at > ? AND status IN (403, 429) AND known = 1",
      since,
    )[0];
    const all = this.rows(
      "SELECT count(*) AS n, count(DISTINCT grp) AS g FROM outcome WHERE at > ? AND status IN (403, 429)",
      since,
    )[0];
    const facts = { origin_responses: total, known_blocks: known.n, block_responses: all.n, groups: all.g };
    if (known.n >= KNOWN_MIN_BLOCKS && known.g >= KNOWN_MIN_GROUPS && known.n / total >= KNOWN_MIN_SHARE) {
      return { rule: "known_403", ...facts, groups: known.g };
    }
    if (all.n >= BULK_MIN_BLOCKS && all.g >= BULK_MIN_GROUPS && all.n / total >= BULK_MIN_SHARE) {
      return { rule: "bulk_403", ...facts };
    }
    return null;
  }

  trip(now, verdict) {
    const openUntil = now + PAUSE_MS;
    const trips = this.get("trips", 0) + 1;
    const consecutive = this.get("consecutive_trips", 0) + 1;
    const tripId = `trip-${now}`;
    this.set("open_until", openUntil);
    this.set("trips", trips);
    this.set("consecutive_trips", consecutive);
    this.set("last_trip", { trip_id: tripId, at: now, ...verdict });
    // Start a new window after the pause. Old outcomes must not trip the breaker again at once.
    this.sql.exec("DELETE FROM outcome");
    this.set("alert", {
      kind: "photo_proxy.paused",
      trip_id: tripId,
      paused_at: new Date(now).toISOString(),
      paused_until: new Date(openUntil).toISOString(),
      consecutive_trips: consecutive,
      ...verdict,
    });
    this.set("alert_attempts", 0);
    return this.status(now);
  }

  prune(now) {
    const last = this.get("last_prune", 0);
    if (now - last < PRUNE_EVERY_MS) return;
    this.sql.exec("DELETE FROM known WHERE seen < ?", now - KNOWN_KEEP_MS);
    this.set("last_prune", now);
  }

  /** Close the breaker at once. The owner uses this after a check. */
  reset(now) {
    this.set("open_until", 0);
    this.set("consecutive_trips", 0);
    this.sql.exec("DELETE FROM outcome");
    return this.status(now);
  }

  /** Queue a test alert. The alert path check of the runbook uses it. */
  queueTestAlert(now) {
    this.set("alert", { kind: "photo_proxy.test", trip_id: `test-${now}`, sent_for: "runbook check" });
    this.set("alert_attempts", 0);
  }

  /** Return the alert that waits for delivery, or null. */
  pendingAlert() {
    return this.get("alert", null);
  }

  alertSent() {
    this.sql.exec("DELETE FROM state WHERE k = 'alert'");
    this.set("alert_attempts", 0);
  }

  /** Record a failed delivery. Return the time of the next attempt, or null when no attempt is left. */
  alertFailed(now) {
    const attempts = this.get("alert_attempts", 0) + 1;
    this.set("alert_attempts", attempts);
    if (attempts >= ALERT_MAX_ATTEMPTS) {
      this.sql.exec("DELETE FROM state WHERE k = 'alert'");
      return null;
    }
    return now + ALERT_RETRY_MS;
  }
}
