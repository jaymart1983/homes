// Target rules: the deny list in code, the host allowlist and the URL form.

import assert from "node:assert/strict";
import { test } from "node:test";

import { checkTarget, DENIED_DOMAINS, forwardHeaders, isDenied, parseAllowedHosts, responseHeaders } from "../lib/rules.js";

const ALLOWED = parseAllowedHosts("api.neutral.invalid, Data.Neutral.invalid. ,,");

test("the deny list holds each portal domain of the plan", () => {
  for (const domain of [
    "redfin.com",
    "zillow.com",
    "realtor.com",
    "homes.com",
    "trulia.com",
    "cdn-redfin.com",
    "rdcpix.com",
    "zillowstatic.com",
    "truliacdn.com",
    "move.com",
    "accela.com",
  ]) {
    assert.ok(DENIED_DOMAINS.has(domain), domain);
    assert.equal(isDenied(domain), true, domain);
    assert.equal(isDenied(`www.${domain}`), true, domain);
    assert.equal(isDenied(`A.B.${domain.toUpperCase()}.`), true, domain);
  }
  assert.equal(isDenied("notredfin.com"), false);
  assert.equal(isDenied("redfin.com.neutral.invalid"), false);
  assert.equal(isDenied("redfin.realtyapi.io"), false);
});

test("the allowlist is parsed to lower-case host names", () => {
  assert.deepEqual([...ALLOWED].sort(), ["api.neutral.invalid", "data.neutral.invalid"]);
  assert.equal(parseAllowedHosts("").size, 0);
  assert.equal(parseAllowedHosts(undefined).size, 0);
  // A portal host in the allowlist is dropped. The deny list wins.
  assert.deepEqual([...parseAllowedHosts("www.redfin.com,api.neutral.invalid")], ["api.neutral.invalid"]);
});

test("an allowed https target passes", () => {
  const result = checkTarget("https://api.neutral.invalid/v1/x?q=1", ALLOWED, "egress.relay.invalid");
  assert.equal(result.ok, true);
  assert.equal(result.host, "api.neutral.invalid");
  assert.equal(result.url, "https://api.neutral.invalid/v1/x?q=1");
  assert.equal(checkTarget("https://DATA.neutral.invalid/", ALLOWED, "egress.relay.invalid").ok, true);
});

test("a portal target is refused with denied_host, also when the allowlist lists it", () => {
  const allowed = new Set(["www.redfin.com", "photos.zillowstatic.com"]);
  for (const target of ["https://www.redfin.com/", "https://photos.zillowstatic.com/a.jpg", "https://ap.rdcpix.com/x"]) {
    assert.deepEqual(checkTarget(target, allowed, "egress.relay.invalid"), { ok: false, reason: "denied_host" }, target);
  }
});

test("a host outside the allowlist is refused with not_allowed", () => {
  for (const target of [
    "https://other.neutral.invalid/",
    "https://sub.api.neutral.invalid/",
    "https://api.neutral.invalid.evil.invalid/",
  ]) {
    assert.deepEqual(checkTarget(target, ALLOWED, "egress.relay.invalid"), { ok: false, reason: "not_allowed" }, target);
  }
});

test("a target with a bad form is refused with bad_target", () => {
  for (const target of [
    "",
    null,
    "api.neutral.invalid/x",
    "http://api.neutral.invalid/",
    "ftp://api.neutral.invalid/",
    "https://user:pw@api.neutral.invalid/",
    "https://api.neutral.invalid:8443/",
    "https://192.0.2.1/",
    "https://[2001:db8::1]/",
    "https://api.neutral.invalid\\@www.redfin.com/",
    "https://api.neutral.invalid/a b",
    "https://api.neutral.invalid/\tx",
    "https://api.neutral.invalid/" + "a".repeat(9000),
    "https://egress.relay.invalid/v1/fetch",
  ]) {
    const allowed = new Set([...ALLOWED, "egress.relay.invalid"]);
    assert.deepEqual(checkTarget(target, allowed, "egress.relay.invalid"), { ok: false, reason: "bad_target" }, String(target));
  }
});

test("forwardHeaders drops relay, hop, Cloudflare and address headers", () => {
  const input = new Headers({
    accept: "application/json",
    "x-api-key": "fake-key-js-0001",
    "content-type": "application/json",
    "user-agent": "ScoutGuide/2 (personal use)",
    host: "egress.relay.invalid",
    "content-length": "10",
    connection: "keep-alive",
    "x-scout-relay-target": "https://api.neutral.invalid/",
    "x-scout-relay-signature": "abc",
    "cf-connecting-ip": "198.51.100.7",
    "cf-ipcountry": "US",
    "cf-ray": "1",
    "x-forwarded-for": "198.51.100.7",
    "x-forwarded-proto": "https",
    "x-real-ip": "198.51.100.7",
    "true-client-ip": "198.51.100.7",
    forwarded: "for=198.51.100.7",
    via: "1.1 x",
    "cdn-loop": "cloudflare",
    cookie: "a=b",
    "proxy-authorization": "x",
  });
  const out = forwardHeaders(input);
  assert.deepEqual([...out.keys()].sort(), ["accept", "content-type", "user-agent", "x-api-key"]);
  for (const value of out.values()) assert.ok(!value.includes("198.51.100.7"));
});

test("responseHeaders drops cookies and marks the answer", () => {
  const out = responseHeaders(
    new Headers({ "content-type": "text/plain", "set-cookie": "a=b", "x-scout-relay": "refused", "retry-after": "5" }),
  );
  assert.equal(out.get("set-cookie"), null);
  assert.equal(out.get("x-scout-relay"), "ok");
  assert.equal(out.get("retry-after"), "5");
  assert.equal(out.get("content-type"), "text/plain");
});
