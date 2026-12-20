"""DIB-Watch server: API, sign-in, alert poller, alert stream and the static dashboard.

Run:  .venv/bin/uvicorn dibwatch.app:app --host 127.0.0.1 --port 8600
One process only: it owns the DuckDB file and keeps the alert stream and sign-in throttle in memory.
"""
import asyncio, collections, contextlib, datetime, json, os, signal, threading, time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from . import alerts as A, ask as Q, auth as U, config as C, marks, news as N, runs as R, seed, situations as SIT
from .db import close, connect, get_meta, lockdown, q, set_meta, tables
from .feeds import discover

FEEDS = {m.NAME: m for m in discover()}   # imported before the database is opened, so each feed's own tables are declared

ready = False
@contextlib.asynccontextmanager
async def lifespan(_):
    global ready
    connect()
    have = {r["table_name"] for r in q("SELECT table_name FROM information_schema.tables")}
    if not seed.SEEDED <= have:   # a seed that never ran, or stopped part way
        raise RuntimeError("No seeded data, or the seed job did not finish. Run: .venv/bin/python -m dibwatch.seed")
    U.init(); await asyncio.to_thread(U.nobody)   # the stand-in hash is made now, so the first unknown username takes no longer than any other
    await asyncio.to_thread(A.migrate)   # a database from before alerts had a history is brought up to date in place
    cut = await asyncio.to_thread(R.recover)   # a run still marked as running was cut short when the process stopped; the scheduler runs that feed again
    if cut: print(f"{cut} feed runs were cut short when the server last stopped; marked interrupted", flush=True)
    import glob   # what a step cut short may have left on the data volume: db.bulk()'s temporary CSV files
    for f in glob.glob(str(C.DATA / "tmp*.csv")):
        with contextlib.suppress(OSError): os.unlink(f)
    lockdown()
    tasks = [asyncio.create_task(poller(p)) for p in POLLERS.values() if p["on"]]
    tasks.append(asyncio.create_task(scheduler()))   # the feeds that are not polled: refreshed on their own intervals, one at a time (dibwatch/runs.py)
    # The server waits for open responses before it runs the shutdown half of this function, and an alert stream never
    # ends by itself. So end the streams as soon as the stop signal arrives, then hand the signal on to the server.
    loop = asyncio.get_running_loop()
    def ending(previous):
        def handle(sig, frame):
            loop.call_soon_threadsafe(broadcast, None)
            if callable(previous): previous(sig, frame)
        return handle
    for sig in (signal.SIGTERM, signal.SIGINT):
        try: signal.signal(sig, ending(signal.getsignal(sig)))
        except ValueError: pass   # not the main thread (a test harness): the shutdown limit covers it
    ready = True
    yield
    ready = False
    for t in tasks: t.cancel()
    broadcast(None)   # end any alert stream that is still open
    await asyncio.to_thread(close)   # waits for a write in progress, then writes the DuckDB log into the main file
app = FastAPI(title="DIB-Watch", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)   # no API explorer: it would be a page anyone could open without signing in
clients = set()

def broadcast(msg):
    """Tell every open dashboard to refresh. Call it from the event loop only (the queues are not thread-safe)."""
    for qu in list(clients):
        try: qu.put_nowait(msg)
        except asyncio.QueueFull: pass   # a reader that has stopped reading; its next refresh catches it up

# ---------- who may call what ----------
def same_site(request: Request):
    """Refuse a change sent by some other web page the viewer happens to have open: a browser names the page it came
    from in Origin, and that must be this dashboard. The session cookie is SameSite=Strict and every change also needs
    the CSRF header, so this is the third check, not the only one."""
    origin = request.headers.get("origin")
    if origin is None: return   # not a browser page: command-line clients send none, and the CSRF header still applies
    here = {request.headers.get("host", ""), request.headers.get("x-forwarded-host", "")} - {""}
    o = urlsplit(origin)
    if o.scheme not in ("http", "https") or not o.netloc or o.netloc not in here:   # "null" (a sandboxed frame) has no host and is refused
        raise HTTPException(403, "Request came from another site.")
READ = [Depends(U.active)]                                    # any signed-in account
CHANGE = [Depends(same_site), Depends(U.csrf)]                # added to every route that changes something or spends model time
ANALYST = CHANGE + [Depends(U.role("analyst"))]
ADMIN = CHANGE + [Depends(U.role("admin"))]

@app.exception_handler(U.Refused)
async def refused(request, e): return JSONResponse({"detail": str(e)}, status_code=e.status)

# ---------- headers and request size, as plain ASGI so the two streaming routes are left alone ----------
CSP = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
HEADERS = {"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin",
           "Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Resource-Policy": "same-origin", "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()"}
MAX_BODY = 64 * 1024   # the largest honest request is a question with three earlier answers

class TooLarge(Exception): pass

class Hardening:
    def __init__(self, inner): self.inner = inner
    async def __call__(self, scope, receive, send):
        if scope["type"] != "http": return await self.inner(scope, receive, send)
        hsts = os.environ.get("DIB_HSTS") == "1"   # off by default: the rule binds the whole host name, every port, so it is the TLS proxy's call
        seen, started, over = 0, False, False
        async def body():   # count what actually arrives, so a request that hides its length is held to the same limit
            nonlocal seen, over
            msg = await receive()
            if msg["type"] == "http.request":
                seen += len(msg.get("body") or b"")
                if seen > MAX_BODY: over = True; raise TooLarge()
            return msg
        async def out(msg):
            nonlocal started
            if msg["type"] == "http.response.start":
                started = True
                if over: msg["status"] = 413   # the framework turns the stopped read into its own error; say what really happened
                h = MutableHeaders(scope=msg)
                for k, v in HEADERS.items(): h.setdefault(k, v)
                if scope["path"].startswith("/api/"): h["Cache-Control"] = "no-store"
                if hsts: h.setdefault("Strict-Transport-Security", "max-age=31536000")
            await send(msg)
        try: await self.inner(scope, body, out)
        except TooLarge:
            if not started:
                await send({"type": "http.response.start", "status": 413, "headers": [(b"content-type", b"text/plain"), (b"connection", b"close"), (b"cache-control", b"no-store")]
                            + [(k.lower().encode(), v.encode()) for k, v in HEADERS.items()]})
                await send({"type": "http.response.body", "body": b"Request too large."})
