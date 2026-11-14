# Code analysis: mail feature

Date: 2026-11-14.
Part: mail feature.
Size: 3 files, 711 lines.

| File | Lines | Role |
|---|---|---|
| `mail-worker/worker.js` | 157 | Cloudflare Worker. Receives inbound mail. Stores mail in D1. Serves a small web inbox. |
| `scout/backend/app/services/mail.py` | 439 | Backend mail service. Reads D1 through the Cloudflare REST API. Sends mail. |
| `scout/backend/app/routers/mail.py` | 115 | 12 REST routes under `/mail`. |

Short names in this report: `worker.js`, `mail.py` (the service), `routers/mail.py`, `app.js` (`scout/backend/app/web/app.js`).

---

## 1. Summary

- The mail feature is a custom mail client on top of three Cloudflare products. It is not a mailbox. No phone mail app can connect to it.
- Inbound mail goes from Cloudflare Email Routing to a Worker. The Worker stores one row for each message in a D1 table.
- The Worker truncates each message at 1,000,000 characters. It decodes all bytes as UTF-8. The Worker stores large or non-UTF-8 messages in a damaged form.
- The Worker has no error path. If the D1 write fails, the handler throws. The code has no backup copy and no forward rule.
- The Worker MIME extractor is wrong for common mail. Three tests in section 2 show the defects.
- The backend reads D1 through the Cloudflare administration REST API. The SPA polls that path each 7 seconds. This design is slow and can exhaust two Cloudflare limits.
- Outbound mail has two paths. Path A uses the Resend API. Path B sends SMTP on port 25 from the home IP address directly to recipient mail servers.
- Path B is the largest reputation risk in this part. The code uses path B automatically when it cannot read the Resend key.
- The Worker also serves a public web inbox. Its session cookie contains the password. The sign-in has no rate limit.
- An API token with the `write` scope can read mail and send mail. The scraper token has that scope.
- The code uses two domain names: `scoutguide.net` in the backend and `iamjason.net` in the Worker.
- The repository has no D1 schema, no Worker deploy configuration and no mail variables in `.env.example`.
- The owner wants a full mailbox on a custom domain. A hosted mailbox provider satisfies that. Then most of this code has no function.
- Verdict for the part: drop 11 of 13 components. Refactor the Resend relay into a small notification sender. Keep the MIME parser idea.
- This part sends no request to Amazon, Redfin or Zillow. Its normal traffic goes to `api.cloudflare.com` and `api.resend.com`.

---

## 2. Scope and method

I read each of the three files fully. I also read these files for context only:

- `scout/backend/app/web/app.js` lines 1950-2200 and line 2488 (mail tab).
- `scout/backend/app/web/index.html` (mail markup, by search).
- `scout/backend/app/routers/ai.py` (mail summarize and reply helpers).
- `scout/backend/app/permissions.py`, `scout/backend/app/main.py`, `scout/backend/app/services/secrets.py`.
- `scout/docker-compose.yml` (mail variables only), `scout/.env.example`, `scout/caddy/Caddyfile` (host names only).
- `scout/backend/requirements.txt` and the git log for the three files.

I ran small tests in a scratch directory outside the repository. The tests used no network and no project data.

- I ran the Worker helper functions (`worker.js:117-157`) on six sample messages with Node.
- I ran four backend helper functions from `mail.py` on sample text with Python. I replaced `httpx` with an empty module.

I read public Cloudflare and Resend documents for limits and prices. Section 16 lists them.

I did not read `.env` or `CREDENTIALS.local.txt`. I did not use SSH. I did not start or stop a container. I did not query DNS. I did not change source code.

---

## 3. How mail works now

```
Inbound    sender -> Cloudflare Email Routing -> Worker email() -> D1 table "messages"
Read       SPA -> backend /mail/* -> Cloudflare REST API -> D1
Send A     SPA -> backend /mail/send -> Resend API -> recipient
Send B     SPA -> backend /mail/send -> SMTP port 25 from the home IP -> recipient mail server
Second UI  browser -> Worker fetch() at mail.iamjason.net -> D1
```

### 3.1 Inbound mail

1. Cloudflare Email Routing receives the message for the domain. A routing rule sends the message to the Worker. The rule is not in the repository.
2. `email()` reads the subject header and truncates it at 500 characters (`worker.js:11`).
3. `email()` reads the raw message stream as text (`worker.js:13`). A read error gives an empty string.
4. `extractBody()` finds a readable text body (`worker.js:121-148`). The handler truncates the body at 200,000 characters (`worker.js:14`).
5. The handler inserts one row into D1 table `messages` (`worker.js:15-18`). The columns are `received_at`, `sender`, `recipient`, `subject`, `body`, `raw`.
6. The handler truncates `raw` at 1,000,000 characters (`worker.js:18`).
7. `sender` and `recipient` are the SMTP envelope addresses (`message.from`, `message.to`).

The Worker does not forward the message. The Worker does not notify the backend. The Worker makes no outbound HTTP request.

### 3.2 Read path

