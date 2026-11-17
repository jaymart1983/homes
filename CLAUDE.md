# Build rules for agents (Scout Guide rebuild)

Scout Guide is a personal app for one couple. This file gives the rules for each agent that builds the rebuild.

## 1. Sources of truth

1. Read `docs/rebuild/OWNER-DECISIONS.md` first. It replaces each different statement in other files.
2. Read `docs/rebuild/PLAN.md` next. Section 13.1 gives the rules for each work package.
3. Read the row of your work package in section 13 and each file in its "Inputs" column.
4. Read `docs/rebuild/build-settings.json` to find the active model option.

## 2. Files that you must not read or print

- Do not read `CREDENTIALS.local.txt`, any `.env` file, `realtyapi`, `claude-api_scout-guide-ai` or `github_pat*`.
- Do not print a secret value in a log, a test, a commit or a report.
- Do not commit a real key. Env templates in `scout/ops/env/*.env.example` list each key with no value.

## 3. Home IP protection

- Do not send a request to a listing portal or a portal image host.
  The denied hosts are `redfin.com`, `zillow.com`, `realtor.com`, `homes.com`, `trulia.com`,
  `cdn-redfin.com`, `rdcpix.com`, `zillowstatic.com` and each subdomain.
- Only the package `scout.egress` (`scout/scout/egress/`) can open an outbound connection.
- Do not import an HTTP client or a socket library outside `scout/scout/egress/`.
  CI check E-2 (`scout/ops/ci/check_egress_imports.py`) enforces this rule. `scout/tests/` is exempt.
- Do not add a browser to an image: no Chromium, Playwright, Patchright, Xvfb or noVNC. CI check E-3 enforces this rule.
- Do not run the photo Worker with a plain `wrangler dev`.

## 4. Server and repository limits

- Build agents do not use SSH and do not contact the Unraid server. Write a runbook step for the lead.
- Only the lead session on the Windows build machine connects to Unraid. `OWNER-DECISIONS.md` gives its limits.
- Do not run `git commit`, `git push` or `git checkout` unless the lead agent tells you to.
- Change only the files of your work package.
- Before you change a shared file, read it again. Then make the smallest change.
  Shared files include `scout/pyproject.toml`, `scout/uv.lock`, `scout/web/package.json` and `scout/web/package-lock.json`.

## 5. Repository layout (PLAN.md section 12.6)

| Path | Content |
|---|---|
| `archive/v1/` | The old app. Read only. Do not change it. |
| `scout/scout/` | The Python package. One package serves the `app` image and the `worker` image. |
| `scout/db/migrations/` | dbmate SQL files. |
| `scout/db/readonly-tables.txt` | The table list for the role `scout_readonly`. |
| `scout/web/` | SvelteKit web app (`adapter-static`, TypeScript). |
| `scout/mobile/` | Capacitor phone shells. |
| `scout/ops/` | Compose files, scripts, runbooks, Cloudflare Workers (`scout/ops/cloudflare/<name>/`). |
| `scout/ops/ci/` | CI scripts. Each CI job calls one of these scripts. |
| `scout/data/` | Seed files. |
| `scout/tests/` | Python tests. |
| `scout/contracts/` | Contracts between parts. |
| `docs/rebuild/` | Plan, owner decisions, designs, code maps, runbooks, records. |

- The code maps in `docs/rebuild/code/` name old paths. Add the prefix `archive/v1/` to each old path.
  Example: `scout/backend/app/routers/meta.py` is now `archive/v1/scout/backend/app/routers/meta.py`.
- A design path `scout/<module>/...` means `scout/scout/<module>/...`.
- A design path `db/...`, `web/...`, `mobile/...`, `ops/...`, `tests/...` or `contracts/...` gets the prefix `scout/`.

## 6. Dependencies

- Pin each dependency to an exact version.
- Use only a version that is 7 days old or more on the day that you add it (owner, 2026-11-16).
- Python: add the package to `scout/pyproject.toml` with `==`. Then run `uv lock` in `scout/`.
  The setting `exclude-newer = "7 days"` makes uv refuse newer files. The lock file `scout/uv.lock` holds a hash for each file.
- Web: run `npm install --save-exact --before=<date 7 days ago> <package>@<version>` in `scout/web/`.
- Docker images and GitHub Actions: pin each one by digest or commit SHA. Write the version in a comment.
- Do not change the pins in `scout/ops/ci/lib.sh` without a new date check.

## 7. Database and migrations

- Write each migration as a dbmate SQL file in `scout/db/migrations/` with `-- migrate:up` and `-- migrate:down`.
- Each table belongs to the migration of exactly one work package (PLAN.md section 13.1, rule 12).
- Each migration that adds a table must also do these steps in the same file:
  1. Set the owner of the table to `scout_owner`.
  2. Add a comment on the table and on each column.
  3. Grant the privileges for the five roles: `scout_owner`, `scout_app`, `scout_worker`, `scout_explorer`, `scout_readonly`.
  4. If `query_data` can read the table, grant SELECT to `scout_readonly`. Add the table to `scout/db/readonly-tables.txt`.
