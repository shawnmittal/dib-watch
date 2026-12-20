"""Offline check of the earthquakes feed: reading the USGS past-week lists, the level from PAGER, which earthquakes are
near a county, finding and reading a ShakeMap's contour file, which counties each earthquake is tied to and at what
distance, the alert records, a change of level arriving as the same alert, and a failed fetch leaving what was stored
as it was.
Run:  .venv/bin/python tools/test_earthquakes.py      (no network; uses a throwaway data folder with a made-up database)

The samples under tests/fixtures/earthquakes/ were saved from the live service on 2026-12-20 between 17:55 and 18:04 UTC:
  4.5_week.geojson          9 of the 112 earthquakes in the list, each entry whole: M 5.7 Rat Islands, M 5.4 and M 4.6 off the Aleutians,
                            M 5.6 north of Saipan, M 5.8 Turkey and M 7.1 east of Hokkaido (both PAGER yellow), and three with no county near
  significant_week.geojson  the whole list: the Turkey and Hokkaido earthquakes again, and M 5.4 Dingxi, China
  significant_month.geojson 2 of the 24 in the past-month list, which the feed does not read: M 5.0 off Manhattan Beach, California
                            (28 November) and M 7.4 in the Aleutians (30 November). They are here because the week held no
                            earthquake under or beside a watched county.
  2.5_week_not_earthquakes.geojson  the one entry of the 402 in that list that is not an earthquake: an explosion in Oregon
  detail_<id>.json          three event pages, cut down to the event's own fields and its ShakeMap products, and of each ShakeMap's files only the contour file's entry
  cont_mmi_<id>.json        the three ShakeMap contour files, whole
and one file cut from the county shapes the seed job writes (public Census boundaries, simplified):
  county_shapes.geojson     Los Angeles, Orange, Ventura and Aleutians West, as they are in that file

No earthquake in the week was at PAGER yellow or higher in the United States, and none had a ShakeMap with intensity VI
over a county. So every alert further down is NOT real: it is one of these samples with its PAGER level, its magnitude,
its list of products or its contour values rewritten here, and each place says so. The M 7.4's ShakeMap and the county
it reaches are real; the alert raised from it is not (PAGER gave it green).

The county centres are the ones the seed job stores. The dollar figures and the one site are made up. The distances to
county centres were worked out apart from the code with the spherical law of cosines (the code uses the haversine
form); the distance to a county's outline by walking each edge of the shape in 200 steps; which shapes an area meets
with geo.contains() on the whole shapes file. The times were turned from milliseconds with date(1).
Requests are answered from the samples by replacing dibwatch.http.fetch; the clock is moved by replacing config.utcnow."""
import atexit, copy, datetime, json, os, shutil, sys, tempfile
tmp = tempfile.mkdtemp(prefix="dib-earthquakes-"); atexit.register(shutil.rmtree, tmp, ignore_errors=True)
os.environ["DIB_DATA"] = tmp                      # before any dibwatch import: config reads it once
for k in ("DIB_DB", "DIB_USERS_DB", "DIB_ONGOING_DAYS", "DIB_LATE_DAYS"): os.environ.pop(k, None)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from dibwatch import alerts as A, config as C, db, http
from dibwatch.feeds import _base as B, discover, earthquakes as E

fails = []; n_checks = 0
def check(what, got, want=True):
    global n_checks
    n_checks += 1
    if got != want: fails.append(what); print(f"FAIL {what}: got {got!r}, want {want!r}")
def raw(name):
    with open(os.path.join(ROOT, "tests", "fixtures", "earthquakes", name), encoding="utf-8") as f: return f.read()
def doc(name): return json.loads(raw(name))
T = datetime.datetime
clock = [T(2026, 12, 20, 18, 5, 0)]
C.utcnow = lambda: clock[0]
def at(*a): clock[0] = T(*a)

# ---- a made-up database: ten counties at their real centres; seven hold enough spending to be watched ----
db.connect()
db.w("CREATE TABLE counties (fips VARCHAR, name VARCHAR, state VARCHAR, lon DOUBLE, lat DOUBLE)")
db.w("""INSERT INTO counties VALUES ('06037','Los Angeles','CA',-118.2174,34.3583), ('06059','Orange','CA',-117.7614,33.7031), ('06111','Ventura','CA',-119.079,34.4718),
        ('06029','Kern','CA',-118.7287,35.3424), ('06083','Santa Barbara','CA',-120.0229,34.7255), ('06073','San Diego','CA',-116.7356,33.0336),
        ('06065','Riverside','CA',-115.9954,33.7435), ('06071','San Bernardino','CA',-116.1779,34.8413),
        ('02016','Aleutians West','AK',-166.8439,53.6745), ('02013','Aleutians East','AK',-161.947,55.4538)""")
db.w("CREATE TABLE county_spend (sector VARCHAR, fips VARCHAR, usa_name VARCHAR, amount DOUBLE, share DOUBLE, rank INTEGER)")
db.w("INSERT INTO county_spend VALUES ('aero','06037','LOS ANGELES',2.0e10,0.2,1), ('aero','06073','SAN DIEGO',9.0e9,0.1,2)")
db.w("""INSERT INTO all_spend VALUES ('all','06037','LOS ANGELES',3.8e10,0.05,1), ('all','06073','SAN DIEGO',3.6e10,0.05,2), ('all','06059','ORANGE',5.4e9,0.01,3), ('all','06111','VENTURA',4.6e9,0.01,4),
        ('all','06029','KERN',2.6e9,0.01,5), ('all','06065','RIVERSIDE',2.3e9,0.01,6), ('all','02016','ALEUTIANS WEST',1.3e8,0.001,7), ('all','06083','SANTA BARBARA',1.0e7,0.0001,8)""")
watch = {**A.monitored("all"), **A.monitored()}
check("watched: seven counties; Santa Barbara is under the floor, San Bernardino and Aleutians East hold nothing", sorted(watch), ["02016", "06029", "06037", "06059", "06065", "06073", "06111"])
CENTRES = E._centres()
check("the feed is found by name, with what the server needs", [(m.NAME, m.LABEL, m.ORDER, m.POLL_SECONDS, m.ALERT_KIND, m.ALERT_MIN_LEVEL) for m in discover() if m.NAME == "earthquakes"],
      [("earthquakes", "Earthquakes", 230, 300, "earthquake", "yellow")])

# ---- the lists: parsing ----
WEEK, SIG, MONTH = doc("4.5_week.geojson")["features"], doc("significant_week.geojson")["features"], doc("significant_month.geojson")["features"]
w = {r["event_id"]: r for r in E.parse_feed(WEEK)}
check("nine earthquakes in the cut list", sorted(w), ["us7000u61d", "us7000u6eh", "us7000u6me", "us7000u727", "us7000u76p", "us7000u7bn", "us7000u7ea", "us7000u7ep", "us7000u7f6"])
r = w["us7000u6me"]
# time 1797455582197 ms and updated 1797715389215 ms; position 178.2 E, 52.3539 N, 146 km deep
check("M 5.7 Rat Islands", (r["title"], r["place"], r["magnitude"], r["mag_type"], r["depth_km"], r["lon"], r["lat"], r["origin_time"], r["updated"], r["updated_ms"], r["url"]),
      ("M 5.7 - Rat Islands, Aleutian Islands, Alaska", "Rat Islands, Aleutian Islands, Alaska", 5.7, "mww", 146, 178.2, 52.3539, "2026-12-16T21:13:02Z", "2026-12-19T21:23:09Z", 1797715389215,
       "https://earthquake.usgs.gov/earthquakes/eventpage/us7000u6me"))
