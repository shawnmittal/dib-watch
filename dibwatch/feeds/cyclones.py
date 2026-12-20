"""Tropical cyclone forecasts by county: each active storm's forecast track, cone and wind radii per advisory, from the National Hurricane Center.

Source. NOAA, National Weather Service: the National Hurricane Center (Atlantic and East Pacific) and the Central
Pacific Hurricane Center, which publish through the same site. Terms, from https://www.nhc.noaa.gov/disclaimer.shtml
(read 2026-12-20): "The information on government servers are in the public domain, unless specifically annotated
otherwise, and may be used freely by the public. This information shall not be modified in content and then presented as
offical government material." The same page says the server "is however not an official source for these products". The
metadata inside the forecast files asks: "Acknowledgement of the National Oceanic and Atmospheric Administration,
National Weather Service, National Centers for Environmental Prediction or the National Hurricane Center would be
appreciated in products derived from these data." No key and no account. This feed is a view of the forecast for an
analyst, not a way to receive a warning.

  https://www.nhc.noaa.gov/CurrentStorms.json                               the storms with advisories now, each with the number and issue time of its newest
                                                                            advisory and links to that advisory's files; {"activeStorms": []} when there is none
  https://www.nhc.noaa.gov/gis/forecast/archive/<storm>_5day_<advisory>.zip  shapefiles, 28 to 45 KB: the forecast positions (time, maximum wind, gust, kind of
                                                                            storm), the forecast track and the cone
  https://www.nhc.noaa.gov/gis/forecast/archive/<storm>_fcst_<advisory>.zip  shapefiles, 28 to 106 KB: the 34, 50 and 64 kt wind radii at each forecast position, as
                                                                            four distances in nautical miles (north-east, south-east, south-west, north-west)

The list is read on every pass (one request, 24 bytes when no storm is active). The two files of an advisory are read
once, when the list shows an advisory that is not held; at most MAX_FETCH storms a pass, newest advisory first. The
links are taken from the list and fetched only from www.nhc.noaa.gov. A shapefile is read here with the standard
library: the attribute table (.dbf) for the positions and the radii, and the polygon file (.shp) for the cone. The
Center keeps every past advisory's files at the same addresses, which is how the forecast path was tested out of
season (docs/feeds.md).

Kept. Every storm in the list: the Center lists Atlantic, East Pacific and Central Pacific storms, the basins from
which a storm reaches a US county. An entry whose id is not one of those is counted as unresolved and not stored. A
storm listed with no forecast files (its last advisory has been issued) is stored without a forecast. Every advisory
read is kept for good, so a forecast that shifted can be compared with the one before (shift()).

Current. A storm has a current forecast while the list names forecast files for it and its newest advisory held is
under STALE_HOURS old (the Center advises every six hours, every three near land).

Tables (times UTC):
  cyclone_storms             one row per storm, id as the Center writes it ('al092024').
  cyclone_advisories         one row per storm and advisory: issue time, position and wind then, the cone, the wind radii.
  cyclone_points             the positions of each advisory: the position at issue time ('now') and the forecast ones.
  cyclone_advisory_counties  for each advisory, every county tied to the forecast, with why (basis) and the forecast
                             time and wind of closest approach.

Counties. A county is tied by its centre (counties.lon, lat), in one of three ways; each stored tie says which in
`tie`, and in words in `basis`:
  cone   the centre is inside the forecast cone. The cone is the Center's own: where the storm's centre is likely to
         track, drawn so that the track stays inside it about two times in three. It is not the area of damage.
  track  the centre is outside the cone and the forecast track passes within NEAR_KM (100 km) of it. The cone is
         narrow in the first day (some 50 km either side at 12 hours), so a county beside the track can be outside it.
  wind   the centre is outside both and within a forecast 34, 50 or 64 kt wind radius: nearer a forecast position
         than the radius the Center gives for the quadrant the county lies in. Between two forecast positions (12 hours
         apart, 24 after the third day) the position and the radii are read hourly on a straight line between them,
         where both positions have that radius; where only one has it, it counts at that position alone. Reading
         between positions is ours, not the Center's. The Center gives 64 kt radii to 48 hours and the others to 72.
A county inside the cone or near the track that is also within a radius says so in its basis. For every tied county
the closest approach of the forecast track to the county's centre is kept: the distance (km), the earliest forecast
time at that distance (closest_time) and the storm's forecast maximum wind then (wind_kt), read between the two
forecast positions either side. A county whose shape the cone crosses without holding its centre is not tied. The cone is thinned before it is
stored and tested: no vertex left out lies more than CONE_TOL degrees (about half a kilometre) from the outline kept.

Level, per county, on the scale every alert kind shares.
  inside the cone, or within 100 km of the track   by the storm's forecast maximum wind at closest approach, because
                         the centre may pass over: red at 64 kt or more (hurricane), orange at 50 to 63, yellow at 34
                         to 49 (tropical storm), none under 34. That wind is the storm's, not the wind in the county.
  within a wind radius   by the strongest radius over the centre: red 64 kt, orange 50, yellow 34.
  both                   the higher of the two.
The three numbers are the Center's own wind classes; the 100 km, like the hours below, is a first setting.
A county's level counts for an alert only while the forecast time it goes by (closest approach, or for a county tied
by wind alone the first time a radius covers it) is within LEAD_HOURS ahead and no more than PAST_HOURS past. A
county further ahead than that is stored and shown and raises nothing yet.

Alerts. One per storm, id cyclones:<storm id>, raised while the storm has a current forecast and a county in the watch
list is at yellow or higher inside that window. The alert's level is the highest among the watched counties, not the
storm's highest anywhere. A later advisory refreshes the same alert; the window reaching a county raises it with no
new advisory; a forecast that moves away lowers and then ends it. `effective` is the issue time of the first advisory of the unbroken run for which the rule held; `expires` is the
latest forecast time among the counties. The alert's geometry is the cone, and lon and lat the storm's position.

A pass that cannot read the list changes nothing and raises. An advisory whose files cannot be read is a part failure:
the storm keeps the advisory it had, cyclones:poll_warning names it, and it is asked for again on the next pass.

Not read: the coastal watch and warning lines in the same file (the Weather Service's own warnings by county arrive
through the nws feed); storm surge; the wind speed probabilities; the arrival-time graphics; the outlook areas for
storms that have not formed; the advisory text. Storms of the West Pacific and other basins are not in this source.
Guam, the Northern Mariana Islands, American Samoa and the Virgin Islands have no county in the county list."""
import datetime, io, json, math, re, struct, zipfile
from .. import config as C, db, geo, http
from ..db import q
from . import _base

NAME = "cyclones"
LABEL = "Tropical cyclone forecasts"
NOTE = "National Hurricane Center forecast track, cone and wind radii for each active storm, per advisory, tied to counties by their centre; the list is read every 30 minutes and an advisory when a new one is issued."
ORDER = 240
ABOUT = {"title": "Tropical cyclone forecasts", "publisher": "National Hurricane Center (NOAA)", "pages": [("National Hurricane Center", "https://www.nhc.noaa.gov/")], "terms": "Information on government servers is in the public domain unless noted otherwise; it may not be presented as official material once changed.",
         "ties": ["counties", "sites"], "alerts": ["red", "orange", "yellow"], "held": ("SELECT count(*) FROM cyclone_advisories", "advisories held"), "newest": "SELECT max(issued) FROM cyclone_advisories"}
POLL_SECONDS = 1800            # the list is one light request; an advisory is fetched only when the list shows one not held
ALERT_KIND = "cyclone"
ALERT_MIN_LEVEL = "yellow"
SOURCE = "National Hurricane Center"
CENTERS = {"al": "National Hurricane Center", "ep": "National Hurricane Center", "cp": "Central Pacific Hurricane Center"}
BASINS = {"al": "Atlantic", "ep": "East Pacific", "cp": "Central Pacific"}
HOSTS = ("www.nhc.noaa.gov",)  # the list, and the files it links to, are fetched from this host only
LIST = "https://www.nhc.noaa.gov/CurrentStorms.json"
ARCHIVE = "https://www.nhc.noaa.gov/gis/forecast/archive/{}_{}_{}.zip"     # storm id, 5day or fcst, advisory number: where a past advisory's files stay
HOME = "https://www.nhc.noaa.gov/"