app.add_middleware(Hardening)

# ---------- pollers ----------
# Each runs in a worker thread after the engine is locked, so it may write tables but the engine itself reads no file.
# A poller that fails says so in its status (shown by /api/alerts) and tries again at its next turn. The time of the
# last success and of the last failure, with its reason, are kept in the database, so they are still on the page after
# a restart. A failed poll ends no alert: what the source said last stays until it answers again.
def stamp(t=None): return (t or C.utcnow()).strftime("%Y-%m-%d %H:%M UTC")

def _on(name):
    """DIB_POLLERS=none turns every poller off (a test server); a list of names keeps only those."""
    want = os.environ.get("DIB_POLLERS", "").strip().lower()
    return want != "none" and (not want or name in [x.strip() for x in want.split(",")])

def feed_job(feed):
    """One pass of a feed module: poll the source, then let the feed propose its alerts."""
    def job():
        new = feed.poll() or []
        if hasattr(feed, "evaluate"):
            r = A.evaluate_feed(feed); new = r["new"]
        return dict(feed.counts() if hasattr(feed, "counts") else {}, alerts_new=len(new)), new, get_meta(f"{feed.NAME}:poll_warning") or None   # alerts_new: what the run record counts as new (runs.record_poll)
    return job

def news_job():
    new = N.cycle()
    return {"behind": N.STATUS["behind"], "alerts_new": len(new)}, new, N.STATUS["error"]   # the model not sorting headlines is a part failure: the files were still read

SPACED = 6 * 3600   # a poller this slow or slower does not run at once on a restart: see _first_wait()
POLLERS = {}
def add_poller(name, label, note, job, every):
    POLLERS[name] = {"name": name, "label": label, "note": note, "job": job, "every_seconds": every, "on": _on(name), "last_run": None, "last_ok": None, "error": None, "warning": None, "runs": 0, "counts": {}}
for _f in FEEDS.values():
    if hasattr(_f, "poll") and _f.NAME == "nws": add_poller(_f.NAME, _f.LABEL, _f.NOTE, feed_job(_f), _f.POLL_SECONDS)
add_poller("news", "GDELT news files", "The news articles GDELT has read, published every 15 minutes; headlines are sorted by the language model.", news_job, C.NEWS_POLL_SECONDS)
for _f in FEEDS.values():
    if hasattr(_f, "poll") and _f.NAME != "nws": add_poller(_f.NAME, _f.LABEL, _f.NOTE, feed_job(_f), _f.POLL_SECONDS)

def note_failure(name, error):
    """Keep a poller's last failure in the database, so it is still on the page after a restart."""
    set_meta(f"app:poll_failed:{name}", stamp()); set_meta(f"app:poll_error:{name}", error)

STALE_AFTER = 3   # a feed whose last success is older than this many of its own intervals is shown as stale
def _age(text):
    """Seconds since a stored time, 'YYYY-MM-DD HH:MM UTC'; None when there is none."""
    try: return (C.utcnow() - datetime.datetime.strptime(str(text)[:16], "%Y-%m-%d %H:%M")).total_seconds()
    except (TypeError, ValueError): return None

# Sources read once by the seed job and not polled: label, the seed step that reads it, a standing note.
SEEDED_ROWS = (("usaspending", "USAspending contract totals", "spend", "County totals, suppliers and awards; read by the seed job, and once per county when it is first opened."),
               ("datacommons", "Data Commons workforce figures", "dc", "Read by the seed job, and once per county when it is first opened."),
               ("fema", "FEMA disaster declarations", "fema", "Read by the seed job."))

def feed_counts(name):
    """A feed's own counts as it last stored them, for the time between a restart and the first pass."""
    f = FEEDS.get(name)
    try: return f.counts() if f and hasattr(f, "counts") else {}
    except Exception: return {}

def feed_status():
    """One line per outside source: when it last answered, when it last failed and why.
    state: 'failing' when the last failure is newer than the last success; 'off' when its poller is not running on this
    server; 'stale' when the last success is older than STALE_AFTER of its intervals; 'seeded' for a source the seed job
    reads once; otherwise 'ok'. warning is a part failure the last pass survived."""
    m = {r["key"]: r["value"] for r in q("SELECT key, value FROM meta WHERE key LIKE 'app:poll%' OR key LIKE 'seeded:%' OR key = 'seeded_at'")}
    rows = []; stop = R.paused()   # paused by an admin on the feed page: not polled until resumed
    for name, p in POLLERS.items():
        ok, bad = m.get(f"app:polled:{name}") or m.get(f"seeded:{name}"), m.get(f"app:poll_failed:{name}")
        failing = bool(bad) and (not ok or bad[:16] > ok[:16]); age = _age(ok)
        rows.append({"id": name, "label": p["label"], "note": p["note"], "last_success": ok, "last_failure": bad, "error": m.get(f"app:poll_error:{name}") if bad else None,
                     "warning": p["warning"], "polling": p["on"], "every_seconds": p["every_seconds"], "counts": p["counts"] or feed_counts(name),
                     "state": "off" if not p["on"] else "paused" if name in stop else "failing" if failing else "stale" if age is None or age > STALE_AFTER * p["every_seconds"] + 600 else "ok"})
    for name, label, step, note in SEEDED_ROWS:
        rows.append({"id": name, "label": label, "note": note, "last_success": m.get(f"seeded:{step}") or m.get("seeded_at"), "last_failure": None, "error": None, "warning": None,
                     "polling": False, "every_seconds": None, "counts": {}, "state": "seeded"})
    for f in FEEDS.values():   # a feed with a seed step and no poller: second-tier data and the like
        if f.NAME in POLLERS or not hasattr(f, "seed"): continue
        own = f.summary() if hasattr(f, "summary") else {}   # a feed that records its own loads says when the last one worked and failed
        done = m.get(f"seeded:{f.NAME}") or (own.get("last_success") if own.get("loaded") else None)
        rows.append({"id": f.NAME, "label": f.LABEL, "note": f.NOTE, "last_success": done, "last_failure": own.get("last_failure"), "error": own.get("error"), "warning": None, "polling": False, "every_seconds": None,
                     "counts": f.counts() if hasattr(f, "counts") and done else {}, "state": "failing" if own.get("state") == "failing" else "seeded" if done else "absent"})
    return rows

