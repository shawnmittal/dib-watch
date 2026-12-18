"""Turns weather alerts into county matches with dollars at risk. Live polls and replays share this code."""
import datetime, gzip, json
from . import config as C
from .db import q, w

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

def monitored():
    """County -> total monitored spend, for counties above the floor."""
    return {r["fips"]: r["total"] for r in q("SELECT fips, sum(amount) total FROM county_spend WHERE amount > 0 GROUP BY fips HAVING sum(amount) >= ?", [C.SPEND_FLOOR])}

def ingest(alerts, source, is_replay=False):
    """Store alerts that touch monitored counties. Returns the ones not seen before."""
    spend = monitored(); new = []
    known = {r["alert_id"] for r in q("SELECT alert_id FROM alerts")}
    for a in alerts:
        hit = [f for f in a["fips"] if f in spend]
        if not hit: continue
        if a["id"] in known:
            w("UPDATE alerts SET expires=?, status=CASE WHEN status='ENDED' THEN 'OPEN' ELSE status END WHERE alert_id=?", [a["expires"], a["id"]]); continue
        dollars = sum(spend[f] for f in hit)
        nsup = q("SELECT count(DISTINCT recipient) n FROM suppliers WHERE fips IN (SELECT unnest(?))", [hit])[0]["n"]
        w("INSERT INTO alerts VALUES (?,?,?,?,?,?,?,?,?,now(),?,?,?)", [a["id"], a["event"], a["severity"], a["headline"], a["effective"], a["expires"], source, is_replay, "OPEN", dollars, nsup, len(hit)])
        w("INSERT INTO alert_counties VALUES (?,?)", [(a["id"], f) for f in hit], many=True)
        new.append(a["id"])
    return new

def ingest_live(payload):
    alerts = parse_nws(payload)
    new = ingest(alerts, "National Weather Service")
    active = [a["id"] for a in alerts]
    w("UPDATE alerts SET status='ENDED' WHERE NOT is_replay AND status IN ('OPEN','ACK') AND alert_id NOT IN (SELECT unnest(?))", [active or [""]])
    return new, len(alerts)

def save_capture(payload):
    C.CAPTURES.mkdir(parents=True, exist_ok=True)
    name = datetime.datetime.utcnow().strftime("%Y%m%dT%H%M%SZ") + ".json.gz"
    with gzip.open(C.CAPTURES / name, "wt") as f: json.dump(payload, f)
    files = sorted(C.CAPTURES.glob("*.json.gz"))
    for old in files[:-3000]: old.unlink()

def start_replay(event_id):
    path = C.REPLAY / f"{event_id}.json"
    if not path.exists(): return None
    ev = json.loads(path.read_text())
    clear_replay()
    new = ingest(ev["alerts"], ev["source"], is_replay=True)
    return {"id": ev["id"], "label": ev["label"], "valid": ev["valid"], "source": ev["source"], "new": new}

def clear_replay():
    w("DELETE FROM alert_counties WHERE alert_id IN (SELECT alert_id FROM alerts WHERE is_replay)")
    w("DELETE FROM alerts WHERE is_replay")

def current():
    rows = q("SELECT * FROM alerts WHERE status IN ('OPEN','ACK') ORDER BY dollars_at_risk DESC")
    cos = {}
    for r in q("""SELECT ac.alert_id, ac.fips, c.name, c.state, t.total FROM alert_counties ac JOIN alerts a USING (alert_id)
                  LEFT JOIN counties c USING (fips) LEFT JOIN (SELECT fips, sum(amount) total FROM county_spend WHERE amount>0 GROUP BY fips) t USING (fips)
                  WHERE a.status IN ('OPEN','ACK') ORDER BY t.total DESC"""):
        cos.setdefault(r["alert_id"], []).append({"fips": r["fips"], "name": r["name"], "state": r["state"], "total": r["total"]})
    for r in rows:
        r["counties"] = cos.get(r["alert_id"], []); r["first_seen"] = str(r["first_seen"])
    return rows

def brief(alert_id):
    a = next((x for x in current() if x["alert_id"] == alert_id), None)
    if not a: return None
    lines = [f"# {a['event']}{' (REPLAY of a past event)' if a['is_replay'] else ''}", "", a["headline"] or "", "",
             f"- Source: {a['source']}", f"- In effect: {a['effective']} to {a['expires']}",
             f"- Monitored DoD obligations in affected counties ({C.WINDOW_LABEL}): ${a['dollars_at_risk']/1e9:.2f}B",
             f"- Counties above the ${C.SPEND_FLOOR/1e6:.0f}M floor: {a['county_count']}", f"- Known suppliers in those counties: {a['supplier_count']}", "", "## Counties", ""]
    lines += [f"- {c['name']}, {c['state']} ({c['fips']}): ${c['total']/1e9:.2f}B" for c in a["counties"]]
    sup = q("""SELECT recipient, sum(amount) amt, string_agg(DISTINCT sector, ', ') sectors FROM suppliers WHERE fips IN (SELECT fips FROM alert_counties WHERE alert_id=?)
               GROUP BY 1 ORDER BY 2 DESC LIMIT 10""", [alert_id])
    if sup: lines += ["", "## Largest suppliers in the affected counties", ""] + [f"- {s['recipient']}: ${s['amt']/1e9:.2f}B ({s['sectors']})" for s in sup]
    return "\n".join(lines) + "\n"