# ---------- the rule's numbers ----------
NEAR_KM = 100                  # a county outside the cone still counts by the storm's wind when the forecast track passes this close to its centre
LEAD_HOURS = 72                # a county counts when its forecast time is within this many hours
PAST_HOURS = 12                # and for this long after it, to bridge the wait for the next advisory
WIND_YELLOW, WIND_ORANGE, WIND_RED = 34, 50, 64     # knots: tropical storm, the middle radius the Center forecasts, hurricane
STALE_HOURS = 24               # a storm whose newest advisory held is older than this has no current forecast
MAX_FETCH = 6                  # storms whose new advisory is read in one pass (two requests each); the rest wait for the next pass
MAX_FAILED = 2                 # after this many advisories fail in one pass the rest wait too, so a site that is down does not hold a pass for minutes
CONE_TOL = 0.005               # degrees: how far a vertex dropped from the cone may lie from the outline kept
MAX_MEMBER = 5_000_000         # bytes: a file inside a zip larger than this is not opened
KM_PER_NM = 1.852
LEVELS = ["none", "green", "yellow", "orange", "red"]
ISO = "%Y-%m-%dT%H:%M:%SZ"
MONTHS = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
QUADRANTS = ("NE", "SE", "SW", "NW")
KINDS = {"TD": "Tropical Depression", "TS": "Tropical Storm", "HU": "Hurricane", "MH": "Major Hurricane", "STD": "Subtropical Depression", "STS": "Subtropical Storm",
         "PTC": "Post-Tropical Cyclone", "PT": "Post-Tropical Cyclone", "PC": "Potential Tropical Cyclone", "TY": "Typhoon"}     # the list's and the files' short words
POINT_FIELDS = ("ADVDATE", "ADVISNUM", "BASIN", "FCSTPRD", "GUST", "LAT", "LON", "MAXWIND", "MSLP", "SSNUM", "STORMNAME", "STORMSRC", "STORMTYPE", "TAU", "TCDVLP", "VALIDTIME")
RADII_FIELDS = ("RADII", "STORMID", "ADVNUM", "VALIDTIME", "SYNOPTIME", "TAU", "NE", "SE", "SW", "NW")

db.register("""
CREATE TABLE IF NOT EXISTS cyclone_storms (storm_id VARCHAR PRIMARY KEY, basin VARCHAR, name VARCHAR, storm_type VARCHAR, title VARCHAR, lon DOUBLE, lat DOUBLE, wind_kt DOUBLE,
  pressure_mb DOUBLE, updated TIMESTAMP, url VARCHAR, listed_advisory VARCHAR, latest_advisory VARCHAR, latest_issued TIMESTAMP, is_current BOOLEAN, first_seen TIMESTAMP, fetched_at TIMESTAMP);
  -- storm_id: the Center's id, basin, number and year (al092024); basin: al, ep or cp; storm_type: the list's short word (HU, TS, TD ...); title: 'Hurricane Helene';
  -- lon, lat, wind_kt, pressure_mb, updated: the storm as the list last gave it; listed_advisory: the advisory the list last named; latest_advisory, latest_issued: the newest
  -- advisory held here; is_current: the list names forecast files for it and the newest advisory held is under 24 hours old, as of the last good pass
CREATE TABLE IF NOT EXISTS cyclone_advisories (storm_id VARCHAR, advisory VARCHAR, issued TIMESTAMP, synoptic TIMESTAMP, title VARCHAR, status VARCHAR, lon DOUBLE, lat DOUBLE,
  wind_kt DOUBLE, gust_kt DOUBLE, max_forecast_kt DOUBLE, forecast_hours DOUBLE, level VARCHAR, cone VARCHAR, wind_areas VARCHAR, crosses_180 BOOLEAN, fetched_at TIMESTAMP);
  -- advisory: its number as text ('10', '10A' for one between the six-hourly ones); issued: when the advisory was issued; synoptic: the hour the forecast counts from, three
  -- hours earlier; lon, lat, wind_kt, gust_kt, status: the storm at issue time; max_forecast_kt, forecast_hours: the highest forecast wind and how far ahead the forecast runs;
  -- level: the highest level of any county tied, whenever its forecast time; cone: GeoJSON geometry text; wind_areas: JSON list of {valid_time, tau_hours, kt, nm (the four
  -- radii, NE SE SW NW), ring}; crosses_180: the forecast runs across the 180th meridian, and its longitudes then pass 180 or -180
CREATE TABLE IF NOT EXISTS cyclone_points (storm_id VARCHAR, advisory VARCHAR, valid_time TIMESTAMP, kind VARCHAR, tau_hours DOUBLE, lon DOUBLE, lat DOUBLE, wind_kt DOUBLE, gust_kt DOUBLE,
  status VARCHAR);   -- kind: now (the position at issue time) or forecast; tau_hours: hours from the issue time; wind_kt: the storm's maximum sustained wind; status: 'Hurricane', 'Post-Tropical Cyclone' ...
CREATE TABLE IF NOT EXISTS cyclone_advisory_counties (storm_id VARCHAR, advisory VARCHAR, fips VARCHAR, tie VARCHAR, in_cone BOOLEAN, area_kt INTEGER, km DOUBLE, closest_time TIMESTAMP,
  closest_hours DOUBLE, wind_kt DOUBLE, wind_time TIMESTAMP, lead_hours DOUBLE, level VARCHAR, basis VARCHAR);
  -- tie: cone, track or wind; in_cone: the county's centre is inside the cone; area_kt: the strongest forecast wind radius over the centre (34, 50, 64) or NULL; km: from the centre to
  -- the nearest point of the forecast track; closest_time, closest_hours (from the issue time), wind_kt: when the track is that near and the storm's forecast maximum wind then;
  -- wind_time: the first forecast time a radius covers the centre; lead_hours: hours from the issue time to the time the rule goes by (wind_time for a tie by wind, else
  -- closest_time); level: yellow, orange, red or NULL, whatever the time; basis: why the county is tied, in words
""")
STORM_COLS = ["storm_id", "basin", "name", "storm_type", "title", "lon", "lat", "wind_kt", "pressure_mb", "updated", "url", "listed_advisory", "latest_advisory", "latest_issued", "is_current"]
COUNTY_COLS = ["fips", "tie", "in_cone", "area_kt", "km", "closest_time", "closest_hours", "wind_kt", "wind_time", "lead_hours", "level", "basis"]

def rank(level): return LEVELS.index(level) if level in LEVELS else 0
def _stamp(t): return t.strftime(ISO) if isinstance(t, (datetime.datetime, datetime.date)) else t
def _when(t):
    if isinstance(t, datetime.datetime) or t is None: return t
    return datetime.datetime.strptime(str(t)[:19].replace(" ", "T").rstrip("Z"), ISO[:-1])

def zulu(t):
    """'27 Sep 03:00Z'."""
    t = _when(t)
    return f"{t.day} {t:%b} {t:%H:%M}Z"

def level_of(wind_kt):
    """The level for a wind in knots; None under tropical storm strength."""
    if wind_kt is None: return None
    return "red" if wind_kt >= WIND_RED else "orange" if wind_kt >= WIND_ORANGE else "yellow" if wind_kt >= WIND_YELLOW else None

def advisory_number(text):
    """'010' -> '10', '010A' -> '10A', '10.0' -> '10'; None for nothing."""
    m = re.fullmatch(r"0*(\d+)(?:\.0+)?([A-Za-z]?)", str(text or "").strip())
    return (m.group(1) + m.group(2).upper()) if m else None

# ---------- longitudes in one frame ----------
# A storm near the 180th meridian is worked out in one unbroken frame of longitude round its position, so 181.5 stands for 178.5 W.
def near(x, ref):
    """The longitude x written within 180 degrees of ref: near(-178.5, 179) is 181.5."""
    return x + 360.0 * round((ref - x) / 360.0)

