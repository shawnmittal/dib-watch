"""The feed pipeline: what each feed is, one row for every run of it, and when each runs next.

Three modes of feed, one record:
  poll       a live feed the server polls on a thread of its own every POLL_SECONDS (app.POLLERS)
  scheduled  a feed whose source changes slowly (weekly, monthly, yearly). The server refreshes it on its own
             interval, one feed at a time, on one thread kept for that (app.scheduler)
  derived    a step that reads only tables already held (the risk scores). It runs after a feed it reads has
             changed, and makes no request to any source
Every poller pass, every scheduled refresh, every run an admin asks for and every step of the seed command writes one
row to feed_runs: begin() when it starts, end() when it stops. A feed of another kind records its runs with the same two calls, declares an ABOUT, and
gets the same view and controls.

What a feed module declares in ABOUT (every key may be left out):
  title, publisher        the source as a reader knows it
  pages                   [(label, url)]: the source's own pages for a person, never the API address
  terms                   the licence or terms line as docs/feeds.md records it; None where nothing is on record
  ties                    what its rows are tied to: counties, sites ...
  alerts                  the alert kinds it can raise (alerts.LEVELS)
  every                   seconds between two scheduled refreshes (not for a poller: it has POLL_SECONDS)
  after                   feeds whose change makes this one run (a derived step, or a feed built on another)
  derived                 True for a step that makes no request
  optional                True for a feed the plain seed job leaves out (the second tier): the scheduler refreshes it
                          only once it has been loaded by name, and never loads it for the first time by itself
  why                     why this interval, in a sentence
  min_gap                 the least time between two runs an admin may ask for (a module's own MIN_GAP wins)
  held                    (SQL giving one number, unit): the rows it holds
  keys                    SQL giving (key, hash) rows: compared before and after a refresh to count new and changed
                          rows and to tell a refresh that changed nothing ('unchanged')
  newest                  SQL giving the newest record's own time or date, or a function giving (time or None, text);
                          left out where the source's records carry no time ("not known")
  counts                  for a poller: which of its pass's counts are items read, new and changed

The feeds are the modules in dibwatch/feeds/ and, beside them, the sources written before that folder existed: the
steps of the seed job (dibwatch/seed.py: spending, suppliers, Data Commons, FEMA, the scores) and the news poller
(dibwatch/news.py). Those declare themselves the same way (seed.BASE, news.FEED), so one list holds every source.

Nothing here holds a user name: who asked for a run is in the audit log of the accounts file, never in this database,
which the question bar's model can read."""
import datetime, os
from . import config as C, db, http
from .db import q
from .feeds import Unchanged

OUTCOMES = ("running", "ok", "unchanged", "skipped", "failed", "interrupted")
KINDS = ("poll", "scheduled", "manual", "seed")
DONE = ("ok", "unchanged")            # a run that finished and left the feed current
KEEP_DAYS = 8                         # every run of the last 8 days is kept, so the 7-day figures are whole
KEEP_EACH = 500                       # older runs: the newest 500 of each feed
RETRY = 6 * 3600                      # a scheduled refresh that failed is tried again after this, or after its own interval if that is shorter
START_DELAY = 120                     # seconds after start-up before the first scheduled refresh: start-up and the first polls come first
POLL_MIN_GAP = 120                    # least seconds between two passes of a poller, for "run now"
SCHED_MIN_GAP = 3600                  # the same for a scheduled feed
DERIVED_MIN_GAP = 60                  # and for a derived step, which asks no source
STALE_AFTER = 3                       # a feed whose last good run is older than this many of its intervals is stale (as app.STALE_AFTER)
STRIP = 30                            # runs in the strip on the feed list

