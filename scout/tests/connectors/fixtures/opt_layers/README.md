# Fixtures of the optional layers (work package OPT-LAYERS)

| File | Content |
|---|---|
| `boise_crime_ids.json`, `boise_crime_chunk.json` | Form of the City of Boise layer "BPD Crimes" (read on 2026-11-15). Three public points with the stored fields only. |
| `airnow_utah.json`, `airnow_ada.json` | Synthetic rows in the form of the AirNow API route `/aq/data/` (verbose). No request gave these rows. |
| `nws_forecast_slc.json` | Forecast of the grid cell SLC 100,175 from `api.weather.gov` (read on 2026-11-15), first 8 periods. Public domain. |
| `dabs_export.csv` | Synthetic rows in a possible form of the Utah DABS export. The names and the phone numbers are not real. |

No file holds a key. No test sends a request.
