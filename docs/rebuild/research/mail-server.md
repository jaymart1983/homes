# Research: an open-source mail server for the Unraid server

Date: 2026-11-14.
Topic: mail server for the Scout Guide rebuild.
Scope: analysis and plan only. This report changes no code and no DNS record.

This report replaces the recommendation in `docs/rebuild/research/email.md` (Purelymail, Fastmail).
The owner rejected a hosted mailbox provider on 2026-11-14.
All other facts in that report stay valid. This report uses them and does not repeat them.

Method:

- I read `docs/rebuild/research/email.md`, `docs/rebuild/code/mail.md` and `docs/rebuild/code/infra-docs.md`.
- I read release data, contributor data and README files from the eight GitHub repositories with the GitHub API.
- I read the Stalwart documentation for version 1.x (17 pages), two Cloudflare pages, one NLnet page and one independent review.
- I ran 4 web searches.
- I did not read `.env`, `CREDENTIALS.local.txt` or the file `realtyapi`. I did not use SSH. I started no container.
- I sent no request to a listing portal.

Labels in this report:

- **GK** = general knowledge. I did not check the fact in this session.
- **Estimate** = my calculation or judgment, not a measured or published value.
- **Not found** = I looked and did not find the fact.

---

## 1. Summary

1. **Three network facts control the design.** They apply to each server in this report.
   - A Cloudflare Tunnel public hostname carries HTTP only. For other TCP, Cloudflare requires `cloudflared` on the client device. Sender mail servers do not have it. Phone mail apps do not have it.
   - So inbound SMTP cannot arrive through the Tunnel. IMAP and SMTP submission for a phone mail app cannot use the Tunnel.
   - HTTP can use the Tunnel. The Scout UI, a webhook and JMAP are HTTP.
2. **The mail server needs no port 25 at home.** Inbound mail arrives at Cloudflare Email Routing. A Worker sends each raw message by HTTPS to the Scout backend. The backend gives the message to the mail server on the Docker network. Outbound mail goes to a relay host on port 465 or 587.
3. **Recommendation: Stalwart, Community edition, version 1.1.0.** One container. It stores all data in a separate database on the Scout PostgreSQL server. The Scout backend uses JMAP.
4. **Fallback: docker-mailserver 17.0.0** (Postfix, Dovecot, Rspamd in one container). The Scout backend then uses IMAP and SMTP submission.
5. **The recommendation adds one container.** The count becomes: app, database, worker, mail server, plus the tunnel connector.
6. **Cost: 0 USD each month** for the software, Cloudflare Email Routing and a relay free plan (estimate, see section 11).
7. **Largest risks:**
   - Stalwart 1.0.0 is 19 days old on the date of this report.
   - The Stalwart requirements page asks for a static public IP address and port 25. This deployment is outside that documented model. The relay part is documented. The inbound bridge is a Scout design.
   - A phone mail app such as Apple Mail cannot reach the mailboxes through the Tunnel. See section 8.3.
8. **"Build mail into the app" is possible but I do not recommend it.** It saves one container. It loses the spam filter, the send queue, search, standard protocols and the tested MIME code. See section 10.

---

## 2. Network facts that apply to each server

### 2.1 What the Cloudflare Tunnel can carry

| Traffic | Through the Tunnel? | Evidence |
|---|---|---|
| HTTPS to the Scout UI and API | Yes | Current system. `infra-docs.md` section 5.4. |
| HTTPS webhook from a Worker to the backend | Yes | It is a normal HTTPS request to `app.scoutguide.net`. |
| JMAP (HTTP) | Yes | JMAP is JSON over HTTP. |
| Inbound SMTP from sender mail servers (port 25) | **No** | Cloudflare: for arbitrary TCP, `cloudflared` must be "installed on the host and client machines". |
| IMAP 993 and SMTP 465 from a phone mail app | **No** | Same rule. The phone needs `cloudflared`, WARP or a VPN. |

Source: https://developers.cloudflare.com/cloudflare-one/access-controls/applications/non-http/cloudflared-authentication/arbitrary-tcp/

The Cloudflare use-case page names Spectrum for public TCP. Spectrum is a separate paid product. I did not check its price.

### 2.2 The mail path that satisfies the constraints

```
Inbound   sender -> MX of scoutguide.net (Cloudflare Email Routing)
                 -> Email Worker -> HTTPS POST (raw bytes) through the Tunnel
                 -> Scout backend /mail/inbound
                 -> SMTP on the Docker network -> mail server -> mailbox

Outbound  Scout UI -> Scout backend -> mail server queue
                 -> relay host, port 465 or 587, with authentication
                 -> recipient

Read      Scout UI -> Scout backend /mail/* -> mail server (JMAP or IMAP, Docker network)
```

Properties:

- The MX records name Cloudflare. The home IP address is in no mail DNS record.
- The home server makes no connection on port 25.
- The home server contacts only Cloudflare and the relay provider for mail.
- The mail server needs no public hostname. Only the Scout backend connects to it.

### 2.3 The inbound bridge (Worker)

Facts:

- The Worker receives `from`, `to`, `headers`, `raw` (a byte stream) and `rawSize`. Source: https://developers.cloudflare.com/email-routing/email-workers/runtime-api/
- The inbound size limit is 25 MiB (same page, and `email.md` section 5).
- The page shows a `try`/`catch` pattern with `forward()` as the backup and then `setReject()`.
- The page does not state the result when the handler throws.
- A Worker can call `fetch()` (GK). The page does not say this.
- Email Routing is free (`email.md` section 5).

The current Worker fails for three reasons (`mail.md` W1 to W4): it decodes bytes as text, it truncates at 1,000,000 characters, and it has no error path.
The new Worker must do these things:

1. Read `raw` as bytes, not as text. Do not truncate.
2. Send the bytes, the envelope sender and the envelope recipient to the backend with a shared secret in a header.
3. On an HTTP failure, keep the message. Two methods are possible:
   - Write the bytes to an R2 bucket first. The backend deletes the object after delivery. The backend also reads the bucket each 5 minutes. R2 has a free allowance (GK, not checked in this session).
   - Or call `forward()` to a verified backup address when the POST fails.
4. Never call `setReject()` for a home-server failure. A reject makes a bounce at the sender.

The Worker has no MIME parser. The mail server parses the message.
Keep the Worker file, its `wrangler` configuration and the routing rules in the repository (`mail.md` W13).

### 2.4 Effect of the bridge on sender checks

The mail server sees the backend as the SMTP client. It does not see the IP address of the real sender.

- An SPF check at the mail server gives a wrong result.
- An IP blocklist check at the mail server has no value.
- A DKIM check still works. It uses the message content.
- Cloudflare rejects inbound mail that fails SPF and DKIM together, and mail that fails the sender DMARC policy (`mail.md` S4).

Rule for each server: disable SPF checks, IP reputation checks and greylisting for sessions from the backend address. Keep DKIM checks and the content spam filter.
I did not test this configuration on any server. It is a test item for the plan.

