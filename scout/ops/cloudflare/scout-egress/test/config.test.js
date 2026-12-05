// Config rules for wrangler.toml. The invocation logs must stay off.
// An invocation log holds the request headers, and x-scout-relay-target holds the target query.

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const TOML = readFileSync(new URL("../wrangler.toml", import.meta.url), "utf8");

// Return the key and value lines of one TOML table. Comment lines are removed.
function table(name) {
  const lines = TOML.split("\n").map((line) => line.replace(/#.*$/, "").trim());
  const start = lines.indexOf(`[${name}]`);
  assert.notEqual(start, -1, `wrangler.toml has no [${name}] table`);
  const out = {};
  for (const line of lines.slice(start + 1)) {
    if (line.startsWith("[")) break;
    const match = /^([A-Za-z_]+)\s*=\s*(.+)$/.exec(line);
    if (match) out[match[1]] = match[2].trim();
  }
  return out;
}

test("the invocation logs are off", () => {
  assert.equal(table("observability.logs").invocation_logs, "false");
});

test("no table turns on the invocation logs", () => {
  const code = TOML.split("\n").map((line) => line.replace(/#.*$/, "")).join("\n");
  assert.doesNotMatch(code, /invocation_logs\s*=\s*true/);
});

test("the Worker answers only on its custom domain", () => {
  const top = TOML.split("\n").map((line) => line.replace(/#.*$/, "").trim());
  assert.ok(top.includes("workers_dev = false"));
  assert.ok(top.includes("preview_urls = false"));
});