def poll_view():
    """The Weather Service poller in the shape older clients read."""
    p = POLLERS["nws"]
    return {"last": p["last_ok"], "warnings": p["counts"].get("warnings", 0), "error": p["error"], "polls": p["runs"]}

def _first_wait(p):
    """A feed polled every six hours or less often waits until its interval has passed since it last ran, so a restart does not ask the source again."""
    if p["every_seconds"] < SPACED: return 0
    age = _age(get_meta(f"app:polled:{p['name']}") or get_meta(f"seeded:{p['name']}"))
    return 0 if age is None else max(0, p["every_seconds"] - age)

# Where the waiting happens. A poll waits on an outside service, now and then for minutes. The event loop's default
# pool, which asyncio.to_thread() uses, has only (CPUs + 4) threads: six on a two-CPU pod. So the pollers get threads
# of their own, one each: a source that hangs holds its own poller's thread and nothing else, and the default pool is
# left to short local work (an acknowledgement, a replay, the audit log, the session check of an open stream).
# Questions wait on the model server and have their own small pool for the same reason (ASK_POOL, further down).
POLL_POOL = ThreadPoolExecutor(max(1, len(POLLERS)), thread_name_prefix="poll")
def in_poll_pool(fn, *args):
    """Run fn(*args) on the pollers' threads; awaitable."""
    return asyncio.get_running_loop().run_in_executor(POLL_POOL, fn, *args)

for _p in POLLERS.values(): _p.update(running=False, requested=False, next_at=None, started_at=None, wake=None)   # what the feed page and its controls need (GET /api/feeds)

async def nap(p, seconds):
    """Wait for the poller's next pass, or until an admin's run now or resume wakes it."""
    p["next_at"] = C.utcnow() + datetime.timedelta(seconds=max(0, seconds)); p["wake"].clear()
    try: await asyncio.wait_for(p["wake"].wait(), timeout=max(0, seconds))
    except asyncio.TimeoutError: pass

async def poller(p):
    """One feed's loop. Everything it does off the event loop runs on the pollers' own threads (POLL_POOL), never on the
    default pool. Each pass is one row in feed_runs (dibwatch/runs.py). A paused feed waits until it is resumed; an
    admin's run now wakes it at once (the route has already held the feed's least gap between two requests)."""
    p["wake"] = asyncio.Event()
    await nap(p, await in_poll_pool(_first_wait, p))
    while True:
        new, changed, began = [], [], C.utcnow()
        try: stopped = p["name"] in await in_poll_pool(R.paused)
        except Exception: stopped = False
        if stopped:
            p["next_at"] = None; p["requested"] = False; p["wake"].clear(); await p["wake"].wait(); continue
        if not p["requested"] and p["started_at"]:   # woken by a resume: the interval still counts from the last pass, so pause and resume cannot be used to ask the source sooner
            left = p["every_seconds"] - (C.utcnow() - p["started_at"]).total_seconds()
            if left > 1 and not (p["name"] == "news" and N.STATUS["behind"]): await nap(p, left); continue
        kind = "manual" if p["requested"] else "poll"
        p.update(running=True, requested=False, next_at=None, started_at=began)
        try:
            counts, new, warning = await in_poll_pool(R.record_poll, p["name"], kind, p["job"])
            p.update(last_ok=stamp(), error=None, warning=warning and str(warning)[:300], counts=counts)
            await in_poll_pool(set_meta, f"app:polled:{p['name']}", p["last_ok"])
        except Exception as e:  # keep polling; the dashboard shows the error, and the failure is kept (feed_status)
            p["error"] = f"{type(e).__name__}: {str(e)[:300]}"
            with contextlib.suppress(Exception): await in_poll_pool(note_failure, p["name"], p["error"])
        finally: p["running"] = False
        with contextlib.suppress(Exception): changed = await in_poll_pool(A.changed_since, began)   # alerts raised or reopened by this pass
        p["last_run"] = stamp(); p["runs"] += 1
        if new or changed or p["name"] == "nws" or p["error"]: broadcast({"type": "refresh", "new": new, "changed": changed})
        await nap(p, 2 if p["name"] == "news" and N.STATUS["behind"] else p["every_seconds"])

# ---------- the scheduled feeds: refreshed inside this process, one at a time ----------
# DuckDB lets one process write, so the feeds that are not polled (spending, suppliers, workforce figures, disaster
# declarations, the second tier, and the scores worked out from them) are refreshed here and not by a seed command run
# beside the server. They run on one thread of their own, one step at a time, each paced as its source needs, so a
# long refresh holds that thread and nothing else: the pollers keep their own threads and requests their pool. A step
# writes the way readers can live with: each table it replaces is swapped in one transaction from a loading table
# (seed.replace, db.staged), so a reader sees the old rows or the new. A step cut short by a restart is marked
# interrupted at the next start and run again after START_DELAY.
#   DIB_SCHEDULE   a comma list of the feeds refreshed on a schedule (spend,suppliers,dc,fema,scores,subawards);
#                  default all of them, "none" for none. A test server started with DIB_POLLERS=none refreshes
#                  nothing either unless this names what it should.
def _scheduled_on(name):
    want = os.environ.get("DIB_SCHEDULE", "").strip().lower()
    if want == "none" or (not want and os.environ.get("DIB_POLLERS", "").strip().lower() == "none"): return False
    return not want or name in [x.strip() for x in want.split(",")]

SCHEDULE_POOL = ThreadPoolExecutor(1, thread_name_prefix="schedule")   # one step at a time
SCHED = {"enabled": {n for n in R.scheduled() if _scheduled_on(n)}, "queue": [], "running": None, "wake": None, "since": None, "pruned": 0.0}

def in_schedule_pool(fn, *args): return asyncio.get_running_loop().run_in_executor(SCHEDULE_POOL, fn, *args)

