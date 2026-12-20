"""The feed pipeline (dibwatch/runs.py): the list of feeds, the run record, the schedule, the swap of a table inside
the locked engine, and the feed routes on a server with an admin's controls.

It works on a temporary copy of the seeded database (DIB_DATA, or data/), never on the original, and removes the
copy when it ends. No network: every step it runs is a stand-in or one that asks no source (the scores), and the
server it starts polls nothing and refreshes only the scores.
Run:  DIB_DATA=<folder with a seeded dib.duckdb> .venv/bin/python tools/test_runs.py      (port 8674; DIB_TEST_PORT picks another)"""
import atexit, datetime, http.cookiejar, json, os, pathlib, secrets, shutil, signal, subprocess, sys, tempfile, time, urllib.error, urllib.request
ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = pathlib.Path(os.environ.get("DIB_DATA") or ROOT / "data") / "dib.duckdb"
if not SRC.exists(): sys.exit(f"No seeded database at {SRC}. Run the seed job first, or point DIB_DATA at a folder that holds one.")
PORT = int(os.environ.get("DIB_TEST_PORT") or 8674)
here = pathlib.Path(tempfile.mkdtemp(prefix="dib-runs-")); atexit.register(shutil.rmtree, str(here), True)
for f in SRC.parent.glob("dib.duckdb*"): shutil.copy(f, here)
os.environ.update(DIB_DATA=str(here), DIB_ENV_FILE=str(here / "no.env"), DIB_POLLERS="none", DIB_SCHEDULE="scores")
for k in ("DIB_DB", "DIB_USERS_DB"): os.environ.pop(k, None)
sys.path.insert(0, str(ROOT))
from dibwatch import config as C, db, http as H, runs as R, seed
from dibwatch.feeds import Unchanged
def no_network(*a, **k): raise AssertionError("the test must not use the network")
H.fetch = no_network

fails = []; n_checks = 0
def check(what, got, want=True):
    global n_checks
    n_checks += 1
    if got != want: fails.append(what); print(f"FAIL {what}: got {str(got)[:300]!r}, want {str(want)[:300]!r}")
q = db.q; T = datetime.timedelta
db.connect()
db.w("DELETE FROM feed_runs"); db.w("DELETE FROM feed_control")

# ---- 1. the list: the seed steps, the news poller and every feed module, with how each runs ----
cat = R.catalog()
check("the list is in seed order: the older steps first, then the polled feeds, then the second tier", (list(cat)[:6], list(cat)[-1]), (["shapes", "spend", "suppliers", "dc", "fema", "scores"], "subawards"))
check("which are polled, scheduled and derived", {m: sorted(n for n, f in cat.items() if f["mode"] == m) for m in ("poll", "scheduled", "derived")},
      {"poll": ["cyclones", "earthquakes", "news", "nws", "tsunami", "volcanoes"], "scheduled": ["dc", "fema", "shapes", "spend", "subawards", "suppliers"], "derived": ["scores"]})
check("intervals: spending and declarations weekly, workforce figures and the second tier monthly; suppliers follow the spending; the scores follow three",
      (cat["spend"]["every_seconds"], cat["fema"]["every_seconds"], cat["dc"]["every_seconds"], cat["subawards"]["every_seconds"], cat["suppliers"]["after"], cat["scores"]["after"]),
      (7 * 86400, 7 * 86400, 30 * 86400, 30 * 86400, ["spend"], ["spend", "dc", "fema"]))
check("every feed that is not polled says why it runs when it does", [n for n, f in cat.items() if f["mode"] != "poll" and not f["why"]], [])
check("every feed names a title, a publisher and what its rows are tied to", [n for n, f in cat.items() if not (f["title"] and f["publisher"] and f["ties"])], [])
check("the second tier is optional and may be asked for by hand once a day; a poller every two minutes", (cat["subawards"]["optional"], cat["subawards"]["min_gap_seconds"], cat["nws"]["min_gap_seconds"]), (True, 86400, R.POLL_MIN_GAP))
check("held and newest read from the copy", ((R.held(cat["spend"]) or {}).get("rows", 0) > 1000, R.newest(cat["spend"])["at"], "unemployment figures to" in (R.newest(cat["dc"])["text"] or "")), (True, None, True))

