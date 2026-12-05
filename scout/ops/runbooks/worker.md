# Runbook: turn on the worker (work package W-01)

The owner runs these steps on the Unraid host. An agent never runs them.
The worker is the second container of the same app image (PLAN.md section 3.1). It runs the job queue,
the scheduler and the connectors. After these steps the worker runs, but it sends no data request:

- The global pause (`ops.setting` key `egress.global_pause`) is on after install.
- Each provider in `jobs.provider` is disabled after install.
- Work package L3 supplies the egress client. Before L3, a connector that tries a request stops with an error.

## 0. Before you start

Check each item:

1. Phase 0 is done (P0-08b). `dc.sh ps` shows `db` and `app`.
2. You deployed a release that has the migration `0020_w01_worker.sql`. Check:

   ```sh
   cd /mnt/user/appdata/scout/ops
   ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c \
     "select count(*) from public.schema_migrations where version = '0020'"
   ```

   The result must be `1`. If it is `0`, deploy the new release first (`deploy.md`).

The examples use the superuser `scout` (after the cutover). Use the name in `SCOUT_DB_SUPERUSER` if it is different.

## 1. Give the worker role a password

1. Make a password and write it to `worker.env`:

   ```sh
   ENVD=/mnt/user/appdata/scout/env
   cp -n /mnt/user/appdata/scout/ops/env/worker.env.example "$ENVD/worker.env"
   chmod 600 "$ENVD/worker.env"
   PW="$(openssl rand -hex 24)"
   sed -i "s|^SCOUT_DB_WORKER_PASSWORD=.*|SCOUT_DB_WORKER_PASSWORD=$PW|" "$ENVD/worker.env"
   ```

2. Set the same password on the role `scout_worker` and allow the login:

   ```sh
   printf "ALTER ROLE scout_worker LOGIN PASSWORD '%s';\n" "$PW" \
     | ./dc.sh exec -T db psql -X -q -U scout -d postgres -v ON_ERROR_STOP=1
   unset PW
   ```

3. Check: the next command shows `scout_worker|t|t`.

   ```sh
   ./dc.sh exec -T db psql -X -At -U scout -d postgres -c \
     "select rolname, rolcanlogin, rolpassword is not null from pg_authid where rolname = 'scout_worker'"
   ```

## 2. Make the secret files

Compose mounts two file secrets into the worker. The files must exist, also when they are empty.
Do not put a key in them now. The packages L4 and SUB-01 tell you when to add each key.

Compose file secrets outside swarm are bind mounts. They keep the owner and the mode of the host file.
The worker runs as uid 10001 and gid 10001 (user `scout` of the image). Thus uid 10001 must own each file.

```sh
SECD=/mnt/user/appdata/scout/secrets
mkdir -p "$SECD"
for f in realtyapi_key anthropic_key; do
  [ -e "$SECD/$f" ] || install -m 400 /dev/null "$SECD/$f"
  chown 10001:10001 "$SECD/$f"
  chmod 400 "$SECD/$f"
done
ls -ln "$SECD"
```

The `ls -ln` output must show `-r--------` and `10001 10001` for each file.
When you write a key into a file later, keep the owner and the mode. Run the `chown` and `chmod` lines again after each write.

## 3. Turn on the profile and start the worker

1. Open `/mnt/user/appdata/scout/env/host.env`. Set this line:

   ```sh
   COMPOSE_PROFILES=worker
   ```

   From now on, `deploy.sh` and `rollback.sh` start the worker with each app release.

2. Start the worker with the current release:

   ```sh
   ./dc.sh up -d --no-deps worker
   ```

3. Wait 1 minute. Then check the state:

   ```sh
   ./dc.sh ps worker
   ./dc.sh logs --tail 20 worker
   ```

   The state must show `healthy`. The log must show the line `The worker ... started: queue interactive with 1 slot, queue default with 2 slots.`

## 4. Checks after the start

Run each query. Write each result in `docs/rebuild/phase-1-record.md` with the time.