check("its level is PAGER's, and the other things the list says", (r["level"], r["raw_level"], r["level_basis"], r["max_mmi"], r["felt"], r["significance"], r["tsunami_flag"], r["review"], r["has_shakemap"], r["usgs_ids"]),
      ("green", "green", "PAGER", 3.333, None, 500, True, "reviewed", True, ",aka2026ywgcde,attq5plq,us7000u6me,"))
check("its headline: the source's title, then what the list gives", r["headline"],
      "M 5.7 - Rat Islands, Aleutian Islands, Alaska. Depth 146 km. PAGER alert level green. ShakeMap maximum intensity III. "
      "USGS links a tsunami message for this earthquake, which does not say there is a tsunami; see tsunami.gov.")
t = w["us7000u7bn"]
check("M 5.8 Turkey: PAGER yellow at intensity VIII", (t["title"], t["level"], t["raw_level"], t["origin_time"], t["updated"], t["lon"], t["lat"], t["depth_km"], t["felt"], t["tsunami_flag"]),
      ("M 5.8 - 34 km ESE of Erciş, Turkey", "yellow", "yellow", "2026-12-19T21:36:22Z", "2026-12-20T15:49:31Z", 43.7259, 38.91, 10, 14, False))
check("its headline", t["headline"], "M 5.8 - 34 km ESE of Erciş, Turkey. Depth 10 km. PAGER alert level yellow. ShakeMap maximum intensity VIII.")
check("M 7.1 east of Hokkaido", (w["us7000u727"]["level"], w["us7000u727"]["magnitude"], w["us7000u727"]["origin_time"], w["us7000u727"]["usgs_ids"]), ("yellow", 7.1, "2026-12-18T12:54:45Z", ",attq8rv9,us7000u727,"))
check("no PAGER level and under 6.5: no level", [(w[i]["magnitude"], w[i]["level"], w[i]["raw_level"], w[i]["level_basis"], w[i]["has_shakemap"]) for i in ("us7000u7f6", "us7000u7ep", "us7000u6eh")],
      [(5.2, "none", None, None, False), (4.7, "none", None, None, False), (4.6, "none", None, None, True)])
check("and its headline says so", w["us7000u7ep"]["headline"], "M 4.7 - 60 km E of Madang, Papua New Guinea. Depth 144 km. No PAGER alert level.")
check("the level: PAGER's word as given; without one, yellow from magnitude 6.5", [E.level_of(a, m) for a, m in (("green", 7.4), ("yellow", 4.0), ("orange", 6.0), ("red", 7.8), (None, 6.4), (None, 6.5), (None, 8.2), ("pending", 5.0))],
      [("green", "PAGER"), ("yellow", "PAGER"), ("orange", "PAGER"), ("red", "PAGER"), ("none", None), ("yellow", "magnitude 6.5 or more with no PAGER level yet"),
       ("yellow", "magnitude 6.5 or more with no PAGER level yet"), ("none", None)])
check("the reach by magnitude", [E.reach_km(m) for m in (4.5, 5.4, 5.5, 6.4, 6.5, 7.4, 7.5, 9.0, None)], [30, 30, 60, 60, 150, 150, 300, 300, 30])
check("intensity as a numeral", [E.roman(x) for x in (0, 1, 3.333, 5.46, 5.5, 5.87, 7.875, 7.962, 11, None)], ["I", "I", "III", "V", "VI", "VI", "VIII", "VIII", "X", None])
other, left = [], []
check("an explosion is left out and its type kept", (E.parse_feed(doc("2.5_week_not_earthquakes.geojson")["features"], left, other), other, left), ([], ["explosion"], []))
bad = [dict(WEEK[0], id=None), dict(WEEK[1], geometry={"type": "Point", "coordinates": []}), dict(WEEK[2], properties=dict(WEEK[2]["properties"], mag=None)),
       dict(WEEK[3], properties=dict(WEEK[3]["properties"], time=None)), {"id": "x1"}, "junk", WEEK[4]]
check("an entry with no id, position, magnitude or time is left out and named", ([x["event_id"] for x in E.parse_feed(bad, left)], left),
      (["us7000u76p"], ["feature with no id, position, time or magnitude: M 5.2 - 185 km NE of Neiafu, Tonga", "feature with no id, position, time or magnitude: M 4.7 - 60 km E of Madang, Papua New Guinea",
                        "feature with no id, position, time or magnitude: M 5.4 - northern Mid-Atlantic Ridge", "feature with no id, position, time or magnitude: M 5.8 - 34 km ESE of Erciş, Turkey",
                        "feature with no id, position, time or magnitude: x1", "feature with no id, position, time or magnitude: ?"]))
both = E.merge([WEEK, SIG])
check("the two lists as one: 9 and 3 entries are 10 events, Turkey and Hokkaido being in both", (len(WEEK), len(SIG), len(both), sorted(f["id"] for f in both if f["id"] not in w)), (9, 3, 10, ["us7000u61t"]))
# NOT real: the Turkey entry with a later update time and another level
later = copy.deepcopy(SIG[0]); later["properties"].update(updated=1797781771645 + 60000, alert="orange")
check("of two copies the one updated last is used, whichever list it is in", [next(f for f in E.merge(x) if f["id"] == "us7000u7bn")["properties"]["alert"] for x in ([WEEK, [later]], [[later], WEEK])], ["orange", "orange"])
# NOT real: the M 5.0's entry as it would be were another network's solution preferred (USGS lists ci41581136 and us6000ue4x among its ids)
moved = copy.deepcopy(MONTH[1] if MONTH[1]["id"] == "ci41581136" else MONTH[0]); moved["id"] = "us6000ue4x"
check("an event whose id changes keeps the id it was stored under", ([x["event_id"] for x in E.keep_ids(E.parse_feed([moved]), {"ci41581136"})], [x["event_id"] for x in E.keep_ids(E.parse_feed([moved]), {"nc1"})],
                                                                    E.parse_feed([moved])[0]["usgs_id"]), (["ci41581136"], ["us6000ue4x"], "us6000ue4x"))

# ---- which earthquakes are near a county ----
SHAPES = os.path.join(str(C.GEO), "counties.geojson")
def shapes(text_, stamp):
    os.makedirs(str(C.GEO), exist_ok=True)
    with open(SHAPES, "w", encoding="utf-8") as f: f.write(text_)
    os.utime(SHAPES, (stamp, stamp))      # the file is read again when its modified time changes
