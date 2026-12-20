"""Offline check of the volcanoes feed: reading the USGS list and the Washington centre's ash advisories, the level
mapping, the county a point falls in (feeds/_base.county_at), which counties each notice is tied to and at what
distance, the alert records, a change of level arriving as the same alert, and a failed fetch leaving what was stored
as it was.
Run:  .venv/bin/python tools/test_volcanoes.py      (no network; uses a throwaway data folder with a made-up database)

The samples under tests/fixtures/volcanoes/ were saved on 2026-12-20 at 03:17 UTC, whole but for the forecaster's surname that ends each advisory's remarks:
  usgs_elevated.json   the three US volcanoes above NORMAL: Kilauea (ADVISORY / YELLOW), Great Sitkin (WATCH / ORANGE), Ahyi Seamount (ADVISORY / YELLOW)
  listing.html         the folder listing: 64 advisory files under eleven office codes, 8 of them the Washington centre's slots
  fvxx20.txt  Santa Maria, Guatemala, advisory 2026/789, ash estimated to FL130, forecast to +12 hours
  fvxx21.txt  Reventador, Ecuador, 2026/1357, no ash, the last advisory of its episode
  fvxx22.txt  Fuego, Guatemala, 2026/1466, ash observed to FL140, forecast to +18 hours
  fvxx23.txt  Sangay, Ecuador, 2026/931, ash observed to FL220, forecast to +12 hours
  fvxx24.txt  Popocatepetl, Mexico, 2026/473, ash observed to FL250, forecast to +18 hours
  fvxx25.txt  Purace, Colombia, 2026/828, no ash, the last advisory of its episode
  fvxx26.txt  Popocatepetl again, 2026/423 of 26 November, no ash: an old advisory left in its slot
  fvxx27.txt  a note to users from September, not an advisory
and one file cut from the county shapes the seed job writes (public Census boundaries, simplified):
  county_shapes.geojson   seven counties as they are in that file: Aleutians East, Aleutians West, Kenai Peninsula, Hawaii, Pierce,
                          and Henry County, Virginia, with the city of Martinsville, which is its own county and a hole in Henry's shape
No ash that day lay over the United States, and the one volcano at ORANGE was Great Sitkin. So the Mount Rainier, Mount
Spurr and Kasatochi levels, the changes of Kilauea's level and the Kilauea ash advisories further down are NOT real:
they are these samples with a position, a level or a polygon rewritten here, and each place says so.

The county centres are the ones the seed job stores. The dollar figures are made up. The distances in the checks were
worked out apart from the code, with the spherical law of cosines on those centres (the code uses the haversine form);
which shape holds a point, and how far a point is from a shape's nearest corner, were checked with geo.contains() and
geo.ring_km() on the whole shapes file, apart from county_at().
Requests are answered from the samples by replacing dibwatch.http.fetch; the clock is moved by replacing config.utcnow."""
import atexit, datetime, json, os, re, shutil, sys, tempfile
tmp = tempfile.mkdtemp(prefix="dib-volcanoes-"); atexit.register(shutil.rmtree, tmp, ignore_errors=True)
os.environ["DIB_DATA"] = tmp                      # before any dibwatch import: config reads it once
for k in ("DIB_DB", "DIB_USERS_DB", "DIB_ONGOING_DAYS", "DIB_LATE_DAYS"): os.environ.pop(k, None)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from dibwatch import alerts as A, config as C, db, http
from dibwatch.feeds import _base as B, discover, volcanoes as V

fails = []; n_checks = 0
def check(what, got, want=True):
    global n_checks
    n_checks += 1
    if got != want: fails.append(what); print(f"FAIL {what}: got {got!r}, want {want!r}")
def raw(name):
    with open(os.path.join(ROOT, "tests", "fixtures", "volcanoes", name), encoding="utf-8") as f: return f.read()
T = datetime.datetime
clock = [T(2026, 12, 20, 3, 20, 0)]
C.utcnow = lambda: clock[0]
def at(*a): clock[0] = T(*a)

# ---- a made-up database: eleven counties at their real centres; eight hold enough spending to be watched ----
db.connect()
db.w("CREATE TABLE counties (fips VARCHAR, name VARCHAR, state VARCHAR, lon DOUBLE, lat DOUBLE)")
db.w("""INSERT INTO counties VALUES ('15001','Hawaii','HI',-155.5209,19.6014), ('15009','Maui','HI',-156.3403,20.7933), ('15003','Honolulu','HI',-157.9739,21.4587),
        ('02016','Aleutians West','AK',-166.8439,53.6745), ('02013','Aleutians East','AK',-161.947,55.4538), ('53053','Pierce','WA',-122.0571,47.0005),
        ('53033','King','WA',-121.7938,47.4908), ('53041','Lewis','WA',-122.3929,46.5771), ('41051','Multnomah','OR',-122.4191,45.5469),
        ('02122','Kenai Peninsula','AK',-150.2901,60.178), ('02020','Anchorage','AK',-149.1071,61.1503)""")
db.w("CREATE TABLE county_spend (sector VARCHAR, fips VARCHAR, usa_name VARCHAR, amount DOUBLE, share DOUBLE, rank INTEGER)")
db.w("INSERT INTO county_spend VALUES ('aero','53033','KING',1.9e10,0.2,1), ('aero','15003','HONOLULU',5.0e8,0.01,2), ('aero','02020','ANCHORAGE',5.3e7,0.001,3)")
db.w("""INSERT INTO all_spend VALUES ('all','53033','KING',1.9e10,0.05,1), ('all','53053','PIERCE',1.9e9,0.01,2), ('all','15009','MAUI',1.2e9,0.01,3), ('all','15003','HONOLULU',5.0e8,0.01,4),
        ('all','02016','ALEUTIANS WEST',1.3e8,0.001,5), ('all','15001','HAWAII',5.8e7,0.001,6), ('all','02013','ALEUTIANS EAST',1.0e7,0.0001,7), ('all','02122','KENAI PENINSULA',7.5e7,0.001,8), ('all','02020','ANCHORAGE',5.3e7,0.001,9)""")
watch = {**A.monitored("all"), **A.monitored()}
check("watched: eight counties; Aleutians East is under the floor, Lewis and Multnomah hold nothing", sorted(watch), ["02016", "02020", "02122", "15001", "15003", "15009", "53033", "53053"])
CENTRES = V._centres()
check("the feed is found by name, with what the server needs", [(m.NAME, m.LABEL, m.ORDER, m.POLL_SECONDS, m.ALERT_KIND, m.ALERT_MIN_LEVEL) for m in discover() if m.NAME == "volcanoes"],
      [("volcanoes", "Volcano notices", 220, 900, "volcano", "orange")])