# ---- 2. the record: run_step and record_poll, every outcome ----
o, s = R.run_step("scores", "manual", "a test")
r = R.history("scores", 1)[0]
check("run_step: a step that changed nothing is 'unchanged', with rows read, no request, its longest write and the note",
      (o, r["kind"], r["outcome"], r["items_read"] > 0, r["requests"], r["items_new"], "longest_write_s" in (r["detail"] or {}), r["note"].startswith("a test")), ("unchanged", "manual", "unchanged", True, 0, 0, True, True))
one = q("SELECT sector, fips FROM county_scores LIMIT 1")[0]
def changing():
    db.w("UPDATE county_scores SET hazard = hazard + 1 WHERE sector = ? AND fips = ?", [one["sector"], one["fips"]]); return "changed one"
check("run_step: a change is 'ok', with the changed rows counted", (R.run_step("scores", "scheduled", fn=changing)[0], R.history("scores", 1)[0]["items_changed"]), ("ok", 1))
def unchanged(): raise Unchanged("the file has not changed (HTTP 304)")
check("run_step: a refresh that raises Unchanged is 'unchanged' with its reason", R.run_step("scores", "scheduled", fn=unchanged), ("unchanged", "the file has not changed (HTTP 304)"))
def broken(): raise RuntimeError("www.example.org -> HTTP 503: <html><head><title>Service Unavailable</title></head></html>")
o, s = R.run_step("scores", "scheduled", fn=broken)
check("run_step: a failure is recorded, its web page cut to the title, and run_step does not raise", (o, R.history("scores", 1)[0]["error"]), ("failed", "RuntimeError: www.example.org -> HTTP 503: Service Unavailable"))
check("run_step sets seeded:<feed> on a good run", bool(db.get_meta("seeded:scores")), True)
R.record_poll("nws", "poll", lambda: ({"warnings": 9, "alerts_new": 2}, ["a", "b"], None))
r = R.history("nws", 1)[0]
check("record_poll: the pass's new alerts are counted, and what the feed holds is read", (r["outcome"], r["items_new"], r["items_read"] is not None, r["kind"]), ("ok", 2, True, "poll"))
R.record_poll("nws", "manual", lambda: ({"warnings": 9, "alerts_new": 0}, [], None))
check("record_poll: a pass that brought nothing is 'unchanged'; one asked for by an admin says so, with no name", (R.history("nws", 1)[0]["outcome"], R.history("nws", 1)[0]["note"]), ("unchanged", "asked for by an admin"))
R.record_poll("news", "poll", lambda: ({"behind": 0, "alerts_new": 0}, [], "the model did not answer"))
check("record_poll: a part failure the pass survived is in the note", R.history("news", 1)[0]["note"], "in part: the model did not answer")
try: R.record_poll("nws", "poll", lambda: (_ for _ in ()).throw(RuntimeError("api.weather.gov -> HTTP 500: oops")))
except RuntimeError: pass
check("record_poll: a failed pass is recorded and raised on to the poller", (R.history("nws", 1)[0]["outcome"], R.fails_in_a_row("nws")), ("failed", 1))
(C.CAPTURES / "tsunami").mkdir(parents=True, exist_ok=True)
t0 = R.now(); (C.CAPTURES / "tsunami" / "test-capture.xml.gz").write_bytes(b"x")
check("capture_of: the raw answer a run kept, relative to the data folder", R.capture_of("tsunami", t0), "captures/tsunami/test-capture.xml.gz")

# ---- 3. the schedule: due, dependency order, retry, a run cut short, pause, the least gap ----
db.w("DELETE FROM feed_runs")
now = R.now()
def fake(feed, outcome, ended, kind="scheduled"):
    rid = R.begin(feed, kind); db.w("UPDATE feed_runs SET outcome = ?, started = ?, ended = ? WHERE run_id = ?", [outcome, ended - T(seconds=5), ended, rid])
