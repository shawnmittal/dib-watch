"""Volcano notices by county: USGS alert levels for US volcanoes, and the Washington centre's volcanic ash advisories with their ash polygons.

Two sources, both kept in volcano_notices (one row per volcano and source, refreshed in place) with the counties
each row is tied to in volcano_notice_counties.

usgs   https://volcanoes.usgs.gov/vsc/api/volcanoApi/elevated  (JSON, one request: every US volcano above NORMAL /
       GREEN, with its alert level, aviation colour code, position, latest notice and the time the level changed).
       Publisher: US Geological Survey, Volcano Hazards Program. Terms, from
       https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits : "USGS-authored or produced
       data and information are considered to be in the U.S. Public Domain", and credit is asked for.
       Row id usgs:<volcano number>, so a later notice and a change of level both refresh the same row.
       Level, the higher of the two codes:  WARNING or RED -> red,  WATCH or ORANGE -> orange,
       ADVISORY or YELLOW -> yellow,  NORMAL or GREEN -> green,  UNASSIGNED -> none.
       onset is the time the present level began; sent is the latest notice; USGS gives no end time.
       A volcano that leaves the list is no longer current; its row keeps the last level it had on the list.

vaac   https://tgftp.nws.noaa.gov/data/raw/fv/  (the Weather Service file server: the folder listing, then
       fvxxNN.knes..txt, each holding the latest advisory of one of the Washington centre's slots as plain ICAO text).
       Publisher: Washington Volcanic Ash Advisory Center (NOAA). Terms, from https://www.weather.gov/disclaimer :
       "The information on National Weather Service (NWS) Web pages are in the public domain, unless specifically
       noted otherwise".
       The centre's area is the lower 48 states, Hawaii, Central America, the Caribbean, the north of South America
       and the Pacific as far as the Marianas. Alaska is the Anchorage centre's area and is NOT read here; nor are
       the other centres' files in the same folder.
       Row id vaac:<volcano number>: an ash episode is a run of advisories about six hours apart, and each one
       refreshes the row. In force means the newest advisory is under 24 hours old and reports ash.
       Level, from the top of the ash (observed or forecast). An advisory carries no severity word, so this is our
       own reading:  any ash -> yellow,  top at FL300 or higher -> orange,  top at FL450 or higher -> red,
       no ash -> none. The two heights are starting values and have not been tested against past eruptions.
       onset is the observation time of the first advisory of the episode; expires is the first forecast time by
       which the centre expects no ash, NULL when ash is still forecast at +18 hours.
       geometry is a GeoJSON FeatureCollection, one polygon per layer and time: phase observed, estimated or
       forecast, hours 0, 6, 12 or 18, the valid time, and the base and top of the layer.
       A slot file is read again only when the listing shows a new time or size for it, and never when it is more
       than two days old, so a quiet pass is two requests.

Counties. Two different tests are used, and each stored tie says which.
  A volcano level is tied to:
  - the county the volcano stands in, read from the county shapes the seed job writes (feeds/_base.county_at): the
    county whose shape contains the volcano, or failing that the one with a corner of its shape within 25 km
    (NEAR_SHAPE_KM), which is how a volcano on an island the simplified shapes leave out is found;
  - every other county whose centre is within REACH_KM of the volcano, by level: 50 km at yellow or lower, 100 km at
    orange, 200 km at red. A western county is 50 to 100 km across and its centre stands for all of it, so 100 km
    takes in the counties beside the volcano's own; at red the reach is doubled because a hazardous eruption puts
    ash on the ground much further out (Anchorage's centre is 169 km from Mount Spurr, whose 1992 ash closed the
    city's airport). These are starting values, not tested against past eruptions, and a tie by centre is
    approximate.
  The stored distance is always from the volcano to the county's centre. For the county the volcano stands in that
  says how large the county is, not how far anyone is from the volcano: Great Sitkin is in the Aleutians West Census
  Area, a chain of islands whose centre is 646 km away.
  A volcano in no county's shape and with no centre in reach is tied to none and counted as unresolved: the
  seamounts and islands of the Northern Mariana Islands and American Samoa, which have no county here.
  An ash advisory: every county whose centre lies inside one of its polygons, at any of the times it gives. A cloud
  narrower than a county can pass between centres and tie none.
  The USGS levels are not read without the shapes file: the pass says so and leaves the stored rows as they were.

Alerts. One per row, id volcanoes:<row id>, raised when the row is in force at orange or higher (ALERT_MIN_LEVEL)
and tied to a county in the watch list. Yellow and lower are stored for display and raise nothing. A change of
level arrives as the same alert with a new level. A volcano with both a USGS level and an ash advisory has two
alerts: they come from two publishers and cover different counties, and each names the other in detail["also"]."""
import datetime, json, re
from .. import config as C, db, geo, http
from ..db import q
from . import _base

