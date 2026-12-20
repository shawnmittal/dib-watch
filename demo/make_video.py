"""Records the DIB-Watch demo video footage, cued to the narration.

  make_video.py bg              # clean map image used behind the cards
  make_video.py cards           # title, sources and closing cards, stepped frame by frame at 30 fps
  make_video.py app             # the dashboard scenes, recorded in real time (needs the question bar's model up)
  make_video.py plan            # writes build/frames.txt, build/audio.txt and the ffmpeg command for the edit

Needs Playwright (see tools/clickthrough.py), a running dashboard, and build/audio/picks.json plus the narration wavs
from narration.py. Frames are JPEGs with a time each; the edit is a plain ffmpeg concat.

The dashboard needs two accounts for the recording, an analyst and an admin, given in the environment:
DIB_URL (default http://127.0.0.1:8600), DIB_USER and DIB_PASSWORD (the analyst on screen), DIB_USER2 and
DIB_PASSWORD2 (a second analyst), DIB_ADMIN and DIB_ADMIN_PW.
Use a throwaway instance with made-up accounts: the recording acknowledges an alert and shows the accounts page.
The model needs about 20 seconds to sort a news replay, longer than the narration can wait, so the second analyst
starts that replay off camera a little earlier and it arrives on the first analyst's screen as a shared replay.
The address column of the audit log is hidden while recording."""
import json, os, pathlib, re, sys, time
from playwright.sync_api import sync_playwright

HERE = pathlib.Path(__file__).resolve().parent
B = HERE / "build"; FR = B / "frames"; AUD = B / "audio"
APP = os.environ.get("DIB_URL", "http://127.0.0.1:8600").rstrip("/") + "/"
VIEW = {"width": 1600, "height": 900}; SCALE = 1.2          # 1920 x 1080 frames
FPS = 30; LEAD = 0.5; TAIL = 0.7                            # quiet before and after each narration line
ORDER = ["title", "sources", "base", "live", "news", "replay", "ask1", "ask2", "team", "close"]
LINES_IN = {"title": ["title"], "sources": ["src1", "src2", "src3"], "base": ["base"], "live": ["live"], "news": ["news"],
            "replay": ["replay"], "ask1": ["ask1"], "ask2": ["ask2"], "team": ["team"], "close": ["close"]}
OFFSET = {"ask2": 4.0}                                      # this line plays while the model is working on the typed question
GAP = 0.45                                                  # pause between two lines inside one scene

picks = json.load(open(AUD / "picks.json")) if (AUD / "picks.json").exists() else None
def dur(key): return picks["picks"][key]["dur"]
def starts(scene):
    """Start time of each narration line inside its scene."""
    out, t = {}, LEAD + OFFSET.get(scene, 0)
    for k in LINES_IN[scene]: out[k] = t; t += dur(k) + GAP
    return out, t - GAP
def cue(scene, key, word, nth=1, default=None):
    """Scene time at which the narrator starts saying a word. Several spellings can be given as 'fifteen|15'."""
    want = [re.sub(r"[^a-z0-9]", "", w.lower()) for w in word.split("|")]; n = 0
    for w, s, e in picks["words"][key]:
        if re.sub(r"[^a-z0-9]", "", w.lower()) in want:
            n += 1
            if n == nth: return starts(scene)[0][key] + s
    if default is not None: return starts(scene)[0][key] + default
    raise KeyError(f"'{word}' not heard in line {key}: {[w for w, _, _ in picks['words'][key]]}")