day = lambda n: (now - T(days=n)).strftime("%Y-%m-%d %H:%M UTC")
for f in ("spend", "suppliers", "dc", "fema", "scores", "subawards", "shapes"): db.set_meta(f"seeded:{f}", day(1))
enabled = R.scheduled()
check("a database seeded yesterday: nothing is due", R.pick(enabled, now), None)
at, why = R.due("spend", now)
check("the spending's next run is a week after its seed, on its interval", (round((at - now).total_seconds() / 86400), why), (6, "on its interval"))
check("the shapes run only when asked for", R.due("shapes", now), (None, "runs only when asked for"))
fake("spend", "ok", now - T(minutes=1))
check("after the spending changed, the suppliers and the scores are due; the derived scores step goes first", (R.due("suppliers", now)[1], R.due("scores", now)[1], R.pick(enabled, now)), ("spend changed", "spend changed", ("scores", "spend changed")))
db.set_meta("seeded:fema", day(8))
check("while a feed the scores read (declarations) is itself due, the scores wait; of the feeds ready, the earlier in seed order goes first", (R.pick(enabled, now), R.pick(enabled, now, skip=("suppliers",))), (("suppliers", "spend changed"), ("fema", "on its interval")))
fake("fema", "unchanged", now)
check("an upstream that ran and changed nothing does not hold the scores up", R.pick(enabled, now + T(seconds=1)), ("scores", "spend changed"))
fake("scores", "ok", now + T(seconds=2))
check("then the suppliers, which follow the spending", R.pick(enabled, now + T(seconds=3)), ("suppliers", "spend changed"))
fake("suppliers", "failed", now + T(seconds=4))
at, why = R.due("suppliers", now + T(seconds=5))
check("a failed step is tried again after RETRY, not at once", (round((at - now).total_seconds() / 3600), "failed" in why, R.pick(enabled, now + T(seconds=5))), (6, True, None))
fake("suppliers", "interrupted", now + T(seconds=6))
check("a step cut short by a restart is run again at once", R.pick(enabled, now + T(seconds=7)), ("suppliers", "its last run was cut short when the server stopped"))
R.set_paused("suppliers", True)
check("a paused feed is never picked", R.pick(enabled, now + T(seconds=7)), None)
R.set_paused("suppliers", False)
check("too_soon: a run by hand within the feed's least gap is refused until it has passed", (R.too_soon("suppliers", now + T(seconds=9)) is not None, R.too_soon("suppliers", now + T(hours=7))), (True, None))
db.w("DELETE FROM meta WHERE key = 'seeded:subawards'")
check("the second tier, never loaded, is not loaded by the scheduler: it says how to load it", R.due("subawards", now), (None, "not loaded on this database; load it once by name with the seed command"))
db.set_meta("seeded:subawards", day(31))
check("once loaded, it is refreshed on its interval", R.due("subawards", now)[1], "on its interval")
db.w("DELETE FROM meta WHERE key = 'seeded:dc'"); db.set_meta("seeded_at", day(2))
check("a database seeded before each step kept its own time: the seed's own time counts", round((R.due("dc", now)[0] - now).total_seconds() / 86400), 28)
rid = R.begin("subawards", "scheduled")
check("recover(): a run left 'running' by a stopped process becomes 'interrupted'", (R.recover(), q("SELECT outcome FROM feed_runs WHERE run_id = ?", [rid])[0]["outcome"]), (1, "interrupted"))
for i in range(4): fake("fema", "failed", now + T(minutes=10 + i))
probs = {p["id"]: p for p in R.problems({}, enabled, now + T(minutes=20))}
check("problems(): failed runs in a row are put in front of the reader", ("fema" in probs, probs["fema"]["failed_in_a_row"]), (True, 4))
db.set_meta("seeded:spend", day(70)); db.w("DELETE FROM feed_runs WHERE feed = 'spend'")
check("problems(): so is a scheduled feed well past its interval", "spend" in {p["id"] for p in R.problems({}, enabled, now)}, True)
check("problems(): a feed not run on this server is not listed", R.problems({}, [], now), [])

# ---- 4. prune: the last 8 days whole, the newest of each feed before that ----
db.w("DELETE FROM feed_runs")
with db.LOCK:
    cur = db.connect().cursor()
    cur.execute("INSERT INTO feed_runs (run_id, feed, kind, started, ended, outcome) SELECT nextval('feed_run_ids'), 'tsunami', 'poll', t, t, 'unchanged' FROM (SELECT ?::TIMESTAMP - to_minutes(2 * (9000 - i)) AS t FROM generate_series(1, 9000) g(i))", [now])
gone = R.prune()
left = q("SELECT count(*) n, min(started) lo FROM feed_runs WHERE feed = 'tsunami'")[0]
check("prune keeps every run of the last 8 days (5,760 at one every two minutes) and drops the rest past the newest 500", (gone, left["n"], left["lo"] >= now - T(days=R.KEEP_DAYS, minutes=5)), (9000 - 5760, 5760, True))

