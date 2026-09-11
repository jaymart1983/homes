from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="SCOUT_", extra="ignore")

    # Postgres + PostGIS
    pg_host: str = "postgres"
    pg_port: int = 5432
    pg_user: str = "scout"
    pg_password: str = "scout"
    pg_db: str = "scout"

    # ntfy (self-hosted push). The Android app subscribes over Tailscale.
    ntfy_base_url: str = "http://ntfy:80"
    ntfy_topic_advance: str = "scout-advance"   # leg-relay "next stop" pushes
    ntfy_topic_alerts: str = "scout-alerts"     # new-listing / campground pushes

    # Defaults for route optimization
    default_corridor_m: float = 1500.0
    default_max_stops_handoff: int = 9          # Google Maps single-shot cap
    default_max_stops_relay: int = 50           # leg-relay master itinerary

    # Real-estate ingestion via RapidAPI. One account key; subscribe (free) to one
    # or more Zillow-family APIs and the adapter rotates + fails over across them
    # (sum of free tiers). Comma list; see services/realestate.REGISTRY for names.
    rapidapi_key: str = ""
    realestate_providers: str = "zillow56,realtime_zillow,zillow_working"
    # "custom" provider: wire ANY RapidAPI real-estate search endpoint without code.
    # Add "custom" to realestate_providers and set these from the API's docs.
    realestate_custom_host: str = ""              # e.g. some-zillow-api.p.rapidapi.com
    realestate_custom_path: str = "/search"       # the search-by-location endpoint path
    realestate_custom_location_param: str = "location"  # query param that takes the area
    realestate_custom_status_param: str = "status"
    realestate_custom_status_value: str = "forSale"
    # Scraper service (Patchright + CAPTCHA relay) base URL, on the compose net.
    scraper_base_url: str = "http://scraper:9100"
    # Server-side scrape scheduler (drains scrape_queue autonomously).
    scheduler_enabled: bool = True
    # Who OWNS scheduling cadence: "python" (in-process reconciliation of recurring jobs
    # from the locations table) or "n8n" (n8n cron flows enqueue jobs). The queue DRAIN
    # stays in-process in both modes; flip to "python" anytime as an instant fallback.
    orchestrator: str = "python"
    # Calendar for "today" and per-day buckets (dashboard trends, listing list dates).
    # The server runs in UTC, which made every evening's bucket read as tomorrow.
    local_tz: str = "America/Boise"

    @property
    def pg_dsn(self) -> str:
        return f"postgresql://{self.pg_user}:{self.pg_password}@{self.pg_host}:{self.pg_port}/{self.pg_db}"


settings = Settings()