class Rec:
    """Frames with times. app scenes call shot() in real time; card scenes pass the time they rendered."""
    def __init__(self, page, scene):
        self.pg, self.scene, self.frames, self.t0, self.xy = page, scene, [], None, (800, 450)
        (FR / scene).mkdir(parents=True, exist_ok=True)
        for f in (FR / scene).glob("*.jpg"): f.unlink()
    def now(self):
        if self.t0 is None: self.t0 = time.time()
        return time.time() - self.t0
    def shot(self, t=None):
        if self.t0 is None: self.t0 = time.time()
        t = self.now() if t is None else t
        path = FR / self.scene / f"{len(self.frames):05d}.jpg"
        self.pg.screenshot(path=str(path), type="jpeg", quality=92)
        self.frames.append([str(path.relative_to(B)), round(t, 3)])
    def until(self, t):
        self.shot()
        while self.now() < t: self.shot()
    def hold(self, sec): self.until(self.now() + sec)
    def save(self, length=None):
        length = max(length or 0, self.frames[-1][1] + 1 / FPS)
        json.dump({"frames": self.frames, "length": round(length, 3)}, open(FR / f"{self.scene}.json", "w"))
        print(f"{self.scene}: {len(self.frames)} frames, {length:.1f} s", flush=True)
    # ---- pointer
    def move(self, x, y, sec=0.7):
        x0, y0 = self.xy; t0 = self.now()
        while True:
            f = min(1.0, (self.now() - t0) / sec); e = 1 - (1 - f) ** 3
            cx, cy = x0 + (x - x0) * e, y0 + (y - y0) * e
            self.pg.mouse.move(cx, cy); self.pg.evaluate("([x, y]) => window.__cur(x, y)", [cx, cy]); self.shot()
            if f >= 1: break
        self.xy = (x, y)
    def spot(self, sel, dx=0.5, dy=0.5):
        b = self.pg.locator(sel).first.bounding_box()
        return b["x"] + b["width"] * dx, b["y"] + b["height"] * dy
    def move_to(self, sel, sec=0.7, dx=0.5, dy=0.5): self.move(*self.spot(sel, dx, dy), sec)
    def click(self, sel, sec=0.7, dx=0.5, dy=0.5, after=0.35):
        self.move_to(sel, sec, dx, dy)
        self.pg.evaluate("([x, y]) => window.__tap(x, y)", list(self.xy)); self.shot()
        self.pg.mouse.click(*self.xy); self.hold(after)
    def scroll(self, sel, to, sec=1.2):
        y0 = self.pg.evaluate("(s) => document.querySelector(s).scrollTop", sel); t0 = self.now()
        while True:
            f = min(1.0, (self.now() - t0) / sec); e = f * f * (3 - 2 * f)
            self.pg.evaluate("([s, y]) => { document.querySelector(s).scrollTop = y; }", [sel, y0 + (to - y0) * e]); self.shot()
            if f >= 1: break
    def type(self, text, cps=24):
        t0 = self.now(); done = 0
        while done < len(text):
            n = min(len(text), int((self.now() - t0) * cps) + 1)
            self.pg.keyboard.type(text[done:n]); done = n; self.shot()
    def caption(self, kicker, title):
        self.cap = [kicker, title]; self.pg.evaluate("([k, t]) => window.__cap(k, t)", self.cap)
    def wait(self, js, limit=90):
        """Keep recording until a JavaScript condition holds (the page's content policy rules out wait_for_function)."""
        t0 = self.now()
        while self.now() - t0 < limit:
            try:
                if self.pg.evaluate(js): return True
            except Exception: pass          # the page is changing
            self.shot()
        return False
    def use(self, page, xy=None):
        """Cut to another signed-in browser."""
        self.pg = page; self.xy = xy or self.xy
        self.pg.evaluate("([x, y, k, t]) => { window.__cur(x, y); window.__cap(k, t); }", [*self.xy, *getattr(self, "cap", ["", ""])])