NAME = "volcanoes"
LABEL = "Volcano notices"
NOTE = "USGS alert levels for US volcanoes and the Washington centre's volcanic ash advisories, tied to counties; read every 15 minutes."
ORDER = 220
ABOUT = {"title": "Volcano notices", "publisher": "USGS Volcano Hazards Program; Washington Volcanic Ash Advisory Center (NOAA)", "pages": [("USGS volcano updates", "https://www.usgs.gov/programs/VHP/volcano-updates"), ("Washington VAAC", "https://www.ospo.noaa.gov/products/atmosphere/vaac/")],
         "terms": "USGS data is in the US public domain and asks for credit. Weather Service information is in the public domain unless noted otherwise; it may not be presented as official material once changed.", "ties": ["counties"], "alerts": ["red", "orange"],
         "held": ("SELECT count(*) FROM volcano_notices WHERE is_current", "notices in force"), "newest": "SELECT max(sent) FROM volcano_notices"}
POLL_SECONDS = 900
ALERT_KIND = "volcano"
ALERT_MIN_LEVEL = "orange"
SOURCES = {"usgs": "USGS Volcano Hazards Program", "vaac": "Washington Volcanic Ash Advisory Center (NOAA)"}
USGS_URL = "https://volcanoes.usgs.gov/vsc/api/volcanoApi/elevated"
VAAC_DIR = "https://tgftp.nws.noaa.gov/data/raw/fv/"
VAAC_FILE = re.compile(r"fvxx\d{2}\.knes\.\.txt")     # KNES is the Washington centre; the other names in the folder are other centres' advisories and are not read
VAAC_MAX_AGE_HOURS = 24      # an advisory older than this is not in force
VAAC_READ_HOURS = 48         # a slot file older than this by the listing's clock is not fetched; the extra day covers a listing kept in another time zone
ASH_ORANGE_FL, ASH_RED_FL = 300, 450
REACH_KM = {"red": 200, "orange": 100}; REACH_LOW_KM = 50
NEAR_SHAPE_KM = 25
HOME = "the volcano stands in this county; km is to the county's centre"
HOME_NEAR = f"the volcano is within {NEAR_SHAPE_KM} km of this county's shape; km is to the county's centre"
LEVELS = ["none", "green", "yellow", "orange", "red"]
USGS_LEVEL = {"WARNING": "red", "RED": "red", "WATCH": "orange", "ORANGE": "orange", "ADVISORY": "yellow", "YELLOW": "yellow", "NORMAL": "green", "GREEN": "green"}
ISO = "%Y-%m-%dT%H:%M:%SZ"

db.register("""
CREATE TABLE IF NOT EXISTS volcano_notices (notice_id VARCHAR PRIMARY KEY, origin VARCHAR, kind VARCHAR, volcano VARCHAR, vnum VARCHAR, lon DOUBLE, lat DOUBLE, level VARCHAR,
  alert_level VARCHAR, colour_code VARCHAR, raw_level VARCHAR, headline VARCHAR, body VARCHAR, areas VARCHAR, sent TIMESTAMP, onset TIMESTAMP, expires TIMESTAMP, url VARCHAR,
  source_id VARCHAR, geometry VARCHAR, extra VARCHAR, is_current BOOLEAN, first_seen TIMESTAMP, fetched_at TIMESTAMP);
  -- origin usgs or vaac; kind volcano (an alert level) or ash (an ash advisory); level none, green, yellow, orange or red; raw_level is the source's own words;
  -- times are UTC; geometry and extra are JSON text; is_current: in force at the source as of the last good pass
CREATE TABLE IF NOT EXISTS volcano_notice_counties (notice_id VARCHAR, fips VARCHAR, km DOUBLE, basis VARCHAR);   -- km: from the volcano to the county's centre, also for the county the volcano stands in; basis: why the county is tied, in words
""")
COLS = ["notice_id", "origin", "kind", "volcano", "vnum", "lon", "lat", "level", "alert_level", "colour_code", "raw_level", "headline", "body", "areas", "sent", "onset", "expires",
        "url", "source_id", "geometry", "extra"]

