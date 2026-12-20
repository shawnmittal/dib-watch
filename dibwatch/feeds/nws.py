"""National Weather Service warnings in force, by county.

Source: https://api.weather.gov/alerts/active?severity=Severe,Extreme  (GeoJSON with CAP fields; one request).

Kept: status Actual, not a cancellation, an event whose name ends in "Warning", and at least one county.

One alert per event, not per message. The Weather Service sends a new message, with a new id, each time it continues
or updates a warning, so the alert's id is the event's own key from its VTEC line: office, phenomenon, significance,
event number, and the year. A later message refreshes the alert and does not raise a new one. The segments of one event
(different zones, different end times) are merged: every county, the earliest start, the latest end, the highest
severity. A segment that cancels, expires or upgrades its part (VTEC action CAN, EXP or UPG) is left out. A message
with no VTEC line is keyed by its product and event name.

Counties come from the SAME codes (6 digits; the last 5 are the county FIPS), then from UGC county codes, then, for a
message that gives only a polygon, from the counties whose centre lies inside it (or, for an area smaller than a
county, the one county whose centre is nearest). The polygon is kept with the alert:
it is what the warning actually covers, which for a tornado or flash flood warning is much less than the counties.

Level, on the scale every alert kind shares:  Extreme -> red, Severe -> orange. (Moderate and Minor are not requested.)"""
import json, re
from .. import alerts as A, config as C, geo, http
from ..db import q, set_meta
from . import _base

NAME = "nws"
LABEL = "Weather Service warnings"
NOTE = "National Weather Service warnings in force at Severe or Extreme, by county."
ORDER = 200
ABOUT = {"title": "Weather Service warnings", "publisher": "National Weather Service", "pages": [("Active alerts", "https://www.weather.gov/alerts")], "terms": "Weather Service information is in the public domain unless noted otherwise; it may not be presented as official material once changed.",
         "ties": ["counties", "sites"], "alerts": ["red", "orange"], "held": ("SELECT count(*) FROM alerts WHERE kind = 'weather' AND NOT is_replay AND status IN ('OPEN', 'ACK')", "open warnings"),
         "newest": "SELECT max(first_seen) FROM alerts WHERE kind = 'weather' AND NOT is_replay"}   # what the feed is, for the feed page (dibwatch/runs.py)
POLL_SECONDS = C.POLL_SECONDS
ALERT_KIND = "weather"
SOURCE = "National Weather Service"
URL = "https://api.weather.gov/alerts/active?severity=Severe,Extreme"
SEV_ORDER = ["Minor", "Moderate", "Severe", "Extreme"]
VTEC = re.compile(r"/[A-Z]\.([A-Z]{3})\.([A-Z]{4})\.([A-Z]{2})\.([A-Z])\.(\d{4})\.")
ENDING = {"CAN", "EXP", "UPG"}
NEAREST_KM = 150   # how far the nearest county centre may be from an area that holds none

# ---------- parsing (no network, no database unless a message has only a polygon) ----------
def _key(p):
    """(the event's own key, the VTEC action). '/O.CON.KFWD.WS.W.0012.000000T0000Z-261220T0600Z/' -> ('nws:KFWD.WS.W.0012:2026', 'CON')."""
    params = p.get("parameters") or {}
    for v in params.get("VTEC") or []:
        m = VTEC.match(v)
        if m: return "nws:" + ".".join(m.groups()[1:]) + ":" + str(p.get("sent") or p.get("effective") or "")[:4], m.group(1)
    product = (params.get("AWIPSidentifier") or [p.get("senderName") or "nws"])[0]
    return f"nws:{product}:{re.sub(r'[^a-z0-9]+', '-', str(p.get('event') or '').lower()).strip('-')}", None

def _counties(p, geometry, centres):
    codes = p.get("geocode") or {}
    fips = {c[1:] for c in codes.get("SAME") or [] if len(c) == 6 and c[1:3] in C.STATE_FIPS}
    if not fips: fips = {C.STATE_ABBR[u[:2]] + u[3:] for u in codes.get("UGC") or [] if len(u) == 6 and u[2] == "C" and u[:2] in C.STATE_ABBR}
    if not fips and geometry:
        cents = centres(); fips = {f for f, x, y in cents if geo.inside(geometry, x, y)}
        rings = geo.polygons(geometry)
        if not fips and rings and cents:   # an area smaller than a county holds no county centre: take the county whose centre is nearest
            px, py = sum(x for x, _ in rings[0]) / len(rings[0]), sum(y for _, y in rings[0]) / len(rings[0])
            f, d = min(((f, geo.km(px, py, x, y)) for f, x, y in cents), key=lambda t: t[1])
            if d <= NEAREST_KM: fips = {f}
    return fips

