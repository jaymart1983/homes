# Stalwart mail server: settings and reasons (work package M1)

This folder holds the configuration as code of the `mail` container. Design: `docs/rebuild/design/subsystem-mail.md` sections 5, 6 and 8, with the deltas of `docs/rebuild/PLAN.md` section 11 and the owner decisions (no IMAP, no Tailscale, Cloudflare Email Sending).

Owner steps are in `scout/ops/runbooks/mail.md`.

## Files

| File | Use |
|---|---|
| `apply-config.sh` | Applies every setting. Idempotent. Prints `settings_changed=yes` or `settings_changed=no`. |
| `plan.ndjson.tmpl` | The `stalwart-cli apply` plan. `apply-config.sh` fills the `@@...@@` values from `mail.env` and the fixed addresses. |
| `config.json` | The data store settings. The password comes from the environment variable `STALWART_DB_PASSWORD`, so the file holds no secret. |
| `connect.sieve` | System Sieve script `scout-connect`. The SMTP listener accepts only the worker address. |
| `quarantine.sieve` | User Sieve script `scout-quarantine` of `alerts@`. It files `alert=quarantine` into `Quarantine`. |
| `../../db/init/20-stalwart.sql` | Role `stalwart` and database `stalwart`. |
| `../../host/mail-egress.sh` | Host firewall rules for the network `mail-out` (User Scripts entry). |
| `../../ci/mail.sh` | CI job: static checks, firewall model test, runtime test with a real Stalwart and PostgreSQL. |

## Versions

| Item | Pin | Date | Reason |
|---|---|---|---|
| Server image | `stalwartlabs/stalwart:v1.0.1@sha256:b9da4df8…bb389b` | 2026-10-28 | The newest release that was 14 days old on 2026-11-14. v1.0.2 (2026-11-02), v1.0.3 (2026-11-04) and v1.1.0 (2026-11-09) were too new. v1.0.1 fixes the `config.json` file mode (data store credentials readable by other users). |
| CLI image | `stalwartlabs/cli:1.0.14@sha256:5b70732c…1064e1` | 2026-10-25 | `stalwart-cli apply` and `snapshot`. Distroless, runs as user 65532. |
| Spam rule set | `spam-filter` v3.0.3 | 2026-10-25 | Pinned URL in `SpamSettings.spamFilterRulesUrl`, not `latest`. |

Upgrade rule: change the pin in `scout/ops/compose.yml` and in `apply-config.sh` together (`scout/ops/ci/mail.sh` M-S1 compares them). Make a `pg_dump` of `stalwart` first (`backup.sh --predeploy`). Then run `apply-config.sh`. From v1.0.3, read the release note about `STALWART_UPDATE_ROLE_PERMISSIONS`. The Scout accounts use only the default `User` role, so the new permissions are probably not needed (not verified).

## How the script works

Stalwart 1.x keeps almost all settings in its data store. Only `config.json` is a file. The vendor tool for configuration as code is `stalwart-cli apply` with an NDJSON plan of `upsert`, `update` and `reconcile` operations. These operations are idempotent.

1. `20-stalwart.sql` runs as the PostgreSQL superuser.
2. `config.json` goes to `$SCOUT_MAIL_DIR/etc/` (mode 644, mounted read-only at `/etc/stalwart`).
3. The service `mail` stops. A one-off container starts in recovery mode (`STALWART_RECOVERY_MODE=1`) with a random one-time administrator (`STALWART_RECOVERY_ADMIN`). Recovery mode runs no mail service.
4. The script takes a snapshot, applies the plan, takes a second snapshot and compares the two (keys sorted). This gives `settings_changed`.
5. The one-off container starts again in normal mode, with the one-time administrator, for the steps that need a running server: ASN download off, spam rule set load, DNS blocklists and HTTP lists off, settings reload, Sieve script of `alerts@`, JMAP API keys.
6. `docker compose up -d mail` starts the normal service without the administrator variable.

No permanent administrator account exists. The one-time password exists only while the script runs. It goes to the containers as an environment variable, never as a command-line argument.

## Settings and reasons

Setting names were verified against Stalwart v1.0.1 (`stalwart-cli describe` and real runs in `scout/ops/ci/mail.sh`).