def rank(level): return LEVELS.index(level) if level in LEVELS else 0
def _stamp(t): return t.strftime(ISO) if isinstance(t, (datetime.datetime, datetime.date)) else t
def _when(text): return datetime.datetime.strptime(text, ISO) if isinstance(text, str) else text

# ---------- USGS: parsing ----------
def parse_usgs(items, skipped=None):
    """The 'elevated' list -> one row per volcano. An item with no volcano number or no usable position is left out and named in skipped (a list)."""
    out = []
    for v in items or []:
        if not isinstance(v, dict): v = {}
        try: vnum, lon, lat = str(v["vnum"] or "").strip(), float(v["long"]), float(v["lat"])
        except (KeyError, TypeError, ValueError): vnum = ""
        if not vnum:
            if skipped is not None: skipped.append(f"USGS item with no volcano number or position: {str(v.get('vName') or v.get('noticeId') or '?')[:60]}")
            continue
        alert_level, colour = str(v.get("alertLevel") or "").upper(), str(v.get("colorCode") or "").upper()
        level = max(USGS_LEVEL.get(alert_level, "none"), USGS_LEVEL.get(colour, "none"), key=rank)
        since, sent = _base.utc(v.get("codeChangeDate")), _base.utc(v.get("sentUtc"))
        name = " ".join(str(v.get("vName") or "").split()) or f"Volcano {vnum}"
        out.append({"notice_id": f"usgs:{vnum}", "origin": "usgs", "kind": "volcano", "volcano": name, "vnum": vnum, "lon": lon, "lat": lat, "level": level,
                    "alert_level": alert_level or None, "colour_code": colour or None, "raw_level": f"{alert_level} / {colour}",
                    "headline": " ".join(str(v.get("noticeSynopsis") or f"{name} {colour}/{alert_level}").split()),
                    "body": (f"Alert level {alert_level}, aviation colour code {colour}" + (f", since {since}" if since else "") + "."
                             + (f" Before that: {v.get('alertLevelPrev')} / {v.get('colorCodePrev')}." if v.get("alertLevelPrev") else "")),
                    "areas": None, "sent": sent, "onset": since or sent, "expires": None, "url": v.get("noticeUrl"), "source_id": v.get("noticeId"), "geometry": None,
                    "extra": {"observatory": v.get("obs"), "threat": v.get("nvewsThreat"), "previous_alert_level": v.get("alertLevelPrev"), "previous_colour_code": v.get("colorCodePrev")},
                    "current": True})
    return out

# ---------- ash advisories: parsing ----------
_FIELD = re.compile(r"^([A-Z][A-Z0-9 /+]*?):[ \t]*", re.M)
_POINT = re.compile(r"([NS])(\d{2})(\d{2})\s+([EW])(\d{3})(\d{2})")
_LAYER = re.compile(r"(SFC|FL\d{3})/(FL\d{3})")
_ROW = re.compile(r'href="(fvxx\d{2}\.knes\.\.txt)"(.*)')
_LISTED = re.compile(r"(\d{2})-([A-Za-z]{3})-(\d{4}) (\d{2}):(\d{2})\s*</td>\s*<td[^>]*>\s*([0-9.]+[KMG]?)")
_MONTHS = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}

def _fields(text_):
    parts = _FIELD.split(text_)
    return {parts[i].strip(): " ".join(parts[i + 1].split()) for i in range(1, len(parts) - 1, 2)}

def _near(day, hhmm, ref):
    """'19', '2340' beside the issue time -> the full time: the month (before, same, after) that puts it closest to the issue time."""
    best = None
    for shift in (-1, 0, 1):
        y, m = ref.year + (ref.month - 1 + shift) // 12, (ref.month - 1 + shift) % 12 + 1
        try: t = datetime.datetime(y, m, int(day), int(hhmm[:2]), int(hhmm[2:]))
        except ValueError: continue
        if best is None or abs(t - ref) < abs(best - ref): best = t
    return best