# ---- USGS: parsing ----
USGS = json.loads(raw("usgs_elevated.json"))
u = {r["volcano"]: r for r in V.parse_usgs(USGS)}
check("three volcanoes", sorted(u), ["Ahyi Seamount", "Great Sitkin", "Kilauea"])
k = u["Kilauea"]
check("Kilauea", (k["notice_id"], k["origin"], k["kind"], k["vnum"], k["alert_level"], k["colour_code"], k["raw_level"], k["level"], k["onset"], k["sent"], k["expires"], k["lon"], k["lat"], k["source_id"]),
      ("usgs:332010", "usgs", "volcano", "332010", "ADVISORY", "YELLOW", "ADVISORY / YELLOW", "yellow", "2026-12-14T15:04:06Z", "2026-12-19T19:22:09Z", None, -155.287, 19.421, "DOI-USGS-HVO-2026-12-19T19:07:37+00:00"))
check("Kilauea: the source's words, and where to read the notice", (k["headline"].startswith("HVO Kilauea YELLOW/ADVISORY - The ongoing summit eruption"), k["body"], k["url"]),
      (True, "Alert level ADVISORY, aviation colour code YELLOW, since 2026-12-14T15:04:06Z. Before that: WATCH / ORANGE.", "https://volcanoes.usgs.gov/hans2/view/notice/DOI-USGS-HVO-2026-12-19T19:07:37+00:00"))
g = u["Great Sitkin"]
check("Great Sitkin: at this level since 2021", (g["notice_id"], g["raw_level"], g["level"], g["onset"], g["sent"], g["lon"], g["lat"], g["extra"]["threat"], g["headline"]),
      ("usgs:311120", "WATCH / ORANGE", "orange", "2021-07-23T22:25:55Z", "2026-12-18T20:19:40Z", -176.1109, 52.0765, "High Threat",
       "AVO Great Sitkin ORANGE/WATCH - Slow eruption of lava within the summit crater continues; very low-level seismicity persists."))
a = u["Ahyi Seamount"]
check("Ahyi Seamount, Northern Mariana Islands", (a["notice_id"], a["level"], a["onset"], a["lon"], a["lat"], a["extra"]["observatory"]), ("usgs:284141", "yellow", "2026-07-16T00:13:50Z", 145.03, 20.437, "nmi"))
check("the level is the higher of the two codes", [V.parse_usgs([dict(USGS[0], alertLevel=x, colorCode=y)])[0]["level"] for x, y in
      (("WARNING", "RED"), ("WATCH", "ORANGE"), ("ADVISORY", "YELLOW"), ("NORMAL", "GREEN"), ("UNASSIGNED", "UNASSIGNED"), ("WARNING", "ORANGE"), ("WATCH", "RED"), ("ADVISORY", "ORANGE"), ("UNASSIGNED", "YELLOW"))],
      ["red", "orange", "yellow", "green", "none", "red", "red", "orange", "yellow"])
left = []
check("an item with no number or no position is left out and named", (V.parse_usgs([dict(USGS[0], vnum=None), dict(USGS[1], lat=None), {"vName": "Nowhere"}, "junk", USGS[2]], left) == [a], left),
      (True, ["USGS item with no volcano number or position: Kilauea", "USGS item with no volcano number or position: Great Sitkin", "USGS item with no volcano number or position: Nowhere",
              "USGS item with no volcano number or position: ?"]))

# ---- the county a point falls in ----
SHAPES = os.path.join(str(C.GEO), "counties.geojson")
def shapes(text_, stamp):
    os.makedirs(str(C.GEO), exist_ok=True)
    with open(SHAPES, "w", encoding="utf-8") as f: f.write(text_)
    os.utime(SHAPES, (stamp, stamp))      # the file is read again when its modified time changes
check("no shapes file: no county, and no error", (B.county_at(-176.1109, 52.0765), B.county_shapes(), V.home_county(-176.1109, 52.0765)), (None, [], (None, None)))
check("without shapes a volcano is tied by centres only", V.volcano_counties(-176.1109, 52.0765, "orange", V._centres()), [])
shapes(raw("county_shapes.geojson"), 1000)
check("seven counties in 81 pieces, one of them with a hole", (len({x[0] for x in B.county_shapes()}), len(B.county_shapes()), [x[0] for x in B.county_shapes() if x[3]]), (7, 81, ["51089"]))
check("inside a shape: Great Sitkin, Mount Spurr, Kilauea, Mount Rainier, Pavlof", [B.county_at(x, y) for x, y in ((-176.1109, 52.0765), (-152.2539, 61.2989), (-155.287, 19.421), (-121.7603, 46.8523), (-161.8937, 55.4173))],
      ["02016", "02122", "15001", "53053", "02013"])
# Aleutians West lies on both sides of the 180th meridian: Kiska is at 177.602 E, Great Sitkin at 176.1109 W
check("the 180th meridian: Kiska at 177.602 E, the same place written as 182.398 W, and Great Sitkin written as 183.8891 E", [B.county_at(x, 52.103) for x in (177.602, -182.398)] + [B.county_at(183.8891, 52.0765)], ["02016"] * 3)
# Kasatochi (52.177 N, 175.508 W) is an island the simplified shapes leave out, 2.0 km from the nearest corner of Aleutians West; Koniuji (52.22 N, 175.13 W) is 17.9 km from it
check("an island left out of the shapes: in no shape, and found by the nearest shape within 25 km", (B.county_at(-175.508, 52.177, near_km=0), B.county_at(-175.508, 52.177), B.county_at(-175.13, 52.22), B.county_at(-175.13, 52.22, near_km=10)),
      (None, "02016", "02016", None))
# Bogoslof (53.9272 N, 168.0344 W) is 40.2 km from the nearest corner; Ahyi Seamount is 4,300 km from any
check("at sea: Bogoslof is past 25 km, and within 50; Ahyi Seamount and a point in the middle of the Pacific are in no county", (B.county_at(-168.0344, 53.9272), B.county_at(-168.0344, 53.9272, near_km=50), B.county_at(145.03, 20.437), B.county_at(-140.0, 30.0)),
      (None, "02016", None, None))
# Martinsville, Virginia (36.6915 N, 79.8725 W) is a city that is its own county, inside Henry County; Collinsville (36.7151 N, 79.9153 W) is in Henry County
check("a hole is not part of a shape: a point in Martinsville is not in Henry County, though Henry's outer line goes round it and comes first in the file", (B.county_at(-79.8725, 36.6915), B.county_at(-79.9153, 36.7151)), ("51690", "51089"))
check("nothing for no position", (B.county_at(None, 52.0), B.county_at(-176.0, None)), (None, None))
one = json.loads(raw("county_shapes.geojson")); one["features"] = [f for f in one["features"] if f["properties"]["fips"] == "15001"]
shapes(json.dumps(one), 2000)
check("the file is read again when it changes", (B.county_at(-176.1109, 52.0765), B.county_at(-155.287, 19.421), len(B.county_shapes())), (None, "15001", 1))
shapes("not json", 3000)
check("a shapes file that cannot be read gives no county, and no error", (B.county_at(-155.287, 19.421), B.county_shapes()), (None, []))
shapes(raw("county_shapes.geojson"), 4000)
check("and back", B.county_at(-155.287, 19.421), "15001")

