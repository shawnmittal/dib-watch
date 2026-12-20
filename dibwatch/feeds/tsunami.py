"""Tsunami messages from the two US tsunami warning centers: warnings, advisories and watches, tied to counties by the forecast zones each message names.

Sources. https://www.tsunami.gov/events/xml/PAAQAtom.xml (National Tsunami Warning Center, Palmer: Alaska, the west
coast, and the Atlantic and Gulf coasts) and PHEBAtom.xml (Pacific Tsunami Warning Center, Honolulu: Hawaii, the
Pacific and Caribbean territories, and messages for other countries). Each is an Atom feed of about 2 KB holding ONLY
the center's latest message, with a link to that message as a CAP 1.2 document (4 to 40 KB). The feeds are read every
poll; the CAP document is fetched only when the feed's entry has changed, and only from www.tsunami.gov over https.
Publisher: NOAA, National Weather Service. Terms, from https://www.weather.gov/disclaimer (the page tsunami.gov links
as its disclaimer), read 2026-12-20: "The information on National Weather Service (NWS) Web pages are in the public
domain, unless specifically noted otherwise, and may be used without charge for any lawful purpose so long as you do
not: 1) claim it is your own ..., 2) use it in a manner that implies an endorsement or affiliation with NOAA/NWS, or
3) modify its content and then present it as official government material." The same page: "Timely delivery of data
and products from this server through the Internet is not guaranteed." This feed is not a way to receive a warning.

Rows. tsunami_messages holds one row per event and product: the id is the center (ntwc or ptwc), its event id and the
product (WEAK51 is the National center's public message for Alaska and the west coast, WEHW42 the Pacific center's
statement for Hawaii), all read from the message's address. A later message for the same event and product refreshes
the row, so a warning, its updates and its cancellation are one row and one alert.

Level. One message carries several parts (CAP "info" blocks), each with its own event name and its own stretch of
coast: a warning for one coast, an advisory for the next, a watch beyond. Each part's level is read from its name:
    Tsunami Warning -> red      Tsunami Advisory -> orange      Tsunami Watch -> yellow
    Tsunami Information, Tsunami Cancellation, anything else -> none
A county takes the highest level of the parts that name it; the row takes the highest of all its parts. A message
whose CAP status is not Actual (a test, an exercise) is none throughout. The Pacific center's threat messages for
other countries are stored with the word Threat and level none: they name countries, not US coasts, so they tie no
county and raise nothing. Not one was on the feed when this was written, so that is by the name alone.

In force. A row is in force when it is at yellow or higher and either it is still its center's latest message and
under 24 hours old, or it has left the feed but has not reached its own CAP expiry. The second half is there because
a feed shows one message at a time: a statement about another earthquake can replace a warning that still stands.
The centers set a message to expire 2 to 2.5 hours after it is sent and replace it sooner, so a warning pushed off
the feed for longer than that drops out here until its next update. A warning ends for certain when its center sends
the cancellation (same row, level none).

Counties. A CAP document gives no polygon and no county code. Each part lists the Weather Service public forecast
zones it covers (UGC codes: CAZ101 is Coastal Del Norte), so the route is the Weather Service's own zone-to-county
file (https://www.weather.gov/gis/ZoneCounty, "County-Public Forecast Zones Correlation file", pipe-delimited, one
line per zone and county, same terms as above). It is kept in tsunami_zones and fetched again every 30 days; the page
lists the file in force and the next one, and the newest whose date has come is used.
  - A county is tied when a zone of a part at yellow or higher lies in it. The whole county is tied though only its
    shore is warned, and a zone can reach inland: "North Bay Interior Valleys" is in the list for San Francisco Bay
    and brings Napa County with it.
  - Marine zones (PZZ530) and British Columbia's (BCZ098) are not counties; they are counted and tie nothing.
  - A land zone that is not in the file, a zone whose county is not in the counties table (Guam, the Northern
    Marianas, American Samoa, the Virgin Islands), and a part at yellow or higher that ties no county at all are
    unresolved: counted, with examples, in tsunami:unresolved and in the row's extra.
  - The file names today's counties. Where the counties table still holds an older one the tie goes to that: the
    Chugach and Copper River census areas go to Valdez-Cordova (FORMER).
  - The file is taken as it is, and it is not always right: zone HIZ050, "South Haleakala", is on Maui and is listed
    under Hawaii County.
  - Zones are renumbered about once a year. A message is tied with the file loaded at the time; a new file makes the
    feed read the current messages again.
  - Read too, though no document seen carries them: a UGC county code (CAC015), a SAME or FIPS6 geocode, and for a
    part with no code at all a polygon, tied to the counties whose centre lies inside it.

The same warning from two feeds. The Weather Service feed (nws.py) may carry a tsunami warning by county. The two
are NOT merged here. A part of a National center message carries a VTEC line (/O.NEW.PAAQ.TS.W.0016...); nws.py keys
its alerts by the same line, so the alert's detail gives those keys (vtec) and the ids nws.py would use
(nws_alert_ids) for a later step to link the two. That the Weather Service feed really sends the same line has not
been seen: no tsunami warning was in force on any day this was run.

Alerts. One per row, id tsunami:<row id>, for a row in force that ties a watched county at yellow or higher
(ALERT_MIN_LEVEL). The alert's level is the highest among the WATCHED counties it ties, not the message's highest
anywhere: a warning for the Aleutians with a watch for California is yellow to a watch list that holds only
California. A watch that becomes a warning for a watched county arrives as the same alert, raised.
effective is the earthquake's origin time, which does not move from message to message; expires is the CAP expiry of
the latest message, which the centers push forward with every update.

Untrusted input. The XML is read with xml.etree, which does not fetch external entities; a document that declares a
DTD or an entity is refused unread, and a reply over 5 MB is not read. dibwatch/http.py follows redirects wherever
they lead, so only the first address of a CAP link is held to www.tsunami.gov."""
import datetime, json, re, urllib.parse
import xml.etree.ElementTree as ET
from .. import config as C, db, geo, http
from ..db import q
from . import _base

