"""Idaho State Parks / ReserveAmerica campgrounds — CAPTCHA-gated.

Only invoked AFTER a human approves the job (scheduler approval gate), so it never
runs unattended. On a challenge it pauses via the relay (notifies the phone, polls
until solved). Best-effort: a guard keeps unrecognized locations from launching the
browser at all. The live page-parsing step is flagged for verification WITH the user
(can't iterate against a live CAPTCHA solo)."""
from __future__ import annotations

PROVIDER = "idaho"
_SITE = "https://www.idahostateparks.reserveamerica.com/"


async def is_blocked(page) -> bool:
    try:
        t = (await page.content()).lower()
    except Exception:  # noqa: BLE001
        return False
    return any(s in t for s in ("captcha", "are you a human", "/cdn-cgi/challenge",
                                "recaptcha", "verify you are"))


async def scrape(page, location: str, relay=None) -> dict:
    loc = (location or "").lower()
    if "idaho" not in loc and not loc.strip().endswith(", id"):
        # safety guard: don't launch the browser / captcha flow for unrelated areas
        return {"provider": PROVIDER, "campgrounds": [],
                "note": f"no CAPTCHA provider configured for {location!r}"}
    try:
        await page.goto(_SITE, wait_until="domcontentloaded", timeout=45000)
        if relay is not None and await is_blocked(page):
            ok = await relay.wait_until_solved("Idaho State Parks", lambda: is_blocked(page))
            if not ok:
                return {"provider": PROVIDER, "campgrounds": [], "note": "CAPTCHA not solved in time"}
        # TODO (verify live with the user): parse the facility/campground list + coords
        # from the solved reservation search and return [{id,name,lat,lng,meta}, ...].
        return {"provider": PROVIDER, "campgrounds": [],
                "note": "reached Idaho reservations site; list parsing pending live verification"}
    except Exception as exc:  # noqa: BLE001
        return {"provider": PROVIDER, "campgrounds": [], "error": str(exc)[:200]}