async def scheduler():
    """Pick the next feed that is due (runs.pick) or asked for, run it, look again. Waits START_DELAY after start-up
    before its first pick of its own, so start-up and the first polls come first; a run asked for by an admin does not wait."""
    SCHED["wake"] = asyncio.Event(); SCHED["since"] = time.time()
    while True:
        job = SCHED["queue"].pop(0) if SCHED["queue"] else None
        if job is None and time.time() - SCHED["since"] >= R.START_DELAY and SCHED["enabled"]:
            try:
                got = await in_schedule_pool(R.pick, sorted(SCHED["enabled"]))
                if got: job = (got[0], "scheduled", got[1])
            except Exception as e: print(f"scheduler: could not pick: {type(e).__name__}: {str(e)[:200]}", flush=True)
        if job:
            name, kind, why = job; SCHED["running"] = name
            try: await in_schedule_pool(R.run_step, name, kind, why)
            except Exception as e: print(f"scheduler: {name}: {type(e).__name__}: {str(e)[:200]}", flush=True)   # run_step records the step's own failure; this is the record itself failing
            finally: SCHED["running"] = None
            broadcast({"type": "refresh", "new": [], "feed": name})
            continue   # look again at once: a derived step may now be due (the scores after the spending)
        if time.time() - SCHED["pruned"] > 3600:
            SCHED["pruned"] = time.time()
            with contextlib.suppress(Exception): await in_schedule_pool(R.prune)
        SCHED["wake"].clear()
        with contextlib.suppress(asyncio.TimeoutError): await asyncio.wait_for(SCHED["wake"].wait(), timeout=60)

# ---------- the feed page: every feed, its runs, and an admin's controls (dibwatch/runs.py) ----------
def feed_of(feed):
    """A feed id from the request, checked against the fixed list of feeds; 404 for anything else."""
    if feed not in R.catalog(): raise HTTPException(404, "Unknown feed")
    return feed

def feeds_running():
    running = {n for n, p in POLLERS.items() if p["running"]} | ({SCHED["running"]} if SCHED["running"] else set())
    queued = {n for n, p in POLLERS.items() if p["requested"]} | {j[0] for j in SCHED["queue"]}
    return running, queued

@app.get("/api/feeds", dependencies=READ)
def feeds_list():
    """Every feed: what it is, how it runs, its last runs, when it runs next, what it holds and how new its newest record is."""
    running, queued = feeds_running()
    rows = R.overview(on={n: p["on"] for n, p in POLLERS.items()}, running=running, queued=queued, next_poll={n: p["next_at"] for n, p in POLLERS.items()}, schedule_on=SCHED["enabled"])
    return {"feeds": rows, "now": R.stamp(C.utcnow()), "outcomes": list(R.OUTCOMES), "kinds": list(R.KINDS),
            "schedule": {"running": SCHED["running"], "queued": [j[0] for j in SCHED["queue"]], "enabled": sorted(SCHED["enabled"]), "start_delay_seconds": R.START_DELAY, "retry_seconds": R.RETRY, "one_at_a_time": True},
            "keep": {"days": R.KEEP_DAYS, "each": R.KEEP_EACH}, "stale_after": R.STALE_AFTER,
            "note": "One row per feed. A poller is asked on its own interval; a scheduled feed is refreshed by this server on its own interval, one at a time; "
                    "a derived step reads only tables already held and runs after a feed it reads has changed. Times are UTC."}

@app.get("/api/feeds/{feed}/runs", dependencies=READ)
def feed_runs(feed: str, limit: int = Query(100, ge=1, le=500), before: int = Query(None, ge=1)):
    """One feed's runs, newest first. before: a run_id, for the page before it."""
    name = feed_of(feed)
    rows = R.history(name, limit + 1, before)
    return {"feed": name, "title": R.catalog()[name]["title"], "runs": rows[:limit], "more": len(rows) > limit}

@app.post("/api/feeds/{feed}/run", dependencies=ADMIN)
async def feed_run_now(feed: str, request: Request, u: dict = Depends(U.active)):
    """Run one feed now: a poller's next pass at once, or a scheduled feed next in the queue. Refused while the feed is
    paused, running or queued, and before its least gap since its last run (runs.too_soon) has passed."""
    name = feed_of(feed); f = R.catalog()[name]
    if name in await asyncio.to_thread(R.paused): raise HTTPException(409, "The feed is paused. Resume it first.")
    running, queued = feeds_running()
    if name in running or name in queued: raise HTTPException(409, "A run of this feed is already going or waiting.")
    if f["mode"] == "poll" and not POLLERS[name]["on"]: raise HTTPException(409, "This feed is not polled on this server (left out by DIB_POLLERS).")
    if f["mode"] != "poll" and name not in SCHED["enabled"]: raise HTTPException(409, "This feed is not refreshed on this server (left out by DIB_SCHEDULE, or a test server).")
    soon = await asyncio.to_thread(R.too_soon, name)
    if soon:
        g = f["min_gap_seconds"]; every_text = "a minute" if g <= 60 else "an hour" if g == 3600 else f"every {g // 3600} hours" if g >= 7200 else f"every {g // 60} minutes"
        raise HTTPException(429, f"Too soon after the last run: this feed runs at most once {every_text} when asked by hand. It can run again at {soon:%Y-%m-%d %H:%M} UTC.")
    if f["mode"] == "poll":
        p = POLLERS[name]; p["requested"] = True
        if p["wake"] is not None: p["wake"].set()
    else:
        SCHED["queue"].append((name, "manual", "asked for by an admin"))
        if SCHED["wake"] is not None: SCHED["wake"].set()
    await asyncio.to_thread(U.audit, u["username"], "feed_run_requested", name, U.client_ip(request))
    return JSONResponse({"ok": True, "feed": name, "queued": True, "mode": f["mode"]}, status_code=202)

async def _pause(feed, on, request, u):
    name = feed_of(feed)
    if (name in await asyncio.to_thread(R.paused)) == on: return {"ok": True, "feed": name, "paused": on, "changed": False}
    await asyncio.to_thread(R.set_paused, name, on)
    if not on:   # wake it: a poller then waits out what is left of its interval, the scheduler looks at what is due
        p = POLLERS.get(name)
        if p and p["wake"] is not None: p["wake"].set()
        if SCHED["wake"] is not None: SCHED["wake"].set()
    else: SCHED["queue"][:] = [j for j in SCHED["queue"] if j[0] != name]
    await asyncio.to_thread(U.audit, u["username"], "feed_paused" if on else "feed_resumed", name, U.client_ip(request))
    broadcast({"type": "refresh", "new": []})
    return {"ok": True, "feed": name, "paused": on, "changed": True}