NAME = "tsunami"
LABEL = "Tsunami messages"
NOTE = "Warnings, advisories and watches from the two US tsunami warning centers, tied to counties by forecast zone; read every 2 minutes."
ORDER = 210
ABOUT = {"title": "Tsunami messages", "publisher": "National and Pacific Tsunami Warning Centers (NOAA)", "pages": [("tsunami.gov", "https://www.tsunami.gov/")], "terms": "Weather Service information is in the public domain unless noted otherwise; it may not be presented as official material once changed.",
         "ties": ["counties"], "alerts": ["red", "orange", "yellow"], "held": ("SELECT count(*) FROM tsunami_messages", "messages held"), "newest": "SELECT max(sent) FROM tsunami_messages"}
POLL_SECONDS = 120
ALERT_KIND = "tsunami"
ALERT_MIN_LEVEL = "yellow"
FEEDS = {"PAAQ": "https://www.tsunami.gov/events/xml/PAAQAtom.xml", "PHEB": "https://www.tsunami.gov/events/xml/PHEBAtom.xml"}
CENTER = {"PAAQ": "ntwc", "PHEB": "ptwc"}
SOURCES = {"ntwc": "NWS National Tsunami Warning Center", "ptwc": "NWS Pacific Tsunami Warning Center"}
HOSTS = ("www.tsunami.gov", "tsunami.gov")     # a CAP link in a feed entry is fetched only from the centers' own site
MAX_BYTES = 5_000_000                          # a feed is 2 KB, a CAP document under 40 KB, the zone file 350 KB
MAX_AGE_HOURS = 24
ZONES_PAGE = "https://www.weather.gov/gis/ZoneCounty"
ZONES_DIR = "https://www.weather.gov/source/gis/Shapefiles/County/"
ZONES_DAYS = 30          # the zone file is fetched again when the stored one is this old
ZONES_RETRY_HOURS = 1    # after a failed fetch, while an older copy is in the table
ZONES_MIN_ROWS = 1000    # the real file has some 4,900 lines; a reply far shorter is not it
TERRITORIES = ("GU", "MP", "AS", "VI")         # land zones whose counties the counties table does not hold
FORMER = {"02063": "02261", "02066": "02261"}  # the zone file has the Chugach and Copper River census areas; a counties table that still holds Valdez-Cordova, which they were until 2019, gets that
LEVELS = ["none", "green", "yellow", "orange", "red"]
ATOM, GEO, CAP = "{http://www.w3.org/2005/Atom}", "{http://www.w3.org/2003/01/geo/wgs84_pos#}", "{urn:oasis:names:tc:emergency:cap:1.2}"
VTEC = re.compile(r"/[A-Z]\.([A-Z]{3})\.([A-Z]{4})\.([A-Z]{2})\.([A-Z])\.(\d{4})\.")     # the same reading as nws.py: action, office, phenomenon, significance, event number
ISO = "%Y-%m-%dT%H:%M:%SZ"
BY_ZONE, BY_COUNTY_CODE, BY_POLYGON = "a forecast zone the message names lies in this county", "the message names this county by code", "the county's centre lies inside the message's polygon"

db.register("""
CREATE TABLE IF NOT EXISTS tsunami_messages (message_id VARCHAR PRIMARY KEY, center VARCHAR, event_id VARCHAR, product VARCHAR, message_number INTEGER, source_id VARCHAR, event VARCHAR,
  raw_level VARCHAR, level VARCHAR, headline VARCHAR, body VARCHAR, areas VARCHAR, sent TIMESTAMP, onset TIMESTAMP, expires TIMESTAMP, lon DOUBLE, lat DOUBLE, url VARCHAR, cap_url VARCHAR,
  geometry VARCHAR, extra VARCHAR, is_current BOOLEAN, first_seen TIMESTAMP, fetched_at TIMESTAMP);
  -- one row per event and product, refreshed by each later message; center ntwc or ptwc; level none, yellow, orange or red, the highest of the message's parts;
  -- raw_level is the center's word; onset is the earthquake's origin time, sent the latest message, expires that message's CAP expiry, all UTC; lon, lat the epicentre;
  -- geometry and extra are JSON text (extra.segments: the message's parts); is_current: in force as of the last good pass
CREATE TABLE IF NOT EXISTS tsunami_message_counties (message_id VARCHAR, fips VARCHAR, level VARCHAR, event VARCHAR, zones VARCHAR, basis VARCHAR);
  -- level: the highest among the parts that name the county; event: that part's name; zones: the codes that tie it, comma separated; basis: how, in words
CREATE TABLE IF NOT EXISTS tsunami_zones (zone VARCHAR, fips VARCHAR, zone_name VARCHAR, county VARCHAR, state VARCHAR);   -- the Weather Service zone-to-county file: one row per forecast zone (CAZ101) and county it lies in
""")
COLS = ["message_id", "center", "event_id", "product", "message_number", "source_id", "event", "raw_level", "level", "headline", "body", "areas", "sent", "onset", "expires", "lon", "lat",
        "url", "cap_url", "geometry", "extra"]

