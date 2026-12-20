"""Turns events over counties (weather warnings, and whatever a feed proposes) into alerts with dollars at risk.
Live polls and replays share this code. News signals (dibwatch/news.py) are stored through it too.

Dollars are counted in one of two scopes. "focus" is the five sectors added up, and is what the sector views show.
"all" is every Defense prime contract, and is what the All DIB view shows. An alert is stored once, with every county
that counts in either scope; which counties and dollars appear is worked out when it is read.

The life of an alert. An alert is shown by what changed, not by the condition holding, so each one keeps four times:
  began        when the condition began by the source's own account (a warning's onset, a signal's first article)
  first_seen   when this system first stored it
  changed_at   when it last changed: opened, back after ending, or its level raised or lowered
  closed_at    when the source stopped reporting it
An alert first stored more than config.ALERT_LATE_DAYS after it began was already running (found_running): its opening
is dated at `began`, not at first_seen, so a new install or a restart after a long stop does not present old conditions
as news. Every change to a live alert is one row in alert_history; an ended alert keeps its row in alerts with status
ENDED. An open alert unchanged for config.ALERT_ONGOING_DAYS is an ongoing condition ("quiet").
Who has looked at what, and who acknowledged what, is per account and is kept in the accounts file (dibwatch/marks.py),
not here: see mark() and ack()."""
import datetime, functools, json, threading
from . import config as C, marks, sites
from .db import q, w, tx, tables, get_meta

LEVELS = ["none", "green", "yellow", "orange", "red"]
LEVEL_OF = {"Extreme": "red", "Severe": "orange", "Moderate": "yellow", "Minor": "green"}   # the Weather Service's severity words on the shared scale
CHANGES = ("opened", "reopened", "raised", "lowered", "closed", "acknowledged")

def rank(level): return LEVELS.index(level) if level in LEVELS else 0

LIFE = threading.RLock()   # store(), end() and ack() each read an alert's state and then write it; one at a time, so an
                           # acknowledgement cannot be recorded for an alert a poller has just ended, or outlive a raise
def one_at_a_time(fn):
    @functools.wraps(fn)
    def run(*a, **k):
        with LIFE: return fn(*a, **k)
    return run
def get_meta_int(key): return int(float(get_meta(key) or 0))

def monitored(scope="focus"):
    """County -> Defense contract dollars in the scope, for counties above the floor."""
    # only counties the map knows: spending is also reported for a few places (territories, renamed Alaska areas) that have no shape or name here
    if scope == "all": return {r["fips"]: r["amount"] for r in q("SELECT fips, amount FROM all_spend JOIN counties USING (fips) WHERE amount >= ?", [C.SPEND_FLOOR])}
    return {r["fips"]: r["total"] for r in q("SELECT fips, sum(amount) total FROM county_spend JOIN counties USING (fips) WHERE amount > 0 GROUP BY fips HAVING sum(amount) >= ?", [C.SPEND_FLOOR])}

def watched():
    """Every county counted in either scope: the counties a feed's events are kept for."""
    return set(monitored()) | set(monitored("all"))

# ---------- times ----------
def _now(): return C.utcnow()      # one clock for every lifecycle time; the tests move it

def when(t):
    """A stored or source time ('2026-03-06', '2026-12-19 21:36:22', '2026-12-19T13:36:22-08:00', '...Z', a datetime) as a plain UTC datetime, or None."""
    if isinstance(t, datetime.datetime): return t if t.tzinfo is None else t.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    if isinstance(t, datetime.date): return datetime.datetime(t.year, t.month, t.day)
    if not t: return None
    try: d = datetime.datetime.fromisoformat(str(t).strip().replace("Z", "+00:00"))
    except ValueError: return None
    return d if d.tzinfo is None else d.astimezone(datetime.timezone.utc).replace(tzinfo=None)

def stamp(t): return t.strftime("%Y-%m-%dT%H:%M:%SZ") if isinstance(t, (datetime.datetime, datetime.date)) else t

def _opening(began, now):
    """(time the opening counts from, found already running) for an alert first stored, or stored again after it had ended, at `now`."""
    late = began is not None and (now - began).total_seconds() > C.ALERT_LATE_DAYS * 86400
    return (began if late else now), late

# ---------- storing ----------
HISTORY_SQL = "INSERT INTO alert_history (alert_id, changed_at, change, level, from_level, found_running, recorded_at, note) VALUES (?,?,?,?,?,?,?,?)"