```sh
q() { ./dc.sh exec -T db psql -X -At -U scout -d scoutguide -c "$1"; }
q "select count(*), max(at) from jobs.worker_heartbeat"                 # 1 row each minute
q "select count(*) from jobs.procrastinate_workers"                     # 2 (interactive and default)
q "select value from ops.setting where key = 'egress.global_pause'"     # true
q "select count(*) from jobs.provider where enabled"                    # 0
q "select count(*) from jobs.request_log where outcome not in ('paused', 'denied', 'budget')"  # 0
```

The last query counts only the requests that left the worker. The egress client also writes a row with
outcome `paused`, `denied` or `budget` for each request that it refuses. Such a request did not leave.

Check that the worker can read each secret file. Each command must show `ok`:

```sh
for f in realtyapi_key anthropic_key; do
  ./dc.sh exec -T worker test -r "/run/secrets/$f" && echo "ok $f" || echo "FAIL $f: do step 2 again"
done
```

Check E-4 in the worker. Each portal name must resolve to `0.0.0.0` or `::` only:

```sh
for h in redfin.com www.redfin.com ssl.cdn-redfin.com zillow.com photos.zillowstatic.com realtor.com homes.com trulia.com; do
  ./dc.sh exec -T worker getent ahosts "$h" | awk '{print $1}' | sort -u | tr '\n' ' '; echo " $h"
done
```

## 5. Test E-10 (global pause, 24 hours)

1. Record the start time: `q "select now()"`.
2. Leave the global pause on for 24 hours. Do not change a provider.
3. After 24 hours, run this query. It counts only the requests that left the worker:

   ```sh
   q "select count(*) from jobs.request_log where at > '<start time>' and outcome not in ('paused', 'denied', 'budget')"
   ```

4. The result must be `0`. Write it in `docs/rebuild/phase-1-record.md` as the E-10 result.
   Rows with outcome `paused`, `denied` or `budget` are refused requests. They did not leave.
   Write their count in the record too: `q "select outcome, count(*) from jobs.request_log where at > '<start time>' group by outcome"`.
5. Also check: `q "select count(*) from jobs.worker_heartbeat where at > '<start time>'"`. The result must be about 1440.

The CI job `worker` (`scout/ops/ci/worker.sh`) tests E-10 and E-12 with a test database on each push.

## 6. The global pause and the provider switches

Only the owner turns the global pause off. Do it at the first live run (work package L14), not before.

```sh
# Turn the global pause off.
q "update ops.setting set value = 'false', updated_by = 'owner', updated_at = now() where key = 'egress.global_pause'"
# Turn the global pause on. All providers stop before their next request.
q "update ops.setting set value = 'true', updated_by = 'owner', updated_at = now() where key = 'egress.global_pause'"
```

A missing row or a value other than `false` counts as "paused".

Block rule (E-12): an HTTP 403 or 429 pauses the provider for 1 hour, or longer if the response asks for it.
Three blocks in sequence disable the provider and add an alert to the notification list.
To see the state: `q "select key, enabled, paused_until, block_count, pause_reason from jobs.provider"`.
Find the cause before you enable a disabled provider again.

## 7. Stop the worker

```sh
./dc.sh stop worker
```

The worker gives running jobs 45 seconds. Then it cancels them. A cancelled run ends with outcome `error`.
It keeps the raw records of the pages that it fetched, but no canonical row. To keep the worker off after the next deploy, remove `worker` from
`COMPOSE_PROFILES` in `host.env`.

## 8. If the worker is not healthy

1. Read the log: `./dc.sh logs --tail 100 worker`.
2. `The worker cannot start. These required settings are missing: SCOUT_DB_WORKER_PASSWORD`: do step 1 again.
3. `password authentication failed for user "scout_worker"`: the password in `worker.env` and on the role differ. Do step 1 again.
4. `bind source path does not exist: .../secrets/...`: do step 2.
5. `Permission denied` on `/run/secrets/...`: uid 10001 does not own the file. Do step 2 again.
6. The health check reads the heartbeat file. If the database does not answer, the worker writes no heartbeat
   and becomes unhealthy after 3 minutes. Check `./dc.sh ps db`.