1. The SPA calls `/mail/folders`, `/mail/messages` and `/mail/unread`.
2. Each backend function calls `_d1()` (`mail.py:38-51`). `_d1()` sends one SQL statement to the Cloudflare REST API with a bearer token.
3. `list_folders()` and `list_messages()` first call `classify_unfiled()` (`mail.py:64`, `mail.py:225`).
4. `classify_unfiled()` selects up to 100 rows that have no folder, no sender name or no snippet (`mail.py:204-206`). The select includes `raw` and `body`.
5. For each row it calculates a spam score, a folder, a sender name and a snippet. It writes them with one `UPDATE` for each row (`mail.py:207-220`).
6. `get_message()` reads one row with `SELECT *`, sets `seen=1`, parses the raw MIME and returns HTML, text and headers (`mail.py:272-286`).
7. The SPA shows HTML mail in a sandboxed iframe with a strict Content-Security-Policy (`app.js:2057-2065`, `app.js:2104`).

The backend expects columns that the Worker never writes: `seen`, `direction`, `folder`, `spam_score`, `from_name`, `snippet`. It also expects a table `folders(name, created_at)`. No file in the repository creates them.

### 3.3 Outbound mail

`send_mail()` (`mail.py:403-439`) selects a path in this order:

1. **Path A, Resend relay.** Condition: the encrypted secret store has a `resend` key. The code posts JSON to `https://api.resend.com/emails` (`mail.py:414-416`). The body is plain text.
2. **Path B, direct delivery.** Condition: no Resend key exists and `DKIM_PRIVATE_KEY_B64` has a value. The code builds a MIME message and signs it with DKIM (`mail.py:348-371`). It finds the MX hosts of the recipient domain. It delivers by SMTP on port 25 from the backend container (`mail.py:374-400`).
3. **No sender.** The code raises `no_sender`. The route returns HTTP 400.

After a send, the code inserts a copy into D1 with `direction='out'` and `folder='sent'` (`mail.py:430-438`). The code ignores each error from that insert.

Only `routers/mail.py:111` calls `send_mail()`. No scheduler job, no n8n flow and no MCP tool sends mail.

### 3.4 Access control

- Each route has a permission rule: `mail:view`, `mail:send` or `mail:manage` (`routers/mail.py:27-106`).
- The rules apply only when `SCOUT_AUTH_REQUIRED` is true (`permissions.py:111-113`). The compose default is `false` (`scout/docker-compose.yml:47`).
- The mailbox is one shared store. The code has no owner column and no filter for each user.
- The Worker web inbox has its own password (`INBOX_PW`). It does not use the app users or roles.
- The MCP server has no mail tool. A search of `mcp_server.py` found no mail reference.

---

## 4. Domain names in the code

| Name | Where | Use |
|---|---|---|
| `scoutguide.net` | `mail.py:11`, `mail.py:29`, `mail.py:323`, `scout/docker-compose.yml:63`, `scout/docker-compose.yml:67`, `routers/secrets.py:31` | Sender domain. Default DKIM domain. SMTP `EHLO` name and Message-ID domain on path B (`mail.py:361`, `mail.py:391`). |
| `jason@scoutguide.net` | `mail.py:29`, `scout/docker-compose.yml:63` | Default value of `MAIL_FROM`. The only sender address for all users. |
| `scout._domainkey.scoutguide.net` | Derived from `mail.py:322-323` | DNS name that path B needs for the DKIM public key. The default selector is `scout`. |
| `admin@scoutguide.net` | `scout/caddy/Caddyfile:3` | Contact address for the certificate authority. Adjacent to this part. |
| `iamjason.net` | `worker.js:2`, `worker.js:69`, `worker.js:89`, `worker.js:101` | The Worker text says that it receives mail for this domain. |
| `mail.iamjason.net` | `worker.js:4` | Host of the Worker web inbox. |
| `api.cloudflare.com` | `mail.py:20` | D1 REST API. |
| `api.resend.com` | `mail.py:21` | Send API. |
| `resend.com` | `mail.py:8`, `routers/secrets.py:32` | Text and settings link. |
| Recipient MX hosts | `mail.py:382-383` | Found by DNS at send time on path B. |
| `api.anthropic.com` | `services/ai.py:15`, called from `routers/ai.py:70-96` | Receives mail text for the AI summary and AI reply. Adjacent to this part. |

The two mail domains do not agree. The backend sends from `scoutguide.net`. The Worker copy in the repository names `iamjason.net`. The repository copy of the Worker may be older than the deployed Worker.

Cloudflare names in the code: Worker `scout-mail` (`mail.py:3`), D1 database `scout_mail` (`worker.js:5`), secret `INBOX_PW` (`worker.js:5`).

---

## 5. Components