@one_at_a_time
def store(a, is_replay=False):
    """Add an alert or refresh the one already there, with its counties, as one transaction. Returns True when it is new.

    a: alert_id, kind, event, headline, effective, expires, source, counties ({fips: dollars, or None for the county's
    own spend in the scope being read}), and optionally severity (the source's word), level (red, orange, yellow,
    green), detail (a dict), lon, lat, geometry (GeoJSON), dollars_at_risk, supplier_count, county_count, and
    keep_onset (a later message may not move the start of a condition that is still in force).

    This is also where the life of an alert is written (see the top of the file): a new alert is 'opened', one back
    after ending is 'reopened', a level that differs from the stored one is 'raised' or 'lowered'. Each is a row in
    alert_history, for live alerts only. A refresh that changes none of these writes no time and no history row.
    A refresh keeps the acknowledgement; an alert that had ended comes back OPEN and unacknowledged, and a raised
    level also takes an acknowledged alert back to OPEN: the acknowledgement was of the lower level."""
    aid = a["alert_id"]; counties = a.get("counties") or {}
    known = q("SELECT status, level, effective FROM alerts WHERE alert_id = ?", [aid])
    now = _now(); effective = a.get("effective")
    if known and a.get("keep_onset") and known[0]["status"] != "ENDED":
        old, new = when(known[0]["effective"]), when(effective)
        if old and (new is None or old < new): effective = known[0]["effective"]
    began = when(effective); level = a.get("level") or LEVEL_OF.get(a.get("severity"))
    body = lambda v: None if v is None else json.dumps(v, ensure_ascii=False, sort_keys=True)
    vals = [a.get("kind") or "weather", a["event"], a.get("severity"), level, a.get("headline"), effective, a.get("expires"), a.get("source"), body(a.get("detail")),
            a.get("lon"), a.get("lat"), body(a.get("geometry")), began, a.get("dollars_at_risk"), a.get("supplier_count"), a.get("county_count", len(counties))]
    change = unack = None
    if known:
        was = known[0]
        ops = [("""UPDATE alerts SET kind=?, event=?, severity=?, level=?, headline=?, effective=?, expires=?, source=?, detail=?, lon=?, lat=?, geometry=?, began=?,
                   dollars_at_risk=?, supplier_count=?, county_count=? WHERE alert_id=?""", vals + [aid])]
        if was["status"] == "ENDED":
            at, late = _opening(began, now); change = ("reopened", at, None, late); unack = True   # back after ending: open and unacknowledged
            ops.append(("UPDATE alerts SET status='OPEN', closed_at=NULL, found_running=? WHERE alert_id=?", [late, aid]))
        elif was["level"] and level and was["level"] != level:
            up = rank(level) > rank(was["level"])
            change = ("raised" if up else "lowered", now, was["level"], False); unack = up
            if up: ops.append(("UPDATE alerts SET status='OPEN' WHERE alert_id=? AND status='ACK'", [aid]))
    else:
        at, late = _opening(began, now) if not is_replay else (now, False)
        change = ("opened", at, None, late)
        ops = [("""INSERT INTO alerts (alert_id, kind, event, severity, level, headline, effective, expires, source, detail, lon, lat, geometry, began,
                   dollars_at_risk, supplier_count, county_count, is_replay, status, first_seen, found_running) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'OPEN',?,?)""",
                [aid] + vals + [bool(is_replay), now, late])]
    if change:
        ops.append(("UPDATE alerts SET changed_at=?, last_change=? WHERE alert_id=?", [change[1], change[0], aid]))
        if not is_replay: ops.append((HISTORY_SQL, [aid, change[1], change[0], level, change[2], change[3], now, None]))
    ops.append(("DELETE FROM alert_counties WHERE alert_id = ?", [aid]))
    if counties: ops.append(("INSERT INTO alert_counties (alert_id, fips, amount) VALUES (?,?,?)", [(aid, f, amt) for f, amt in counties.items()], True))
    tx(ops)
    if unack: marks.unack([aid])
    return not known

@one_at_a_time
def end(ids):
    """Close live alerts the source no longer reports. The row stays, with the time it closed, and the closing goes in the history."""
    ids = list(ids)
    if not ids: return
    now = _now()
    tx([("INSERT INTO alert_history (alert_id, changed_at, change, level, from_level, found_running, recorded_at, note) "
         "SELECT alert_id, ?, 'closed', level, NULL, FALSE, ?, NULL FROM alerts WHERE alert_id IN (SELECT unnest(?::VARCHAR[])) AND NOT is_replay AND status IN ('OPEN','ACK')", [now, now, ids]),
        ("UPDATE alerts SET status = 'ENDED', closed_at = ?, changed_at = ?, last_change = 'closed' WHERE alert_id IN (SELECT unnest(?::VARCHAR[])) AND status IN ('OPEN','ACK')", [now, now, ids])])

