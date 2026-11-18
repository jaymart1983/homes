# Runbook: place location check

This runbook is for the lead. An agent does not run these steps.
Run each command on the Unraid server in the Scout folder, like `scout/ops/runbooks/worker.md`.

Some single-source Overture places have a wrong point (example: place 12255 "Starbucks", no Starbucks within
2 km). The check sorts each visible place into a class (`core.place.location_class`) and repairs what it can.
Code: `scout/scout/core/location_check.py`. Migration: `scout/db/migrations/1350_place_location_check.sql`.

## Classes

| Class | Meaning | Effect |
|---|---|---|
| verified | A second source agrees: an OSM element 75 m or nearer (or an OSM row), 2 or more Overture datasets, another record 75 m or nearer with a similar name from another source or dataset, the address point 75 m or nearer, or a Google match of the place card. | None. |
| moved | No second source. The address point of the street address is 150 m to 3 km away. | The point moves to the address point. `field_source.geom` = source `location-check`. The old point is in `core.place_location_fix` and `ops.audit_log`. |
| suspect | No second source, and a signal: Google finds the name only beyond 200 m (`google-name-far`), the address points are elsewhere, the ZIP code is not the ZIP area of the point, or one Microsoft or Foursquare record with confidence below 0.9 and no address point for its address (`address-not-found-single-source`). | The map hides it by default ("Show unverified places" in a place layer popover shows it). AiR, AiF and MCP list it with a caveat. No `hidden_at`. |
| unknown | None of the above. An address that does not parse gives `address-unparseable` here. | Hidden by default only when `places.show_unverified` is false (except reason `address-near`). |
| reported | A person used "Wrong location" (or "Hide" on the note). | Hidden for both persons, person vote `closed`. "Undo" on the card reverses it. |

The check never changes a row with `geom` in `locked_fields` or with a person vote (`status_user`).
A second run with the same data changes nothing.
The county parcels hold no situs address. The address points come from UGRC (Utah) and Ada County through
the providers `arcgis-services1` and `arcgis-services2` (`lookup` command only).

## Steps on prod

1. Deploy, then apply migration 1350 (dbmate, as for each migration).
2. Dry run. It writes nothing. It prints the counts by class and dataset, the reasons, the legacy and the
   AllThePlaces rows, and 10 samples of each class:
   ```
   ./dc.sh exec worker python -m scout.core.location_check audit
   ```
3. Optional: address point lookups. They need the providers `arcgis-services1` and `arcgis-services2` on.
   Each lookup is one request (gap 2 s). Count first, then send:
   ```
   ./dc.sh exec worker python -m scout.core.location_check lookup --limit 300 --dry-run
   ./dc.sh exec worker python -m scout.core.location_check lookup --limit 300
   ```
   Repeat on later days for more places. A lookup of the same address waits 180 days.
   Run step 2 again to see the classes `moved` and `address-*`.
4. Write the classes and the moves:
   ```
   ./dc.sh exec worker python -m scout.core.location_check audit --apply
   ```
5. Check place 12255: `SELECT location_class, location_reason FROM core.place WHERE id = 12255;`
   Its class is `suspect` after an address lookup that points elsewhere, or after the next card open
   (Google signal `google-name-far`). Else it is `unknown`.
   An older card search (before 1350) stored no name signal and blocks a new search for 30 days. To search
   again now: `DELETE FROM jobs.place_photo_match WHERE place_id = 12255;`, then open the card once.

After each Overture release, the Overture sink runs the check for the region by itself (no request).

## Lookup job (`scout:place_lookups.run`)

The worker runs the address point lookups by itself (`scout/scout/jobs/place_lookups.py`):

- The tick queues one run each 60 minutes, and at once after an Overture load (new or changed addresses).
- A run sends `places.lookup_run_cap` (300) lookups at most, never more than `places.lookup_daily_cap`
  (1,500) in 24 hours, one each 2 s for each provider. Then it writes the class of each looked-up place.
- Order: places with no lookup (oldest place first), then changed addresses, then lookups older than 180 days.
- It needs the global pause off and `arcgis-services1` (Utah) or `arcgis-services2` (Ada) on. A refusal
  stops that provider for the run only. The next run goes on where the last one stopped.
- When no place needs a lookup, it posts the ops alert "Place lookups complete" one time.

Settings (`ops.setting`): `places.lookup_run_cap`, `places.lookup_daily_cap`, `places.lookup_interval_min`,
and `places.show_unverified` (true now: the map hides only `suspect`). After the alert, set it to false with the
owner. The map then shows only `verified`, `moved` and `unknown` with reason `address-near` by default:

```
./dc.sh exec -T db psql -X -U scout -d scoutguide -c "UPDATE ops.setting SET value = 'false'::jsonb, updated_at = now(), updated_by = 'lead' WHERE key = 'places.show_unverified';"
```

Progress:

```sql
SELECT r.id, r.started_at, r.finished_at, r.outcome, r.records_seen AS sent, r.rows_updated AS classes, r.error
  FROM jobs.run r JOIN core.source s ON s.id = r.source_id
 WHERE s.slug = 'location-check' ORDER BY r.id DESC LIMIT 10;
SELECT count(ac.place_id) AS looked_up, count(*) AS with_address,
       count(*) FILTER (WHERE ac.outcome = 'match') AS matches
  FROM core.place p LEFT JOIN core.place_address_check ac ON ac.place_id = p.id
 WHERE p.hidden_at IS NULL AND p.duplicate_of IS NULL AND p.address_line IS NOT NULL;
SELECT location_class, location_reason, count(*) FROM core.place
 WHERE hidden_at IS NULL AND duplicate_of IS NULL GROUP BY 1, 2 ORDER BY 1, 2;
```

## Undo

```
./dc.sh exec worker python -m scout.core.location_check revert            # dry run
./dc.sh exec worker python -m scout.core.location_check revert --apply    # put the points back, clear the classes
```

The revert does not change a person report. The card "Undo" reverses a report.
