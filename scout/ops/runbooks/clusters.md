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

### Review measure (2026-11-15): emulation and the home count test

- Data: synthetic, a second set. 7,800 places, 547,084 residential parcel points, 1,166 clusters for "Your rule".
- Each value is the median of 5 runs of the full function on a computer with no other work.

| Call | x86-64 image under emulation | arm64 image without emulation |
|---|---|---|
| "Your rule" | 1.35 s | 0.14 s |
| "Suggested" | 1.11 s | 0.12 s |
| "Your rule" with a residential distance of 400 m | 1.95 s | 0.24 s |
| Cluster distance 400 m and residential distance 400 m | 1.79 s | 0.22 s |
| "Your rule" with a residential distance of 1,000 m (the maximum) | 5.15 s | 0.78 s |

- The emulation makes the function about 8 times slower. Each call is under 1 s without emulation.
- The server has an x86-64 processor and uses no emulation. Its speed is not known. Command 2 gives the proof.
- The review proposed `ST_DWithin` against the hull in place of `ST_Intersects` against the buffer polygon.
  The measure gave a gain of 2 to 8 percent only. The buffer polygons have 39 vertices on average.
  The home count time comes from the count of parcel points that it reads, not from the polygon test.
  `ST_DWithin` also counts a home that the buffer polygon does not contain (up to 0.5 percent more homes).
  Thus the function keeps the test of the design.
- With the emulation, the home count is about 55 percent of the time and the two buffers are about 35 percent.

## Limits that you must know

- Distances are straight lines in the projection EPSG 5070. A length differs from the ground length by 1 percent or less.
- With the area distances (240, 150 and 120 m), a cluster that crosses the edge of a rule area shows as two clusters.
- A place with the review state `unreviewed` is not in a cluster until a person accepts it.
- The value of 3 homes for each acre of "Suggested" is not calibrated. Test T-C1 sets it.
- The view `core.listing_cluster` shows the stored clusters within 800 m of each listing.

## When a run fails

- Outcome `error`: read the error text on the Jobs page. The old clusters stay. The next run tries again.
- A rule with a value that is not valid is skipped. The worker log shows the rule id.

## Cluster controls, listing card and listing filter (AI-11b)

Do these checks on the production address `https://app.scoutguide.net` after the deploy and after the first places load.

1. Open the map. Tap the chip "Clusters". Set "Show" to on.
   - Result: the preset buttons show "Your rule" first, then "Suggested", then each saved rule.
   - Result: green polygons show on the map. The chip shows the cluster count.
2. Move the "Distance" slider and stop.
   - Result: the polygons change one time, a short moment after the stop.
3. Tap a polygon.
   - Result: the card shows the count for each category, "Homes", "Homes per acre", "Length" and the place list.
     Each place shows its status. Hold the pointer on a status to read the reason.
4. Change a value. Type a name in "Save as rule". Tap "Save".
   - Result: the rule shows as a button after the presets.
   - The stored clusters of the rule are ready in one hour or less (job `clusters.recompute`).
     To write them at once, run command 1 of this runbook.
5. Open a listing near a cluster.
   - Result: the panel shows "Inside cluster <rule>" or "<distance> m from cluster <rule>" for each saved rule
     with a cluster within 800 m.
6. Open "Filters". Set "Near a Live-near cluster" to "Within 400 m".
   - Result: the listing count goes down. Set "Not near an Avoid cluster" to hide listings near a cluster of an "Avoid" rule.
7. In Claude or Gemini, ask "@Scout which restaurant clusters are near <address>?".
   - Result: the AI calls `get_clusters` and gives the map link of each cluster.
   - The AI cannot save or change a rule. `/mcp` has no `save_cluster_rule` tool.
   - With `preset`, the AI gets the values that a person stored for the preset in the app.
8. Ask "@Scout which homes are within 400 m of a Live-near cluster and not in an Avoid cluster?".
   - Result: the AI calls `search_listings` with `near_live_cluster_m` and `not_near_avoid_cluster_m`.
   - These two filters use the stored clusters of the saved rules, as the "Filters" sheet does.

Notes:

- A preset rule ("Your rule", "Suggested") keeps its name, and nobody can delete it. A person can change its values.
  Test T-C1 sets the homes-per-acre value of "Suggested" in this way: select "Suggested", change the value,
  type the name `Suggested` and tap "Save".
- Scout keeps 20 cluster rules at most.
- The listing card and the listing filter use the stored clusters. The map polygons use a live query.