def _layers(value):
    """'SFC/FL130 N1455 W09144 - N1446 W09132 - ... MOV NW 5KT' -> [{"base", "top", "ring"}]; several layers when the text has several.
    A ring that crosses the 180th meridian is written with its western longitudes past 180, so it stays one piece."""
    marks = list(_LAYER.finditer(value))
    out = []
    for i, m in enumerate(marks):
        seg = value[m.end():marks[i + 1].start() if i + 1 < len(marks) else len(value)]
        ring = [[round((-1 if ew == "W" else 1) * (int(lo) + int(lom) / 60), 4), round((-1 if ns == "S" else 1) * (int(la) + int(lam) / 60), 4)] for ns, la, lam, ew, lo, lom in _POINT.findall(seg)]
        if len(ring) >= 3:
            if max(p[0] for p in ring) - min(p[0] for p in ring) > 180: ring = [[round(x + 360, 4) if x < 0 else x, y] for x, y in ring]
            if ring[0] != ring[-1]: ring.append(ring[0])
            out.append({"base": m[1], "top": m[2], "ring": ring})
    return out

def is_note(text_):
    """True for the centre's notes to users, which arrive in the same slots as advisories and name no volcano."""
    f = _fields(text_)
    return "USER MESSAGE" in f.get("VOLCANO", "") or f.get("PSN", "").strip() == "XX"

def parse_vaa(text_):
    """One advisory in the ICAO text form -> a row, or None for a message with no dated issue time, no numbered volcano or no position
    (the centre's notes to users; is_note() tells those from an advisory that could not be read)."""
    f = _fields(text_)
    m = re.match(r"(\d{8})/(\d{4})Z", f.get("DTG", ""))
    name = re.match(r"(.+?)\s+(\d{6})\s*$", f.get("VOLCANO", ""))
    pos = _POINT.search(f.get("PSN", ""))
    if not m or not name or not pos: return None
    try: issued = datetime.datetime.strptime(m[1] + m[2], "%Y%m%d%H%M")
    except ValueError: return None
    lat = (-1 if pos[1] == "S" else 1) * (int(pos[2]) + int(pos[3]) / 60); lon = (-1 if pos[4] == "W" else 1) * (int(pos[5]) + int(pos[6]) / 60)
    feats, tops, clear_at, moving = [], [], None, None
    def add(phase, hours, when, value):
        for ly in _layers(value):
            tops.append(int(ly["top"][2:]))
            feats.append({"type": "Feature", "properties": {"phase": phase, "hours": hours, "valid": _stamp(when), "base": ly["base"], "top": ly["top"]},
                          "geometry": {"type": "Polygon", "coordinates": [ly["ring"]]}})
    seen = None
    for key, phase in (("OBS VA", "observed"), ("EST VA", "estimated")):
        t = re.match(r"(\d{2})/(\d{4})Z", f.get(f"{key} DTG", ""))
        if f"{key} CLD" not in f: continue
        seen = (_near(t[1], t[2], issued) if t else None) or issued
        add(phase, 0, seen, f[f"{key} CLD"])
        mv = re.search(r"MOV\s+([A-Z]+\s+\d+\s*KT|STNR)", f[f"{key} CLD"]); moving = mv[1] if mv else None
    had_ash = bool(feats)
    for hours in (6, 12, 18):
        v = f.get(f"FCST VA CLD +{hours}HR", "")
        t = re.match(r"(\d{2})/(\d{4})Z\s*(.*)", v)
        when = (_near(t[1], t[2], issued) if t else None) or issued + datetime.timedelta(hours=hours)
        before = len(feats); add("forecast", hours, when, t[3] if t else v)
        if len(feats) > before: had_ash, clear_at = True, None
        elif had_ash and clear_at is None and "NO VA EXP" in v: clear_at = when
    top = max(tops, default=None)
    level = "none" if not feats else "red" if top >= ASH_RED_FL else "orange" if top >= ASH_ORANGE_FL else "yellow"
    nxt = re.search(r"(\d{8})/(\d{4})Z", f.get("NXT ADVISORY", ""))
    vname = name[1].strip().title(); area = f.get("AREA", "").title()
    phases = [x["properties"]["phase"] for x in feats]
    words = (f"ash {'observed' if 'observed' in phases else 'estimated' if 'estimated' in phases else 'forecast'} up to FL{top:03d} (about {top * 100:,} ft)"
             + (f", moving {moving}" if moving else "") if feats else "no ash identified")
    last = max((x["properties"]["hours"] for x in feats), default=0)
    return {"notice_id": f"vaac:{name[2]}", "origin": "vaac", "kind": "ash", "volcano": vname, "vnum": name[2], "lon": round(lon, 4), "lat": round(lat, 4), "level": level,
            "alert_level": None, "colour_code": None, "raw_level": "; ".join(x for x in (f.get("ERUPTION DETAILS"), f"top FL{top:03d}" if top is not None else None) if x) or None,
            "headline": f"Volcanic ash advisory {f.get('ADVISORY NR', '')}, {vname}" + (f" ({area})" if area else "") + f": {words}" + (f"; ash forecast to +{last} hours" if last else ""),
            "body": text_.strip(), "areas": area or None, "sent": _stamp(issued), "onset": _stamp(seen or issued), "expires": _stamp(clear_at), "url": None,
            "source_id": f"{f.get('ADVISORY NR', '')} {m[1]}/{m[2]}Z".strip(), "geometry": {"type": "FeatureCollection", "features": feats} if feats else None,
            "extra": {"advisory": f.get("ADVISORY NR"), "eruption_details": f.get("ERUPTION DETAILS"), "top_fl": top, "moving": moving, "remarks": f.get("RMK"), "info_source": f.get("INFO SOURCE"),
                      "next_advisory": _stamp(datetime.datetime.strptime(nxt[1] + nxt[2], "%Y%m%d%H%M")) if nxt else None}}