| Object | Setting | Value | Reason |
|---|---|---|---|
| `config.json` (`DataStore`) | `PostgreSql`, host `db`, database `stalwart`, user `stalwart`, `authSecret` = environment variable `STALWART_DB_PASSWORD` | | All mail data in PostgreSQL (design 8). No secret in the file. |
| `BlobStore`, `SearchStore`, `InMemoryStore` | `Default` (unchanged) | | The PostgreSQL data store holds blobs and the search index. |
| `Domain` | `name` = `MAIL_DOMAIN`, `subAddressing` Enabled, `catchAllAddress` null, `allowRelaying` false, DKIM, DNS and certificate management `Manual` | | Plus addresses (design 8). No catch-all: the Worker rejects unknown addresses (M2). The relay signs DKIM (design 6.3), so Stalwart has no DKIM key. |
| `SystemSettings` | `defaultHostname` = `MAIL_HOSTNAME` (default `mail.<domain>`), `defaultDomainId` | | SMTP greeting and `Received` header. |
| `Account` (4 users) | `MAIL_OWNER_NAME` (aliases `postmaster`, `abuse`, `dmarc`), `MAIL_WIFE_NAME`, `alerts`, `scout`. Role `User`. No password. | | Design 8 accounts and aliases. No account has a password, because no person signs in to Stalwart. The Scout app and the worker use API keys. |
| `NetworkListener` (reconcile) | `smtp-ingest` 172.30.240.18:25 (SMTP, no TLS), `jmap-app` 172.30.240.2:8080 (HTTP), `jmap-ingest` 172.30.240.18:8080 (HTTP) | Exactly these three | The default listeners (25, 443, 465, 993, 995, 4190 and 8080 on all addresses) are removed. No IMAP, no submission, no POP3, no ManageSieve (plan section 11). `app` reaches only `mail-app`, so it cannot reach the SMTP listener. |
| `SieveSystemScript` `scout-connect` + `MtaStageConnect.script` | Runs on port 25. Rejects each client except 172.30.240.19 with `554 5.7.1`. | | Design 5.3: the SMTP listener accepts only the worker address. |
| `SenderAuth` | `spfEhloVerify`, `spfFromVerify`, `reverseIpVerify`, `dmarcVerify`, `arcVerify` = `disable` for `remote_ip == 172.30.240.19`, else `relaxed`. `dkimVerify` = `relaxed`. | | Bridge rule (design 5.4). Cloudflare already checked SPF, DMARC and blocklists. The worker address is not the real sender. DKIM checks stay on. |
| `SpamSettings` | `greylistFor` null | | Greylisting off for the bridge (design 5.4). |
| `SpamSettings` | `maxRedirectUrls` 0 | | The server never follows a URL from a message (design 11). |
| `SpamSettings` | `trustContacts` false, `trustReplies` false | | A message with `dmarc=fail` must go to Junk also when it claims to be a reply. The contact rule needs a DMARC pass at Stalwart, and the bridge turns DMARC off, so it had no effect anyway. |
| `SpamSettings` | `spamFilterRulesUrl` = rule set v3.0.3 | | Fixed version. The rule set loads one time, in the GitHub window. |
| `SpamPyzor` | `enable` false | | No collaborative digest service (outbound UDP to a third party). |
| `SpamDnsblServer` (from the rule set) | `enable` false for each | | All DNS blocklists off. The client address is always the private worker address, so IP lists say nothing. Many operators refuse queries from 1.1.1.1 (Spamhaus is one). A lookup of a domain or URL from a message tells the list operator about the message. Cloudflare keeps its own blocklists (design 5.4). `SpamDnsblSettings` limits cannot be 0 (minimum 1). |
| `HttpLookup` (from the rule set) | `enable` false for each | | The rule set adds four lists that the server downloads each day (free-mail domains, disposable domains, PhishTank, OpenPhish). The `mail-out` firewall allows none of these hosts. |
| `Asn` | `Disabled` | | The first normal start turns on a daily download of ASN and country data from GitHub. The firewall blocks it after the first start. |
| `SpamRule` `LOCAL_SCOUT_EDGE` (Header) | Tags `SCOUT_EDGE_FAIL` for `verdict=none`, `dmarc=fail`, or `spf=fail` with `dkim=fail`. Tags `SCOUT_ALERT_QUARANTINE` for `alert=quarantine`. Tags `SCOUT_EDGE_PASS` for `dmarc=pass`. Else `SCOUT_EDGE_SEEN`. | | Junk rule of design 5.4. See "Junk filing" below. |
| `SpamRule` `LOCAL_SCOUT_EDGE_MISSING` (Any) | Tags `SCOUT_EDGE_MISSING` when no `X-Scout-Edge` tag exists | | A message with no ingest verdict is not trusted. |
| `SpamTag` | `SCOUT_EDGE_FAIL` 20, `SCOUT_ALERT_QUARANTINE` 20, `SCOUT_EDGE_MISSING` 20, `SCOUT_EDGE_PASS` -0.5, `SCOUT_EDGE_SEEN` 0 | | 20 is far above the spam threshold 5, so the message goes to Junk. -0.5 equals the rule-set score of `DMARC_POLICY_ALLOW`. |
| `SpamTag` | `AUTH_NA` 0, `DMARC_NA` 0, `SPF_NA` 0, `RCVD_NO_TLS_LAST` 0 | | The bridge causes these tags on each message (checks off, plain SMTP on a private network). Their default scores (1.0, 1.0, 0, 0.1) would push normal mail toward Junk. A rule set update keeps existing tag scores. |
| `SpamSettings` | `scoreSpam` 5, `scoreReject` 0, `scoreDiscard` 0 | | Defaults, set explicitly: no reject and no discard after Cloudflare accepted the message. |
| `MtaRoute` `smarthost` | Relay `smtp.mx.cloudflare.net:465`, `implicitTls` true, `allowInvalidCerts` false. User `api_token`, secret = environment variable `STALWART_RELAY_SECRET`. No credentials while `STALWART_RELAY_SECRET` is empty. | | Cloudflare Email Sending (plan section 11). See "Outbound relay (M4)" below. |
| `MtaOutboundStrategy.route` | `local` for local domains, else `smarthost` | | Vendor recipe (design 6.2). Never direct MX delivery. Port 25 is also dropped by `mail-egress.sh`. |
| `DmarcReportSettings` | `aggregateSendFrequency` `disable`, `failureSendFrequency` `false` | | Each report uses relay quota (design 6.2). |
| `TlsReportSettings` | `sendFrequency` `disable` | | Same reason. |
| `DkimReportSettings`, `SpfReportSettings` | `sendFrequency` `false` | | Same reason. |
| `DnsResolver` | `Cloudflare`, `useTls` false | | All lookups go to 1.1.1.1 and 1.0.0.1 on port 53 (design 8). The container `dns:` setting is the same. |
| `Email` | `encryptAtRest` false, `encryptOnAppend` false | | With encryption at rest, the server and the Scout UI cannot search the body (design 8). |
| `Cache` | `messagesLarge` 0, `groupwareLarge` 0 | | Design 8 resource limits. The container has `mem_limit: 2g`. |
| `DataRetention` | `expungeTrashAfter` 90 days | | Junk retention 90 days (design 5.4). Stalwart uses one setting for Trash and Junk, so Trash also keeps 90 days. `Quarantine` is a normal folder and has no automatic expiry. |
| `Application` WebUI | `enable` false | | No WebUI and no Account Manager. The CLI does all administration. No download of the WebUI bundle from GitHub. |
| `AllowedIp` | 172.30.240.3 (app), 172.30.240.19 (worker) | | Auto-ban must never block the two Scout clients. No password exists to guess. |
| `Tracer` (reconcile) | One `Stdout` tracer, level `info` | | Without a tracer, a server set up by the CLI writes no log. `docker logs` shows it. |