| # | Component | Lines | Purpose | Quality | Verdict |
|---|---|---|---|---|---|
| 1 | Inbound mail handler | `worker.js:10-19` | Receive each message from Email Routing. Store it in D1. | Poor | Drop |
| 2 | Worker MIME extractor | `worker.js:121-157` | Find and decode a readable text body. | Poor | Drop |
| 3 | Worker web inbox | `worker.js:21-118` | Password-gated HTML inbox on a public host. | Poor | Drop |
| 4 | D1 access layer | `mail.py:20-51` | Run SQL on D1 through the Cloudflare REST API. | Poor | Drop |
| 5 | Folder and message operations | `mail.py:54-95`, `mail.py:223-232`, `mail.py:272-315` | Folders, list, read, move, delete, trash, unread count. | Fair | Drop |
| 6 | Ingress filing | `mail.py:98-131`, `mail.py:143-220` | Spam score, sender name and snippet for new rows. | Poor | Drop |
| 7 | MIME parser and HTML sanitizer | `mail.py:134-140`, `mail.py:235-269` | Parse raw MIME with the standard library. Remove some active HTML. | Fair | Refactor |
| 8 | Outbound relay through Resend | `mail.py:331-345`, `mail.py:403-419` | Send plain-text mail through a provider API. | Fair | Refactor |
| 9 | Outbound direct delivery with DKIM | `mail.py:318-328`, `mail.py:348-400`, `mail.py:420-426` | Sign mail and deliver by SMTP from the home server. | Poor | Drop |
| 10 | Sent copy | `mail.py:430-438` | Copy each sent message into D1. | Poor | Drop |
| 11 | Mail REST router | `routers/mail.py:1-115` | 12 routes with permission rules. | Fair | Drop |
| 12 | Mail tab in the SPA (adjacent) | `app.js:1952-2197`, `app.js:2488` | Three-pane mail client with polling. | Fair | Drop |
| 13 | AI mail helpers (adjacent) | `routers/ai.py:56-96` | Summarize a message. Draft a reply. | Fair | Drop |

---

## 6. Failure modes and defects

Severity scale: critical, high, medium, low, info.
"Test" means that I reproduced the result with the tests in section 2.

### 6.1 Inbound mail (Worker)

| # | Sev | File:line | Problem |
|---|---|---|---|
| W1 | high | `worker.js:18` | The handler truncates `raw` at 1,000,000 characters. Cloudflare accepts inbound messages up to 25 MiB. The store then holds a message with broken MIME when the attachment is large. No column marks the row as truncated. |
| W2 | high | `worker.js:13` | The handler decodes the raw bytes as UTF-8 text. Bytes that are not valid UTF-8 become replacement characters. The stored copy is not the original message. A read error stores an empty message with no error. |
| W3 | high | `worker.js:15-18` | The insert has no `try` block, no forward to a backup address and no reject call. If the insert fails, the handler throws. The Cloudflare pages that I read do not state the result. The message may bounce or may be lost. |
| W4 | high | `worker.js:14-18` | D1 permits 2,000,000 bytes for one row. The handler limits characters, not bytes. Test: 1,000,000 three-byte characters are 3,000,000 bytes. Such a row fails the insert and causes W3. |
| W5 | medium | `worker.js:128-129` | The extractor reads only the first line of the `Content-Type` header. Many senders put the boundary on the next line. Test: the stored body is then the full multipart source with boundary lines. |
| W6 | medium | `worker.js:133-143` | The extractor does not read nested multipart parts. A message with an attachment usually has them. Test: the stored body is the full multipart source. |
| W7 | medium | `worker.js:153` | The quoted-printable decoder makes one character for each byte. Test: `It=E2=80=99s` becomes `Itâ` plus two control characters plus `s`. Each non-ASCII character in such mail is wrong. |
| W8 | low | `worker.js:152` | The base64 decoder ignores the `charset` parameter. Test: `café` in ISO-8859-1 becomes `caf` plus a replacement character. |
| W9 | low | `worker.js:139` | The first `text/plain` part becomes the body. Test: a text attachment before the real body becomes the body. |
| W10 | medium | `worker.js:11` | The handler stores the subject header value with no decode step. If the value has RFC 2047 encoded words, the UI shows the encoded text. |
| W11 | medium | `worker.js:15-18`, `mail.py:235-259` | No code stores or lists attachments. The UI cannot show or download an attachment. Inline images do not show. |
| W12 | low | `worker.js:15-18` | No duplicate check on `Message-ID`. A message to two addresses at the domain makes two rows. |
| W13 | medium | repository | No D1 schema, no `wrangler` configuration and no deploy script exist in the repository. The Worker writes 6 columns. The backend uses 6 more columns and a `folders` table. Nobody can rebuild the store from the repository. |
| W14 | medium | `worker.js:2-4` | The Worker text names `iamjason.net`. The backend names `scoutguide.net`. The repository does not show which Worker code is live. |

### 6.2 Worker web inbox

| # | Sev | File:line | Problem |
|---|---|---|---|
| I1 | high | `worker.js:28`, `worker.js:60-63` | The session cookie value is the inbox password. The cookie lives for 30 days. A stolen cookie gives the password. The only revoke method is a password change. |
| I2 | high | `worker.js:24-33` | The sign-in has no rate limit, no lock and no second factor. One shared password protects all mail on a public host. The compare at line 26 is not constant-time. |
| I3 | medium | `worker.js:52-54` | The inbox query has no folder filter and no direction filter. The page shows inbox, junk, trash and sent rows together. |
| I4 | medium | `worker.js:46-50` | Delete in this UI is permanent. The backend uses a Trash folder. The two UIs do not agree. |
| I5 | low | `worker.js:39-44`, `worker.js:34-35` | A `GET` request sets `seen=1`. A `GET` request signs the user out. |
| I6 | low | `worker.js:84`, `worker.js:25` | The pages have no security headers. A bad form body gives an unhandled error. |
| I7 | info | `worker.js:117` | Output escaping covers subject, sender, recipient and body. I found no script injection path in this UI. |

