# Runbook: optional relay Worker `scout-egress`

Optional part OPT-RELAY (PLAN.md section 13.9). The owner does each step in this runbook. An agent does not deploy the Worker and does not hold the key.

The relay is optional. PLAN.md says: "Optional, not built. Only if a host or the owner needs it." The code is ready, and the switch is off. Do not turn it on without an owner decision.

## 1. What the relay does

- Without the relay, the `worker` container calls each data host (RealtyAPI, Anthropic, government GIS hosts, feeds) from the home address. These hosts are keyed APIs and public feeds. No host is a listing portal.
- With the relay on, the `worker` container sends each data request to `https://egress.scoutguide.net/v1/fetch`. The Worker sends the request from a Cloudflare address and streams the answer back. The home address then contacts only Cloudflare.
- The Python egress client keeps all its checks: deny list, allowlist, path prefixes, global pause, budget, gap and ledger. The relay changes only the route of a request that passed these checks.
- The Worker checks again:
  1. An HMAC signature on each request, with a 60-second time limit.
  2. Its own copy of the portal deny list. No setting can change it.
  3. Its own host allowlist (`ALLOWED_HOSTS` in `wrangler.toml`).
- The Worker follows no redirect, removes cookies and removes each address header (`X-Forwarded-For`, `CF-Connecting-IP` and others).
- The ledger `jobs.request_log` keeps the target host, not the relay host.
- A relay refusal gives the ledger outcome `network_error`. It does not pause the provider. A 403 or 429 from the data host passes through and pauses the provider as usual.

Code:

| File | Content |
|---|---|
| `scout/ops/cloudflare/scout-egress/worker.js` | Worker entry |
| `scout/ops/cloudflare/scout-egress/lib/*.js` | Signature, target rules, handler |
| `scout/ops/cloudflare/scout-egress/wrangler.toml` | Name, custom domain, host allowlist |
| `scout/scout/egress/relay.py` | Switch, signature, httpx transport, command line |
| `scout/contracts/egress-relay.json` | Signature contract and test vectors for both sides |
| `scout/ops/env/worker.env.example` | The four relay settings with no value |

## 2. Safety rules

1. Do not run a plain `wrangler dev` with this Worker. The local runtime sends each request from the home address. CI fails if a script or a config file contains it.
2. Use only `wrangler deploy`. If a live test is necessary, use `wrangler dev --remote`.
3. Do not make a `.dev.vars` file in the Worker folder. CI fails if the file exists.
4. Do not paste the key in a chat, a ticket, a commit or a note.
5. Do not add a listing portal host to `ALLOWED_HOSTS`. The Worker drops it, but the line is a wrong signal.
6. Each host in `SCOUT_EGRESS_RELAY_DIRECT_HOSTS` skips the relay. Add a host there only with an owner yes.
7. Do not turn on the invocation logs. Keep `invocation_logs = false` in `wrangler.toml`. An invocation log holds the request headers. The header `x-scout-relay-target` holds the full target URL with its query. Some providers (Ticketmaster, Census) put an API key in the query. Cloudflare does not redact this header.
8. Use only `wrangler tail scout-egress --format pretty` to watch the Worker. Do not use `--format json`. The JSON events hold the request headers with the target URL and its query.
9. If a Cloudflare log or tail event shows the value of `x-scout-relay-target`, treat it as a key leak. Rotate the API key of that provider. Then set `invocation_logs = false` again and do step 6.3.

## 3. What you need

- The Cloudflare account with the zone `scoutguide.net`.
- A computer with Node 26.13 or later and the repository.
- Access to `/mnt/user/appdata/scout/env/worker.env` on the Unraid host.
- Wrangler version `4.156.0` (published 2026-10-29). Each command below uses `npx --yes wrangler@4.156.0`. Do not use a newer version without a 14-day date check.
- Plan: the Workers Free plan has a CPU limit of 10 ms for each request. A large RealtyAPI page (5 to 7 MB) can go above it (not tested). Workers Paid is active (purchased 2026-11-14), so the limit is higher.

## 4. Make the key

1. On the Mac, run this command:

   ```
   openssl rand -base64 32
   ```