# Added to the dashboard page while recording: a caption strip under the app, a visible pointer and a tap ring.
INIT = """
window.addEventListener('DOMContentLoaded', () => {
  const st = document.createElement('style');
  st.textContent = `#demoCap{flex:0 0 58px;display:flex;align-items:center;gap:16px;padding:0 22px;background:#0d141d;border-top:1px solid #223044;font-size:21px}
    #demoCap .k{color:#4fd1c5;font-size:13px;letter-spacing:.2em;text-transform:uppercase;font-weight:600}
    #demoCap .t{font-weight:600} #demoCap .r{margin-left:auto;color:#8a9bb0;font-size:13.5px}
    #demoCur{position:fixed;left:0;top:0;z-index:9999;pointer-events:none;width:26px;height:26px;transform:translate(800px,450px)}
    .demoTap{position:fixed;z-index:9998;pointer-events:none;width:46px;height:46px;margin:-23px 0 0 -23px;border-radius:50%;border:3px solid #4fd1c5;animation:demoTap .7s ease-out forwards}
    @keyframes demoTap{from{transform:scale(.3);opacity:1}to{transform:scale(1.5);opacity:0}}
    #toasts{bottom:74px !important}
    body.page{padding-bottom:58px} body.page #demoCap{position:fixed;left:0;right:0;bottom:0;height:58px}
    #audit th:nth-child(5),#audit td:nth-child(5){display:none}`;
  document.head.appendChild(st);
  const cap = document.createElement('div'); cap.id = 'demoCap';
  cap.innerHTML = '<span class="k"></span><span class="t"></span><span class="r">DIB-Watch MVP · live data, recorded in real time</span>';
  document.body.appendChild(cap);
  const cur = document.createElement('div'); cur.id = 'demoCur';
  cur.innerHTML = '<svg viewBox="0 0 26 26" width="26" height="26"><path d="M3 2 L3 21 L8.4 16.2 L12 24 L15.2 22.6 L11.7 15 L19 15 Z" fill="#fff" stroke="#0a0f16" stroke-width="1.6" stroke-linejoin="round"/></svg>';
  document.body.appendChild(cur);
  const keep = (k, v) => { try { sessionStorage.setItem(k, JSON.stringify(v)); } catch (e) {} };
  const kept = (k) => { try { return JSON.parse(sessionStorage.getItem(k)); } catch (e) { return null; } };
  window.__cur = (x, y) => { cur.style.transform = `translate(${x - 3}px, ${y - 2}px)`; keep('demoCur', [x, y]); };
  window.__tap = (x, y) => { const r = document.createElement('div'); r.className = 'demoTap'; r.style.left = x + 'px'; r.style.top = y + 'px'; document.body.appendChild(r); setTimeout(() => r.remove(), 800); };
  window.__cap = (k, t) => { cap.querySelector('.k').textContent = k; cap.querySelector('.t').textContent = t; keep('demoCap', [k, t]); };
  if (kept('demoCur')) window.__cur(...kept('demoCur'));
  if (kept('demoCap')) window.__cap(...kept('demoCap'));
});
"""

def browser(p): return p.chromium.launch()
def context(b): return b.new_context(viewport=VIEW, device_scale_factor=SCALE)

def until(pg, js, timeout=30):
    for _ in range(int(timeout * 4)):
        if pg.evaluate(js): return
        pg.wait_for_timeout(250)
    raise TimeoutError(js)
MAP_READY = "typeof MapView !== 'undefined' && MapView.ready"
def sign_in(pg, user, pw, then="#sector=all"):
    pg.goto(APP + "login", wait_until="load"); pg.fill("#username", user); pg.fill("#password", pw); pg.click("#signin button"); pg.wait_for_url(APP)
    pg.goto(APP + then, wait_until="load"); until(pg, MAP_READY); pg.wait_for_timeout(2500)

def bg():
    with sync_playwright() as p:
        b = browser(p); pg = context(b).new_page(); sign_in(pg, os.environ["DIB_USER"], os.environ["DIB_PASSWORD"], "#sector=aero")
        pg.add_style_tag(content="header,#left,#right,#ask,#legend,.mapctl,#toasts,#replayBar{display:none !important} main{grid-template-columns:1fr !important}")
        pg.wait_for_timeout(800); pg.evaluate("window.dispatchEvent(new Event('resize'))"); pg.wait_for_timeout(1200)
        pg.screenshot(path=str(B / "map-bg.jpg"), type="jpeg", quality=90); b.close()
    print("wrote", B / "map-bg.jpg")