# ---- counties for a volcano level: the county it stands in, from the shapes, then the centres within the level's reach ----
HOME, CENTRE = "the volcano stands in this county; km is to the county's centre", "county centre within {} km of the volcano"
def tied(lon, lat, level): return V.volcano_counties(lon, lat, level, CENTRES, V.home_county(lon, lat))
check("the reach by level", [V.reach_km(x) for x in ("none", "green", "yellow", "orange", "red")], [50, 50, 50, 100, 200])
check("the county a volcano stands in, and how it was found", [V.home_county(x, y) for x, y in ((-176.1109, 52.0765), (-175.508, 52.177), (145.03, 20.437))],
      [("02016", HOME), ("02016", "the volcano is within 25 km of this county's shape; km is to the county's centre"), (None, None)])
check("Great Sitkin at orange: Aleutians West, the county it stands in; that county's centre is 646.3 km away and no other centre is within 100 km", tied(-176.1109, 52.0765, "orange"), [("02016", 646.3, HOME)])
check("Kilauea at yellow: Hawaii County, the county it stands in, centre 31.7 km away", tied(-155.287, 19.421, "yellow"), [("15001", 31.7, HOME)])
check("Kilauea at red adds Maui by its centre, 188.1 km; Honolulu's is 360 km away", tied(-155.287, 19.421, "red"), [("15001", 31.7, HOME), ("15009", 188.1, CENTRE.format(200))])
check("Ahyi Seamount: in no shape and no centre within 50 km, so no county", tied(145.03, 20.437, "yellow"), [])
# NOT real: Mount Spurr (61.2989 N, 152.2539 W) was not on the list on the day. It stands in the Kenai Peninsula Borough, whose centre is 164.1 km away; Anchorage's is 169.2 km
check("Mount Spurr at orange: Kenai Peninsula as the county it stands in, though its centre is outside 100 km; Anchorage is not tied", tied(-152.2539, 61.2989, "orange"), [("02122", 164.1, HOME)])
check("Mount Spurr at red: Anchorage is added by its centre", tied(-152.2539, 61.2989, "red"), [("02122", 164.1, HOME), ("02020", 169.2, CENTRE.format(200))])
# NOT real: Kasatochi was not on the list on the day; the centre of Aleutians West is 603.7 km from it
check("Kasatochi at orange: tied to Aleutians West by the nearest shape, and the tie says so", tied(-175.508, 52.177, "orange"), [("02016", 603.7, "the volcano is within 25 km of this county's shape; km is to the county's centre")])
# NOT real: Mount Rainier (46.8523 N, 121.7603 W) was at NORMAL on the day
check("Mount Rainier by level: Pierce, where it stands, at any level; Lewis and King by centre at orange; Multnomah at red", [[(f, km) for f, km, _ in tied(-121.7603, 46.8523, x)] for x in ("yellow", "orange", "red")],
      [[("53053", 27.9)], [("53053", 27.9), ("53041", 57.1), ("53033", 71.0)], [("53053", 27.9), ("53041", 57.1), ("53033", 71.0), ("41051", 153.8)]])
check("and each tie says which test it passed", [b for _, _, b in tied(-121.7603, 46.8523, "orange")], [HOME, CENTRE.format(100), CENTRE.format(100)])

# ---- ash advisories: parsing ----
s = V.parse_vaa(raw("fvxx20.txt"))
check("Santa Maria", (s["notice_id"], s["origin"], s["kind"], s["volcano"], s["vnum"], s["source_id"], s["raw_level"], s["level"], s["areas"], s["alert_level"], s["colour_code"]),
      ("vaac:342030", "vaac", "ash", "Santa Maria", "342030", "2026/789 20261220/0130Z", "LGT VA EM LKLY; top FL130", "yellow", "Guatemala", None, None))
# PSN N1445 W09133 = 14 deg 45 min north, 91 deg 33 min west
check("Santa Maria position and times", (s["lat"], s["lon"], s["sent"], s["onset"], s["expires"], s["extra"]["next_advisory"]),
      (14.75, -91.55, "2026-12-20T01:30:00Z", "2026-12-20T01:00:00Z", "2026-12-20T19:00:00Z", "2026-12-20T07:30:00Z"))
check("Santa Maria headline", s["headline"], "Volcanic ash advisory 2026/789, Santa Maria (Guatemala): ash estimated up to FL130 (about 13,000 ft), moving NW 10KT; ash forecast to +12 hours")
ft = s["geometry"]["features"]
check("Santa Maria polygons: estimated now, forecast at +6 and +12, none at +18", [(x["properties"]["phase"], x["properties"]["hours"], x["properties"]["valid"], x["properties"]["base"], x["properties"]["top"], len(x["geometry"]["coordinates"][0])) for x in ft],
      [("estimated", 0, "2026-12-20T01:00:00Z", "SFC", "FL130", 5), ("forecast", 6, "2026-12-20T07:00:00Z", "SFC", "FL130", 5), ("forecast", 12, "2026-12-20T13:00:00Z", "SFC", "FL130", 5)])
# N1455 W09146 - N1446 W09132 - N1444 W09132 - N1449 W09149 - N1455 W09146
check("first polygon, longitude then latitude, closed", ft[0]["geometry"]["coordinates"][0], [[-91.7667, 14.9167], [-91.5333, 14.7667], [-91.5333, 14.7333], [-91.8167, 14.8167], [-91.7667, 14.9167]])
check("the whole text is kept", (s["body"].startswith("FVXX20 KNES 200130"), "RMK: VOLCANIC ACTIVITY OBS IN STLT IMG" in s["body"], s["extra"]["remarks"][:33]), (True, True, "VOLCANIC ACTIVITY OBS IN STLT IMG"))
fu = V.parse_vaa(raw("fvxx22.txt"))
check("Fuego: observed; ash still forecast at +18 hours, so no end time", (fu["notice_id"], fu["level"], fu["raw_level"], fu["sent"], fu["onset"], fu["expires"], fu["lat"], fu["lon"], fu["extra"]["moving"], [x["properties"]["hours"] for x in fu["geometry"]["features"]]),
      ("vaac:342090", "yellow", "ONGOING VA EMS; top FL140", "2026-12-20T02:09:00Z", "2026-12-20T01:40:00Z", None, 14.4667, -90.8667, "NW 10KT", [0, 6, 12, 18]))
sg = V.parse_vaa(raw("fvxx23.txt"))
check("Sangay: issued after midnight for an observation the evening before", (sg["notice_id"], sg["level"], sg["raw_level"], sg["sent"], sg["onset"], sg["expires"], sg["lat"], sg["lon"], sg["extra"]["moving"]),
      ("vaac:352090", "yellow", "VA EM DETECTED; top FL220", "2026-12-20T00:15:00Z", "2026-12-19T23:40:00Z", "2026-12-20T17:30:00Z", -2.0, -78.3333, "W 25KT"))
p = V.parse_vaa(raw("fvxx24.txt"))
check("Popocatepetl", (p["notice_id"], p["level"], p["extra"]["top_fl"], p["sent"], p["onset"], p["expires"], [x["properties"]["hours"] for x in p["geometry"]["features"]]),
      ("vaac:341090", "yellow", 250, "2026-12-19T21:35:00Z", "2026-12-19T21:21:00Z", None, [0, 6, 12, 18]))
