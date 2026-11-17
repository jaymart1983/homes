# Handoff: Mac to Windows build machine (2026-11-15)

This note gives the state of the Scout rebuild at the end of the Mac session.
A new Claude Code session on the Windows computer starts from this note.

## 1. Read these first

1. `CLAUDE.md` (build rules).
2. `docs/rebuild/OWNER-DECISIONS.md`.
3. This note.
4. `docs/rebuild/records/followups-2026-11-15.md` (637 open items from the build agents, per work package).
5. The owner memory notes (section 7). They hold the owner preferences.

## 2. State

### 2.1 Code

- The working branch is `rebuild/integration`. Each feature goes in a branch and a pull request to it.
- `main` does not have the rebuild yet. Merge `rebuild/integration` to `main` when the owner says yes.
- CI runs on the Windows build machine (`scout/ops/ci/local-ci.sh`, WSL timer `scout-ci.timer`). It posts the commit status `local-ci`. Merge a pull request only when `local-ci` is green. GitHub Actions CI is off.
- Images: `scout/ops/ci/publish-image.sh` builds from a clean checkout and pushes to `scout-registry` on Unraid (`127.0.0.1:55500`, reached over an SSH tunnel). It prints the `deploy.sh` command.

### 2.2 Live app (on Unraid since 2026-11-16)

- `https://app.scoutguide.net` runs on Unraid, compose project `scoutv2`: `db`, `app`, `worker` and `mail`. The Mac is torn down.
- Release (2026-11-16): `127.0.0.1:55500/scout-app@sha256:e0c4dcc9...` (image of `rebuild/integration` 2de1f20).
- Data: the Mac dump (13,459 listings, 4 users). The keys and role passwords are the Mac values (Bitwarden `Scout - Local Mac app secrets`).
- Tunnel "scout" (same token) sends `app.scoutguide.net` to `http://localhost:8000`.
- Ops: `/mnt/user/appdata/scout/ops/dc.sh`, `deploy.sh <ref>`, `rollback.sh`, `backup/backup.sh`. The worker has a fixed IP, so `dc.sh run worker` fails. Use `docker exec scoutv2-worker-1`.
- Map tiles: `/mnt/user/appdata/scout/tiles/ut_id.pmtiles`. Photo Worker: `img.scoutguide.net`.
- Database backup: the worker job `ops.db_backup` (runbook `db-backup.md`). Sets go to `/mnt/main/scout-backups` (4 TB pool). Role `scout_backup`, password in Bitwarden `Scout - DB backup role`. The first set and its restore test passed on 2026-11-16. The daily schedule is off until the owner turns it on in Admin > Settings > Backups. The backup has the app database only, not the Stalwart mail database.
- Listings: RealtyAPI PRO (49 USD for 20,000 credits each month, 0.004 USD for each extra credit). Owner 2026-11-16: no cap this month. 10,000 to 20,000 credits are fine. Ask the owner before 30,000. Limits: `realtyapi-redfin` 15,000 this month, phase `first_load` (1,500 each day). `realtyapi-zillow` 5,000, 300 each day. Set Redfin back to phase `steady` when the first load is done. Flood insurance lookup stays off (owner).
- Places: the loaders `places.overture` (Overture S3) and `places.osm` (Overpass) are on since 2026-11-16. They cost no money.
- Mail:
  - Mailboxes `jason@` and `emily@scoutguide.net` in Stalwart (`mail` container). Emily's app login is in Bitwarden `Scout - Emily app login`.
  - Inbound: catch-all → Email Worker `scout-mail-edge` → R2 bucket `scout-mail-inbound` (30-day life) → the worker pulls it (`SCOUT_MAIL_INGEST=on`). R2 token `scout-mail-ingest` reads that bucket only. The old Worker `scout-mail` stays deployed with no route.
  - Outbound: Stalwart → `smtp.mx.cloudflare.net:465` with the token `scout-mail-relay` (Email Sending only, Bitwarden `Scout mail relay token`). `scoutguide.net` is onboarded in Email Sending (return path `cf-bounce.scoutguide.net`). The T4 header test is open.
  - Firewall rules `mail-out` drop port 25.
### 2.3 MCP and OAuth

- MCP endpoint: `https://app.scoutguide.net/mcp`.
- OAuth clients are in Admin > Settings > OAuth Clients.
- The Claude client is the pinned CIMD public client. It has no secret by design and uses PKCE.
- The Gemini client `scout-gemini-2ddd6112c74d` is a confidential client.
  Its Google redirect URI is registered. The owner was about to test the Gemini connection.
- A client with a secret accepts a Google redirect URI or a known AI app callback at any time. There is no bind window.
- The Claude connector showed no token at the last check. If it fails, check `/token` in the app log.

## 3. Owner decisions that are open

Ask the owner about these items. Do not decide them yourself.

1. **Cost cuts.** The owner said that the build uses too many tokens and too much CPU for a small app. Proposal:
   1. Stop the optional packages: Android Auto, phone shells and OPT layers. Do not extend them.
   2. Review only risky packages: money guards, egress, auth and OAuth, and merge or reconcile rules.
   3. Agents run only the tests of their own package. GitHub CI runs the full set.
   4. Run one workflow or agent group at a time.
2. **Held reviews.** The review of 10 phase-5 packages did not run, because of a model limit: AG-7, CH-1, AG-2, AG-3, AG-4a, AG-4b, AG-12, CH-2, JRN-01, JRN-02. With cut 2, review only AG-4a and AG-4b.

## 4. Open work (in priority order)

