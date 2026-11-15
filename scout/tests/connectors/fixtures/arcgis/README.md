# ArcGIS query fixtures (work package AI-3)

Recorded responses of public government ArcGIS layers. They were read one time on 2026-11-15 for the format.
The tests send no request. A fake ArcgisHttp or an httpx mock transport serves these files.

The query point is the test listing at 40.7319291, -111.8931668 (Salt Lake City).

| File | Layer (`scout/data/gis_layers.yaml`) | Query |
|---|---|---|
| `slc_closures.json` | `slc_closures` (A4) | Radius 1 mile, the six allowlisted fields. 1 feature. The MapServer layer returned no geometry, also in a second research query without `maxAllowableOffset`. |
| `udot_p0.json`, `udot_p2.json`, `udot_p4.json` | `udot_projects` (A1) | Radius 1 mile, `maxAllowableOffset=0.0001`, `geometryPrecision=5`, `resultRecordCount=2`, `resultOffset` 0, 2 and 4. Each page has `exceededTransferLimit: true`. |
| `udot_error.json` | `udot_projects` (A1) | `outFields=no_such_field`. HTTP 200 with an `error` object. |
| `slco_point.json` | `slco_parcels` (P1) | Point query, seven allowlisted fields. Parcel 15134280190000, polygon with 7 vertices. |

- No file holds an owner, applicant or contact value. The SLCo response names the field `own_name` as its
  display field only. The test of the strip rule uses a synthetic `slc_parcels` feature in the test file.
- Attribution: Salt Lake City, Utah Department of Transportation, Salt Lake County Assessor.