def cards(only=None):
    def at(scene, key, word, nth=1, lead=0.25): return max(0.0, cue(scene, key, word, nth) - lead)
    cues = {
        "title": lambda: {"t0": 0.15, "t1": at("title", "title", "public"), "t2": at("title", "title", "alerts", lead=0.4)},
        "sources": lambda: {"h": 0.1, "s1": at("sources", "src1", "contract"), "w1": at("sources", "src1", "placed"),
                            "s2": at("sources", "src2", "workforce"), "w2": at("sources", "src2", "commons", lead=-0.3), "s3": at("sources", "src2", "disaster"), "w3": at("sources", "src2", "fema", lead=-0.4),
                            "s4": at("sources", "src2", "weather"), "w4": at("sources", "src2", "service", lead=-0.3), "s5": at("sources", "src2", "news"), "w5": at("sources", "src2", "index", lead=-0.2),
                            "k": at("sources", "src3", "joined", lead=0.5), "pulse": at("sources", "src3", "county", lead=0.1), "wo": at("sources", "src3", "county", lead=-0.5),
                            "o1": at("sources", "src3", "county", lead=-0.8), "o2": at("sources", "src3", "county", lead=-1.05), "o3": at("sources", "src3", "county", lead=-1.3)},
        "close": lambda: {"c0": 0.15, "c1": at("close", "close", "container"), "c2": at("close", "close", "cloud", lead=0.5), "c3": at("close", "close", "pattern"), "c4": at("close", "close", "raise")},
    }
    extra = {"title": 0.6, "sources": 1.3, "close": 2.6}     # time held after the narration ends
    with sync_playwright() as p:
        b = browser(p); pg = context(b).new_page(); pg.goto((HERE / "cards.html").as_uri(), wait_until="load")
        for scene in ("title", "sources", "close"):
            if only and scene not in only: continue
            length = starts(scene)[1] + TAIL + extra[scene]
            pg.evaluate("([id, c]) => { window.CUES = c; show(id); }", [scene, cues[scene]()])
            r = Rec(pg, scene); i, still = 0, False
            while i / FPS < length:
                t = i / FPS; busy = pg.evaluate("(t) => render(t)", t)
                if busy or not still: r.shot(t)          # one frame is enough while nothing moves
                still = not busy; i += 1
            r.save(length)
        b.close()

# ---------- the dashboard scenes ----------
NEWS_REPLAY_TAKES = 20.3      # seconds the model needs to sort the replayed headlines, measured on the recording machine
def colleague_replay(event):
    """The second analyst starts a replay from their own session, without holding up the recording."""
    import threading, urllib.request, http.cookiejar
    def go():
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())); base = APP.rstrip("/")
        def call(path, body, csrf=None):
            h = {"Content-Type": "application/json", "Origin": base, **({"X-CSRF-Token": csrf} if csrf else {})}
            return json.load(op.open(urllib.request.Request(base + path, json.dumps(body).encode(), h), timeout=180))
        me = call("/api/login", {"username": os.environ["DIB_USER2"], "password": os.environ["DIB_PASSWORD2"]}); call(f"/api/replay/{event}", {}, me["csrf"])
    threading.Thread(target=go, daemon=True).start()