def rank(level): return LEVELS.index(level) if level in LEVELS else 0
def _stamp(t): return t.strftime(ISO) if isinstance(t, (datetime.datetime, datetime.date)) else t
def _when(text): return datetime.datetime.strptime(text, ISO) if isinstance(text, str) else text
def _clean(s): return " ".join(str(s or "").split()) or None

def level_of(words, msg_type=None, status=None):
    """A part's event name, or the feed's category word, on the shared scale. A cancelling message and one that is not Actual are none whatever they are called."""
    w = str(words or "").lower()
    if "cancel" in w or str(msg_type or "").lower() == "cancel" or str(status or "actual").lower() != "actual": return "none"
    return "red" if "warning" in w else "orange" if "advisory" in w else "yellow" if "watch" in w else "none"

def on_host(url):
    """True for an https address on the centers' own site with no user name and no other port."""
    try: u = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError: return False
    return u.scheme.lower() == "https" and (u.netloc or "").lower() in HOSTS

# ---------- parsing (no network, no database) ----------
def _tree(raw):
    text_ = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw or "")
    if re.search(r"<!\s*(DOCTYPE|ENTITY)", text_, re.I): raise ValueError("the document declares a DTD or an entity; not read")
    return ET.fromstring(text_.encode("utf-8"))

def parse_atom(raw):
    """A center's feed -> its entries (one, as the centers publish it): title, time, epicentre, category, links, and the ids in the message's address."""
    root = _tree(raw)
    out = []
    for e in root.findall(ATOM + "entry"):
        links = {(l.get("title") or l.get("rel") or "").lower(): (l.get("href") or "").strip() for l in e.findall(ATOM + "link")}
        s = e.find(ATOM + "summary")
        summary = _clean(" ".join(s.itertext())) or "" if s is not None else ""
        cap = links.get("capxml document") or next(((l.get("href") or "").strip() for l in e.findall(ATOM + "link") if l.get("type") == "application/cap+xml"), None)
        m = re.search(r"/events/([A-Z]{4})/\d{4}/\d{2}/\d{2}/([A-Za-z0-9]+)/(\d+)/([A-Z0-9]+)/", cap or links.get("bulletin") or "")
        cat = re.search(r"Category:\s*([A-Za-z]+)", summary)
        mag = re.search(r"Preliminary Magnitude:\s*([\d.]+)\s*\(?([A-Za-z]*)", summary)
        note = re.search(r"Note:\s*(.*?)\s*Definition:", summary)
        def num(tag):
            try: return float(e.findtext(GEO + tag))
            except (TypeError, ValueError): return None
        out.append({"entry_id": e.findtext(ATOM + "id"), "feed_title": _clean(root.findtext(ATOM + "title")), "region": _clean(e.findtext(ATOM + "title")), "updated": _base.utc(e.findtext(ATOM + "updated")),
                    "lat": num("lat"), "lon": num("long"), "category": cat[1] if cat else None, "magnitude": float(mag[1]) if mag else None, "magnitude_type": mag[2] if mag and mag[2] else None,
                    "note": _clean(note[1]) if note else None, "cap_url": cap, "bulletin_url": links.get("bulletin"),
                    "office": m[1] if m else None, "event": m[2] if m else None, "number": int(m[3]) if m else None, "product": m[4] if m else None})
    return out

def ugc(value):
    """'PZZ530-531-CAZ043-354-340>342-300149-' -> ['PZZ530', 'PZZ531', 'CAZ043', 'CAZ354', 'CAZ340', 'CAZ341', 'CAZ342']. A number with no letters
    belongs to the letters before it, 340>342 is a run, and the six digits at the end are the product's expiry time, not a zone."""
    out, head = [], None
    for t in re.split(r"[-\s]+", str(value or "").upper()):
        m = re.match(r"^([A-Z]{2}[ZC])?(\d{3})(?:>(\d{3}))?$", t)
        if not m or not (m[1] or head): continue
        head = m[1] or head
        for n in range(int(m[2]), int(m[3] or m[2]) + 1):
            if head + f"{n:03d}" not in out: out.append(head + f"{n:03d}")
    return out

def parse_cap(raw):
    """A CAP 1.2 alert -> {"identifier", "sent", "status", "msg_type", "infos": [...]}; each info has its event, times, text, parameters, VTEC key and areas."""
    a = _tree(raw)
    infos = []
    for i in a.findall(CAP + "info"):
        params = {}
        for p in i.findall(CAP + "parameter"): params.setdefault(p.findtext(CAP + "valueName"), p.findtext(CAP + "value") or "")
        areas = []
        for ar in i.findall(CAP + "area"):
            polys = []
            for p in ar.findall(CAP + "polygon"):      # "lat,lon lat,lon ...", first point repeated at the end
                try: ring = [[float(xy.split(",")[1]), float(xy.split(",")[0])] for xy in (p.text or "").split()]
                except (ValueError, IndexError): continue
                if len(ring) >= 4: polys.append(ring)
            codes = [((g.findtext(CAP + "valueName") or "").upper(), (g.findtext(CAP + "value") or "").strip()) for g in ar.findall(CAP + "geocode")]
            areas.append({"desc": _clean(ar.findtext(CAP + "areaDesc")), "polygons": polys, "circle": _clean(ar.findtext(CAP + "circle")),
                          "ugc": [c for k, v in codes if k == "UGC" for c in ugc(v)], "same": [v[-5:] for k, v in codes if k in ("SAME", "FIPS6") and re.match(r"^\d{5,6}$", v)]})
        v = VTEC.match(params.get("VTEC") or "")
        infos.append({"language": i.findtext(CAP + "language"), "event": _clean(i.findtext(CAP + "event")), "severity": i.findtext(CAP + "severity"), "urgency": i.findtext(CAP + "urgency"),
                      "certainty": i.findtext(CAP + "certainty"), "onset": _base.utc(i.findtext(CAP + "onset")), "expires": _base.utc(i.findtext(CAP + "expires")),
                      "headline": _clean(i.findtext(CAP + "headline")), "description": _clean(i.findtext(CAP + "description")), "instruction": _clean(i.findtext(CAP + "instruction")),
                      "params": params, "areas": areas, "vtec": ".".join(v.groups()[1:]) if v else None, "vtec_action": v[1] if v else None})
    return {"identifier": a.findtext(CAP + "identifier"), "sent": _base.utc(a.findtext(CAP + "sent")), "status": a.findtext(CAP + "status"), "msg_type": a.findtext(CAP + "msgType"), "infos": infos}