### 2.5 Alternatives that I rejected

| Alternative | Why rejected |
|---|---|
| Open port 25 on the home router, MX to the home IP address | The home IP address becomes public in DNS. It conflicts with "public access goes through the Cloudflare Tunnel". It needs a static address. |
| A small VPS as MX relay with a VPN to the home server | It conflicts with "all parts run on the Unraid server". It adds a monthly cost. |
| An inbound webhook from a mail vendor (Resend inbound, Postmark inbound) | One more vendor in the inbound path. Cloudflare already holds the DNS zone and has the function. |

---

## 3. Question 1: project facts

Release data and contributor data: GitHub API, read on 2026-11-14.

| Server | Language | License | Latest release | Release frequency | Maintainers | Funding | Security audit | Containers | RAM |
|---|---|---|---|---|---|---|---|---|---|
| **Stalwart** | Rust | AGPL-3.0 (Community). Enterprise parts use the Stalwart Enterprise License. | v1.1.0, 2026-11-09 | 8 releases from 2026-10-05 to 2026-11-09. First stable release 1.0.0 on 2026-10-26. | Stalwart Labs. One person (`mdecimus`) has 1,746 commits. The next human contributor has 5. The vendor says it has a full-time team. It gives no size. | NLnet NGI0 Entrust, 2022-12 to 2023-12. A second NLnet grant in 2025 (vendor statement). Enterprise subscriptions. Sponsors. The vendor says it declined venture capital. | Two. Radically Open Security, 2023: no vulnerability found. Second audit, 2025-09: 7 issues (2 high, 5 low). The vendor says it fixed the 2 high issues in 4 hours. One low issue stays partly open. | 1 | No stated minimum. With default settings the cache limits total about 1.4 GiB on a 2 GiB host, without the large-account caches. Estimate for this app: 300 to 700 MiB. |
| **mox** | Go | MIT | v0.0.17, 2026-08-19 | Irregular. v0.0.15 was on 2025-04-18. Then 16 months with no release. | One person (`mjl-`, 1,067 commits). | NLnet grants: 2023/2024, 2024, 2024/2025. | Not found. | 1. The README says Docker is "not recommended" and needs host networking. | The README says a machine with 512 MB is sufficient. |
| **Maddy** | Go | GPL-3.0 | v0.9.7, 2026-11-05 | 8 releases in 2026. | One person (`foxcpp`, 1,548 commits). | Not found. | Not found (no dedicated search). | 1 | Not found. |
| **docker-mailserver** | Shell scripts around Postfix, Dovecot, Rspamd | MIT | v17.0.0, 2026-11-05 | 1 to 3 releases each year. v16.0.0 on 2026-08-30. v15.1.0 on 2025-08-12. | A volunteer team. Top contributors: `georglauterbach`, `tomav`, `polarathene`. | Not found. | Not found (no dedicated search). | 1 | Minimum: 1 vCore, 512 MB, with ClamAV off. Recommended: 1 vCore, 2 GB, swap. |
| **Mailu** | Python plus Postfix, Dovecot, Rspamd, nginx | MIT | 2024.06.68, 2026-11-08 | Several patch releases each month on the 2024.06 line. No new release line since 2024.06. | `nextgens`, `kaiyou`, `Diman0`. | Not found. | Not found (no dedicated search). | About 6 to 10 (estimate from the repository folders: admin, nginx, dovecot, postfix, rspamd, redis, resolver, webmail, optional parts). | The setup page gives two sets: 1 GB memory plus 1 GB swap, and 3 GB memory plus 1 GB swap. I did not read the labels. |
| **mailcow** | PHP UI plus Postfix, Dovecot, Rspamd, SOGo, MariaDB | GPL-3.0 | 2026-11, 2026-11-05 | About one release each month. | `andryyy`, `FreddleSpl0it`, `DerLinkman`. A company supports the project (GK). | Paid support (GK). | No audit of mailcow alone found. Cure53 tested a mailcow-based template for Delta Chat in 2023 and found 8 issues (search result, not read). Third parties reported an RCE in 2024 and XSS defects (search result). | 18 services in the compose file. | Minimum 6 GiB plus 1 GiB swap (`email.md` section 6). |
| **Mail-in-a-Box** | Python and shell on Ubuntu | CC0-1.0 | v77, 2026-09-26 | 3 to 4 releases each year. | One primary person (`JoshData`, 1,331 commits). | Not found. | Not found (no dedicated search). | Not a container. It needs "a completely fresh" Ubuntu 22.04 machine. | Not checked. |
| **Postal** | Ruby | MIT | 3.3.7, 2026-06-03 | 3 releases in 2026. No release from 2024-06 to 2026-02. | `adamcooke`, `adamkrystal`. | Not found. | Not found (no dedicated search). | Several plus MariaDB (GK). | Minimum 4 GB, 2 CPU cores, 25 GB disk. |

Notes:

- Stalwart moved its test code to a private repository in October 2026. The vendor says that each release stays public under AGPL-3.0. The vendor says that it will not change to a source-available license. Source: https://stalw.art/blog/protecting-stalwart/
- Stalwart 1.0.0 has a new database layout. A 0.16 installation cannot upgrade in place. The vendor says that the schema is now final and later upgrades are in place.
- Postal is not a mailbox server. Its documentation calls it "a mail delivery platform for use by websites & web servers". It has no IMAP.

---

## 4. Question 2: functions

"-" means no. "?" means not found.

| Server | SMTP | IMAP | JMAP | POP3 | Sieve | Web administration | Built-in webmail | API for other programs |
|---|---|---|---|---|---|---|---|---|
| Stalwart | Yes | Yes (IMAP4rev1, rev2) | Yes (mail, submission, Sieve, WebSocket, push) | Yes | Yes, with ManageSieve | Yes (WebUI) | Not found in the documentation. Third-party JMAP webmail projects exist for Stalwart. | JMAP for mail. JMAP for management (`urn:stalwart:jmap`). `/api` endpoints. Webhooks with HMAC-SHA256 signature. |
| mox | Yes | Yes | - (on the roadmap) | - (not planned) | - (on the roadmap. It has "Rulesets".) | Yes | Yes. The vendor page calls it early-stage. It has no HTML compose. | HTTP/JSON "webapi": send, get a message, change flags, move, delete. Webhooks for inbound and outbound events. I found no list method and no search method. |
| Maddy | Yes | Yes. The README calls IMAP storage "beta". | - | - (GK) | ? | - (command line, GK) | - | - (GK) |
| docker-mailserver | Yes | Yes | - | Yes | Yes ("basic Sieve support") | - (configuration files and a setup script) | - | - |
| Mailu | Yes | Yes | - | Yes (GK) | Yes (GK) | Yes | Yes (Roundcube or SnappyMail) | REST API for administration with a token. No mail read API except IMAP. |
| mailcow | Yes | Yes | - | Yes (GK) | Yes (GK) | Yes | Yes (SOGo) | REST API for administration (GK). |
| Mail-in-a-Box | Yes | Yes | - | ? | Filter rules through Roundcube and Dovecot | Yes (GK) | Yes (Roundcube) | Administration API (GK). |
| Postal | Yes (delivery and inbound routes) | - | - | - | - | Yes | - | HTTP API (GK). Webhooks for delivery events. |