rv = V.parse_vaa(raw("fvxx21.txt"))
check("Reventador: south of the equator by 4 minutes; no ash, so no level, no polygons and no end time", (rv["notice_id"], rv["lat"], rv["lon"], rv["level"], rv["raw_level"], rv["geometry"], rv["expires"], rv["onset"], rv["headline"]),
      ("vaac:352010", -0.0667, -77.65, "none", "NO FURTHER VA EMISSIONS", None, None, "2026-12-20T00:30:00Z", "Volcanic ash advisory 2026/1357, Reventador (Ecuador): no ash identified"))
pu = V.parse_vaa(raw("fvxx25.txt"))
check("Purace: no ash", (pu["notice_id"], pu["volcano"], pu["level"], pu["raw_level"], pu["sent"], pu["lat"], pu["lon"]), ("vaac:351060", "Purace", "none", "VA EMS ENDED", "2026-12-20T02:23:00Z", 2.3167, -76.4))
old = V.parse_vaa(raw("fvxx26.txt"))
check("the November advisory: no ash", (old["notice_id"], old["level"], old["raw_level"], old["sent"]), ("vaac:341090", "none", "VA NOT DTCTD", "2026-11-26T17:33:00Z"))
check("a note to users is not an advisory, and is told from one that cannot be read", (V.parse_vaa(raw("fvxx27.txt")), V.is_note(raw("fvxx27.txt")), V.parse_vaa("VA ADVISORY\nDTG: garbled\n"), V.is_note("VA ADVISORY\nDTG: garbled\n"), V.is_note(raw("fvxx20.txt"))),
      (None, True, None, False, False))
check("one row per volcano, the newest advisory", sorted((r["notice_id"], r["extra"]["advisory"]) for r in V.newest_per_volcano([s, rv, fu, sg, p, pu, old, None])),
      [("vaac:341090", "2026/473"), ("vaac:342030", "2026/789"), ("vaac:342090", "2026/1466"), ("vaac:351060", "2026/828"), ("vaac:352010", "2026/1357"), ("vaac:352090", "2026/931")])
check("in force: under 24 hours old with ash", ([V.vaa_in_force(r) for r in (s, fu, sg, p, rv, pu, old)], V.vaa_in_force(p, T(2026, 12, 20, 21, 35)), V.vaa_in_force(p, T(2026, 12, 20, 21, 36))),
      ([True, True, True, True, False, False, False], True, False))
check("the height thresholds", (V.ASH_ORANGE_FL, V.ASH_RED_FL, [V.parse_vaa(raw("fvxx24.txt").replace("FL250", x))["level"] for x in ("FL290", "FL300", "FL440", "FL450")]), (300, 450, ["yellow", "orange", "orange", "red"]))
check("a month's end: an observation on the 31st in an advisory issued on the 1st", V._near("31", "2350", T(2027, 1, 1, 0, 20)), T(2026, 12, 31, 23, 50))
two = V._layers("SFC/FL200 N1908 W09833 - N1903 W09829 - N1859 W09837 - N1908 W09833 MOV NE 35KT FL200/FL350 N1925 W09814 - N1918 W09808 - N1859 W09837 - N1925 W09814 MOV E 20KT")
check("two layers in one cloud", [(x["base"], x["top"], len(x["ring"])) for x in two], [("SFC", "FL200", 4), ("FL200", "FL350", 4)])
check("no real advisory lies over a county here", [V.ash_counties(r["geometry"], r["lon"], r["lat"], CENTRES) for r in (s, fu, sg, p, rv)], [[], [], [], [], []])
# NOT real: a box across the 180th meridian, 179 E to 177 W and 51 N to 53 N, and three made-up centres
date_line = V._layers("SFC/FL200 N5100 E17900 - N5300 E17900 - N5300 W17700 - N5100 W17700")
check("a ring across the 180th meridian is kept in one piece, its western corners written past 180", date_line[0]["ring"], [[179.0, 51.0], [179.0, 53.0], [183.0, 53.0], [183.0, 51.0], [179.0, 51.0]])
box = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"phase": "observed", "hours": 0, "valid": "2026-12-20T03:00:00Z"}, "geometry": {"type": "Polygon", "coordinates": [date_line[0]["ring"]]}}]}
check("and holds a centre on either side of the meridian, not one half a world away at the same latitude",
      [f for f, _, _ in V.ash_counties(box, 179.6, 51.9, [("west of it", -178.0, 52.0), ("east of it", 179.5, 52.0), ("far away", -100.0, 52.0)])], ["east of it", "west of it"])

# ---- the folder listing: what is worth a request ----
files = V.listed(raw("listing.html"))
check("the Washington centre's eight slots, each with the time and size the listing shows", {n: m for n, (m, _) in files.items()},
      {"fvxx20.knes..txt": "20-Dec-2026 01:33 894", "fvxx21.knes..txt": "20-Dec-2026 01:03 604", "fvxx22.knes..txt": "20-Dec-2026 02:17 933", "fvxx23.knes..txt": "20-Dec-2026 00:18 866",
       "fvxx24.knes..txt": "19-Dec-2026 21:38 935", "fvxx25.knes..txt": "20-Dec-2026 02:25 589", "fvxx26.knes..txt": "26-Nov-2026 17:35 603", "fvxx27.knes..txt": "10-Sep-2026 23:26 171"})
check("the listed time as a value", files["fvxx24.knes..txt"][1], T(2026, 12, 19, 21, 38))
check("first pass: the six slots changed in the last two days; the November and September files are not asked for", [n[:6] for n in V.to_read(files, {}, clock[0])], ["fvxx20", "fvxx21", "fvxx22", "fvxx23", "fvxx24", "fvxx25"])
check("a slot already read is asked for again only when its time or size changes",
      [n[:6] for n in V.to_read(files, dict({n: m for n, (m, _) in files.items()}, **{"fvxx22.knes..txt": "20-Dec-2026 02:17 900"}), clock[0])], ["fvxx22"])
check("a row that cannot be read is always asked for", V.to_read(V.listed('<a href="fvxx31.knes..txt">fvxx31.knes..txt</a> no date here'), {"fvxx31.knes..txt": None}, clock[0]), ["fvxx31.knes..txt"])

# ---- a pass, with requests answered from the samples ----
web = {V.USGS_URL: raw("usgs_elevated.json"), V.VAAC_DIR: raw("listing.html")}
for n in range(20, 28): web[f"{V.VAAC_DIR}fvxx{n}.knes..txt"] = raw(f"fvxx{n}.txt")
asked = []
def fake_fetch(url, body=None, **kw):
    asked.append(url)
    if isinstance(web.get(url), Exception): raise web[url]
    if url not in web: raise RuntimeError(f"{url} -> HTTP 404: not in the samples")
    return web[url].encode("utf-8")
http.fetch = fake_fetch
def snap(): return (db.q("SELECT * FROM volcano_notices ORDER BY 1"), db.q("SELECT * FROM volcano_notice_counties ORDER BY 1, 2"))
def stored(notice_id): return (db.q("SELECT level, raw_level, is_current, onset, sent, source_id FROM volcano_notices WHERE notice_id = ?", [notice_id]) or [None])[0]
def alert_row(alert_id): return (db.q("SELECT status, level, severity, effective, expires, last_change FROM alerts WHERE alert_id = ?", [alert_id]) or [None])[0]
def hist(alert_id): return [(r["change"], r["level"], r["from_level"]) for r in db.q("SELECT * FROM alert_history WHERE alert_id = ? ORDER BY recorded_at", [alert_id])]