@app.post("/api/feeds/{feed}/pause", dependencies=ADMIN)
async def feed_pause(feed: str, request: Request, u: dict = Depends(U.active)):
    """Stop polling or refreshing a feed until it is resumed. A run already going finishes."""
    return await _pause(feed, True, request, u)

@app.post("/api/feeds/{feed}/resume", dependencies=ADMIN)
async def feed_resume(feed: str, request: Request, u: dict = Depends(U.active)):
    return await _pause(feed, False, request, u)

# ---------- health, for a process supervisor or Kubernetes; no sign-in and nothing worth hiding ----------
@app.get("/healthz")
def healthz(): return {"ok": True}

@app.get("/readyz")
def readyz():
    if not ready: raise HTTPException(503, "starting")
    q("SELECT 1"); return {"ok": True}

# ---------- sign-in and accounts ----------
@app.post("/api/login", dependencies=[Depends(same_site)])
def login(request: Request, body: dict = Body(...)):
    token, u = U.sign_in(body.get("username"), body.get("password"), U.client_ip(request))
    r = JSONResponse(me_view(u)); U.set_cookie(r, request, token); return r

@app.post("/api/logout", dependencies=CHANGE)
def logout(request: Request, u: dict = Depends(U.user)):
    U.sign_out(U.token_of(request)); U.audit(u["username"], "sign_out", "", U.client_ip(request))
    r = JSONResponse({"ok": True}); U.clear_cookie(r, request); return r

def me_view(u): return {k: u[k] for k in ("username", "name", "role", "must_change", "prefs", "csrf")}

@app.get("/api/me")
def me(u: dict = Depends(U.user)): return me_view(u)

@app.post("/api/password", dependencies=CHANGE)
def password(request: Request, body: dict = Body(...), u: dict = Depends(U.user)):
    U.change_password(u, body.get("current"), body.get("new"), U.token_of(request))
    U.audit(u["username"], "password_changed", "", U.client_ip(request)); return {"ok": True}

@app.put("/api/prefs", dependencies=CHANGE)
def prefs(body: dict = Body(...), u: dict = Depends(U.active)): return U.set_prefs(u["id"], body)

@app.get("/api/users", dependencies=[Depends(U.role("admin"))])
def users(): return {"users": U.list_users(), "roles": U.ROLES}

@app.post("/api/users", dependencies=ADMIN)
def user_add(request: Request, body: dict = Body(...), u: dict = Depends(U.active)):
    pw = U.create_user(body.get("username"), body.get("name"), body.get("role") or "viewer")
    name = str(body.get("username")).strip().lower()
    U.audit(u["username"], "account_created", f"{name} as {body.get('role') or 'viewer'}", U.client_ip(request))
    return {"username": name, "one_time_password": pw}

@app.patch("/api/users/{user_id}", dependencies=ADMIN)
def user_change(user_id: int, request: Request, body: dict = Body(...), u: dict = Depends(U.active)):
    change = {k: body[k] for k in ("role", "disabled", "name") if body.get(k) is not None}
    if not change: raise HTTPException(400, "Nothing to change.")
    out = U.update_user(user_id, u["id"], **change)
    U.audit(u["username"], "account_changed", f"{out['username']}: " + ", ".join(f"{k}={v}" for k, v in change.items()), U.client_ip(request)); return out

@app.post("/api/users/{user_id}/reset", dependencies=ADMIN)
def user_reset(user_id: int, request: Request, u: dict = Depends(U.active)):
    name = U.get_user(user_id)["username"]; pw = U.reset_password(user_id, u["id"])
    U.audit(u["username"], "password_reset", name, U.client_ip(request)); return {"username": name, "one_time_password": pw}

@app.delete("/api/users/{user_id}", dependencies=ADMIN)
def user_delete(user_id: int, request: Request, u: dict = Depends(U.active)):
    gone = U.delete_user(user_id, u["id"]); marks.forget(gone["username"]); U.audit(u["username"], "account_deleted", gone["username"], U.client_ip(request)); return {"ok": True}

@app.get("/api/audit", dependencies=[Depends(U.role("admin"))])
def audit(limit: int = 200): return {"entries": U.audit_log(limit)}

# ---------- data ----------

def scope_of(view): return "all" if view == "all" else "focus"

def view_totals():
    """Per view: national total, counties with spend, and counties above the warning floor."""
    return {r["sector"]: r for t in ("all_spend", "county_spend") for r in
            q(f"SELECT sector, sum(amount) FILTER (WHERE amount>0) total, count(*) FILTER (WHERE amount>0) n, count(*) FILTER (WHERE amount>=?) tracked FROM {t} GROUP BY 1", [C.SPEND_FLOOR])}

def meta_dict():
    m = {r["key"]: r["value"] for r in q("SELECT * FROM meta")}
    tot = view_totals()
    replays = []
    for ev in C.REPLAY_EVENTS:
        p = C.REPLAY / f"{ev['id']}.json"
        if p.exists(): replays.append({"id": ev["id"], "label": ev["label"], "valid": ev["valid"], "kind": ev.get("kind", "weather")})
    # "sectors" lists every view that has data, the All DIB view first
    return {"sectors": [dict(s, total=tot[s["id"]]["total"], counties=tot[s["id"]]["n"], tracked=tot[s["id"]]["tracked"], full_at=s.get("full_at", C.FULL_AT)) for s in C.VIEWS if s["id"] in tot],
            "window": C.WINDOW_LABEL, "weights": C.WEIGHTS, "spend_floor": C.SPEND_FLOOR, "seeded_at": m.get("seeded_at"), "fema_note": m.get("fema_note"),
            "replays": replays, "poll": poll_view(), "poll_seconds": C.POLL_SECONDS, "ongoing_days": C.ALERT_ONGOING_DAYS, "late_days": C.ALERT_LATE_DAYS,
            "suppliers_tracked": q("SELECT count(DISTINCT recipient) n FROM suppliers")[0]["n"],
            "monitored_total": q("SELECT sum(amount) t FROM county_spend WHERE amount>0")[0]["t"],
            "focus_tracked": len(A.monitored())}

@app.get("/api/meta", dependencies=READ)
def meta(): return meta_dict()