### 6.3 Backend store and read path

| # | Sev | File:line | Problem |
|---|---|---|---|
| B1 | high | `mail.py:38-51`, `app.js:1983-1988`, `app.js:2488` | The backend uses the Cloudflare REST API as its mail database. Cloudflare says that this API is best for administration use. The global limit is 1,200 requests in 5 minutes for one user. One open Mail tab makes about 257 calls in 5 minutes (estimate, section 7). Above the limit, Cloudflare blocks all API calls of that user for 5 minutes. |
| B2 | high | `mail.py:66-69`, `mail.py:204-206`, `mail.py:314` | Each poll scans the `messages` table about 5 times. On the Workers Free plan, D1 permits 5 million row reads each day. Since 2026-09-01 Cloudflare fails all queries above that limit until midnight UTC. Then the Worker insert also fails (W3). Estimate: about 80 messages and one Mail tab open for 24 hours reach the limit. Assumptions: Free plan, no index. |
| B3 | high | `mail.py:64`, `mail.py:225` | `classify_unfiled()` runs inside each list call with no error guard. One timeout or one bad row stops the folder list and the message list. The select at `mail.py:204-206` can return up to 100 full raw messages in one response. |
| B4 | medium | `mail.py:44-51` | `_d1()` does not check the HTTP status. It has no retry and no wait for HTTP 429. A response that is not JSON raises an unhandled error. Each call opens a new HTTPS connection. |
| B5 | medium | `routers/mail.py:58-62`, `routers/mail.py:75-103` | Most routes do not catch store errors. The client gets HTTP 500 with no clear text. The same occurs when D1 is not configured, except on three routes. |
| B6 | medium | `mail.py:313-315` | The unread count includes only rows with `folder='inbox'`. A new row has no folder until a list call runs. The badge does not show new mail until a user opens the Mail tab. |
| B7 | medium | `routers/mail.py:65-72` | The unread route returns 0 for each error. A store failure looks the same as "no new mail". |
| B8 | medium | whole part | No code notifies a user about new mail. No scheduler job reads the store. No push message exists. |
| B9 | medium | `mail.py:94-95`, `routers/mail.py:88-91` | Move accepts each folder name. A move to a name that is not a folder hides the message. `mail.py:70-72` returns counts only for known folders. |
| B10 | medium | `mail.py:224-232`, `routers/mail.py:59` | The list returns the newest 300 rows of one folder. No paging and no search exist. `limit` has no maximum. |
| B11 | medium | `mail.py:283`, `routers/ai.py:61` | The reader and the AI helper use the Worker `body` when it is not empty. That body can be wrong (W5, W6, W7). The code uses the correct parsed text only when `body` is empty. |
| B12 | medium | `mail.py:107`, `mail.py:167`, `mail.py:188`, `mail.py:243` | The code parses each new message three times in the event loop. The parse is synchronous. A batch of large messages stops all backend requests during the parse. |
| B13 | medium | `mail.py:227-230` | One shared mailbox for all users. The `seen` flag is global. The owner and his wife cannot have separate inboxes. |
| B14 | low | `mail.py:296-306`, `mail.py:85-91` | Delete and folder delete use two statements with no transaction. Delete of an unknown id returns success. |
| B15 | low | `mail.py:134-140` | Entity decode runs in the wrong order. Test: `&amp;lt;b&amp;gt;` becomes `<b>`. |
| B16 | low | `app.js:1979-1980` | The status line says "Receiving is live" when D1 is not configured. The UI ignores the `configured` field. |

### 6.4 Spam filter

| # | Sev | File:line | Problem |
|---|---|---|---|
| S1 | medium | `mail.py:107-108`, `mail.py:112-114` | The code reads the first `Authentication-Results` header. It does not check which server wrote the header. Test: a forged first header with `pass` values gives score 0 and folder `inbox`. |
| S2 | low | `mail.py:118-131` | A DMARC failure alone puts mail in Junk. Forwarded mail can fail DMARC. The keyword list has 7 patterns. User moves to Junk or to Inbox do not change later scores. |
| S3 | low | `mail.py:109-110` | On a parse error, the code searches the full message text for the verdict words. Body text can then set the score. |
| S4 | info | `mail.py:99-131` | Cloudflare rejects inbound mail that fails both SPF and DKIM. It also rejects mail that fails the sender DMARC policy. This filter adds little to that. |

### 6.5 Outbound mail

