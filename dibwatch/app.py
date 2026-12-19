"""DIB-Watch server: API, sign-in, alert poller, alert stream and the static dashboard.

Run:  .venv/bin/uvicorn dibwatch.app:app --host 127.0.0.1 --port 8600
One process only: it owns the DuckDB file and keeps the alert stream and sign-in throttle in memory.
"""
import asyncio, collections, contextlib, json, os, signal, threading, time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from . import alerts as A, ask as Q, auth as U, config as C, news as N, seed, sources as S
from .db import close, connect, lockdown, q, tables, w

C.load_env()
ready = False
@contextlib.asynccontextmanager
async def lifespan(_):
    global ready
    connect()
    have = {r["table_name"] for r in q("SELECT table_name FROM information_schema.tables")}
    if not seed.SEEDED <= have:   # a seed that never ran, or stopped part way
        raise RuntimeError("No seeded data, or the seed job did not finish. Run: .venv/bin/python -m dibwatch.seed")
    U.init(); await asyncio.to_thread(U.nobody)   # the stand-in hash is made now, so the first unknown username takes no longer than any other
    lockdown()
    tasks = [asyncio.create_task(poller()), asyncio.create_task(news_poller())]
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
poll = {"last": None, "warnings": 0, "error": None, "polls": 0}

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

async def poller():
    while True:
        try:
            payload = await asyncio.to_thread(S.nws_active)
            await asyncio.to_thread(A.save_capture, payload)
            new, n = await asyncio.to_thread(A.ingest_live, payload)
            poll.update(last=C.utcnow().strftime("%Y-%m-%d %H:%M UTC"), warnings=n, error=None, polls=poll["polls"] + 1)
            broadcast({"type": "refresh", "new": new})
        except Exception as e:  # keep polling; the dashboard shows the error
            poll["error"] = str(e)[:200]; broadcast({"type": "refresh", "new": []})
        await asyncio.sleep(C.POLL_SECONDS)

async def news_poller():
    while True:
        try:
            new = await asyncio.to_thread(N.cycle)
            if new: broadcast({"type": "refresh", "new": new})
        except Exception as e:  # GDELT unreachable or a bad file: say so and try again
            N.STATUS["error"] = f"News feed error: {str(e)[:160]}"
        await asyncio.sleep(2 if N.STATUS["behind"] else C.NEWS_POLL_SECONDS)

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
    gone = U.delete_user(user_id, u["id"]); U.audit(u["username"], "account_deleted", gone["username"], U.client_ip(request)); return {"ok": True}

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
            "replays": replays, "poll": poll, "poll_seconds": C.POLL_SECONDS,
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

@app.get("/api/county/{fips}", dependencies=READ)
def county(fips: str, sector: str = ""):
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
            "alerts": [a for a in A.current(scope_of(sid)) if any(c["fips"] == fips for c in a["counties"])]}   # the scope of the view actually shown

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
    loop.run_in_executor(None, work)
    async def gen():   # one JSON event per line, sent as the model works
        try:
            while True:
                ev = await events.get()
                if ev is None: break
                yield json.dumps(ev) + "\n"
        finally: stop.set()
    return StreamingResponse(gen(), media_type="application/x-ndjson", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@app.get("/api/alerts", dependencies=READ)
def alerts(scope: str = "focus"): return {"alerts": A.current(scope_of(scope)), "scope": scope_of(scope), "poll": poll, "news": N.status()}

@app.post("/api/alerts/{alert_id:path}/ack", dependencies=ANALYST)
async def ack(alert_id: str, request: Request, u: dict = Depends(U.active)):
    # an alert that has ended stays ended, and the first person to acknowledge is the one recorded
    def mark():
        was_open = bool(q("SELECT 1 FROM alerts WHERE alert_id=? AND status='OPEN'", [alert_id]))
        w("UPDATE alerts SET status='ACK', acked_by=?, acked_at=? WHERE alert_id=? AND status='OPEN'", [u["username"], C.utcnow(), alert_id])
        return was_open and bool(q("SELECT 1 FROM alerts WHERE alert_id=? AND status='ACK' AND acked_by=?", [alert_id, u["username"]]))
    mine = await asyncio.to_thread(mark)
    if mine: await asyncio.to_thread(U.audit, u["username"], "alert_acknowledged", alert_id, U.client_ip(request))   # only an acknowledgement that happened goes in the log
    broadcast({"type": "refresh", "new": []}); return {"ok": True, "acknowledged": mine}

@app.get("/api/brief/{alert_id:path}", response_class=PlainTextResponse, dependencies=READ)
def brief(alert_id: str, scope: str = "focus"):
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

C.GEO.mkdir(parents=True, exist_ok=True)
app.mount("/static/data", StaticFiles(directory=str(C.GEO)), name="geo")   # county and state shapes from the seed job: public Census boundaries
app.mount("/static", StaticFiles(directory=str(C.WEB)), name="static")
