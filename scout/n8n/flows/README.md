# n8n flows

**Superseded for scheduling by the built-in server-side scheduler.** Scout now has
its own autonomous scrape scheduler in the backend (`app/scheduler.py`, table
`scrape_queue`) that handles cron-with-jitter, retries/backoff, recurring refresh,
and a priority photo queue — no Claude and no n8n required. It runs in the backend
container and survives restarts. See the dashboard "Scrape progress" panel and
`GET /scrape/queue`.

n8n is still in the stack (port 5678, shares the `postgres` DB) if you prefer to
drive things from n8n instead, or for "right-of-the-database" work (Slack/email
fan-out, AI summarization, etc.). To wire it, point HTTP Request nodes at the
backend over the compose network:

- **Campground poll** → `POST http://backend:8000/campgrounds/poll`
- **Real-estate area pull** → `POST http://backend:8000/scrape/enqueue`
  body `{"kind":"realestate","location":"Boise, ID"}`
- **Events refresh** → `POST http://backend:8000/events/refresh?location=Boise, ID`
- **New-listing / availability alerts** are already pushed to ntfy by the backend.

Import flows via the n8n UI at `:5678`. Keep heavy browser logic in the Python
scraper service, not in n8n nodes.
