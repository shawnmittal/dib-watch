"""Take the README screenshots from a running dashboard. Usage: screenshots.py <outdir>   (needs Playwright, as clickthrough.py does)
Set DIB_URL to use a server other than http://127.0.0.1:8600. It starts and clears two replays, and asks the model one question."""
import os, sys
from playwright.sync_api import sync_playwright
out = sys.argv[1]; B = os.environ.get("DIB_URL", "http://127.0.0.1:8600")
def until(pg, js, timeout=30000):
    """Wait for a JavaScript condition. The page's content policy forbids eval, which Playwright's own wait_for_function relies on, so poll instead."""
    for _ in range(timeout // 250):
        if pg.evaluate(js): return
        pg.wait_for_timeout(250)
    raise TimeoutError(js)
with sync_playwright() as p:
    b = p.chromium.launch(); pg = b.new_page(viewport={"width": 1600, "height": 950})
    shot = lambda name: pg.screenshot(path=f"{out}/{name}.jpg", type="jpeg", quality=88)
    quiet = lambda: until(pg, "document.querySelector('#toasts').children.length === 0", timeout=30000)   # let pop-up notices clear
    pg.goto(B + "/login", wait_until="load"); pg.fill("#username", os.environ["DIB_USER"]); pg.fill("#password", os.environ["DIB_PASSWORD"]); pg.click("#signin button"); pg.wait_for_url(B + "/")   # an analyst or admin account
    pg.goto(B + "/#sector=all", wait_until="load"); until(pg, "typeof MapView !== 'undefined' && MapView.ready", timeout=30000); pg.wait_for_timeout(3000)
    quiet(); shot("overview")
    # question bar, in the All DIB view
    pg.fill("#askInput", "Which counties hold the most Defense contract work of any kind, and is any of it under a weather warning?"); pg.press("#askInput", "Enter")
    until(pg, "document.querySelector('.ex:last-child .foot').textContent.length > 0", timeout=120000); pg.wait_for_timeout(400); shot("question-bar")
    pg.click("#askHide")
    # a past hurricane replayed over the shipbuilding counties, then the hardest-hit county
    pg.click("#sectors button[data-id=ships]"); pg.wait_for_timeout(1500)
    pg.select_option("#replaySel", "zeta-2020"); pg.click("#replayBtn"); pg.wait_for_selector("#alerts .is-replay", timeout=30000); pg.wait_for_timeout(2500)
    pg.evaluate("document.querySelector('#alerts .alert.is-replay:not(.sit)').scrollIntoView({block: 'start'})"); pg.wait_for_timeout(300); quiet(); shot("replay")   # past any situation cards, to the replayed warnings
    pg.click("#alerts .is-replay a[data-f]"); pg.wait_for_timeout(5000); quiet(); shot("county")
    pg.click("#drawer .close"); pg.click("#replayClear"); pg.wait_for_timeout(1200)
    # the news replay: the local model sorts the headlines, so wait for the card
    pg.click(".mapctl button:nth-child(3)"); pg.click("#sectors button[data-id=munitions]"); pg.wait_for_timeout(1500)
    pg.select_option("#replaySel", "blast-2025"); pg.click("#replayBtn"); pg.wait_for_selector("#alerts .alert.news.is-replay", timeout=120000); pg.wait_for_timeout(2500); quiet(); shot("news-signal")
    pg.click("#replayClear"); pg.wait_for_timeout(1000)
    b.close()