def ingest_records(kind, records):
    """Store what a rule reports now and end the live alerts of that kind it no longer reports."""
    new = [a["alert_id"] for a in records if store(a)]
    active = [a["alert_id"] for a in records]
    ended = [r["alert_id"] for r in q("SELECT alert_id FROM alerts WHERE kind = ? AND NOT is_replay AND status IN ('OPEN','ACK') AND alert_id NOT IN (SELECT unnest(?::VARCHAR[])) ORDER BY 1", [kind, active or [""]])]
    end(ended)
    return {"new": new, "open": active, "ended": ended}

def evaluate_feed(feed):
    """Raise, refresh or end the live alerts a feed proposes itself: feed.evaluate(watch) returns records in the shape
    store() takes, all of the kind feed.ALERT_KIND. watch is {county: dollars} for every county counted in either scope."""
    watch = {**monitored("all"), **monitored()}
    return ingest_records(feed.ALERT_KIND, [dict(a, kind=feed.ALERT_KIND) for a in feed.evaluate(watch)])

def _events(events, source, kind="weather", is_replay=False):
    """Events over counties (a warning with its county list) as alert records, kept only where they touch a county counted in either scope."""
    spend = monitored(); wide = set(spend) | set(monitored("all")); out = []
    sup = {}
    for r in q("SELECT fips, recipient FROM suppliers"): sup.setdefault(r["fips"], set()).add(r["recipient"])
    for e in events:
        hit = [f for f in e["fips"] if f in wide]
        if not hit: continue
        focus = [f for f in hit if f in spend]   # the three stored figures are the five-sector ones; current() works out the figures for the scope being read
        names = set().union(*[sup.get(f, set()) for f in focus]) if focus else set()
        out.append({"alert_id": e["id"], "kind": kind, "event": e["event"], "severity": e.get("severity"), "level": e.get("level"), "headline": e.get("headline"),
                    "effective": e.get("effective"), "expires": e.get("expires"), "source": source, "detail": e.get("detail"), "geometry": e.get("geometry"),
                    "lon": e.get("lon"), "lat": e.get("lat"), "counties": {f: None for f in hit}, "dollars_at_risk": sum(spend[f] for f in focus),
                    "supplier_count": len(names), "county_count": len(focus), "keep_onset": not is_replay})
    return out

def ingest(events, source, is_replay=False, kind="weather"):
    """Store events that touch a county counted in either scope. Returns the ids not seen before."""
    return [a["alert_id"] for a in _events(events, source, kind, is_replay) if store(a, is_replay)]

def ingest_live(events, source, kind="weather"):
    """A live pass of an event feed: store what is in force and end what is no longer listed. Returns {"new", "open", "ended"}."""
    return ingest_records(kind, _events(events, source, kind))

@one_at_a_time
def ack(alert_id, username):
    """Acknowledge an open alert. True when this call did it; an alert already acknowledged, ended or unknown gives False."""
    if not q("SELECT 1 FROM alerts WHERE alert_id = ? AND status = 'OPEN'", [alert_id]): return False
    if not marks.ack(alert_id, username, stamp(C.utcnow())): return False   # the first to acknowledge is the one recorded
    now = _now()   # the history says that it was acknowledged and when; who did it stays in the accounts file
    tx([("UPDATE alerts SET status = 'ACK' WHERE alert_id = ? AND status = 'OPEN'", [alert_id]),
        ("INSERT INTO alert_history (alert_id, changed_at, change, level, from_level, found_running, recorded_at, note) "
         "SELECT alert_id, ?, 'acknowledged', level, NULL, FALSE, ?, NULL FROM alerts WHERE alert_id = ? AND NOT is_replay", [now, now, alert_id])])
    return True