def mid(entry):
    """'ntwc:t06p1k:WEAK51': the center, its event id and the product."""
    return f"{CENTER.get(entry.get('office'), 'ntwc')}:{entry.get('event')}:{entry.get('product')}"

def _is_land(code): return code[:2] in C.STATE_ABBR or code[:2] in TERRITORIES

def tie_counties(segments, zones, known=None, centres=None):
    """The counties the parts at yellow or higher name -> ([(fips, level, event, zone codes, basis)], unresolved, other zones).
    zones: {zone code: [(fips, county name, zone name)]} from the Weather Service file. known: the FIPS codes the counties
    table holds (None takes any). centres: [(fips, lon, lat)], used only for a part that has a polygon and no code.
    unresolved: one line for each land zone not in the file, each county not in the table and each such part that ties
    no county. other zones: the marine and foreign codes, which are not counties."""
    tied, unresolved, other = {}, [], []
    def add(fips, seg, code, basis):
        t = tied.get(fips)
        if t is None or rank(seg["level"]) > rank(t["level"]): tied[fips] = t = {"level": seg["level"], "event": seg["event"], "zones": [], "basis": basis}
        if t["level"] == seg["level"] and code and code not in t["zones"]: t["zones"].append(code)
    def note(line):
        if line not in unresolved: unresolved.append(line)
    for seg in segments:
        if rank(seg["level"]) < rank("yellow"): continue
        got = set()
        for code in seg["zones"]:
            if code[2] == "C":
                fips = C.STATE_ABBR.get(code[:2], "") + code[3:]
                if len(fips) == 5 and (known is None or fips in known): add(fips, seg, code, BY_COUNTY_CODE); got.add(fips)
                else: note(f"{code}: not a county in the county list")
            elif code in zones:
                for fips, county, _ in zones[code]:
                    if known is not None and fips not in known and FORMER.get(fips) in known: fips = FORMER[fips]
                    if known is None or fips in known: add(fips, seg, code, BY_ZONE); got.add(fips)
                    else: note(f"{code}: {county} ({fips}) is not in the county list")
            elif _is_land(code): note(f"{code}: not in the zone file")
            elif code not in other: other.append(code)
        for fips in seg.get("same") or []:
            if known is None or fips in known: add(fips, seg, None, BY_COUNTY_CODE); got.add(fips)
            else: note(f"county code {fips}: not in the county list")
        if not seg["zones"] and not seg.get("same") and seg.get("polygons") and centres:
            shape = {"type": "MultiPolygon", "coordinates": [[p] for p in seg["polygons"]]}
            for fips, x, y in centres:
                if geo.inside(shape, x, y): add(fips, seg, None, BY_POLYGON); got.add(fips)
        if not got and (not seg["zones"] or any(_is_land(c) for c in seg["zones"])): note(f"{seg['event']} for {str(seg['areas'] or 'no named area')[:80]}: tied to no county")
    return sorted((f, t["level"], t["event"], t["zones"], t["basis"]) for f, t in tied.items()), unresolved, other