- Do not give `scout_explorer` or `scout_readonly` a privilege on the schema `auth`.
- CI applies the migrations one at a time to an empty `postgis/postgis:16-3.6` database.
  After each migration, CI runs `scout/ops/ci/migration-rule.sql`. A violation fails the job.

## 8. Web app rules

- Do not use `{@html}`. Do not use `innerHTML`, `outerHTML` or `insertAdjacentHTML`.
  The eslint configuration `scout/web/eslint.config.js` enforces this rule.
- Bundle all scripts, fonts and styles. Do not load a script from a third-party host.
- Do not show a portal image. Show a portal URL as plain text only.
  Exception (owner, 2026-11-14): the listing panel buttons "Open in Redfin" and "Open in Zillow" are normal links
  with `target="_blank"` and `rel="noopener noreferrer"`. No prefetch and no preview.
- Keep UI text short (owner, 2026-11-15). A page shows headers, labels, buttons and short values only.
  Put each explanation or instruction in a tooltip or an info icon, or in a help doc page.
  Do not add description paragraphs or step lists to a page.

## 9. Writing style

- Write code comments, log messages and error messages in Simplified Technical English.
- Use short sentences and active voice. Do not use semicolons.
- Write one instruction in each sentence.

## 10. Tests and local checks

- Write tests first for money guards, egress, merge rules and reconcile rules.
- A work package is done only when each acceptance check passes in CI or in the stated manual test.
- Run each CI job on your computer with its script:

| CI job | Command |
|---|---|
| Python lint, unit tests, E-2 | `scout/ops/ci/python.sh` |
| Web lint, HTML rule, svelte-check, build | `scout/ops/ci/web.sh` |
| Migrations and migration rule | `CI_TAG=<package-id> scout/ops/ci/migrations.sh` and `--self-test` |
| Secret scan | `scout/ops/ci/gitleaks.sh` |
| Dependency audit | `scout/ops/ci/audit.sh` |
| Shell lint and E-3 source check | `scout/ops/ci/shellcheck.sh` and `scout/ops/ci/no-browser.sh source` |
| Image build and E-3 image check | `docker build --target app -t scout-app:local scout` and `scout/ops/ci/no-browser.sh image scout-app:local` |

- On an Apple Silicon (arm64) Mac, use the native test image `scout-pg-native:16-3.6` for a test database.
  `scout/ops/ci/lib.sh` selects it by itself. If the image is missing, run `scout/ops/ci/pg-native/build.sh`.
- On an x86_64 computer (Windows with WSL2, Linux, GitHub CI), the pinned `postgis/postgis` image runs natively.
- Do not add `--platform` to a test database command. Use `"$PG_PLATFORM"` from `lib.sh`.
- On the Windows workstation, run each CI script in WSL2 (Ubuntu 24.04), in the clone `~/code/scout`.
  The WSL clone has Docker Engine, uv and Node at the CI versions. `lib.sh` uses the pinned `postgis/postgis` image there.
  Example: `wsl.exe -d Ubuntu-24.04 --cd /home/jason/code/scout -- bash -lc 'scout/ops/ci/ops.sh'`.
  Do not run a CI script from a Windows clone. Git for Windows can check out CRLF line endings, and bash fails on them.
  A Windows clone must set `core.autocrlf false`. Commit LF line endings only.
- Remove each test container with `docker rm -f -v`, so that no volume stays.
- Give each test container a unique name with your work package ID, for example `pg-p0-03`.
- If you publish a host port, use a free port above 55400.
- Remove your containers at the end. Do not stop other containers. Do not change the Colima settings or the WSL settings.

## 11. CI

<<<<<<< HEAD
- CI runs on the Windows build machine, not on GitHub (owner, 2026-11-16). GitHub stores the code only.
- `scout/ops/ci/local-ci.sh` runs all 31 jobs, 3 at a time (`CI_PARALLEL`), each in its own clone. Each job calls a script in `scout/ops/ci/`.
  The commits run one at a time: two runs of the same job would use the same database port.
- The systemd user timer `scout-ci.timer` in WSL runs `scout/ops/local/ci-poll.sh` each 5 minutes.
  It tests each new head of `main`, `rebuild/integration` and each open pull request.
  A pull request runs only the jobs for the files it changes (`select_jobs` in `ci-poll.sh`). `main` and integration run all jobs.
  It sends the result to GitHub as the commit status `local-ci`. Merge a pull request only when `local-ci` is green.
- After a pass on `main`, `scout/ops/ci/publish-image.sh` pushes the app image to the Scout registry on Unraid
  (`127.0.0.1:55500`, CNCF Distribution, only reachable over SSH). It prints the `deploy.sh` command.
- `.github/workflows/ci.yml` is history. Do not add GitHub Actions jobs. Do not use GHCR.
- `.github/dependabot.yml` updates `/scout`, `/scout/web` and the Docker images. Each update waits 7 days.
=======
- GitHub Actions runs `.github/workflows/ci.yml` on each pull request and on each push to `main` and `rebuild/**`.
- The image job runs only on a push to `main`. It uses the GitHub Actions layer cache.
- `.github/dependabot.yml` updates `/scout`, `/scout/web`, the Docker images and the Actions. Each update waits 7 days.
>>>>>>> origin/rebuild/integration