| # | Sev | File:line | Problem |
|---|---|---|---|
| O1 | critical | `mail.py:374-400`, `mail.py:420-426` | Path B sends SMTP on port 25 from the home IP address to recipient mail servers. Blocklists such as the Spamhaus PBL list home address ranges. Many internet providers block outbound port 25. The `EHLO` name does not match the reverse DNS of a home address. Each attempt can harm the home IP reputation. |
| O2 | high | `mail.py:331-345`, `mail.py:411-420`, `services/secrets.py:57-66` | The selection of path B is automatic and silent. `get_secret()` returns `None` when the database is not available or when the decrypt fails. If the DKIM key has a value, the next send uses path B. No log line and no alert report the change. |
| O3 | medium | `mail.py:385-386`, `mail.py:392-395` | Path B does not check the TLS certificate of the mail server. Path B sends in plain text when the server has no STARTTLS. |
| O4 | medium | `mail.py:388-399` | Path B treats each error the same. After a permanent reject it tries the next MX host. It has no queue for a temporary reject. Each host has a 30-second timeout. A slow send can exceed a proxy time limit and cause a second send by the user. |
| O5 | medium | `mail.py:414-419` | Path A has no retry and no idempotency key. A timeout followed by a second click can send the mail twice. |
| O6 | medium | `mail.py:430-438` | The Sent copy is best effort. The code ignores each error. The copy has an empty `raw` value and no provider message id. A sent message can be absent from the Sent folder with no warning. |
| O7 | medium | `mail.py:29`, `mail.py:357`, `mail.py:408`, `routers/mail.py:13-16` | All users send from one address with the fixed name "Scout Guide". No Cc, Bcc, HTML, attachment or Reply-To. No `In-Reply-To` or `References` header, so replies do not thread (`app.js:2115-2116`). |
| O8 | medium | whole part | No bounce data, no complaint data and no delivery status. The app cannot tell the user that a message did not arrive. |
| O9 | low | `routers/mail.py:106-115`, `mail.py:381` | The recipient has no format check. Test: a line break in the recipient or the subject raises `ValueError` on path B. The route returns HTTP 500. Test: `A <a@example.com>` gives the domain `example.com>`. |
| O10 | low | `mail.py:321` | The DKIM private key is an environment variable. The app has an encrypted secret store, and this key does not use it. |
| O11 | low | `mail.py:418`, `routers/mail.py:115` | The route returns up to 300 characters of the provider error text to the client. |

### 6.6 Security

| # | Sev | File:line | Problem |
|---|---|---|---|
| X1 | critical if the flag is false | `permissions.py:111-113`, `scout/docker-compose.yml:47` | With `SCOUT_AUTH_REQUIRED=false`, each `/mail` route is open. Each visitor can read all mail, delete all mail and send mail as the domain. I did not check the live value. |
| X2 | high | `permissions.py:63-64`, `permissions.py:70-73`, `scout/scraper/app/config.py:7` | An API token with scope `write` gets `mail:view`, `mail:send` and `mail:manage`. The scraper token has scope `write`. Scope `read` gets `mail:view`. The scraper opens untrusted pages, so its token must not reach mail. |
| X3 | high | whole part | The mailbox can receive password-reset mail for other accounts. Each read path to mail is then a path to those accounts. Paths: X1, X2, I1, I2. |
| X4 | medium | `scout/docker-compose.yml:60`, `scout/docker-compose.yml:106` | One variable, `CF_API_TOKEN`, supplies the backend and Caddy. Caddy uses it for DNS records. The backend uses it for D1. One token then needs both rights. |
| X5 | medium | `mail.py:262-269` | The HTML sanitizer uses four regular expressions. Test: it keeps `onerror=alert(1)` without quotes, `javascript:` links, an open `<script>` tag, forms and `<svg onload>`. The iframe sandbox in the SPA is the only real control. A new client that shows `html` without a sandbox runs the script. |
| X6 | medium | `routers/ai.py:56-96` | The AI helpers put untrusted mail text into a model prompt. The mail text goes to Anthropic. The model has no tools on this path, so the result is at most a wrong summary or a wrong draft. |
| X7 | info | all three files | SQL values use bound parameters. The column names at `mail.py:219` come from fixed keys. I found no SQL injection path. |

---

## 7. Outbound network requests

The backend container runs on the Unraid host. The compose file has no proxy and no VPN. Each backend request leaves from the home IP address.
The Worker runs at Cloudflare. It does not use the home IP address.
The owner stopped all containers except postgres, so the current backend volume is zero.
Each volume number below is an estimate for the time when the app runs.

| # | Target | Code | Trigger | Home IP | Volume (estimate) |
|---|---|---|---|---|---|
| 1 | `POST api.cloudflare.com/client/v4/accounts/{id}/d1/database/{id}/query` | `mail.py:43-46` | Each mail route. Unread badge poll each 60 seconds on each open app page (`app.js:2488`). Mail tab poll each 7 seconds (`app.js:1983`). | yes | 1 each minute for each open app page. 6 each 7 seconds for each open Mail tab. That is about 51 each minute and about 3,100 each hour. Add 1 for each new message and 1 to 3 for each user action. |
| 2 | `POST api.resend.com/emails` | `mail.py:414-416` | `POST /mail/send` on path A. | yes for the API call. Resend servers deliver the mail. | Fewer than 10 each day. Two human users. No automatic sender. |
| 3 | DNS MX query for the recipient domain | `mail.py:382` | `POST /mail/send` on path B. | yes, through the resolver of the container | 1 for each send on path B. |
| 4 | SMTP on port 25 to recipient MX hosts | `mail.py:390-395` | `POST /mail/send` on path B. | **yes** | 1 connection for each MX host that the code tries. Up to 5 for one send to a large provider. The code does not show if path B ran in production. |
| 5 | `POST api.anthropic.com/v1/messages` (adjacent) | `routers/ai.py:70-96`, `services/ai.py:30` | AI summary or AI reply button. | yes | Fewer than 10 each day. Up to 9,000 characters of mail text for each call. |
| 6 | Remote images in mail HTML (browser, not server) | `app.js:2058-2059`, `app.js:2113` | User selects "Load images". | The device of the user makes the request. | A few for each message. |
| 7 | D1 binding from the Worker | `worker.js:15-18`, `worker.js:41-54` | Each inbound message. Each web inbox page. | no | 1 insert for each inbound message. |

