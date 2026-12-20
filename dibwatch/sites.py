"""Sites: points below the county. A warning is issued for an area, and a county can be much larger than the area, so
an alert lists the sites inside the event's own footprint, or nearest to it, before any county total.

A site is a town where contract work is performed, with a position. Today the only source is the second tier: towns
named as the place of performance in subaward reports, or the subrecipient's address where a report gives no place
(dibwatch/feeds/subawards.py). A site's confidence says how it was placed: 'town' by the town's name, 'zip' by its
ZIP code area, 'county' at the county's centre because the town could not be placed. Prime contracts are known by
county only, so the county totals stay the first figure on every alert and the sites say where inside the county the
second tier sits.

  sites         site_id, kind ('subaward_town'), name, state, fips (county), lon, lat, source, confidence
  site_figures  site_id, measure, value, unit, period, source   one row per figure; figures of different measures are never added

tie() adds to each alert from alerts.current():
  near       the sites tied to the event, closest or largest first; each has site_id, name, state, fips, basis
             ('inside the warned area', 'in a warned county', 'N km from the volcano'), km when a distance is known,
             its figures, and a ready line of text
  near_note  one sentence saying what the list is and what it is not"""
import json
from . import config as C, geo
from .db import q, register

register("""
CREATE TABLE IF NOT EXISTS sites (site_id VARCHAR PRIMARY KEY, kind VARCHAR, name VARCHAR, state VARCHAR, fips VARCHAR, lon DOUBLE, lat DOUBLE, source VARCHAR, confidence VARCHAR);
CREATE TABLE IF NOT EXISTS site_figures (site_id VARCHAR, measure VARCHAR, value DOUBLE, unit VARCHAR, period VARCHAR, source VARCHAR, PRIMARY KEY (site_id, measure));
""")

MEASURE = "subaward_usd"      # the figure sites are ordered by
NEAR_MAX = 12                 # sites listed on one alert; near_total says how many there are
NOTE = ("Second-tier sites: towns named as the place of performance in subaward reports, or the subrecipient's address where a report gives no place. "
        "Subawards are reported by prime contractors, are part of prime obligations and are never added to them.")

def _usd(v):
    if v is None: return "n/a"
    a, sign = abs(v), "-" if v < 0 else ""
    return sign + (f"${a/1e9:.2f}B" if a >= 1e9 else f"${a/1e6:.1f}M" if a >= 1e6 else f"${a/1e3:.0f}K")

def load(fips=None):
    """Sites with their figures, largest first; narrowed to counties when given. Empty when no site feed has run."""
    where, params = ("WHERE s.fips IN (SELECT unnest(?::VARCHAR[]))", [list(fips)]) if fips is not None else ("", [])
    rows = q(f"SELECT s.*, f.value FROM sites s LEFT JOIN site_figures f ON f.site_id = s.site_id AND f.measure = ? {where} ORDER BY f.value DESC NULLS LAST, s.site_id", [MEASURE] + params)
    extra = {}
    if rows:
        for r in q("SELECT site_id, measure, value FROM site_figures WHERE site_id IN (SELECT unnest(?::VARCHAR[]))", [[r["site_id"] for r in rows]]): extra.setdefault(r["site_id"], {})[r["measure"]] = r["value"]
    for r in rows: r["figures"] = extra.get(r["site_id"], {})
    return rows

def has_sites():
    return bool(q("SELECT 1 FROM sites LIMIT 1"))

def _line(s):
    n = s["figures"].get("subrecipients")
    where = f" ({s['basis']})" if s.get("basis") else ""
    return f"{s['name']}, {s['state']}{where}: {_usd(s['value'])} in subawards" + (f" to {int(n)} second-tier supplier{'' if int(n) == 1 else 's'}" if n else "")

def tie(alerts, scope="focus"):
    """Add near and near_note to each alert that is an event over counties. News signals are left alone: a signal names a supplier, not an area."""
    events = [a for a in alerts if a["kind"] != "news" and a.get("counties")]
    if not events or not has_sites(): return alerts
    by_county = {}
    for s in load({c["fips"] for a in events for c in a["counties"]}): by_county.setdefault(s["fips"], []).append(s)
    for a in events:
        cand = [dict(s) for c in a["counties"] for s in by_county.get(c["fips"], [])]
        if not cand: continue
        d = a.get("detail") or {}; geom = a.get("geometry"); rings = geo.polygons(geom)
        for s in cand:
            s["km"] = None
            if s.get("confidence") == "county": s["inside"] = False; s["basis"] = "in a county the event names; the town could not be placed"   # a county centre says nothing about an area inside the county
            elif rings and s["lon"] is not None:
                s["inside"] = geo.inside(geom, s["lon"], s["lat"])
                if not s["inside"]: s["km"] = round(min(geo.ring_km(r, s["lon"], s["lat"]) for r in rings))
                area = "the area of strong shaking (ShakeMap intensity VI or more)" if a["kind"] == "earthquake" else "the forecast cone" if a["kind"] == "cyclone" else "the warned area"
                s["basis"] = f"inside {area}" if s["inside"] else f"about {s['km']} km from {area}"
            elif a.get("lon") is not None and s["lon"] is not None and d.get("origin_name"):   # an event with a point of origin: a volcano
                s["inside"] = False; s["km"] = round(geo.km(a["lon"], a["lat"], s["lon"], s["lat"])); s["basis"] = f"{s['km']} km from {d['origin_name']}"
            else: s["inside"] = False; s["basis"] = "in a county the event names"
        cand.sort(key=lambda s: (not s["inside"], s["km"] if s["km"] is not None else 0, -(s["value"] or 0)) if rings or d.get("origin_name") else (0, 0, -(s["value"] or 0)))
        a["near_total"] = len(cand); a["near_inside"] = sum(1 for s in cand if s["inside"])
        a["near"] = [{"site_id": s["site_id"], "name": s["name"], "state": s["state"], "fips": s["fips"], "lon": s["lon"] if s.get("confidence") != "county" else None, "lat": s["lat"] if s.get("confidence") != "county" else None,
                      "confidence": s.get("confidence"), "inside": s["inside"], "km": s["km"], "basis": s["basis"],
                      "value": s["value"], "figures": s["figures"], "text": _line(s)} for s in cand[:NEAR_MAX]]
        a["near_note"] = NOTE + (" The source drew an area for this event; sites inside it are listed first." if rings else "")
    return alerts
