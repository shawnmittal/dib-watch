"""Drive the dashboard in headless Chromium and save screenshots. Usage: clickthrough.py <outdir> [main all county replay news search ask admin]
Set DIB_URL to test a server other than http://127.0.0.1:8600, and DIB_USER and DIB_PASSWORD to an account to sign in with
(an analyst for the replay steps, an admin for the admin step)."""
import os, sys, json
from playwright.sync_api import sync_playwright
out = sys.argv[1]; steps = sys.argv[2:] or ["main"]
B = os.environ.get("DIB_URL", "http://127.0.0.1:8600")
def until(pg, js, timeout=30000):
    """Wait for a JavaScript condition. The page's content policy forbids eval, which Playwright's own wait_for_function relies on, so poll instead."""
    for _ in range(timeout // 250):
        if pg.evaluate(js): return
        pg.wait_for_timeout(250)
    raise TimeoutError(js)
with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={"width": 1600, "height": 950})
    logs = []
    pg.on("console", lambda m: logs.append(f"{m.type}: {m.text[:200]}") if m.type in ("error", "warning") else None)
    pg.on("pageerror", lambda e: logs.append(f"pageerror: {str(e)[:300]}"))
    pg.goto(B + "/", wait_until="load"); pg.wait_for_url(B + "/login"); pg.wait_for_timeout(400); pg.screenshot(path=f"{out}/0-login.png")   # no session yet, so the dashboard sends the browser here
    pg.fill("#username", os.environ["DIB_USER"]); pg.fill("#password", os.environ["DIB_PASSWORD"]); pg.click("#signin button"); pg.wait_for_url(B + "/")
    pg.wait_for_timeout(6000)
    if "main" in steps: pg.screenshot(path=f"{out}/1-main.png")
    if "all" in steps:   # the All DIB view: every Defense contract, with its own count of warnings
        pg.click("#sectors button[data-id=all]"); pg.wait_for_timeout(2500); pg.screenshot(path=f"{out}/a1-all.png")
        pg.click("#rank li:first-child"); pg.wait_for_timeout(3500); pg.screenshot(path=f"{out}/a2-all-county.png")
        pg.evaluate("document.querySelector('#drawer').scrollTo(0, 900)"); pg.wait_for_timeout(300); pg.screenshot(path=f"{out}/a3-all-county-lower.png")
        pg.click("#drawer a[data-v=aero]"); pg.wait_for_timeout(3500); pg.screenshot(path=f"{out}/a4-sector-from-county.png")
        pg.click("#drawer .close")
    if "county" in steps:
        pg.click("#rank li:first-child"); pg.wait_for_timeout(3500); pg.screenshot(path=f"{out}/2-county.png")
        pg.evaluate("document.querySelector('#drawer').scrollTo(0, 700)"); pg.wait_for_timeout(300); pg.screenshot(path=f"{out}/2b-county-lower.png")
        pg.click("#drawer .close")
    if "replay" in steps:
        pg.click(".mapctl button:nth-child(3)"); pg.click("#sectors button[data-id=ships]"); pg.wait_for_timeout(1200)
        pg.select_option("#replaySel", "zeta-2020"); pg.click("#replayBtn"); pg.wait_for_timeout(3500); pg.screenshot(path=f"{out}/3-replay.png")
        pg.click("#alerts .is-replay a[data-f]"); pg.wait_for_timeout(4000); pg.screenshot(path=f"{out}/4-replay-county.png")
        pg.click("#drawer .close"); pg.click("#replayClear"); pg.wait_for_timeout(1000)
    if "news" in steps:   # news replay: the local model sorts the headlines, so wait for the card
        pg.click(".mapctl button:nth-child(3)"); pg.click("#sectors button[data-id=munitions]"); pg.wait_for_timeout(1200)
        pg.select_option("#replaySel", "blast-2025"); pg.click("#replayBtn"); pg.wait_for_selector("#news .alert.news.is-replay", timeout=120000); pg.wait_for_timeout(1500); pg.screenshot(path=f"{out}/3n-news-replay.png")
        pg.click("#news .alert.news.is-replay a[data-f]"); pg.wait_for_timeout(4000); pg.screenshot(path=f"{out}/4n-news-county.png")
        pg.click("#drawer .close"); pg.click("#replayClear"); pg.wait_for_timeout(1000)
    if "search" in steps:
        pg.fill("#search", "huntington"); pg.wait_for_timeout(900); pg.screenshot(path=f"{out}/5-search.png")
    if "admin" in steps:
        pg.goto(B + "/admin", wait_until="load"); pg.wait_for_selector("#users tr[data-id]"); pg.wait_for_timeout(500); pg.screenshot(path=f"{out}/11-admin.png", full_page=True)
        pg.goto(B + "/", wait_until="load"); pg.wait_for_timeout(4000)
    ask = None
    if "ask" in steps:   # question bar: hints, a streamed answer, a county link, then a follow-up
        pg.click("#askInput"); pg.wait_for_timeout(400); pg.screenshot(path=f"{out}/6-ask-hints.png")
        pg.click("#askHints button:nth-of-type(2)")
        until(pg, "document.querySelector('.ex:last-child .foot').textContent.length > 0", timeout=90000); pg.wait_for_timeout(300)
        pg.screenshot(path=f"{out}/7-ask-answer.png")
        links = pg.locator(".ex:last-child a.co").count()
        if links: pg.click(".ex:last-child a.co >> nth=0"); pg.wait_for_timeout(3500); pg.screenshot(path=f"{out}/8-ask-county.png"); pg.click("#drawer .close")
        pg.fill("#askInput", "Which of those counties has the highest unemployment rate?"); pg.press("#askInput", "Enter")
        until(pg, "document.querySelectorAll('.ex').length === 2 && document.querySelector('.ex:last-child .foot').textContent.length > 0", timeout=90000); pg.wait_for_timeout(300)
        pg.screenshot(path=f"{out}/9-ask-followup.png")
        pg.fill("#askInput", "How many counties have more than $1B in aerospace spend, and which five are largest?"); pg.press("#askInput", "Enter")
        until(pg, "document.querySelectorAll('.ex').length === 3 && document.querySelector('.ex:last-child .foot').textContent.length > 0", timeout=90000)
        shown = pg.locator(".ex:last-child details").count()
        if shown: pg.click(".ex:last-child details summary >> nth=0")
        pg.wait_for_timeout(300); pg.screenshot(path=f"{out}/10-ask-query.png")
        ask = {"queries_shown": shown, "county_links": links, "exchanges": pg.locator(".ex").count(), "errors": pg.locator(".ex .err").count(), "foot": pg.inner_text(".ex:last-child .foot")}
    print(json.dumps({"ask": ask, "mapReady": pg.evaluate("MapView.ready"), "logs": logs[:12]}, indent=1))
    b.close()