1. Amenity cluster rules "Coffee + drinks" (2 places in 1 block) and "Food + coffee" (3 places in 1 block): branch `rebuild/cluster-groups`.
2. Outbound mail T4 header test (runbook `mail-relay.md` section 6).
3. Phone apps: TestFlight needs a Mac with Xcode. The Android build can run in WSL. Then add the `apns_key` and `fcm_service_account` secrets to the worker.
4. Merge `rebuild/integration` to `main` (owner yes).
5. Optional: the mail database in the backup, the R2 photo copy, the Census, AirNow and Google Places keys.
6. Work through `docs/rebuild/records/followups-2026-11-15.md`.

## 5. Windows setup (owner steps)

1. Install WSL2 with Ubuntu. Do all Scout work inside WSL, not under `C:\`.
2. Install Docker Desktop. Turn on WSL integration for Ubuntu.
3. In Ubuntu, install `git`, `gh`, `uv`, Node.js 22 and `psql`. Then run `gh auth login`.
4. Clone the repo into the Linux file system, for example `~/code/scout-guide`. Then check out `rebuild/integration`.
5. Install Claude Code in Ubuntu. Start it in the repo folder. Use Remote Control to follow it from the desktop app or the phone.
6. Copy the owner memory notes (section 7).
7. Copy `.realtyapi-samples/` from the Mac checkout to the same place in the Windows checkout. Use your own network share or a USB drive. Do not use a cloud service. The folder holds real listing data.
8. Put the secrets of section 6 into WSL.
9. Give WSL its own SSH key for Unraid:
   1. In Ubuntu, run `ssh-keygen -t ed25519 -f ~/.ssh/unraid_key -C scout-windows`. Press Enter for no passphrase.
   2. Add the text of `~/.ssh/unraid_key.pub` to the root user on Unraid: Users > root > SSH authorized keys.
   3. Add a host alias `unraid` to `~/.ssh/config` with `HostName <Unraid IP>`, `User root` and `IdentityFile ~/.ssh/unraid_key`.
   4. Check it: `ssh unraid 'uname -a'`.
10. Check the setup:
   - `scout/ops/ci/python.sh`
   - `scout/ops/ci/web.sh`
   - `CI_TAG=win scout/ops/ci/migrations.sh`
   On x86_64 the pinned PostGIS image runs natively. You do not need `pg-native`.

## 6. Secrets

- People and machines use the Bitwarden folder `AiAutomation`. Never 1Password. Agents never print a secret.
- The Windows dialog "Load Scout secrets" (`%USERPROFILE%/.scout/bw-unlock.ps1`) unlocks the vault and loads the folder into RAM in WSL (`scout-bw-load`). Scripts read it with `source scout/ops/lib/bw-env.sh`. The values stay until a reboot.
- The lead starts the task "Scout show unlock" to show the dialog. A new secret goes to `$XDG_RUNTIME_DIR/scout-pending/<item>.secret`. The next unlock saves it in Bitwarden.
- Key files are Bitwarden attachments. The loader gives their paths as `*_FILE_*` variables.

## 7. Owner memory notes

On the Mac the notes are in `~/.claude/projects/-Users-jason-Downloads-Code-scout-guide/memory/`.
Copy the folder to the matching project folder of the Windows Claude Code install. Claude Code makes this folder name from the repo path.
Summary:

- Scope: six scope items, a three-container limit, no scraping from the home IP, Salt Lake City focus (with Lehi and Boise).
- Autonomy: free rein for routine decisions. Do not ask approval questions for those.
- Models: Fable writes hard code and reviews. Opus does research, planning, merges and CI checks. The Fable weekly limit runs out fast with parallel workflows.
- UI: headers, labels, buttons and tooltips only. Help text goes in tooltips or help pages. Left nav has a profile icon at the top and a theme toggle at the bottom. Admin has the tabs Settings (default), Data, Jobs and Profile.
- Secrets: Bitwarden for people, Keychain on the Mac for machine reads. Never 1Password.
- Production URL only: `app.scoutguide.net`. Do not use `test.scoutguide.net`.

## 8. Build workflow

- Script: `docs/rebuild/workflows/scout-build-phase.js`. Run it with the Workflow tool and `scriptPath`.
- On Windows, pass `main` (the path of the main checkout) and `wt` (the worktree path) in args.
- Args:
  - `phase`, `branch`, `wt`, `section`
  - `migBase` (start of the migration range), `portBase` (start of the test port range)
  - `docOnly` (packages with no code), `stages` (list of `{ids, sync}`), `extra` (notes for each package)
- Model switches:
  - `fableFrom`: Fable for stages from this index, and for reviews and fixes.
  - `opusFrom` and `opusTo`: Opus for this range of stages.
  - `fixOpus`: Opus for the fix agents.
  - `reviewOpus`: Opus for the listed review IDs.
- The workflow cache works only on the computer that ran it. A new run on Windows starts fresh.

## 9. Lessons from the Mac session

- Each CI script now removes its test container with `docker rm -f -v`. Before this change, about 340 leftover volumes filled the Docker disk two times.
- Four parallel phase workflows used about 30 million agent tokens in one day. They used up the Fable weekly limit in about 5 hours.
- Merge conflicts came from parallel review fixes on the same files. The hot spots:
  - `core/changesets.py`
  - `auth/oauth_*.py`
  - `routes/settings` and `routes/admin`
  - the CI scripts
  Merge often.
- Gemini sends an OAuth `state` value of about 1,036 characters. The limit is now 4,096.
