# Runbook: area report requests (work package AI-8a)

The owner runs these steps. An agent never runs them.
Design: `docs/rebuild/design/subsystem-area-intel.md` sections 3.1, 3.4, 3.5 and 8.2, and row AI-8a.
Plan: `docs/rebuild/PLAN.md` section 13.5, row AI-8a.

## 1. What can request a report

| Source | Trigger | Parts | Over the daily limit |
|---|---|---|---|
| Button "Get area report" in the listing panel | `button` | The check boxes | Refused, `daily_limit` |
| Button "Refresh" | `refresh` | The check boxes | Refused, `daily_limit` |
| New favorite in the Scout app | `favorite` | `house_permit` only | `queued_next_day`, never refused |
| "Request area report" in the review list | `ai` | All four parts, 1 mile | Refused. The review item stays open. |

- No MCP tool requests a report. `get_listing_report` reads the stored report only.
- A favorite from a `send_to_scout` mark item queues no job. It adds one review item of the kind `needs_research`.
- The app writes one `core.listing_report` row and one job in the queue `interactive`. The app sends no outbound request.
- Only the worker sends the requests of a report.

## 2. Limits

| Limit | Value | Code constant in `scout/scout/core/area_reports.py` |
|---|---|---|
| Reports each day, all users (America/Denver) | 20 | `DAILY_LIMIT` |
| Refresh for one listing | 1 in 24 hours | `REFRESH_HOURS` |
| Cache time of a favorite report | 30 days | `FAVORITE_CACHE_DAYS` |
| Cache time of the button | 7 days with activity or plans, else 30 days | `CACHE_DAYS` |

- An open report or a fresh report that covers the request stops a second report. The app returns that report.
- The global pause refuses the button, the refresh and the review action with `global_pause`.
- A favorite during the global pause is queued. The worker then sends no request, and each layer shows `off`.
- A refused request keeps its row with the state `refused`. A refused row does not use the limit.

## 3. API routes

| Route | Use |
|---|---|
| `POST /api/listings/{id}/area-report` | The button. Body: `parts`, `radius_mi` (0.25, 0.5 or 1), `refresh`. |
| `GET /api/listings/{id}/area-report` | The newest request, the newest stored report and the limits. |
| `GET /api/listings/{id}/area-report/{report_id}/features` | GeoJSON: listing point, parcel polygon and items. |

Status codes of the POST: 202 (new report), 200 (an existing report covers the request), 429 (limit), 503 (global pause),
404 (no visible listing), 422 (bad value).

## 4. Manual test after the deploy

1. Open a Salt Lake City listing in the Scout app at `https://app.scoutguide.net`.
2. Tap the favorite button of a listing that has no report.
3. Run this query in the admin explorer. Expect one row with the trigger `favorite` and the part `house_permit`.

```sql
SELECT id, listing_id, parts, trigger, requested_by, state, refused_reason, requested_at, finished_at
  FROM core.listing_report
 ORDER BY requested_at DESC
 LIMIT 10;
```

4. Remove the favorite and set it again. Expect no new row.
5. Wait until the state is `done` or `partial`. Expect this in less than 1 minute.
6. Ask Claude or Gemini: "What does Scout know about permits on listing <id>?" Expect a call of `get_listing_report`.
7. Send a summary with `send_to_scout` that marks one listing as a favorite. Expect no new report row.
   Expect one open review item with the buttons "Start house research" and "Request area report".
8. Tap "Request area report" on that review item. Expect one new row with the trigger `ai` and four parts.

The button of the listing panel comes with work package AI-8b. Until then, step 8 gives the full report.

## 5. Reports of today

```sql
SELECT state, trigger, count(*)
  FROM core.listing_report
 WHERE (requested_at AT TIME ZONE 'America/Denver')::date = (now() AT TIME ZONE 'America/Denver')::date
 GROUP BY 1, 2
 ORDER BY 1, 2;
```

## 6. Problems

| Symptom | Cause | Action |
|---|---|---|
| The button gives "daily limit" | 20 reports ran today | Wait for the next day. |
| A favorite report has the state `queued_next_day` | The daily limit was reached | No action. The job starts after midnight. |
| A report stays `queued` | The worker is stopped, or the `interactive` slot is busy | See `scout/ops/runbooks/worker.md`. |
| Each layer of a report shows `off` | The global pause is on | Turn the global pause off. Then tap "Refresh". |