| Server | Spam filter | DKIM | DMARC | ARC | Encryption at rest | Full-text search |
|---|---|---|---|---|---|---|
| Stalwart | Built in: rules, statistical classifier, DNS blocklists, Pyzor, greylisting. The AI classifier is Enterprise only. | Sign and verify | Yes | Inbound verification only (vendor table) | Yes: blob encryption with a server key, and OpenPGP or S/MIME for each user | Built in. It indexes PDF and office attachments. PostgreSQL can hold the index. |
| mox | Built in: Bayesian filter and sender reputation for each user | Yes | Yes | - (on the roadmap) | - (on the roadmap) | ? |
| Maddy | No built-in content filter. Rspamd integration (GK). | Yes | Yes | ? | ? | ? |
| docker-mailserver | Rspamd, or Amavis with SpamAssassin | Yes (OpenDKIM or Rspamd) | Yes (OpenDMARC or Rspamd) | Through Rspamd (GK) | - (GK) | Optional. Version 17 removed Xapian. The documentation describes Solr. |
| Mailu | Rspamd | Yes | Yes | ? | ? | Yes, with attachments |
| mailcow | Rspamd | Yes | Yes | Through Rspamd (GK) | Dovecot mail encryption (GK) | Yes (GK) |
| Mail-in-a-Box | SpamAssassin and greylisting | Yes (OpenDKIM) | Yes | ? | - (GK) | ? |
| Postal | Integration with SpamAssassin or Rspamd | Yes (GK) | ? | ? | ? | Not applicable |

Stalwart encryption at rest for each user has a cost. The server cannot search the body of an encrypted message. The Scout backend then also cannot read the body. Do not enable it if the Scout UI must show and search mail.

---

## 5. Question 3: reputation for design

### 5.1 Independent evidence

| Evidence | Server | What it says | Source |
|---|---|---|---|
| Security audit, 2023 | Stalwart | Radically Open Security made a code review and a penetration test. The vendor reports no vulnerability. The auditor gave one recommendation about secrets in the configuration file. | https://stalw.art/blog/security-audit/ |
| Security audit, 2025 | Stalwart | Test from 2025-09-09 to 2025-09-25 on v0.13.2. 7 issues: 2 high (CVE-2025-59045, CVE-2025-61600), 5 low. The vendor published the report. | https://stalw.art/blog/security-audit-2025/ |
| Grant decision | Stalwart | NLnet funded "Stalwart Mail Server" from the NGI0 Entrust fund, 2022-12 to 2023-12. | https://nlnet.nl/project/Stalwart/ |
| Grant decisions | mox | Three NLnet grants, 2023 to 2025. | https://github.com/mjl-/mox (README, Sponsors) |
| Technical review, 2025-04-28 | mox, Stalwart, Maddy, Chasquid | SIDN is the registry of the `.nl` domain. It tested four servers. See below. | https://www.sidn.nl/en/news-and-blogs/four-modern-mail-systems-for-self-hosting |
| Audit of a related product, 2023 | mailcow | Cure53 tested a mailcow-based template for Delta Chat. 8 issues. | Search result. I did not read the report. |

The SIDN review (it tested mox 0.0.14, Stalwart 0.11.7 and Maddy 0.8.1):

- **mox:** the most complete support for security standards of the four. Easy to install. The review calls it "an ideal server for SOHO/SME users".
- **Stalwart:** a polished web interface. Written in Rust. Spam protection in each edition. Weak points: very many settings, and no DANE records for publication.
- **Maddy:** the review says "we would advise against using Maddy in a production environment for now". The maintainer calls the IMAP storage beta.

### 5.2 Assessment

1. **Stalwart** has the strongest independent record: two audits and two grants. It uses a memory-safe language. It implements current standards (JMAP, IMAP4rev2). Weak points:
   - Version 1.0.0 is 19 days old. Five releases came in the 15 days after it.
   - One person wrote almost all commits.
   - The test code is private since October 2026. An outside person cannot run the vendor tests.
   - The two audits tested older versions (0.x). The vendor says that it orders an audit after each large rewrite. I found no audit of 1.x.
2. **mox** has a good design record: three grants, a positive independent review and code that refers to the RFC text. Weak points: one maintainer, a 16-month release gap, no audit found, no JMAP.
3. **Postfix, Dovecot and Rspamd** have the longest production record among mail administrators (GK). docker-mailserver, Mailu, mailcow and Mail-in-a-Box package them. The package projects have no audit that I found. Their quality depends on the package scripts.
4. **Maddy** is not ready for mailbox storage by its own statement.
5. **Postal** has a different purpose.

Limit: I found little current discussion among mail administrators about Stalwart 1.x. One search returned news items and one hosting-provider comparison. No forum result gave a clear verdict.

---

## 6. Question 4: operation with no direct use of port 25

"Inbound, local" means: the server accepts mail from the Scout backend on the Docker network.

| Server | Outbound through a relay host | Inbound, local SMTP or LMTP | Inbound by HTTP | Verdict |
|---|---|---|---|---|
| Stalwart | Yes. A `Relay` route plus a `route` expression. The documentation has a recipe "Send all outgoing mail through a smart host". | Yes. A listener can use `smtp` or `lmtp` and can bind each port. | Yes, with JMAP `Email/import` (RFC 8621, GK). This method skips the spam filter and Sieve (estimate). | **Possible.** |
| mox | Yes. "Transports" and "Routes". The README warns that some relays change the Message-ID and break the DKIM signature. | SMTP on a listener. No LMTP found. | Not found. The webapi sends mail and changes stored mail. | Possible. The junk filter uses the sender IP address. The README says host networking is important for that reason. The bridge removes that data. |
| Maddy | Yes (`target.smtp`, GK) | Yes (SMTP and LMTP endpoints, GK) | - | Possible, but the storage is beta. |
| docker-mailserver | Yes. `DEFAULT_RELAY_HOST`, `RELAY_HOST`, `RELAY_PORT`, `RELAY_USER`, `RELAY_PASSWORD`. The documentation has pages for relay hosts and for Amazon SES. | Yes. Postfix on port 25 inside the Docker network. | - | **Possible.** |
| Mailu | Yes. `RELAYHOST`. | Yes (SMTP at the front container, GK). | - | Possible. |
| mailcow | Yes (relay hosts in the UI, GK). | Yes (Postfix, GK). | - | Possible. Too large. |
| Mail-in-a-Box | No supported setting found. The README says that it does not aim to be customizable. | It expects a machine with its own public address. | - | Not viable. |
| Postal | Yes (SMTP relay setting, GK). | Yes (SMTP). | Yes (HTTP endpoints for inbound routes, GK). | Possible, but it stores no mailbox. |