def migrate():
    """Bring a database from before alerts had a life up to date, in place. Safe to run at every start: each step leaves
    a row it has already done alone. Acknowledgements move from the alerts table to the accounts file."""
    cols = {r["column_name"] for r in q("SELECT column_name FROM information_schema.columns WHERE table_name = 'alerts'")}
    if "acked_by" in cols:
        for r in q("SELECT alert_id, acked_by, acked_at FROM alerts WHERE acked_by IS NOT NULL"): marks.ack(r["alert_id"], r["acked_by"], stamp(r["acked_at"]) or stamp(C.utcnow()))
        w("ALTER TABLE alerts DROP COLUMN acked_by"); w("ALTER TABLE alerts DROP COLUMN IF EXISTS acked_at")
    for r in q("SELECT alert_id, effective FROM alerts WHERE began IS NULL AND effective IS NOT NULL"):
        if when(r["effective"]): w("UPDATE alerts SET began = ? WHERE alert_id = ?", [when(r["effective"]), r["alert_id"]])
    late = C.ALERT_LATE_DAYS * 86400
    tx([("UPDATE alerts SET level = CASE severity WHEN 'Extreme' THEN 'red' WHEN 'Severe' THEN 'orange' WHEN 'Moderate' THEN 'yellow' WHEN 'Minor' THEN 'green' END WHERE level IS NULL AND kind <> 'news'", []),
        (f"UPDATE alerts SET found_running = coalesce(date_diff('second', began, first_seen) > {late:.0f}, FALSE) WHERE found_running IS NULL", []),
        ("UPDATE alerts SET changed_at = CASE WHEN found_running THEN began ELSE first_seen END, last_change = 'opened' WHERE changed_at IS NULL", []),
        ("""INSERT INTO alert_history SELECT a.alert_id, a.changed_at, 'opened', a.level, NULL, a.found_running, a.first_seen, 'written when the history table was added; earlier changes were not recorded'
            FROM alerts a WHERE NOT a.is_replay AND NOT EXISTS (SELECT 1 FROM alert_history h WHERE h.alert_id = a.alert_id)""", [])])
    prune()

def prune():
    """Drop ended alerts, and history rows, older than config.HISTORY_KEEP_DAYS."""
    old = _now() - datetime.timedelta(days=C.HISTORY_KEEP_DAYS)
    gone = [r["alert_id"] for r in q("SELECT alert_id FROM alerts WHERE status = 'ENDED' AND coalesce(closed_at, first_seen) < ?", [old])]
    if gone:
        tx([("DELETE FROM alert_counties WHERE alert_id IN (SELECT unnest(?::VARCHAR[]))", [gone]), ("DELETE FROM alerts WHERE alert_id IN (SELECT unnest(?::VARCHAR[]))", [gone])])
        marks.unack(gone)
    w("DELETE FROM alert_history WHERE recorded_at < ?", [old])

# ---------- replays ----------
def start_replay(event_id):
    if event_id not in {ev["id"] for ev in C.REPLAY_EVENTS}: return None   # only the events listed in config, never a path from the request
    path = C.REPLAY / f"{event_id}.json"
    if not path.exists(): return None
    ev = json.loads(path.read_text())
    clear_replay()
    if ev.get("kind") == "news":
        from . import news
        new = news.replay(ev)
    else: new = ingest(ev["alerts"], ev["source"], is_replay=True)
    return {"id": ev["id"], "label": ev["label"], "valid": ev["valid"], "source": ev["source"], "kind": ev.get("kind", "weather"), "new": new}

def clear_replay():
    marks.unack([r["alert_id"] for r in q("SELECT alert_id FROM alerts WHERE is_replay")])
    w("DELETE FROM alert_counties WHERE alert_id IN (SELECT alert_id FROM alerts WHERE is_replay)")
    w("DELETE FROM alerts WHERE is_replay")
    w("DELETE FROM news_articles WHERE is_replay"); w("DELETE FROM news_hits WHERE is_replay")