db.register("""
CREATE SEQUENCE IF NOT EXISTS feed_run_ids START 1;
CREATE TABLE IF NOT EXISTS feed_runs (run_id BIGINT PRIMARY KEY, feed VARCHAR, kind VARCHAR, started TIMESTAMP, ended TIMESTAMP, duration_s DOUBLE, outcome VARCHAR,
  error VARCHAR, items_read BIGINT, items_new BIGINT, items_changed BIGINT, bytes BIGINT, requests INTEGER, capture VARCHAR, note VARCHAR);
  -- One row per run of a feed. kind: poll, scheduled, manual (asked for by an admin; who is in the audit log, not here) or seed (the seed command).
  -- outcome: running, ok, unchanged (it ran and the source had nothing new), skipped (it did not ask the source: too soon after the last request),
  -- failed, interrupted (the process stopped while it ran). Times are UTC. bytes and requests count the response bodies read. capture is where the
  -- raw answer was kept, relative to the data folder. items_new and items_changed are null where they cannot be told.
CREATE TABLE IF NOT EXISTS feed_control (feed VARCHAR PRIMARY KEY, paused BOOLEAN, changed_at TIMESTAMP);   -- a paused feed is not polled or refreshed until resumed
ALTER TABLE feed_runs ADD COLUMN IF NOT EXISTS detail VARCHAR;
  -- JSON, or null: what a run kind records beyond the columns. Today longest_write_s (the longest time one of its writes held the
  -- database's write lock) and checkpoint; another kind of feed may put more here.
""")
FAILS_IN_A_ROW = 3                    # a feed whose last runs all failed, this many of them, is shown on the dashboard (problems())
LATE_TIMES = 2                        # and a scheduled feed whose last good run is older than this many of its intervals
_on_change = []                       # functions(feed) the server registers: run after a step that changed something (caches, alert rules)
def on_change(fn): _on_change.append(fn); return fn

def log_line(**k):
    """One structured line on the server's log, for a log shipper: {"event": "feed_run", ...}."""
    import json
    print(json.dumps({"event": "feed_run", "at": stamp(now()), **k}, default=str), flush=True)

def now(): return C.utcnow()
def stamp(t): return t.strftime("%Y-%m-%d %H:%M:%S UTC") if isinstance(t, datetime.datetime) else (str(t) if t is not None else None)

# ---------- what each feed is ----------
_cat = None
def catalog():
    """{feed: description} for every feed module, in seed order."""
    global _cat
    if _cat is None:
        from . import news, seed
        from .feeds import discover
        mods = list(seed.BASE) + [news.FEED] + discover()
        _cat = {m.NAME: describe(m) for m in sorted(mods, key=lambda m: getattr(m, "ORDER", 500))}
    return _cat

def describe(m):
    a = getattr(m, "ABOUT", {}) or {}
    poll = hasattr(m, "poll") and hasattr(m, "POLL_SECONDS")
    mode = "poll" if poll else "derived" if a.get("derived") else "scheduled"
    gap = a.get("min_gap") or getattr(m, "MIN_GAP", None) or {"poll": POLL_MIN_GAP, "scheduled": SCHED_MIN_GAP, "derived": DERIVED_MIN_GAP}[mode]
    return {"id": m.NAME, "module": m, "order": getattr(m, "ORDER", 500), "mode": mode, "every_seconds": m.POLL_SECONDS if poll else a.get("every"),
            "after": list(a.get("after", ())), "title": a.get("title", m.NAME), "publisher": a.get("publisher"),
            "pages": [{"label": l, "url": u} for l, u in a.get("pages", ())], "terms": a.get("terms"), "ties": list(a.get("ties", ())),
            "alert_kinds": list(a.get("alerts", ())), "why": a.get("why"), "min_gap_seconds": gap, "held": a.get("held"), "keys": a.get("keys"),
            "newest": a.get("newest"), "counts": dict(a.get("counts", {"new": "alerts_new"} if poll else {})),   # a poller's pass counts the alerts it raised (app.feed_job)
             "refresh": getattr(m, "refresh", None), "optional": bool(a.get("optional"))}

def scheduled(): return [n for n, f in catalog().items() if f["mode"] != "poll"]

# ---------- the record ----------
def begin(feed, kind, note=None):
    """A run has started: its row, as 'running'. Returns its id."""
    with db.LOCK:
        return db.connect().cursor().execute("INSERT INTO feed_runs (run_id, feed, kind, started, outcome, note) VALUES (nextval('feed_run_ids'), ?, ?, ?, 'running', ?) RETURNING run_id",
                                             [feed, kind, now(), note]).fetchone()[0]