Note for each server: the vendor documents expect port 25. Stalwart lists "a static public IP address" and port 25 "open in both directions" as requirements. Source: https://stalw.art/docs/install/requirements
The relay configuration is a documented exception for outbound mail. The local inbound path is permitted by the listener design. No vendor documents the full bridge design.

---

## 7. Question 5: storage and backup

| Server | Storage | Can it use the Scout PostgreSQL server? | Backup |
|---|---|---|---|
| Stalwart | Selectable. Data store: RocksDB, PostgreSQL, MySQL, SQLite, FoundationDB. Blob store: the data store, a file system or S3. Search store: internal, PostgreSQL and others. | **Yes.** One PostgreSQL database can hold data, blobs and the search index. The default database name is `stalwart`. The default role is `stalwart`. Stalwart creates its tables in the first schema of the role search path. So a separate database or a separate schema is possible. | With PostgreSQL: `pg_dump` gives a consistent export while the database runs. The vendor says this suits small installations. Also copy `/etc/stalwart/config.json`. With RocksDB: a file system snapshot, or stop the server and copy the directory. A copy of a running directory is not a backup. |
| mox | Message files plus one bbolt database file for each account. | No. | `mox backup` makes a consistent copy with hard links. |
| Maddy | SQL index (SQLite or PostgreSQL) plus message files (GK). | Partly: the index only (GK). | Database dump plus file copy (GK). |
| docker-mailserver | Maildir files. Configuration files. "No SQL database." | No. | Copy the four volumes: mail data, mail state, logs, configuration. |
| Mailu | Maildir files. An administration database: SQLite, PostgreSQL or MySQL. | Partly: accounts and settings only. | Database dump plus file copy. |
| mailcow | Maildir files in a volume. Its own MariaDB container. | No. | A helper script in the project (GK). |
| Mail-in-a-Box | Maildir files and SQLite. | No. | Built-in backup with duplicity. |
| Postal | MariaDB. The documentation says MySQL is not supported. | No. | Database dump. |

Facts for the Stalwart and PostgreSQL combination:

- PostgreSQL 15 and later: the role needs the `CREATE` right on the schema.
- Stalwart creates no extension and no sequence.
- The vendor benchmark measured about 1.45 GB of disk for each 1 GB of mail on PostgreSQL. RocksDB used about 0.95 GB.
- In a vendor load test with 500 accounts, the Stalwart process stayed at about 650 MiB with PostgreSQL. PostgreSQL keeps its cache in its own processes.
- The 1.0.0 release notes say that the key layout is new. The tables are an internal key layout (my reading). The raw data explorer of Scout must show this database as read-only or not show it.

Recommendation for Scout: a separate database `stalwart` with a separate role on the Scout PostgreSQL container. Do not use the Scout schema.
Reasons: one backup job covers app data and mail. The mail role has no right on Scout tables. A removal of the mail server is one `DROP DATABASE`.

---

## 8. Question 6: the API for the Scout UI

### 8.1 Comparison

| Property | JMAP (RFC 8620, RFC 8621) | IMAP plus SMTP submission | Vendor REST API |
|---|---|---|---|
| Transport | JSON over HTTP | Two TCP protocols with state | HTTP |
| Read a list with paging | `Email/query` plus `Email/get` in one request | `SEARCH` or `SORT`, then `FETCH` | mox: no list method found. Mailu, mailcow: administration only. |
| Search | `Email/query` with a filter. `SearchSnippet/get` for highlights. | `SEARCH`. Quality depends on the server. | Not found. |
| Body as clean text or HTML | The server parses MIME. The client gets `bodyValues`. | The client downloads and parses MIME. | mox webapi returns a parsed message. |
| Send | `Email/set` plus `EmailSubmission/set`. The server files the Sent copy. | SMTP submission, then a second step: `APPEND` to Sent. | mox webapi `Send`. |
| Change detection | State strings and `/changes` methods | `IDLE`, UID and `MODSEQ` | Webhooks (mox, Stalwart) |
| Push to the backend | EventSource, WebSocket or web push | `IDLE` on one connection for each mailbox | Webhooks |
| Threads | `Thread/get` | The client builds threads | - |
| Servers in this report | Stalwart only | All except Postal | mox (partly) |

The method names are from the RFC text (GK). The Stalwart capability page confirms the capabilities `urn:ietf:params:jmap:mail`, `urn:ietf:params:jmap:submission`, `urn:ietf:params:jmap:websocket` and `urn:ietf:params:jmap:webpush-vapid`. It does not list each method.

### 8.2 Recommendation

**Use JMAP from the Scout backend.** The browser and the phone apps call only the Scout API. The backend calls Stalwart on the Docker network.

Reasons:

- One request can list, read and search. The backend needs no MIME parser and no thread code.
- The mail server keeps the credential model. The Scout UI holds no mail password.
- The mail server needs no public hostname and no Tunnel route.
- The sandboxed iframe from the current SPA (`mail.md` section 11) stays the control for HTML mail.

With the fallback server the backend must use IMAP. Then it needs a MIME parser, a sanitizer and thread code. `_parse_raw()` in the current code is a correct base (`mail.md` component 7).

### 8.3 Phone mail apps

- Apple Mail has no JMAP support that I found. One search found only a user request to Apple.
- The Thunderbird iOS roadmap lists JMAP as planned work (search result).
- An iOS app named Mailtemi says that it supports JMAP (search result, not tested).
- So a standard phone mail app needs IMAP and SMTP. Those cannot use the Tunnel (section 2.1).

Options if the couple wants a phone mail app later:

1. Tailscale on the two phones. The mail app connects to the mail server on the tailnet address. `infra-docs.md` says that the phones used Tailscale before.
2. A JMAP phone app through a Tunnel hostname for Stalwart. This makes the mail server public.

The owner update says that mail must be a part of the Scout UI. The Scout phone apps then show mail. I treat a separate phone mail app as optional. Section 14 has the question.

### 8.4 Maintained client libraries

Data from the GitHub API on 2026-11-14.

| Use | Language | Library | State |
|---|---|---|---|
| JMAP | Python | `smkent/jmapc` | v0.4.1 on 2026-11-06. GPL-3.0. 57 stars. |
| JMAP | Python | Direct calls with `httpx` | JMAP is one JSON POST. A small typed client in the backend is a valid choice. |
| JMAP | TypeScript | `htunnicliff/jmap-jam` | Last push 2026-11-12. 93 stars. No runtime dependencies. GitHub reports no license. Check the license before use. |
| JMAP | TypeScript | `linagora/jmap-client-ts` | MIT. Last release 1.0.0 on 2022-03-31. Last push 2026-11-02. |
| IMAP | Python | `mjs/imapclient` | 4.1.0 on 2026-09-18. |
| IMAP | Python | `iroco-co/aioimaplib` | Last push 2026-10-26. GPL-3.0. |
| IMAP | TypeScript | `postalsys/imapflow` | v2.11.0 on 2026-11-06. |
| SMTP send | TypeScript | `nodemailer/nodemailer` | v10.5.0 on 2026-11-10. |
| SMTP send | Python | `smtplib` and `email` in the standard library | Part of Python. |
| MIME parse | TypeScript | `postalsys/postal-mime` | v4.2.1 on 2026-11-10. |