def plain(x):
    """A longitude back in -180 to 180."""
    return round((x + 180.0) % 360.0 - 180.0, 6)

def unwrap(ring, ref=None):
    """A ring or line with no jump across the 180th meridian: each vertex is written near the one before it, the first near ref."""
    out, prev = [], ref
    for p in ring:
        x = float(p[0]) if prev is None else near(float(p[0]), prev)
        out.append([x, float(p[1])]); prev = x
    return out

def _bbox(ring):
    xs = [p[0] for p in ring]; ys = [p[1] for p in ring]
    return min(xs), min(ys), max(xs), max(ys)

# ---------- the list: parsing ----------
def parse_list(doc, skipped=None):
    """CurrentStorms.json -> one row per storm. An entry with no id, or an id that is not an Atlantic, East Pacific or
    Central Pacific storm, is left out and named in skipped (a list). five_url and radii_url are the advisory's two zip
    files, None when the list gives none; advisory and issued are those of the forecast files."""
    out = []
    for s in doc.get("activeStorms") or []:
        if not isinstance(s, dict): s = {}
        sid = str(s.get("id") or "").strip().lower()
        if not re.fullmatch(r"(al|ep|cp)\d{6}", sid):
            if skipped is not None: skipped.append(f"{str(s.get('name') or '?')[:40]} ({str(s.get('id') or 'no id')[:20]}): not an Atlantic, East Pacific or Central Pacific storm id")
            continue
        def part(key): return s.get(key) if isinstance(s.get(key), dict) else {}
        def number(v):
            try: return float(v)
            except (TypeError, ValueError): return None
        cone, radii = part("trackCone"), part("forecastWindRadiiGIS")
        name = " ".join(str(s.get("name") or "").split()) or sid.upper()
        kind = str(s.get("classification") or "").strip().upper() or None
        lon = number(s.get("longitudeNumeric"))
        out.append({"storm_id": sid, "basin": sid[:2], "name": name, "storm_type": kind, "title": f"{KINDS.get(kind, 'Tropical cyclone')} {name}",
                    "lon": plain(lon) if lon is not None else None, "lat": number(s.get("latitudeNumeric")), "wind_kt": number(s.get("intensity")), "pressure_mb": number(s.get("pressure")),
                    "updated": _base.utc(s.get("lastUpdate")), "url": part("forecastGraphics").get("url") or part("publicAdvisory").get("url") or HOME,
                    "advisory": advisory_number(cone.get("advNum")), "issued": _base.utc(cone.get("issuance")), "five_url": cone.get("zipFile") or None, "radii_url": radii.get("zipFile") or None})
    return out

# ---------- the forecast files: parsing ----------
def read_dbf(raw):
    """The rows of a shapefile's attribute table (dBase), every value as text with the padding taken off."""
    try: n, head, size = struct.unpack("<IHH", raw[4:12])
    except struct.error: raise ValueError("not an attribute table")
    fields, i = [], 32
    while i + 32 <= min(head, len(raw)) and raw[i] != 0x0D:
        fields.append((raw[i:i + 11].split(b"\0")[0].decode("ascii", "replace"), raw[i + 16])); i += 32
    rows = []
    for k in range(n):
        rec = raw[head + k * size: head + (k + 1) * size]
        if len(rec) < size: raise ValueError("an attribute table shorter than it says")
        o, row = 1, {}
        for name, width in fields: row[name] = rec[o:o + width].decode("latin-1").strip(); o += width
        rows.append(row)
    return rows

def read_shp(raw):
    """The records of a shapefile of polygons or lines, in file order: each a list of parts, each part a list of
    [lon, lat]. A record of another kind is an empty list."""
    out, i = [], 100
    while i + 8 <= len(raw):
        size = 2 * struct.unpack(">i", raw[i + 4:i + 8])[0]; body = raw[i + 8:i + 8 + size]; i += 8 + max(size, 0)
        kind = struct.unpack("<i", body[:4])[0] if len(body) >= 4 else 0
        if kind % 10 not in (3, 5) or len(body) < 44: out.append([]); continue
        parts, points = struct.unpack("<ii", body[36:44])
        if parts < 0 or points < 0 or 44 + 4 * parts + 16 * points > len(body): raise ValueError("a shape record shorter than it says")
        starts = list(struct.unpack(f"<{parts}i", body[44:44 + 4 * parts])) + [points]
        xy = struct.unpack(f"<{2 * points}d", body[44 + 4 * parts:44 + 4 * parts + 16 * points])
        out.append([[[xy[2 * k], xy[2 * k + 1]] for k in range(a, b)] for a, b in zip(starts, starts[1:])])
    return out

def thin(ring, tol=CONE_TOL):
    """A ring with the vertices left out that lie within tol degrees of the outline the others draw (Douglas-Peucker;
    a degree of longitude counted at its width at that latitude). The first and last vertex stay."""
    n = len(ring)
    if n < 5: return list(ring)
    keep = [False] * n; keep[0] = keep[-1] = True
    todo = [(0, n - 1)]
    while todo:
        a, b = todo.pop()
        if b - a < 2: continue
        (x0, y0), (x1, y1) = ring[a], ring[b]; k = math.cos(math.radians((y0 + y1) / 2))
        dx, dy = (x1 - x0) * k, y1 - y0; span = dx * dx + dy * dy; far, at = -1.0, None
        for i in range(a + 1, b):
            px, py = (ring[i][0] - x0) * k, ring[i][1] - y0
            f = 0.0 if span == 0 else max(0.0, min(1.0, (px * dx + py * dy) / span))
            d = (px - f * dx) ** 2 + (py - f * dy) ** 2
            if d > far: far, at = d, i
        if far > tol * tol: keep[at] = True; todo += [(a, at), (at, b)]
    return [p for p, k in zip(ring, keep) if k]

def _clockwise(ring):
    return sum((x1 - x0) * (y1 + y0) for (x0, y0), (x1, y1) in zip(ring, ring[1:])) > 0

def read_zip(raw):
    """One of the Center's forecast zip files -> what this feed reads from it, as plain values:
    {"points": the rows of the forecast points table (POINT_FIELDS), "cones": [{"FCSTPRD", "ADVISNUM", "rings"}] one per
    cone polygon, its outer rings thinned and rounded to four places, "radii": the rows of the forecast wind radii table
    (RADII_FIELDS)}. A list is empty when the zip holds no such file. Raises ValueError for something that is not a zip
    of shapefiles. The outer rings of a shapefile polygon run clockwise; a ring that runs the other way is a hole and is
    left out."""
    out = {"points": [], "cones": [], "radii": []}
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
        names = {i.filename.lower(): i for i in z.infolist() if i.file_size <= MAX_MEMBER}
        for name in sorted(names):
            if name.endswith("_pts.dbf"): out["points"] += [{k: r.get(k) for k in POINT_FIELDS} for r in read_dbf(z.read(names[name]))]
            elif name.endswith("_forecastradii.dbf"): out["radii"] += [{k: r.get(k) for k in RADII_FIELDS} for r in read_dbf(z.read(names[name]))]
            elif name.endswith("_pgn.shp") and name[:-4] + ".dbf" in names:
                for attrs, parts in zip(read_dbf(z.read(names[name[:-4] + ".dbf"])), read_shp(z.read(names[name]))):
                    rings = [p for p in parts if len(p) >= 4 and p[0] == p[-1]]
                    rings = [p for p in rings if _clockwise(p)] or rings
                    out["cones"].append({"FCSTPRD": attrs.get("FCSTPRD"), "ADVISNUM": attrs.get("ADVISNUM"), "rings": [[[round(x, 4), round(y, 4)] for x, y in thin(p)] for p in rings]})
    except (zipfile.BadZipFile, struct.error, KeyError, IndexError, OSError) as e: raise ValueError(f"not a zip of forecast shapefiles: {type(e).__name__}: {e}")
    return out

def _num(v):
    """A number from the files' text; None for nothing and for 9999, which the Center writes where it gives no value."""
    try: f = float(v)
    except (TypeError, ValueError): return None
    return None if f >= 9999 else f