def end(run_id, outcome, error=None, read=None, new=None, changed=None, nbytes=None, requests=None, capture=None, note=None, detail=None):
    """The run has stopped: its outcome and what it did. note, when given, is added to the note begin() wrote. detail: a dict, kept as JSON."""
    import json
    t = now(); n = note and str(note)[:800]
    db.w("""UPDATE feed_runs SET ended = ?, duration_s = round(date_diff('millisecond', started, ?::TIMESTAMP) / 1000.0, 3), outcome = ?, error = ?, items_read = ?, items_new = ?,
            items_changed = ?, bytes = ?, requests = ?, capture = ?, note = CASE WHEN ? IS NULL THEN note WHEN note IS NULL THEN ? ELSE note || '; ' || ? END, detail = ? WHERE run_id = ?""",
         [t, t, outcome, error and str(error)[:600], read, new, changed, nbytes, requests, capture, n, n, n, json.dumps(detail, default=str) if detail else None, run_id])

def recover():
    """At start-up: a run still marked 'running' was cut short when the process stopped. Returns how many."""
    n = q("SELECT count(*) AS n FROM feed_runs WHERE outcome = 'running'")[0]["n"]
    if n: db.w("UPDATE feed_runs SET outcome = 'interrupted', ended = ?, note = coalesce(note || '; ', '') || 'the process stopped while this ran' WHERE outcome = 'running'", [now()])
    return n

def prune():
    """Keep every run of the last KEEP_DAYS days and, before that, the newest KEEP_EACH of each feed. Returns rows dropped."""
    cut = now() - datetime.timedelta(days=KEEP_DAYS)
    n = q("""SELECT count(*) AS n FROM (SELECT started, outcome, row_number() OVER (PARTITION BY feed ORDER BY run_id DESC) AS k FROM feed_runs) WHERE started < ? AND outcome <> 'running' AND k > ?""", [cut, KEEP_EACH])[0]["n"]
    if n: db.w("""DELETE FROM feed_runs WHERE run_id IN (SELECT run_id FROM (SELECT run_id, started, outcome, row_number() OVER (PARTITION BY feed ORDER BY run_id DESC) AS k FROM feed_runs)
                  WHERE started < ? AND outcome <> 'running' AND k > ?)""", [cut, KEEP_EACH])
    return n

def paused(): return {r["feed"] for r in q("SELECT feed FROM feed_control WHERE paused")}
def set_paused(feed, on): db.w("INSERT OR REPLACE INTO feed_control VALUES (?, ?, ?)", [feed, bool(on), now()])

def capture_of(feed, since):
    """Where the raw answers of a run were kept: the file, or the folder and how many files, relative to the data
    folder; None when the run kept none. Looks under captures/<feed> and cache/<feed>, two folders deep."""
    t = since.replace(tzinfo=datetime.timezone.utc).timestamp() - 2
    hits = []
    for base in (C.CAPTURES, C.CACHE):
        stack = [(str(base / feed), 0)]
        while stack:
            d, depth = stack.pop()
            try: entries = list(os.scandir(d))
            except OSError: continue
            for e in entries:
                try:
                    if e.is_dir(follow_symlinks=False):
                        if depth < 2: stack.append((e.path, depth + 1))
                    elif e.stat(follow_symlinks=False).st_mtime >= t: hits.append(e.path)
                except OSError: continue
    if not hits: return None
    rel = lambda p: os.path.relpath(p, C.DATA)
    return rel(hits[0]) if len(hits) == 1 else f"{rel(os.path.commonpath(hits))}/ ({len(hits)} files)"

# ---------- what a feed holds, and how new its newest record is ----------
def _one(sql):
    r = q(sql)
    return list(r[0].values())[0] if r else None

def held(f):
    """{"rows", "unit"} from the feed's held SQL, or None."""
    if not f.get("held"): return None
    try: return {"rows": _one(f["held"][0]), "unit": f["held"][1]}
    except Exception: return None   # a table not made yet: a feed never loaded on this database

def keys(f):
    if not f.get("keys"): return None
    try: return {r[0]: r[1] for r in db.connect().cursor().execute(f["keys"]).fetchall()}
    except Exception: return None