Reference projects for a JMAP mail UI on Stalwart: `bulwarkmail/webmail` (1,478 stars, last release 2026-11-12, license not standard) and `root-fr/jmap-webmail` (MIT). Read them for patterns. I did not review their code.

Note: `wyattjoh/jmap-mcp` is an MCP server for JMAP. AI access to mail is not in the target scope. `mail.md` section 13 gives the risk.

---

## 9. Question 7: account model

Accounts: two persons, `alerts@scoutguide.net` and `scout@scoutguide.net`.

### 9.1 In Stalwart

| Item | How it works | Source |
|---|---|---|
| Accounts | Four accounts in the internal directory. No price for each account. | Directory page |
| Aliases | The `aliases` field of an account. An alias is an exact address, not a pattern. One address belongs to one account. | Addresses page |
| Catch-all | The `catchAllAddress` field of the Domain object. It accepts mail for each unknown address. The vendor warns that this increases spam. | Addresses page |
| Plus addresses | The `subAddressing` field of the Domain object. `Enabled` removes the text after the first `+`. | Addresses page |
| App passwords | A separate credential for one program. Format `app_...`. The server shows it one time and stores a hash. It works for IMAP, POP3, SMTP submission, ManageSieve and HTTP Basic for JMAP. | App password page |
| App password limits | Expiry date. Permitted IP addresses (`allowedIps`). Narrower permissions than the account. Default maximum 5 for each account. An administrator can create one for a different user. | App password page |
| Two-factor sign-in | TOTP and passkeys, only for the internal directory. An app password does not ask for the code. | Directory page, 1.1.0 release notes |

Cloudflare Email Routing must also know the addresses. A catch-all rule at Cloudflare that sends all mail to the Worker is the simplest rule. The mail server then rejects or accepts each address. A reject after the Worker accepted the message makes no bounce at the sender. The backend must record it.

### 9.2 Map a Scout user to a mail account

| Method | How | Good | Bad |
|---|---|---|---|
| **Internal directory (recommended)** | Stalwart holds the four accounts. The Scout `users` row stores the mail address. The Scout secret store holds one app password for each account, limited to the Docker network address. | No coupling of schemas. TOTP stays possible. The app password of `alerts@` cannot read personal mail. | Two places hold account data. With 4 accounts this is small. |
| SQL directory | Stalwart reads accounts from a table through 2 to 4 configurable queries. It can use a separate PostgreSQL database. | One password for Scout and mail. | The password hash must be in a format that Stalwart supports. I did not read the format list. No TOTP for these accounts. Aliases are added and never removed. Scout schema changes can stop mail sign-in. |
| OIDC | Stalwart accepts tokens from an external identity provider. | Single sign-on. | Scout is not an identity provider. Stalwart 1.0 enforces a strict OAuth profile. Mail for an account that has never signed in is rejected. Too much work for 4 accounts. |

Rules:

1. The backend uses the app password of the signed-in user for that user's mailbox only.
2. `alerts@` and `scout@` are app accounts. No person signs in to them.
3. No API token scope gives mail rights by default (`mail.md` X2).
4. The administration WebUI on port 8080 has no public route. The vendor says this port has no protection against password guessing during setup.

### 9.3 In the fallback server (docker-mailserver)

- Accounts and aliases are lines in configuration files. A setup script writes them (README).
- App passwords: not found. Dovecot can hold more than one password for an account with extra configuration (GK).
- Catch-all: a Postfix virtual alias (GK).
- OAuth2 sign-in exists (README). LDAP exists.

---

## 10. Question 8: the alternative "build mail into the app"

Design: no mail server. The Worker posts raw mail to the backend. The backend stores each message in PostgreSQL. The backend sends through a relay API.

### 10.1 What it saves

- One container and its memory (estimate: 300 to 700 MiB).
- One configuration surface and one upgrade path.
- The second database.
- The dependency on a 1.x product from one small vendor.
- The bridge step "backend to mail server by SMTP".

### 10.2 What it loses

| Function | With a mail server | Built into the app |
|---|---|---|
| MIME parse, character sets, attachments | Tested library in the server | Python `email` package plus Scout code. The current Worker shows the failure mode (`mail.md` W5 to W11). |
| Threads | `Thread/get` | Scout must build them from `References` headers. |
| Full-text search with attachments | Built in | PostgreSQL `tsvector` on text parts. No attachment text without more code. |
| Spam filter | Statistical classifier that learns from Junk moves, DKIM and DMARC checks | Only the Cloudflare checks. The current filter is weak (`mail.md` S1 to S4). |
| Outbound queue | Retry with delays, delivery status notices | Scout must write a queue, a retry and the bounce handling. |
| DKIM signature for outbound mail | Server keys with rotation | The relay signs. Acceptable. |
| Sieve rules, vacation reply, aliases, catch-all | Built in | Scout code for each one. |
| Standard protocols | IMAP and JMAP. A phone mail app can connect over Tailscale. Standard tools can export and import mailboxes. | None. No phone mail app, ever. Export needs Scout code. |
| Reputation of the design | Audited server | A new mail store that no person reviewed. |
| Move to a different provider later | Standard IMAP copy | Scout export code. |

### 10.3 Verdict

The owner asked for "an open-source mail server, or a mail server that this project builds", and for a design with a good reputation.
A built-in store has no reputation. It repeats the pattern of the current mail feature with a better database.
It is a valid choice only if the couple reads a small amount of mail and accepts a simple inbox.

I do not recommend it as the first choice. Keep it as the exit path: the Worker, the inbound endpoint and the relay account are the same in the two designs. If the mail server proves too heavy, the backend can store the raw messages itself.

For `alerts@` this alternative is already sufficient. The backend can parse portal alert mail at the inbound endpoint before or after it gives the message to the mail server (`email.md` section 8).

---

## 11. Question 9: version, image and configuration

### 11.1 Version and image

| Item | Value |
|---|---|
| Server | Stalwart, Community edition |
| Version | 1.1.0 (released 2026-11-09) |
| Image | `stalwartlabs/stalwart:v1.1.0` on Docker Hub. The same image is at `ghcr.io/stalwartlabs/stalwart`. |
| Digest of the tag (all platforms) | `sha256:f772aa6ef8cd8018969fa491640f1436b0270eb14e2c219b5f37f1a77020837e` |
| Digest of the amd64 image | `sha256:0aacd114054f56c34e98063140e2102a04dc0bcb4933ff08925cf8e9938b0d16` (about 124 MB) |
| Volumes | `/etc/stalwart` (holds `config.json`) and `/var/lib/stalwart` (data) |