def s_base(r):
    sc = "base"; r.caption("Baseline", "Score every county from three of the sources")
    r.until(cue(sc, sc, "risk") - 0.9); r.move_to("#rank li:nth-child(1) .sc", 0.9)
    r.until(cue(sc, sc, "concentrated") - 1.3); r.scroll("#left", 600, 0.5); r.move_to("label[for=w_concentration]", 0.6)
    r.until(cue(sc, sc, "workforce") - 0.6); r.move_to("label[for=w_workforce]", 0.4)
    r.until(cue(sc, sc, "disaster") - 0.6); r.move_to("label[for=w_hazard]", 0.4)
    r.until(cue(sc, sc, "shipbuilding") - 1.5); r.scroll("#left", 0, 0.4); r.click("#sectors button[data-id=ships]", 0.8)
    r.until(cue(sc, sc, "Jackson") - 1.2); r.click("#rank li:has-text('Jackson, MS')", 0.8, dx=0.3, after=0.2)
    r.until(cue(sc, sc, "sixth|6th") - 0.7); r.move_to("#drawer .kpi:nth-child(2) b", 0.6)
    r.until(cue(sc, sc, "almost") - 0.5); r.move_to("#drawer table tr:nth-child(2) td:nth-child(1)", 0.8, dx=0.4)
    end = starts(sc)[1] + TAIL; live = starts("live")[1] + TAIL          # the news replay should land about 7 s into the news scene
    r.until(max(r.now(), end + live + 7.0 - NEWS_REPLAY_TAKES)); colleague_replay("blast-2025")
    r.until(end)

def s_live(r):
    sc = "live"; r.caption("Live feed: weather", "A warning joined to spending becomes an alert")
    r.scroll("#drawer", 0, 0.4); r.click("#drawer .close", 0.6); r.click("#sectors button[data-id=all]", 0.7); r.click(".mapctl button:nth-child(3)", 0.6)
    r.until(cue(sc, sc, "warning") - 0.8); r.move_to("#alerts .alert:nth-child(1) .top b", 0.9)
    r.until(cue(sc, sc, "dollar") - 0.7); r.move_to("#alerts .alert:nth-child(1) .risk", 0.6)
    r.until(cue(sc, sc, "work", nth=1) - 0.5); r.move_to("#alerts .alert:nth-child(1) .cos >> nth=0", 0.6, dx=0.25)
    r.until(cue(sc, sc, "suppliers") - 0.5); r.move_to("#alerts .alert:nth-child(1) .cos >> nth=1", 0.5, dx=0.3)
    r.until(starts(sc)[1] + TAIL)

def s_news(r):
    sc = "news"; r.caption("Live feed: news", "Headlines joined to suppliers become an unverified signal")
    r.click("#sectors button[data-id=munitions]", 0.7)       # the replay the second analyst started is still with the model
    r.until(cue(sc, sc, "headlines") - 0.6); r.move_to("#newsSummary", 0.8, dx=0.3)
    r.wait("document.querySelector('#alerts .alert.news.is-replay')", 120)
    r.until(cue(sc, sc, "signal") - 0.7); r.move_to("#alerts .alert.news .top b", 0.7, dx=0.4)
    r.until(cue(sc, sc, "unverified") - 0.5); r.move_to("#alerts .alert.news .why", 0.6, dx=0.2)
    r.until(cue(sc, sc, "spending") - 0.5); r.move_to("#alerts .alert.news .risk", 0.6)
    r.until(cue(sc, sc, "explosion") - 0.6); r.move_to("#alerts .alert.news .hl a", 0.6, dx=0.4)
    r.until(max(starts(sc)[1] + TAIL, r.now() + 1.5))

def s_replay(r):
    sc = "replay"; r.caption("Replay", "Rehearse a bad day with a real past storm")
    r.click("#replayClear", 0.6); r.click("#sectors button[data-id=ships]", 0.7)
    r.until(cue(sc, sc, "Zeta") - 1.8); r.move_to("#replaySel", 0.6); r.pg.select_option("#replaySel", "zeta-2020"); r.hold(0.3)
    r.click("#replayBtn", 0.5, after=0.3)
    r.wait("document.querySelector('#alerts .alert.is-replay')", 30)
    r.until(cue(sc, sc, "fifteen|15") - 0.9); r.move_to("#alerts .alert.is-replay .risk", 0.8)
    r.until(cue(sc, sc, "Jackson") - 0.9); r.move_to("#alerts .alert.is-replay .cos a", 0.7)
    r.until(starts(sc)[1] + TAIL + 0.6)