@app.get("/api/sector/{sid}", dependencies=READ)
def sector(sid: str):
    t = tables(sid)
    return q(f"""SELECT p.fips, coalesce(c.name, p.usa_name) AS name, c.state, c.lon, c.lat, p.amount, p.share, p.rank, k.concentration, k.workforce, k.hazard, k.n_disasters,
                       s.recipient AS top_supplier, s.share_of_county AS top_supplier_share
                FROM {t['spend']} p JOIN {t['scores']} k USING (sector, fips) JOIN counties c USING (fips)
                LEFT JOIN (SELECT sector, fips, arg_max(recipient, amount) recipient, max(share_of_county) share_of_county FROM {t['suppliers']} GROUP BY 1, 2) s USING (sector, fips)
                WHERE p.sector = ? AND p.amount > 0 ORDER BY p.rank""", [sid])

def volcano_rows(fips):
    """Volcano notices in force that are tied to a county, whatever their level: yellow raises no alert but belongs on the county's panel."""
    f = FEEDS.get("volcanoes")
    if not f: return []
    out = []
    for r in f.in_force(fips):
        c = next(c for c in r["counties"] if c["fips"] == fips)
        out.append({"volcano": r["volcano"], "kind": r["kind"], "level": r["level"], "raw_level": r["raw_level"], "source": r["source"], "sent": r["sent"], "url": r["url"], "km": c["km"], "basis": c["basis"]})
    return out

def notice_rows(fips):
    """Earthquakes and tsunami messages in force that are tied to a county, whatever their level: one below the level
    that raises an alert still belongs on the county's panel."""
    out = []
    f = FEEDS.get("earthquakes")
    for r in (f.in_force(fips) if f else []):
        c = next(c for c in r["counties"] if c["fips"] == fips)
        out.append({"kind": "earthquake", "title": r["title"], "level": r["level"], "raw_level": r["raw_level"] or r.get("level_basis"), "source": r["source"], "time": r["origin_time"], "url": r["url"],
                    "how": f"{round(c['km'])} km" if c.get("km") is not None else None, "basis": c["basis"]})
    f = FEEDS.get("cyclones")
    for r in (f.in_force(fips) if f else []):
        c = next(c for c in r["counties"] if c["fips"] == fips)
        out.append({"kind": "cyclone", "title": f"{r['title']}, advisory {r['advisory']}", "level": c["level"], "raw_level": f"{c['wind_kt']} kt forecast at closest approach" if c.get("wind_kt") is not None else None, "source": r["source"],
                    "time": r["issued"], "url": r.get("url"), "how": f"{round(c['km'])} km from the track" if c.get("km") is not None else None, "basis": c["basis"]})
    f = FEEDS.get("tsunami")
    for r in (f.in_force(fips=fips) if f else []):
        c = next(c for c in r["counties"] if c["fips"] == fips)
        out.append({"kind": "tsunami", "title": c.get("event") or r.get("event"), "level": c["level"], "raw_level": r.get("raw_level"), "source": r["source"], "time": r["sent"], "url": r.get("url"),
                    "how": c.get("zones"), "basis": c["basis"]})
    return out

def second_tier(fips, view="all"):
    """The county's second tier from subaward reports, in the shape the panel draws; None when that feed has not been loaded.
    In a sector view it is the part under prime awards of that sector."""
    f = FEEDS.get("subawards")
    if not f or not f.summary()["loaded"]: return None
    t = f.county(fips, view if view in {s["id"] for s in C.SECTORS} else "all", n=8)
    return {"view": t["view"], "held": t["held"], "total": t["subaward_usd"], "records": t["records"], "subrecipients": t["subrecipients"], "primes": t["primes"],
            "top": [{"recipient": s["subrecipient"], "amount": s["subaward_usd"], "primes": ", ".join(u["prime_recipient"] for u in s["under"] if u.get("prime_recipient")), "towns": s["towns"]} for s in t["top_subrecipients"]],
            "towns": [{"name": x["name"], "state": x["state"], "amount": x["subaward_usd"], "subrecipients": x["subrecipients"], "confidence": x["confidence"]} for x in t["towns"]], "towns_total": t["towns_total"],
            "performed": t.get("performed_usd"), "by_address": t.get("by_address_usd"), "period": t["period"], "caveat": t["caveat"], "note": t["note"]}

@app.get("/api/county/{fips}", dependencies=READ)
def county(fips: str, sector: str = "", u: dict = Depends(U.active)):
    co = q("SELECT * FROM counties WHERE fips=?", [fips])
    if not co: raise HTTPException(404, "Unknown county")
    part = lambda t: f"""SELECT p.sector, p.amount, p.share, p.rank, k.concentration, k.workforce, k.hazard, k.mfg_share, k.lf_change, k.n_disasters
                         FROM {t['spend']} p LEFT JOIN {t['scores']} k USING (sector, fips) WHERE p.fips=? AND p.amount>0"""
    spend = q(f"{part(tables('all'))} UNION ALL {part(tables(''))} ORDER BY amount DESC", [fips, fips])   # the All DIB row, then the sectors
    sid = sector if any(s["sector"] == sector for s in spend) else (spend[0]["sector"] if spend else "")
    t = tables(sid); notes, jobs = [], []
    if sid and not q("SELECT 1 FROM fetched WHERE sector=? AND fips=? AND kind='suppliers'", [sid, fips]):
        jobs.append(("Supplier lookup", lambda: seed.fetch_suppliers(sid, fips)))
    if not q("SELECT 1 FROM fetched WHERE fips=? AND kind='series'", [fips]):
        jobs.append(("Data Commons lookup", lambda: seed.fetch_series([fips])))
    if jobs:  # first visit to a county outside the seeded set: fetch live, then keep it
        with ThreadPoolExecutor(len(jobs)) as ex:
            for (label, _), fut in zip(jobs, [ex.submit(fn) for _, fn in jobs]):
                try: fut.result()
                except Exception as e: notes.append(f"{label} failed: {str(e)[:120]}")
    series = {}
    for r in q("SELECT variable, date, value, source, source_url FROM county_series WHERE fips=? ORDER BY variable, date", [fips]):
        s = series.setdefault(r["variable"], {"source": r["source"], "url": r["source_url"], "points": []}); s["points"].append([r["date"], r["value"]])
    return {"county": co[0], "sector": sid, "spend": spend, "notes": notes, "series": series,
            "stats": {r["variable"]: r for r in q("SELECT variable, date, value, source, source_url FROM county_stats WHERE fips=?", [fips])},
            "suppliers": q(f"SELECT recipient, uei, amount, share_of_county FROM {t['suppliers']} WHERE sector=? AND fips=? ORDER BY amount DESC", [sid, fips]),
            "awards": q(f"SELECT award_id, recipient, amount, description, start_date, end_date, internal_id FROM {t['awards']} WHERE sector=? AND fips=? ORDER BY amount DESC", [sid, fips]),
            "hazards": q("SELECT disaster_number, incident_type, declaration_type, fy, title, declared FROM hazards WHERE fips=? ORDER BY declared DESC", [fips]),
            "alerts": [a for a in A.mark(A.current(scope_of(sid)), marks.seen(u["username"])) if any(c["fips"] == fips for c in a["counties"])],   # the scope of the view actually shown
            "volcanoes": volcano_rows(fips), "notices": notice_rows(fips), "second_tier": second_tier(fips, sid)}

