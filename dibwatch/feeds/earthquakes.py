"""Earthquakes in or near the United States, by county: the USGS past-week lists, the PAGER impact level, and the ShakeMap area of strong shaking.

Source. US Geological Survey, Earthquake Hazards Program. Terms, from
https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits (read 2026-12-20): "USGS-authored or
produced data and information are considered to be in the U.S. Public Domain", and "When using information from USGS
information products, publications, or websites, we ask that proper credit be given." No key and no account. The feed
page (https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php) says of the past-week lists: "Updated every minute."

  https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_week.geojson          every earthquake of magnitude 4.5 or more, past 7 days, worldwide
  https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/significant_week.geojson  the "significant" ones, which is how a smaller earthquake with a PAGER level of yellow or higher arrives
  https://earthquake.usgs.gov/earthquakes/feed/v1.0/detail/<id>.geojson               one event's products; read only to find its ShakeMap
  .../pdl/products/<the ShakeMap's id>/contents/download/cont_mmi.json                the ShakeMap's lines of equal intensity, 1 to 45 KB

Both lists are read on every pass (two requests, about 80 KB). An event page and a contour file are read only for an
earthquake that is kept, has a ShakeMap, and has changed at the source since they were last read.

Kept. An earthquake (the lists also carry explosions and quarry blasts, which are counted and left out) whose epicentre
is inside a county's shape or within REACH_KM of a county's outline. The reach grows with magnitude: 30 km under
magnitude 5.5, 60 km under 6.5, 150 km under 7.5, 300 km from 7.5. Everything else in the lists is counted as far from
any county and not stored. There is no test on size beyond the lists' own: magnitude 4.5, or "significant".

Current. An earthquake is current while it is in the lists, which is seven days from its origin time. One that USGS
deletes, or revises to under magnitude 4.5 and not significant, stops being current at the next pass. Its row stays.

Level, on the scale every alert kind shares.
  USGS's PAGER alert level as given: green, yellow, orange, red. PAGER is an estimate of deaths and losses, issued some
  20 to 30 minutes after a large earthquake and revised afterwards.
  No PAGER level yet and magnitude 6.5 or more: yellow, as a stand-in until PAGER says otherwise; level_basis says so.
  This is our reading, not the source's.
  No PAGER level and under magnitude 6.5: none.
raw_level keeps PAGER's own word, NULL where there is none.

Counties. Each stored tie says why in `basis`; km is always from the epicentre to the county's centre.
  1. The county the epicentre is in, from the county shapes (feeds/_base.county_at), or failing that the county whose
     outline is nearest within 25 km (NEAR_SHAPE_KM), which is how an epicentre just offshore is placed.
  2. With a ShakeMap: every county whose shape meets the area where the ShakeMap estimates intensity VI or more
     (SHAKING_MMI; VI is "strong" shaking, where light damage begins). The area is built from the ShakeMap's own
     contour file. That file holds lines, not areas, so a line counts only when it is closed and holds the epicentre
     or a line of higher intensity (a closed line can also ring a patch of lower intensity). A line cut by the map's
     edge is open and cannot be used. A county's shape meets the area when a corner of the shape is inside it or a
     corner of the area is inside the shape. When the ShakeMap shows no intensity VI anywhere, only rule 1 applies.
  3. With no ShakeMap yet, or one whose lines cannot be used: every county whose centre is within REACH_KM of the
     epicentre. This is a guess from magnitude alone, replaced when the ShakeMap is read. The distances are starting
     values and have not been tested against past earthquakes.
An earthquake that is kept and tied to no county (offshore, with strong shaking reaching no county) is stored and
counted. One whose place names Guam, the Northern Mariana Islands or American Samoa, for which the county list holds
nothing, is counted as unresolved and not stored.

Alerts. One per earthquake, id earthquakes:<USGS event id>, raised when the earthquake is current at yellow or higher
(ALERT_MIN_LEVEL) and tied to a county in the watch list. Green and none are stored for display and raise nothing.
A change of PAGER level arrives as the same alert with a new level. USGS can change an event's id when another
network's solution becomes the preferred one; the feed lists every id an event has had, and a row keeps the id it was
first stored under. The alert's geometry is the area of intensity VI or more when there is one.

A pass that cannot read either list, or finds no county shapes file, changes nothing and raises. A ShakeMap that
cannot be read is a part failure: the earthquake keeps the ShakeMap it had, or is tied by distance, and
earthquakes:poll_warning says so; it is asked for again on the next pass.

Not read: the tsunami flag is kept as a flag only (USGS: "The existence or value of this flag does not indicate if a
tsunami actually did or will exist"); warnings are NOAA's. Felt reports, aftershock forecasts and the PAGER loss
figures are not read. Earthquakes under magnitude 4.5 that are not "significant" are not in the lists read."""
import datetime, json, math
from .. import config as C, db, geo, http
from ..db import q
from . import _base