# ---------- reading ----------
def current(scope="focus"):
    """Open and acknowledged alerts of every kind as one scope sees them, largest first. An event over counties (a weather
    warning, a volcano notice) is kept over the counties above the floor in that scope. A county's total is the supplier's
    own spend for a supplier news signal, otherwise the county's spend in the scope.

    The life of each alert is here too, the same for every account: began, first_seen, changed_at, last_change (the
    newest row of its history that is a change to the condition), found_running, hours_running, quiet (unchanged for
    config.ALERT_ONGOING_DAYS or more). acked_by and acked_at come from the accounts file. mark() adds what depends on
    who is looking. sites.tie() adds the supplier sites near the event when that module has data."""
    spend = monitored(scope)
    base = spend if scope == "focus" else {**monitored(), **spend}   # news is raised on the five sectors and shown in both scopes
    cos = {}
    for r in q("""SELECT ac.alert_id, a.kind, ac.fips, c.name, c.state, ac.amount FROM alert_counties ac JOIN alerts a USING (alert_id)
                  LEFT JOIN counties c USING (fips) WHERE a.status IN ('OPEN','ACK')"""):
        if r["kind"] != "news" and r["fips"] not in spend: continue
        total = spend[r["fips"]] if r["kind"] != "news" else r["amount"] if r["amount"] is not None else base.get(r["fips"])
        cos.setdefault(r["alert_id"], []).append({"fips": r["fips"], "name": r["name"], "state": r["state"], "total": total})
    nsup = {r["alert_id"]: r["n"] for r in q(f"""SELECT ac.alert_id, count(DISTINCT s.recipient) n FROM alert_counties ac JOIN {tables(scope)['suppliers']} s USING (fips)
                                                 WHERE ac.fips IN (SELECT unnest(?::VARCHAR[])) GROUP BY 1""", [list(spend)])}
    rows = q("SELECT * FROM alerts WHERE status IN ('OPEN','ACK')")
    ids = [r["alert_id"] for r in rows]; last = {}
    for h in q("SELECT alert_id, change, changed_at, level, from_level FROM alert_history WHERE change <> 'acknowledged' AND alert_id IN (SELECT unnest(?::VARCHAR[])) ORDER BY recorded_at, changed_at", [ids or [""]]):
        last[h["alert_id"]] = {"change": h["change"], "changed_at": stamp(h["changed_at"]), "level": h["level"], "from_level": h["from_level"]}
    who = marks.acks(ids) if any(r["status"] == "ACK" for r in rows) else {}
    now = _now(); out = []
    for r in rows:
        r.pop("acked_by", None); r.pop("acked_at", None)   # a database not migrated yet
        r["counties"] = sorted(cos.get(r["alert_id"], []), key=lambda c: -(c["total"] or 0))
        d = json.loads(r.pop("detail") or "null"); r["geometry"] = json.loads(r["geometry"]) if r.get("geometry") else None
        r["news"] = {k: v for k, v in d.items() if k not in ("titles", "votes")} if d and r["kind"] == "news" else None
        r["detail"] = d if r["kind"] != "news" else None
        r["level"] = r.get("level") or LEVEL_OF.get(r["severity"]) or ("signal" if r["kind"] == "news" else "orange")
        if r["kind"] != "news":
            if not r["counties"]: continue
            r.update(dollars_at_risk=sum(c["total"] for c in r["counties"]), county_count=len(r["counties"]), supplier_count=nsup.get(r["alert_id"], 0))
        elif d and d.get("basis") == "county": r["dollars_at_risk"] = sum(c["total"] or 0 for c in r["counties"])
        began = r["began"] or when(r["effective"]); changed = r["changed_at"] or r["first_seen"] or now
        mine = who.get(r["alert_id"]) if r["status"] == "ACK" else None
        r.update(began=stamp(began), first_seen=stamp(r["first_seen"]), changed_at=stamp(changed), closed_at=stamp(r["closed_at"]), found_running=bool(r["found_running"]),
                 last_change=last.get(r["alert_id"]) or ({"change": r["last_change"], "changed_at": stamp(changed), "level": r["level"], "from_level": None} if r["last_change"] else None),
                 hours_running=round(max(0.0, (now - began).total_seconds()) / 3600, 1) if began else None,
                 quiet=(now - changed).total_seconds() >= C.ALERT_ONGOING_DAYS * 86400,
                 acked_by=mine[0] if mine else None, acked_at=mine[1] if mine else None)
        out.append(r)
    sites.tie(out, scope)
    return sorted(out, key=lambda r: -(r["dollars_at_risk"] or 0))

