import os


class Cfg:
    backend_url = os.getenv("SCRAPER_BACKEND_URL", "http://backend:8000")
    # Service token for authenticated backend callbacks (ingest/notify) when the
    # backend has SCOUT_AUTH_REQUIRED on. Minted as an API token with 'write' scope.
    backend_token = os.getenv("SCRAPER_BACKEND_TOKEN", "")

    def auth_headers(self) -> dict:
        return {"Authorization": f"Bearer {self.backend_token}"} if self.backend_token else {}

    ntfy_base_url = os.getenv("SCOUT_NTFY_BASE_URL", "http://ntfy:80")
    ntfy_topic = os.getenv("SCRAPER_NTFY_TOPIC", "scout-captcha")
    # Public noVNC URL the phone/web opens to solve a challenge (over Tailscale).
    novnc_public_url = os.getenv("SCRAPER_NOVNC_URL",
                                 "http://unraid.falcon-neon.ts.net:6080/vnc.html?autoconnect=1&resize=scale")
    # Politeness: delay range (seconds) between page requests.
    min_delay = float(os.getenv("SCRAPER_MIN_DELAY", "5"))
    max_delay = float(os.getenv("SCRAPER_MAX_DELAY", "12"))
    captcha_wait_s = int(os.getenv("SCRAPER_CAPTCHA_WAIT", "300"))


cfg = Cfg()