NAME = "earthquakes"
LABEL = "Earthquakes"
NOTE = "USGS earthquakes of magnitude 4.5 or more in or near the United States, with the PAGER impact level and the ShakeMap area of strong shaking, tied to counties; read every 5 minutes."
ORDER = 230
ABOUT = {"title": "Earthquakes", "publisher": "USGS Earthquake Hazards Program", "pages": [("Latest earthquakes", "https://earthquake.usgs.gov/earthquakes/map/")], "terms": "USGS data is in the US public domain and asks for credit.",
         "ties": ["counties", "sites"], "alerts": ["red", "orange", "yellow"], "held": ("SELECT count(*) FROM earthquake_events WHERE is_current", "current earthquakes near the United States"), "newest": "SELECT max(origin_time) FROM earthquake_events"}
POLL_SECONDS = 300
ALERT_KIND = "earthquake"
ALERT_MIN_LEVEL = "yellow"
SOURCE = "USGS Earthquake Hazards Program"
FEED = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/"
LISTS = ("4.5_week", "significant_week")
DETAIL = "https://earthquake.usgs.gov/earthquakes/feed/v1.0/detail/{}.geojson"
HOST = "https://earthquake.usgs.gov/"      # a contour file's address comes from the event page; it is fetched only from this host
CONTOURS = "download/cont_mmi.json"
CURRENT_DAYS = 7                           # the span of the lists read
STANDIN_MAG, STANDIN_LEVEL = 6.5, "yellow"  # the level of an earthquake this large that has no PAGER level yet
REACH_KM = ((5.5, 30), (6.5, 60), (7.5, 150))   # (under this magnitude, km); REACH_MAX_KM from the last magnitude up
REACH_MAX_KM = 300
NEAR_SHAPE_KM = 25
SHAKING_MMI = 6.0
MAX_SHAKEMAPS = 10                         # event pages read in one pass, largest earthquake first; the rest wait for the next pass
TERRITORIES = ("Guam", "Northern Mariana", "American Samoa")     # the county list holds no county for these
HOME = "the epicentre is in this county; km is to the county's centre"
HOME_NEAR = f"the epicentre is within {NEAR_SHAPE_KM} km of this county's outline; km is to the county's centre"
SHAKEN = "ShakeMap intensity VI or more reaches this county"
LEVELS = ["none", "green", "yellow", "orange", "red"]
ROMAN = ["I", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X"]
ISO = "%Y-%m-%dT%H:%M:%SZ"

db.register("""
CREATE TABLE IF NOT EXISTS earthquake_events (event_id VARCHAR PRIMARY KEY, usgs_ids VARCHAR, title VARCHAR, place VARCHAR, magnitude DOUBLE, mag_type VARCHAR, depth_km DOUBLE,
  lon DOUBLE, lat DOUBLE, level VARCHAR, raw_level VARCHAR, level_basis VARCHAR, max_mmi DOUBLE, felt INTEGER, significance INTEGER, tsunami_flag BOOLEAN, review VARCHAR,
  origin_time TIMESTAMP, updated TIMESTAMP, url VARCHAR, headline VARCHAR, tie_rule VARCHAR, shakemap VARCHAR, detail_seen BIGINT, is_current BOOLEAN, first_seen TIMESTAMP, fetched_at TIMESTAMP);
  -- event_id: the USGS id the earthquake was first stored under; usgs_ids: every id USGS lists for it; level none, green, yellow, orange or red; raw_level: PAGER's own word;
  -- level_basis: where the level comes from; max_mmi: the ShakeMap's highest intensity as the list gives it; tsunami_flag: USGS links a tsunami message, which is not a warning;
  -- review: automatic or reviewed; times are UTC; tie_rule: shakemap or distance; shakemap: JSON text of the ShakeMap as read (its id, the rings of intensity VI or more);
  -- detail_seen: the event's own update time (ms) when its ShakeMap was last looked for; is_current: in the past-week lists as of the last good pass
CREATE TABLE IF NOT EXISTS earthquake_event_counties (event_id VARCHAR, fips VARCHAR, km DOUBLE, basis VARCHAR);   -- km: from the epicentre to the county's centre; basis: why the county is tied, in words
""")
COLS = ["event_id", "usgs_ids", "title", "place", "magnitude", "mag_type", "depth_km", "lon", "lat", "level", "raw_level", "level_basis", "max_mmi", "felt", "significance",
        "tsunami_flag", "review", "origin_time", "updated", "url", "headline", "tie_rule", "shakemap", "detail_seen"]

def rank(level): return LEVELS.index(level) if level in LEVELS else 0
def _stamp(t): return t.strftime(ISO) if isinstance(t, (datetime.datetime, datetime.date)) else t
def _when(text): return datetime.datetime.strptime(text, ISO) if isinstance(text, str) else text
def _ms(ms): return datetime.datetime.fromtimestamp(ms / 1000, datetime.timezone.utc).strftime(ISO) if isinstance(ms, (int, float)) else None
def roman(mmi): return ROMAN[max(0, min(10, int(mmi + 0.5)))] if isinstance(mmi, (int, float)) else None

def reach_km(mag):
    for under, km in REACH_KM:
        if mag is None or mag < under: return km
    return REACH_MAX_KM

def level_of(alert, mag):
    """(level, where it comes from) for a PAGER alert word and a magnitude."""
    if alert in LEVELS[1:]: return alert, "PAGER"
    if mag is not None and mag >= STANDIN_MAG: return STANDIN_LEVEL, f"magnitude {STANDIN_MAG} or more with no PAGER level yet"
    return "none", None

# ---------- the lists: parsing ----------
def parse_feed(features, skipped=None, other=None):
    """Features of a past-week list -> one row per earthquake, the whole world. A feature with no id, position, time or
    magnitude is left out and named in skipped (a list); one that is not an earthquake is left out and its type added to
    other (a list)."""
    out = []
    for f in features or []:
        if not isinstance(f, dict): f = {}
        p = f.get("properties") if isinstance(f.get("properties"), dict) else {}
        xyz = (f.get("geometry") or {}).get("coordinates") or []
        try: eid, lon, lat, mag, when = str(f["id"] or "").strip(), float(xyz[0]), float(xyz[1]), float(p["mag"]), _ms(p["time"])
        except (KeyError, IndexError, TypeError, ValueError): eid = ""
        if not eid or when is None or not -90 <= lat <= 90:
            if skipped is not None: skipped.append(f"feature with no id, position, time or magnitude: {str(p.get('title') or f.get('id') or '?')[:60]}")
            continue
        if (p.get("type") or "earthquake") != "earthquake":
            if other is not None: other.append(str(p["type"]))
            continue
        lon = (lon + 180) % 360 - 180
        depth = xyz[2] if len(xyz) > 2 and isinstance(xyz[2], (int, float)) else None
        raw = p.get("alert") if p.get("alert") in LEVELS[1:] else None
        level, basis = level_of(raw, mag)
        mmi = p.get("mmi") if isinstance(p.get("mmi"), (int, float)) else None
        place = " ".join(str(p.get("place") or "").split()) or None
        title = " ".join(str(p.get("title") or "").split()) or f"M {mag:.1f}" + (f" - {place}" if place else "")
        ids = [x for x in str(p.get("ids") or "").split(",") if x]
        head = (title + "." + (f" Depth {depth:.0f} km." if depth is not None else "")
                + (f" PAGER alert level {raw}." if raw else f" No PAGER alert level yet; shown at {STANDIN_LEVEL} for its magnitude." if level != "none" else " No PAGER alert level.")
                + (f" ShakeMap maximum intensity {roman(mmi)}." if mmi is not None else "")
                + (" USGS links a tsunami message for this earthquake, which does not say there is a tsunami; see tsunami.gov." if p.get("tsunami") else ""))
        out.append({"event_id": eid, "usgs_ids": "," + ",".join(sorted(set(ids + [eid]))) + ",", "title": title, "place": place, "magnitude": mag, "mag_type": p.get("magType"),
                    "depth_km": depth, "lon": round(lon, 4), "lat": round(lat, 4), "level": level, "raw_level": raw, "level_basis": basis, "max_mmi": mmi,
                    "felt": p.get("felt") if isinstance(p.get("felt"), int) else None, "significance": p.get("sig") if isinstance(p.get("sig"), int) else None,
                    "tsunami_flag": bool(p.get("tsunami")), "review": p.get("status"), "origin_time": when, "updated": _ms(p.get("updated")), "url": p.get("url"), "headline": head,
                    "updated_ms": p.get("updated") if isinstance(p.get("updated"), int) else None, "has_shakemap": ",shakemap," in str(p.get("types") or ""),
                    "usgs_id": eid, "tie_rule": "distance", "shakemap": None, "detail_seen": None})
    return out

def merge(lists):
    """The features of several lists as one list, an event once: the copy updated last. A feature with no id is passed on as it is, for parse_feed() to name."""
    by, loose = {}, []
    def updated(f): return ((f.get("properties") or {}).get("updated") or 0) if isinstance(f.get("properties"), dict) and isinstance((f.get("properties") or {}).get("updated"), (int, float)) else 0
    for features in lists:
        for f in features:
            if not isinstance(f, dict) or not f.get("id"): loose.append(f)
            elif f["id"] not in by or updated(f) > updated(by[f["id"]]): by[f["id"]] = f
    return list(by.values()) + loose

def keep_ids(rows, known):
    """USGS can change an event's id. A row whose own id is not stored but one of whose other ids is takes the stored
    id, so the row and its alert carry on. known is the set of stored ids."""
    for r in rows:
        if r["event_id"] in known: continue
        old = sorted(x for x in r["usgs_ids"].split(",") if x in known)
        if old: r["event_id"] = old[0]
    return rows

# ---------- the event page and the ShakeMap's contour file: parsing ----------
def parse_detail(detail):
    """One event page -> its preferred ShakeMap: {"id", "version", "max_mmi", "url" (the contour file)}, or None when
    the event has no ShakeMap with a contour file on the USGS host."""
    try: maps = [m for m in detail["properties"]["products"]["shakemap"] if isinstance(m, dict) and m.get("status") != "DELETE"]
    except (KeyError, TypeError): return None
    for m in sorted(maps, key=lambda m: -(m.get("preferredWeight") or 0)):
        url = ((m.get("contents") or {}).get(CONTOURS) or {}).get("url")
        if not m.get("id") or not str(url or "").startswith(HOST): continue
        pr = m.get("properties") or {}
        try: top = float(pr.get("maxmmi"))
        except (TypeError, ValueError): top = None
        return {"id": str(m["id"]), "version": pr.get("version"), "max_mmi": top, "url": url}
    return None

def _in(ring, x, y): return geo.contains({"type": "Polygon", "coordinates": [ring]}, x, y)

def _either_side(ring, x, y):
    """Is the point in the ring, taking the longitude as written or 360 degrees either way: a ShakeMap near the 180th meridian writes longitudes past 180."""
    return any(_in(ring, x + turn, y) for turn in (0, 360, -360))

def parse_contours(doc, lon, lat, min_mmi=SHAKING_MMI):
    """A ShakeMap contour file -> the area of intensity min_mmi or more around an epicentre:
    {"mmi": the value of the lines used, "rings": [closed lines that bound such an area], "open": lines of that value cut
    by the map's edge, "left_out": closed lines of that value that hold neither the epicentre nor a higher line}.
    mmi is None and rings is empty when the file has no line at min_mmi or higher: no such shaking anywhere on the map.
    Raises ValueError for a file that is not a set of contour lines."""
    lines = []
    try:
        for f in doc["features"]:
            v = float(f["properties"]["value"]); g = f["geometry"]
            for line in g["coordinates"] if g["type"] == "MultiLineString" else [g["coordinates"]] if g["type"] == "LineString" else []:
                pts = [[round(float(p[0]), 4), round(float(p[1]), 4)] for p in line]
                if len(pts) >= 2: lines.append((v, pts))
    except (KeyError, TypeError, ValueError, IndexError) as e: raise ValueError(f"not a ShakeMap contour file: {type(e).__name__}: {e}")
    values = sorted({v for v, _ in lines if v >= min_mmi})
    out = {"mmi": values[0] if values else None, "rings": [], "open": 0, "left_out": 0}
    if not values: return out
    higher = [pts for v, pts in lines if v > values[0]]
    for v, pts in lines:
        if v != values[0]: continue
        if pts[0] != pts[-1] or len(pts) < 4: out["open"] += 1
        elif _either_side(pts, lon, lat) or any(_in(pts, *h[0]) for h in higher): out["rings"].append(pts)
        else: out["left_out"] += 1
    return out

def shaking_area(sm):
    """The stored ShakeMap -> the alert's geometry: a GeoJSON FeatureCollection, one polygon per ring; None when there is no ring."""
    if not sm or not sm.get("rings"): return None
    return {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"what": f"ShakeMap estimated intensity {roman(sm['mmi'])} or more", "mmi": sm["mmi"], "shakemap": sm.get("id")},
                                                       "geometry": {"type": "Polygon", "coordinates": [ring]}} for ring in sm["rings"]]}