2. Keep the output in your password manager with the name `scout egress relay key`.
3. Use the same value in step 6.4 and in step 7.2.

## 5. Make the host allowlist

1. On the Unraid host, print the provider hosts:

   ```
   /mnt/user/appdata/scout/ops/dc.sh exec -T worker python -m scout.egress.relay hosts
   ```

   The output is one line of host names, separated by commas. The command removes portal hosts, IP addresses and the direct hosts of step 7.2.
   Add `--enabled-only` to get only the hosts of enabled providers.

2. On the Mac, open `scout/ops/cloudflare/scout-egress/wrangler.toml`.
3. Replace the value of `ALLOWED_HOSTS` with the line from step 5.1. Save the file.
4. Do step 5 and step 6.3 again each time a new provider host goes into `jobs.provider`.

## 6. Deploy the Worker

1. Open a terminal in the Worker folder:

   ```
   cd scout/ops/cloudflare/scout-egress
   ```

2. Sign in to Cloudflare. A browser window opens. Select "Allow".

   ```
   npx --yes wrangler@4.156.0 login
   ```

3. Deploy the Worker. This step also makes a proxied DNS record for the custom domain `egress.scoutguide.net`.

   ```
   npx --yes wrangler@4.156.0 deploy
   ```

   The output shows the route `egress.scoutguide.net (custom domain)`.

4. Set the key as the Worker secret. Paste the key from step 4 when wrangler asks for the value.

   ```
   npx --yes wrangler@4.156.0 secret put RELAY_KEY
   ```

   Before this step, the Worker refuses each request with HTTP 503 and the reason `no_key`. It sends no request without a key.

5. In the Cloudflare dashboard, go to DNS, then Records. Make sure that `egress` has the orange cloud (proxied).
6. Make sure that no `A` or `AAAA` record for `egress` points to the home address.

## 7. Turn on the relay in the worker

1. On the Unraid host, open `/mnt/user/appdata/scout/env/worker.env` with `nano`.
2. Add or change these lines. Write the key from step 4 after `SCOUT_EGRESS_RELAY_KEY=`.

   ```
   SCOUT_EGRESS_RELAY=on
   SCOUT_EGRESS_RELAY_URL=https://egress.scoutguide.net
   SCOUT_EGRESS_RELAY_KEY=<key from step 4>
   SCOUT_EGRESS_RELAY_DIRECT_HOSTS=img.scoutguide.net
   ```

   `img.scoutguide.net` is the photo Worker. It is already on Cloudflare, so a direct call shows nothing new. A Worker-to-Worker call in one zone is not tested.

3. Save the file. Restart the worker:

   ```
   /mnt/user/appdata/scout/ops/dc.sh up -d --force-recreate --no-deps worker
   ```

4. Check the switch. The output never shows the key.

   ```
   /mnt/user/appdata/scout/ops/dc.sh exec -T worker python -m scout.egress.relay status
   ```

   Pass condition: `relay: on`, `relay host: egress.scoutguide.net`, `key: set (32 bytes)`, `direct hosts: img.scoutguide.net`.

5. Read the worker log. The line "The egress relay is on." must be there. A bad setting stops the worker with a `RelayConfigError` line that names the setting.

   ```
   /mnt/user/appdata/scout/ops/dc.sh logs --tail 20 worker
   ```

## 8. Checks with no request to a data host

These checks send requests to the relay only. The relay refuses each one before it sends anything. Run them on the Mac or on the Unraid host.

| # | Command | Pass condition |
|---|---|---|
| 8.1 | `curl -s -D - -o /dev/null https://egress.scoutguide.net/` | `HTTP/2 404`, `x-scout-relay: refused`, `x-scout-relay-reason: not_found` |
| 8.2 | `curl -s -D - -o /dev/null https://egress.scoutguide.net/v1/fetch` | `HTTP/2 401`, `x-scout-relay-reason: no_signature` |
| 8.3 | `curl -s -D - -o /dev/null -H 'x-scout-relay-target: https://www.redfin.com/' -H 'x-scout-relay-time: 1' -H 'x-scout-relay-signature: AAAA' https://egress.scoutguide.net/v1/fetch` | `HTTP/2 401`, `x-scout-relay-reason: stale_time`. The Worker sends no request to the portal. |
| 8.4 | `curl -s -o /dev/null -w '%{http_code}\n' https://scout-egress.<account>.workers.dev/` | No answer from the Worker (`workers_dev = false`) |

