"""Scout browser E2E + screenshot capture — run inside the scraper container:
    docker exec scout-scraper-1 python /tmp/e2e.py
Loads the UI (internal URL, no TLS/DNS), visits every tab, records console errors /
failed requests, and saves full-page screenshots to /tmp/scoutshots for design review.
Env: E2E_URL, E2E_W, E2E_H, E2E_THEME(light|dark), E2E_TABS(csv), E2E_OUT, E2E_INTERACT(1).
"""
import json, os
try:
    from patchright.sync_api import sync_playwright
except Exception:
    from playwright.sync_api import sync_playwright

URL = os.environ.get("E2E_URL", "http://scout-backend-1:8000/ui/")
W = int(os.environ.get("E2E_W", "1280")); H = int(os.environ.get("E2E_H", "900"))
THEME = os.environ.get("E2E_THEME", "")
TABS = (os.environ.get("E2E_TABS") or "dashboard,map,listings,camp,events,queue,settings").split(",")
OUT = os.environ.get("E2E_OUT", "/tmp/scoutshots")
INTERACT = os.environ.get("E2E_INTERACT") == "1"
os.makedirs(OUT, exist_ok=True)
errors, notes = [], []

with sync_playwright() as p:
    b = p.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
    ctx = b.new_context(viewport={"width": W, "height": H})
    if THEME:
        ctx.add_init_script(f"try{{localStorage.setItem('scout.theme','{THEME}')}}catch(e){{}}")
    pg = ctx.new_page()
    pg.on("console", lambda m: errors.append(f"console.error: {m.text}") if m.type == "error" else None)
    pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    pg.on("requestfailed", lambda r: errors.append(f"reqfail: {r.url}"))
    try:
        pg.goto(URL, wait_until="domcontentloaded", timeout=45000)
        pg.wait_for_timeout(2500)
    except Exception as e:
        errors.append(f"goto: {e}")
    tag = f"{W}_{THEME or 'dark'}"
    try: pg.screenshot(path=f"{OUT}/boot_{tag}.png", full_page=True)
    except Exception as e: errors.append(f"shot boot: {e}")
    for t in TABS:
        try:
            pg.click(f'#tabs button[data-tab="{t}"]', timeout=6000)
            pg.wait_for_timeout(1800)
            pg.screenshot(path=f"{OUT}/{t}_{tag}.png", full_page=True)
        except Exception as e:
            errors.append(f"tab {t}: {e}")
    if INTERACT:
        # a few real interactions; assert outcomes
        try:
            pg.click('#tabs button[data-tab="listings"]'); pg.wait_for_timeout(1500)
            n0 = pg.eval_on_selector_all("#l-list .zcard", "els => els.length")
            notes.append(f"listings cards: {n0}")
            cards = pg.query_selector_all("#l-list .zcard")
            if cards:
                cards[0].query_selector(".tile-title").click(); pg.wait_for_timeout(1500)
                vis = pg.is_visible("#modal")
                notes.append(f"listing modal opened: {vis}")
                pg.screenshot(path=f"{OUT}/_modal_{tag}.png", full_page=True)
                pg.screenshot(path=f"{OUT}/_modalvp_{tag}.png")  # viewport-only (readable)
                pg.click("#modal-close")
        except Exception as e:
            errors.append(f"interact listings: {e}")
    ctx.close(); b.close()

print(json.dumps({"url": URL, "viewport": [W, H], "theme": THEME or "dark",
                  "errors": errors, "notes": notes}, indent=1))