def mark(alerts, seen_at=None):
    """Add what depends on who is looking to alerts from current(). seen_at is the time this account last marked the
    alert list as seen (kept in the accounts file, marks.py), or None for an account that never has.

      new_for_you  the alert is open and changed after seen_at. An account that has never marked the list is treated
                   as having looked config.ALERT_ONGOING_DAYS ago, so a first visit is not a wall of "new".
      standing     it is open, unacknowledged and red. A red condition is never folded into the quiet list, however
                   long it has stood unchanged: it leaves the main list when it ends, is lowered or is acknowledged.
      ongoing      it belongs in the quiet list: it is acknowledged, or it is quiet (unchanged for ALERT_ONGOING_DAYS),
                   holds no change this account has not seen and is not standing.
    Replay alerts are never ongoing: a replay is on screen because someone just started it."""
    now = _now(); floor = now - datetime.timedelta(days=C.ALERT_ONGOING_DAYS)
    seen_at = when(seen_at) or floor
    for a in alerts:
        changed = when(a["changed_at"]) or now
        a["new_for_you"] = not a["is_replay"] and a["status"] == "OPEN" and changed > seen_at
        a["standing"] = not a["is_replay"] and a["status"] == "OPEN" and a["level"] == "red"
        a["ongoing"] = not a["is_replay"] and (a["status"] == "ACK" or (a["quiet"] and not a["new_for_you"] and not a["standing"]))
    return alerts

def history(days=30, limit=200, alert_id=None, scope=None):
    """The changes to live alerts in the last `days` days, newest first: opened, reopened, raised, lowered, closed,
    acknowledged. Ended alerts are included: their rows are kept. Each row: alert_id, kind, event, change, changed_at,
    recorded_at, level, from_level, found_running, status (the alert's status now), began, counties (how many it holds).
    changed_at is the time the change counts from; for an alert found already running that is the condition's own
    start, and recorded_at is when this system wrote the row. With a scope, only alerts that touch a county above the
    floor in it."""
    where, params = ["h.changed_at >= ?"], [_now() - datetime.timedelta(days=days)]
    if alert_id is not None: where.append("h.alert_id = ?"); params.append(alert_id)
    if scope is not None:
        where.append("(a.kind = 'news' OR EXISTS (SELECT 1 FROM alert_counties ac WHERE ac.alert_id = h.alert_id AND ac.fips IN (SELECT unnest(?::VARCHAR[]))))"); params.append(list(monitored(scope)))
    rows = q(f"""SELECT h.alert_id, a.kind, a.event, h.change, h.changed_at, h.recorded_at, h.level, h.from_level, h.found_running, a.status, a.effective AS began, a.county_count AS counties, h.note
                 FROM alert_history h JOIN alerts a USING (alert_id) WHERE {' AND '.join(where)} ORDER BY h.changed_at DESC, h.recorded_at DESC, h.alert_id LIMIT ?""", params + [int(limit)])
    for r in rows: r["changed_at"], r["recorded_at"] = stamp(r["changed_at"]), stamp(r["recorded_at"])
    return rows

def changed_since(t):
    """Ids of live alerts opened again or raised since `t` on this system's clock, for the message a poll sends to open dashboards."""
    return [r["alert_id"] for r in q("SELECT DISTINCT alert_id FROM alert_history WHERE recorded_at >= ? AND change IN ('reopened', 'raised') ORDER BY 1", [t])]

def in_effect(a, now=None):
    """The source's own window of an alert in words: 'from 2026-12-20 21:00 UTC (starts in 19 hours) until 2027-01-07 22:55 UTC'."""
    now = now or _now(); start, end = when(a["effective"]), when(a["expires"])
    show = lambda t: t.strftime("%Y-%m-%d %H:%M UTC")
    def gap(d):
        h = abs(d.total_seconds()) / 3600
        return f"{max(1, round(h * 60))} minutes" if h < 1 else f"{round(h)} hour{'' if round(h) == 1 else 's'}" if h < 48 else f"{round(h / 24)} days"
    out = "start not given" if start is None else f"from {show(start)} (starts in {gap(start - now)})" if start > now else f"since {show(start)} ({gap(now - start)} ago)"
    return out + (" with no end time given by the source" if end is None else f" until {show(end)}" + (" (that time has passed; the source still lists it)" if end < now else ""))

# ---------- briefs ----------
def _show(t):
    d = when(t)
    return d.strftime("%Y-%m-%d %H:%M UTC") if d else str(t or "n/a")

def _life(a):
    lc = a.get("last_change") or {}
    seen = f"already running when this system first saw it, {_show(a['first_seen'])}" if a["found_running"] else f"first seen here {_show(a['first_seen'])}"
    moved = "" if lc.get("change") in (None, "opened") else f"; {lc['change']}" + (f" from {lc['from_level']} to {lc['level']}" if lc.get("from_level") else "") + f" {_show(lc['changed_at'])}"
    return f"- Life of this alert: {seen}{moved}" + (f"; acknowledged by {a['acked_by']} {_show(a['acked_at'])}" if a.get("acked_by") else "")

