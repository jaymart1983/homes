# Runbook: event sources (work package EVT-01)

The worker reads events from two sources once each day:

- Ticketmaster Discovery API: concerts, sports and theatre for Salt Lake County with Lehi, and Ada County.
- NowPlayingUtah iCal feed: Utah community, arts and festival events. **Off** until the Utah Cultural Alliance answers.

Two more daily jobs support them:

- `events.geocode`: the Census geocoder gives a point for each new venue address, one time only (cache).
  It also decides again each `add_event` item of the review list that has an address and no point.
- `events.purge`: it deletes Ticketmaster content 30 days after the event end. It sends no request.
  It is **on** after install, also when the global pause is on.

Only events with a venue point inside a collection polygon (Salt Lake County and Lehi, Ada County until 2026-11-20) get a row.

| Provider | Host | Limit | After install |
|---|---|---|---|
| `ticketmaster` | `app.ticketmaster.com` | 120 requests each day (code limit) | Off |
| `nowplayingutah` | `nowplayingutah.com` | 2 requests each day | Off, with the reason "Off until the Utah Cultural Alliance gives permission" |
| `census-geocoder` | `geocoding.geo.census.gov` | 300 requests each day | Off |

A setting can make a limit lower. No setting can make a limit higher than the code limit.

## 1. Ticketmaster key (owner action 0.11)

1. Register at `https://developer.ticketmaster.com/` with your own account. Create an app. Copy the Consumer Key.
2. On the Unraid server, write the key to the secret file. Do not put the key in an env file.

   ```sh
   SECD=/mnt/user/appdata/scout/secrets
   install -m 400 /dev/null "$SECD/ticketmaster_key"
   # Paste the key with an editor, on one line, with no other text.
   nano "$SECD/ticketmaster_key"
   ```

3. Add the secret to the worker in `/mnt/user/appdata/scout/compose.yml` (or the compose file of your deploy):

   ```yaml
   services:
     worker:
       secrets:
         - realtyapi_key
         - anthropic_key
         - ticketmaster_key
   secrets:
     ticketmaster_key:
       file: ${SCOUT_SECRETS_DIR:-/mnt/user/appdata/scout/secrets}/ticketmaster_key
   ```

4. Restart the worker with the deploy script (`deploy.md`). The worker reads the key at the start of each run.
   It reads `/run/secrets/ticketmaster_key`. The variable `SCOUT_TICKETMASTER_KEY_FILE` can name another file.

## 2. Enable Ticketmaster and the geocoder

1. Deploy the release with the migration `0410_evt_01_events.sql`. Make sure that the area seed is loaded.
2. Open the Jobs page as the admin.
3. Enable the provider `census-geocoder`. Enable the schedule `events.geocode`.
4. Enable the provider `ticketmaster`. Do not raise the daily budget (120). Enable the schedule `events.ticketmaster`.
5. Start one run of `events.ticketmaster` by hand. Then start one run of `events.geocode`.

## 3. Check the first Ticketmaster run

1. On the Jobs page, the last run of the source `ticketmaster` must have the outcome `ok`.
   It must show 12 requests or a few more (2 areas, 6 month windows, more pages for a busy month).
2. In the explorer, count the events for each venue (the before-build check of `research/events.md`):

   ```sql
   SELECT p.name, count(*) FROM core.event e JOIN core.place p ON p.id = e.venue_place_id
    WHERE e.source_id = (SELECT id FROM core.source WHERE slug = 'ticketmaster')
    GROUP BY 1 ORDER BY 2 DESC;
   ```

   Expect venues such as Delta Center, Maverik Center, The Depot, Eccles Theater and Idaho Central Arena.
3. Check that no event is outside the collection areas:

   ```sql
   SELECT count(*) FROM core.event e
    WHERE NOT EXISTS (SELECT 1 FROM core.area a WHERE a.collect AND NOT a.is_rule_area
                       AND ST_Covers(a.geom, e.geom));
   ```

   The result must be 0.
4. Record the counts in `docs/rebuild/` (test record of phase 3).

## 4. NowPlayingUtah (only after the permission)

Do these steps only after the Utah Cultural Alliance gives permission in writing and names a client name.

