"""Turns weather alerts into county matches with dollars at risk. Live polls and replays share this code.

Dollars are counted in one of two scopes. "focus" is the five sectors added up, and is what the sector views show.
"all" is every Defense prime contract, and is what the All DIB view shows. A warning is stored once, with every county
that counts in either scope; which counties and dollars appear is worked out when it is read."""
import gzip, json
from . import config as C
from .db import q, w, tables

def parse_nws(payload):
    """Keep warnings that name at least one county. SAME codes are 6 digits; the last 5 are the county FIPS."""
    out = []
    for f in payload.get("features", []):
        p = f.get("properties", {})
        event = p.get("event") or ""
        if not event.endswith("Warning"): continue
        fips = sorted({c[1:] for c in (p.get("geocode") or {}).get("SAME", []) if len(c) == 6 and c[1:3] in C.STATE_FIPS})
        if not fips: continue
        out.append({"id": p.get("id") or f.get("id"), "event": event, "severity": p.get("severity"), "headline": p.get("headline") or event,
                    "effective": p.get("effective") or p.get("sent"), "expires": p.get("ends") or p.get("expires"), "fips": fips})
    return out

COLS = "alert_id, event, severity, headline, effective, expires, source, is_replay, status, first_seen, dollars_at_risk, supplier_count, county_count, kind, detail"

def monitored(scope="focus"):
    """County -> Defense contract dollars in the scope, for counties above the floor."""
    # only counties the map knows: spending is also reported for a few places (territories, renamed Alaska areas) that have no shape or name here
    if scope == "all": return {r["fips"]: r["amount"] for r in q("SELECT fips, amount FROM all_spend JOIN counties USING (fips) WHERE amount >= ?", [C.SPEND_FLOOR])}
    return {r["fips"]: r["total"] for r in q("SELECT fips, sum(amount) total FROM county_spend JOIN counties USING (fips) WHERE amount > 0 GROUP BY fips HAVING sum(amount) >= ?", [C.SPEND_FLOOR])}

def ingest(alerts, source, is_replay=False):
    """Store alerts that touch a county counted in either scope. Returns the ones not seen before."""
    spend = monitored(); wide = set(spend) | set(monitored("all")); new = []
    known = {r["alert_id"] for r in q("SELECT alert_id FROM alerts")}
    for a in alerts:
        hit = [f for f in a["fips"] if f in wide]
        if not hit: continue
        if a["id"] in known:
            w("""UPDATE alerts SET expires=?, acked_by=CASE WHEN status='ENDED' THEN NULL ELSE acked_by END, acked_at=CASE WHEN status='ENDED' THEN NULL ELSE acked_at END,
                 status=CASE WHEN status='ENDED' THEN 'OPEN' ELSE status END WHERE alert_id=?""", [a["expires"], a["id"]])
        else:   # the three stored figures are the five-sector ones; current() works out the figures for the scope being read
            focus = [f for f in hit if f in spend]
            nsup = q("SELECT count(DISTINCT recipient) n FROM suppliers WHERE fips IN (SELECT unnest(?::VARCHAR[]))", [focus])[0]["n"]
            w(f"INSERT INTO alerts ({COLS}) VALUES (?,?,?,?,?,?,?,?,?,now(),?,?,?,'weather',NULL)",
              [a["id"], a["event"], a["severity"], a["headline"], a["effective"], a["expires"], source, is_replay, "OPEN", sum(spend[f] for f in focus), nsup, len(focus)])
            new.append(a["id"]); known.add(a["id"])
        w("INSERT INTO alert_counties (alert_id, fips) SELECT ?, f FROM (SELECT unnest(?::VARCHAR[]) AS f) WHERE f NOT IN (SELECT fips FROM alert_counties WHERE alert_id = ?)", [a["id"], hit, a["id"]])
    return new

def ingest_live(payload):
    alerts = parse_nws(payload)
    new = ingest(alerts, "National Weather Service")
    active = [a["id"] for a in alerts]
    w("UPDATE alerts SET status='ENDED' WHERE kind='weather' AND NOT is_replay AND status IN ('OPEN','ACK') AND alert_id NOT IN (SELECT unnest(?))", [active or [""]])
    return new, len(alerts)

def save_capture(payload):
    C.CAPTURES.mkdir(parents=True, exist_ok=True)
    name = C.utcnow().strftime("%Y%m%dT%H%M%SZ") + ".json.gz"
    with gzip.open(C.CAPTURES / name, "wt") as f: json.dump(payload, f)
    files = sorted(C.CAPTURES.glob("*.json.gz"))
    for old in files[:-3000]: old.unlink()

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
    w("DELETE FROM alert_counties WHERE alert_id IN (SELECT alert_id FROM alerts WHERE is_replay)")
    w("DELETE FROM alerts WHERE is_replay")
    w("DELETE FROM news_articles WHERE is_replay"); w("DELETE FROM news_hits WHERE is_replay")