def _sites(a):
    near = a.get("near") or []
    if not near: return []
    return ["", "## Second-tier sites near the event", "", a.get("near_note") or ""] + [f"- {s['text']}" for s in near[:12]] + ([f"- and {len(near) - 12} more"] if len(near) > 12 else [])

# What would change the picture, by kind: the fifth of the five lines. A kind not named here gets the last one.
WOULD_CHANGE = {"weather": "the Weather Service ending, extending or upgrading the warning. It is read every 5 minutes and each change is recorded.",
                "volcano": "the source raising or lowering the level, or ash reaching or leaving the counties. It is read every 15 minutes.",
                "earthquake": "a revised magnitude or impact level, a ShakeMap that redraws the area of strong shaking, or aftershocks. An earthquake stays listed for seven days.",
                "tsunami": "the warning centre upgrading, downgrading or cancelling the message. A cancellation ends the alert.",
                "cyclone": "the next advisory (every six hours, every three near land): the track moving, the forecast wind changing, or the 72-hour window reaching more counties.",
                "news": "more articles (each extends it), an official source confirming or denying it, or 36 hours with no new article, which clears it.",
                None: "the source changing or ending its report. Each change is recorded in the alert's history."}

def five_lines(a, scope="focus"):
    """The five lines every brief opens with, the same for every kind of alert: what, where, what is in its path, how
    old and how sure, what would change the picture."""
    cos = a["counties"]; d = a.get("detail") or {}; n = a.get("news") or {}; news = a["kind"] == "news"
    names = ", ".join(f"{c['name']}, {c['state']}" for c in cos[:3]) + (f" and {len(cos) - 3} more" if len(cos) > 3 else "")
    what = f"{a['event']}: an unverified news signal ({n.get('n_titles', '?')} headlines, sorted as {n.get('category', 'other')})" if news else \
           f"{a['event']}, {a['level']}" + (f" (the source says {a['severity']})" if a.get("severity") else "") + f", from {a['source']}"
    where = (f"{len(cos)} {'county' if len(cos) == 1 else 'counties'}: {names}" if cos else "no tracked county is named in the coverage") + \
            (". The source drew an area smaller than the counties" if d.get("footprint") == "polygon" else "")
    money = "all Defense prime contracts" if scope == "all" else "Defense contracts in the five sectors"
    inside = a.get("near_inside") or 0; near = a.get("near") or []
    path = (f"{_usd(a['dollars_at_risk'])} of {money} performed in those counties ({C.WINDOW_LABEL})" if cos and a.get("dollars_at_risk") is not None else "no dollars can be tied to it") + \
           (f"; {inside} second-tier site{'' if inside == 1 else 's'} inside the drawn area ({', '.join(s['name'] for s in near if s['inside'])[:160]})" if inside else
            f"; {a.get('near_total', len(near))} second-tier sites in those counties, none placed inside a drawn area" if near else "")
    age = ("a replay of a past event applied to today's data" if a["is_replay"] else
           (f"running {round(a['hours_running'])} hours" if a.get("hours_running") is not None and a["hours_running"] >= 1 else "under an hour old") +
           ("; already running when this system first saw it" if a.get("found_running") else ""))
    sure = "Not verified: news coverage located by an automatic tagger and sorted by a language model" if news else "An official notice, as its source published it"
    return ["## In five lines", "", f"- **What:** {what}.", f"- **Where:** {where}.", f"- **In its path:** {path}. Dollars are contract obligations, not a damage estimate.",
            f"- **How old, how sure:** {age}. {sure}.", f"- **What would change this:** {WOULD_CHANGE.get(a['kind'], WOULD_CHANGE[None])}", ""]