## Junk filing

The design asked for a system Sieve script that files into Junk. Stalwart system scripts cannot use `fileinto` (vendor documentation, "Trusted interpreter"). The Junk decision therefore uses the vendor mechanism for this: a local spam rule adds a tag, and the tag score puts the message above the spam threshold. Stalwart files a spam message into the Junk folder of each recipient at delivery.

The `Quarantine` folder of `alerts@` needs `fileinto`, so it is a user Sieve script of that account (`quarantine.sieve`). A user script runs before the Junk decision. If the script is missing, the tag score still puts the message into Junk, never into the Inbox.

### Contract for the ingest job (M3)

- Remove each `X-Scout-Edge` header of the sender. Then prepend exactly one header.
- Normal form: `X-Scout-Edge: spf=<result>; dkim=<result>; dmarc=<result>; alert=<allowed|quarantine|none>`. Use lower-case results as Cloudflare writes them (`pass`, `fail`, `softfail`, `neutral`, `none`, `temperror`, `permerror`).
- No trusted Cloudflare result (design 5.2, first `Authentication-Results` header not from `mx.cloudflare.net`): `X-Scout-Edge: verdict=none; alert=<...>`.
- Send `EHLO` with a fully qualified name, for example `worker.scoutguide.net`. A bare name gives `HELO_NOT_FQDN` (+2.0).
- Connect from 172.30.240.19 to 172.30.240.18:25, plain SMTP. Any other source address gets `554 5.7.1`.

## Fixed addresses

| Network | Subnet | Dynamic range | Fixed addresses |
|---|---|---|---|
| `mail-app` (internal) | 172.30.240.0/28 | 172.30.240.8/29 | mail .2, app .3 |
| `mail-ingest` (internal) | 172.30.240.16/28 | 172.30.240.24/29 | mail .18, worker .19 |
| `mail-out` | 172.30.240.32/28 | 172.30.240.40/29 | mail .34 |

The same values are in `scout/ops/compose.yml`, `apply-config.sh` and the API key `allowedIps`. `scout/ops/ci/mail.sh` M-S2 compares them.

## JMAP API keys

`apply-config.sh` writes two files in `$SCOUT_SECRETS_DIR` (mode 600):