def answered(r):
    r.wait("document.querySelector('.ex:last-child .foot') && document.querySelector('.ex:last-child .foot').textContent.length > 0", 90)

def s_ask1(r):
    sc = "ask1"; r.caption("Ask", "A question in plain English, answered from the fused data")
    r.until(cue(sc, sc, "ask") - 0.6); r.click("#askInput", 0.8)
    r.until(cue(sc, sc, "answers") - 0.5); r.click("#askHints button:has-text('Huntington Ingalls')", 0.7)   # the answer streams while the line describes the question
    r.wait("document.querySelector('.ex')", 8); answered(r)
    r.until(max(starts(sc)[1] + TAIL, r.now() + 2.6))

def s_ask2(r):
    sc = "ask2"; r.caption("Ask", "Counts and totals, with the query shown")
    r.click("#askInput", 0.6); r.type("How many counties have more than $1B in aerospace spend, and which five are largest?", cps=40)
    r.hold(0.3); r.pg.keyboard.press("Enter")
    r.wait("document.querySelectorAll('.ex').length === 2", 8); answered(r)
    r.hold(0.8)
    if r.pg.locator(".ex:last-child details summary").count():
        r.click(".ex:last-child details summary >> nth=0", 0.7, after=0.2)
        r.pg.evaluate("document.querySelector('.ex:last-child').scrollIntoView({block: 'start'})")
    r.until(max(starts(sc)[1] + TAIL, r.now() + 2.4))

def s_team(r, admin):
    """Two browsers: the analyst's (r.pg, signed in all along) and an admin's, which signs in on camera."""
    sc = "team"; analyst = r.pg; a_xy = r.xy
    analyst.click("#askHide"); analyst.click("#replayClear"); analyst.click("#sectors button[data-id=all]"); analyst.click(".mapctl button:nth-child(3)")   # off camera
    a_xy = (1480, 150); analyst.mouse.move(*a_xy); analyst.wait_for_timeout(1500)   # off the map, so no county tooltip is showing
    ack = "#alerts .alert:not(.ack) button[data-ack] >> nth=0"
    r.use(admin, (980, 300)); r.caption("Team", "Everyone signs in with their own account")
    r.hold(0.3); r.click("#username", 0.5); r.type(os.environ["DIB_ADMIN"], cps=14)
    r.click("#password", 0.4); r.type(os.environ["DIB_ADMIN_PW"], cps=30)
    r.until(cue(sc, sc, "account") - 0.9); r.click("#signin button", 0.5, after=0.1)
    r.wait(MAP_READY, 20); r.until(cue(sc, sc, "analyst") - 1.0)
    b_xy = r.xy; r.use(analyst, a_xy); r.caption("Team · analyst's screen", "An analyst acknowledges an alert")
    r.until(cue(sc, sc, "acknowledges") - 0.9); r.click(ack, 0.8, dx=0.5, after=0.3)
    r.wait("document.querySelector('#alerts .alert.ack')", 8); r.move_to("#alerts .alert.ack .act .cos", 0.4, dx=0.5)
    r.until(cue(sc, sc, "everyone", nth=2) + 0.2)
    a_xy = r.xy; r.use(admin, b_xy); r.caption("Team · admin's screen", "Everyone else sees who acknowledged it, and when")
    r.wait("document.querySelector('#alerts .alert.ack')", 8); r.move_to("#alerts .alert.ack .act .cos", 0.8, dx=0.5)
    r.until(cue(sc, sc, "admins") - 0.9); r.click("#user a[href='/admin']", 0.7, after=0.1)
    r.wait("document.querySelectorAll('#users tr').length > 1 && document.querySelectorAll('#audit tr').length > 1", 10)
    r.caption("Team · admin's screen", "Accounts, roles and the audit log")
    r.until(cue(sc, sc, "roles") - 0.6); r.move_to("#users tr:nth-child(2) select", 0.6)
    top = r.pg.evaluate("document.querySelector('#audit').closest('section').getBoundingClientRect().top + window.scrollY - 16")
    r.until(cue(sc, sc, "audit") - 1.0); r.scroll("html", top, 1.0); r.move_to("#audit tr:nth-child(2) td:nth-child(3)", 0.6)
    r.until(starts(sc)[1] + TAIL + 0.4)

