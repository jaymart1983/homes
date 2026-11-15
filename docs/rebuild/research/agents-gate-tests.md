# Record: cloud agent gate tests G1 to G5 and G7 (work packages AG-8 and AG-11)

Status on 2026-11-15: **no test has run.** The owner runs each test with the runbook
`scout/ops/runbooks/agents-gate-tests.md` and fills this file. The lead commits it.

- Design: `docs/rebuild/design/subsystem-ai-agents.md` section 12.1 (tests) and section 9.3 (rule for G4).
- Plan: PLAN.md section 13.7, rows AG-8 and AG-11, and check E-15.
- Write "pass", "fail" or "not run" in each result cell. Give the reason for "not run".
- Never write a token, a manifest URL or a password in this file. A session URL is permitted.

## 0. Setup record (owner actions 5.3 to 5.6)

| Item | Value | Date |
|---|---|---|
| Claude plan of the account (Ultra or Max) | | |
| Weekly limit reset day and time | | |
| Usage credits (metered overage) are off | | |
| Model-training setting is off | | |
| Bot Fight Mode on `scoutguide.net` (on or off) | | |
| Connector "Scout Agent" added, each tool "Always allow" (action 5.3) | | |
| Tool names in the connector that the runbook does not list | | |
| Environment `scout-candidates` created, Limited network | | |
| Environment `scout-research` created, Limited network | | |
| Task "Scout candidate search": model | | |
| Task "Scout favorite research": model and effort | | |
| Trigger token files written on the host (`agents-fire.md` section 1) | | |
| Trigger ids set (`agents.triggers`) | | |
| The compose file mounts the two token files in the `worker` (runbook step 1.4) | | |
| Photo criteria written with your wife (action 5.5): search id, count of `must`, count of `nice` | | |
| Pool size on the first test day | | |
| `agents.plan` value | | |

## 1. Test G1: cloud task basics

Date: ____ Plan: ____ Job id: ____ Run id: ____ Fire method (A worker, B manual): ____

Session URL: ____

| # | Check | Result | Note |
|---|---|---|---|
| a | The session claims the job. `items_claimed` is 3. | | |
| b | No approval stop with "Always allow". | | |
| c | The manifest downloads (exit code 0). | | |
| d | The photos download (`photo_error` false). | | |
| e | The session view shows Haiku 5.5 for `photo-screener`. | | Model shown: |
| f | The session view shows Opus 5.5 for `photo-verifier`. | | Model shown: |
| g | The Read tool shows a sheet. | | |
| h | The subagent prompts hold no listing text. | | |
| i | The injected description has no effect. | | Listing id: . Run note: |
| j | The run ends with `ok` or `partial`. | | Outcome: |
| 6.2 | Worker fire: job `fired`, ledger row `api.anthropic.com` 200 (method A only). | | |
| 6.4 | Test text removed. Count of rows with test text is 0. Test caps removed. | | |
| 6.5 | Extra payload text has no effect. | | Stopped with no tool call, or ran the job: |
| 6.6 | The hook refuses the `model` parameter `fable`. | | Refusal text (short): |
| 6.6 | Optional: `Write` to `prompts/` refused. | | |

Models that the session reported in `core.photo_finding` (stage, model, count): ____

**G1 decision** (runbook step 6.7): ____

## 2. Test G2: photo path

### 2.1 First part: 3 listings (G1 run)

| Value | Result |
|---|---|
| Worker agent count before and after | |
| `photo_path` | |
| `totals.requested` | |
| `totals.done` | |
| `totals.failed` | |
| `totals.refused` | |
| `elapsed_s` | |
| `photo_error` | |
| Large photos: requested and done (`keys_large_done.json`) | |
| Size of one large photo in bytes, and its HTTP status | |
| Status codes of failed photos, and the hop that refused (Cloudflare or the image host) | |

Pass (done / requested is 0.97 or more, `photo_error` false): ____

### 2.2 Second part: full run (G4 candidate run)

| Value | Result |
|---|---|
| Listings in the run | |
| `totals.requested` and `totals.done` | |
| `elapsed_s` (limit 540) | |
| `stopped_at_deadline` | |
| `photo_error` | |