Notes on reputation:

- Requests 1, 2 and 5 are normal authenticated API calls. They do not harm the home IP reputation.
- Request 4 can harm the home IP reputation with mail providers (O1). The rebuild must not contain this path.
- Request 1 is the volume problem. It is a problem for Cloudflare limits, not for reputation.

Poll arithmetic for request 1:

- `/mail/folders` makes 3 D1 calls: the classify select, the counts and the folder names.
- `/mail/messages` makes 2 D1 calls: the classify select and the list.
- `/mail/unread` makes 1 D1 call.
- 6 calls each 7 seconds are about 257 calls in 5 minutes. That is about 21% of the 1,200 limit.
- Five open Mail tabs exceed the limit. Each other use of the same Cloudflare user counts against the same limit.
- The poll continues while the Mail tab is the active tab of the app. No code stops it when the browser window is hidden.

---

## 8. Dead code and stale text

| Item | Location | Evidence |
|---|---|---|
| Path B (direct delivery) | `mail.py:318-328`, `mail.py:348-400` | Not used when a Resend key exists. The module text at `mail.py:8-11` describes only Resend. The section title at `mail.py:318` describes only path B. |
| `dkimpy` and `dnspython` packages | `scout/backend/requirements.txt:25-27` | Only path B imports them (`mail.py:366`, `mail.py:379`). |
| Worker web inbox | `worker.js:21-118` | The SPA Mail tab replaced it. It has no folders and shows all rows together. It is possibly still deployed. |
| `/mail/messages/{id}/headers` route | `routers/mail.py:83-85`, `mail.py:289-293` | `get_message()` already returns `headers` (`mail.py:282`). The SPA calls the second route and ignores the first value (`app.js:2128`). |
| `spam_score` | `mail.py:213`, `mail.py:228` | Written and returned. The SPA does not show it. |
| `configured` and `can_send` fields | `routers/mail.py:29`, `routers/mail.py:61-62` | The mail UI does not read them. |
| `_looks_like_mime()` | `mail.py:175-179` | Exists only to hide the wrong bodies from the Worker extractor (comment at `mail.py:184`). |
| Mail variables | `scout/.env.example` | The example file has no mail variable. Seven mail variables exist in the compose file. |

---

## 9. Verdicts and reasons

The target asks for an email server that works better. The owner answered: "Full mailbox so we can have a custom domain."
A full mailbox means standard mail protocols and native phone mail apps. A hosted mailbox provider gives that.
The owner also wants a less complicated system. So the default verdict here is drop.

### Components 1, 2, 3: the Worker — drop

- A mailbox provider receives and stores mail. The Worker has no function then.
- The extractor is wrong for common mail (W5, W6, W7). The store path loses data (W1, W2).
- The web inbox is a weak public door to all mail (I1, I2).
- Disable the Worker only after the export in section 12.

### Component 4: D1 access layer — drop

- The Cloudflare REST API is an administration API. It is not a database connection for an app (B1, B2).
- The rebuild is database centric. Postgres is the one central database.

### Components 5, 6, 10, 11, 12, 13: mail client — drop

- Native mail apps on iPhone and Android do this work better: push, search, attachments, threads, offline use.
- A custom client needs a second build for the iPhone app. That conflicts with the aim to simplify.
- The spam filter adds little (S4) and a sender can bypass it (S1).

### Component 7: MIME parser and HTML sanitizer — refactor, on condition

- `_parse_raw()` is correct. It uses the standard `email` package with `policy.default`.
- Keep it only if the rebuild reads mail in code, for example for an AI tool.
- Replace `_sanitize_html()` with a maintained sanitizer library. Keep the sandboxed iframe.

### Component 8: Resend relay — refactor

- The app may need to send notification mail. A provider API call from the backend is the correct pattern.
- Make it a small service: one function, a send log in Postgres, a retry with an idempotency key, a recipient check.
- The provider can stay Resend or change to SMTP submission at the mailbox provider.

### Component 9: direct delivery — drop

- It conflicts with the constraint on home IP reputation (O1, O2).
- Remove the code, the two packages, the three `DKIM_*` variables and the DKIM DNS record.

---

## 10. What a reliable design needs

### 10.1 Requirements