def build(entry, cap=None, zones=None, known=None, centres=None):
    """One feed entry and its CAP document (None when it could not be read) -> a row for store(), with its "counties".
    Without the CAP document the row has the feed's category for a level and no county, and says so in extra."""
    cap = cap or {}
    infos = [i for i in cap.get("infos") or [] if not i["language"] or i["language"].lower().startswith("en")] or cap.get("infos") or []
    segments = []
    for i in infos:
        codes = [c for a in i["areas"] for c in a["ugc"]] or ugc(i["params"].get("NWSUGC"))     # a cancelling part gives its zones only in the parameter
        named = [a["desc"] for a in i["areas"] if a["desc"]]
        segments.append({"event": i["event"] or "Tsunami message", "level": level_of(i["event"], cap.get("msg_type"), cap.get("status")), "headline": i["headline"], "areas": "; ".join(dict.fromkeys(named)) or None,
                         "zones": list(dict.fromkeys(codes)), "same": list(dict.fromkeys(c for a in i["areas"] for c in a["same"])), "polygons": [p for a in i["areas"] for p in a["polygons"]],
                         "vtec": i["vtec"], "vtec_action": i["vtec_action"], "onset": i["onset"], "expires": i["expires"], "severity": i["severity"], "urgency": i["urgency"], "certainty": i["certainty"]})
    serious = [s for s in segments if rank(s["level"]) >= rank("yellow")]
    top = max(segments, key=lambda s: rank(s["level"])) if segments else None
    level = top["level"] if top else level_of(entry.get("category"))
    counties, unresolved, other = tie_counties(segments, zones or {}, known, centres)
    params = (infos[0]["params"] if infos else {})
    quake = _base.utc(params.get("EventOriginTime"))
    lon, lat = entry.get("lon"), entry.get("lat")
    if lon is None or lat is None:
        m = re.match(r"\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)", params.get("EventLatLon") or "")
        lat, lon = (float(m[1]), float(m[2])) if m else (None, None)
    try: magnitude = entry.get("magnitude") if entry.get("magnitude") is not None else float(params["EventPreliminaryMagnitude"])
    except (KeyError, ValueError): magnitude = None
    place = _clean(params.get("EventLocationName")) or entry.get("region")
    word = str(top["event"] if top else "").replace("Tsunami", "").strip() or entry.get("category")
    if "threat" in f"{entry.get('category')} {top['event'] if top else ''}".lower(): word = "Threat"
    if cap and str(cap.get("status") or "Actual").lower() != "actual": word = f"{cap.get('status')}: {word}"
    title = " ".join(w.capitalize() for w in (entry.get("feed_title") or "Tsunami message").split())
    polys = [p for s in (serious or segments) for p in s["polygons"]]
    sent = cap.get("sent") or entry.get("updated")
    body = [x for i in infos[:1] for x in (i["description"], i["instruction"]) if x and x != "N/A"] + ([entry["note"]] if entry.get("note") else [])
    for s in segments: s.pop("polygons"); s.pop("same") if not s["same"] else None
    if not cap: unresolved = unresolved + ["the CAP document was not read: no zones, so no county"]
    return {"message_id": mid(entry), "center": CENTER.get(entry.get("office"), "ntwc"), "event_id": entry.get("event"), "product": entry.get("product"), "message_number": entry.get("number"),
            "source_id": cap.get("identifier") or entry.get("entry_id"), "event": top["event"] if top else f"Tsunami {entry.get('category') or 'message'}", "raw_level": word, "level": level,
            "headline": f"{title}: magnitude {magnitude} earthquake, {place}" if magnitude is not None else f"{title}: {place}",
            "body": "\n\n".join(dict.fromkeys(body)) or None, "areas": "; ".join(dict.fromkeys(s["areas"] for s in serious if s["areas"])) or None,
            "sent": sent, "onset": quake or next((s["onset"] for s in segments if s["onset"]), None) or sent, "expires": max((s["expires"] for s in (serious or segments) if s["expires"]), default=None),
            "lon": lon, "lat": lat, "url": next((u for u in (entry.get("bulletin_url"), entry.get("cap_url")) if on_host(u)), None), "cap_url": entry.get("cap_url") if on_host(entry.get("cap_url")) else None,
            "geometry": {"type": "MultiPolygon", "coordinates": [[p] for p in polys]} if polys else None,
            "extra": {"category": entry.get("category"), "magnitude": magnitude, "magnitude_type": entry.get("magnitude_type") or params.get("EventPreliminaryMagnitudeType") or None, "depth": params.get("EventDepth") or None,
                      "earthquake_time": quake, "earthquake_place": place, "status": cap.get("status"), "msg_type": cap.get("msg_type"), "cap_read": bool(cap), "segments": segments,
                      "unresolved": unresolved, "other_zones": other},
            "counties": counties}

# ---------- the zone-to-county file ----------
_MONTHS = {m: i + 1 for i, m in enumerate("ja fe mr ap my jn jl au se oc no de".split())}

def pick_zone_file(page, today):
    """The file name to use from the Weather Service's page: of the names it lists (bp16ap26.dbx is 16 April 2026), the
    newest whose date has come; failing that the earliest listed. None when the page lists none."""
    dated = []
    for name, d, mon, y in dict.fromkeys(re.findall(r'href="[^"]*?(bp(\d{2})([a-z]{2})(\d{2})\.dbx)"', page)):     # links only: the page's text also names files that are no longer valid
        try: dated.append((datetime.date(2000 + int(y), _MONTHS[mon], int(d)), name))
        except (KeyError, ValueError): continue
    if not dated: return None
    come = [x for x in dated if x[0] <= today]
    return max(come)[1] if come else min(dated)[1]

def parse_zones(text_, bad=None):
    """The file's lines (STATE|ZONE|CWA|NAME|STATE_ZONE|COUNTY|FIPS|...) -> [(zone code, fips, zone name, county, state)], one per zone and county.
    A line that does not read is counted in bad (a list)."""
    out = {}
    for line in text_.splitlines():
        p = [x.strip() for x in line.split("|")]
        if not line.strip(): continue
        if len(p) < 7 or not re.match(r"^[A-Z]{2}$", p[0]) or not re.match(r"^\d{3}$", p[1]) or not re.match(r"^\d{5}$", p[6]):
            if bad is not None: bad.append(line[:60])
            continue
        out.setdefault((f"{p[0]}Z{p[1]}", p[6]), (f"{p[0]}Z{p[1]}", p[6], p[3], p[5], p[0]))
    return list(out.values())

def zone_map():
    out = {}
    for r in q("SELECT zone, fips, county, zone_name FROM tsunami_zones ORDER BY zone, fips"): out.setdefault(r["zone"], []).append((r["fips"], r["county"], r["zone_name"]))
    return out

