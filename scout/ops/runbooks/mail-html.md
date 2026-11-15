# Runbook: HTML mail safety, attachments and mail images (work package M6)

Design: `docs/rebuild/design/subsystem-mail.md` sections 9.3, 9.4 and 11. Plan row: M6 in PLAN.md section 13.6.

## 1. What this package adds

| Part | File | Function |
|---|---|---|
| Backend sanitizer | `scout/scout/mail/sanitize.py` | Removes script, frames, forms, SVG, remote resources and unsafe links from mail HTML. |
| Browser sanitizer | `scout/web/src/lib/mail/purify.ts` | Sanitizes the HTML again with DOMPurify. Builds the document of the sandboxed frame. |
| Mail image route | `scout/ops/cloudflare/img-proxy/lib/mail.js` | The Worker `scout-img-proxy` serves `/m/<address>` with the signature purpose `mail`. |
| Second origin | `scout/scout/api/content.py`, `scout/scout/web/security.py` | `content.scoutguide.net` serves only `/content/<token>`. |
| Sender list | Table `ops.mail_image_sender` (migration 0770) | "Always for this sender". |

Remote images are hidden by default. The Unraid server never requests an address from a message.

## 2. Owner steps before the first use

1. Apply the migration `0770_m6_mail_image_sender.sql` with the normal deploy steps (`deploy.md`).
2. Tunnel: make sure that the public host name `content.scoutguide.net` points to `http://localhost:8000`
   (`scout/ops/cloudflare/tunnel.md`, owner action 4.5). No new container and no new port is necessary.
3. App environment: leave `SCOUT_CONTENT_ORIGIN` empty. The default is `https://content.scoutguide.net`.
4. Deploy the Worker again, so that the route `/m/` exists. Use section 5 of `img-proxy.md`.
   The secret `SIGNING_KEY` does not change. Do not run a plain `wrangler dev`.
5. Deploy the app image.

## 3. Checks after the deploy (owner, about 20 minutes)

Record each result in `docs/rebuild/research/mail-tests.md`.

### 3.1 Second origin

Run these commands on the Mac:

```sh
curl -sI https://content.scoutguide.net/ | head -1
curl -sI https://content.scoutguide.net/api/auth/me | head -1
curl -sI https://content.scoutguide.net/index.html | head -1
curl -sI https://app.scoutguide.net/content/abc | head -1
```

Each command must print a line with `404`.

### 3.2 Mail image route

```sh
curl -s -o /dev/null -w '%{http_code}\n' 'https://img.scoutguide.net/m/aHR0cHM6Ly9leGFtcGxlLm9yZy9hLnBuZw'
curl -s -o /dev/null -w '%{http_code}\n' 'https://img.scoutguide.net/m/aHR0cHM6Ly9leGFtcGxlLm9yZy9hLnBuZw?e=9999999999&s=AAAAAAAAAAAAAAAAAAAAAA'
```

Each command must print `403`. These requests cause no fetch to an image host.

### 3.3 Hostile set on the real server

1. Send the files of `scout/tests/mail/hostile/` to `mailtest@scoutguide.net` from an outside account.
   A mail provider can refuse some of the files. Record which files arrived.
2. Open each message in the Scout app on the computer, with the browser network panel open.
3. Expected: no dialog, no new tab, no page change. With images hidden, each request goes to
   `app.scoutguide.net` only.
4. Tap "Show images" on a newsletter. Expected: each image request goes to `img.scoutguide.net` only.

### 3.4 Network capture of the containers

Run this command on the Unraid server during step 3.3. It shows each new outbound connection of the
three containers that is not for the Cloudflare edge, the database or the mail networks.

```sh
tcpdump -ni any 'tcp[tcpflags] & tcp-syn != 0 and (port 80 or port 443)' -c 200
```

Expected: no connection to a host that a hostile message names (`evil.example` does not resolve, so
also look for DNS queries: `tcpdump -ni any port 53 | grep -i evil`). Expected result: zero lines.

### 3.5 Attachments on the phones

1. Open a message with a PDF, a JPEG, an HTML file and an SVG file in the Scout app on the iPhone
   (PWA from the Home Screen) and on the Android phone.
2. HTML and SVG: only "Download" exists. The file must download and must not show as a page.
3. PDF: tap "Open". The PDF must show in a new tab on `content.scoutguide.net`.
   If the tab is empty on one platform, use "Download" there, and record the platform. Chrome can refuse
   its PDF viewer under the sandbox policy. Then the lead must make PDF download-only on that platform.
4. Download an attachment of about 18 MB. Compare the SHA-256 with the source file (`shasum -a 256`).

## 4. Problems

| Sign | Cause | Action |
|---|---|---|
| "The content origin is not set up." | `SCOUT_CONTENT_ORIGIN` is not an https origin, or it is the app host. | Clear the variable. Start the app again. |
| The attachment link gives 404 after 5 minutes. | The link expired. | Tap the button again. |
| "Show images" shows no image. | The Worker has no `/m/` route, or `SCOUT_IMG_PROXY_KEY` is not the Worker key. | Do step 2.4. Compare the keys with `img-proxy.md` section 6. |
| An image stays empty after "Show images". | The image is on a listing portal host, is an SVG, is larger than 10 MB, or its host uses a port or an IP address. | No action. The proxy refuses these addresses by design. |