def newest_per_volcano(rows):
    """Several slots can hold advisories for one volcano (an old one is left behind in its slot): keep the newest of each."""
    by = {}
    for r in rows:
        if r and (r["notice_id"] not in by or r["sent"] > by[r["notice_id"]]["sent"]): by[r["notice_id"]] = r
    return list(by.values())

def vaa_in_force(r, now=None):
    now = now or C.utcnow()
    return r["level"] != "none" and (now - _when(r["sent"])).total_seconds() <= VAAC_MAX_AGE_HOURS * 3600

def listed(html):
    """The folder listing -> {file name: (the time and size the listing shows, as text; that time as a value)} for the Washington centre's slots.
    Both are None for a name whose row could not be read, and such a file is always fetched."""
    out = {n: (None, None) for n in VAAC_FILE.findall(html)}
    for name, rest in _ROW.findall(html):
        m = _LISTED.search(rest)
        if not m or m[2].lower() not in _MONTHS: continue
        try: when = datetime.datetime(int(m[3]), _MONTHS[m[2].lower()], int(m[1]), int(m[4]), int(m[5]))
        except ValueError: continue
        out[name] = (f"{m[1]}-{m[2]}-{m[3]} {m[4]}:{m[5]} {m[6]}", when)
    return out

def to_read(files, seen, now):
    """The slot files worth a request: changed since they were last read (or never read), and not older than VAAC_READ_HOURS."""
    return [n for n, (mark, when) in sorted(files.items()) if (mark is None or seen.get(n) != mark) and (when is None or (now - when).total_seconds() <= VAAC_READ_HOURS * 3600)]

# ---------- counties ----------
def reach_km(level): return REACH_KM.get(level, REACH_LOW_KM)

def home_county(lon, lat):
    """(fips, basis) for the county a volcano stands in, from the county shapes: inside a shape, or failing that within
    NEAR_SHAPE_KM of a shape's corner. (None, None) for a volcano at sea."""
    f = _base.county_at(lon, lat, near_km=0)
    if f: return f, HOME
    f = _base.county_at(lon, lat, near_km=NEAR_SHAPE_KM)
    return (f, HOME_NEAR) if f else (None, None)

def volcano_counties(lon, lat, level, centres, home=(None, None)):
    """[(fips, km, basis)] for a volcano at a level: the county it stands in (home, as home_county() gives it), then every
    other county whose centre is within the level's reach, nearest first. km is from the volcano to the county's
    centre in both cases. centres is [(fips, lon, lat)]."""
    reach = reach_km(level); at = {f: (x, y) for f, x, y in centres}
    out = [(home[0], round(geo.km(lon, lat, *at[home[0]]), 1) if home[0] in at else None, home[1])] if home[0] else []
    d = sorted((round(geo.km(lon, lat, x, y), 1), f) for f, x, y in centres)
    return out + [(f, k, f"county centre within {reach} km of the volcano") for k, f in d if k <= reach and f != home[0]]

def ash_counties(geometry, lon, lat, centres):
    """[(fips, km, basis)] for an ash advisory: every county whose centre lies inside one of its polygons, nearest to the
    volcano first. The basis names the earliest polygon that covers the centre. km is from the volcano."""
    out, got = [], set()
    for ft in (geometry or {}).get("features") or []:
        ring = ft["geometry"]["coordinates"][0]; p = ft["properties"]
        xs, ys = [c[0] for c in ring], [c[1] for c in ring]
        past = max(xs) > 180      # a ring written past the 180th meridian: western centres are moved the same way before the test
        basis = f"under ash {p['phase']} at {p['valid']}" if p["hours"] == 0 else f"under ash forecast for {p['valid']} (+{p['hours']} hours)"
        for f, x, y in centres:
            cx = x + 360 if past and x < 0 else x
            if min(xs) <= cx <= max(xs) and min(ys) <= y <= max(ys) and f not in got and geo.inside(ft["geometry"], cx, y):
                got.add(f); out.append((f, round(geo.km(lon, lat, x, y), 1), basis))
    return sorted(out, key=lambda o: (o[1], o[0]))

