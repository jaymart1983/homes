"""Zillow as a second listing source (work package Z-01, OWNER-DECISIONS.md, Listings).

Redfin stays the main source. This package adds:
- client.py: the RealtyAPI Zillow search client (zillow.realtyapi.io/search/byaddress) through scout.egress.
- slices.py: the price split of the daily sweep (1,000 rows or fewer for each search).
- rows.py: the parse of a Zillow row, the subtype and the status rule.
- address.py and match.py: the match of a Zillow row to a listing (address and ZIP, then a point < 40 m).
- sink.py: the listing writes: zpid as an external id, Zillow-only listings, the price of each source.
- reconcile.py: the miss rule of the Zillow-only listings.
- connector.py: the sweep connector and the import of the first-pull files (0 requests).

The worker imports this package (scout.jobs.runtime.CONNECTOR_MODULES). The import registers both
connectors, the schedule kind listings.zillow_sweep and the listing sink router (sink.py). The router also
keeps the newer price when a Redfin row (L6) comes for a listing with a Zillow price.
"""

import importlib

from scout.connectors.zillow.connector import (
    IMPORT_KEY,
    SCHEDULE_KIND,
    SWEEP_KEY,
    ZillowFileImport,
    ZillowSweep,
    run_file_import,
)
from scout.connectors.zillow.sink import install_listing_sink
from scout.jobs.kinds import register_schedule_kind

register_schedule_kind(SCHEDULE_KIND, SWEEP_KEY)

# The listing sink of L6 (phase 1) must be in the registry before the router wraps it.
# Before the phase 1 merge, the module does not exist. Then the router has no default sink.
try:
    importlib.import_module("scout.ingest.merge")
except ModuleNotFoundError as exc:
    if exc.name != "scout.ingest.merge":
        raise
install_listing_sink(SWEEP_KEY, IMPORT_KEY)

__all__ = ["IMPORT_KEY", "SCHEDULE_KIND", "SWEEP_KEY", "ZillowFileImport", "ZillowSweep", "run_file_import"]