def brief(alert_id, scope="focus"):
    a = next((x for x in current(scope) if x["alert_id"] == alert_id), None)
    if not a: return None
    replay = " (REPLAY of a past event)" if a["is_replay"] else ""
    if a["kind"] == "news":
        text = news_brief(a, replay); head, _, rest = text.partition("\n\n")
        return head + "\n\n" + "\n".join(five_lines(a, scope)) + "\n" + rest
    d = a.get("detail") or {}
    what = "All Defense prime contract obligations" if scope == "all" else "Monitored DoD obligations (five sectors)"
    lines = [f"# {a['event']}{replay}", "", a["headline"] or "", ""] + five_lines(a, scope) + ["## Detail", "",
             f"- Source: {a['source']}" + (f" {d['url']}" if str(d.get("url") or "").startswith("https://") else ""),
             f"- Level: {a['level']}" + (f" (the source says {a['severity']})" if a.get("severity") else ""),
             f"- In effect: {a['effective']} to {a['expires']}" if a["is_replay"] else f"- In effect: {in_effect(a)}"]
    if not a["is_replay"]: lines.append(_life(a))
    if d.get("areas"): lines.append(f"- Areas named by the source: {d['areas']}")
    if d.get("counties_note"): lines.append(f"- How the counties are tied: {d['counties_note']}" + (f" {d['level_note']}" if d.get("level_note") else ""))
    if d.get("footprint") == "polygon": lines.append("- The source drew an area for this event. It is smaller than the counties listed; the counties are those it touches.")
    lines += [f"- {what} in affected counties ({C.WINDOW_LABEL}): {_usd(a['dollars_at_risk'])}",
              f"- Counties above the ${C.SPEND_FLOOR/1e6:.0f}M floor: {a['county_count']}", f"- Known suppliers in those counties: {a['supplier_count']}", "", "## Counties", ""]
    lines += [f"- {c['name']}, {c['state']} ({c['fips']}): {_usd(c['total'])}" for c in a["counties"]]
    sup = q(f"""SELECT recipient, sum(amount) amt, string_agg(DISTINCT sector, ', ') sectors FROM {tables(scope)['suppliers']} WHERE fips IN (SELECT unnest(?::VARCHAR[]))
                GROUP BY 1 ORDER BY 2 DESC LIMIT 10""", [[c["fips"] for c in a["counties"]]])
    if sup: lines += ["", "## Largest suppliers in the affected counties", ""] + [f"- {s['recipient']}: {_usd(s['amt'])}" + ("" if scope == "all" else f" ({s['sectors']})") for s in sup]
    if sup and scope == "all": lines += ["", "Supplier lists are held for the 25 largest counties and any county opened since, so this list is partial."]
    lines += _sites(a)
    if d.get("instruction"): lines += ["", "## What the source tells people to do", "", d["instruction"]]
    lines += ["", "---", "Dollars are contract obligations for work performed in the county, not an estimate of damage."]
    return "\n".join(lines) + "\n"

def _usd(v): return "n/a" if v is None else f"${v/1e12:.2f}T" if abs(v) >= 1e12 else f"${v/1e9:.2f}B" if abs(v) >= 1e9 else f"${v/1e6:.1f}M"

def news_brief(a, replay):
    n = a["news"]; by_supplier = n["basis"] == "supplier"
    lines = [f"# News signal, unverified: {a['event']}{replay}", "",
             "This is a signal from news coverage, sorted by a language model. Nobody has confirmed it. Read the articles before acting on it.", "",
             f"- Source: {a['source']}", f"- First article: {a['effective']}", f"- Clears: {a['expires']} unless more articles arrive",
             f"- Coverage: {n['n_articles']} articles, {n['n_titles']} distinct headlines"]
    if not a["is_replay"]: lines.append(_life(a))
    if by_supplier:
        lines.append(f"- Why it was raised: the headline names {n['supplier']}, a tracked supplier, and was sorted as: {n['category']}")
        lines.append(f"- {n['supplier']} obligations in the counties below ({C.WINDOW_LABEL}): {_usd(a['dollars_at_risk'])}" if a["counties"] else
                     f"- No tracked site is named in the coverage. {n['supplier']} has tracked work in {n['sites']} counties ({_usd(n['sites_total'])}, {C.WINDOW_LABEL}).")
    else:
        lines.append(f"- Why it was raised: {n['n_titles']} incident headlines were located in this county within {n['hours']} hours (usual: {n['usual']:.0f}), and were sorted as one incident: {n['category']}")
        if n.get("summary"): lines.append(f"- Model summary of the headlines: {n['summary']}")
        lines.append(f"- Defense contract obligations in the county ({C.WINDOW_LABEL}): {_usd(a['dollars_at_risk'])}. The site is not matched to a supplier, so this is the county total for the view the brief was opened from.")
    if a["counties"]: lines += ["", "## Counties", ""] + [f"- {c['name']}, {c['state']} ({c['fips']}): {_usd(c['total'])}" for c in a["counties"]]
    lines += ["", "## Headlines", ""] + [f"- {x['title']} ({x['source']}, {x['seen']}) {x['url']}" for x in n["articles"]]
    lines += ["", "---", "News data: the GDELT Project, https://www.gdeltproject.org/"]
    return "\n".join(lines) + "\n"
