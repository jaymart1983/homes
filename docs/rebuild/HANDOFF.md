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

- All built work is on the branch `rebuild/integration`. Use it as the working branch.
- `rebuild/integration` contains every other branch: `rebuild/phase-1` to `rebuild/phase-6`, `rebuild/oauth-ui`, `rebuild/review` and `rebuild/extras`.
- Do not continue work on the old phase branches. They are history.
- `main` does not have the rebuild yet. After a push to `main`, the local CI publishes the app image to the Unraid registry (CLAUDE.md section 11). Merge to `main` only when the owner approves the Unraid production deploy.
- GitHub CI passed on each phase branch. The last integration commits also ran local checks:
  - Python checks passed.
  - Web checks passed.
  - The app database tests passed (1,401 tests).
- Every phase package is built: phases 1 to 6, the OAuth UI and the optional parts of PLAN.md section 13.9.

### 2.2 Live app (still on the Mac)

- `https://app.scoutguide.net` runs on the owner's Mac. It uses three containers:
  - `scout-app-local` (port 55480)
  - `pg-scout-local` (port 55490, database `scoutguide`)
  - `scout-tunnel-local` (Cloudflare tunnel "scout", ID b2e80ec6-fa50-43c9-9e61-588290055491)
- It runs `rebuild/integration`, with all 83 migrations applied (highest 1110).
- Data:
  - 13,459 listings.
  - Redfin search import: 10,968 rows. Redfin detail import: 9,341 details. Both ran with 0 API requests, from saved raw files.
- No background worker runs on the Mac. Features that need worker jobs show no data yet:
  - property context and insurance estimates
  - the Zillow sweep
  - news, events and journal summaries
  - cloud agents
- Deploy command on the Mac (macOS only, it reads the Keychain):
  `SCOUT_LOCAL_ORIGIN=https://app.scoutguide.net SCOUT_LOCAL_TUNNEL=on scout/ops/local/local-up.sh --app-only`
- Database backup before the integration deploy: `~/.scout-local/backups/` on the Mac.
- The Mac keeps the live app until the Unraid production deploy. Do not run a second tunnel with the same token on Windows.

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
3. **Unraid production deploy.** This moves the live app and the worker to Unraid. Before you write it, read `scout/ops/runbooks/` and section 5. The lead session on Windows runs the Unraid steps over SSH (see the "Unraid SSH" entry in `OWNER-DECISIONS.md`). Build agents do not use SSH.

## 4. Open work (in priority order)

1. Help the owner test the Gemini and Claude MCP connections.
2. Unraid production (after the owner says yes):
   - App image from `main` in the Unraid registry (`127.0.0.1:55500/scout-app`).
   - Owner env files from `scout/ops/env/*.env.example`.
   - A new tunnel token.
   - The worker needs `SCOUT_SECRET_STORE_KEY` (the same value as app.env) to read the Claude key from Admin > Settings > AI Service.
3. Photo Worker `img.scoutguide.net` deploy, then the R2 photo copy: 1,953 houses, 60,326 photos.
4. Zillow import: run the Z-01 reprocess import of the saved Zillow raw files (0 requests). The raw files are in `.realtyapi-samples/zillow-2026-11-14/` (not in git, see section 6).
5. Review follow-ups that are not done:
   - Reset the read-only pool with `pg_advisory_unlock_all`.
   - Add a migration that revokes `pg_advisory_lock` from PUBLIC.
   - Fix the lint in the sub01 test.
   - Egress relay: APNs push has no HTTP/2 path through the relay. This matters only when the relay is on.
6. Work through `docs/rebuild/records/followups-2026-11-15.md`. Many items are design questions for the owner.
7. Phone apps (low priority). The iPhone build needs a Mac with Xcode and an Apple account.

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

The owner keeps the human copy of each secret in Bitwarden. Never use 1Password. Agents never print a secret.