SCENES = {"base": s_base, "live": s_live, "news": s_news, "replay": s_replay, "ask1": s_ask1, "ask2": s_ask2, "team": s_team}

def app(only=None):
    """Records every dashboard scene in one pass; the scenes follow on from each other, so they cannot be taken singly."""
    with sync_playwright() as p:
        b = browser(p); errors = []
        def page():
            ctx = context(b); ctx.add_init_script(INIT); pg = ctx.new_page(); pg.on("pageerror", lambda e: errors.append(str(e)[:200])); return pg
        pg = page(); sign_in(pg, os.environ["DIB_USER"], os.environ["DIB_PASSWORD"])
        if pg.locator("#replayClear").is_visible(): pg.click("#replayClear"); pg.wait_for_timeout(1500)
        admin = page(); admin.goto(APP + "login", wait_until="load")
        xy = (760, 520)
        for name in [s for s in ORDER if s in SCENES]:
            r = Rec(pg, name); r.xy = xy; pg.evaluate("([x, y]) => window.__cur(x, y)", list(xy))
            SCENES[name](r, admin) if name == "team" else SCENES[name](r)
            r.save(); xy = r.xy
        if pg.locator("#replayClear").is_visible(): pg.click("#replayClear")
        b.close()
        print("page errors:", errors or "none")

def plan():
    """Lay the scenes end to end and write the lists the edit needs."""
    t, frames, audio, marks = 0.0, [], [], []
    for scene in ORDER:
        d = json.load(open(FR / f"{scene}.json")); fs = d["frames"]
        for i, (path, ft) in enumerate(fs):
            end = fs[i + 1][1] if i + 1 < len(fs) else d["length"]
            frames.append((path, max(1 / 120, end - ft)))
        for key, st in starts(scene)[0].items(): audio.append((f"audio/{key}.wav", round(t + st, 3)))
        marks.append((scene, round(t, 2))); t += d["length"]
    with open(B / "frames.txt", "w") as f:
        f.write("ffconcat version 1.0\n")
        for path, dt in frames: f.write(f"file '{path}'\nduration {dt:.4f}\n")
        f.write(f"file '{frames[-1][0]}'\n")
    ins = " ".join(f"-i {a}" for a, _ in audio)
    fc = ";".join(f"[{i + 1}:a]adelay={int(st * 1000)}:all=1[a{i}]" for i, (_, st) in enumerate(audio))
    fc += ";" + "".join(f"[a{i}]" for i in range(len(audio))) + f"amix=inputs={len(audio)}:normalize=0:duration=longest,loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000,apad[a]"
    cmd = (f"ffmpeg -y -loglevel error -f concat -safe 0 -i frames.txt {ins} -filter_complex \"{fc}\" -map 0:v -map \"[a]\" "
           f"-vf fps={FPS},format=yuv420p -c:v libx264 -preset medium -crf 19 -c:a aac -b:a 160k -t {t:.2f} -movflags +faststart dib-watch-demo.mp4")
    open(B / "edit.sh", "w").write("#!/bin/sh\ncd \"$(dirname \"$0\")\"\n" + cmd + "\n")
    json.dump({"length": round(t, 2), "scenes": marks, "audio": audio}, open(B / "plan.json", "w"), indent=1)
    print(f"total {t:.1f} s ({int(t // 60)}:{int(t % 60):02d}); scenes {marks}")

if __name__ == "__main__":
    cmd = sys.argv[1]; rest = sys.argv[2:] or None
    {"bg": bg, "plan": plan}.get(cmd, lambda: (cards if cmd == "cards" else app)(rest))()