def _day_near(text, around):
    """'26/0600' (day of the month, hour and minute, UTC) -> the datetime with that day nearest to `around`; None for nonsense."""
    m = re.fullmatch(r"(\d{1,2})/(\d{2})(\d{2})", str(text or "").strip())
    if not m or around is None: return None
    best = None
    for step in (-1, 0, 1):
        y, mon = around.year, around.month + step
        if mon < 1: y, mon = y - 1, 12
        if mon > 12: y, mon = y + 1, 1
        try: d = datetime.datetime(y, mon, int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError: continue
        if best is None or abs(d - around) < abs(best - around): best = d
    return best

def _hour(text):
    """'2024092521' -> datetime, or None."""
    try: return datetime.datetime.strptime(str(text or "").strip()[:10], "%Y%m%d%H")
    except ValueError: return None

def _date_of(advdate):
    """The date at the end of '400 PM CDT Wed Sep 25 2024' as a datetime at noon; None when it is not there. Only the
    date is used, to tell the month and year: the hour is local time and is not read."""
    m = re.search(r"([A-Za-z]{3})[a-z]*\s+(\d{1,2})\s+(\d{4})\s*$", str(advdate or ""))
    try: return datetime.datetime(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2)), 12) if m else None
    except (KeyError, ValueError): return None

def _destination(lon, lat, bearing, km):
    """The point km away from (lon, lat) on a bearing in degrees from north, on the sphere geo.km() uses."""
    d, b, p = km / 6371.0, math.radians(bearing), math.radians(lat)
    p2 = math.asin(min(1.0, max(-1.0, math.sin(p) * math.cos(d) + math.cos(p) * math.sin(d) * math.cos(b))))
    return lon + math.degrees(math.atan2(math.sin(b) * math.sin(d) * math.cos(p), math.cos(d) - math.sin(p) * math.sin(p2))), math.degrees(p2)

def _bearing(lon1, lat1, lon2, lat2):
    """The bearing in degrees from north, 0 to 360, from the first point to the second."""
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    return math.degrees(math.atan2(math.sin(dl) * math.cos(p2), math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl))) % 360.0

def radius_ring(lon, lat, nm, step=15):
    """The outline of a wind radius round a position: four quarter circles, one per quadrant (NE, SE, SW, NW), each at
    its own distance in nautical miles, a vertex every `step` degrees. Closed. For the map; the county test uses the distances themselves."""
    pts = []
    for i, r in enumerate(nm):
        for b in range(i * 90, i * 90 + 91, step):
            x, y = _destination(lon, lat, b, r * KM_PER_NM) if r else (lon, lat)
            pts.append([round(x, 3), round(y, 3)])
    return pts + [pts[0]]

def build(storm, five, radii=None):
    """One advisory from the two files as read_zip() gives them (radii may be None: a storm with no wind radii).
    storm: a parse_list() row; for a past advisory read by address {"storm_id": ...} is enough, and the issue time is
    then taken from the radii file, or failing that as three hours after the forecast's own hour (which is wrong by
    three hours for an advisory between the six-hourly ones).
    Returns {"storm_id", "advisory", "issued", "synoptic", "title", "status", "lon", "lat", "wind_kt", "gust_kt",
    "max_forecast_kt", "forecast_hours", "points" [{valid_time, kind, tau_hours, lon, lat, wind_kt, gust_kt, status,
    radii {kt: [NE, SE, SW, NW] in nautical miles}}], "cone" (GeoJSON geometry or None), "cone_rings", "wind_areas"
    [{valid_time, tau_hours, kt, nm, ring}], "crosses_180"}, with times as text. Longitudes of points are -180 to 180;
    those of the cone and the wind areas are in the storm's frame. None when the files hold no position at hour 0.

    A position's status is the files' own word, from two fields that do not always agree: a forecast position after
    the storm has left the tropics reads 'Post-Tropical Cyclone' in one and 'Subtropical Storm' in the other, and the
    first is kept. At issue time the status is taken from the storm's title ('Potential Tropical Cyclone Nine')."""
    rows = {}
    for p in (five or {}).get("points") or []:
        tau, lon, lat = _num(p.get("TAU")), _num(p.get("LON")), _num(p.get("LAT"))
        if tau is not None and lon is not None and lat is not None and -90 <= lat <= 90: rows.setdefault(tau, (tau, lon, lat, p))
    if 0 not in rows: return None
    rows = [rows[t] for t in sorted(rows)]; first = rows[0][3]
    by_tau = {}
    for r in (radii or {}).get("radii") or []:
        tau, kt, nm = _num(r.get("TAU")), _num(r.get("RADII")), [_num(r.get(k)) or 0.0 for k in QUADRANTS]
        if tau is not None and kt in (34, 50, 64) and any(nm): by_tau.setdefault(tau, {})[int(kt)] = nm
    at0 = next((r for r in (radii or {}).get("radii") or [] if _num(r.get("TAU")) == 0), None)
    issued = _when(storm.get("issued")) or (_hour(at0.get("VALIDTIME")) if at0 else None)
    synoptic = _hour(at0.get("SYNOPTIME")) if at0 else None
    if synoptic is None:     # no radii file: count back from the first forecast position. Hour 0's own time is not used: for an advisory between the six-hourly ones it is the last full advisory's issue time
        around = issued or _date_of(first.get("ADVDATE"))
        ahead = _day_near(rows[1][3].get("VALIDTIME"), around) if len(rows) > 1 else None
        synoptic = ahead - datetime.timedelta(hours=rows[1][0]) if ahead else _day_near(first.get("VALIDTIME"), around)
    if issued is None and synoptic is not None: issued = synoptic + datetime.timedelta(hours=3)
    if issued is None: raise ValueError("no time can be read for the advisory")
    if synoptic is None: synoptic = issued - datetime.timedelta(hours=3)
    ref = plain(rows[0][1]); points = []
    name = " ".join(str(first.get("STORMNAME") or "").split())
    for tau, lon, lat, p in rows:
        t = issued if tau == 0 else synoptic + datetime.timedelta(hours=tau)
        status = p.get("STORMSRC") if p.get("STORMSRC") and p.get("STORMSRC") != "Tropical Cyclone" else p.get("TCDVLP") or KINDS.get(p.get("STORMTYPE")) or p.get("STORMTYPE")
        if tau == 0 and len(name.split()) > 1: status = name.rsplit(" ", 1)[0]     # at issue time the storm's own title says what it is; the two fields can say otherwise
        points.append({"valid_time": _stamp(t), "kind": "now" if tau == 0 else "forecast", "tau_hours": round((t - issued).total_seconds() / 3600, 1), "lon": plain(lon), "lat": lat,
                       "wind_kt": _num(p.get("MAXWIND")), "gust_kt": _num(p.get("GUST")), "status": status, "radii": by_tau.get(tau, {})})
    cones = [c for c in (five or {}).get("cones") or [] if c.get("rings")]
    best = max(cones, key=lambda c: _num(c.get("FCSTPRD")) or 0) if cones else None
    rings = [unwrap(r, ref) for r in best["rings"]] if best else []
    cone = None if not rings else {"type": "Polygon", "coordinates": [rings[0]]} if len(rings) == 1 else {"type": "MultiPolygon", "coordinates": [[r] for r in rings]}
    areas, prev = [], ref
    for p in points:
        prev = near(p["lon"], prev)
        areas += [{"valid_time": p["valid_time"], "tau_hours": p["tau_hours"], "kt": kt, "nm": nm, "ring": radius_ring(prev, p["lat"], nm)} for kt, nm in sorted(p["radii"].items())]
    ahead = [p for p in points if p["kind"] == "forecast"]
    xs = [x for r in rings for x, _ in r] + [x for a in areas for x, _ in a["ring"]] + [x for _, x, _, _, _ in track_of({"lon": ref, "points": points})]
    return {"storm_id": storm["storm_id"], "advisory": advisory_number(storm.get("advisory")) or advisory_number(first.get("ADVISNUM")) or "?", "issued": _stamp(issued), "synoptic": _stamp(synoptic),
            "title": name or storm.get("title") or storm["storm_id"].upper(), "status": points[0]["status"], "lon": ref, "lat": points[0]["lat"], "wind_kt": points[0]["wind_kt"],
            "gust_kt": points[0]["gust_kt"], "max_forecast_kt": max((p["wind_kt"] or 0 for p in ahead), default=None), "forecast_hours": max((p["tau_hours"] for p in ahead), default=0.0),
            "points": points, "cone": cone, "cone_rings": rings, "wind_areas": areas, "crosses_180": bool(xs) and (max(xs) > 180.0 or min(xs) < -180.0)}

