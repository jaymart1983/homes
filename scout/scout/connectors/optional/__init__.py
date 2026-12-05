"""Optional data parts (work package OPT-LAYERS, PLAN.md section 13.9 and question Q9).

| Module           | Part                       | Provider switch   |
|------------------|----------------------------|-------------------|
| crime            | Crime layer (Boise)        | opt-crime-boise   |
| airnow           | Air quality layer          | airnow            |
| weather          | Weather layer              | nws-weather       |
| google_place_ids | Google place IDs of places | google-place-ids  |
| utah_dabs        | Utah DABS licence import   | utah-dabs         |

Each provider is off after install (migration 1080_opt_layers_providers.sql). Each schedule is off too.
Only scout.egress opens a connection. Each connector sends its requests through ctx.http.
The runbook is scout/ops/runbooks/optional-layers.md.
"""

from scout.connectors.optional import airnow, crime, google_place_ids, utah_dabs, weather

__all__ = ["airnow", "crime", "google_place_ids", "utah_dabs", "weather"]