def tie(rows, centres):
    """Set each row's "counties"."""
    for r in rows:
        r["counties"] = (ash_counties(r["geometry"], r["lon"], r["lat"], centres) if r["kind"] == "ash"
                         else volcano_counties(r["lon"], r["lat"], r["level"], centres, home_county(r["lon"], r["lat"])))
    return rows

def _centres():
    return [(r["fips"], r["lon"], r["lat"]) for r in q("SELECT fips, lon, lat FROM counties WHERE lon IS NOT NULL AND lat IS NOT NULL")]

# ---------- storing ----------
def store(rows, origin, keep_onset=False, older_than=None):
    """Add or refresh one source's rows with their counties, and settle which of its rows are current, as one transaction.
    Each row has the COLS keys plus "current" and "counties" [(fips, km, basis)]. Returns the ids not seen before.
    The source's other rows stop being current: all of them, or with older_than only those whose notice is older.
    keep_onset: while a row stays in force a later notice does not move its onset forward (an ash episode began with
    its first advisory, not its latest)."""
    rows = list({r["notice_id"]: r for r in rows}.values())
    ids = [r["notice_id"] for r in rows]; now = C.utcnow()
    known = {r["notice_id"] for r in q("SELECT notice_id FROM volcano_notices")}
    sets = ", ".join(f"{c} = excluded.{c}" for c in COLS if c not in ("notice_id", "onset")) + ", is_current = excluded.is_current, fetched_at = excluded.fetched_at, onset = " + (
        "CASE WHEN volcano_notices.is_current AND volcano_notices.onset IS NOT NULL THEN least(volcano_notices.onset, excluded.onset) ELSE excluded.onset END" if keep_onset else "excluded.onset")
    def val(r, c):
        if c in ("sent", "onset", "expires"): return _when(r.get(c))
        if c in ("geometry", "extra") and r.get(c) is not None: return json.dumps(r[c], ensure_ascii=False, sort_keys=True)
        return r.get(c)
    ops = []
    if rows:
        ops += [(f"INSERT INTO volcano_notices ({', '.join(COLS)}, is_current, first_seen, fetched_at) VALUES ({','.join('?' * len(COLS))}, ?, ?, ?) ON CONFLICT (notice_id) DO UPDATE SET {sets}",
                 [[val(r, c) for c in COLS] + [bool(r.get("current")), now, now] for r in rows], True),
                ("DELETE FROM volcano_notice_counties WHERE notice_id IN (SELECT unnest(?::VARCHAR[]))", [ids])]
        tied = [(r["notice_id"], f, km, basis) for r in rows for f, km, basis in r.get("counties") or []]
        if tied: ops.append(("INSERT INTO volcano_notice_counties VALUES (?, ?, ?, ?)", tied, True))
    ops.append(("UPDATE volcano_notices SET is_current = FALSE WHERE origin = ? AND is_current AND notice_id NOT IN (SELECT unnest(?::VARCHAR[]))" + (" AND sent < ?" if older_than else ""),
                [origin, ids or [""]] + ([older_than] if older_than else [])))
    db.tx(ops)
    return [i for i in ids if i not in known]

# ---------- fetching ----------
def _poll_usgs(centres):
    if not _base.county_shapes(): raise RuntimeError("no county shapes file (the seed job's shapes step writes it), so the county a volcano stands in cannot be read")
    raw = http.fetch(USGS_URL, tries=2, timeout=40); _base.capture(NAME, "usgs", raw)
    items = json.loads(raw)
    if not isinstance(items, list): raise RuntimeError("the reply is not a list of volcanoes")
    skipped = []
    rows = tie(parse_usgs(items, skipped), centres)
    new = store(rows, "usgs")
    db.set_meta(f"{NAME}:usgs", json.dumps({"listed": len(items), "stored": len(rows),
                                            "unresolved": skipped + [f"{r['volcano']}: in no county's shape and no county centre within {reach_km(r['level'])} km" for r in rows if not r["counties"]]}))
    return new