def parse(payload, skipped=None, centres=None):
    """The API's FeatureCollection -> one record per event: id, event, severity, headline, effective, expires, fips,
    geometry and the fields that go in the alert's detail. What is left out is counted in skipped (a dict)."""
    skipped = skipped if skipped is not None else {}
    def count(why): skipped[why] = skipped.get(why, 0) + 1
    cache = []
    def cents():   # county centres, read once and only if some message has a polygon and no codes
        if not cache: cache.append(centres() if centres else [(r["fips"], r["lon"], r["lat"]) for r in q("SELECT fips, lon, lat FROM counties WHERE lon IS NOT NULL")])
        return cache[0]
    by = {}
    for f in (payload or {}).get("features") or []:
        p = f.get("properties") or {}
        event = p.get("event") or ""
        if p.get("status") not in (None, "Actual"): count("not Actual"); continue
        if p.get("messageType") == "Cancel": count("cancelled"); continue
        if not event.endswith("Warning"): count("not a warning"); continue
        key, action = _key(p)
        if action in ENDING: count("segment ending"); continue
        geometry = f.get("geometry") or None
        fips = _counties(p, geometry, cents)
        if not fips: count("no county"); continue
        sev = p.get("severity") if p.get("severity") in SEV_ORDER else "Severe"
        params = p.get("parameters") or {}
        r = {"id": key, "event": event, "severity": sev, "headline": (params.get("NWSheadline") or [None])[0] or p.get("headline") or event,
             "effective": _base.utc(p.get("onset") or p.get("effective") or p.get("sent")), "expires": _base.utc(p.get("ends") or p.get("expires")),
             "sent": _base.utc(p.get("sent")), "fips": set(fips), "polygons": geo.polygons(geometry), "areas": [a.strip() for a in str(p.get("areaDesc") or "").split(";") if a.strip()],
             "url": p.get("@id") or f.get("id"), "sender": p.get("senderName"), "urgency": p.get("urgency"), "certainty": p.get("certainty"), "messages": 1,
             "instruction": " ".join(str(p.get("instruction") or "").split())[:600] or None}
        old = by.get(key)
        if not old: by[key] = r; continue
        # another segment of the same event: one record, with every county, the widest times and the highest severity
        if SEV_ORDER.index(r["severity"]) > SEV_ORDER.index(old["severity"]):
            for k in ("severity", "headline", "url", "urgency", "certainty", "instruction"): old[k] = r[k]
        old["fips"] |= r["fips"]; old["polygons"] += r["polygons"]; old["messages"] += 1
        old["areas"] = list(dict.fromkeys(old["areas"] + r["areas"]))
        old["effective"] = min(filter(None, (old["effective"], r["effective"])), default=None)
        old["expires"] = max(filter(None, (old["expires"], r["expires"])), default=None)
        old["sent"] = max(filter(None, (old["sent"], r["sent"])), default=None)
    out = []
    for r in by.values():
        polys = r.pop("polygons")
        r["fips"] = sorted(r["fips"])
        r["geometry"] = {"type": "MultiPolygon", "coordinates": [[ring] for ring in polys]} if polys else None
        r["detail"] = {"areas": "; ".join(r.pop("areas"))[:600], "url": r.pop("url"), "sender": r.pop("sender"), "urgency": r.pop("urgency"), "certainty": r.pop("certainty"),
                       "updated": r.pop("sent"), "messages": r.pop("messages"), "instruction": r.pop("instruction"), "footprint": "polygon" if polys else "counties"}
        out.append(r)
    return out

# ---------- fetching and storing ----------
def poll():
    """One pass: the warnings in force now. Alerts the Weather Service no longer lists are ended. Returns the ids of new alerts."""
    raw = http.fetch(URL, headers={"Accept": "application/geo+json"}, tries=2, timeout=40)
    _base.capture(NAME, "active", raw, keep=3000)
    skipped = {}
    events = parse(json.loads(raw), skipped)
    r = A.ingest_live(events, SOURCE)
    set_meta(f"{NAME}:in_force", len(events)); set_meta(f"{NAME}:skipped", json.dumps(skipped, sort_keys=True))
    return r["new"]

def counts():
    return {"warnings": int(A.get_meta_int(f"{NAME}:in_force"))}