summary = V.seed()
check("the first pass: one request for the USGS list, one for the listing, six for the slots", (len(asked), asked[0], asked[1], [x[-16:-10] for x in asked[2:]]), (8, V.USGS_URL, V.VAAC_DIR, ["fvxx20", "fvxx21", "fvxx22", "fvxx23", "fvxx24", "fvxx25"]))
check("the summary line", summary, "3 US volcanoes at an elevated level: Great Sitkin orange (1 counties), Kilauea yellow (1 counties), Ahyi Seamount yellow (0 counties); "
      "4 ash advisories in force: Fuego yellow (0 counties), Santa Maria yellow (0 counties), Sangay yellow (0 counties), Popocatepetl yellow (0 counties) "
      "(8 slot files listed, 6 read, 6 advisories, 0 notes to users); 1 unresolved: Ahyi Seamount: in no county's shape and no county centre within 50 km")
check("nine rows: three volcanoes and six ash advisories, two of them with no ash and so not current", db.q("SELECT origin, count(*) n, count(*) FILTER (WHERE is_current) cur FROM volcano_notices GROUP BY 1 ORDER BY 1"),
      [{"origin": "usgs", "n": 3, "cur": 3}, {"origin": "vaac", "n": 6, "cur": 4}])
check("counts beside the feed's status", V.counts(), {"elevated": 3, "ash": 4})
check("what did not resolve is kept", (json.loads(db.get_meta("volcanoes:unresolved")), db.get_meta("volcanoes:poll_warning")), ({"count": 1, "examples": ["Ahyi Seamount: in no county's shape and no county centre within 50 km"]}, ""))
check("the counties tied, with their distances", [(r["notice_id"], r["fips"], r["km"], r["basis"]) for r in db.q("SELECT * FROM volcano_notice_counties ORDER BY 1, 2")],
      [("usgs:311120", "02016", 646.3, HOME), ("usgs:332010", "15001", 31.7, HOME)])
now = V.in_force()
check("in force: highest level first, then the newest notice", [(r["notice_id"], r["level"]) for r in now],
      [("usgs:311120", "orange"), ("vaac:342090", "yellow"), ("vaac:342030", "yellow"), ("vaac:352090", "yellow"), ("vaac:341090", "yellow"), ("usgs:332010", "yellow"), ("usgs:284141", "yellow")])
gs = now[0]
check("a row as a panel reads it", (gs["volcano"], gs["vnum"], gs["lon"], gs["lat"], gs["alert_level"], gs["colour_code"], gs["onset"], gs["sent"], gs["expires"], gs["source"], gs["is_current"], gs["first_seen"], gs["counties"]),
      ("Great Sitkin", "311120", -176.1109, 52.0765, "WATCH", "ORANGE", "2021-07-23T22:25:55Z", "2026-12-18T20:19:40Z", None, "USGS Volcano Hazards Program", True, "2026-12-20T03:20:00Z",
       [{"fips": "02016", "name": "Aleutians West", "state": "AK", "km": 646.3, "basis": HOME}]))
check("by county", ([r["notice_id"] for r in V.in_force(fips="15001")], V.in_force(fips="53033"), [r["notice_id"] for r in V.in_force(min_level="orange")]), (["usgs:332010"], [], ["usgs:311120"]))
check("an advisory keeps its polygons and the address of its file", (lambda r: (len(r["geometry"]["features"]), r["geometry"]["features"][3]["properties"], r["url"]))(next(r for r in now if r["notice_id"] == "vaac:341090")),
      (4, {"phase": "forecast", "hours": 18, "valid": "2026-12-20T15:30:00Z", "base": "SFC", "top": "FL250"}, V.VAAC_DIR + "fvxx24.knes..txt"))

# ---- alerts: Great Sitkin at ORANGE with a watched county raises one; Kilauea at YELLOW beside a watched county raises none ----
recs = V.evaluate(watch)
check("one alert record", [r["alert_id"] for r in recs], ["volcanoes:usgs:311120"])
r = recs[0]
check("the record's keys", sorted(r), ["alert_id", "counties", "detail", "effective", "event", "expires", "geometry", "headline", "keep_onset", "kind", "lat", "level", "lon", "severity", "source"])
check("the record", (r["kind"], r["event"], r["level"], r["severity"], r["headline"], r["effective"], r["expires"], r["source"], r["counties"], r["lon"], r["lat"], r["geometry"], r["keep_onset"]),
      ("volcano", "Great Sitkin volcano", "orange", "WATCH / ORANGE", "AVO Great Sitkin ORANGE/WATCH - Slow eruption of lava within the summit crater continues; very low-level seismicity persists.",
       "2021-07-23T22:25:55Z", None, "USGS Volcano Hazards Program", {"02016": None}, -176.1109, 52.0765, None, False))
d = r["detail"]
check("its detail: the volcano's name for the list of sites, its own county, the distance, the reach, the notice", (d["origin_name"], d["hazard"], d["home_county"], d["km"], d["basis"], d["reach_km"], d["counties_tied"], d["updated"], d["url"], d["also"], d["areas"]),
      ("Great Sitkin", "volcano", "02016", {"02016": 646.3}, {"02016": HOME}, 100, 1, "2026-12-18T20:19:40Z",
       "https://volcanoes.usgs.gov/hans2/view/notice/DOI-USGS-AVO-2026-12-18T19:46:58+00:00", [], None))
check("and a ready sentence saying how the county is tied", d["counties_note"],
      "The county the volcano stands in is read from the county shapes; the others are tied by their centres, which is approximate. "
      "Distances are from the volcano to each county's centre: Aleutians West, AK 646 km (the volcano stands in this county).")
check("no record when the county is not watched", V.evaluate({"15001": 5.8e7}), [])
res = A.evaluate_feed(V)
check("stored by the alert code", res, {"new": ["volcanoes:usgs:311120"], "open": ["volcanoes:usgs:311120"], "ended": []})
cur = {x["alert_id"]: x for x in A.current("all")}
al = cur["volcanoes:usgs:311120"]
check("the alert as the dashboard reads it: one county, running since 2021, so found already running", (al["kind"], al["level"], al["severity"], [c["fips"] for c in al["counties"]], al["dollars_at_risk"], al["began"], al["found_running"], al["detail"]["origin_name"]),
      ("volcano", "orange", "WATCH / ORANGE", ["02016"], 1.3e8, "2021-07-23T22:25:55Z", True, "Great Sitkin"))
check("the five-sector view does not hold it: Aleutians West counts only in the all-contracts view", "volcanoes:usgs:311120" in {x["alert_id"] for x in A.current()}, False)