## 9. Owner tests with a data host (research `cloudflare-platform.md` section 10)

Each test sends real requests through the relay. Test CF1 uses 1 RealtyAPI credit. Do the tests only with an owner yes.

| # | Test | Pass condition | Result rule |
|---|---|---|---|
| CF1 | Run one RealtyAPI request through the worker with the relay on (1 credit). Watch the Worker log with `npx --yes wrangler@4.156.0 tail scout-egress --format pretty`. Do not use `--format json` (safety rule 2.8). | HTTP 200. Same rows as a direct call. No `EXCEEDED_CPU` in the log. The `jobs.request_log` row has the RealtyAPI host and outcome `ok`. | Pass: keep the relay for RealtyAPI. Fail on CPU: use Workers Paid limits, or add the host to the direct list with an owner yes. |
| CF2 | Run one job for each government, event, news and place provider. | HTTP 200 for each host | Each failed host: add it to `SCOUT_EGRESS_RELAY_DIRECT_HOSTS` with an owner yes, or find another host. |
| CF3 | Ledger check after 24 hours | `SELECT host, outcome, count(*) FROM jobs.request_log WHERE at > now() - interval '24 hours' GROUP BY 1, 2` shows no `network_error` rows from relay refusals | Each `network_error`: read the Worker log. Section 11 gives the reasons. |
| CF4 | Packet capture (E-13) after 24 hours with the relay on | The worker contacts the Tunnel, DNS, R2, `egress.scoutguide.net` and the direct hosts only | Each other host: find the sender. |

Note for E-13: with the relay on, the capture shows Cloudflare addresses for `egress.scoutguide.net` in place of the data hosts. Add `egress.scoutguide.net` to the expected host list of the capture check.

## 10. Turn off the relay

1. On the Unraid host, open `/mnt/user/appdata/scout/env/worker.env`.
2. Set `SCOUT_EGRESS_RELAY=off`. Save the file.
3. Restart the worker:

   ```
   /mnt/user/appdata/scout/ops/dc.sh up -d --force-recreate --no-deps worker
   ```

4. Check that `python -m scout.egress.relay status` shows `relay: off`.
5. Optional: remove the Worker with `npx --yes wrangler@4.156.0 delete scout-egress`. Then remove the DNS record `egress` if it is still there.

## 11. Refusal reasons

The Worker sets `x-scout-relay-reason` on each refusal. The worker log shows the reason in the line "The relay did not send the request to <host>" or "The relay got no answer from <host>".

| Reason | Cause | Action |
|---|---|---|
| `no_key` | The Worker secret `RELAY_KEY` is missing or shorter than 32 bytes. | Do step 6.4. |
| `no_allowlist` | `ALLOWED_HOSTS` is empty. | Do step 5 and step 6.3. |
| `no_signature` | The request has no target or no signature header. | Check that the request came from the worker. |
| `stale_time` | The worker clock and the Cloudflare clock differ by more than 60 seconds. | Check NTP on the Unraid host. |
| `bad_signature` | The key in `worker.env` and the Worker secret are different. | Do step 6.4 and step 7.2 again with the same key. |
| `too_large` | The request body is larger than 10 MiB. | Add the host to the direct list with an owner yes. |
| `bad_target` | The target is not https on port 443, has an IP address, or names the relay. | A code error. Write an issue. |
| `denied_host` | The target is a listing portal or a permit portal. | Stop. The Python client must refuse this first. Write an issue and set the global pause. |
| `not_allowed` | The host is not in `ALLOWED_HOSTS`. | Do step 5 and step 6.3. |
| `upstream_failed` | The Worker sent the request, but no answer came from the data host. | Read the Worker log. Try again later. |

## 12. Change the key

1. Make a new key with step 4.
2. Do step 6.4 with the new key.
3. Do step 7.2 and step 7.3 with the new key at once. Requests between the two steps fail with `bad_signature`. The ledger records them as `network_error`. The provider does not pause.