check("no shapes file: no county, and no error", (E.nearest_county(-118.4598, 33.8572, 300), E.home_county(-118.4598, 33.8572), E.shaken_counties([[[0, 0], [1, 0], [1, 1], [0, 0]]])), ((None, None), (None, None), set()))
shapes(raw("county_shapes.geojson"), 1000)
check("four counties in the shapes", sorted({x[0] for x in B.county_shapes()}), ["02016", "06037", "06059", "06111"])
# the M 5.0 is 5.1 km off the Los Angeles County outline; Orange's outline is 34.3 km away and Ventura's 39.5
check("the M 5.0 off Manhattan Beach: in no shape, 5.1 km from Los Angeles County's outline", (B.county_at(-118.4598, 33.8572, near_km=0), E.nearest_county(-118.4598, 33.8572, 30), E.nearest_county(-118.4598, 33.8572, 5)),
      (None, ("06037", 5.1), (None, None)))
check("a point on land is in its county at no distance", E.nearest_county(-118.25, 34.05, 30), ("06037", 0.0))
# the M 7.4 (177.1494 E, 51.7693 N) is 12.5 km off the outline of an island of Aleutians West; the M 5.7 (178.2 E, 52.3539 N) 34.0 km; the M 5.4 (176.6626 E, 51.7446 N) 40.2 km; the M 4.6 (170.8146 W, 51.8352 N) 74.3 km
check("the Aleutian earthquakes, either side of the 180th meridian", [E.nearest_county(x, y, 100) for x, y in ((177.1494, 51.7693), (178.2, 52.3539), (176.6626, 51.7446), (-170.8146, 51.8352), (-182.8506, 51.7693))],
      [("02016", 12.5), ("02016", 34.0), ("02016", 40.2), ("02016", 74.3), ("02016", 12.5)])
check("the county an epicentre is in or beside, and how it was found", [E.home_county(x, y) for x, y in ((-118.25, 34.05), (-118.4598, 33.8572), (177.1494, 51.7693), (178.2, 52.3539), (43.7259, 38.91))],
      [("06037", E.HOME), ("06037", E.HOME_NEAR), ("02016", E.HOME_NEAR), (None, None), (None, None)])
check("the words", (E.HOME, E.HOME_NEAR), ("the epicentre is in this county; km is to the county's centre", "the epicentre is within 25 km of this county's outline; km is to the county's centre"))
rows = sorted(E.parse_feed(both), key=lambda r: -r["magnitude"])
near, far, un = E.sort_near(rows)
check("of the ten, one is near a county: the M 5.7, 34 km out with a reach of 60. The M 5.4 at 40 km and the M 4.6 at 74 km are past their 30", ([r["event_id"] for r in near], far), (["us7000u6me"], 8))
check("the one off Saipan is named: the county list holds nothing for the Northern Mariana Islands", un, ["M 5.6 - 244 km N of Saipan, Northern Mariana Islands: the county list holds no county there"])

# ---- the event page and the contour file ----
D74, D50, D57 = doc("detail_us6000uee5.json"), doc("detail_ci41581136.json"), doc("detail_us7000u6me.json")
check("the M 7.4's page lists two ShakeMaps; the preferred one is the national network's, version 4", (len(D74["properties"]["products"]["shakemap"]), E.parse_detail(D74)),
      (2, {"id": "urn:usgs-product:us:shakemap:us6000uee5:1796094657477", "version": "4", "max_mmi": 7.875,
           "url": "https://earthquake.usgs.gov/pdl/products/urn:usgs-product:us:shakemap:us6000uee5:1796094657477/contents/download/cont_mmi.json"}))
check("the M 5.0's lists three; the preferred one is the Southern California network's", (len(D50["properties"]["products"]["shakemap"]), E.parse_detail(D50)["id"], E.parse_detail(D50)["max_mmi"]),
      (3, "urn:usgs-product:ci:shakemap:41581136ci:1796072577822", 5.87))
# NOT real: the same page with its first ShakeMap withdrawn, then with every contour file somewhere else, then with no ShakeMap
gone = copy.deepcopy(D74); gone["properties"]["products"]["shakemap"][0]["status"] = "DELETE"
away = copy.deepcopy(D74)
for m in away["properties"]["products"]["shakemap"]: m["contents"][E.CONTOURS]["url"] = "https://example.org/cont_mmi.json"
check("a withdrawn ShakeMap is passed over; a contour file on another host is not taken; a page with no ShakeMap gives none",
      (E.parse_detail(gone)["id"], E.parse_detail(away), E.parse_detail({"properties": {"products": {}}}), E.parse_detail({}), E.parse_detail("junk")),
      ("urn:usgs-product:ak:shakemap:a2026xrhoeg:1796080949454", None, None, None, None))
C74, C50, C57 = doc("cont_mmi_us6000uee5.json"), doc("cont_mmi_ci41581136.json"), doc("cont_mmi_us7000u6me.json")
a74 = E.parse_contours(C74, 177.1494, 51.7693)
check("the M 7.4's contours: lines from IV to VIII; the VI line is one closed line of 36 points round the epicentre", (sorted(f["properties"]["value"] for f in C74["features"]), a74["mmi"], [len(x) for x in a74["rings"]], a74["open"], a74["left_out"]),
      ([4.0, 4.5, 5.0, 5.5, 6.0, 6.5, 7.0, 7.5, 8.0], 6.0, [36], 0, 0))
xs, ys = [p[0] for p in a74["rings"][0]], [p[1] for p in a74["rings"][0]]
check("that line runs from 176.22 E to 178.09 E and 51.19 N to 52.34 N, and is closed", ([round(v, 2) for v in (min(xs), max(xs), min(ys), max(ys))], a74["rings"][0][0] == a74["rings"][0][-1]), ([176.22, 178.09, 51.19, 52.34], True))
check("its IV line runs off the map's edge, so an area of IV or more cannot be built", (lambda a: (a["mmi"], a["rings"], a["open"]))(E.parse_contours(C74, 177.1494, 51.7693, min_mmi=4.0)), (4.0, [], 1))
check("the M 5.0's ShakeMap tops out under VI (its highest line is 5.5), and the M 5.7's at III: no area", [E.parse_contours(c, x, y) for c, x, y in ((C50, -118.4598, 33.8572), (C57, 178.2, 52.3539))],
      [{"mmi": None, "rings": [], "open": 0, "left_out": 0}] * 2)
check("the M 5.0's highest line", max(f["properties"]["value"] for f in C50["features"]), 5.5)
# NOT real: the M 5.0's contour file with every value raised by 3.5, so that its 2.5 line stands for VI. That line is nine pieces in the file: one holds the epicentre, one is cut by the map's edge, seven are closed patches elsewhere
def raised(by):
    c = copy.deepcopy(C50)
    for f in c["features"]: f["properties"]["value"] += by
    return c
a50 = E.parse_contours(raised(3.5), -118.4598, 33.8572)
check("made-up strong shaking: of the nine pieces of the line, the closed one round the epicentre is the area", (a50["mmi"], len(a50["rings"]), a50["open"], a50["left_out"], len(a50["rings"]) + a50["open"] + a50["left_out"]), (6.0, 1, 1, 7, 9))
check("a closed line that holds a higher line counts though the epicentre is elsewhere; one that holds neither is left out",
      [(lambda a: (len(a["rings"]), a["left_out"]))(E.parse_contours({"features": [{"properties": {"value": 6.0}, "geometry": {"type": "LineString", "coordinates": [[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]]}}] + extra}, 50, 50))
       for extra in ([{"properties": {"value": 7.0}, "geometry": {"type": "LineString", "coordinates": [[1, 1], [1.5, 1], [1.5, 1.5], [1, 1]]}}], [])], [(1, 0), (0, 1)])