# ---------- what the forecast reaches (no network, no database) ----------
def track_of(adv):
    """The forecast track as [(time, lon in the storm's frame, lat, wind_kt, radii)]: the position at issue time, then the forecast positions."""
    out, prev = [], adv["lon"]
    for p in adv["points"]:
        prev = near(p["lon"], prev)
        out.append((_when(p["valid_time"]), prev, p["lat"], p["wind_kt"] or 0.0, p.get("radii") or {}))
    return out

def _samples(track):
    """The track at about hourly steps: [(time, lon, lat, {kt: [NE, SE, SW, NW]})]. Between two positions a radius is
    read on a straight line where both have it; one that only one of them has counts at that position alone."""
    out = []
    for (t0, x0, y0, _, r0), (t1, x1, y1, _, r1) in zip(track, track[1:]):
        n = max(1, int(round((t1 - t0).total_seconds() / 3600)))
        for j in range(n):
            f = j / n
            rr = {kt: [a + (b - a) * f for a, b in zip(nm, r1[kt])] for kt, nm in r0.items() if kt in r1} if j else r0
            out.append((t0 + (t1 - t0) * f, x0 + (x1 - x0) * f, y0 + (y1 - y0) * f, rr))
    return out + [(t, x, y, rr) for t, x, y, _, rr in track[-1:]]

def _closest(track, px, py):
    """(km, time, wind_kt) where the track comes nearest a point, the earliest such place on the track. The nearest
    place on each leg is found on a flat map round the point; the distance to it is the great-circle one."""
    best = None
    legs = list(zip(track, track[1:])) or [(track[0], track[0])]
    c = math.cos(math.radians(py))
    for i, ((t0, x0, y0, w0, _), (t1, x1, y1, w1, _)) in enumerate(legs):
        ax, ay, dx, dy = (x0 - px) * c, y0 - py, (x1 - x0) * c, y1 - y0
        span = dx * dx + dy * dy
        f = 0.0 if span == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / span))
        d = geo.km(px, py, x0 + f * (x1 - x0), y0 + f * (y1 - y0))
        if best is None or d < best[0] - 1e-6: best = (d, i, f)
    d, i, f = best
    (t0, _, _, w0, _), (t1, _, _, w1, _) = legs[i]
    return d, t0 + (t1 - t0) * f, w0 + (w1 - w0) * f

def _in_rings(x, y, rings):
    return any(b[0] <= x <= b[2] and b[1] <= y <= b[3] and geo._in_ring(x, y, r) for r, b in rings)

def basis_words(tie, area_kt):
    """Why a county is tied, in words, for `basis`."""
    also = f", and within the forecast {area_kt} kt wind radius" if area_kt else ""
    if tie == "cone": return "the county's centre is inside the forecast cone" + also
    if tie == "track": return f"the county's centre is outside the forecast cone and within {NEAR_KM} km of the forecast track" + also
    return f"the county's centre is outside the forecast cone and within the forecast {area_kt} kt wind radius"