1. **A real mailbox at a mail provider.** Inbound mail must not depend on the home server, a custom Worker or a custom parser.
2. **Standard protocols.** IMAP or JMAP to read. SMTP submission to send. Then native mail apps work on iPhone and Android.
3. **One mailbox for each person.** The owner and his wife each get an address. Aliases cover service sign-ups.
4. **The provider stores the original message.** No truncation. Attachments up to at least 25 MB.
5. **All outbound mail leaves from provider servers.** No SMTP from the home IP address. No home IP address in the SPF record.
6. **Correct DNS records.** MX to the mailbox provider. One SPF record. Provider DKIM keys. A DMARC record with a report address.
7. **Separate app mail from personal mail.** Send app notifications from a subdomain or a dedicated address. Then app mail cannot harm the reputation of personal mail.
8. **A send log and a retry.** Each app send gets a row in Postgres with the provider message id and the status. A retry uses an idempotency key.
9. **Failure reports.** The app shows a send failure to the user. A bounce or a complaint reaches a person.
10. **Strict access.** Mail access needs an authenticated user. No API token scope gives mail rights by default. The scraper token has no mail right.
11. **No shared secrets.** The mail credential is separate from the DNS credential. Each credential has the minimum rights.
12. **Configuration in the repository.** DNS records, provider settings and variables have a written record. `.env.example` lists each variable.

### 10.2 What the app does after the change

- **Read and write personal mail:** not in the app. Use the native mail app or the provider web mail.
- **Send notification mail:** optional. One small backend function (component 8).
- **AI access to mail:** not in the target scope. Section 14 has the question. Section 13 has the risk.

### 10.3 Cost

The owner asked if email costs money. Answer: a full mailbox does. The cost is small.
Each number below is an estimate. I did not check the mailbox prices at the vendor sites.

| Item | Cost (estimate) | Source quality |
|---|---|---|
| Cloudflare Email Routing (inbound forward or Worker) | Free. It is not a mailbox. It has no IMAP. | Cloudflare pricing page |
| Cloudflare Email Service (outbound) | Needs Workers Paid at about 5 USD each month. 3,000 messages included. Then 0.35 USD for 1,000. | Cloudflare pricing page. Base price from third-party pages. |
| Resend free plan (outbound API) | 0 USD. 100 messages each day. Third-party pages say 3,000 each month. | Resend pricing page and third-party pages |
| Hosted mailbox, usage-priced provider | About 10 USD each year for a small account. | Third-party pages |
| Hosted mailbox, flat price for one domain | About 19 USD each year for the lowest tier. | Third-party pages, tier names do not agree |
| Hosted mailbox, price for each user | About 3 to 5 USD for each user each month. 6 to 10 USD for two users. | Third-party pages, prices do not agree |
| Apple iCloud+ custom domain | Included from about 1 USD each month. | One user report |

- No option above exceeds the 50 USD monthly budget.
- Mail shares that budget with the listing data service, so the low-cost options are the safe selection.
- The domain and the Cloudflare account that the owner has are sufficient. Cloudflare stays the DNS host.

### 10.4 One fact that limits the design

Cloudflare Email Routing needs the MX records of a domain name. A hosted mailbox needs the same MX records.
One domain name cannot use both. The apex domain can use the mailbox. A subdomain can use the other service.

---

## 11. Code and ideas to use again

| Item | Location | Use in the rebuild |
|---|---|---|
| MIME parse with the standard library | `mail.py:235-259` | Use if code must read a raw message. It selects the HTML part and the plain part correctly. |
| Provider relay with the reason in a comment | `mail.py:411-419`, comment at `mail.py:413` | Base of the notification sender. The comment states the rule: the home IP address stays private. |
| Provider key in the encrypted secret store | `mail.py:331-333` | Keep the pattern for each mail credential. |
| Permission split: view, send, manage | `routers/mail.py:27-106`, `permissions.py:43-44` | Keep the pattern for each sensitive feature. |
| Sandboxed iframe with a strict policy | `app.js:2057-2065`, `app.js:2104` | Use for each place that shows untrusted HTML. Remote images stay blocked until the user permits them. |
| Soft delete to Trash, then permanent delete | `mail.py:296-306` | A good pattern for the raw data explorer. |
| Name validation for user-made folders | `mail.py:75-82` | A good pattern for user-made names. |
| Sender display name from the address | `mail.py:143-156` | Small helper. Use if the app lists messages. |
| Clear error for a missing sender | `routers/mail.py:112-115` | Keep the idea: a configuration error gives HTTP 400 with instructions. |
| AI summary and reply prompts | `routers/ai.py:77-95` | Low value. Use only if the AI gets mail access. |

Ideas not to use again:

- A cloud administration API as an app database.
- Classification inside a read request.
- A password as a cookie value.
- A regular-expression HTML sanitizer.
- A silent selection of a second send path.

---

## 12. Migration steps for the plan

1. Count the rows in D1 and record the schema. Do this before any change.
2. Export each row. Write each inbound `raw` value as one `.eml` file. Mark each file that has 1,000,000 characters as truncated.
3. Decide which domain gets the mailbox (section 14).
4. Create the mailboxes at the provider. Add the provider DKIM records.
5. Decrease the TTL of the MX records one day before the change.
6. Change the MX records to the provider. Disable the Email Routing rule in the same step.
7. Replace the SPF record. Add or update the DMARC record.
8. Import the exported `.eml` files into the new mailbox by IMAP.
9. Send test mail in the two directions for each address.
10. Remove the Worker, the `INBOX_PW` secret and the `mail.iamjason.net` route.
11. Remove the `scout._domainkey` DNS record if it exists. Delete the DKIM private key.
12. Replace `CF_API_TOKEN` with tokens that have minimum rights. Remove the D1 right.
13. Delete the D1 database only after the import is correct.

