# P0-09: phase 0 gate (owner)

Rules: `docs/rebuild/PLAN.md` section 13.2 (row P0-09), section 6.3 (E-13) and section 14.1 (calibration). Record file: `docs/rebuild/phase-0-report.md`.

## 1. Before you start

1. P0-01 to P0-08b and L1 are done. The live deploy (P0-08b) is 48 hours old or more.
2. Section 4 of `README.md` in this folder is done (the SQL folder is on the server).
3. Time: about 1 hour of work, plus the 24-hour capture.

## 2. Login on three devices

Do these steps on a desktop browser, the owner's Android phone and the wife's iPhone:

1. Open `https://app.scoutguide.net`.
2. Log in with the password and the authenticator code.
3. Make sure that the map shows.
4. Do the steps of `docs/rebuild/runbooks/p0-07-phone-check.md` on each phone.

Pass: the login and the map work on each of the three devices.

## 3. Database checks

On the server, run:

```
/mnt/user/appdata/scout/ops/dc.sh exec -T db psql -X -U scout -d scoutguide -v ON_ERROR_STOP=1 \
  < /mnt/user/appdata/scout/owner-tests/sql/p0-09.sql
```

Expected result:

| Check | Pass condition |
|---|---|
| `jobs.request_log` rows, all time | 0 |
| Enabled providers | 0 |
| Newest good dump in R2 | exists |
| Newest good dump age | 30 hours or less (nightly backup) |
| Passed restore tests | 1 or more |
| Backup steps with an error in the last 7 days | 0. A CHECK row needs a look at the backup log. |

If a row is FAIL, stop the gate. Read sections 7 and 8 of `scout/ops/runbooks/deploy.md`, or tell the lead agent.

## 4. 24-hour capture (E-13)

1. On the server, start the capture:

   ```
   /mnt/user/appdata/scout/ops/capture.sh start 86400
   ```

2. Use the app as usual for 24 hours. Do not start a provider.
3. After 24 hours, write the summary:

   ```
   /mnt/user/appdata/scout/ops/capture.sh summary
   ```

4. Copy the newest `summary.txt` from the capture folder to `~/scout-tests/p0-09/` on the Mac. It holds addresses, ports and DNS names. It holds no content.
5. Check it:

   ```
   cd <repository>/scout
   uv run --locked python ops/tests/owner/capture_check.py ~/scout-tests/p0-09/summary.txt --phase 0 \
     --out ~/scout-tests/p0-09/e13.md
   ```

Expected result: PASS. Only the Tunnel (port 7844, names under `argotunnel.com` or `cftunnel.com`) and DNS (port 53) leave the Scout bridges.

- FAIL: a portal name left a bridge. Stop. Disable all providers. Tell the lead agent at once.
- CHECK: a name or a port is not on the phase 0 list. Find the container that sent it. Record the reason.

## 5. Calibration of the meters (PLAN.md 14.1)

1. Before one Fable package starts, read the Fable meter and the all-models meter on claude.ai (Settings > Usage). Write both values.
2. After the package ends, read both meters again.
3. Get the tokens of each model for the package from the orchestrator log.
4. Do steps 1 to 3 for one Opus package.
5. Do steps 1 to 3 for the full phase.
6. Write `~/scout-tests/p0-09/meters.csv`:

   ```
   label,kind,fable_before,fable_after,all_before,all_after,fable_tokens,opus_tokens
   P0-03,fable_package,10,14,40,42,2000000,0
   P0-04,opus_package,14,14,42,43,0,500000
   phase 0,phase,10,20,40,60,4000000,2000000
   ```

   `kind` is `fable_package`, `opus_package` or `phase`. The meter values are percent.
7. Run:

   ```
   uv run --locked python ops/tests/owner/calibration.py meters ~/scout-tests/p0-09/meters.csv \
     --out ~/scout-tests/p0-09/meters.md
   ```

Expected result: one tokens-per-percent value for Fable and one for Opus. These values replace assumptions A1 and A2 of PLAN.md 14.1. Repeat this section in the first Max week.

## 6. GitHub Actions minutes

1. On the Mac, in the repository, list the CI runs of the phase:

   ```
   mkdir -p ~/scout-tests/p0-09/runs
   gh run list --limit 200 --json databaseId --jq '.[].databaseId' > ~/scout-tests/p0-09/run-ids.txt
   while read -r id; do
     gh run view "$id" --json databaseId,jobs > ~/scout-tests/p0-09/runs/"$id".json
   done < ~/scout-tests/p0-09/run-ids.txt
   ```

2. Count the work packages that are done and the total in PLAN.md section 13.
3. Run (use the monthly minute limit of your GitHub plan, owner action 0.17):

   ```
   uv run --locked python ops/tests/owner/calibration.py ci-minutes ~/scout-tests/p0-09/runs/*.json \
     --packages-done <done> --packages-total <total> --monthly-limit <limit> --out ~/scout-tests/p0-09/ci.md
   ```

Expected result: the minutes so far and the projection for the full build. If the projection is above the plan limit, tell the lead agent.

## 7. Record table

Copy into `docs/rebuild/phase-0-report.md`, with the kit tables below it:

| Check | Date | Result | Pass |
|---|---|---|---|
| Login desktop | | | yes / no |
| Login Android | | | yes / no |
| Login iPhone | | | yes / no |
| `jobs.request_log` rows after 48 hours | | | 0 |
| Enabled providers | | | 0 |
| 24-hour capture (E-13) | | names and ports | Tunnel and DNS only |
| Nightly backup in R2 | | file, age | yes / no |
| Restore test | | `ops.backup_log` id | yes / no |
| Fable tokens per Fable percent | | | |
| Opus tokens per all-models percent | | | |
| Phase tokens per all-models percent | | | |
| GitHub Actions minutes so far, projection | | | under the plan limit: yes / no |