# ---------- counties ----------
def _outline_km(ring, lon, lat):
    """Distance in km from a point to the nearest point of a ring's outline (its edges, not only its corners). The
    nearest point of each edge is found on a flat map centred on the point; the distance to it is the great-circle one."""
    kx = math.cos(math.radians(lat)); best = None
    for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]):
        ax, ay, dx, dy = (x0 - lon) * kx, y0 - lat, (x1 - x0) * kx, y1 - y0
        n = dx * dx + dy * dy
        t = 0.0 if n == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / n))
        d = geo.km(lon, lat, x0 + t * (x1 - x0), y0 + t * (y1 - y0))
        if best is None or d < best: best = d
    return best

def nearest_county(lon, lat, within_km):
    """(fips, km) for the county whose outline is nearest to a point and within within_km; (fips, 0.0) when the point is
    inside a county's shape; (None, None) when there is none or no shapes file."""
    f = _base.county_at(lon, lat, near_km=0)
    if f: return f, 0.0
    dy = within_km / 111.0; dx = dy / max(0.05, math.cos(math.radians(lat))); best = (None, None)
    for fips, (west, south, east, north), outer, holes in _base.county_shapes():
        if not south - dy <= lat <= north + dy: continue
        x = next((v for v in (lon, lon + 360, lon - 360) if west - dx <= v <= east + dx), None)
        if x is None: continue
        k = _outline_km(outer, x, lat)
        if k is not None and k <= within_km and (best[1] is None or k < best[1]): best = (fips, round(k, 1))
    return best