try: E.parse_contours({"features": [{"properties": {}, "geometry": None}]}, 0, 0); said = None
except ValueError as e: said = str(e)[:32]
check("a file that is not contour lines is refused", said, "not a ShakeMap contour file: Key")
check("the alert's area: one polygon, saying what it is", (lambda g: (g["type"], len(g["features"]), g["features"][0]["properties"], g["features"][0]["geometry"]["type"], len(g["features"][0]["geometry"]["coordinates"][0])))(E.shaking_area(dict(a74, id="map-1"))),
      ("FeatureCollection", 1, {"what": "ShakeMap estimated intensity VI or more", "mmi": 6.0, "shakemap": "map-1"}, "Polygon", 36))
check("no area without a ring", (E.shaking_area(None), E.shaking_area({"rings": [], "mmi": None})), (None, None))

# ---- counties ----
check("the M 7.4's area of intensity VI meets Aleutians West (the island of Amchitka lies inside it) and no other shape", E.shaken_counties(a74["rings"]), {"02016"})
check("the made-up area round Manhattan Beach meets Los Angeles, Orange and Ventura", E.shaken_counties(a50["rings"]), {"06037", "06059", "06111"})
# NOT real: a box across the 180th meridian, 179 E to 177 W and 51 N to 53 N, written past 180 as a ShakeMap writes it, and written the other way
check("an area across the 180th meridian meets the islands on both sides of it", [E.shaken_counties([[[179 + s, 51], [183 + s, 51], [183 + s, 53], [179 + s, 53], [179 + s, 51]]]) for s in (0, -360)], [{"02016"}] * 2)
check("an area over open sea meets nothing", E.shaken_counties([[[-140, 30], [-139, 30], [-139, 31], [-140, 31], [-140, 30]]]), set())
def row(feature, sm=None, **over):
    r = E.parse_feed([feature])[0]; r.update(over); r["shakemap"] = sm
    return E.tie(r, CENTRES)
F50 = next(f for f in MONTH if f["id"] == "ci41581136"); F74 = next(f for f in MONTH if f["id"] == "us6000uee5"); F57 = next(f for f in WEEK if f["id"] == "us7000u6me")
def rewrite(feature, **props):
    f = copy.deepcopy(feature); f["properties"].update(props)
    if "mag" in props: f["properties"]["title"] = f"M {props['mag']:.1f} - {f['properties']['place']}"
    return f
# Aleutians West's centre is 1,096.2 km from the M 7.4; Los Angeles County's is 60.0 km from the M 5.0, Orange's 66.8, Ventura's 89.0, Kern's 167.0, Santa Barbara's 173.0, San Diego's 184.3, Riverside's 228.1, San Bernardino's 236.3
check("the M 7.4 with its ShakeMap: Aleutians West, which the epicentre is beside and the area also reaches; the distance is to the borough's centre", (lambda r: (r["counties"], r["tie_rule"]))(row(F74, a74)), ([("02016", 1096.2, E.HOME_NEAR)], "shakemap"))
check("the M 5.0 with its ShakeMap: under VI everywhere, so only the county the epicentre is beside", (lambda r: (r["counties"], r["tie_rule"]))(row(F50, E.parse_contours(C50, -118.4598, 33.8572))), ([("06037", 60.0, E.HOME_NEAR)], "shakemap"))
check("the M 5.7 with its ShakeMap: 34 km offshore and intensity III, so no county", (lambda r: (r["counties"], r["tie_rule"]))(row(F57, E.parse_contours(C57, 178.2, 52.3539))), ([], "shakemap"))
check("NOT real, the made-up area: Los Angeles first, then Orange and Ventura because the area reaches them", row(F50, a50)["counties"], [("06037", 60.0, E.HOME_NEAR), ("06059", 66.8, E.SHAKEN), ("06111", 89.0, E.SHAKEN)])
CENTRE = "county centre within {} km of the epicentre"
check("with no ShakeMap the M 5.0 is tied by distance: no other centre is within 30 km", (lambda r: (r["counties"], r["tie_rule"]))(row(F50)), ([("06037", 60.0, E.HOME_NEAR)], "distance"))
# NOT real: the same entry at other magnitudes
check("NOT real, by magnitude with no ShakeMap: 60 km at 5.5 adds nothing (Orange is 66.8); 150 km at 6.5 adds Orange and Ventura; 300 km at 7.5 adds five more",
      [[(f, k) for f, k, _ in row(rewrite(F50, mag=m))["counties"]] for m in (5.5, 6.5, 7.5)],
      [[("06037", 60.0)], [("06037", 60.0), ("06059", 66.8), ("06111", 89.0)],
       [("06037", 60.0), ("06059", 66.8), ("06111", 89.0), ("06029", 167.0), ("06083", 173.0), ("06073", 184.3), ("06065", 228.1), ("06071", 236.3)]])
check("and each tie says which test it passed", [b for _, _, b in row(rewrite(F50, mag=6.5))["counties"]], [E.HOME_NEAR, CENTRE.format(150), CENTRE.format(150)])
check("a ShakeMap whose VI line cannot be used (cut by the edge, nothing closed) falls back to distance", (lambda r: (r["tie_rule"], [f for f, _, _ in r["counties"]]))(row(rewrite(F50, mag=6.5), {"mmi": 6.0, "rings": [], "open": 1, "left_out": 0})),
      ("distance", ["06037", "06059", "06111"]))

# ---- a pass, with requests answered from the samples ----
def lists(week, sig=None): return {E.FEED + "4.5_week.geojson": json.dumps({"type": "FeatureCollection", "features": week}), E.FEED + "significant_week.geojson": json.dumps({"type": "FeatureCollection", "features": SIG if sig is None else sig})}
def pages(eid, detail, contours):
    out = {E.DETAIL.format(eid): json.dumps(detail)}
    found = E.parse_detail(detail)
    if found and contours is not None: out[found["url"]] = json.dumps(contours)
    return out
web = {E.FEED + "4.5_week.geojson": raw("4.5_week.geojson"), E.FEED + "significant_week.geojson": raw("significant_week.geojson")}
web.update(pages("us7000u6me", D57, C57)); web.update(pages("us6000uee5", D74, C74)); web.update(pages("ci41581136", D50, C50))
URL57, URL74, URL50 = (E.DETAIL.format(x) for x in ("us7000u6me", "us6000uee5", "ci41581136"))
MAP57, MAP74, MAP50 = (E.parse_detail(d)["url"] for d in (D57, D74, D50))
asked = []
def fake_fetch(url, body=None, **kw):
    asked.append(url)
    if isinstance(web.get(url), Exception): raise web[url]
    if url not in web: raise RuntimeError(f"{url} -> HTTP 404: not in the samples")
    return web[url].encode("utf-8")