def newest(f, t=None):
    """{"at", "text", "age_days"}: the newest record's own time as the source gives it. at and age_days are None when not known."""
    t = t or now(); spec = f.get("newest")
    if spec is None: return {"at": None, "text": "derived here; no source record" if f["mode"] == "derived" else "not known: the source's records carry no time", "age_days": None}
    try: v, text = spec() if callable(spec) else (_one(spec), None)
    except Exception: v, text = None, None
    if isinstance(v, datetime.datetime): age = (t - v).total_seconds() / 86400
    elif isinstance(v, datetime.date): age = (t.date() - v).days
    else: age = None
    return {"at": stamp(v) if isinstance(v, datetime.datetime) else str(v) if v is not None else None, "text": text or (None if v is not None else "none held"),
            "age_days": None if age is None else round(max(age, 0), 1)}

# ---------- running a step: the scheduler, run now, and the seed command ----------
def run_step(name, kind, note=None, fn=None, log=None, module=None):
    """Run one feed's step and record it. A scheduled or asked-for run calls the feed's refresh() when it has one, else
    seed(); the seed command (kind 'seed') always calls seed(). Never raises for the step's own failure. Returns
    (outcome, the step's summary or the error). module: the feed module, when the caller has it (the seed command)."""
    f = describe(module) if module is not None else catalog()[name]; m = f["module"]
    call = fn or (f["refresh"] if kind in ("scheduled", "manual") and f["refresh"] else m.seed)
    rid = begin(name, kind, note); t0 = now()
    before = keys(f)
    outcome, error, summary = "ok", None, None
    db.hold_reset()
    with http.metered() as meter, db.background():   # background: a model-written query's memory watch reads the engine, not the process, meanwhile (core/db.py)
        try: summary = call()
        except Unchanged as u: outcome, summary = "unchanged", str(u) or "the source has not changed since the last run"
        except Exception as e: outcome, error = "failed", f"{type(e).__name__}: {http.tidy_error(str(e))[:400]}"
    detail = {"longest_write_s": round(db.hold_max(), 3)}
    new = changed = None
    if outcome != "failed" and before is not None:
        after = keys(f) or {}
        new = sum(1 for k in after if k not in before); changed = sum(1 for k, h in after.items() if k in before and before[k] != h)
        gone = sum(1 for k in before if k not in after)
        if outcome == "ok" and not (new or changed or gone): outcome = "unchanged"
        if gone: summary = f"{gone} rows gone; " + str(summary or "")
    h = held(f)
    if outcome == "ok" and db.LOCKED:   # a heavy step leaves a large write-ahead log; fold it into the file now rather than at the next quiet moment
        try:
            with db.LOCK: db.connect().cursor().execute("CHECKPOINT")
            detail["checkpoint"] = "done"
        except Exception as e: detail["checkpoint"] = f"not done: {type(e).__name__}: {str(e)[:120]}"   # a long read still open: the engine checkpoints by itself later
    end(rid, outcome, error, read=h and h["rows"], new=new, changed=changed, nbytes=meter.bytes, requests=meter.requests, capture=capture_of(name, t0),
        note=None if summary is None else str(summary)[:800], detail=detail)
    if outcome in DONE: db.set_meta(f"seeded:{name}", now().strftime("%Y-%m-%d %H:%M UTC"))   # what /api/meta and the place panels call the feed's load time
    if kind != "seed": log_line(feed=name, kind=kind, outcome=outcome, error=error, seconds=round((now() - t0).total_seconds(), 1), new=new, changed=changed, bytes=meter.bytes, **detail)
    if outcome == "ok":
        for fn in _on_change:
            try: fn(name)
            except Exception as e: print(f"after {name}: {type(e).__name__}: {str(e)[:200]}", flush=True)
    if log: log(f"  {outcome}: {error or summary}")
    return outcome, error or summary

