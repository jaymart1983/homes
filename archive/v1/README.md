# Archive: Scout v1 (replaced)

This folder holds the old Scout app. The rebuild replaces it. Do not change these files. Do not build or run them.

- `scout/`: the old backend, scraper, Android client, Caddy, n8n flows and old migrations.
- `mail-worker/`: the old Cloudflare mail Worker with the D1 layer.
- `scout-claude-code-build-prompt.md`: the old build prompt. It is replaced.

The new code is in `scout/` at the repository root. The plan is `docs/rebuild/PLAN.md`.
The code maps in `docs/rebuild/code/` name old paths. Add the prefix `archive/v1/` to each old path.