# ---- a second pass that changes nothing asks for two things and leaves the alert as it was ----
at(2026, 12, 20, 3, 35); del asked[:]
before = (db.q("SELECT * FROM alerts ORDER BY 1"), db.q("SELECT * FROM alert_history ORDER BY 1, 2"), db.q("SELECT * FROM volcano_notice_counties ORDER BY 1, 2"))
check("nothing new", V.poll(), [])
check("two requests: no slot has changed", asked, [V.USGS_URL, V.VAAC_DIR])
check("the same alert, refreshed", A.evaluate_feed(V), {"new": [], "open": ["volcanoes:usgs:311120"], "ended": []})
check("no time and no history row written", (db.q("SELECT * FROM alerts ORDER BY 1"), db.q("SELECT * FROM alert_history ORDER BY 1, 2"), db.q("SELECT * FROM volcano_notice_counties ORDER BY 1, 2")), before)
check("the rows say when they were last read", [str(x["fetched_at"]) for x in db.q("SELECT fetched_at FROM volcano_notices WHERE origin = 'usgs'")], ["2026-12-20 03:35:00"] * 3)

# ---- a change of level is the same alert. NOT real: Kilauea rewritten to WATCH / ORANGE, then WARNING / RED, then back ----
def kilauea(alert_level, colour, since):
    return json.dumps([dict(v, alertLevel=alert_level, colorCode=colour, codeChangeDate=since) if v["vName"] == "Kilauea" else v for v in USGS])
at(2026, 12, 20, 3, 50); web[V.USGS_URL] = kilauea("WATCH", "ORANGE", "2026-12-20 03:40:00")
check("no new row: the volcano's row is refreshed", (V.poll(), stored("usgs:332010")["level"], stored("usgs:332010")["raw_level"], stored("usgs:332010")["onset"]), ([], "orange", "WATCH / ORANGE", T(2026, 12, 20, 3, 40)))
check("Kilauea at ORANGE: an alert for Hawaii County", A.evaluate_feed(V), {"new": ["volcanoes:usgs:332010"], "open": ["volcanoes:usgs:332010", "volcanoes:usgs:311120"], "ended": []})
check("at 100 km it holds Hawaii County only", (db.q("SELECT fips FROM alert_counties WHERE alert_id = 'volcanoes:usgs:332010' ORDER BY 1"), alert_row("volcanoes:usgs:332010")["level"]), ([{"fips": "15001"}], "orange"))
at(2026, 12, 20, 4, 5); web[V.USGS_URL] = kilauea("WARNING", "RED", "2026-12-20 04:00:00"); V.poll()
res = A.evaluate_feed(V)
check("raised to RED: the same alert id, not a new alert", res, {"new": [], "open": ["volcanoes:usgs:332010", "volcanoes:usgs:311120"], "ended": []})
x = alert_row("volcanoes:usgs:332010")
check("the alert carries the new level and the source's new words", (x["status"], x["level"], x["severity"], x["effective"], x["last_change"]), ("OPEN", "red", "WARNING / RED", "2026-12-20T04:00:00Z", "raised"))
check("its history: opened at orange, raised to red", hist("volcanoes:usgs:332010"), [("opened", "orange", None), ("raised", "red", "orange")])
check("at 200 km Maui is tied as well", [(c["fips"], c["km"]) for c in next(r for r in V.in_force() if r["notice_id"] == "usgs:332010")["counties"]], [("15001", 31.7), ("15009", 188.1)])
check("and is in the alert", db.q("SELECT fips FROM alert_counties WHERE alert_id = 'volcanoes:usgs:332010' ORDER BY 1"), [{"fips": "15001"}, {"fips": "15009"}])
at(2026, 12, 20, 4, 20); web[V.USGS_URL] = kilauea("WATCH", "ORANGE", "2026-12-20 04:15:00"); V.poll(); A.evaluate_feed(V)
check("lowered to ORANGE: the same alert again", (alert_row("volcanoes:usgs:332010")["level"], hist("volcanoes:usgs:332010")[-1]), ("orange", ("lowered", "orange", "red")))
at(2026, 12, 20, 4, 35); web[V.USGS_URL] = kilauea("ADVISORY", "YELLOW", "2026-12-20 04:30:00"); V.poll()
check("back at YELLOW: under the level that alerts, so the alert ends; Great Sitkin's stays", A.evaluate_feed(V), {"new": [], "open": ["volcanoes:usgs:311120"], "ended": ["volcanoes:usgs:332010"]})
check("the row is still in force and shown, at yellow", (stored("usgs:332010")["level"], stored("usgs:332010")["is_current"], alert_row("volcanoes:usgs:332010")["status"]), ("yellow", True, "ENDED"))

# ---- a volcano at NORMAL raises nothing. NOT real: the list does not carry a volcano at NORMAL; this is Kilauea's entry rewritten ----
at(2026, 12, 20, 4, 50); web[V.USGS_URL] = kilauea("NORMAL", "GREEN", "2026-12-20 04:45:00"); V.poll()
check("NORMAL / GREEN is stored as green beside its county", (stored("usgs:332010")["level"], [(c["fips"], c["km"]) for c in V.in_force(fips="15001")[0]["counties"]]), ("green", [("15001", 31.7)]))
check("and raises nothing", ([r["alert_id"] for r in V.evaluate(watch)], A.evaluate_feed(V)["open"]), (["volcanoes:usgs:311120"],) * 2)
at(2026, 12, 20, 5, 5); web[V.USGS_URL] = json.dumps([v for v in USGS if v["vName"] != "Kilauea"]); V.poll()
check("a volcano that leaves the list is no longer current; its row stays", (stored("usgs:332010")["is_current"], stored("usgs:332010")["level"], V.counts()), (False, "green", {"elevated": 2, "ash": 4}))
web[V.USGS_URL] = raw("usgs_elevated.json"); V.poll(); A.evaluate_feed(V)

# ---- a failed fetch leaves what was stored as it was ----
at(2026, 12, 20, 5, 20); before = snap(); open_before = db.q("SELECT * FROM alerts ORDER BY 1")
web[V.USGS_URL] = RuntimeError("https://volcanoes.usgs.gov/vsc/api/volcanoApi/elevated -> HTTP 503: busy")
os.rename(SHAPES, SHAPES + ".away"); V.poll()
check("no county shapes file: the USGS levels are not read, and the pass says why", db.get_meta("volcanoes:poll_warning"),
      "USGS levels not read: RuntimeError: no county shapes file (the seed job's shapes step writes it), so the county a volcano stands in cannot be read; its rows are as the last good pass left them")
check("Great Sitkin keeps its county and its alert", (snap(), A.evaluate_feed(V)["open"]), (before, ["volcanoes:usgs:311120"]))
os.rename(SHAPES + ".away", SHAPES)
check("the USGS list fails: the pass goes on with the ash advisories", V.poll(), [])
check("and says so", db.get_meta("volcanoes:poll_warning"),
      "USGS levels not read: RuntimeError: https://volcanoes.usgs.gov/vsc/api/volcanoApi/elevated -> HTTP 503: busy; its rows are as the last good pass left them")