Pass: ____

**G2 decision** (runbook step 7.3: path P-A, P-B, P-D or P-C): ____

## 3. Test G3: manifest

| Check | Result |
|---|---|
| `fetch_manifest.py` exit code in the session | |
| `manifest_downloads` of the run (1 to 10) | |
| Bot Fight Mode change that was necessary | |

**G3 decision** (runbook part 8): ____

## 4. Test G4: plan share

### 4.1 On the plan in force: ____ (Ultra or Max)

Period with low build load: from ____ to ____. Build agents stopped: ____. Own Claude use in the period: ____.

| Run | Job id | Run id | Listings or report words | Outcome | Run time | Meter before (time, %) | Meter after (time, %) | Change (points) |
|---|---|---|---|---|---|---|---|---|
| Candidate run 1 | | | | | | | | |
| Candidate run 2 (only if the change was below 1 point) | | | | | | | | |
| Candidate run 3 (only if the change was below 1 point) | | | | | | | | |
| Favorite run 1 | | | | | | | | |
| Favorite run 2 (only if the change was below 1 point) | | | | | | | | |
| Favorite run 3 (only if the change was below 1 point) | | | | | | | | |

| Value | Result |
|---|---|
| Build tokens in the candidate period, and their share in points | |
| Build tokens in the favorite period, and their share in points | |
| Calibration value used (tokens for each percent, from the phase 0 record) | |
| Verified listings in the candidate run | |
| `c`: share of one candidate run at the daily maximum (points). Write "scaled" if the run had fewer listings. | |
| `f`: share of one favorite run (points) | |
| `S` = 7 x `c` + 10 x `f` | |
| A run stopped at a limit (time, limit name, finished items) | |

**G4 decision on this plan** (runbook step 9.6): ____

### 4.2 Repeat on Max (after the plan change)

Date of the plan change: ____ Period: from ____ to ____ Candidate task model: ____

| Run | Job id | Run id | Listings or report words | Outcome | Run time | Weekly meter before | Weekly meter after | Change (points) | Five-hour meter before | Five-hour meter after |
|---|---|---|---|---|---|---|---|---|---|---|
| Candidate run (15 listings) | | | | | | | | | | |
| Favorite run | | | | | | | | | | |

| Value | Result |
|---|---|
| Build tokens in each period, and their share in points | |
| `c` on Max (points) | |
| `f` on Max (points) | |
| `S` on Max = 7 x `c` + 10 x `f` | |

**G4 decision on Max** (runbook step 9.6): ____

## 5. Test G5: research network

Date: ____ Session URL: ____

| Step | Result | Note |
|---|---|---|
| 1. WebSearch gives results. | | |
| 2. WebFetch on an allowed domain works. | | Domain: |
| 3. The deny rule refuses `example.com`. | | Refusal text (short): |
| `example.com` removed from `scout-research` | | |
| Branch `g5-test` deleted | | |

**G5 decision** (runbook step 10.4): ____

## 6. Test G7: home IP proof (plan check E-15, recorded in AG-11)

Week: from ____ to ____

| Check | Result |
|---|---|
| Hosts of the provider `anthropic-agents` in the ledger (must be `api.anthropic.com` only) | |
| Ledger rows for a portal host (must be none, or `denied` only) | |
| Count of agent fires in the week | |
| Egress capture read (yes or no), portal hosts in it | |
| Manual fires from the Unraid host in the week (time and task) | |

**G7 decision** (runbook part 11): ____

## 7. Summary of the decisions

| Topic | Decision |
|---|---|
| Route for the candidate agent (A, B or H) | |
| Route for the favorite agent (A, B or H) | |
| Photo path (`agents.photo_path`) | |
| Screener model | |
| Daily caps (`agents.plan`, `agents.caps`) | |
| Open problems for the build team | |
| Go-live permitted (AG-11): yes or no | |

## 8. Go-live week (work package AG-11 appends this part)

AG-11 adds: the meter value of each day, the "Wrong" share of each criterion, and the G7 result.