def load_zones(force=False):
    """Fetch the zone-to-county file and replace tsunami_zones with it, when the stored copy is ZONES_DAYS old, or there is
    none, or force. Returns the file's name when a load was made, else None. Raises when the fetch or the file fails; the
    table is then as it was."""
    now = C.utcnow(); state = json.loads(db.get_meta(f"{NAME}:zones") or "{}")
    have = q("SELECT count(*) n FROM tsunami_zones")[0]["n"]
    if not force and have:
        if state.get("loaded") and (now - _when(state["loaded"])).total_seconds() < ZONES_DAYS * 86400: return None
        if state.get("tried") and (now - _when(state["tried"])).total_seconds() < ZONES_RETRY_HOURS * 3600: return None
    db.set_meta(f"{NAME}:zones", json.dumps(dict(state, tried=_stamp(now))))
    name = pick_zone_file(http.get_text(ZONES_PAGE, tries=2, timeout=40, min_interval=1, max_bytes=MAX_BYTES), now.date())
    if not name: raise RuntimeError("the Weather Service page lists no zone-to-county file")
    kept = C.CACHE / NAME / name
    if kept.exists(): raw = kept.read_bytes()
    else: raw = http.fetch(ZONES_DIR + name, tries=2, timeout=60, min_interval=1, max_bytes=MAX_BYTES)
    bad = []; rows = parse_zones(raw.decode("utf-8", "replace"), bad)
    if len(rows) < ZONES_MIN_ROWS: raise RuntimeError(f"{name} gave {len(rows)} zone and county pairs; too few to be the file, so the stored one is kept")
    if not kept.exists(): kept.parent.mkdir(parents=True, exist_ok=True); kept.write_bytes(raw)
    cols = [[r[i] for r in rows] for i in range(5)]
    db.tx([("DELETE FROM tsunami_zones", []),
           ("INSERT INTO tsunami_zones SELECT unnest(?::VARCHAR[]), unnest(?::VARCHAR[]), unnest(?::VARCHAR[]), unnest(?::VARCHAR[]), unnest(?::VARCHAR[])", cols)])
    db.set_meta(f"{NAME}:zones", json.dumps({"file": name, "pairs": len(rows), "zones": len({r[0] for r in rows}), "bad_lines": len(bad), "loaded": _stamp(now)}))
    return name

# ---------- storing ----------
def store(rows):
    """Add or refresh rows with their counties, as one transaction. Each row has the COLS keys plus "counties"
    [(fips, level, event, zone codes, basis)]. Returns the ids not seen before. is_current is left alone here;
    refresh_current() decides it."""
    rows = list({r["message_id"]: r for r in rows}.values())
    if not rows: return []
    ids = [r["message_id"] for r in rows]; now = C.utcnow()
    known = {r["message_id"] for r in q("SELECT message_id FROM tsunami_messages")}
    def val(r, c):
        if c in ("sent", "onset", "expires"): return _when(r.get(c))
        if c in ("geometry", "extra") and r.get(c) is not None: return json.dumps(r[c], ensure_ascii=False, sort_keys=True)
        return r.get(c)
    sets = ", ".join(f"{c} = excluded.{c}" for c in COLS if c != "message_id") + ", fetched_at = excluded.fetched_at"
    ops = [(f"INSERT INTO tsunami_messages ({', '.join(COLS)}, is_current, first_seen, fetched_at) VALUES ({','.join('?' * len(COLS))}, FALSE, ?, ?) ON CONFLICT (message_id) DO UPDATE SET {sets}",
            [[val(r, c) for c in COLS] + [now, now] for r in rows], True),
           ("DELETE FROM tsunami_message_counties WHERE message_id IN (SELECT unnest(?::VARCHAR[]))", [ids])]
    tied = [(r["message_id"], f, lv, ev, ", ".join(zs), basis) for r in rows for f, lv, ev, zs, basis in r.get("counties") or []]
    if tied: ops.append(("INSERT INTO tsunami_message_counties VALUES (?, ?, ?, ?, ?, ?)", tied, True))
    db.tx(ops)
    return [i for i in ids if i not in known]

def refresh_current(listed, unread=()):
    """Decide what is in force (the rule in the module docstring). listed: ids of the rows that are the feeds' latest
    messages. unread: the centers whose feed could not be read this pass. Nothing is known about what such a feed lists
    now, so its rows count as listed if they were in force before: a failed poll ends nothing by itself, and the age
    limit and a row's own expiry still apply. Returns the ids in force."""
    now = C.utcnow(); cur = []
    for r in q("SELECT message_id, center, level, sent, expires, is_current FROM tsunami_messages"):
        if rank(r["level"]) < rank("yellow"): continue
        fresh = r["sent"] is not None and (now - r["sent"]).total_seconds() <= MAX_AGE_HOURS * 3600
        on_feed = bool(r["is_current"]) if r["center"] in unread else r["message_id"] in listed
        if (on_feed and fresh) or (r["expires"] is not None and r["expires"] > now): cur.append(r["message_id"])
    db.w("UPDATE tsunami_messages SET is_current = message_id IN (SELECT unnest(?::VARCHAR[]))", [cur or [""]])
    return cur

# ---------- fetching ----------
def _centres(): return [(r["fips"], r["lon"], r["lat"]) for r in q("SELECT fips, lon, lat FROM counties WHERE lon IS NOT NULL AND lat IS NOT NULL")]