http.fetch = fake_fetch
LIST_URLS = [E.FEED + "4.5_week.geojson", E.FEED + "significant_week.geojson"]
def snap(): return (db.q("SELECT * FROM earthquake_events ORDER BY 1"), db.q("SELECT * FROM earthquake_event_counties ORDER BY 1, 2"))
def stored(event_id): return (db.q("SELECT level, raw_level, magnitude, is_current, tie_rule, detail_seen, usgs_ids, title FROM earthquake_events WHERE event_id = ?", [event_id]) or [None])[0]
def ties(event_id): return [(r["fips"], r["km"], r["basis"]) for r in db.q("SELECT * FROM earthquake_event_counties WHERE event_id = ? ORDER BY km", [event_id])]
def alert_row(alert_id): return (db.q("SELECT status, level, severity, effective, expires, last_change FROM alerts WHERE alert_id = ?", [alert_id]) or [None])[0]
def hist(alert_id): return [(r["change"], r["level"], r["from_level"]) for r in db.q("SELECT * FROM alert_history WHERE alert_id = ? ORDER BY recorded_at", [alert_id])]
def summary(): return json.loads(db.get_meta("earthquakes:summary"))
def go(week, sig=None):
    """One pass on a rewritten week list; returns what poll() returns and the requests it made after the two lists."""
    web.update(lists(week, sig)); del asked[:]
    new = E.poll()
    return new, asked[2:]

os.rename(SHAPES, SHAPES + ".away")
try: E.poll(); said = None
except RuntimeError as e: said = str(e)
check("no county shapes file: the pass raises before asking for anything, and stores nothing", (said, asked, snap()),
      ("no county shapes file (the seed job's shapes step writes it), so an earthquake cannot be placed in a county", [], ([], [])))
os.rename(SHAPES + ".away", SHAPES)

line = E.seed()
check("the first pass: the two lists, then the event page and the contour file of the one earthquake kept", asked, LIST_URLS + [URL57, MAP57])
check("the summary line", line, "10 events read, 10 of them earthquakes; 1 in or near the United States: M 5.7 Rat Islands, Aleutian Islands, Alaska green (0 counties); "
      "0 tied to a county (1 by ShakeMap), 1 to none; 8 far from any county; 1 unresolved: M 5.6 - 244 km N of Saipan, Northern Mariana Islands: the county list holds no county there")
check("the figures of the pass", summary(), {"listed": 12, "read": 10, "earthquakes": 10, "other_types": [], "not_earthquakes": 0, "far": 8, "kept": 1, "tied": 0, "no_county": 1, "by_shakemap": 1,
                                          "shakemaps_read": 1, "shakemaps_kept": 0, "shakemaps_waiting": 0, "shakemaps_failed": 0, "unresolved": 1})
check("what did not resolve is kept, and there is no warning", (json.loads(db.get_meta("earthquakes:unresolved")), db.get_meta("earthquakes:poll_warning")),
      ({"count": 1, "examples": ["M 5.6 - 244 km N of Saipan, Northern Mariana Islands: the county list holds no county there"]}, ""))
check("counts beside the feed's status", E.counts(), {"current": 1, "tied": 0})
e = E.in_force()[0]
check("the row as a panel reads it", (e["event_id"], e["title"], e["level"], e["origin_time"], e["updated"], e["source"], e["is_current"], e["first_seen"], e["counties"], e["geometry"], e["tie_rule"], e["detail_seen"]),
      ("us7000u6me", "M 5.7 - Rat Islands, Aleutian Islands, Alaska", "green", "2026-12-16T21:13:02Z", "2026-12-19T21:23:09Z", "USGS Earthquake Hazards Program", True, "2026-12-20T18:05:00Z", [], None, "shakemap", 1797715389215))
check("with the ShakeMap as read", e["shakemap"], {"id": "urn:usgs-product:us:shakemap:us7000u6me:1797542238270", "version": "4", "max_mmi": 3.333, "mmi": None, "rings": [], "open": 0, "left_out": 0})
check("green and tied to no county: no alert", (E.evaluate(watch), A.evaluate_feed(E)), ([], {"new": [], "open": [], "ended": []}))
at(2026, 12, 20, 18, 10); del asked[:]; before = snap()
check("a second pass with nothing changed at the source asks for the two lists only", (E.poll(), asked, summary()["shakemaps_kept"], summary()["shakemaps_read"]), ([], LIST_URLS, 1, 0))
check("and changes only the time the rows were read", ([dict(x, fetched_at=None) for x in snap()[0]], snap()[1], str(snap()[0][0]["fetched_at"])), ([dict(x, fetched_at=None) for x in before[0]], before[1], "2026-12-20 18:10:00"))

# ---- the two earthquakes from the past-month list, put in the week list. Their entries, pages and contour files are real; that they are in the week list is not ----
at(2026, 12, 20, 18, 15)
new, more = go(WEEK + [F50, F74])
check("two new rows, the larger asked for first: a page and a contour file each", (new, more), (["us6000uee5", "ci41581136"], [URL74, MAP74, URL50, MAP50]))
check("the M 7.4: PAGER green, tied to Aleutians West by its ShakeMap", (stored("us6000uee5")["level"], stored("us6000uee5")["tie_rule"], ties("us6000uee5")), ("green", "shakemap", [("02016", 1096.2, E.HOME_NEAR)]))
check("the M 5.0: PAGER green, Los Angeles County", (stored("ci41581136")["level"], stored("ci41581136")["tie_rule"], ties("ci41581136"), stored("ci41581136")["usgs_ids"]),
      ("green", "shakemap", [("06037", 60.0, E.HOME_NEAR)], ",attp83au,ci41581136,ew1795887030,us6000ue4x,"))
check("in force: by level, then the largest first", [(x["event_id"], x["level"]) for x in E.in_force()], [("us6000uee5", "green"), ("us7000u6me", "green"), ("ci41581136", "green")])
check("by county", ([x["event_id"] for x in E.in_force(fips="06037")], [x["event_id"] for x in E.in_force(fips="02016")], E.in_force(fips="06059"), E.in_force(min_level="yellow"), E.counts()),
      (["ci41581136"], ["us6000uee5"], [], [], {"current": 3, "tied": 2}))
check("both real earthquakes were green: no alert", A.evaluate_feed(E), {"new": [], "open": [], "ended": []})