def home_county(lon, lat):
    """(fips, basis) for the county an epicentre is in, or whose outline is within NEAR_SHAPE_KM of it; (None, None) for one further out at sea or abroad."""
    f, k = nearest_county(lon, lat, NEAR_SHAPE_KM)
    return (f, HOME if k == 0 else HOME_NEAR) if f else (None, None)

def shaken_counties(rings):
    """The counties whose shape meets one of the rings: a corner of the shape (its holes' corners too) is inside the
    ring, or a corner of the ring is inside the shape and not in a hole of it."""
    out = set()
    for ring in rings or []:
        xs, ys = [p[0] for p in ring], [p[1] for p in ring]
        for fips, (west, south, east, north), outer, holes in _base.county_shapes():
            if fips in out or south > max(ys) or north < min(ys): continue
            for turn in (0, 360, -360):      # the ring may be written past the 180th meridian; the shapes never are
                if west + turn > max(xs) or east + turn < min(xs): continue
                if (any(_in(ring, x + turn, y) for part in [outer] + list(holes) for x, y in part)
                        or any(_in(outer, x - turn, y) and not any(_in(h, x - turn, y) for h in holes) for x, y in ring)): out.add(fips); break
    return out

def tie(r, centres):
    """Set a row's "counties" [(fips, km, basis)], the county the epicentre is in first and then nearest centre first,
    and its "tie_rule". r["shakemap"] is the ShakeMap as parse_contours() gives it, or None."""
    at = {f: (x, y) for f, x, y in centres}; lon, lat = r["lon"], r["lat"]
    km = lambda f: round(geo.km(lon, lat, *at[f]), 1) if f in at else None
    home = home_county(lon, lat); sm = r.get("shakemap")
    usable = bool(sm) and (bool(sm.get("rings")) or not (sm.get("open") or sm.get("left_out")))     # rings, or a map that shows no intensity VI at all
    if usable:
        rest = [(km(f), f, SHAKEN) for f in shaken_counties(sm.get("rings")) if f != home[0]]
    else:
        reach = reach_km(r["magnitude"])
        rest = [(k, f, f"county centre within {reach} km of the epicentre") for k, f in ((round(geo.km(lon, lat, x, y), 1), f) for f, x, y in centres) if k <= reach and f != home[0]]
    rest.sort(key=lambda t: (t[0] if t[0] is not None else 1e9, t[1]))
    r["tie_rule"] = "shakemap" if usable else "distance"
    r["counties"] = ([(home[0], km(home[0]), home[1])] if home[0] else []) + [(f, k, b) for k, f, b in rest]
    return r