- `mail_jmap_app`: keys that work only from 172.30.240.3.
- `mail_jmap_worker`: keys that work only from 172.30.240.19.

Each file has `MAIL_JMAP_KEY_<ROLE>=API_...` and `MAIL_JMAP_ACCOUNT_<ROLE>=<JMAP account id>` for `OWNER`, `WIFE`, `ALERTS` and `SCOUT`. The JMAP endpoint is `http://172.30.240.2:8080/jmap/` for `app` and `http://172.30.240.18:8080/jmap/` for `worker`.

- The keys have permission mode `Inherit` of the `User` role (no administrator right). Work packages M3 and M5a can narrow them to `Replace` with only the JMAP permissions that they use.
- To make new keys for one container: delete its key file and run `apply-config.sh`. The script removes the old keys of that container first.
- Each file also has one line `# key <ROLE> id=<key id> created=<time>` for each key. The line is not secret.
  At each run, `apply-config.sh` compares these lines with the keys in Stalwart. If a key is missing or differs
  (a lost database, or a restore of an older dump), the script removes the file, makes new keys and prints a WARNING.
  Then run `import-keys` for the app (`mail-api.md`) and update `worker.env` for the worker (`mail-ingest.md`).
- Compose does not mount the files yet. M3 and M5a add the compose `secrets:` entries, so a deploy before the first `apply-config.sh` run does not fail.

## Outbound relay (M4)

The relay is Cloudflare Email Sending (owner decision, plan section 11). The owner steps are in `scout/ops/runbooks/mail-relay.md`.

| Item | Value | Reason |
|---|---|---|
| Host and port | `smtp.mx.cloudflare.net:465`, implicit TLS | Cloudflare documents port 465 only. No STARTTLS port. |
| Certificate check | `allowInvalidCerts` false | The token must never go to a host with a wrong certificate. CI check M4-R2 proves that Stalwart refuses an untrusted certificate. |
| User name | `api_token` | Cloudflare accepts only this literal user name. `apply-config.sh` sets it when `STALWART_RELAY_SECRET` has a value. It refuses any other `MAIL_RELAY_USER`. |
| Password | A Cloudflare API token with the permission "Email Sending: Edit", in `STALWART_RELAY_SECRET` | Stalwart reads it from the environment. The token is not in the plan, the config folder or a log (CI check M4-R1). |
| Route expression | `local` for local domains, else `smarthost` | Mail between the two personal accounts and app mail stay inside Stalwart. They use no relay quota (CI check M4-R4). |
| DKIM | Cloudflare signs with `d=scoutguide.net` (selector `cf-bounce`). Stalwart does not sign. | Design 6.3: one signature. |
| Return path | Cloudflare uses the `cf-bounce.scoutguide.net` subdomain | SPF aligns on that subdomain (relaxed alignment). |
| Limits | 25 MiB for each message, 50 recipients | `scout/contracts/mail-relay.json`. The compose limits (M7a, M7b) are below them. `tests/mailrelay/test_relay_contract.py` checks the margins. |

Relay errors:

- A rejection during the SMTP session (for example a recipient on the Cloudflare suppression list) is a permanent failure. Stalwart writes a delivery status notice into the Inbox of the sender (CI check M4-R5).
- A bounce after Cloudflare accepted the message goes to the `cf-bounce` return path. Cloudflare says that a hard bounce "will generate a bounce notification to the sender address". This is not verified for SMTP submissions. The owner bounce check in the runbook decides. If no bounce arrives, M7a builds the relay-event path (`scout/scout/mail/relay_events.py`).

## Outbound traffic of the mail container

| Destination | When | Rule |
|---|---|---|
| 1.1.1.1 and 1.0.0.1, port 53 | Always | DNS |
| `smtp.mx.cloudflare.net`, TCP 465 | Always | Relay (M4) |
| `github.com`, `release-assets.githubusercontent.com`, `objects.githubusercontent.com`, TCP 443 | Only while `mail-egress.sh --github-window` is open | First start: spam rule set and the first ASN download |
| Everything else, port 25 and port 80 included | Never | Rejected in `DOCKER-USER` |

`mail-egress.sh` fails closed. It makes the chain `DOCKER-USER` if the chain is missing (a run before Docker).
If the relay name does not resolve, it uses the relay addresses of the old chain. With no old chain (after a
boot), it allows only DNS and exits with 1. The User Scripts entry runs it each 5 minutes (`mail.md` section 3).

## Not verified

- Behavior with the real Unraid kernel and iptables version. The CI test uses a firewall model in network namespaces. The runbook check on the server is the final test.
- Whether Stalwart keeps working with no outbound route for days (no update check was seen in the logs of v1.0.1).
- The exact permission set for a JMAP-only key (design 8 open point). The keys use `Inherit` for now.
- Memory use over 7 days (runbook check).