1. Save the answer (email) with the project records.
2. In the explorer, as the admin, add the setting. Use the client name that the Alliance gave.
   Never use a browser name (for example "Mozilla" or "Safari"). The worker refuses such a name.

   ```sql
   INSERT INTO ops.setting (key, value, updated_by)
   VALUES ('events.nowplayingutah',
           '{"permission": "Utah Cultural Alliance email of <date>", "client_name": "<name from the Alliance>"}',
           'user:1');
   ```

3. Enable the provider `nowplayingutah` and the schedule `events.nowplayingutah`.
4. The first run stores only the events at addresses that the cache knows. The next `events.geocode` run
   geocodes the new addresses. The next feed run stores those events.
5. Check that a show in the two sources has one row:

   ```sql
   SELECT e.id, e.title, array_agg(DISTINCT s.slug) FROM core.event e
     JOIN raw.record r ON r.entity_type = 'event' AND r.entity_id = e.id
     JOIN core.source s ON s.id = r.source_id
    GROUP BY 1, 2 HAVING count(DISTINCT s.slug) > 1 LIMIT 20;
   ```

## When a run fails

- Outcome `blocked` after HTTP 403 or 429: the stop rule paused the provider for 24 hours. After 3 blocks in
  sequence the worker disables the provider and sends an alert. For NowPlayingUtah, a 403 can mean that the feed
  refuses the client name. Do not change the client name to a browser name. Write to the Alliance.
- Outcome `budget`: the provider reached its daily limit. The next daily run continues. Do not raise the limit.
- Outcome `error` with "Cannot read the Ticketmaster key file": do step 1 again.
- Outcome `error` with "HTTP 401": Ticketmaster refused the key. Check the key in the developer portal.
- Outcome `error` with "setting events.nowplayingutah": the permission note or the client name is missing.
- `events.geocode`, outcome `error` with "failed for 5 addresses in sequence": the Census server did not answer.
  The job sent no more requests in that run. The next daily run tries the addresses again. No action is necessary
  unless the error stays for some days.
- `events.geocode`, log line "The geocoder failed for one address": one address got an error. The job continued
  with the other addresses. The next run sends this address again.
- `events.geocode`, log line "The geocoder refused one address (HTTP 400)": the address text is not valid for the
  geocoder. The job sends this address again only after 30 days. The event of this address gets no row.
  To add the event, use the review list or add it by hand.

## Terms and retention

- Ticketmaster permits storage only for reasonable periods. The source row `ticketmaster` has
  `storage_rule = 'expire'` and `retention_days = 30`. The job `events.purge` deletes each Ticketmaster event
  30 days after its end.
- For an event that NowPlayingUtah also gives, the purge keeps the row. It removes the Ticketmaster content:
  the description, the event URL, the image and the ticket links. A value that NowPlayingUtah gave stays.
- Do not disable the schedule `events.purge` while Ticketmaster data exists.
- The purge always deletes the Ticketmaster raw records.
- The source rows show the attribution: "Event data from Ticketmaster" and "Event data from NowPlayingUtah.com".

## Events with your marks (rule that needs your decision)

The purge does not delete a Ticketmaster event that has data from one of you. Such data is:

- a mark that is not deleted (favorite, visited, want to go, not for us or tags),
- a link from a Scouting plan note,
- a field that a person changed (a locked field).

For such an event the purge keeps the row, so that the mark still shows an event. It does these steps:

1. It removes the description, the event URL, the image and the ticket links of Ticketmaster.
2. It keeps the title, the date, the venue, the point, the category and the status. A mark needs these facts.
3. It sets the source of the row to `user`. A field that a person changed stays as it is.

The build agent made this rule after a code review (2026-11-15). It is not an owner decision yet.
The kept title, date and venue came from Ticketmaster. Decide one of these options and record the decision in
`docs/rebuild/OWNER-DECISIONS.md`:

- Option A (the build default): keep the row with the facts, as above.
- Option B: delete the event also when it has marks. The marks then point to no event and no page shows them.

To list the kept events:

```sql
SELECT e.id, e.title, e.starts_at FROM core.event e
 WHERE e.source_id = (SELECT id FROM core.source WHERE slug = 'user')
   AND e.updated_by = 'job:events.purge';
```