def _centres():
    return [(r["fips"], r["lon"], r["lat"]) for r in q("SELECT fips, lon, lat FROM counties WHERE lon IS NOT NULL AND lat IS NOT NULL")]

def sort_near(rows):
    """Split the world's earthquakes: (near, far, unresolved). near: the epicentre is in a county's shape or within
    the magnitude's reach of a county's outline. unresolved: not near, and the place names a territory the county list
    does not hold; a list of sentences. far: the rest, a count."""
    near, far, unresolved = [], 0, []
    for r in rows:
        if nearest_county(r["lon"], r["lat"], reach_km(r["magnitude"]))[0]: near.append(r)
        elif any(t.lower() in (r["place"] or "").lower() for t in TERRITORIES): unresolved.append(f"{r['title']}: the county list holds no county there")
        else: far += 1
    return near, far, unresolved

# ---------- storing ----------
def store(rows):
    """Add or refresh the rows with their counties, and mark every other row as no longer current, as one transaction.
    Each row has the COLS keys and "counties" [(fips, km, basis)]. Returns the ids not seen before."""
    rows = list({r["event_id"]: r for r in rows}.values())
    ids = [r["event_id"] for r in rows]; now = C.utcnow()
    known = {r["event_id"] for r in q("SELECT event_id FROM earthquake_events")}
    sets = ", ".join(f"{c} = excluded.{c}" for c in COLS if c != "event_id") + ", is_current = TRUE, fetched_at = excluded.fetched_at"
    def val(r, c):
        if c in ("origin_time", "updated"): return _when(r.get(c))
        if c == "shakemap" and r.get(c) is not None: return json.dumps(r[c], ensure_ascii=False, sort_keys=True)
        return r.get(c)
    ops = []
    if rows:
        ops += [(f"INSERT INTO earthquake_events ({', '.join(COLS)}, is_current, first_seen, fetched_at) VALUES ({','.join('?' * len(COLS))}, TRUE, ?, ?) ON CONFLICT (event_id) DO UPDATE SET {sets}",
                 [[val(r, c) for c in COLS] + [now, now] for r in rows], True),
                ("DELETE FROM earthquake_event_counties WHERE event_id IN (SELECT unnest(?::VARCHAR[]))", [ids])]
        tied = [(r["event_id"], f, km, basis) for r in rows for f, km, basis in r.get("counties") or []]
        if tied: ops.append(("INSERT INTO earthquake_event_counties VALUES (?, ?, ?, ?)", tied, True))
    ops.append(("UPDATE earthquake_events SET is_current = FALSE WHERE is_current AND event_id NOT IN (SELECT unnest(?::VARCHAR[]))", [ids or [""]]))
    db.tx(ops)
    return [i for i in ids if i not in known]