| Secret | Mac location | Needed on Windows for |
|---|---|---|
| Cloudflare API token (DNS edit, tunnel read) | Keychain `scout-guide-cloudflare-token` | DNS and Worker deploys |
| App tunnel token | Keychain `scout-guide-app-tunnel-token` | Not needed (the live app stays on the Mac) |
| Local DB and app keys (SU_PW, OWNER_PW, APP_PW, EXPLORER_PW, READONLY_PW, WORKER_PW, SESSION_KEY, STORE_KEY) | `~/.scout-local/secrets.env` | Only for a local copy of the live app |
| RealtyAPI key | owner file, do not read | Live API pulls only. Ask the owner. |
| GitHub | `gh auth` | Push and CI |

On Windows, scripts read machine secrets from Bitwarden into RAM (section 6.1). Do not commit them.

### 6.1 Secret loading on Windows (owner approved 2026-11-16)

- The Bitwarden CLI `bw` 2026.10.1 is installed in WSL from npm (`npm install -g --before=2026-11-02 @bitwarden/cli@2026.10.1`). Server: `https://bitwarden.com`.
- `loginctl enable-linger jason` is on. Then the RAM folder `/run/user/1000` stays when no login session is open.
- WSL has two SSH keys in `~/.ssh` (`unraid_key`, `synology_key`). They stay there. `bw` does not replace them.
- The computer has drive `C:` only. No secret goes to a temp folder on a disk.

How it works:

1. The owner keeps each machine secret in the Bitwarden folder `AiAutomation` (owner, 2026-11-16). The lead agent can use each item in that folder.
   Put each new API token, password, signing key and passphrase that a script or agent needs there. Do not put it in a file or in the macOS Keychain.
2. After each Windows logon, a password dialog opens (task "Scout load secrets", or the desktop shortcut "Load Scout secrets"). It sends the password to `bw-load.sh --password-stdin`. `scout/ops/local/bw-unlock-setup.ps1` installs both. In a WSL terminal, `scout-bw-load` does the same.
   The script asks for the email, master password and 2FA code at the first login, and for the master password after that. It shows a `*` for each typed character. An agent never types them.
3. The script syncs the vault and reads each item of the folder:
   - Variable name: the custom field `env` of the item. Without that field, the item name in upper case with `_` for each other character.
   - Value, by item type: login gives the password. SSH key gives the private key. Secure note without fields and files gives the note. Every other note is a description for people and agents. `--inventory` shows it.
   - A login user name gives `<NAME>_USERNAME`.
   - Put each key (SSH key, signing key, PEM file) in the item as an attachment (owner, 2026-11-16). Scripts use `<NAME>_FILE_<FILENAME>`. A custom field holds one line only. The script repairs a one-line PEM key in a field, but do not rely on it.
   - Each other text or hidden custom field gives `<NAME>_<FIELD>`. Example: an Android key item with the fields `alias` and `key_password` gives `<NAME>_ALIAS` and `<NAME>_KEY_PASSWORD`.
   - Each attachment, for example a `.jks` signing key, goes to a RAM file in `$XDG_RUNTIME_DIR/scout-secrets.d/<NAME>/`. `<NAME>_FILE` holds the path.
4. The script writes the values to `$XDG_RUNTIME_DIR/scout-secrets.env` (`/run/user/1000`, tmpfs, mode 600). Then it locks the vault.
   No session key is kept. A later script cannot read items outside the folder.
5. WSL stops after it is idle, and then the RAM files are lost. So the script starts a hidden Windows `wsl.exe` process (`/bin/sleep 3153600000`) that keeps WSL on.
   The RAM files stay until Windows restarts, the owner signs out of Windows, or `wsl --shutdown` runs.
6. A script reads the values with `source scout/ops/lib/bw-env.sh || exit 3`. If no values are in RAM, it stops with exit code 3 and tells the owner to run `bw-load.sh`. It does not fall back to a file.
7. A script gives a value to a container with `docker run -e NAME` (no value in the argument). It never writes a value to a file on a disk, a log or a command line.
8. `bw-load.sh --status` shows the loaded variable names (no values). `bw-load.sh --clear` deletes the RAM files, stops the keep-alive and locks the vault.
9. `bw` keeps an encrypted copy of the vault in `~/.config/Bitwarden CLI/data.json`. It holds no plain secret.