@app.get("/api/search", dependencies=READ)
def search(term: str = Query("", alias="q"), view: str = ""):
    term = term.strip()
    if len(term) < 2: return {"counties": [], "suppliers": [], "awards": []}
    like = f"%{term}%"; t = tables(scope_of(view))   # the All DIB view searches its own tables; every other view searches the five sectors
    return {"counties": q(f"""SELECT c.fips, c.name, c.state, sum(p.amount) total, arg_max(p.sector, p.amount) sector FROM counties c JOIN {t['spend']} p USING (fips)
                             WHERE p.amount>0 AND (c.name ILIKE ? OR c.fips = ? OR (c.name || ', ' || c.state) ILIKE ?) GROUP BY 1,2,3 ORDER BY total DESC LIMIT 6""", [like, term, like]),
            "suppliers": q(f"""SELECT s.recipient, s.fips, c.name, c.state, s.sector, s.amount FROM {t['suppliers']} s JOIN counties c USING (fips)
                              WHERE s.recipient ILIKE ? ORDER BY s.amount DESC LIMIT 8""", [like]),
            "awards": q(f"""SELECT a.award_id, a.recipient, a.description, a.fips, c.name, c.state, a.sector, a.amount FROM {t['awards']} a JOIN counties c USING (fips)
                           WHERE a.description ILIKE ? OR a.award_id ILIKE ? ORDER BY a.amount DESC LIMIT 6""", [like, like])}

@app.get("/api/ask/status", dependencies=READ)
def ask_status(): return Q.status()

ASK_PER_HOUR = int(os.environ.get("DIB_ASK_PER_HOUR") or 60)   # questions one account may ask in an hour; the model is shared
asked, asking, ASK_LOCK = collections.defaultdict(collections.deque), set(), threading.Lock()   # asking: accounts with a question being answered right now

ASK_POOL = ThreadPoolExecutor(4, thread_name_prefix="ask")   # a question holds a thread for as long as the model takes. The question module answers two at a time and
                                                             # turns a third away at once, so four threads are two at work and room for the ones being turned away;
                                                             # more than that wait their turn here, and never on the threads an acknowledgement needs.
