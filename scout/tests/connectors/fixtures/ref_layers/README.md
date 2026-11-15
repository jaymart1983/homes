# Reference layer fixtures (work package REF-01)

Each file is a small GeoJSON sample of one layer of `scout/data/ref_layers.yaml`. The file name is the layer key.

- Read from the public layer services on 2026-11-14, one time, for the format and for the test points of
  `docs/rebuild/research/slc.md` section 10.2. The tests send no request. A mock transport serves these files.
- The geometry is simplified (maxAllowableOffset 0.0002 degrees, 6 decimals). Do not use it for a real answer.
- Content:
  - `fema_flood_zones`: the three NFHL zone X polygons at the Salt Lake City, east bench and Lehi test points.
  - `sgid_liquefaction`: the polygons 92 (H), 104 (VL) and 118 (M, Utah County).
  - `ugs_fault_rupture_zones`: polygon 121 (east bench and Holladay).
  - `ugs_faults`: the fault lines within 2,500 m of the east bench test point.
  - `ffsl_wildfire_wui`: polygon 239 (Emigration Canyon).
  - `uta_*`: all TRAX and FrontRunner lines and stations in the import box.
- Attribution: FEMA NFHL. Utah Geological Survey, State of Utah, SGID. Data Sources: UGRC SGID (data modified).
  Utah Division of Forestry, Fire and State Lands. Utah Transit Authority.