def current(scope="focus"):
    """Open alerts of both kinds as one scope sees them, largest first. A weather warning is kept over the counties above the floor
    in that scope. A county's total is the supplier's own spend for a supplier news signal, otherwise the county's spend in the scope."""
    spend = monitored(scope)
    base = spend if scope == "focus" else {**monitored(), **spend}   # news is raised on the five sectors and shown in both scopes
    cos = {}
    for r in q("""SELECT ac.alert_id, a.kind, ac.fips, c.name, c.state, ac.amount FROM alert_counties ac JOIN alerts a USING (alert_id)
                  LEFT JOIN counties c USING (fips) WHERE a.status IN ('OPEN','ACK')"""):
        if r["kind"] == "weather" and r["fips"] not in spend: continue
        total = spend[r["fips"]] if r["kind"] == "weather" else r["amount"] if r["amount"] is not None else base.get(r["fips"])
        cos.setdefault(r["alert_id"], []).append({"fips": r["fips"], "name": r["name"], "state": r["state"], "total": total})
    nsup = {r["alert_id"]: r["n"] for r in q(f"""SELECT ac.alert_id, count(DISTINCT s.recipient) n FROM alert_counties ac JOIN {tables(scope)['suppliers']} s USING (fips)
                                                 WHERE ac.fips IN (SELECT unnest(?::VARCHAR[])) GROUP BY 1""", [list(spend)])}
    out = []
    for r in q("SELECT * FROM alerts WHERE status IN ('OPEN','ACK')"):
        r["counties"] = sorted(cos.get(r["alert_id"], []), key=lambda c: -(c["total"] or 0)); r["first_seen"] = str(r["first_seen"]); r["acked_at"] = r["acked_at"] and r["acked_at"].strftime("%Y-%m-%dT%H:%M:%SZ")
        d = json.loads(r.pop("detail") or "null")
        r["news"] = {k: v for k, v in d.items() if k not in ("titles", "votes")} if d else None
        if r["kind"] == "weather":
            if not r["counties"]: continue
            r.update(dollars_at_risk=sum(c["total"] for c in r["counties"]), county_count=len(r["counties"]), supplier_count=nsup.get(r["alert_id"], 0))
        elif d and d.get("basis") == "county": r["dollars_at_risk"] = sum(c["total"] or 0 for c in r["counties"])
        out.append(r)
    return sorted(out, key=lambda r: -(r["dollars_at_risk"] or 0))

def brief(alert_id, scope="focus"):
    a = next((x for x in current(scope) if x["alert_id"] == alert_id), None)
    if not a: return None
    replay = " (REPLAY of a past event)" if a["is_replay"] else ""
    if a["kind"] == "news": return news_brief(a, replay)
    what = "All Defense prime contract obligations" if scope == "all" else "Monitored DoD obligations (five sectors)"
    lines = [f"# {a['event']}{replay}", "", a["headline"] or "", "",
             f"- Source: {a['source']}", f"- In effect: {a['effective']} to {a['expires']}",
             f"- {what} in affected counties ({C.WINDOW_LABEL}): {_usd(a['dollars_at_risk'])}",
             f"- Counties above the ${C.SPEND_FLOOR/1e6:.0f}M floor: {a['county_count']}", f"- Known suppliers in those counties: {a['supplier_count']}", "", "## Counties", ""]
    lines += [f"- {c['name']}, {c['state']} ({c['fips']}): {_usd(c['total'])}" for c in a["counties"]]
    sup = q(f"""SELECT recipient, sum(amount) amt, string_agg(DISTINCT sector, ', ') sectors FROM {tables(scope)['suppliers']} WHERE fips IN (SELECT unnest(?::VARCHAR[]))
                GROUP BY 1 ORDER BY 2 DESC LIMIT 10""", [[c["fips"] for c in a["counties"]]])
    if sup: lines += ["", "## Largest suppliers in the affected counties", ""] + [f"- {s['recipient']}: {_usd(s['amt'])}" + ("" if scope == "all" else f" ({s['sectors']})") for s in sup]
    if sup and scope == "all": lines += ["", "Supplier lists are held for the 25 largest counties and any county opened since, so this list is partial."]
    return "\n".join(lines) + "\n"

def _usd(v): return "n/a" if v is None else f"${v/1e12:.2f}T" if abs(v) >= 1e12 else f"${v/1e9:.2f}B" if abs(v) >= 1e9 else f"${v/1e6:.1f}M"

def news_brief(a, replay):
    n = a["news"]; by_supplier = n["basis"] == "supplier"
    lines = [f"# News signal, unverified: {a['event']}{replay}", "",
             "This is a signal from news coverage, sorted by a language model. Nobody has confirmed it. Read the articles before acting on it.", "",
             f"- Source: {a['source']}", f"- First article: {a['effective']}", f"- Clears: {a['expires']} unless more articles arrive",
             f"- Coverage: {n['n_articles']} articles, {n['n_titles']} distinct headlines"]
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
    lines += ["", "News data: the GDELT Project, https://www.gdeltproject.org/"]
    return "\n".join(lines) + "\n"
