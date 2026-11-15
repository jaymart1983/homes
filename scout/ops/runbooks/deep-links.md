# Deep links: owner checks and phase 6 app values (DL-01)

PLAN.md section 7.5. The app serves each link form on `https://app.scoutguide.net`:

| Link | View |
|---|---|
| `/l/<listing id>` | Map with the listing panel. `?view=photos` is kept. |
| `/p/<place id>` | Map with the place selected. A place that the map does not show opens the place page. |
| `/e/<event id>` | Event page. Phase 2 has no event layer on the map. |
| `/a/<area slug>` | Map fitted to the area. |
| `/n/<note id>` | Plan page with the note open. |
| `/s/<submission id>` | Submission page: state, item results and notes. |
| `/map?c=<lat>,<lon>,<zoom>&layers=<list>&sel=<type>:<id>` | Map with that view. |

`scout/scout/core/links.py` builds each link for MCP results, push payloads, mail templates and chat chips.
The test `scout/tests/core/test_dl01_links_grep.py` fails when one of these files writes a link by hand.

## 1. Check the links after the deploy of phase 2

Do these steps on the iPhone (Home Screen app) and on the Android phone.

1. Log out of Scout.
2. Open `https://app.scoutguide.net/l/<id of a listing>` from a note or a chat app.
3. Log in with the password and the TOTP code.
4. Make sure that the map opens with the panel of that listing.
5. Open one link of each other form in the table. Make sure that each link opens its view.
6. Ask Claude or Gemini a question about a listing. Tap the `scout_url` in the answer. Make sure that the view opens.
7. Write the result in `docs/rebuild/phase-2-report.md`.

## 2. Check the well-known files

Run these commands on the Mac. The files hold no secret.

```sh
curl -sI https://app.scoutguide.net/.well-known/apple-app-site-association
curl -s  https://app.scoutguide.net/.well-known/apple-app-site-association
curl -sI https://app.scoutguide.net/.well-known/assetlinks.json
curl -s  https://app.scoutguide.net/.well-known/assetlinks.json
```

1. Make sure that each answer has status 200 and `content-type: application/json`.
2. Make sure that there is no redirect (no status 301, 302 or 307). Apple refuses a redirect.
3. Before phase 6, the documents are placeholders: `{"applinks":{"details":[]}}` and `[]`.
4. If Cloudflare shows a challenge page for these paths, add a rule that skips the challenge for `/.well-known/`.

## 3. Phase 6: set the app values (MOB-02 and MOB-03)

No code change is necessary. Set the values in `/mnt/user/appdata/scout/env/app.env` on Unraid.

1. iPhone: set `SCOUT_IOS_APP_IDS` to `<team id>.net.scoutguide.app`.
   The team ID is in the Apple Developer account, Membership details. It has 10 characters.
2. Android: set `SCOUT_ANDROID_CERT_SHA256` to the SHA-256 fingerprint of the signing certificate.
   With Play App Signing, use the fingerprint of the app signing key from Play Console, Setup, App signing.
   Add the upload key fingerprint after a comma if a test build uses that key.
3. Restart the `app` container with the deploy runbook (`scout/ops/runbooks/deploy.md`).
4. Do the checks of step 2 again. Make sure that the documents now list the app.
5. Apple reads the file through its CDN. Check it with:
   `curl -s https://app-site-association.cdn-apple.com/a/v1/app.scoutguide.net`
   The CDN can need up to 24 hours to show a change.
6. Android: run `adb shell pm verify-app-links --re-verify net.scoutguide.app`.
   Then run `adb shell pm get-app-links net.scoutguide.app` and make sure that the domain shows `verified`.

A value that is not valid is not used. The app log then names the variable, not the value.