# ---- 5. inside the server the engine is locked: a table is swapped, never emptied, and background work does not stop a query ----
db.w("DELETE FROM feed_runs")
db.lockdown()
before = q("SELECT count(*) n FROM hazards")[0]["n"]; seen = []
rows = [tuple(r.values()) for r in q("SELECT * FROM hazards")][: before - 7] + [("99999", 1, "O'Brien \\ test", "DR", 2026, "a 'quoted' title", "2026-12-01")]
real_tx = db.tx
def watching(ops):
    seen.append(q("SELECT count(*) n FROM hazards")[0]["n"]); return real_tx(ops)   # what a reader sees just before the swap: still the old rows
seed.tx = watching
seed.replace("hazards", "", rows)
seed.tx = real_tx
check("replace() in the locked engine: the old rows stand until one transaction swaps in the new", (seen, q("SELECT count(*) n FROM hazards")[0]["n"], q("SELECT 1 FROM information_schema.tables WHERE table_name = 'stage_hazards'")), ([before], before - 6, []))
check("values with quotes and backslashes arrive as written", q("SELECT incident_type, title FROM hazards WHERE fips = '99999'"), [{"incident_type": "O'Brien \\ test", "title": "a 'quoted' title"}])
check("the views over a swapped table still answer", q("SELECT count(*) n FROM county_risk")[0]["n"] > 0, True)
with db.background():
    check("with background work marked, a model-written query still runs under its guards", (db.busy(), db.select("SELECT count(*) FROM counties")[1][0][0] > 3000), (True, True))
check("the engine's own memory can be read in the locked engine", db.engine_mb() >= 0, True)
o, s = R.run_step("scores", "scheduled", "spend changed")
check("a scheduled step in the locked engine runs, and folds the write-ahead log into the file when it changed something", (o in ("ok", "unchanged"), (R.history("scores", 1)[0]["detail"] or {}).get("checkpoint", "done")), (True, "done"))
db.w("DELETE FROM feed_runs")   # the server below starts with an empty record
db.close()

# ---- 6. the routes, on a server that polls nothing and refreshes only the scores ----
ADMIN_PW, VIEW_PW = secrets.token_urlsafe(14), secrets.token_urlsafe(14)
env = dict(os.environ, PYTHONPATH=os.pathsep.join(x for x in (str(ROOT), os.environ.get("PYTHONPATH")) if x), T_ADMIN=ADMIN_PW, T_VIEW=VIEW_PW)
made = subprocess.run([sys.executable, "-c", "import os\nfrom dibwatch import auth as U\nU.init()\nfor n, r, k in (('t-admin', 'admin', 'T_ADMIN'), ('t-viewer', 'viewer', 'T_VIEW')):\n    U.create_user(n, n, r, 'first-' + os.environ[k]); u = U.rows('SELECT * FROM users WHERE username = ?', [n])[0]; U.change_password(u, 'first-' + os.environ[k], os.environ[k], None)"], env=env, capture_output=True, text=True)
if made.returncode: sys.exit("could not make the test accounts: " + made.stderr[-300:])
log = open(here / "server.log", "w")
srv = subprocess.Popen([sys.executable, "-m", "uvicorn", "dibwatch.app:app", "--host", "127.0.0.1", "--port", str(PORT)], env=env, cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT)
def stop():
    if srv.poll() is None: srv.send_signal(signal.SIGTERM); srv.wait(20)
atexit.register(stop)
B = f"http://127.0.0.1:{PORT}"
class Browser:
    def __init__(self): self.csrf = ""; self.open = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())).open
    def call(self, method, path, body=None):
        h = {"Content-Type": "application/json"} if body is not None else {}
        if method != "GET": h["X-CSRF-Token"] = self.csrf
        try:
            with self.open(urllib.request.Request(B + path, None if body is None else json.dumps(body).encode(), h, method=method), timeout=60) as r: return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try: return e.code, json.loads(e.read() or b"{}")
            except ValueError: return e.code, {}
    def sign_in(self, name, pw):
        s, d = self.call("POST", "/api/login", {"username": name, "password": pw}); self.csrf = d.get("csrf", ""); return s
for _ in range(80):
    try:
        if urllib.request.urlopen(B + "/readyz", timeout=2).status == 200: break
    except Exception: time.sleep(0.25)