# ---- alerts. NOT real: the M 5.0's entry with its PAGER level rewritten to yellow, then orange, then back to green ----
db.w("INSERT INTO sites VALUES ('sub:CA:el-segundo', 'subaward_town', 'El Segundo', 'CA', '06037', -118.4165, 33.9192, 'made up for this test', 'town')")
db.w("INSERT INTO site_figures VALUES ('sub:CA:el-segundo', 'subaward_usd', 2.75e9, 'USD', 'FY2024 to FY2026', 'made up for this test')")
at(2026, 12, 20, 18, 20)
new, more = go(WEEK + [rewrite(F50, alert="yellow", updated=1797788440895 + 1000), F74])
check("a new PAGER level is not a new row; the event changed at the source, so its page is read again, and the ShakeMap being the same one its contour file is not", (new, more, stored("ci41581136")["level"], summary()["shakemaps_kept"]), ([], [URL50], "yellow", 3))
recs = E.evaluate(watch)
check("one alert record", [x["alert_id"] for x in recs], ["earthquakes:ci41581136"])
r = recs[0]
check("the record's keys", sorted(r), ["alert_id", "counties", "detail", "effective", "event", "expires", "geometry", "headline", "keep_onset", "kind", "lat", "level", "lon", "severity", "source"])
check("the record", (r["kind"], r["event"], r["level"], r["severity"], r["effective"], r["expires"], r["source"], r["counties"], r["lon"], r["lat"], r["geometry"], r["keep_onset"]),
      ("earthquake", "M 5.0 earthquake, 5 km SW of Manhattan Beach, CA", "yellow", "PAGER yellow", "2026-11-28T17:30:29Z", None, "USGS Earthquake Hazards Program", {"06037": None}, -118.4598, 33.8572, None, False))
check("its headline", r["headline"], "M 5.0 - 5 km SW of Manhattan Beach, CA. Depth 13 km. PAGER alert level yellow. ShakeMap maximum intensity VI. "
      "USGS links a tsunami message for this earthquake, which does not say there is a tsunami; see tsunami.gov.")
d = r["detail"]
check("its detail: a name for the point, the county, the distance and why, the event's page", (d["origin_name"], d["hazard"], d["event_id"], d["home_county"], d["km"], d["basis"], d["counties_tied"], d["tie_rule"], d["reach_km"], d["url"], d["areas"], d["updated"]),
      ("the M 5.0 epicentre", "earthquake", "ci41581136", "06037", {"06037": 60.0}, {"06037": E.HOME_NEAR}, 1, "shakemap", None, "https://earthquake.usgs.gov/earthquakes/eventpage/ci41581136", "5 km SW of Manhattan Beach, CA", "2026-12-20T17:40:41Z"))
check("and what the source says of the earthquake", (d["title"], d["place"], d["magnitude"], d["mag_type"], d["depth_km"], d["raw_level"], d["level_basis"], d["max_mmi"], d["max_intensity"], d["felt"], d["tsunami_flag"], d["review"], d["current_until"], d["shakemap_id"], d["shaking_mmi"]),
      ("M 5.0 - 5 km SW of Manhattan Beach, CA", "5 km SW of Manhattan Beach, CA", 5.01, "mw", 12.82, "yellow", "PAGER", 5.87, "VI", 29161, True, "reviewed", "2026-12-05T17:30:29Z", "urn:usgs-product:ci:shakemap:41581136ci:1796072577822", None))
check("and a ready sentence saying how the county is tied", d["counties_note"], "The ShakeMap estimates intensity under VI everywhere, so the only county is the one the epicentre is in or beside. "
      "Distances are from the epicentre to each county's centre: Los Angeles, CA 60 km (the epicentre is within 25 km of this county's outline).")
check("no record when the county is not watched", E.evaluate({"06059": 5.4e9}), [])
check("stored by the alert code", A.evaluate_feed(E), {"new": ["earthquakes:ci41581136"], "open": ["earthquakes:ci41581136"], "ended": []})
al = next(x for x in A.current("all") if x["alert_id"] == "earthquakes:ci41581136")
check("the alert as the dashboard reads it: it began three weeks ago, so it is found already running", (al["kind"], al["level"], al["severity"], [c["fips"] for c in al["counties"]], al["dollars_at_risk"], al["began"], al["found_running"], al["detail"]["origin_name"]),
      ("earthquake", "yellow", "PAGER yellow", ["06037"], 3.8e10, "2026-11-28T17:30:29Z", True, "the M 5.0 epicentre"))
# El Segundo (33.9192 N, 118.4165 W) is 8 km from the epicentre
check("the list of sites names the distance from the epicentre", [(s["name"], s["km"], s["basis"]) for s in al.get("near") or []], [("El Segundo", 8, "8 km from the M 5.0 epicentre")])
at(2026, 12, 20, 18, 25)
go(WEEK + [rewrite(F50, alert="orange", updated=1797788440895 + 2000), F74])
check("raised to orange: the same alert, not a new one", (A.evaluate_feed(E), alert_row("earthquakes:ci41581136")["level"], alert_row("earthquakes:ci41581136")["severity"], alert_row("earthquakes:ci41581136")["last_change"], hist("earthquakes:ci41581136")),
      ({"new": [], "open": ["earthquakes:ci41581136"], "ended": []}, "orange", "PAGER orange", "raised", [("opened", "yellow", None), ("raised", "orange", "yellow")]))
at(2026, 12, 20, 18, 30)
G50 = rewrite(F50, updated=1797788440895 + 3000)       # the entry as it is in the list, PAGER green, with a later update time
go(WEEK + [G50, F74])
check("back to green: under the level that alerts, so the alert ends; the row is still current and shown", (A.evaluate_feed(E), stored("ci41581136")["level"], stored("ci41581136")["is_current"], alert_row("earthquakes:ci41581136")["status"]),
      ({"new": [], "open": [], "ended": ["earthquakes:ci41581136"]}, "green", True, "ENDED"))

# ---- the ShakeMap area on an alert. The M 7.4's ShakeMap is real; NOT real: its PAGER level rewritten to orange ----
at(2026, 12, 20, 18, 35)
new, more = go(WEEK + [G50, rewrite(F74, alert="orange", updated=1797674499965 + 1000)])
res = A.evaluate_feed(E)
check("an orange M 7.4 beside Aleutians West: one alert", (new, more, res), ([], [URL74], {"new": ["earthquakes:us6000uee5"], "open": ["earthquakes:us6000uee5"], "ended": []}))
al = next(x for x in A.current("all") if x["alert_id"] == "earthquakes:us6000uee5")
check("the alert", (al["event"], al["level"], al["severity"], al["effective"], al["lon"], al["lat"], [c["fips"] for c in al["counties"]], al["dollars_at_risk"]),
      ("M 7.4 earthquake, 295 km ESE of Attu Station, Alaska", "orange", "PAGER orange", "2026-11-30T03:07:41Z", 177.1494, 51.7693, ["02016"], 1.3e8))
check("its area is the ShakeMap's line of intensity VI", (al["geometry"]["type"], len(al["geometry"]["features"]), al["geometry"]["features"][0]["properties"]["what"], len(al["geometry"]["features"][0]["geometry"]["coordinates"][0])),
      ("FeatureCollection", 1, "ShakeMap estimated intensity VI or more", 36))
d = al["detail"]
check("its detail", (d["tie_rule"], d["shaking_mmi"], d["shakemap_id"], d["km"], d["basis"], d["max_intensity"], d["depth_km"], d["felt"], d["current_until"]),
      ("shakemap", 6.0, "urn:usgs-product:us:shakemap:us6000uee5:1796094657477", {"02016": 1096.2}, {"02016": E.HOME_NEAR}, "VIII", 10, 29, "2026-12-07T03:07:41Z"))
check("and its sentence on the counties", d["counties_note"], "Counties are the one the epicentre is in and those whose shape meets the area where the ShakeMap estimates intensity VI or more. "
      "Distances are from the epicentre to each county's centre: Aleutians West, AK 1096 km (the epicentre is within 25 km of this county's outline).")