# ---------- fetching ----------
def _shakemap(r, had):
    """The ShakeMap for a row: the stored one when the event has not changed at the source since it was looked for,
    else read from the event page and, when the page names a new ShakeMap, its contour file. Sets r["shakemap"] and
    r["detail_seen"]. Returns "kept", "read" or "none"; raises when a request or a file fails."""
    old = json.loads(had["shakemap"]) if had and had.get("shakemap") else None
    if had and had.get("detail_seen") is not None and had["detail_seen"] == r["updated_ms"]:
        r["shakemap"], r["detail_seen"] = old, had["detail_seen"]; return "kept"
    r["shakemap"] = old      # what stands if a request below fails
    if not str(r["usgs_id"]).isalnum(): raise ValueError("an event id that is not letters and digits")
    raw = http.fetch(DETAIL.format(r["usgs_id"]), tries=2, timeout=40, min_interval=1, max_bytes=20_000_000); _base.capture(NAME, "detail", raw, keep=200)
    found = parse_detail(json.loads(raw))
    if not found: r["shakemap"], r["detail_seen"] = None, r["updated_ms"]; return "none"
    if old and old.get("id") == found["id"]: r["detail_seen"] = r["updated_ms"]; return "kept"
    raw = http.fetch(found["url"], tries=2, timeout=40, min_interval=1, max_bytes=20_000_000, hosts=("earthquake.usgs.gov",)); _base.capture(NAME, "contours", raw, keep=200)
    area = parse_contours(json.loads(raw), r["lon"], r["lat"])
    r["shakemap"] = dict(area, id=found["id"], version=found["version"], max_mmi=found["max_mmi"]); r["detail_seen"] = r["updated_ms"]
    return "read"