def poll():
    """One pass over both centers. Returns the ids of rows not seen before.
    A center that does not answer, or whose entry cannot be read, leaves its rows as the last good pass left them and
    is named in tsunami:poll_warning; when neither is read the pass raises. A CAP document that cannot be read leaves
    the row stored for that event as it was (a first message is stored from the feed entry alone, with no county) and
    is asked for again on the next pass."""
    warnings, failed, listed, new = [], [], set(), []
    try: load_zones()
    except Exception as ex:
        have = q("SELECT count(*) n FROM tsunami_zones")[0]["n"]
        warnings.append(f"zone-to-county file not fetched ({type(ex).__name__}: {str(ex)[:160]}); " + ("the stored copy is used" if have else "no zone can be tied to a county until it is"))
    zone_file = json.loads(db.get_meta(f"{NAME}:zones") or "{}").get("file") or ""
    held = []       # read once, and only when some entry has changed
    def ties():
        if not held: held.append((zone_map(), {r["fips"] for r in q("SELECT fips FROM counties")} or None, _centres()))
        return held[0]
    for office, url in FEEDS.items():
        center = CENTER[office]
        try:
            raw = http.fetch(url, headers={"Accept": "application/atom+xml, application/xml, */*"}, tries=2, timeout=40, min_interval=1, max_bytes=MAX_BYTES, hosts=HOSTS)
            entries = parse_atom(raw)
            if not entries or any(e["office"] != office or not e["event"] or not e["product"] for e in entries):   # the feed answered, but not with a message that can be told from another: not a reading of what is listed
                raise RuntimeError("the feed holds no entry with an event address of this center")
            marks = []
            for e in entries:
                listed.add(mid(e)); mark = f"{e['entry_id']}|{e['updated']}|{zone_file}"; marks.append(mark)
                have = q("SELECT 1 FROM tsunami_messages WHERE message_id = ?", [mid(e)])
                if have and mark in (db.get_meta(f"{NAME}:seen:{office}") or "").split("\n"): continue
                _base.capture(NAME, f"{office}-atom", raw, "xml")
                cap = None
                try:
                    if not on_host(e["cap_url"]): raise ValueError(f"the CAP link is not an https address on {HOSTS[0]}; not fetched: {str(e['cap_url'])[:80]}")
                    capraw = http.fetch(e["cap_url"], headers={"Accept": "application/cap+xml, application/xml, */*"}, tries=2, timeout=40, min_interval=1, max_bytes=MAX_BYTES, hosts=HOSTS)
                    _base.capture(NAME, f"{office}-cap", capraw, "xml"); cap = parse_cap(capraw)
                except Exception as ex: warnings.append(f"{office} CAP document not read ({type(ex).__name__}: {str(ex)[:160]}); " + ("the stored row is kept" if have else "stored from the feed entry alone, with no county"))
                if cap is None:
                    marks.pop()                                   # asked for again next pass
                    if have: continue
                new += store([build(e, cap, *ties())])
            db.set_meta(f"{NAME}:seen:{office}", "\n".join(marks))
        except Exception as ex: failed.append(center); warnings.append(f"{office} feed not read ({type(ex).__name__}: {str(ex)[:200]}); its rows are as the last good pass left them")
    if len(failed) == len(FEEDS):
        raise RuntimeError("; ".join(warnings))     # nothing was read: nothing is ended, and the server records the failure
    refresh_current(listed, failed)
    db.set_meta(f"{NAME}:poll_warning", "; ".join(warnings))
    un, other = [], 0
    for r in q("SELECT message_id, extra FROM tsunami_messages WHERE is_current OR message_id IN (SELECT unnest(?::VARCHAR[])) ORDER BY 1", [sorted(listed) or [""]]):
        x = json.loads(r["extra"] or "{}"); un += [f"{r['message_id']} {u}" for u in x.get("unresolved") or []]; other += len(x.get("other_zones") or [])
    db.set_meta(f"{NAME}:unresolved", json.dumps({"count": len(un), "examples": un[:5], "zones_that_are_not_counties": other}))
    return new

def seed():
    """Each feed holds one message, so a seed is one pass that fetches the zone file and reads both messages again."""
    try: load_zones(force=True); zone_fault = ""
    except Exception as ex: zone_fault = f"; zone-to-county file not fetched ({type(ex).__name__}: {str(ex)[:160]})"
    for office in FEEDS: db.set_meta(f"{NAME}:seen:{office}", "")
    poll()
    n = q("SELECT count(*) n, count(*) FILTER (WHERE is_current) cur FROM tsunami_messages")[0]
    latest = q("SELECT center, raw_level, headline, sent FROM tsunami_messages ORDER BY sent DESC LIMIT 2")
    z = json.loads(db.get_meta(f"{NAME}:zones") or "{}"); un = json.loads(db.get_meta(f"{NAME}:unresolved") or "{}"); warn = db.get_meta(f"{NAME}:poll_warning")
    return (f"{n['n']} tsunami messages held, {n['cur']} in force; latest: " + "; ".join(f"{r['center']} {r['raw_level']} ({_stamp(r['sent'])}) {r['headline']}" for r in latest)
            + f"; zone file {z.get('file') or 'not loaded'}: {z.get('zones', 0)} zones, {z.get('pairs', 0)} zone and county pairs"
            + f"; {un.get('count', 0)} unresolved" + (": " + "; ".join(un.get("examples") or []) if un.get("count") else "") + f", {un.get('zones_that_are_not_counties', 0)} marine or foreign zones"
            + zone_fault + (f"; warning: {warn}" if warn else ""))