def record_poll(name, kind, job):
    """One poller pass, recorded. job() returns (counts, new ids, warning) as app.POLLERS jobs do; raises as it raises.
    The outcome is 'skipped' when the pass did not ask the source (its counts say "skipped"), 'unchanged' when the
    pass brought nothing new, else 'ok'."""
    rid = begin(name, kind, "asked for by an admin" if kind == "manual" else None); t0 = now(); db.hold_reset()
    f = catalog().get(name) or {"counts": {}, "held": None}; c = f["counts"]
    with http.metered() as meter:
        try: counts, new, warning = job()
        except Exception as e:
            err = f"{type(e).__name__}: {http.tidy_error(str(e))[:400]}"
            end(rid, "failed", err, nbytes=meter.bytes, requests=meter.requests, capture=capture_of(name, t0))
            log_line(feed=name, kind=kind, outcome="failed", error=err, failed_in_a_row=fails_in_a_row(name)); raise
    num = lambda k: counts.get(k) if k and isinstance(counts.get(k), (int, float)) else None
    n_new, n_changed = num(c.get("new")), num(c.get("changed"))
    read = num(c.get("read")); read = read if read is not None else (held(f) or {}).get("rows")
    skipped = counts.get("skipped")
    outcome = "skipped" if skipped else "unchanged" if n_new == 0 and not n_changed else "ok"
    note = str(skipped) if isinstance(skipped, str) else ("in part: " + str(warning)[:300]) if warning else None
    end(rid, outcome, read=read, new=n_new, changed=n_changed, nbytes=meter.bytes, requests=meter.requests, capture=capture_of(name, t0), note=note,
        detail={"longest_write_s": round(db.hold_max(), 3)})
    return counts, new, warning

def fails_in_a_row(feed):
    """How many of the feed's latest finished runs failed (or were cut short), one after another."""
    n = 0
    for r in q("SELECT outcome FROM feed_runs WHERE feed = ? AND outcome NOT IN ('running', 'skipped') ORDER BY run_id DESC LIMIT 50", [feed]):
        if r["outcome"] not in ("failed", "interrupted"): break
        n += 1
    return n

def problems(on=None, schedule_on=(), t=None):
    """Feeds to put in front of a reader without opening the feed page: FAILS_IN_A_ROW failed runs in a row, or a
    scheduled feed whose last good run is older than LATE_TIMES of its intervals. Paused feeds and feeds not run on
    this server are left out. [{"id", "title", "why", "failed_in_a_row", "last_ok", "error"}]."""
    t = t or now(); on = on or {}; stop = paused(); out = []
    for name, f in catalog().items():
        if name in stop or not (on.get(name) if f["mode"] == "poll" else name in schedule_on): continue
        n = fails_in_a_row(name); att, ok = _last(name); why = None
        if n >= FAILS_IN_A_ROW: why = f"its last {n} runs failed"
        elif f["mode"] == "scheduled" and f["every_seconds"] and ok and (t - ok).total_seconds() > LATE_TIMES * f["every_seconds"]:
            why = f"no good run for {(t - ok).days} days, against an interval of {f['every_seconds'] // 86400 or 1} days"
        if why:
            err = q("SELECT error FROM feed_runs WHERE feed = ? AND outcome = 'failed' ORDER BY run_id DESC LIMIT 1", [name])
            out.append({"id": name, "title": f["title"], "why": why, "failed_in_a_row": n, "last_ok": stamp(ok), "error": http.tidy_error(err[0]["error"]) if err and err[0]["error"] else None})
    return out

# ---------- the schedule ----------
def _last(feed):
    """The feed's last finished run and its last good one: (row or None, time or None). The seed job's own stamp
    (meta seeded:<feed>) and a poller's (app:polled:<feed>) count as good runs, for a database filled before runs were recorded."""
    att = q("SELECT outcome, ended, started FROM feed_runs WHERE feed = ? AND outcome NOT IN ('running', 'skipped') ORDER BY run_id DESC LIMIT 1", [feed])
    ok = q("SELECT max(ended) AS t FROM feed_runs WHERE feed = ? AND outcome IN ('ok', 'unchanged')", [feed])[0]["t"]
    from . import seed
    def read(key):
        v = db.get_meta(key)
        try: return datetime.datetime.strptime(v[:16], "%Y-%m-%d %H:%M") if v else None
        except ValueError: return None
    for key in (f"seeded:{feed}", f"app:polled:{feed}"):
        s = read(key)
        if s and (ok is None or s > ok): ok = s
    if ok is None and any(m.NAME == feed for m in seed.BASE): ok = read("seeded_at")   # a database seeded before each step kept its own time: the seed's own time, and only then
    return (att[0] if att else None), ok