def poll():
    """One pass. Returns the ids of earthquakes not stored before. Raises, having changed nothing, when a list cannot
    be read or there is no county shapes file. A ShakeMap that cannot be read is named in earthquakes:poll_warning."""
    if not _base.county_shapes(): raise RuntimeError("no county shapes file (the seed job's shapes step writes it), so an earthquake cannot be placed in a county")
    lists, skipped, other = [], [], []
    for name in LISTS:
        raw = http.fetch(f"{FEED}{name}.geojson", tries=2, timeout=40, min_interval=1); _base.capture(NAME, name.replace(".", "_"), raw)
        doc = json.loads(raw)
        if not isinstance(doc, dict) or not isinstance(doc.get("features"), list): raise RuntimeError(f"the {name} reply is not a list of earthquakes")
        lists.append(doc["features"])
    listed = sum(len(x) for x in lists); feats = merge(lists)
    rows = sorted(parse_feed(feats, skipped, other), key=lambda r: (-r["magnitude"], r["event_id"]))
    stored = {r["event_id"]: r for r in q("SELECT event_id, shakemap, detail_seen FROM earthquake_events")}
    near, far, unresolved = sort_near(keep_ids(rows, set(stored)))
    centres = _centres(); seen = {"read": 0, "kept": 0, "none": 0, "waiting": 0}; failed = []
    asked = 0
    for r in sorted(near, key=lambda r: -r["magnitude"]):
        had = stored.get(r["event_id"])
        if r["has_shakemap"]:     # an earthquake the source lists no ShakeMap for has none here either, whatever was stored
            if had: r["shakemap"] = json.loads(had["shakemap"]) if had["shakemap"] else None; r["detail_seen"] = had["detail_seen"]
            fresh = not (had and had["detail_seen"] is not None and had["detail_seen"] == r["updated_ms"])
            if fresh and asked >= MAX_SHAKEMAPS: seen["waiting"] += 1
            else:
                asked += fresh
                try: seen[_shakemap(r, had)] += 1
                except Exception as e: failed.append(f"{r['title']}: {type(e).__name__}: {str(e)[:160]}")
        tie(r, centres)
    new = store(near)
    unresolved = skipped + unresolved
    db.set_meta(f"{NAME}:unresolved", json.dumps({"count": len(unresolved), "examples": unresolved[:5]}))
    db.set_meta(f"{NAME}:summary", json.dumps({"listed": listed, "read": len(feats), "earthquakes": len(rows), "other_types": sorted(set(other)), "not_earthquakes": len(other),
                                               "far": far, "kept": len(near), "tied": sum(1 for r in near if r["counties"]), "no_county": sum(1 for r in near if not r["counties"]),
                                               "by_shakemap": sum(1 for r in near if r["tie_rule"] == "shakemap"), "shakemaps_read": seen["read"], "shakemaps_kept": seen["kept"],
                                               "shakemaps_waiting": seen["waiting"], "shakemaps_failed": len(failed), "unresolved": len(unresolved)}))
    db.set_meta(f"{NAME}:poll_warning", (f"{len(failed)} ShakeMap{'s' if len(failed) != 1 else ''} not read, so the earthquake keeps the one it had or is tied by distance: " + "; ".join(failed[:3])) if failed else "")
    return new

def seed():
    """The lists hold the present state only, so a seed is one pass."""
    poll()
    s = json.loads(db.get_meta(f"{NAME}:summary") or "{}"); un = json.loads(db.get_meta(f"{NAME}:unresolved") or "{}"); warn = db.get_meta(f"{NAME}:poll_warning")
    rows = in_force()
    show = ", ".join(f"M {r['magnitude']:.1f} {r['place'] or r['event_id']} {r['level']} ({len(r['counties'])} counties)" for r in rows[:5]) or "none"
    return (f"{s.get('read', 0)} events read, {s.get('earthquakes', 0)} of them earthquakes; {s.get('kept', 0)} in or near the United States: {show}"
            + (f" and {len(rows) - 5} more" if len(rows) > 5 else "") + f"; {s.get('tied', 0)} tied to a county ({s.get('by_shakemap', 0)} by ShakeMap), {s.get('no_county', 0)} to none; "
            f"{s.get('far', 0)} far from any county; {un.get('count', 0)} unresolved" + (": " + "; ".join(un.get("examples") or []) if un.get("count") else "") + (f"; warning: {warn}" if warn else ""))

# ---------- reading ----------
def events(where="", params=None):
    """Rows with their counties (the epicentre's own county first, then nearest centre first), times as text, the
    ShakeMap parsed and "geometry" built from it. Highest level first, then the largest, then the newest."""
    out = q(f"SELECT e.* FROM earthquake_events e {where}", params or [])
    tied = {}
    for r in q("SELECT k.event_id, k.fips, c.name, c.state, k.km, k.basis FROM earthquake_event_counties k LEFT JOIN counties c USING (fips) ORDER BY k.km, k.fips"):
        tied.setdefault(r.pop("event_id"), []).append(r)
    for cs in tied.values(): cs.sort(key=lambda c: c["basis"] not in (HOME, HOME_NEAR))
    for r in out:
        for k in ("origin_time", "updated", "first_seen", "fetched_at"): r[k] = _stamp(r[k])
        r["shakemap"] = json.loads(r["shakemap"]) if r["shakemap"] else None
        r["geometry"] = shaking_area(r["shakemap"])
        r["source"] = SOURCE
        r["counties"] = tied.get(r["event_id"], [])
    out.sort(key=lambda r: (r["magnitude"] or 0, r["origin_time"] or "", r["event_id"]), reverse=True)
    return sorted(out, key=lambda r: -rank(r["level"]))