check("every row and every county as before", snap(), before)
check("the alert stays open", (A.evaluate_feed(V), db.q("SELECT * FROM alerts ORDER BY 1")), ({"new": [], "open": ["volcanoes:usgs:311120"], "ended": []}, open_before))
web[V.USGS_URL] = "<html>busy</html>"; V.poll()
check("a reply that is not the list is a failure too, not an empty list", (db.get_meta("volcanoes:poll_warning")[:42], snap() == before), ("USGS levels not read: JSONDecodeError: Exp", True))
web[V.USGS_URL] = "{}"; V.poll()
check("nor is a reply of the wrong shape", (db.get_meta("volcanoes:poll_warning"), snap() == before), ("USGS levels not read: RuntimeError: the reply is not a list of volcanoes; its rows are as the last good pass left them", True))
web[V.VAAC_DIR] = RuntimeError("https://tgftp.nws.noaa.gov/data/raw/fv/ -> timed out")
try: V.poll(); raised = None
except RuntimeError as e: raised = str(e)
check("both fail: the pass raises, for the server to record", raised, "USGS levels not read: RuntimeError: the reply is not a list of volcanoes; ash advisories not read: RuntimeError: https://tgftp.nws.noaa.gov/data/raw/fv/ -> timed out")
check("and nothing has changed", (snap(), db.q("SELECT * FROM alerts ORDER BY 1")), (before, open_before))
web[V.USGS_URL] = raw("usgs_elevated.json"); web[V.VAAC_DIR] = "<html>an empty folder</html>"; V.poll()
check("a listing with none of the centre's files is a failure of that source", (db.get_meta("volcanoes:poll_warning")[:89], db.q("SELECT count(*) n FROM volcano_notices WHERE origin = 'vaac' AND is_current")[0]["n"]),
      ("ash advisories not read: RuntimeError: no Washington advisory file in the folder listing;", 4))
web[V.VAAC_DIR] = raw("listing.html").replace("20-Dec-2026 02:17  </td><td align=\"right\">933", "20-Dec-2026 05:10  </td><td align=\"right\">940"); web[V.VAAC_DIR + "fvxx22.knes..txt"] = RuntimeError("fvxx22 -> HTTP 500")
del asked[:]; V.poll(); ash_rows = lambda rows: [r for r in rows if r["origin"] == "vaac"]
check("one slot file failing fails the ash source for this pass: none of its rows is changed", (asked[2:], db.get_meta("volcanoes:poll_warning")[:62], ash_rows(snap()[0]) == ash_rows(before[0])),
      ([V.VAAC_DIR + "fvxx22.knes..txt"], "ash advisories not read: RuntimeError: fvxx22 -> HTTP 500; its", True))
web[V.VAAC_DIR] = raw("listing.html"); web[V.VAAC_DIR + "fvxx22.knes..txt"] = raw("fvxx22.txt"); V.poll()
check("both answer again: the warning clears", db.get_meta("volcanoes:poll_warning"), "")

# ---- ash over counties. NOT real: the Popocatepetl advisory rewritten as Kilauea, with boxes drawn over Hawaii and Maui and the top at FL350 ----
def made_up(nr, issued, seen, cloud, plus6, plus12="NO VA EXP", plus18="NO VA EXP", top="FL350"):
    t = raw("fvxx24.txt").replace("POPOCATEPETL 341090", "KILAUEA 332010").replace("PSN: N1901 W09837", "PSN: N1925 W15517").replace("AREA: MEXICO", "AREA: HAWAII").replace("2026/473", nr)
    t = t.replace("DTG: 20261219/2135Z", f"DTG: 202612{issued}Z").replace("OBS VA DTG: 19/2121Z", f"OBS VA DTG: {seen}Z")
    for key, value in (("OBS VA CLD", cloud), ("FCST VA CLD +6HR", plus6), ("FCST VA CLD +12HR", plus12), ("FCST VA CLD +18HR", plus18)):
        t = re.sub(re.escape(key) + r":.*?\n\n", lambda m: f"{key}: {value}\n\n", t, flags=re.S)
    return t.replace("FL250", top)
BIG = "N1900 W15500 - N2000 W15500 - N2000 W15600 - N1900 W15600 - N1900 W15500"       # one degree square: holds Hawaii County's centre (19.6014 N, 155.5209 W)
WIDE = "N1900 W15500 - N2100 W15500 - N2100 W15700 - N1900 W15700 - N1900 W15500"      # two degrees square: Maui's centre too (20.7933 N, 156.3403 W), not Honolulu's (157.9739 W)
def slot24(text_, listed_as):
    web[V.VAAC_DIR + "fvxx24.knes..txt"] = text_
    web[V.VAAC_DIR] = raw("listing.html").replace("19-Dec-2026 21:38  </td><td align=\"right\">935", listed_as)
at(2026, 12, 20, 5, 35)
first = made_up("2026/900", "20/0530", "20/0520", f"SFC/FL250 {BIG} MOV NW 20KT", f"20/1120Z SFC/FL250 {WIDE}", "20/1720Z NO VA EXP", "20/2320Z NO VA EXP")
ash = V.parse_vaa(first)
# PSN N1925 W15517 = 19.4167 N, 155.2833 W: 32.3 km from Hawaii County's centre and 188.7 km from Maui's
check("made-up Kilauea advisory", (ash["notice_id"], ash["level"], ash["extra"]["top_fl"], ash["lat"], ash["lon"], ash["onset"], ash["expires"], ash["areas"]), ("vaac:332010", "orange", 350, 19.4167, -155.2833, "2026-12-20T05:20:00Z", "2026-12-20T17:20:00Z", "Hawaii"))
check("counties under its polygons: Hawaii under the observed ash, Maui under the forecast one, Honolulu under neither", V.ash_counties(ash["geometry"], ash["lon"], ash["lat"], CENTRES),
      [("15001", 32.3, "under ash observed at 2026-12-20T05:20:00Z"), ("15009", 188.7, "under ash forecast for 2026-12-20T11:20:00Z (+6 hours)")])
slot24(first, "20-Dec-2026 05:32  </td><td align=\"right\">700"); del asked[:]
check("the pass reads the one slot that changed and stores a new row", (V.poll(), asked[2:]), (["vaac:332010"], [V.VAAC_DIR + "fvxx24.knes..txt"]))
res = A.evaluate_feed(V)
check("ash to FL350 over two watched counties: one alert for the episode", res, {"new": ["volcanoes:vaac:332010"], "open": ["volcanoes:vaac:332010", "volcanoes:usgs:311120"], "ended": []})
al = next(x for x in A.current("all") if x["alert_id"] == "volcanoes:vaac:332010")
check("the ash alert", (al["kind"], al["event"], al["level"], al["severity"], al["effective"], al["expires"], al["source"], al["lon"], al["lat"], sorted(c["fips"] for c in al["counties"]), al["dollars_at_risk"]),
      ("volcano", "Kilauea volcanic ash", "orange", None, "2026-12-20T05:20:00Z", "2026-12-20T17:20:00Z", "Washington Volcanic Ash Advisory Center (NOAA)", -155.2833, 19.4167, ["15001", "15009"], 1.2e9 + 5.8e7))