Items in `AiAutomation` (checked 2026-11-16). The folder holds Scout items (name starts with `Scout - `) and generic items (Unraid, Synology, Cloudflare). `bw-load.sh --inventory` shows each item with its notes and no values. Never print a value.

| Variable | Content | Note |
|---|---|---|
| `CLOUDFLARE_API`, `_USERNAME` | Cloudflare API token (generic) | Active (verify call HTTP 200, 2026-11-16). Give it to wrangler as `CLOUDFLARE_API_TOKEN`. |
| `UNRAID_ROOT`, `_USERNAME` | Unraid root password and user name (generic) | SSH uses the key below, not the password. |
| `UNRAID_SSH_KEY_FILE_UNRAID_KEY`, `_FILE_UNRAID_KEY_PUB` | SSH key of this build machine for Unraid (generic) | Same as `~/.ssh/unraid_key`. Login checked 2026-11-16. |
| `SYNOLOGY_SSH_KEY_FILE_SYNOLOGY_KEY`, `_FILE_SYNOLOGY_KEY_PUB` | SSH key for the Synology NAS (generic) | Same as `~/.ssh/synology_key`. |
| `SCOUT_APP_TUNNEL_TOKEN`, `SCOUT_TEST_TUNNEL_TOKEN` | Cloudflare tunnel tokens | The test tunnel is not in use. Do not run a second tunnel with the live token. |
| `SCOUT_CLAUDE_API_KEY` | Claude API key | A live call needs the owner yes. |
| `SCOUT_REALTYAPI_KEY` | RealtyAPI key | A live pull needs the owner yes. |
| `SCOUT_RAPIDAPI_KEY` | RapidAPI key | Probably old. Not used. |
| `SCOUT_GITHUB_PAT` | GitHub token for the scout repo | Reads the repo (HTTP 200, 2026-11-16). `gh auth` is the normal login. |
| `SCOUT_ANDROID_UPLOAD_KEY_AND_FIREBASE`, `_USERNAME` | Android upload key password. `_FILE_UPLOAD_JKS`, `_FILE_GOOGLE_SERVICES_JSON`, `_FILE_FCM_SERVICE_ACCOUNT_JSON` are RAM file paths. | Key alias `upload`. Firebase project `scout-guide-85dba`. |
| `SCOUT_LOCAL_MAC_APP_SECRETS_*` | `SU_PW`, `OWNER_PW`, `APP_PW`, `EXPLORER_PW`, `READONLY_PW`, `WORKER_PW`, `SESSION_KEY`, `STORE_KEY` of the local live copy | No `AI_KEY` (the AI key store key, `SCOUT_AI_KEY_STORE_KEY`). `local-up.sh` makes it on the next run. It is not the Claude API key. |
| `SCOUT_LOCAL_TEST_USER` | Password of the local test user | |
| `SCOUT_V1_SCOUT_SECRET_KEY` | Old v1 `SCOUT_SECRET_KEY` (Fernet) | P0-01 recorded its SHA-256. |
| `SCOUT_BACKUP_PASSPHRASE` | Passphrase of the encrypted backup bundles (P0-01 step A13, `backup.sh`) | Generated by `bw generate` (6 words). Lose it and the bundles cannot be read. |

### 6.2 Old process (still works)

| Script | Secret | Source |
|---|---|---|
| `scout/ops/local/local-up.sh` | Local DB and app keys | `~/.scout-local/secrets.env` (mode 600, permanent). The script makes it on the first run. |
| `scout/ops/local/local-up.sh` | App tunnel token | macOS Keychain `scout-guide-app-tunnel-token`. Mac only. |
| `scout/ops/runbooks/mail-edge.md` (wrangler deploy) | Cloudflare API token | macOS Keychain `scout-guide-cloudflare-token`. Mac only. On Windows, use `bw-env.sh`. |
| `scout/ops/lib/common.sh`, backup and mail scripts | Backup passphrase, mail keys | Files in `SCOUT_SECRETS_DIR` on Unraid. Not on Windows. |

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
