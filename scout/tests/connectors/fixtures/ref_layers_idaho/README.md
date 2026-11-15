# Idaho hazard layer fixtures (work package PC-5)

Each file is a small GeoJSON sample of one layer of `scout/data/ref_layers_idaho.yaml`. The file name is the layer key.

- Read from the public layer services on 2026-11-15, one time, for the format and for the Boise test point.
  The tests send no request. A mock transport serves these files.
- The geometry is simplified (maxAllowableOffset 0.0002 degrees, 6 decimals). Do not use it for a real answer.
- Boise test point (longitude -116.1800, latitude 43.6550), point queries on 2026-11-15:
  - City of Boise `WildlandUrbanInterface`: inside polygon 368907 (`AREA_NAME` IR1).
  - Ada County `Wildland_Urban_Fire_Interface`: no polygon.
  - FEMA National Risk Index tract `16001000202`: `WFIR_RISKR` "Relatively High", `RISK_RATNG` "Relatively Moderate",
    `NRI_VER` "December 2025".
  - FEMA NFHL layer 28: no answer (HTTP 504 two times).
- Content:
  - `boise_wildfire_wui`: both polygons of the layer (IR1 and IR2).
  - `ada_wildfire_wui`: the one multipolygon of the layer.
  - `nri_tracts_ada`: the tracts 16001000201, 16001000202 and 16001000302.
  - `usgs_faults_idaho`: the 26 fault lines in the box [-116.6, 43.3, -115.9, 43.9].
  - `fema_flood_zones_ada`: **synthetic**. The NFHL service did not answer. Two boxes with the NFHL fields:
    a zone X box at the Boise test point and a zone AE box at (-116.23, 43.62). They are not FEMA data.
- Attribution: City of Boise. Ada County GIS. FEMA National Risk Index, version 1.20 (not endorsed by FEMA).
  U.S. Geological Survey Quaternary Fault and Fold Database.