check("its headline", al["headline"], "Volcanic ash advisory 2026/900, Kilauea (Hawaii): ash observed up to FL350 (about 35,000 ft), moving NW 20KT; ash forecast to +6 hours.")
d = al["detail"]
check("its detail: distances from the volcano, why each county is tied, the USGS row for the same volcano", (d["hazard"], d["origin_name"], d["km"], d["basis"]["15009"], d["top_fl"], d["also"], d["areas"], d["url"]),
      ("ash", "Kilauea", {"15001": 32.3, "15009": 188.7}, "under ash forecast for 2026-12-20T11:20:00Z (+6 hours)", 350, ["usgs:332010"], "Hawaii", V.VAAC_DIR + "fvxx24.knes..txt"))
check("and its sentence on the counties", d["counties_note"], "Counties are those whose centre lies inside an ash polygon, which is approximate. Distances are from the volcano to each county's centre: Hawaii, HI 32 km (under ash observed at 2026-12-20T05:20:00Z); "
      "Maui, HI 189 km (under ash forecast for 2026-12-20T11:20:00Z (+6 hours)).")
check("the polygons are the alert's geometry", (al["geometry"]["type"], [(x["properties"]["phase"], x["properties"]["hours"]) for x in al["geometry"]["features"]], al["geometry"]["features"][0]["geometry"]["coordinates"][0][:3]),
      ("FeatureCollection", [("observed", 0), ("forecast", 6)], [[-155.0, 19.0], [-155.0, 20.0], [-156.0, 20.0]]))
check("Popocatepetl's row is still in force: it was in this slot, and an advisory stands for 24 hours", stored("vaac:341090")["is_current"], True)
# the next advisory of the episode: higher, and it restates its start
at(2026, 12, 20, 11, 35)
slot24(made_up("2026/901", "20/1130", "20/1120", f"SFC/FL460 {WIDE} MOV NW 20KT", f"20/1720Z SFC/FL460 {WIDE}", "20/2320Z NO VA EXP", "21/0520Z NO VA EXP", top="FL460"), "20-Dec-2026 11:32  </td><td align=\"right\">701")
check("the next advisory is not a new row", V.poll(), [])
x = stored("vaac:332010")
check("the row is refreshed; the episode's start stays at the first observation", (x["level"], x["source_id"], x["sent"], x["onset"]), ("red", "2026/901 20261220/1130Z", T(2026, 12, 20, 11, 30), T(2026, 12, 20, 5, 20)))
check("the same alert, raised", (A.evaluate_feed(V)["new"], alert_row("volcanoes:vaac:332010")["level"], alert_row("volcanoes:vaac:332010")["effective"], hist("volcanoes:vaac:332010")), ([], "red", "2026-12-20T05:20:00Z", [("opened", "orange", None), ("raised", "red", "orange")]))
check("both counties are now under the observed ash", [(c["fips"], c["basis"]) for c in V.in_force(fips="15009")[0]["counties"]], [("15001", "under ash observed at 2026-12-20T11:20:00Z"), ("15009", "under ash observed at 2026-12-20T11:20:00Z")])
# an older advisory for the same volcano turning up in another slot does not replace the newer one
web[V.VAAC_DIR + "fvxx26.knes..txt"] = first; web[V.VAAC_DIR] = web[V.VAAC_DIR].replace("26-Nov-2026 17:35  </td><td align=\"right\">603", "20-Dec-2026 11:40  </td><td align=\"right\">700")
at(2026, 12, 20, 11, 50); del asked[:]; V.poll()
check("an older advisory left in another slot is read and not stored", (asked[2:], stored("vaac:332010")["source_id"]), ([V.VAAC_DIR + "fvxx26.knes..txt"], "2026/901 20261220/1130Z"))
# ash at yellow over the same counties raises nothing
at(2026, 12, 20, 17, 35)
slot24(made_up("2026/902", "20/1730", "20/1720", f"SFC/FL250 {WIDE} MOV NW 20KT", f"20/2320Z SFC/FL250 {WIDE}", top="FL250"), "20-Dec-2026 17:32  </td><td align=\"right\">702"); V.poll()
check("down to FL250: yellow, under the level that alerts, so the alert ends; the row is still in force with its counties", (A.evaluate_feed(V)["ended"], stored("vaac:332010")["level"], stored("vaac:332010")["is_current"], len(V.in_force(fips="15009"))),
      (["volcanoes:vaac:332010"], "yellow", True, 1))
# the advisories from the first pass are a day old by now and no later one has come
at(2026, 12, 21, 2, 20); V.poll()
check("advisories over 24 hours old with no later one are no longer in force", sorted(r["notice_id"] for r in V.in_force() if r["origin"] == "vaac"), ["vaac:332010"])
# the last advisory of the episode
at(2026, 12, 21, 2, 35)
slot24(made_up("2026/903", "21/0230", "21/0220", "VA NOT IDENTIFIABLE FROM SATELLITE DATA.", "21/0820Z NO VA EXP", "21/1420Z NO VA EXP", "21/2020Z NO VA EXP"), "21-Dec-2026 02:32  </td><td align=\"right\">600"); V.poll()
check("no ash: the row stays, with no level, no county, and not in force", (stored("vaac:332010")["level"], stored("vaac:332010")["is_current"], db.q("SELECT count(*) n FROM volcano_notice_counties WHERE notice_id = 'vaac:332010'")[0]["n"], V.counts()),
      ("none", False, 0, {"elevated": 3, "ash": 0}))
check("only Great Sitkin's alert is left open", (A.evaluate_feed(V)["open"], sorted(x["alert_id"] for x in A.current("all"))), (["volcanoes:usgs:311120"],) * 2)

# ---- what cannot be read is counted, and asked for again until its slot changes ----
web[V.VAAC_DIR + "fvxx24.knes..txt"] = "FVXX24 KNES 210300\nVA ADVISORY\nDTG: 20261221/0300Z\n\nVOLCANO: UNKNOWN\nPSN: UNKNOWN\n\nAREA: PACIFIC\n\n"
web[V.VAAC_DIR + "fvxx27.knes..txt"] = raw("fvxx27.txt")
web[V.VAAC_DIR] = raw("listing.html").replace("19-Dec-2026 21:38  </td><td align=\"right\">935", "21-Dec-2026 03:02  </td><td align=\"right\">90").replace("10-Sep-2026 23:26", "21-Dec-2026 03:01")
at(2026, 12, 21, 3, 5); del asked[:]; V.poll()
un = json.loads(db.get_meta("volcanoes:unresolved"))
check("an advisory with no numbered volcano is counted with the reason; a note to users is not", (un["count"], un["examples"][0], un["examples"][1][:58], json.loads(db.get_meta("volcanoes:vaac"))["notes"]),
      (2, "Ahyi Seamount: in no county's shape and no county centre within 50 km", "fvxx24.knes..txt: not an advisory this feed can read (FVXX", 1))
del asked[:]; V.poll()
check("the next pass asks for the unread file again, not for the note", asked[2:], [V.VAAC_DIR + "fvxx24.knes..txt"])

print(f"volcanoes: {n_checks} checks, FAILED " + ", ".join(fails) if fails else f"volcanoes: all {n_checks} checks passed")
sys.exit(1 if fails else 0)
