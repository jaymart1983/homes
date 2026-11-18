# Runbook: create the private agent repository `scout-agents` (work package AG-7)

The owner runs these steps. An agent never runs them. This runbook covers owner action 5.1 of PLAN.md section 16 and owner actions 3, 6 and 7 of `docs/rebuild/design/subsystem-ai-agents.md` section 11.

The Scout repository holds the source copy at `scout-agents/`. The cloud tasks use a separate private GitHub repository with the same files. CI job `agents-repo` (`scout/ops/ci/agents-repo.sh`) checks the copy on each push.

## 0. Before you start

1. CI job "Agent repository checks (AG-7)" passed on the Scout commit that you copy.
2. You are signed in to `gh` on your Mac (`gh auth status`).
3. Usage credits (metered overage) are off at claude.ai Settings > Usage.
4. The model-training setting is off in your Claude account.

## 1. Create the private repository

Run on your Mac. Replace `<scout>` with the path of your Scout clone.

```sh
cd <scout>
git pull
scout/ops/ci/agents-repo.sh
gh repo create scout-agents --private --description "Scout cloud agent prompts and tools"
tmp="$(mktemp -d)"
cp -R scout-agents/. "$tmp/"
rm -rf "$tmp/.venv" "$tmp/work"
cd "$tmp"
git init -b main
git add .
git status --short
```

Check the `git status` list:

- It shows `.claude/settings.json` and the three files in `.claude/agents/`.
- It shows no `.venv/`, no `work/`, no image file and no `.env` file.

Then push:

```sh
git commit -m "AG-7: agent repository"
git remote add origin "https://github.com/$(gh api user -q .login)/scout-agents.git"
git push -u origin main
```

## 2. Protect `main`

On github.com, open `scout-agents` > Settings > Rules > Rulesets > New branch ruleset:

1. Name: `main`. Enforcement: Active. Target: the default branch.
2. Turn on "Require a pull request before merging".
3. Turn on "Block force pushes".
4. Leave the bypass list empty.
5. Save.

Result: a cloud session cannot change `main`. An injected instruction cannot change the prompts, the hooks or the deny rules of later runs.

## 3. Connect GitHub to Claude Code on the web

1. Open claude.ai/code. Connect GitHub and give access to `scout-agents` only.
2. A task stops after 72 hours without GitHub access. Keep the connection.

## 4. Cloud environments

Create two environments. Both use Limited network. Do not set `CLAUDE_CODE_SUBAGENT_MODEL`.

| Environment | Allowed domains |
|---|---|
| `scout-candidates` | `img.scoutguide.net`, `app.scoutguide.net`, the package registries (Limited default) |
| `scout-research` | The same, plus the research list of design section 7.3 (`slc.gov`, `saltlakecounty.gov`, `lehi-ut.gov`, `cityofboise.org`, `adacounty.id.gov`, `commerce.utah.gov`, `ksl.com`, `sltrib.com`, `deseret.com`, `idahostatesman.com`, `boisedev.com`, the school district sites) |

Never add a portal host (`redfin.com`, `zillow.com`, `realtor.com`, `homes.com`, `trulia.com` or their image hosts). Add `ssl.cdn-redfin.com` only when gate test G2 selects path P-B.

Setup script of each environment (also in `scout-agents/README.md`):

```bash
set -e
python3 -c 'import sys; assert sys.version_info >= (3, 11), "Python 3.11 or later is necessary."'
# The setup script does not run in the repository folder. Find the requirements file first.
req=$(find / -path '*/scout-agents/tools/requirements.txt' -not -path '/proc/*' 2>/dev/null | head -1)
[ -n "$req" ] && python3 -m pip install --quiet --require-hashes -r "$req" || echo "requirements not found"
```

## 5. Cloud tasks

Create the tasks after the Scout user `agent` and the "Scout Agent" connector exist (owner actions 5.2 and 5.3).

| Task | Repository | Environment | Model | Connectors | Trigger |
|---|---|---|---|---|---|
| Scout candidate search | `scout-agents` | `scout-candidates` | Opus 5.5 (Sonnet 5.5 on Max) | "Scout Agent" only | API trigger only, no schedule |
| Scout favorite research | `scout-agents` | `scout-research` | Opus 5.5 | "Scout Agent" only | API trigger only, no schedule |

Use the saved prompt text of `scout-agents/README.md` section "Saved task prompts". Copy each trigger token one time into Scout Settings > AI agents (runbook `agents-fire.md`).

## 6. Check

Gate test G1 (work package AG-8) checks the result in a real session:

1. The session view shows Haiku 5.5 for `photo-screener` and Opus 5.5 for `photo-verifier`.
2. The hook refuses an Agent call with a `model` parameter.
3. A `Write` to `prompts/` is refused.
4. A `WebFetch` to a portal host is refused.

## 7. Update the repository later

1. Change the files in `scout-agents/` of the Scout repository. CI must pass.
2. Copy the changed files to a branch of the private repository.
3. Open a pull request in `scout-agents` and merge it. The ruleset needs the pull request.

## Rollback

Pause the agents in Scout Settings > AI agents. Then revert the pull request in `scout-agents`.