else: sys.exit("the test server did not start: " + open(here / "server.log").read()[-400:])
admin, viewer = Browser(), Browser()
check("both test accounts sign in", (admin.sign_in("t-admin", ADMIN_PW), viewer.sign_in("t-viewer", VIEW_PW)), (200, 200))
check("nobody signed in is refused the feed list", Browser().call("GET", "/api/feeds")[0], 401)
s, d = viewer.call("GET", "/api/feeds"); by = {f["id"]: f for f in d.get("feeds", [])}
check("a viewer reads the feed list: every feed, in order, with how it runs", (s, list(by)[:3], by["nws"]["mode"], by["scores"]["mode"], d["schedule"]["enabled"]), (200, ["shapes", "spend", "suppliers"], "poll", "derived", ["scores"]))
check("on this server the pollers are off and only the scores are refreshed: each feed says so", (by["nws"]["state"], by["spend"]["state"], by["spend"]["next_why"], by["scores"]["runs_here"]), ("off", "off", "not run on this server", True))
check("each feed carries what it is: publisher, terms, pages, what it holds", (by["nws"]["publisher"], bool(by["nws"]["terms"]), by["nws"]["pages"][0]["url"], by["spend"]["held"]["rows"] > 1000), ("National Weather Service", True, "https://www.weather.gov/alerts", True))
check("a viewer may not run, pause or resume a feed", [viewer.call("POST", f"/api/feeds/scores/{a}")[0] for a in ("run", "pause", "resume")], [403, 403, 403])
check("an unknown feed is 404 for a read and for a change", (viewer.call("GET", "/api/feeds/nope/runs")[0], admin.call("POST", "/api/feeds/nope/run")[0]), (404, 404))
check("a feed this server does not run cannot be asked for", (admin.call("POST", "/api/feeds/spend/run")[0], admin.call("POST", "/api/feeds/nws/run")[0]), (409, 409))
s, d = admin.call("POST", "/api/feeds/scores/run")
check("an admin asks for the scores now: accepted", (s, d.get("queued")), (202, True))
for _ in range(80):
    s, d = admin.call("GET", "/api/feeds/scores/runs")
    if d.get("runs") and d["runs"][0]["kind"] == "manual" and d["runs"][0]["outcome"] != "running": break
    time.sleep(0.25)
r = d["runs"][0]
check("the run is in the record, as asked for by an admin and with no name", (r["kind"], r["outcome"] in ("ok", "unchanged"), r["note"].startswith("asked for by an admin"), "t-admin" in json.dumps(d)), ("manual", True, True, False))
s, d = admin.call("POST", "/api/feeds/scores/run")
check("asked again at once: too soon, and the answer says when it may run", (s, "Too soon after the last run" in d.get("detail", "")), (429, True))
check("pause, pause again, and the list shows it", (admin.call("POST", "/api/feeds/scores/pause")[1], admin.call("POST", "/api/feeds/scores/pause")[1]["changed"], {f["id"]: f for f in viewer.call("GET", "/api/feeds")[1]["feeds"]}["scores"]["state"]),
      ({"ok": True, "feed": "scores", "paused": True, "changed": True}, False, "paused"))
check("a paused feed cannot be run; resumed, it can be read as before", (admin.call("POST", "/api/feeds/scores/run")[0], admin.call("POST", "/api/feeds/scores/resume")[1]["paused"]), (409, False))
s, d = admin.call("GET", "/api/audit")
acts = [e.get("action") for e in (d.get("log") or d.get("entries") or d if isinstance(d, list) else d.get("log") or d.get("entries") or [])]
check("each of the admin's requests is in the audit log, where names belong", [a for a in acts if str(a).startswith("feed_")][:3] and sorted(set(a for a in acts if str(a).startswith("feed_"))), ["feed_paused", "feed_resumed", "feed_run_requested"])
check("the feed page is served", urllib.request.urlopen(B + "/feeds", timeout=5).status, 200)
s, d = viewer.call("GET", "/api/alerts?scope=all")
check("the alert list carries the feeds in trouble for the dashboard's strip", (s, isinstance(d.get("feed_problems"), list)), (200, True))
stop()

print(f"runs: all {n_checks} checks passed" if not fails else f"runs: {len(fails)} of {n_checks} checks failed")
sys.exit(1 if fails else 0)
