"""DIB-Watch prototype server: API, alert poller, alert stream and the static dashboard.

Run:  .venv/bin/uvicorn dibwatch.app:app --host 0.0.0.0 --port 8600
"""
import asyncio, datetime, json
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from . import alerts as A, ask as Q, config as C, news as N, seed, sources as S
from .db import connect, lockdown, q, tables, w

C.load_env()
app = FastAPI(title="DIB-Watch prototype")
clients = set()
poll = {"last": None, "warnings": 0, "error": None, "polls": 0}

def broadcast(msg):
    """Tell every open dashboard to refresh. Call it from the event loop only (the queues are not thread-safe)."""
    for qu in list(clients): qu.put_nowait(msg)

def same_site(request: Request):
    """There is no login, so at least refuse a change sent by some other web page the viewer happens to have open:
    a browser names the page it came from in Origin, and that must be this dashboard. Used on every route that changes
    something or spends model time."""
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc not in {request.headers.get("host", ""), request.headers.get("x-forwarded-host", "")}:
        raise HTTPException(403, "Request came from another site.")
SAME_SITE = [Depends(same_site)]

async def poller():
    while True:
        try:
            payload = await asyncio.to_thread(S.nws_active)
            await asyncio.to_thread(A.save_capture, payload)
            new, n = await asyncio.to_thread(A.ingest_live, payload)
            poll.update(last=datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"), warnings=n, error=None, polls=poll["polls"] + 1)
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

@app.on_event("startup")
async def startup():
    connect()
    have = {r["table_name"] for r in q("SELECT table_name FROM information_schema.tables")}
    if not {"counties", "county_spend", "county_scores", "county_stats", "hazards"} <= have:   # a seed that never ran, or stopped part way
        raise RuntimeError("No seeded data, or the seed job did not finish. Run: .venv/bin/python -m dibwatch.seed")
    lockdown()
    asyncio.create_task(poller()); asyncio.create_task(news_poller())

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

@app.get("/api/meta")
def meta(): return meta_dict()

@app.get("/api/sector/{sid}")
def sector(sid: str):
    t = tables(sid)
    return q(f"""SELECT p.fips, coalesce(c.name, p.usa_name) AS name, c.state, c.lon, c.lat, p.amount, p.share, p.rank, k.concentration, k.workforce, k.hazard, k.n_disasters,
                       s.recipient AS top_supplier, s.share_of_county AS top_supplier_share
                FROM {t['spend']} p JOIN {t['scores']} k USING (sector, fips) JOIN counties c USING (fips)
                LEFT JOIN (SELECT sector, fips, arg_max(recipient, amount) recipient, max(share_of_county) share_of_county FROM {t['suppliers']} GROUP BY 1, 2) s USING (sector, fips)
                WHERE p.sector = ? AND p.amount > 0 ORDER BY p.rank""", [sid])

@app.get("/api/county/{fips}")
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

@app.get("/api/search")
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

@app.get("/api/ask/status")
def ask_status(): return Q.status()

@app.post("/api/ask", dependencies=SAME_SITE)
def ask(body: dict = Body(...)):
    question = str(body.get("question", "")).strip()
    if len(question) < 3: raise HTTPException(400, "Ask a question")
    history = body.get("history")
    history = [h for h in history if isinstance(h, dict)] if isinstance(history, list) else []
    def gen():   # one JSON event per line, sent as the model works
        for ev in Q.answer(question, history): yield json.dumps(ev) + "\n"
    return StreamingResponse(gen(), media_type="application/x-ndjson", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@app.get("/api/alerts")
def alerts(scope: str = "focus"): return {"alerts": A.current(scope_of(scope)), "scope": scope_of(scope), "poll": poll, "news": N.status()}

@app.post("/api/alerts/{alert_id:path}/ack", dependencies=SAME_SITE)
async def ack(alert_id: str):
    await asyncio.to_thread(w, "UPDATE alerts SET status='ACK' WHERE alert_id=? AND status='OPEN'", [alert_id])   # an alert that has ended stays ended
    broadcast({"type": "refresh", "new": []}); return {"ok": True}

@app.get("/api/brief/{alert_id:path}", response_class=PlainTextResponse)
def brief(alert_id: str, scope: str = "focus"):
    b = A.brief(alert_id, scope_of(scope))
    if b is None: raise HTTPException(404, "Unknown alert")
    return b

@app.post("/api/replay/{event_id}", dependencies=SAME_SITE)
async def replay(event_id: str):
    try: r = await asyncio.to_thread(A.start_replay, event_id)
    except (OSError, ValueError) as e:   # a news replay needs the local model to sort its headlines
        await asyncio.to_thread(A.clear_replay); raise HTTPException(503, f"The replay needs the local model, which did not answer: {str(getattr(e, 'reason', e))[:120]}")
    if r is None: raise HTTPException(404, "Unknown replay event")
    broadcast({"type": "refresh", "new": r["new"], "replay": {k: r[k] for k in ("label", "valid", "source", "kind")}}); return r

@app.delete("/api/replay", dependencies=SAME_SITE)
async def replay_clear():
    await asyncio.to_thread(A.clear_replay); broadcast({"type": "refresh", "new": []}); return {"ok": True}

@app.get("/api/stream")
async def stream():
    qu = asyncio.Queue(); clients.add(qu)
    async def gen():
        try:
            yield "retry: 3000\n\n"
            while True:
                try: msg = await asyncio.wait_for(qu.get(), timeout=20); yield f"data: {json.dumps(msg)}\n\n"
                except asyncio.TimeoutError: yield ": keepalive\n\n"
        finally: clients.discard(qu)
    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@app.get("/")
def index():
    return HTMLResponse((C.WEB / "index.html").read_text(), headers={"Cache-Control": "no-store"})
app.mount("/static", StaticFiles(directory=str(C.WEB)), name="static")
