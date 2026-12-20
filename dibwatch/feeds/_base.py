"""What the feed modules share: one form for times, keeping raw responses, and the county a point falls in. Not a feed (the underscore keeps it out of the list)."""
import datetime, gzip, json, math
from .. import config as C, geo

def utc(text):
    """Any ISO time a source sends ('2026-12-20T03:50:00+10:00', '2026-12-18 20:19:40', '...Z') as 'YYYY-MM-DDTHH:MM:SSZ' in UTC.
    A time with no offset is taken as UTC. None for nothing or nonsense."""
    if not text: return None
    t = str(text).strip().replace("Z", "+00:00").replace("-00:00", "+00:00")
    try: d = datetime.datetime.fromisoformat(t)
    except ValueError: return None
    if d.tzinfo is not None: d = d.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")

def capture(feed, tag, raw, suffix="json", keep=500):
    """Keep one raw response as it came under captures/<feed>/, and drop the oldest beyond `keep` for that tag."""
    d = C.CAPTURES / feed; d.mkdir(parents=True, exist_ok=True)
    with gzip.open(d / f"{C.utcnow().strftime('%Y%m%dT%H%M%SZ')}-{tag}.{suffix}.gz", "wb") as f: f.write(raw if isinstance(raw, bytes) else str(raw or "").encode())
    for old in sorted(d.glob(f"*-{tag}.{suffix}.gz"))[:-keep]: old.unlink()

# ---------- the county a point falls in ----------
_shapes = (None, [])     # (the shapes file's path and modified time, [(fips, (west, south, east, north), outer ring, holes)])

def _in(ring, x, y): return geo.contains({"type": "Polygon", "coordinates": [ring]}, x, y)

def county_shapes():
    """Every polygon of every county shape with its bounding box, from config.GEO/counties.geojson (written by the seed
    job's shapes step). Read once and kept in memory; read again when the file's modified time changes. An empty list
    when the file is absent or cannot be read."""
    global _shapes
    path = C.GEO / "counties.geojson"
    try: key = (str(path), path.stat().st_mtime_ns)
    except OSError: return []
    if _shapes[0] != key:
        rows = []
        try: feats = json.loads(path.read_text()).get("features") or []
        except (OSError, ValueError, AttributeError): feats = []
        for f in feats:
            try:
                fips, g = str(f["properties"]["fips"]), f["geometry"]
                for poly in g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]:
                    xs, ys = [c[0] for c in poly[0]], [c[1] for c in poly[0]]
                    rows.append((fips, (min(xs), min(ys), max(xs), max(ys)), poly[0], poly[1:]))
            except (KeyError, TypeError, IndexError, ValueError): continue     # a feature with no code or no ring
        _shapes = (key, rows)
    return _shapes[1]

def _turned(lon, west, east):
    """The longitude, or the same place written 360 degrees either way, that lies between west and east; None when none does."""
    for x in (lon, lon + 360, lon - 360):
        if west <= x <= east: return x
    return None

def county_at(lon, lat, near_km=25):
    """The FIPS of the county a point falls in, from the county shapes: the county whose shape contains the point;
    failing that the county with a corner of its shape within near_km, nearest first; else None. A hole in a shape
    (a city that is its own county, cut out of the county around it) is not part of the shape.

    The shapes are simplified: small islands and the detail of a coast are left out, which is what near_km is for
    (0 turns it off). The distance is to the nearest corner, not the nearest edge, so it is rough. A longitude may be
    given either side of the 180th meridian (-176.1 or 183.9). None, without raising, when there is no shapes file."""
    if lon is None or lat is None: return None
    shapes = county_shapes()
    lon = (lon + 180) % 360 - 180
    for fips, (west, south, east, north), outer, holes in shapes:
        if not south <= lat <= north: continue
        x = _turned(lon, west, east)
        if x is not None and _in(outer, x, lat) and not any(_in(h, x, lat) for h in holes): return fips
    if not near_km: return None
    dy = near_km / 111.0; dx = dy / max(0.05, math.cos(math.radians(lat)))     # near_km as degrees of latitude and of longitude, to pass over far shapes cheaply
    best = None
    for fips, (west, south, east, north), outer, holes in shapes:
        if not south - dy <= lat <= north + dy or _turned(lon, west - dx, east + dx) is None: continue
        k = geo.ring_km(outer, lon, lat)
        if k <= near_km and (best is None or k < best[0]): best = (k, fips)
    return best[1] if best else None