I read the digests from the Docker Hub API on 2026-11-14. Compare them with the result of `docker pull` before use.
The vendor recommends the tag `v1`, which follows each 1.x release. Do not use it. `infra-docs.md` defect I7 records the cost of tags with no fixed version.
Wait for the next patch release before the first production use, if one appears in the build period. Version 1.0.x had 4 releases in 9 days.

### 11.2 Configuration items that matter behind a relay

Setting names are from the 1.x documentation. I tested no setting.

**Outbound**

1. Create a route of type `Relay` with the name `smarthost`: `host`, `port` 465 with `implicitTls` true (or 587 with STARTTLS), `authUsername`, `authSecret` from an environment variable.
2. Set the `route` expression of the outbound strategy. The vendor recipe is:
   ```json
   {"route": {"match": {"0": {"if": "is_local_domain(rcpt_domain)", "then": "'local'"}},
              "else": "'smarthost'"}}
   ```
3. Keep `allowInvalidCerts` off. Set `startTls` to `require` for the relay if port 587 is in use.
4. Block outbound TCP port 25 from the mail container at the Docker network or the host firewall. This is the hard control if a setting is wrong.
5. Disable outbound DMARC aggregate reports (`aggregateSendFrequency` = `disable`) and failure reports (`failureSendFrequency` = `false`). Each report uses relay quota. Check the same for TLS reports.
6. DKIM: the vendor FAQ says that the default rule signs only authenticated sessions from hosted domains, and the domain needs an active key. Publish the Stalwart DKIM record in Cloudflare DNS. Or disable Stalwart signing and let the relay sign. Test which one the relay accepts (see the mox warning in section 6).

**Inbound**

7. Keep one SMTP listener for the backend on the Docker network only. Publish no host port for it. An `lmtp` listener is an alternative.
8. Remove the public listeners that this design does not use: 25 on the host, 465, 993, 995, 4190, 443. Keep the HTTP listener for JMAP on the Docker network.
9. Disable SPF checks, IP blocklists and greylisting for sessions from the backend address. Keep DKIM checks and the classifier (section 2.4).
10. The classifier needs 100 spam and 100 ham samples before it classifies (vendor FAQ). The Scout UI must have "move to Junk" and "not Junk" actions.

**Storage**

11. PostgreSQL data store: `host` = the Scout database container, `database` = `stalwart`, `authUsername` = `stalwart`, `authSecret` from an environment variable. Set the blob store and the search store to `Default`.
12. Grant `CREATE` on the schema to the role (PostgreSQL 15 and later).
13. Add the `stalwart` database to the backup job with `pg_dump`. Add `/etc/stalwart/config.json`.

**Server**

14. Set a container memory limit. Stalwart sizes its caches from the smaller of physical memory and the cgroup limit. Estimate: a 2 GiB limit, with `messagesLarge` and `groupwareLarge` set to 0.
15. The first start downloads the WebUI and the spam rules from GitHub over HTTPS (Docker install page). This is normal traffic from the home IP address.
16. TLS certificates: not necessary while only the backend connects on the Docker network. For IMAP over Tailscale later, use ACME with a DNS challenge.
17. Keep the setup port 8080 off the public route. Reach it from the home network or Tailscale.
18. One open point: the 1.0.0 release notes say that the schema version is tied to the edition. The licensing FAQ says that the two editions share one data format. I did not resolve this. Select the Community edition at the first start and do not change it without a test.

### 11.3 DNS records

- MX: the three Cloudflare Email Routing hosts (already the current design, `email.md` section 10.2).
- SPF and DKIM for the relay: the records that the relay provider gives. Many relays use a subdomain for the envelope sender.
- DKIM for Stalwart, if Stalwart signs.
- DMARC: start with `p=none` and a report address. Make it stricter after tests.
- No record contains the home IP address.

### 11.4 Relay host candidates

| Relay | Free limit | SMTP | Notes |
|---|---|---|---|
| Resend | 3,000 each month, 100 each day (`email.md`, confirmed there) | `smtp.resend.com`, ports 465, 587, 2465, 2587. User `resend`. Password is the API key. | The current code already uses the Resend API. The SMTP page does not say how bounces come back and does not state if it changes the Message-ID. |
| SMTP2GO | 1,000 each month | Not stated on the price page | First paid plan: 10 USD each month for 10,000. |
| Amazon SES | No free plan found. 0.10 USD for 1,000 (`email.md`) | Yes (GK) | docker-mailserver has a documentation page for it. An AWS account is necessary. |
| Cloudflare Email Service | Free only to verified destination addresses. Other recipients need Workers Paid (`email.md`). | Port 465 (`email.md`) | Beta. |

I did not check if each relay permits person-to-person mail in its terms. I did not check the bounce path of each relay. These are test items.
Estimate: two persons plus alerts send fewer than 100 messages each day. The Resend free plan is sufficient under that estimate.

---

## 12. Question 10: recommendation

### 12.1 Recommended: Stalwart 1.1.0

| Criterion | Result |
|---|---|
| Open source | Yes. AGPL-3.0. Private use needs no license fee. |
| Reputation of the design | Two independent audits. NLnet grants. A positive independent review. Memory-safe language. |
| Runs on the Unraid server | Yes. One container. |
| No port 25 | Outbound relay is a documented recipe. Inbound uses a local listener. |
| Part of the Scout UI | Yes. JMAP gives list, read, search, threads, send and push to the backend. It is the only server here with JMAP. |
| Database centric | Yes. All mail data is in a separate database on the Scout PostgreSQL server. One backup tool. |
| Two persons plus two app addresses | Four accounts. Aliases, catch-all, app passwords with IP limits. |
| Less complicated | One process replaces the Worker web inbox, D1, the custom MIME code and the direct SMTP path. It adds one container and many settings. |
| Cost | 0 USD each month for the software. |

**Containers added: 1.**
New total: app, database, worker, mail server. The tunnel connector is the fifth process. The owner prefers three containers. This is one more than the plan in `infra-docs.md` section 6.

Controls for the known risks:

1. Pin the version and the digest. Read the release notes before each upgrade. Make a `pg_dump` before each upgrade.
2. Run the mail server for two weeks with test addresses before the couple uses the addresses for important accounts.
3. Keep the Worker backup path (R2 or `forward()`), so a mail server failure loses no inbound mail.
4. Test with Gmail and one other provider in the two directions. Check the DKIM result and the DMARC result of each sent message.
5. Keep the exit path of section 10.

### 12.2 Fallback: docker-mailserver 17.0.0

- Image: `ghcr.io/docker-mailserver/docker-mailserver:17.0.0`. I did not read its digest.
- One container. Postfix, Dovecot and Rspamd are the components with the longest production record (GK).
- Relay settings are documented: `DEFAULT_RELAY_HOST`, `RELAY_USER`, `RELAY_PASSWORD`.
- Minimum 512 MB with ClamAV off. Recommended 2 GB.
- The Scout backend uses IMAP (`imapclient`) and SMTP submission. It needs a MIME parser, thread code and a sanitizer.
- Storage is Maildir files, not PostgreSQL. The backup is a copy of four volumes.
- Accounts are lines in configuration files. No web administration. The Scout UI is the only UI.