# ---- before PAGER has spoken. NOT real: the M 7.4's entry with no PAGER level and no ShakeMap yet, as in its first minutes, then with both ----
at(2026, 12, 20, 18, 40)
early = rewrite(F74, alert=None, mmi=None, types=",origin,phase-data,", updated=1797674499965 + 2000)
new, more = go(WEEK + [G50, early])
x = E.in_force(fips="02016")[0]
check("no PAGER level at magnitude 7.4: yellow as a stand-in, and the row says where the level comes from", (more, x["level"], x["raw_level"], x["level_basis"]), ([], "yellow", None, "magnitude 6.5 or more with no PAGER level yet"))
check("its headline says so", x["headline"], "M 7.4 - 295 km ESE of Attu Station, Alaska. Depth 10 km. No PAGER alert level yet; shown at yellow for its magnitude. "
      "USGS links a tsunami message for this earthquake, which does not say there is a tsunami; see tsunami.gov.")
check("the alert is lowered from orange to yellow, with no source word", (A.evaluate_feed(E)["open"], alert_row("earthquakes:us6000uee5")["level"], alert_row("earthquakes:us6000uee5")["severity"], hist("earthquakes:us6000uee5")[-1]),
      (["earthquakes:us6000uee5"], "yellow", None, ("lowered", "yellow", "orange")))
at(2026, 12, 20, 18, 45)
G74 = rewrite(F74, updated=1797674499965 + 3000)       # the entry as it is in the list, PAGER green, with a later update time
new, more = go(WEEK + [G50, G74])
check("with a ShakeMap among its products again, its page and its contour file are read afresh", more, [URL74, MAP74])
check("PAGER says green: the alert ends", (A.evaluate_feed(E)["ended"], stored("us6000uee5")["level"]), (["earthquakes:us6000uee5"], "green"))

# ---- tied by distance until there is a ShakeMap. NOT real: the M 5.0's entry rewritten to magnitude 6.6 with no ShakeMap and no PAGER level, then with a ShakeMap whose contour values are raised by 3.5 ----
at(2026, 12, 20, 18, 50)
big = rewrite(F50, mag=6.6, alert=None, mmi=None, types=",origin,phase-data,", updated=1797788440895 + 4000)
new, more = go(WEEK + [big, G74])
check("no ShakeMap among its products: no page is asked for, and the counties are those within 150 km", (more, stored("ci41581136")["tie_rule"], [(f, k) for f, k, _ in ties("ci41581136")], stored("ci41581136")["title"]),
      ([], "distance", [("06037", 60.0), ("06059", 66.8), ("06111", 89.0)], "M 6.6 - 5 km SW of Manhattan Beach, CA"))
res = A.evaluate_feed(E)
check("magnitude 6.6 with no PAGER level: the alert comes back at yellow over three watched counties", (res["open"], alert_row("earthquakes:ci41581136")["level"], hist("earthquakes:ci41581136")[-1], db.q("SELECT fips FROM alert_counties WHERE alert_id = 'earthquakes:ci41581136' ORDER BY 1")),
      (["earthquakes:ci41581136"], "yellow", ("reopened", "yellow", None), [{"fips": "06037"}, {"fips": "06059"}, {"fips": "06111"}]))
d = next(x for x in E.evaluate(watch) if x["alert_id"] == "earthquakes:ci41581136")["detail"]
check("its detail says the counties are a guess from the magnitude", (d["tie_rule"], d["reach_km"], d["basis"]["06059"], d["km"], d["counties_note"]),
      ("distance", 150, CENTRE.format(150), {"06037": 60.0, "06059": 66.8, "06111": 89.0},
       "No ShakeMap could be used yet, so counties are the one the epicentre is in and those whose centre is within 150 km of it, a guess from the magnitude alone. "
       "Distances are from the epicentre to each county's centre: Los Angeles, CA 60 km (the epicentre is within 25 km of this county's outline); "
       "Orange, CA 67 km (county centre within 150 km of the epicentre); Ventura, CA 89 km (county centre within 150 km of the epicentre)."))
at(2026, 12, 20, 18, 55)
newmap = copy.deepcopy(D50); m0 = newmap["properties"]["products"]["shakemap"][0]
m0["id"] = "urn:usgs-product:ci:shakemap:41581136ci:1797790000000"; m0["properties"]["version"] = "2"; m0["properties"]["maxmmi"] = "9.37"
m0["contents"][E.CONTOURS]["url"] = E.HOST + "pdl/products/urn:usgs-product:ci:shakemap:41581136ci:1797790000000/contents/download/cont_mmi.json"
web.update(pages("ci41581136", newmap, raised(3.5))); MAP50B = m0["contents"][E.CONTOURS]["url"]
big2 = rewrite(F50, mag=6.6, alert="orange", mmi=9.37, updated=1797788440895 + 5000)
new, more = go(WEEK + [big2, G74])
check("a new ShakeMap: its page and its contour file are read", (more, summary()["shakemaps_read"], summary()["shakemaps_kept"]), ([URL50, MAP50B], 1, 2))
x = E.in_force(fips="06037")[0]
check("the counties are now the ShakeMap's: Los Angeles, and Orange and Ventura because the area reaches them", (x["tie_rule"], [(c["fips"], c["km"], c["basis"]) for c in x["counties"]], x["shakemap"]["version"], x["shakemap"]["open"], x["shakemap"]["left_out"]),
      ("shakemap", [("06037", 60.0, E.HOME_NEAR), ("06059", 66.8, E.SHAKEN), ("06111", 89.0, E.SHAKEN)], "2", 1, 7))
A.evaluate_feed(E)
al = next(a for a in A.current("all") if a["alert_id"] == "earthquakes:ci41581136")
check("the alert: orange from PAGER, with the area", (al["level"], al["severity"], hist("earthquakes:ci41581136")[-1], len(al["geometry"]["features"]), al["detail"]["shaking_mmi"], al["detail"]["max_intensity"]), ("orange", "PAGER orange", ("raised", "orange", "yellow"), 1, 6.0, "IX"))
check("its sentence says part of the area runs off the map", al["detail"]["counties_note"][:178],
      "Counties are the one the epicentre is in and those whose shape meets the area where the ShakeMap estimates intensity VI or more, part of which runs off the ShakeMap's edge and is")
# El Segundo is inside the made-up area
check("a site inside the area is listed as inside it", [(s["name"], s["inside"]) for s in al.get("near") or []], [("El Segundo", True)])
at(2026, 12, 20, 19, 0)
new, more = go(WEEK + [big2, G74])
check("nothing changed at the source: no page asked for", (new, more), ([], []))
new, more = go(WEEK + [rewrite(big2, felt=30000, updated=1797788440895 + 6000), G74])
check("the event changed (more felt reports) and the ShakeMap did not: the page only", (more, E.in_force(fips="06037")[0]["felt"], E.in_force(fips="06037")[0]["shakemap"]["version"]), ([URL50], 30000, "2"))