def _poll_vaac(centres, now):
    files = listed(http.get_text(VAAC_DIR, tries=2, timeout=40, min_interval=1))
    if not files: raise RuntimeError("no Washington advisory file in the folder listing")
    seen = json.loads(db.get_meta(f"{NAME}:vaac_files") or "{}")
    parsed, notes, bad, done = [], 0, [], {}
    todo = to_read(files, seen, now)
    for n in todo:
        raw = http.fetch(VAAC_DIR + n, tries=2, timeout=40, min_interval=1); _base.capture(NAME, n.split(".")[0], raw, "txt")
        text_ = raw.decode("utf-8", "replace"); r = parse_vaa(text_)
        if r: r["url"] = VAAC_DIR + n; parsed.append(r)
        elif is_note(text_): notes += 1
        else: bad.append(f"{n}: not an advisory this feed can read ({' '.join(text_.split())[:60]})"); continue   # not remembered, so it is read and counted again until the slot changes
        done[n] = files[n][0]
    had = {r["notice_id"]: r["sent"] for r in q("SELECT notice_id, sent FROM volcano_notices WHERE origin = 'vaac'")}
    rows = [r for r in newest_per_volcano(parsed) if not had.get(r["notice_id"]) or _when(r["sent"]) >= had[r["notice_id"]]]   # an older advisory left in another slot does not replace a newer one
    for r in rows: r["current"] = vaa_in_force(r, now)
    new = store(tie(rows, centres), "vaac", keep_onset=True, older_than=now - datetime.timedelta(hours=VAAC_MAX_AGE_HOURS))
    db.set_meta(f"{NAME}:vaac_files", json.dumps({n: (done.get(n) or seen.get(n)) for n in files if done.get(n) or (n not in todo and seen.get(n))}, sort_keys=True))
    db.set_meta(f"{NAME}:vaac", json.dumps({"listed": len(files), "read": len(todo), "advisories": len(parsed), "notes": notes, "unresolved": bad}))
    return new

def poll():
    """One pass over both sources. Returns the ids of rows not seen before. A source that fails leaves its rows as the
    last good pass left them and is named in volcanoes:poll_warning; when both fail the pass raises."""
    now = C.utcnow(); centres = _centres(); new, errors = [], []
    try: new += _poll_usgs(centres)
    except Exception as e: errors.append(f"USGS levels not read: {type(e).__name__}: {str(e)[:200]}")
    try: new += _poll_vaac(centres, now)
    except Exception as e: errors.append(f"ash advisories not read: {type(e).__name__}: {str(e)[:200]}")
    db.set_meta(f"{NAME}:poll_warning", "" if len(errors) != 1 else errors[0] + "; its rows are as the last good pass left them")
    if len(errors) == 2: raise RuntimeError("; ".join(errors))
    un = [x for k in ("usgs", "vaac") for x in json.loads(db.get_meta(f"{NAME}:{k}") or "{}").get("unresolved") or []]
    db.set_meta(f"{NAME}:unresolved", json.dumps({"count": len(un), "examples": un[:5]}))
    return new

def seed():
    """Both sources hold the present state only, so a seed is one pass that reads every recent slot file again."""
    db.set_meta(f"{NAME}:vaac_files", "{}")
    poll()
    rows = in_force()
    usgs, ash = [r for r in rows if r["origin"] == "usgs"], [r for r in rows if r["origin"] == "vaac"]
    v = json.loads(db.get_meta(f"{NAME}:vaac") or "{}"); un = json.loads(db.get_meta(f"{NAME}:unresolved") or "{}"); warn = db.get_meta(f"{NAME}:poll_warning")
    show = lambda rs: ", ".join(f"{r['volcano']} {r['level']} ({len(r['counties'])} counties)" for r in rs) or "none"
    return (f"{len(usgs)} US volcanoes at an elevated level: {show(usgs)}; {len(ash)} ash advisories in force: {show(ash)} "
            f"({v.get('listed', 0)} slot files listed, {v.get('read', 0)} read, {v.get('advisories', 0)} advisories, {v.get('notes', 0)} notes to users); "
            f"{un.get('count', 0)} unresolved" + (": " + "; ".join(un.get("examples") or []) if un.get("count") else "") + (f"; warning: {warn}" if warn else ""))