Select the fallback if one of these conditions is true:

- Stalwart 1.x loses or damages mail during the two-week test.
- The bridge configuration (section 2.4) is not possible in Stalwart.
- Stalwart changes its license terms or stops public releases.

Second choice for the fallback: mox 0.0.17 (`r.xmox.nl/mox:v0.0.17`). It is one binary with webmail, webhooks and a send API. I rank it below docker-mailserver for this app for three reasons: the maintainer does not recommend Docker, the junk filter depends on the sender IP address, and the release gap was 16 months.

### 12.3 Not recommended

| Server | Reason |
|---|---|
| Mailu | 6 to 10 containers (estimate). No benefit over docker-mailserver when Scout supplies the UI. |
| mailcow | 18 services and 6 GiB RAM on a host with 15 GB that also runs Plex. Its own MariaDB. |
| Maddy | IMAP storage is beta by its own statement. An independent review advises against production use. |
| Mail-in-a-Box | Needs a dedicated Ubuntu machine with a public address. Not a container. |
| Postal | A delivery platform. It has no mailbox and no IMAP. |
| Built into the app | Section 10. Keep as the exit path. |

---

## 13. Effect on other parts of the plan

- `email.md` sections 13 and 14 (Purelymail, Fastmail) are not valid now. Sections 2, 5, 6, 9 and 10.2 stay valid.
- The statement in `email.md` section 6 that a mail server at home is not viable assumed direct use of port 25 and the home IP address as the MX. This design uses neither.
- Cloudflare Email Routing stays enabled on `scoutguide.net`. The MX records do not change.
- The app sends alert mail to the couple through the mail server (local delivery). Local mail uses no relay quota.
- The ingest job for portal alert mail reads `alerts@` by JMAP, or it parses the message at the inbound endpoint.
- The mail UI must exist in the web app, the Android app and the iPhone app. If the phone apps show the web UI, one build covers the three.
- Remove from the old code: the D1 access layer, the Worker web inbox, the direct SMTP path, `dkimpy` and `dnspython` (`mail.md` section 9).

---

## 14. Open questions for the owner

1. Is a standard phone mail app (Apple Mail, Gmail app) still necessary? If yes, the phones need Tailscale, or a JMAP app, or the hosted provider that the owner rejected.
2. Is a fourth container acceptable?
3. Which relay provider? Does the owner still have a Resend account with the domain verified?
4. Will the `scoutguide.net` addresses become the primary addresses for a bank or a lender? Then the two-week test and the backup path are mandatory before the change.
5. Is a catch-all address necessary, or only named addresses and aliases?
6. Which address name does the owner's wife get?
7. Must Claude or Gemini read or send mail through MCP? The target scope does not include it. `mail.md` section 13 gives the risk.
8. Is Cloudflare Email Routing active on `scoutguide.net` now, and which Worker code is live? (`email.md` section 15, question 1.)
9. Which file system does the Unraid cache drive use? This matters only if the plan selects RocksDB and not PostgreSQL.

---

## 15. Items not verified

- Each configuration item in section 11.2. I tested no setting.
- The Stalwart settings that disable SPF and blocklist checks for one client address.
- Whether Stalwart `Email/import` skips the spam filter and Sieve. This is my estimate.
- The result at Cloudflare when an Email Worker handler throws.
- The R2 free allowance and the Worker CPU limit for a 25 MiB message.
- Whether Cloudflare adds an `Authentication-Results` header that the mail server can trust.
- The terms of each relay for person-to-person mail, the bounce path, and changes to the Message-ID.
- The password hash formats of the Stalwart SQL directory.
- Which edition the Stalwart Docker image starts with, and the edition and schema statement in section 11.2, item 18.
- A built-in Stalwart webmail client. The documentation pages that I read do not describe one.
- The memory use of Stalwart with four accounts. The value in this report is an estimate.
- Each cell with the label GK or "?" in sections 3, 4, 6 and 7.
- The Maddy documentation site. It refused the connection. Maddy facts are from the README and the SIDN review.
- The Cure53 report for the mailcow-based template. I read only a search result.
- The Mailu container count and the labels of its two memory sets.
- Current discussion among mail administrators about Stalwart 1.x. One search gave no clear result.
- The PostgreSQL versions that Stalwart 1.1.0 supports. The documentation names PostgreSQL 15 and later in one rule.

---

## 16. Sources

Stalwart:

- Releases and release notes: https://github.com/stalwartlabs/stalwart/releases
- Docker install: https://stalw.art/docs/install/platform/docker
- Requirements: https://stalw.art/docs/install/requirements
- Outbound routing (relay host): https://stalw.art/docs/mta/outbound/routing
- Outbound strategy (smart host recipe): https://stalw.art/docs/mta/outbound/strategy
- Listeners: https://stalw.art/docs/server/listener
- PostgreSQL backend: https://stalw.art/docs/storage/backends/postgresql
- Backup: https://stalw.art/docs/management/maintenance/backup/
- Memory: https://stalw.art/docs/performance/memory/
- Directories: https://stalw.art/docs/auth/backend/
- SQL directory: https://stalw.art/docs/auth/backend/sql/
- App passwords: https://stalw.art/docs/auth/authentication/app-password
- Addresses (aliases, catch-all): https://stalw.art/docs/domains/addresses/
- JMAP capabilities: https://stalw.art/docs/http/jmap/capabilities/
- HTTP API: https://stalw.art/docs/http/api/
- Webhooks: https://stalw.art/docs/telemetry/webhooks/
- Encryption at rest: https://stalw.art/docs/encryption/at-rest/
- Mail FAQ: https://stalw.art/docs/faq/mail/
- Licensing FAQ: https://stalw.art/docs/faq/licensing/
- Edition comparison: https://stalw.art/compare/
- Version 1.0 announcement: https://stalw.art/blog/stalwart-1-0/
- Private test code, 2026-10-16: https://stalw.art/blog/protecting-stalwart/
- Security audit 2023: https://stalw.art/blog/security-audit/
- Security audit 2025: https://stalw.art/blog/security-audit-2025/
- NLnet project page: https://nlnet.nl/project/Stalwart/
- Docker Hub tags: https://hub.docker.com/r/stalwartlabs/stalwart/tags

Other servers:

- mox README (features, roadmap, Docker, smarthost, storage, sponsors): https://github.com/mjl-/mox/blob/main/README.md
- mox features (webapi, webhooks, webmail): https://www.xmox.nl/features/
- Maddy README: https://github.com/foxcpp/maddy
- docker-mailserver README: https://github.com/docker-mailserver/docker-mailserver
- docker-mailserver FAQ (system requirements): https://docker-mailserver.github.io/docker-mailserver/latest/faq/
- docker-mailserver environment settings (relay): https://docker-mailserver.github.io/docker-mailserver/latest/config/environment/
- Mailu documentation: https://mailu.io/2024.06/
- Mailu repository (license, configuration, setup): https://github.com/Mailu/Mailu
- mailcow compose file (18 services): https://github.com/mailcow/mailcow-dockerized/blob/master/docker-compose.yml
- Mail-in-a-Box README: https://github.com/mail-in-a-box/mailinabox
- Postal documentation: https://docs.postalserver.io/
- Postal prerequisites: https://github.com/postalserver/docs/blob/main/content/2.getting-started/1.prerequisites.md