---

## 13. Risks for the rebuild

1. **The Worker still runs.** It runs at Cloudflare, not on the home server. The stop on 2026-11-03 did not stop it. If the routing rule is active, D1 still receives mail and nobody reads it in the app.
2. **Mail loss at the MX change.** A wrong sequence loses inbound mail. Section 12 gives a safe sequence.
3. **Old mail cannot be fully exported.** The Worker truncated each message above 1,000,000 characters. The Worker lost non-UTF-8 bytes. Sent rows have no raw message.
4. **The store has no written schema.** The export must first read the schema from D1.
5. **Two domains.** Accounts at other services can use addresses at `scoutguide.net` or `iamjason.net`. A domain that stops receiving mail breaks password resets there.
6. **Hidden routing rules.** Other Email Routing rules can exist in the Cloudflare dashboard. They stop when Email Routing stops.
7. **Old DNS records.** Resend records, an old DKIM record or a home IP address in SPF can remain. Old records let old senders pass checks.
8. **Shared token.** `CF_API_TOKEN` also serves Caddy. A change for mail can stop certificate renewal while Caddy exists.
9. **Scope growth.** A new in-app mail client needs work on web, Android and iPhone. It conflicts with the aim to simplify.
10. **AI access to mail.** Mail text is untrusted input. An AI with mail read and send tools can follow instructions in a hostile message. Mail also holds password-reset links.
11. **Copied permission map.** The current map gives mail rights to scope `write` and all rights to scope `mcp`. The rebuild must not copy it.
12. **Fail-open authentication.** The rebuild must not have a mode that opens mail routes without a user.
13. **Recurring cost.** A mailbox is a small permanent cost inside the 50 USD budget.
14. **Sender reputation of the domain.** If path B sent mail in the past, some providers may distrust the domain or the home IP address. Section 14 has the question.

---

## 14. Open questions for the owner

1. Which domain gets the full mailbox: `scoutguide.net`, `iamjason.net` or the two domains?
2. Which addresses are necessary? Examples: one for the owner, one for his wife, aliases for sign-ups.
3. Is the Worker still deployed? Does `mail.iamjason.net` still show the web inbox?
4. Is the Cloudflare account on the Workers Free plan or the Workers Paid plan?
5. How many messages are in D1? Must the new mailbox contain them?
6. Did `DKIM_PRIVATE_KEY_B64` have a value in production at any time? Does the SPF record contain the home IP address?
7. Is a Resend key stored? Is the domain verified at Resend?
8. Must Claude and Gemini read mail or send mail through MCP? The target scope does not include this.
9. Are native mail apps sufficient, or is a mail view in the app necessary?
10. Must the app send notification mail, or are push notifications sufficient?
11. Is `SCOUT_AUTH_REQUIRED` true in production?
12. Do other Email Routing rules exist in the Cloudflare dashboard?

---

## 15. Items not verified

- The live DNS records: MX, SPF, DKIM, DMARC. I did not query DNS.
- The live values of each variable and secret. I did not read `.env`.
- The deployed Worker code, its routes and its bindings.
- The D1 schema, the indexes, the column defaults and the row count.
- The result at Cloudflare when the `email()` handler throws. The pages that I read do not state it.
- The form of the subject header that Cloudflare gives to a Worker (W10).
- The order of `Authentication-Results` headers in the raw message that a Worker receives (S1).
- Whether path B ran in production.
- Each mailbox price in section 10.3.
- The row-read estimate in B2. It depends on the plan, the indexes and the row count.

---

## 16. Sources

- Cloudflare D1 limits: https://developers.cloudflare.com/d1/platform/limits/
- Cloudflare D1 pricing: https://developers.cloudflare.com/d1/platform/pricing/
- Cloudflare D1 Free plan limit enforcement, 2026-09-01: https://developers.cloudflare.com/changelog/post/2026-09-01-d1-free-tier-limit-enforcement/
- Cloudflare API rate limits: https://developers.cloudflare.com/fundamentals/api/reference/limits/
- Cloudflare D1 REST API note: https://developers.cloudflare.com/d1/tutorials/build-an-api-to-access-d1/
- Cloudflare Email Routing limits: https://developers.cloudflare.com/email-routing/limits/
- Cloudflare Email Workers runtime API: https://developers.cloudflare.com/email-routing/email-workers/runtime-api/
- Cloudflare Email Routing postmaster page: https://developers.cloudflare.com/email-routing/postmaster/
- Cloudflare Email Service pricing: https://developers.cloudflare.com/email-service/platform/pricing/
- Resend pricing: https://resend.com/pricing
- Third-party mailbox price pages, not checked at the vendor sites: https://gauravtiwari.org/cheap-email-hosting/ and https://dupple.com/learn/best-business-email-hosting