# ---------- reading ----------
def notices(where="", params=None):
    """Rows with their counties (the volcano's own county first, then nearest centre first), times as text, geometry and extra parsed.
    Highest level first, then the newest notice."""
    out = q(f"SELECT n.* FROM volcano_notices n {where}", params or [])
    tied = {}
    for r in q("SELECT k.notice_id, k.fips, c.name, c.state, k.km, k.basis FROM volcano_notice_counties k LEFT JOIN counties c USING (fips) ORDER BY k.km, k.fips"):
        tied.setdefault(r.pop("notice_id"), []).append(r)
    for cs in tied.values(): cs.sort(key=lambda c: c["basis"] not in (HOME, HOME_NEAR))     # the county the volcano stands in first, then nearest centre first
    for r in out:
        for k in ("sent", "onset", "expires", "first_seen", "fetched_at"): r[k] = _stamp(r[k])
        for k in ("geometry", "extra"): r[k] = json.loads(r[k]) if r[k] else None
        r["source"] = SOURCES.get(r["origin"], r["origin"])
        r["counties"] = tied.get(r["notice_id"], [])
    out.sort(key=lambda r: (r["sent"] or "", r["notice_id"]), reverse=True)
    return sorted(out, key=lambda r: -rank(r["level"]))

def in_force(fips=None, min_level="none"):
    """The notices in force as of the last good pass of each source, each with its counties and their distances;
    narrowed to those tied to one county when fips is given."""
    out = [r for r in notices("WHERE n.is_current") if rank(r["level"]) >= rank(min_level)]
    return [r for r in out if any(c["fips"] == fips for c in r["counties"])] if fips else out

def counts():
    n = {r["origin"]: r["n"] for r in q("SELECT origin, count(*) n FROM volcano_notices WHERE is_current GROUP BY 1")}
    return {"elevated": n.get("usgs", 0), "ash": n.get("vaac", 0)}

# ---------- alerts ----------
def evaluate(watch):
    """Alert records for the notices in force at ALERT_MIN_LEVEL or higher that are tied to a county in watch."""
    rows = in_force(); out = []
    for r in rows:
        if rank(r["level"]) < rank(ALERT_MIN_LEVEL): continue
        hit = [c for c in r["counties"] if c["fips"] in watch]
        if not hit: continue
        ash = r["kind"] == "ash"
        head = " ".join(str(r["headline"] or r["volcano"]).split()).rstrip(". ")
        detail = {"notice_id": r["notice_id"], "hazard": r["kind"], "origin_name": r["volcano"], "vnum": r["vnum"], "url": r["url"], "areas": r["areas"], "updated": r["sent"],
                  "raw_level": r["raw_level"], "alert_level": r["alert_level"], "colour_code": r["colour_code"], "source_id": r["source_id"],
                  "km": {c["fips"]: c["km"] for c in hit}, "basis": {c["fips"]: c["basis"] for c in hit}, "counties_tied": len(r["counties"]),
                  "home_county": next((c["fips"] for c in r["counties"] if c["basis"] in (HOME, HOME_NEAR)), None),
                  "counties_note": ("Counties are those whose centre lies inside an ash polygon, which is approximate. " if ash else
                                    "The county the volcano stands in is read from the county shapes; the others are tied by their centres, which is approximate. ")
                                   + "Distances are from the volcano to each county's centre: "
                                   + "; ".join(f"{c['name']}, {c['state']} " + (f"{c['km']:.0f} km" if c["km"] is not None else "distance not known") + f" ({c['basis'].split(';')[0]})" for c in hit[:8])
                                   + (f"; and {len(hit) - 8} more" if len(hit) > 8 else "") + ".",
                  "also": [x["notice_id"] for x in rows if x["vnum"] == r["vnum"] and x["notice_id"] != r["notice_id"]]}
        if ash: detail.update(top_fl=(r["extra"] or {}).get("top_fl"), level_note="An ash advisory carries no severity word; the level is read from the top of the ash.")
        else: detail.update(reach_km=reach_km(r["level"]), threat=(r["extra"] or {}).get("threat"))
        out.append({"alert_id": f"{NAME}:{r['notice_id']}", "kind": ALERT_KIND, "event": f"{r['volcano']} volcanic ash" if ash else f"{r['volcano']} volcano",
                    "severity": None if ash else r["raw_level"], "level": r["level"],
                    "headline": f"{head}.",
                    "effective": r["onset"] or r["sent"], "expires": r["expires"], "source": r["source"], "counties": {c["fips"]: None for c in hit}, "detail": detail,
                    "lon": r["lon"], "lat": r["lat"], "geometry": r["geometry"], "keep_onset": ash})
    return out