def changed_at(feed):
    """When the feed last ran and changed something (outcome ok), or None."""
    return q("SELECT max(ended) AS t FROM feed_runs WHERE feed = ? AND outcome = 'ok'", [feed])[0]["t"]

def due(name, t=None):
    """When the scheduler next runs a scheduled or derived feed, and why: (time or None, reason). A time in the past means now."""
    t = t or now(); f = catalog()[name]
    att, ok = _last(name)
    if att and att["outcome"] == "interrupted" and (ok is None or att["ended"] > ok): return att["ended"], "its last run was cut short when the server stopped"
    failed = att and att["outcome"] == "failed" and (ok is None or att["ended"] > ok)
    retry = lambda: att["ended"] + datetime.timedelta(seconds=min(RETRY, f["every_seconds"] or RETRY))
    for src in f["after"]:
        c = changed_at(src)
        if c and (ok is None or c > ok):
            if failed and att["ended"] > c: return retry(), f"tried after {src} changed and failed; tried again"
            return c, f"{src} changed"
    if f["every_seconds"]:
        if failed: return retry(), "the last run failed; tried again"
        if ok is None: return (None, "not loaded on this database; load it once by name with the seed command") if f["optional"] else (t, "never run on this database")
        return ok + datetime.timedelta(seconds=f["every_seconds"]), "on its interval"
    return None, "runs when " + " or ".join(f["after"]) + " changes" if f["after"] else "runs only when asked for"

def upstream(name, cat=None):
    """Every feed this one reads, directly or through another (the after links, followed back)."""
    cat = cat or catalog(); seen, todo = set(), list(cat[name]["after"])
    while todo:
        n = todo.pop()
        if n in seen or n not in cat: continue
        seen.add(n); todo += cat[n]["after"]
    return seen

def pick(enabled, t=None, skip=()):
    """The next scheduled run: (feed, reason) or None. The feeds run in dependency order: a feed waits while any feed
    it reads (upstream()) is itself due, so nothing is built from half-refreshed inputs. Of those ready, a derived
    step goes first (the scores follow the spending at once), then the lower ORDER (the seed order), then the most overdue.
    A paused feed is never picked."""
    t = t or now(); stop = paused(); cat = catalog()
    due_now = {}
    for name in enabled:
        if name in stop or name in skip or name not in cat: continue
        at, why = due(name, t)
        if at is not None and at <= t: due_now[name] = (at, why)
    ready = [n for n in due_now if not (upstream(n, cat) & set(due_now))]
    if not ready: return None
    best = min(ready, key=lambda n: (cat[n]["mode"] != "derived", cat[n]["order"], due_now[n][0]))
    return best, due_now[best][1]

def too_soon(name, t=None):
    """The time before which a run asked for by hand is refused (the feed's least gap since its last run that asked
    the source), or None when it may run now."""
    t = t or now(); gap = catalog()[name]["min_gap_seconds"]
    last = q("SELECT max(started) AS t FROM feed_runs WHERE feed = ? AND outcome NOT IN ('skipped')", [name])[0]["t"]
    if last and (t - last).total_seconds() < gap: return last + datetime.timedelta(seconds=gap)
    return None

# ---------- reading: the feed list and one feed's runs ----------
RUN_COLS = ("run_id", "feed", "kind", "started", "ended", "duration_s", "outcome", "error", "items_read", "items_new", "items_changed", "bytes", "requests", "capture", "note", "detail")
def run_view(r):
    import json
    out = {k: r.get(k) for k in RUN_COLS}
    out.update(started=stamp(r["started"]), ended=stamp(r["ended"]))
    try: out["detail"] = json.loads(out["detail"]) if out["detail"] else None
    except ValueError: pass
    if out["error"]: out["error"] = http.tidy_error(out["error"])
    return out

