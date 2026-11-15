# Runbook: amenity clusters (work package AI-11a)

The database function `core.amenity_clusters()` finds groups of open restaurants, coffee shops, wine bars and breweries.
The job `clusters.recompute` stores the clusters of each saved rule in `core.amenity_cluster`.
The job sends no request. It reads only the Scout database.

| Item | Value |
|---|---|
| Migration | `0500_ai_11a_clusters.sql` |
| Connector | `cluster-recompute` |
| Schedule | `clusters.recompute`, each hour, on after install |
| Provider | None. The job runs also when the global pause is on. |
| Seeded rules | "Your rule" and "Suggested" (`created_by = 'migration:ai-11a'`) |

## What the job does

1. Each hour the job reads each row of `core.cluster_rule`.
2. For each rule it calculates a hash of the inputs: the rule values, the places of the rule categories,
   the rule areas and the parcel point totals.
3. If the hash is the same as the value in `core.cluster_rule_state`, the job writes nothing for that rule.
4. If the hash changed, the job replaces the stored clusters of the rule in one transaction.

Thus the stored clusters change in the hour after each of these events:

- A places load (Overture or OSM).
- A "Mark closed" or "Mark open" vote of a person.
- A parcel point import.
- A rule edit.

## Before the first use

1. Deploy the release that has the migration `0500_ai_11a_clusters.sql` (see `deploy.md`).
2. Load the places first (`overture-places.md`, `osm-places.md`). With no place, each rule has 0 clusters.
3. Load the parcel points (`parcel-points.md`). With no parcel point, a rule with a residential test has 0 clusters.

## Check the job

1. Open the Jobs page of the app as the admin. The schedule `clusters.recompute` shows the last run.
2. Run this query in the explorer:

   ```sql
   SELECT r.id, r.name, s.computed_at, s.n_clusters, s.n_places, s.duration_ms
     FROM core.cluster_rule r LEFT JOIN core.cluster_rule_state s ON s.rule_id = r.id
    ORDER BY r.id;
   ```

   Each rule has a time in `computed_at` after the first run.

## Commands in the worker container

Run each command on the Unraid server. No command sends a request.

1. Write each rule again now:

   ```sh
   docker exec scoutv2-worker-1 python -m scout.jobs.cluster_recompute recompute --force
   ```

2. Measure the run time of the full function (acceptance check of AI-11a, target: a median under 1 s):

   ```sh
   docker exec scoutv2-worker-1 python -m scout.jobs.cluster_recompute measure
   ```

   The command runs the function 5 times for each preset and prints the median.
   Send the output to the build agent. The agent records it in `docs/rebuild/research/area-intel-tests.md`.

3. Print the density table for test T-C1 (do this before T-C1, after the places and the parcel points are loaded):

   ```sh
   docker exec scoutv2-worker-1 python -m scout.jobs.cluster_recompute density-report > cluster-density.md
   ```

   The table shows each cluster near the six T-C1 areas for "Your rule" and "Suggested", with the homes for each acre.
   Add the content of `cluster-density.md` to `docs/rebuild/research/area-intel-tests.md`.
   Use the "Homes per acre" column to select the value of "Suggested" in T-C1.

## Run time measured at build (2026-11-15)

- Data: synthetic. 7,800 places in the four rule areas and 547,084 residential parcel points. No real load exists yet.
- Computer: the CI image `postgis/postgis:16-3.6` (x86-64) under emulation on an Apple computer. A server without emulation is faster (estimate).
- "Your rule": median 0.80 s of 5 runs (last measure), 466 clusters. The largest cluster had 417 places.
  An earlier measure on the same computer with other work in progress gave a median of 1.5 s.
- "Suggested": median 0.32 s of 5 runs (last measure), 121 clusters. The earlier measure gave 0.60 s.
- The target of the design is under 1 s. Synthetic data do not prove it for real data. Do command 2 on the server.
- If the median on the server is more than 1 s, tell the build agent. The largest part of the time is the home count of each cluster.

## Limits that you must know

- Distances are straight lines in the projection EPSG 5070. A length differs from the ground length by 1 percent or less.
- With the area distances (240, 150 and 120 m), a cluster that crosses the edge of a rule area shows as two clusters.
- A place with the review state `unreviewed` is not in a cluster until a person accepts it.
- The value of 3 homes for each acre of "Suggested" is not calibrated. Test T-C1 sets it.
- The view `core.listing_cluster` shows the stored clusters within 800 m of each listing.

## When a run fails

- Outcome `error`: read the error text on the Jobs page. The old clusters stay. The next run tries again.
- A rule with a value that is not valid is skipped. The worker log shows the rule id.