@app.post("/api/ask", dependencies=CHANGE)
async def ask(request: Request, body: dict = Body(...), u: dict = Depends(U.active)):
    question = str(body.get("question", "")).strip()
    if len(question) < 3: raise HTTPException(400, "Ask a question")
    history = body.get("history")
    history = [h for h in history if isinstance(h, dict)] if isinstance(history, list) else []
    name = u["username"]
    with ASK_LOCK:
        mine = asked[name]
        while mine and mine[0] < time.time() - 3600: mine.popleft()
        if name in asking: raise HTTPException(429, "Your earlier question is still being answered.")
        if len(mine) >= ASK_PER_HOUR: raise HTTPException(429, f"You have asked {ASK_PER_HOUR} questions in the last hour. Try again later.")
        mine.append(time.time()); asking.add(name)
    loop, events, stop = asyncio.get_running_loop(), asyncio.Queue(), threading.Event()
    def work():   # the model loop runs in a thread and hands each event to the response
        try:
            U.audit(name, "question", question[:200], U.client_ip(request))
            for ev in Q.answer(question, history):
                loop.call_soon_threadsafe(events.put_nowait, ev)
                if stop.is_set(): break   # the browser went away: stop spending model time
        except Exception as e:   # never end an answer in silence
            print(f"ask: {type(e).__name__}: {str(e)[:200]}", flush=True)
            loop.call_soon_threadsafe(events.put_nowait, {"t": "error", "msg": "The answer stopped on an error on the server. Try again."})
        finally:
            with ASK_LOCK: asking.discard(name)   # only now may this account ask again
            loop.call_soon_threadsafe(events.put_nowait, None)
    loop.run_in_executor(ASK_POOL, work)
    async def gen():   # one JSON event per line, sent as the model works
        try:
            while True:
                ev = await events.get()
                if ev is None: break
                yield json.dumps(ev) + "\n"
        finally: stop.set()
    return StreamingResponse(gen(), media_type="application/x-ndjson", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

# Alerts are listed by change. The life of an alert (began, changed_at, quiet) is the same for everyone and comes from
# alerts.current(); what is new for the account asking comes from the time it last marked the list as seen, which is
# kept in the accounts file (marks.py) and added here by alerts.mark(). Nothing per account goes into DuckDB.
HISTORY_DAYS, HISTORY_MAX = 30, 366

@app.get("/api/alerts", dependencies=READ)
def alerts(scope: str = "focus", u: dict = Depends(U.active)):
    sc = scope_of(scope); seen_at = marks.seen(u["username"])
    live = A.mark(A.current(sc), seen_at)
    fresh = [a for a in live if not a["ongoing"]]
    return {"alerts": live, "scope": sc, "poll": poll_view(), "news": N.status(), "seen_at": seen_at, "now": C.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "ongoing_days": C.ALERT_ONGOING_DAYS, "late_days": C.ALERT_LATE_DAYS,
            "counts": {"new_or_changed": len(fresh), "new_for_you": sum(1 for a in live if a["new_for_you"]), "ongoing": len(live) - len(fresh),
                       "red_new_or_changed": sum(1 for a in fresh if a["level"] == "red" and a["status"] == "OPEN")},
            "situations": SIT.current(sc, live),   # the counties where two or more kinds of alert stand at once, from the same alerts
            "feed_status": feed_status(), "feed_problems": R.problems({n: p["on"] for n, p in POLLERS.items()}, SCHED["enabled"])}

@app.get("/api/cyclones", dependencies=READ)
def cyclones():
    """The forecast of every tropical cyclone with a current advisory, as GeoJSON: cone, track, positions and wind areas (dibwatch/feeds/cyclones.py)."""
    f = FEEDS.get("cyclones")
    return f.forecast_map() if f else {"type": "FeatureCollection", "features": []}

@app.get("/api/situations", dependencies=READ)
def situations(scope: str = "focus", u: dict = Depends(U.active)):
    """One fused picture per county where alerts of different kinds stand at once (dibwatch/situations.py has the rule)."""
    sc = scope_of(scope)
    return {"situations": SIT.current(sc, A.mark(A.current(sc), marks.seen(u["username"]))), "scope": sc, "rule": SIT.RULE}

@app.post("/api/alerts/seen", dependencies=CHANGE)
def alerts_seen(u: dict = Depends(U.active)):
    """This account has looked at the alert list: what changed before now is no longer new for it. Any role; it changes nothing anyone else sees."""
    return {"ok": True, "seen_at": marks.set_seen(u["username"], C.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"))}

@app.get("/api/alerts/history", dependencies=READ)
def alerts_history(scope: str = "focus", days: int = Query(HISTORY_DAYS, ge=1, le=HISTORY_MAX), limit: int = Query(100, ge=1, le=500)):
    return {"scope": scope_of(scope), "days": days, "changes": A.history(days=days, limit=limit, scope=scope_of(scope)), "kinds": list(A.CHANGES),
            "note": "One row per change to a live alert, newest first; ended alerts stay in the list. changed_at is the time the change counts from: "
                    "for an alert that was already running when this system first saw it, that is the condition's own start, and recorded_at is when the row was written."}

@app.post("/api/alerts/{alert_id:path}/ack", dependencies=ANALYST)
async def ack(alert_id: str, request: Request, u: dict = Depends(U.active)):
    # an alert that has ended stays ended, and the first person to acknowledge is the one recorded
    mine = await asyncio.to_thread(A.ack, alert_id, u["username"])
    if mine: await asyncio.to_thread(U.audit, u["username"], "alert_acknowledged", alert_id, U.client_ip(request))   # only an acknowledgement that happened goes in the log
    broadcast({"type": "refresh", "new": []}); return {"ok": True, "acknowledged": mine}

@app.get("/api/brief/{alert_id:path}", response_class=PlainTextResponse, dependencies=READ)
def brief(alert_id: str, scope: str = "focus"):
    if alert_id.startswith("situation:"):   # a situation's own text: what stands together over its counties
        s = next((x for x in SIT.current(scope_of(scope)) if x["id"] == alert_id), None)
        if s is None: raise HTTPException(404, "No such situation now")
        return SIT.text(s)
    b = A.brief(alert_id, scope_of(scope))
    if b is None: raise HTTPException(404, "Unknown alert")
    return b

@app.post("/api/replay/{event_id}", dependencies=ANALYST)
async def replay(event_id: str, request: Request, u: dict = Depends(U.active)):
    try: r = await asyncio.to_thread(A.start_replay, event_id)
    except (OSError, ValueError, KeyError, IndexError, TypeError) as e:   # a news replay needs the model to sort its headlines; an odd reply counts as no answer
        await asyncio.to_thread(A.clear_replay); raise HTTPException(503, f"The replay needs the model, which did not answer: {str(getattr(e, 'reason', e))[:120]}")
    if r is None: raise HTTPException(404, "Unknown replay event")
    await asyncio.to_thread(U.audit, u["username"], "replay_started", event_id, U.client_ip(request))
    r["by"] = u["username"]   # a replay is shared: everyone signed in sees it until someone clears it
    broadcast({"type": "refresh", "new": r["new"], "replay": {k: r[k] for k in ("label", "valid", "source", "kind", "by")}}); return r

@app.delete("/api/replay", dependencies=ANALYST)
async def replay_clear(request: Request, u: dict = Depends(U.active)):
    await asyncio.to_thread(A.clear_replay); await asyncio.to_thread(U.audit, u["username"], "replay_cleared", "", U.client_ip(request))
    broadcast({"type": "refresh", "new": []}); return {"ok": True}

STREAMS_EACH = 8   # open alert streams per account: a few tabs on a few machines, not hundreds
streams = collections.Counter()

@app.get("/api/stream")
async def stream(request: Request, u: dict = Depends(U.active)):
    name = u["username"]
    if streams[name] >= STREAMS_EACH: raise HTTPException(429, "Too many open dashboards for this account. Close some tabs.")
    token = U.token_of(request)
    async def gen():
        qu = asyncio.Queue(maxsize=200); clients.add(qu); streams[name] += 1   # counted here, so a stream that never starts is never counted
        try:
            yield "retry: 3000\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(qu.get(), timeout=20)
                    if msg is None: break   # the server is stopping
                    yield f"data: {json.dumps(msg)}\n\n"
                except asyncio.TimeoutError:
                    if not await asyncio.to_thread(U.session_user, token, False): break   # signed out, timed out or disabled since the stream opened
                    yield ": keepalive\n\n"
        finally:
            clients.discard(qu); streams[name] -= 1
            if streams[name] <= 0: del streams[name]
    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

# ---------- pages. They are empty shells: every figure comes from the API, which needs a session ----------
def page(name): return FileResponse(C.WEB / name, headers={"Cache-Control": "no-store"})

@app.get("/")
def index(): return page("index.html")

@app.get("/login")
def login_page(): return page("login.html")

@app.get("/admin")
def admin_page(): return page("admin.html")

@app.get("/feeds")
def feeds_page(): return page("feeds.html")

C.GEO.mkdir(parents=True, exist_ok=True)
app.mount("/static/data", StaticFiles(directory=str(C.GEO)), name="geo")   # county and state shapes from the seed job: public Census boundaries
app.mount("/static", StaticFiles(directory=str(C.WEB)), name="static")