# ---------- reading ----------
def messages(where="", params=None):
    """Rows with their counties (highest level first, then by code), times as text, geometry and extra parsed. Highest level first, then the newest message."""
    out = q(f"SELECT m.* FROM tsunami_messages m {where}", params or [])
    tied = {}
    for r in q("SELECT k.message_id, k.fips, c.name, c.state, k.level, k.event, k.zones, k.basis FROM tsunami_message_counties k LEFT JOIN counties c USING (fips) ORDER BY k.fips"):
        tied.setdefault(r.pop("message_id"), []).append(r)
    for r in out:
        for k in ("sent", "onset", "expires", "first_seen", "fetched_at"): r[k] = _stamp(r[k])
        for k in ("geometry", "extra"): r[k] = json.loads(r[k]) if r[k] else None
        r["source"] = SOURCES.get(r["center"], r["center"])
        r["counties"] = sorted(tied.get(r["message_id"], []), key=lambda c: -rank(c["level"]))
    out.sort(key=lambda r: (r["sent"] or "", r["message_id"]), reverse=True)
    return sorted(out, key=lambda r: -rank(r["level"]))

def in_force(fips=None, min_level="none"):
    """The messages in force as of the last good pass, each with its counties and their levels; narrowed to those tied to one county when fips is given."""
    out = [r for r in messages("WHERE m.is_current") if rank(r["level"]) >= rank(min_level)]
    return [r for r in out if any(c["fips"] == fips for c in r["counties"])] if fips else out

def counts():
    n = q("SELECT count(*) FILTER (WHERE is_current) cur, count(*) n FROM tsunami_messages")[0]
    return {"in_force": n["cur"], "messages": n["n"]}

# ---------- alerts ----------
def evaluate(watch):
    """Alert records for the messages in force that tie a county in watch at ALERT_MIN_LEVEL or higher. The level is the highest among those counties."""
    out = []
    for r in in_force():
        hit = [c for c in r["counties"] if c["fips"] in watch and rank(c["level"]) >= rank(ALERT_MIN_LEVEL)]
        if not hit: continue
        x = r["extra"] or {}
        level = max((c["level"] for c in hit), key=rank)
        event = next(c["event"] for c in hit if c["level"] == level)
        used = {z for c in hit for z in (c["zones"] or "").split(", ") if z}
        segs = [s for s in x.get("segments") or [] if rank(s["level"]) >= rank(ALERT_MIN_LEVEL) and (used & set(s["zones"]) or not used)]
        segs.sort(key=lambda s: -rank(s["level"]))
        vtec = list(dict.fromkeys(s["vtec"] for s in segs if s.get("vtec")))
        quake = (f"Magnitude {x['magnitude']} earthquake" if x.get("magnitude") is not None else "Earthquake") + (f", {x['earthquake_place']}" if x.get("earthquake_place") else "") + (f", at {x['earthquake_time']}" if x.get("earthquake_time") else "")
        head = next((s["headline"] for s in segs if s.get("headline") and s["level"] == level), None) or r["headline"]
        show = lambda c: f"{c['name'] or c['fips']}" + (f", {c['state']}" if c["state"] else "") + f" {c['event'].replace('Tsunami ', '')}" + (f" ({c['zones']})" if c["zones"] else "")
        detail = {"message_id": r["message_id"], "hazard": "tsunami", "center": r["center"], "center_name": r["source"], "event_id": r["event_id"], "product": r["product"], "message_number": r["message_number"],
                  "source_id": r["source_id"], "event": event, "raw_level": event.replace("Tsunami ", ""), "message_level": r["level"], "message_event": r["event"],
                  "onset": r["onset"], "updated": r["sent"], "url": r["url"], "cap_url": r["cap_url"], "areas": "; ".join(dict.fromkeys(s["areas"] for s in segs if s.get("areas"))) or r["areas"],
                  "origin_name": x.get("earthquake_place"), "earthquake_time": x.get("earthquake_time"), "magnitude": x.get("magnitude"), "magnitude_type": x.get("magnitude_type"), "depth": x.get("depth"),
                  "levels": {c["fips"]: c["level"] for c in hit}, "events": {c["fips"]: c["event"] for c in hit}, "zones": {c["fips"]: c["zones"] for c in hit}, "basis": {c["fips"]: c["basis"] for c in hit},
                  "counties_tied": len(r["counties"]),
                  "counties_note": "Counties are those a forecast zone named in the message lies in. The whole county is tied though only its shore is warned, and a zone can reach inland: "
                                   + "; ".join(show(c) for c in hit[:8]) + (f"; and {len(hit) - 8} more" if len(hit) > 8 else "") + ".",
                  "expires_note": "The centers set each message to expire a few hours after it is sent and replace it sooner; the warning stands until its center cancels it.",
                  "vtec": vtec, "nws_alert_ids": [f"nws:{v}:{str(r['sent'] or '')[:4]}" for v in vtec],
                  "also_note": "The Weather Service feed may carry the same warning by county under nws_alert_ids. The two are not merged."}
        out.append({"alert_id": f"{NAME}:{r['message_id']}", "kind": ALERT_KIND, "event": event, "severity": event.replace("Tsunami ", ""), "level": level,
                    "headline": f"{str(head).rstrip('. ')}. {quake}.", "effective": r["onset"] or r["sent"], "expires": r["expires"], "source": r["source"],
                    "counties": {c["fips"]: None for c in hit}, "detail": detail, "lon": r["lon"], "lat": r["lat"], "geometry": r["geometry"], "keep_onset": True})
    return out