def reach(adv, centres):
    """The counties one advisory's forecast is tied to. centres: [(fips, lon, lat)], the county centres.
    A county is returned when its centre is inside the cone, within NEAR_KM of the forecast track or within a forecast
    wind radius (see the top of the file).
    Each row has the COUNTY_COLS keys, times as text. Sorted by the time the rule goes by, then by FIPS."""
    track = track_of(adv)
    if not track: return []
    ref, issued = adv["lon"], _when(adv["issued"])
    cone = [(r, _bbox(r)) for r in adv.get("cone_rings") or []]
    samples = [s for s in _samples(track) if s[3]]
    reach_km = max((max(max(nm) for nm in s[3].values()) for s in samples), default=0.0) * KM_PER_NM
    xs = [t[1] for t in track] + [x for r, _ in cone for x, _ in r]; ys = [t[2] for t in track] + [y for r, _ in cone for _, y in r]
    pad = max(reach_km, NEAR_KM) / 111.0 + 0.5; wide = pad / max(0.2, math.cos(math.radians(min(80.0, max(abs(min(ys)), abs(max(ys))) + pad))))
    box = (min(xs) - wide, min(ys) - pad, max(xs) + wide, max(ys) + pad)      # a centre outside it is in no cone and within no radius
    out = []
    for fips, lon, lat in centres:
        x = near(lon, ref)
        if not (box[0] <= x <= box[2] and box[1] <= lat <= box[3]): continue
        in_cone = _in_rings(x, lat, cone)
        top, since = None, None
        for t, sx, sy, rr in samples:
            if abs(sy - lat) * 111.0 > reach_km + 20: continue
            d = geo.km(sx, sy, x, lat)
            if d > reach_km: continue
            quadrant = int(_bearing(sx, sy, x, lat) // 90) % 4
            for kt, nm in rr.items():
                if d <= nm[quadrant] * KM_PER_NM:
                    if since is None or t < since: since = t
                    if top is None or kt > top: top = kt
        km, when, wind = _closest(track, x, lat)
        tie = "cone" if in_cone else "track" if km <= NEAR_KM else "wind" if top is not None else None
        if tie is None: continue
        when = when.replace(microsecond=0); counts_from = since if tie == "wind" else when
        levels = [lv for lv in (level_of(wind) if tie != "wind" else None, level_of(top)) if lv]
        out.append({"fips": fips, "tie": tie, "in_cone": in_cone, "area_kt": top, "km": round(km, 1), "closest_time": _stamp(when),
                    "closest_hours": round((when - issued).total_seconds() / 3600, 1), "wind_kt": round(wind, 1), "wind_time": _stamp(since.replace(microsecond=0)) if since else None,
                    "lead_hours": round((counts_from - issued).total_seconds() / 3600, 1), "level": max(levels, key=rank) if levels else None, "basis": basis_words(tie, top)})
    return sorted(out, key=lambda r: (r["lead_hours"], r["fips"]))

def when_of(row):
    """The forecast time the rule goes by for one county: closest approach, or for a county tied by wind alone the first time a radius covers it."""
    return row["wind_time"] if row["tie"] == "wind" and row.get("wind_time") else row["closest_time"]

def fires(row, now):
    """True when a county's level counts at the time `now`: it has one, and the time the rule goes by is within LEAD_HOURS ahead and no more than PAST_HOURS past."""
    hours = (_when(when_of(row)) - _when(now)).total_seconds() / 3600
    return bool(row.get("level")) and -PAST_HOURS <= hours <= LEAD_HOURS

def shift(points, before):
    """How far the forecast moved between two advisories: the greatest distance between where this advisory and the
    one before put the storm at the same time. {"km", "valid_time"}, or None when the two forecasts do not overlap."""
    old = [(_when(p["valid_time"]), p["lon"], p["lat"]) for p in before]
    best = None
    for p in points:
        if p["kind"] != "forecast": continue
        t = _when(p["valid_time"])
        for (t0, x0, y0), (t1, x1, y1) in zip(old, old[1:]):
            if t0 <= t <= t1:
                f = (t - t0).total_seconds() / max(1.0, (t1 - t0).total_seconds())
                x0 = near(x0, p["lon"]); x1 = near(x1, x0)
                d = geo.km(p["lon"], p["lat"], x0 + (x1 - x0) * f, y0 + (y1 - y0) * f)
                if best is None or d > best[0]: best = (d, p["valid_time"])
                break
    return {"km": round(best[0]), "valid_time": best[1]} if best else None

def _centres():
    return [(r["fips"], r["lon"], r["lat"]) for r in q("SELECT fips, lon, lat FROM counties WHERE lon IS NOT NULL AND lat IS NOT NULL")]

# ---------- storing ----------
def _advisory_ops(adv, rows, now):
    """The writes that add or replace one advisory with its positions and counties."""
    sid, num = adv["storm_id"], adv["advisory"]
    top = max((r["level"] for r in rows if r["level"]), key=rank, default="none")
    ops = [(f"DELETE FROM {t} WHERE storm_id = ? AND advisory = ?", [sid, num]) for t in ("cyclone_advisories", "cyclone_points", "cyclone_advisory_counties")]
    ops.append(("INSERT INTO cyclone_advisories VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [sid, num, _when(adv["issued"]), _when(adv["synoptic"]), adv["title"], adv["status"], adv["lon"], adv["lat"], adv["wind_kt"], adv["gust_kt"], adv["max_forecast_kt"], adv["forecast_hours"], top,
                 json.dumps(adv["cone"]) if adv["cone"] else None, json.dumps(adv["wind_areas"]) if adv["wind_areas"] else None, adv["crosses_180"], now]))
    ops.append(("INSERT INTO cyclone_points VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(sid, num, _when(p["valid_time"]), p["kind"], p["tau_hours"], p["lon"], p["lat"], p["wind_kt"], p["gust_kt"], p["status"]) for p in adv["points"]], True))
    if rows: ops.append(("INSERT INTO cyclone_advisory_counties VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         [(sid, num, r["fips"], r["tie"], r["in_cone"], r["area_kt"], r["km"], _when(r["closest_time"]), r["closest_hours"], r["wind_kt"], _when(r["wind_time"]), r["lead_hours"], r["level"], r["basis"]) for r in rows], True))
    return ops

def _storm_op(s, now):
    """The write that adds or refreshes one storm's row. s has the STORM_COLS keys."""
    sets = ", ".join(f"{c} = excluded.{c}" for c in STORM_COLS if c != "storm_id") + ", fetched_at = excluded.fetched_at"
    return (f"INSERT INTO cyclone_storms ({', '.join(STORM_COLS)}, first_seen, fetched_at) VALUES ({','.join('?' * len(STORM_COLS))}, ?, ?) ON CONFLICT (storm_id) DO UPDATE SET {sets}",
            [_when(s.get(c)) if c in ("updated", "latest_issued") else s.get(c) for c in STORM_COLS] + [now, now])

def store(storm, adv, rows=None, is_current=False):
    """Add or replace one advisory outside a pass (a past advisory read back), with what it reaches, as one
    transaction. The storm's row is added when there is none; an advisory newer than the newest held becomes the
    storm's latest. Returns True when the advisory was not held."""
    if rows is None: rows = reach(adv, _centres())
    now = C.utcnow(); sid = adv["storm_id"]
    new = not q("SELECT 1 FROM cyclone_advisories WHERE storm_id = ? AND advisory = ?", [sid, adv["advisory"]])
    had = (q("SELECT * FROM cyclone_storms WHERE storm_id = ?", [sid]) or [None])[0]
    row = dict(had) if had else {"storm_id": sid, "basin": sid[:2], "name": storm.get("name") or adv["title"].split()[-1], "storm_type": storm.get("storm_type"), "url": storm.get("url") or HOME, "is_current": False}
    if not had or row.get("latest_issued") is None or _when(adv["issued"]) >= row["latest_issued"]:
        row.update(title=adv["title"], lon=adv["lon"], lat=adv["lat"], wind_kt=adv["wind_kt"], latest_advisory=adv["advisory"], latest_issued=adv["issued"], is_current=bool(is_current))
    db.tx([_storm_op(row, now)] + _advisory_ops(adv, rows, now))
    return new

# ---------- fetching ----------
def _zip(url, tag):
    if not http.on_host(url, HOSTS): raise ValueError(f"a forecast file that is not on {HOSTS[0]}: {str(url)[:80]}")
    raw = http.fetch(url, tries=2, timeout=40, min_interval=1, max_bytes=20_000_000, hosts=HOSTS); _base.capture(NAME, tag, raw, suffix="zip", keep=200)
    return read_zip(raw)

def fetch_advisory(five_url, radii_url=None):
    """The two files of one advisory as read_zip() gives them: (track and cone, wind radii or None when no address is given)."""
    five = _zip(five_url, "5day")
    return five, _zip(radii_url, "fcst") if radii_url else None

def past_urls(storm_id, advisory):
    """Where the Center keeps a past advisory's two files: ('.../al092024_5day_010.zip', '.../al092024_fcst_010.zip')."""
    m = re.fullmatch(r"(\d+)([A-Za-z]?)", str(advisory))
    if not m or not re.fullmatch(r"(al|ep|cp)\d{6}", str(storm_id)): raise ValueError("a storm id like al092024 and an advisory like 10 or 10A")
    num = f"{int(m.group(1)):03d}{m.group(2).upper()}"
    return ARCHIVE.format(storm_id, "5day", num), ARCHIVE.format(storm_id, "fcst", num)

def backfill(storm_id, advisories):
    """Fetch and store past advisories of one storm from the Center's archive, in the order given. Returns how many were stored.
    For looking back at a storm; a pass reads only the newest advisory."""
    n = 0
    for num in advisories:
        five, radii = fetch_advisory(*past_urls(storm_id, num))
        adv = build({"storm_id": storm_id, "advisory": num}, five, radii)
        if adv: store({"storm_id": storm_id}, adv); n += 1
    return n

def poll():
    """One pass. Reads the list; for each storm whose advisory is not held, reads its two files (at most MAX_FETCH
    storms, and no more once MAX_FAILED have failed) and works out the counties; then writes everything as one transaction. Returns the new advisories as
    'al092024#10'. Raises, having changed nothing, when the list cannot be read. An advisory that cannot be read is
    named in cyclones:poll_warning and the storm keeps the one it had."""
    raw = http.fetch(LIST, tries=2, timeout=40, min_interval=1, hosts=HOSTS); _base.capture(NAME, "list", raw)
    doc = json.loads(raw)
    if not isinstance(doc, dict) or not isinstance(doc.get("activeStorms"), list): raise RuntimeError("the CurrentStorms.json reply is not a list of storms")
    skipped = []; listed = list({s["storm_id"]: s for s in parse_list(doc, skipped)}.values())
    now = C.utcnow()
    stored = {r["storm_id"]: r for r in q("SELECT * FROM cyclone_storms")}
    held = {(r["storm_id"], r["advisory"]): r["issued"] for r in q("SELECT storm_id, advisory, issued FROM cyclone_advisories")}
    centres = None; ops, new, failed = [], [], []; n = {"read": 0, "kept": 0, "waiting": 0, "no_forecast": 0}
    for s in sorted(listed, key=lambda s: s["issued"] or "", reverse=True):
        had = stored.get(s["storm_id"]) or {}
        row = dict(s, listed_advisory=s["advisory"], latest_advisory=had.get("latest_advisory"), latest_issued=had.get("latest_issued"))
        if not s["five_url"]: n["no_forecast"] += 1
        elif (s["storm_id"], s["advisory"]) in held and (s["issued"] is None or held[(s["storm_id"], s["advisory"])] == _when(s["issued"])): n["kept"] += 1
        elif n["read"] + len(failed) >= MAX_FETCH or len(failed) >= MAX_FAILED: n["waiting"] += 1
        else:
            try:
                adv = build(s, *fetch_advisory(s["five_url"], s["radii_url"]))
                if not adv: raise ValueError("the forecast files hold no position at hour 0")
                if centres is None: centres = _centres()
                ops += _advisory_ops(adv, reach(adv, centres), now); n["read"] += 1; new.append(f"{adv['storm_id']}#{adv['advisory']}")
                if row["latest_issued"] is None or _when(adv["issued"]) >= row["latest_issued"]: row.update(latest_advisory=adv["advisory"], latest_issued=_when(adv["issued"]), title=adv["title"])
            except Exception as e: failed.append(f"{s['title']} advisory {s['advisory'] or '?'}: {type(e).__name__}: {str(e)[:160]}")
        row["is_current"] = bool(s["five_url"]) and row["latest_issued"] is not None and row["latest_issued"] >= now - datetime.timedelta(hours=STALE_HOURS)
        if row["title"].startswith("Tropical cyclone ") and had.get("title"): row["title"] = had["title"]     # the list gave a kind this file has no words for; keep the files' own
        ops.append(_storm_op(row, now))
    ops.append(("UPDATE cyclone_storms SET is_current = FALSE WHERE is_current AND storm_id NOT IN (SELECT unnest(?::VARCHAR[]))", [[s["storm_id"] for s in listed] or [""]]))
    db.tx(ops)
    db.set_meta(f"{NAME}:unresolved", json.dumps({"count": len(skipped), "examples": skipped[:5]}))
    db.set_meta(f"{NAME}:summary", json.dumps(dict(n, listed=len(listed), failed=len(failed), unresolved=len(skipped), current=counts()["current"])))
    db.set_meta(f"{NAME}:poll_warning", "; ".join(([f"{len(failed)} advisor{'ies' if len(failed) != 1 else 'y'} not read, so the storm keeps the one it had: " + "; ".join(failed[:3])] if failed else [])
                                                  + ([f"{n['waiting']} more storm{'s wait' if n['waiting'] != 1 else ' waits'} for the next pass"] if n["waiting"] else [])))
    return new

def seed():
    """The list holds the present state only, so a seed is one pass; backfill() reads past advisories."""
    poll()
    s = json.loads(db.get_meta(f"{NAME}:summary") or "{}"); un = json.loads(db.get_meta(f"{NAME}:unresolved") or "{}"); warn = db.get_meta(f"{NAME}:poll_warning")
    rows = in_force()
    show = "; ".join(f"{r['title']} advisory {r['advisory']} of {zulu(r['issued'])}, {r['wind_kt']:.0f} kt, {len(r['counties'])} counties tied, {sum(1 for c in r['counties'] if c['alerting'])} of them at a level now"
                     for r in rows[:5]) or "none"
    return (f"{s.get('listed', 0)} storms listed, {s.get('current', 0)} with a current forecast: {show}; {s.get('read', 0)} advisories read, {s.get('kept', 0)} already held, "
            f"{s.get('no_forecast', 0)} storms listed with no forecast files; {un.get('count', 0)} unresolved" + (": " + "; ".join(un.get("examples") or []) if un.get("count") else "") + (f"; warning: {warn}" if warn else ""))

# ---------- reading ----------
def advisory(storm_id, number):
    """One stored advisory with its positions and its counties (soonest first), times as text; None when it is not held.
    "geometry" is the cone. A county's "name" and "state" are None for a code the county list does not hold."""
    a = q("SELECT * FROM cyclone_advisories WHERE storm_id = ? AND advisory = ?", [storm_id, number])
    if not a: return None
    a = a[0]
    for k in ("issued", "synoptic", "fetched_at"): a[k] = _stamp(a[k])
    a["geometry"] = json.loads(a.pop("cone")) if a["cone"] else None
    a["cone_rings"] = geo.polygons(a["geometry"])
    a["wind_areas"] = json.loads(a["wind_areas"]) if a["wind_areas"] else []
    a["points"] = q("SELECT valid_time, kind, tau_hours, lon, lat, wind_kt, gust_kt, status FROM cyclone_points WHERE storm_id = ? AND advisory = ? ORDER BY valid_time", [storm_id, number])
    for p in a["points"]:
        p["valid_time"] = _stamp(p["valid_time"])
        p["radii"] = {w["kt"]: w["nm"] for w in a["wind_areas"] if w["valid_time"] == p["valid_time"]}
    a["counties"] = q(f"SELECT k.{', k.'.join(COUNTY_COLS)}, c.name, c.state FROM cyclone_advisory_counties k LEFT JOIN counties c USING (fips) WHERE k.storm_id = ? AND k.advisory = ? ORDER BY k.lead_hours, k.fips", [storm_id, number])
    for c in a["counties"]: c["closest_time"], c["wind_time"] = _stamp(c["closest_time"]), _stamp(c["wind_time"])
    return a

def in_force(fips=None, now=None):
    """The storms with a current forecast as of the last good pass, each with its newest advisory: the storm's row, the
    advisory's fields, "geometry" (the cone), "points", "wind_areas" and "counties". Each county has "alerting": its
    level counts at the time `now` (fires()). "level" is the highest level among the counties alerting now, 'none' when
    there is none; "advisory_level" the highest whatever the time. Narrowed to storms tied to one county when fips is
    given. Highest level first, then the newest advisory."""
    now = now or C.utcnow(); out = []
    for s in q("SELECT * FROM cyclone_storms WHERE is_current ORDER BY latest_issued DESC, storm_id"):
        a = advisory(s["storm_id"], s["latest_advisory"])
        if not a: continue
        for k in ("updated", "latest_issued", "first_seen"): s[k] = _stamp(s[k])
        for c in a["counties"]: c["alerting"] = fires(c, now)
        r = dict(s, **a); r["advisory_level"] = a["level"]; r["source"] = CENTERS.get(s["basin"], SOURCE)
        r["level"] = max((c["level"] for c in a["counties"] if c["alerting"]), key=rank, default="none")
        r["advisories_held"] = q("SELECT count(*) n FROM cyclone_advisories WHERE storm_id = ?", [s["storm_id"]])[0]["n"]
        before = q("SELECT advisory FROM cyclone_advisories WHERE storm_id = ? AND issued < ? ORDER BY issued DESC LIMIT 1", [s["storm_id"], _when(a["issued"])])
        r["previous_advisory"] = before[0]["advisory"] if before else None
        r["shift"] = shift(a["points"], q("SELECT valid_time, lon, lat FROM cyclone_points WHERE storm_id = ? AND advisory = ? ORDER BY valid_time", [s["storm_id"], r["previous_advisory"]])) if before else None
        out.append(r)
    if fips: out = [r for r in out if any(c["fips"] == fips for c in r["counties"])]
    return sorted(out, key=lambda r: -rank(r["level"]))

def counts():
    n = q("""SELECT count(*) n, count(*) FILTER (WHERE EXISTS (SELECT 1 FROM cyclone_advisory_counties k WHERE k.storm_id = s.storm_id AND k.advisory = s.latest_advisory)) tied,
                    (SELECT count(*) FROM cyclone_advisories) held FROM cyclone_storms s WHERE is_current""")[0]
    return {"current": n["n"], "tied": n["tied"], "advisories_held": n["held"]}

def features(r):
    """One in_force() row as GeoJSON features for a map. properties.layer is cone, track (the forecast line), point (a
    position, with its time, wind and kind of storm) or wind_area (a forecast wind radius, with its time and kt). Every
    feature carries storm_id, title and advisory. Longitudes are in the storm's frame and can pass 180 or -180."""
    base = {"storm_id": r["storm_id"], "title": r["title"], "advisory": r["advisory"], "issued": r["issued"]}
    out = []
    if r["geometry"]: out.append({"type": "Feature", "geometry": r["geometry"], "properties": dict(base, layer="cone", forecast_hours=r["forecast_hours"])})
    line = unwrap([[p["lon"], p["lat"]] for p in r["points"]], r["lon"])
    if len(line) > 1: out.append({"type": "Feature", "geometry": {"type": "LineString", "coordinates": line}, "properties": dict(base, layer="track", from_time=r["points"][0]["valid_time"], to_time=r["points"][-1]["valid_time"])})
    for p, xy in zip(r["points"], line):
        out.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": xy},
                    "properties": dict(base, layer="point", kind=p["kind"], valid_time=p["valid_time"], tau_hours=p["tau_hours"], wind_kt=p["wind_kt"], gust_kt=p["gust_kt"], status=p["status"])})
    for w in r["wind_areas"]:
        out.append({"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [w["ring"]]}, "properties": dict(base, layer="wind_area", valid_time=w["valid_time"], tau_hours=w["tau_hours"], kt=w["kt"])})
    return out

def forecast_map(now=None):
    """Every storm with a current forecast as one GeoJSON FeatureCollection (features()), for a map layer."""
    return {"type": "FeatureCollection", "features": [f for r in in_force(now=now) for f in features(r)]}

# ---------- alerts ----------
LEVEL_WORDS = {"red": f"{WIND_RED} kt or more (hurricane strength)", "orange": f"{WIND_ORANGE} to {WIND_RED - 1} kt", "yellow": f"{WIND_YELLOW} to {WIND_ORANGE - 1} kt (tropical storm strength)"}
COUNTIES_NOTE = (f"Counties are tied by their centre: inside the forecast cone, or outside it and within {NEAR_KM} km of the forecast track or within a forecast 34, 50 or 64 kt wind radius. The cone is where the storm's centre "
                 "is likely to track, not the area of damage, and a county the cone crosses without holding its centre is not listed. The wind given is the storm's forecast maximum "
                 "at closest approach, not the wind in the county; the distance is from the county's centre to the forecast track. ")

def _how(c):
    """One county in words: 'inside the forecast cone; closest approach forecast 27 Sep 03:00Z, 105 kt'."""
    approach = f"closest approach forecast {zulu(c['closest_time'])}, {c['wind_kt']:.0f} kt"
    if c["tie"] == "wind": return f"outside the forecast cone, within the forecast {c['area_kt']} kt wind radius" + (f" from {zulu(c['wind_time'])}" if c.get("wind_time") else "") + f"; {approach}"
    return ("inside the forecast cone" if c["tie"] == "cone" else f"outside the forecast cone, within {NEAR_KM} km of the forecast track") + (f" and within the forecast {c['area_kt']} kt wind radius" if c.get("area_kt") else "") + f"; {approach}"

def _began(storm_id, issued, watch):
    """The issue time of the first advisory of the unbroken run, back from the one issued at `issued`, in which a
    watched county had a level within LEAD_HOURS of that advisory's own issue time; None when the newest did not."""
    rows = q("""SELECT a.issued, (SELECT count(*) FROM cyclone_advisory_counties k WHERE k.storm_id = a.storm_id AND k.advisory = a.advisory AND k.level IS NOT NULL
                                  AND k.lead_hours <= ? AND k.fips IN (SELECT unnest(?::VARCHAR[]))) n
                FROM cyclone_advisories a WHERE a.storm_id = ? AND a.issued <= ? ORDER BY a.issued DESC""", [LEAD_HOURS, list(watch) or [""], storm_id, _when(issued)])
    began = None
    for r in rows:
        if not r["n"]: break
        began = r["issued"]
    return _stamp(began)

def evaluate(watch):
    """Alert records, one per storm with a current forecast for which a county in watch is at ALERT_MIN_LEVEL or
    higher within the window (fires()). The lead county in the headline is the one at the highest level, then the
    soonest, then the one with the most dollars in watch."""
    now = C.utcnow(); out = []
    for r in in_force(now=now):
        tied = [c for c in r["counties"] if c["fips"] in watch]
        hit = [c for c in tied if c["alerting"] and rank(c["level"]) >= rank(ALERT_MIN_LEVEL)]
        if not hit: continue
        hit.sort(key=lambda c: (-rank(c["level"]), when_of(c), -(watch.get(c["fips"]) or 0), c["fips"]))
        first = hit[0]; level = first["level"]
        by = {lv: sum(1 for c in hit if c["level"] == lv) for lv in ("red", "orange", "yellow")}
        why = (f"{level.capitalize()}: the storm's forecast maximum wind at closest approach to {first['name']}, {first['state']} is {LEVEL_WORDS[level]}." if first["tie"] != "wind" and level_of(first["wind_kt"]) == level else
               f"{level.capitalize()}: {first['name']}, {first['state']} is within the forecast {first['area_kt']} kt wind radius.")
        center = CENTERS.get(r["basin"], SOURCE)
        rest = len(hit) - 1
        head = (f"{r['title']}: {first['name']} County, {first['state']} is {_how(first)}, forecast track {first['km']:.0f} km from the county's centre."
                + (f" {rest} more watched count{'ies' if rest != 1 else 'y'} {'are' if rest != 1 else 'is'} at a level" + f" ({', '.join(f'{n} {lv}' for lv, n in by.items() if n)} in all)." if rest else "")
                + f" {center} advisory {r['advisory']}, issued {zulu(r['issued'])}; the storm's maximum wind then was {r['wind_kt']:.0f} kt."
                + " The wind is the storm's forecast maximum, not the wind in the county.")
        began = _began(r["storm_id"], r["issued"], watch) or _stamp(max(_when(r["issued"]), min(_when(when_of(c)) for c in hit) - datetime.timedelta(hours=LEAD_HOURS)))
        ends = max(when_of(c) for c in hit)
        states = sorted({c["state"] for c in hit if c["state"]})
        note = (COUNTIES_NOTE + "Closest approach: " + "; ".join(f"{c['name']}, {c['state']} {zulu(c['closest_time'])}, {c['wind_kt']:.0f} kt, {c['km']:.0f} km ({c['basis'][len('the county' + chr(39) + 's centre is '):]})" for c in hit[:8])
                + (f"; and {len(hit) - 8} more" if len(hit) > 8 else "") + ".")
        ahead = [p for p in r["points"] if p["kind"] == "forecast"]
        detail = {"storm_id": r["storm_id"], "hazard": "cyclone", "origin_name": r["title"], "name": r["name"], "storm_type": r["storm_type"], "status": r["status"], "basin": BASINS.get(r["basin"], r["basin"]),
                  "center": center, "advisory": r["advisory"], "advisory_time": r["issued"], "updated": r["issued"], "url": r["url"], "areas": ", ".join(states),
                  "storm_wind_kt": r["wind_kt"], "storm_gust_kt": r["gust_kt"], "max_forecast_kt": r["max_forecast_kt"], "forecast_hours": r["forecast_hours"], "forecast_to": ahead[-1]["valid_time"] if ahead else None,
                  "level_reason": why, "advisory_level": r["advisory_level"], "by_level": by, "lead_hours": LEAD_HOURS, "past_hours": PAST_HOURS,
                  "closest_approach": {"fips": first["fips"], "name": first["name"], "state": first["state"], "tie": first["tie"], "time": first["closest_time"], "wind_kt": first["wind_kt"], "km": first["km"],
                                       "area_kt": first["area_kt"], "wind_time": first["wind_time"]},
                  "km": {c["fips"]: c["km"] for c in hit}, "basis": {c["fips"]: c["basis"] for c in hit}, "closest_time": {c["fips"]: c["closest_time"] for c in hit},
                  "wind_kt": {c["fips"]: c["wind_kt"] for c in hit}, "levels": {c["fips"]: c["level"] for c in hit}, "tie": {c["fips"]: c["tie"] for c in hit},
                  "area_kt": {c["fips"]: c["area_kt"] for c in hit if c["area_kt"]}, "wind_time": {c["fips"]: c["wind_time"] for c in hit if c["wind_time"]},
                  "counties_tied": len(r["counties"]), "watched_tied": len(tied), "watched_later": sum(1 for c in tied if c["level"] and not c["alerting"] and when_of(c) > _stamp(now)),
                  "previous_advisory": r["previous_advisory"], "shift": r["shift"], "advisories_held": r["advisories_held"], "crosses_180": r["crosses_180"], "counties_note": note}
        out.append({"alert_id": f"{NAME}:{r['storm_id']}", "kind": ALERT_KIND, "event": r["title"], "severity": f"{r['status']}, {r['wind_kt']:.0f} kt" if r["wind_kt"] is not None else r["status"],
                    "level": level, "headline": head, "effective": began, "expires": ends, "source": center, "counties": {c["fips"]: None for c in hit}, "detail": detail,
                    "lon": r["lon"], "lat": r["lat"], "geometry": r["geometry"], "keep_onset": False})
    return out