# ---- the event's id changes. NOT real: the same entry under its other id, us6000ue4x, which the list already names among its ids ----
at(2026, 12, 20, 19, 5)
renamed = rewrite(big2, felt=30000, updated=1797788440895 + 7000); renamed["id"] = "us6000ue4x"
web[E.DETAIL.format("us6000ue4x")] = web[URL50]
new, more = go(WEEK + [renamed, G74])
check("the row keeps its first id, and the page is asked for under the new one", (new, more, sorted(x["event_id"] for x in E.in_force()), A.evaluate_feed(E)), ([], [E.DETAIL.format("us6000ue4x")], ["ci41581136", "us6000uee5", "us7000u6me"],
      {"new": [], "open": ["earthquakes:ci41581136"], "ended": []}))

# ---- a failed fetch leaves what was stored as it was ----
at(2026, 12, 20, 19, 10); before = snap(); open_before = db.q("SELECT * FROM alerts ORDER BY 1")
def fails_with(url, answer):
    keep = web[url]; web[url] = answer
    try: E.poll(); said = None
    except Exception as e: said = f"{type(e).__name__}: {e}"
    web[url] = keep
    return said
check("the first list fails: the pass raises, for the server to record", fails_with(LIST_URLS[0], RuntimeError("https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_week.geojson -> HTTP 503: busy")),
      "RuntimeError: https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_week.geojson -> HTTP 503: busy")
check("every row and every county as before, and the alert open", (snap(), db.q("SELECT * FROM alerts ORDER BY 1")), (before, open_before))
check("the second list fails: the same, though the first was read", (fails_with(LIST_URLS[1], RuntimeError("significant_week -> timed out")), snap() == before), ("RuntimeError: significant_week -> timed out", True))
check("a reply that is not JSON is a failure, not an empty list", (fails_with(LIST_URLS[0], "<html>busy</html>")[:16], snap() == before), ("JSONDecodeError:", True))
check("nor is a reply of the wrong shape", (fails_with(LIST_URLS[0], "[]"), fails_with(LIST_URLS[1], '{"features": null}'), snap() == before),
      ("RuntimeError: the 4.5_week reply is not a list of earthquakes", "RuntimeError: the significant_week reply is not a list of earthquakes", True))
# a ShakeMap that cannot be read is a part failure
at(2026, 12, 20, 19, 15)
again = rewrite(renamed, updated=1797788440895 + 8000); again["id"] = "ci41581136"
keep = web[URL50]; web[URL50] = RuntimeError("detail -> HTTP 500")
new, more = go(WEEK + [again, G74])
x = E.in_force(fips="06037")[0]
check("the event's page fails: the pass goes on, the row keeps its ShakeMap and its counties", (more, x["tie_rule"], [c["fips"] for c in x["counties"]], x["shakemap"]["version"], summary()["shakemaps_failed"]), ([URL50], "shakemap", ["06037", "06059", "06111"], "2", 1))
check("and the pass says so", db.get_meta("earthquakes:poll_warning"), "1 ShakeMap not read, so the earthquake keeps the one it had or is tied by distance: M 6.6 - 5 km SW of Manhattan Beach, CA: RuntimeError: detail -> HTTP 500")
check("the alert stays as it was", (A.evaluate_feed(E), alert_row("earthquakes:ci41581136")["level"]), ({"new": [], "open": ["earthquakes:ci41581136"], "ended": []}, "orange"))
new, more = go(WEEK + [again, G74])
check("the next pass asks for the page again", (more, db.get_meta("earthquakes:poll_warning")), ([URL50], "1 ShakeMap not read, so the earthquake keeps the one it had or is tied by distance: M 6.6 - 5 km SW of Manhattan Beach, CA: RuntimeError: detail -> HTTP 500"))
web[URL50] = keep
new, more = go(WEEK + [again, G74])
check("it answers again: the warning clears", (more, db.get_meta("earthquakes:poll_warning")), ([URL50], ""))
# a contour file that is not one
at(2026, 12, 20, 19, 20)
third = copy.deepcopy(newmap); third["properties"]["products"]["shakemap"][0]["id"] = "urn:usgs-product:ci:shakemap:41581136ci:1797800000000"
third["properties"]["products"]["shakemap"][0]["contents"][E.CONTOURS]["url"] = E.HOST + "pdl/products/third/cont_mmi.json"
web[URL50] = json.dumps(third); web[E.HOST + "pdl/products/third/cont_mmi.json"] = '{"features": [{"properties": {"value": "strong"}, "geometry": {"type": "LineString", "coordinates": [[0, 0], [1, 1]]}}]}'
new, more = go(WEEK + [rewrite(again, updated=1797788440895 + 9000), G74])
check("a newer ShakeMap whose contour file cannot be read: the row keeps the one it had", (more, E.in_force(fips="06037")[0]["shakemap"]["version"], E.in_force(fips="06037")[0]["shakemap"]["id"][-13:], db.get_meta("earthquakes:poll_warning")[:142]),
      ([URL50, E.HOST + "pdl/products/third/cont_mmi.json"], "2", "1797790000000", "1 ShakeMap not read, so the earthquake keeps the one it had or is tied by distance: M 6.6 - 5 km SW of Manhattan Beach, CA: ValueError: not a "))
web[URL50] = keep

# ---- no more event pages in one pass than MAX_SHAKEMAPS. NOT real: both earthquakes changed at once, and the limit set to one ----
at(2026, 12, 20, 19, 25); limit = E.MAX_SHAKEMAPS; E.MAX_SHAKEMAPS = 1
new, more = go(WEEK + [rewrite(again, updated=1797788440895 + 10000), rewrite(G74, updated=1797674499965 + 4000)])
check("with room for one page the larger earthquake is asked for; the other waits and keeps what it had", (more, summary()["shakemaps_waiting"], E.in_force(fips="06037")[0]["tie_rule"]), ([URL74], 1, "shakemap"))
E.MAX_SHAKEMAPS = limit
new, more = go(WEEK + [rewrite(again, updated=1797788440895 + 10000), rewrite(G74, updated=1797674499965 + 4000)])
check("and is asked for on the next pass", (more, summary()["shakemaps_waiting"]), ([URL50], 0))

# ---- an earthquake that leaves the lists is no longer current ----
at(2026, 12, 20, 19, 30)
new, more = go(WEEK + [G74])
check("the M 6.6 is no longer listed: its row stays and is not current, and its alert ends", (stored("ci41581136")["is_current"], stored("ci41581136")["magnitude"], E.counts(), A.evaluate_feed(E)),
      (False, 6.6, {"current": 2, "tied": 1}, {"new": [], "open": [], "ended": ["earthquakes:ci41581136"]}))
check("its counties are kept with the row", [f for f, _, _ in ties("ci41581136")], ["06037", "06059", "06111"])
new, more = go([], [])
check("two empty lists that answer are taken at their word: nothing is current", (new, E.counts(), E.in_force(), db.q("SELECT count(*) n FROM earthquake_events")[0]["n"], summary()["read"]), ([], {"current": 0, "tied": 0}, [], 3, 0))

print(f"earthquakes: {n_checks} checks, FAILED " + ", ".join(fails) if fails else f"earthquakes: all {n_checks} checks passed")
sys.exit(1 if fails else 0)