def in_force(fips=None, min_level="none"):
    """The earthquakes current as of the last good pass, each with its counties and their distances; narrowed to those
    tied to one county when fips is given."""
    out = [r for r in events("WHERE e.is_current") if rank(r["level"]) >= rank(min_level)]
    return [r for r in out if any(c["fips"] == fips for c in r["counties"])] if fips else out

def counts():
    n = q("SELECT count(*) n, count(*) FILTER (WHERE EXISTS (SELECT 1 FROM earthquake_event_counties k WHERE k.event_id = e.event_id)) tied FROM earthquake_events e WHERE is_current")[0]
    return {"current": n["n"], "tied": n["tied"]}

# ---------- alerts ----------
def _counties_note(r, hit):
    sm = r["shakemap"] or {}
    if r["tie_rule"] == "shakemap" and sm.get("rings"):
        how = (f"Counties are the one the epicentre is in and those whose shape meets the area where the ShakeMap estimates intensity {roman(sm['mmi'])} or more"
               + (", part of which runs off the ShakeMap's edge and is not counted. " if sm.get("open") else ". "))
    elif r["tie_rule"] == "shakemap":
        how = "The ShakeMap estimates intensity under VI everywhere, so the only county is the one the epicentre is in or beside. "
    else:
        how = (f"No ShakeMap could be used yet, so counties are the one the epicentre is in and those whose centre is within {reach_km(r['magnitude'])} km of it, "
               "a guess from the magnitude alone. ")
    return (how + "Distances are from the epicentre to each county's centre: "
            + "; ".join(f"{c['name']}, {c['state']} " + (f"{c['km']:.0f} km" if c["km"] is not None else "distance not known") + f" ({c['basis'].split(';')[0]})" for c in hit[:8])
            + (f"; and {len(hit) - 8} more" if len(hit) > 8 else "") + ".")

def evaluate(watch):
    """Alert records for the current earthquakes at ALERT_MIN_LEVEL or higher that are tied to a county in watch."""
    out = []
    for r in in_force(min_level=ALERT_MIN_LEVEL):
        hit = [c for c in r["counties"] if c["fips"] in watch]
        if not hit: continue
        sm = r["shakemap"] or {}
        until = _stamp(_when(r["origin_time"]) + datetime.timedelta(days=CURRENT_DAYS))
        detail = {"event_id": r["event_id"], "hazard": "earthquake", "origin_name": f"the M {r['magnitude']:.1f} epicentre", "title": r["title"], "place": r["place"], "url": r["url"],
                  "areas": r["place"], "updated": r["updated"], "magnitude": r["magnitude"], "mag_type": r["mag_type"], "depth_km": r["depth_km"],
                  "raw_level": r["raw_level"], "level_basis": r["level_basis"], "max_mmi": r["max_mmi"], "max_intensity": roman(r["max_mmi"]), "felt": r["felt"],
                  "tsunami_flag": r["tsunami_flag"], "review": r["review"], "current_until": until,
                  "km": {c["fips"]: c["km"] for c in hit}, "basis": {c["fips"]: c["basis"] for c in hit}, "counties_tied": len(r["counties"]),
                  "home_county": next((c["fips"] for c in r["counties"] if c["basis"] in (HOME, HOME_NEAR)), None),
                  "tie_rule": r["tie_rule"], "reach_km": reach_km(r["magnitude"]) if r["tie_rule"] == "distance" else None,
                  "shakemap_id": sm.get("id"), "shaking_mmi": sm.get("mmi") if sm.get("rings") else None, "counties_note": _counties_note(r, hit)}
        out.append({"alert_id": f"{NAME}:{r['event_id']}", "kind": ALERT_KIND, "event": f"M {r['magnitude']:.1f} earthquake" + (f", {r['place']}" if r["place"] else ""),
                    "severity": f"PAGER {r['raw_level']}" if r["raw_level"] else None, "level": r["level"], "headline": r["headline"],
                    "effective": r["origin_time"], "expires": None, "source": SOURCE, "counties": {c["fips"]: None for c in hit}, "detail": detail,
                    "lon": r["lon"], "lat": r["lat"], "geometry": r["geometry"], "keep_onset": False})
    return out