def history(feed, limit=100, before=None):
    rows = q(f"SELECT {', '.join(RUN_COLS)} FROM feed_runs WHERE feed = ? AND (? IS NULL OR run_id < ?) ORDER BY run_id DESC LIMIT ?", [feed, before, before, limit])
    return [run_view(r) for r in rows]

def overview(on=None, running=(), queued=(), next_poll=None, sources=None, schedule_on=None):
    """One dict per feed, in seed order, for GET /api/feeds. The server passes what only it knows: on (poller name ->
    running on this server), running and queued (feed names), next_poll (poller name -> next pass time), sources
    (poller name -> its rows of app.feed_status()), schedule_on (the scheduled feeds this server refreshes)."""
    t = now(); cat = catalog(); stop = paused(); on = on or {}; next_poll = next_poll or {}; sources = sources or {}; schedule_on = set(schedule_on or ())
    strip, agg = {}, {}
    for r in q(f"""SELECT run_id, feed, kind, started, ended, outcome, items_new, error FROM (SELECT *, row_number() OVER (PARTITION BY feed ORDER BY run_id DESC) AS k FROM feed_runs) WHERE k <= {STRIP} ORDER BY run_id"""):
        strip.setdefault(r["feed"], []).append(r)
    for r in q("""SELECT feed, count(*) AS runs, count(*) FILTER (WHERE outcome = 'failed') AS failed, sum(items_new) AS new, count(items_new) AS counted, sum(bytes) AS bytes
                  FROM feed_runs WHERE started >= ? GROUP BY 1""", [t - datetime.timedelta(days=7)]):
        agg[r["feed"]] = r
    fails = {r["feed"]: r for r in q("SELECT feed, max(ended) AS at, arg_max(error, run_id) AS error FROM feed_runs WHERE outcome IN ('failed', 'interrupted') GROUP BY 1")}
    out = []
    for name, f in cat.items():
        runs = strip.get(name, []); last = runs[-1] if runs else None
        att, ok = _last(name)
        mode, every = f["mode"], f["every_seconds"]
        runs_here = on.get(name, False) if mode == "poll" else name in schedule_on
        failing = bool(att) and att["outcome"] in ("failed", "interrupted") and (ok is None or att["ended"] > ok)
        if name in stop: state = "paused"
        elif not runs_here: state = "off"
        elif failing: state = "failing"
        elif ok is None: state = "never"
        elif every and (t - ok).total_seconds() > STALE_AFTER * every + 600: state = "stale"
        else: state = "ok"
        if name in stop: nxt, why = None, "paused"
        elif not runs_here: nxt, why = None, "not run on this server"
        elif mode == "poll": nxt, why = next_poll.get(name), "on its interval"
        else: nxt, why = due(name, t)
        if nxt is not None and nxt < t: nxt = t
        good = [r for r in reversed(runs) if r["outcome"] in DONE]
        a = agg.get(name) or {}
        fl = fails.get(name)
        out.append({k: f[k] for k in ("id", "title", "publisher", "pages", "terms", "ties", "alert_kinds", "mode", "every_seconds", "after", "why", "min_gap_seconds")} | {
            "state": state, "paused": name in stop, "runs_here": runs_here, "running": name in running, "queued": name in queued,
            "last_run": None if not last else {"run_id": last["run_id"], "kind": last["kind"], "started": stamp(last["started"]), "ended": stamp(last["ended"]), "outcome": last["outcome"]},
            "last_ok": stamp(ok), "last_failure": None if not fl else {"at": stamp(fl["at"]), "error": http.tidy_error(fl["error"]) if fl["error"] else None, "current": failing},
            "next_run": stamp(nxt), "next_why": why,
            "recent": [{"run_id": r["run_id"], "outcome": r["outcome"], "kind": r["kind"], "started": stamp(r["started"])} for r in runs],
            "held": held(f), "new_last_pass": good[0]["items_new"] if good else None,
            "new_7d": a.get("new") if a.get("counted") else None, "runs_7d": a.get("runs", 0), "failed_7d": a.get("failed", 0), "bytes_7d": a.get("bytes"),
            "newest_record": newest(f, t), "sources": sources.get(name) or []})
    return out
