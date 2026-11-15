# Owner test kits (work package OWNER-TESTS)

This folder holds one runbook for each test that only the owner can run. Each runbook gives the exact steps, the expected result and a record table. The kit scripts in `scout/ops/tests/owner/` evaluate the saved results. No kit script sends a network request.

## 1. Kits

| Runbook | Tests | When (PLAN.md) | Record file |
|---|---|---|---|
| [l0a-realtyapi-t1-t5.md](l0a-realtyapi-t1-t5.md) | L0a: T1 to T5 | Phase 1, before L1c is final and before O4 | `docs/rebuild/research/realtyapi-test.md`, new section 13 |
| [l0b-photo-t6.md](l0b-photo-t6.md) | L0b: T6 | Phase 1, after L10 and owner action O5 | `docs/rebuild/research/realtyapi-test.md`, section 13 |
| [pc10-property-t1-t3.md](pc10-property-t1-t3.md) | PC-10: T1, T2, T3 | Phase 3, after PC-2 | `docs/rebuild/research/tax-join-test.md`, `docs/rebuild/research/shovels-test.md` |
| [ai12-area-intel.md](ai12-area-intel.md) | AI-12a: T-A1. AI-12b: T-C1, T-O1 | Phase 3, after AI-8a and AI-11b | `docs/rebuild/research/area-intel-tests.md` |
| [ch11-chat-gates.md](ch11-chat-gates.md) | CH-11: G-S1 to G-S5 (G-S3 with T-MCP-B) | Phase 2 (G-S3), phase 5 (others) | `docs/rebuild/research/shared-chat-gate-tests.md` |
| [p0-09-gate.md](p0-09-gate.md) | P0-09 phase 0 gate | End of phase 0 | `docs/rebuild/phase-0-report.md` |
| [p1-gate.md](p1-gate.md) | P1-GATE | End of phase 1 | `docs/rebuild/phase-1-report.md` |
| [p2-gate.md](p2-gate.md) | P2-GATE | End of phase 2 | `docs/rebuild/phase-2-report.md` |
| [p3-gate.md](p3-gate.md) | P3-GATE | End of phase 3 | `docs/rebuild/phase-3-report.md` |
| [m-gate.md](m-gate.md) | M-GATE: mail T1 to T6, T-MCP-B mail prompt | End of phase 4 | `docs/rebuild/research/mail-tests.md` |

## 2. Rules for each test

1. Do not open a listing portal page or a portal image URL on the home network. This includes `redfin.com`, `zillow.com`, `realtor.com`, `homes.com`, `trulia.com`, `ssl.cdn-redfin.com`, `rdcpix.com` and `photos.zillowstatic.com`.
2. Open photos only through `img.scoutguide.net`.
3. Do not paste a key, a password, a token or the home IP address in a chat, a record file or a commit.
4. Do not run the photo Worker with a plain `wrangler dev`.
5. Keep the test files outside the repository. Use the folder `~/scout-tests/<test>/` on the Mac. Some files contain listing data.
6. Write only counts, decisions and dates in a record file. Do not write listing values, MLS text or addresses.
7. A test that costs credits or money needs your yes first. Each runbook states the cost.

## 3. How to run a kit script

Run each kit script on the Mac, in the folder `scout/` of the repository:

```
cd <repository>/scout
uv run --locked python ops/tests/owner/<script>.py <command> ...
```

Each script prints a Markdown record table. Add `--out <file>` to also write the table to a file. Copy the table into the record file.

The exit code of a script:

| Code | Meaning |
|---|---|
| 0 | PASS |
| 1 | FAIL. The table gives the decision. |
| 2 | An input file or an argument is not valid. The error message tells you what to correct. |
| 3 | CHECK. A person must look at one item. |

## 4. How to run a SQL file on the Unraid server

The image does not contain `scout/ops/tests/`. Copy the SQL folder to the server one time, and again after each change.

1. On the Mac, run this command:

   ```
   scp -r <repository>/scout/ops/tests/owner/sql root@<unraid address>:/mnt/user/appdata/scout/owner-tests/
   ```

2. On the Unraid server, run a SQL file:

   ```
   /mnt/user/appdata/scout/ops/dc.sh exec -T db psql -X -U scout -d scoutguide -v ON_ERROR_STOP=1 \
     < /mnt/user/appdata/scout/owner-tests/sql/<file>.sql
   ```

3. Some files need a variable. Add `-v name=value` before the `<` sign, for example `-v from='2026-12-01 00:00-07'`.
4. Each SQL file only reads data. No SQL file changes a row.
5. A file that prints CSV can write to a file: add `> /mnt/user/appdata/scout/owner-tests/<name>.csv` at the end. Copy the file to the Mac with `scp`.

| SQL file | Use | Variables |
|---|---|---|
| `p0-09.sql` | Phase 0 gate checks | none |
| `p1-gate.sql` | E-5, E-6, month spend, vendor balance | none |
| `p2-gate.sql` | MCP and submission limits | `from` |
| `p3-gate.sql` | Requests each day and host check | `days` |
| `t6-old-photos.sql` | 20 old photo URLs for T6 | none |
| `t-a1-export.sql` | Ledger export for T-A1 (CSV) | `from`, `to` |
| `t-o1-sample.sql` | 60 "open" places for T-O1 (CSV) | `seed` |
| `gs2-export.sql` | Chat cost and speed export for G-S2 (CSV) | `from` |

## 5. Checks of the kits in CI

- `scout/ops/ci/python.sh` runs the unit tests of each kit script (`scout/tests/owner/`) with synthetic files.
- `scout/ops/ci/owner-sql.sh` runs each SQL file against an empty migrated database with test rows. Set `CI_TAG` and `OWNER_DB_PORT`.