Independent sources:

- SIDN review, 2025-04-28: https://www.sidn.nl/en/news-and-blogs/four-modern-mail-systems-for-self-hosting
- Radically Open Security report for Stalwart, 2023 (search result): https://stalw.art/assets/files/ros-report-6f65b214991111473e74e78d62114b1d.pdf
- Delta Chat post on the Cure53 audit of a mailcow-based template (search result, not read): https://delta.chat/en/2023-03-27-third-independent-security-audit
- Sonar report on a mailcow RCE (search result, not read): https://sonarsource.com/blog/remote-code-execution-in-mailcow-always-sanitize-error-messages

Cloudflare:

- Arbitrary TCP through a Tunnel needs `cloudflared` on the client: https://developers.cloudflare.com/cloudflare-one/access-controls/applications/non-http/cloudflared-authentication/arbitrary-tcp/
- Tunnel use cases (Spectrum for public TCP): https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/use-cases/
- Email Workers runtime API: https://developers.cloudflare.com/email-routing/email-workers/runtime-api/

Relay providers:

- Resend SMTP: https://resend.com/docs/send-with-smtp
- SMTP2GO prices: https://www.smtp2go.com/pricing/

Client libraries:

- https://github.com/smkent/jmapc
- https://github.com/htunnicliff/jmap-jam
- https://github.com/linagora/jmap-client-ts
- https://github.com/mjs/imapclient
- https://github.com/postalsys/imapflow
- https://github.com/nodemailer/nodemailer
- https://github.com/postalsys/postal-mime
- https://github.com/bulwarkmail/webmail
- https://github.com/root-fr/jmap-webmail

Phone mail apps and JMAP (search results):

- Thunderbird iOS roadmap: https://roadmaps.thunderbird.net/en-US/ios
- Apple community request for JMAP: https://communities.apple.com/de/thread/256346413

Repository files:

- `docs/rebuild/research/email.md`
- `docs/rebuild/code/mail.md`
- `docs/rebuild/code/infra-docs.md`

---

## Verification

Date: 2026-11-14. A second agent checked each claim against the primary source. The agent read each page directly.

| # | Claim | Verdict | Evidence |
|---|---|---|---|
| 1 | Arbitrary TCP through a Tunnel needs `cloudflared` on the client. Inbound SMTP and phone IMAP cannot use the Tunnel. | Confirmed | The page says "`cloudflared` will need to be installed on each user device that will connect". https://developers.cloudflare.com/cloudflare-one/access-controls/applications/non-http/cloudflared-authentication/arbitrary-tcp/ |
| 2 | Stalwart smart host recipe: a Relay route `smarthost` plus the route expression. | Confirmed | The expression in section 11.2 item 2 matches the page exactly. https://stalw.art/docs/mta/outbound/strategy |
| 3 | A listener can use smtp, lmtp, http, imap, pop3, manageSieve and binds its own ports. | Confirmed | Two listeners cannot share a port. https://stalw.art/docs/server/listener |
| 4 | One PostgreSQL database holds data, blobs and search. Defaults are `stalwart`. Tables go into the first schema of the search path. | Corrected | The page states the first-schema rule only for the search tables. It names no schema for the data store tables. It states no minimum PostgreSQL version. It gives the PostgreSQL 15 `CREATE` rule. https://stalw.art/docs/storage/backends/postgresql |
| 5 | 1.1.0 is the latest (2026-11-09). 1.0.0 came on 2026-10-26. 0.16 cannot upgrade in place. | Confirmed | Release notes: "existing v0.16.x deployments cannot be upgraded in place". https://github.com/stalwartlabs/stalwart/releases |
| 6 | 2025 audit of v0.13.2: 7 issues (2 high, 5 low). High issues fixed in 4 hours. | Confirmed | Audit dates 2025-09-09 to 2025-09-25. https://stalw.art/blog/security-audit-2025/ |
| 7 | The requirements page asks for a static public IP and port 25 open in both directions. | Confirmed | The page also names a smart host relay as the remedy when a provider blocks port 25. That supports the outbound design. https://stalw.art/docs/install/requirements |
| 8 | SIDN review (2025-04-28): mox most complete, Stalwart interface polished with many settings, advise against Maddy in production. | Confirmed | Versions: mox 0.0.14, Stalwart 0.11.7, Maddy 0.8.1, Chasquid 1.15.1. https://www.sidn.nl/en/news-and-blogs/four-modern-mail-systems-for-self-hosting |
| 9 | mox: no JMAP (roadmap), Docker not recommended, host networking important for junk filtering, storage is files plus bbolt. | Confirmed | https://github.com/mjl-/mox/blob/main/README.md |
| 10 | Email Worker gets a raw byte stream and the envelope. Inbound limit 25 MiB. The page does not state the result of a throw. | Corrected | `raw` is a `ReadableStream`. The 25 MiB value appears only as a code comment in an example, not as a stated rule. The page does not state the result of a throw. https://developers.cloudflare.com/email-routing/email-workers/runtime-api/ |

### Calculation check

- "1.0.0 is 19 days old": 2026-10-26 to 2026-11-14 is 19 days. Correct.
- "8 releases from 2026-10-05 to 2026-11-09": v0.16.25 to v1.1.0 is 8 releases. Correct.
- "1.0.x had 4 releases in 9 days": v1.0.0 to v1.0.3, 2026-10-26 to 2026-11-04. Correct.
- **Error** in section 5.2: "Five releases came in the 15 days after it". The correct value is 4 releases (v1.0.1, v1.0.2, v1.0.3, v1.1.0) in the 14 days after 1.0.0.

### Weakest part of the recommendation

The inbound bridge is the weakest part. No vendor documents it, and nobody has tested it.

- The backend sends mail to Stalwart over SMTP. Stalwart sees the backend as the client.
- The report assumes that Stalwart can disable SPF, blocklist and greylisting checks for one client address. This assumption is not verified.
- If Stalwart cannot do this, inbound mail can go to Junk or be rejected. A reject after the Worker accepted the message makes no bounce. Mail can disappear without a notice.
- The Worker must keep a backup copy (R2 or `forward()`). Without it, a home outage can lose mail.

Second risk: Stalwart 1.x is 19 days old. 4 releases came in the 14 days after 1.0.0. The audits tested 0.x versions only.

### Decision

The recommendation stays correct. The two corrections do not change the design. Add these items to the test plan:

1. Test the SPF and blocklist bypass for the backend address in week one.
2. Make the database owner the `stalwart` role, so the PostgreSQL 15 `CREATE` rule is satisfied.
3. Do not assume a 25 MiB limit. Measure the largest message that the Worker can post.
