"""Offline check of the cyclones feed: reading the National Hurricane Center's list of storms and its forecast files
(shapefiles in a zip), building an advisory, which counties the cone and the wind radii reach and when, the level,
the alert records, a later advisory arriving as the same alert, the window of hours, and a failed fetch leaving what
was stored as it was.
Run:  .venv/bin/python tools/test_cyclones.py      (no network; uses a throwaway data folder with a made-up database)

No storm had a forecast when this was written (2026-12-20), so the forecast is tested on past advisories. The Center
keeps every past advisory's files at the address a live one has, and these were fetched from it on 2026-12-20 through
the feed's own functions. The samples under tests/fixtures/cyclones/:
  CurrentStorms_2026-12-20.json  the list as it was that day, whole: no storm
  CurrentStorms_sample.json      2 of the 4 entries of the Center's own sample of the list
                                 (https://www.nhc.noaa.gov/productexamples/NHC_JSON_Sample.json, of 22 August 2023), each
                                 entry whole: Tropical Storm Franklin, and Hilary on its last advisory with no forecast files
  al092024_5day_010.zip          Hurricane Helene, advisory 10 (25 September 2024 21:00 UTC): the Center's zip with the files
  al092024_fcst_010.zip          the feed does not read taken out (20 and 10 members down to 3 and 1). The members kept are byte for byte.
  <storm>_<advisory>.json        eleven more advisories, each as read_zip() gave them for the Center's two zips: the forecast
                                 positions and the wind radii as they are in the files (the columns the feed reads), and the
                                 cone thinned by the feed (1,000 to 2,500 vertices down to 60 to 200) and rounded to four places.
                                 Helene 1, 6, 10A, 14, 15, 16; Ian 23 (2022); Milton 19 (2024); Beryl 39 (2024); Hone 10
                                 (2024, Central Pacific); Hilary 14 (2023, East Pacific).
For those eleven the test builds a zip again from the values (make_zip below), so the feed's reader runs on every one;
only Helene's advisory 10 is read from the Center's own bytes.

What is NOT real, and each place says so:
  - every list with a storm in it: the list holds only the present, so the entries that pointed at these advisories are
    gone. Franklin's entry from the Center's sample is rewritten to name the storm, the advisory, its issue time and
    its files. What an entry looks like for a storm near land has not been seen.
  - two storms in one list (Milton with Hone, which were seven weeks apart);
  - a forecast across the 180th meridian (Hone's moved 25.5 degrees west), a list entry with another basin's id, a
    link to another host, a track of two positions made up to show how radii are read between positions;
  - a file that fails or is not a zip, a list that fails, and a pass with room for one storm;
  - the dollar figures; the two sites are real towns at their real positions with made-up figures.
The county centres are the ones the seed job stores.

Checked apart from the code, on the Center's whole cone and not the thinned one: which centres the cone holds, by a
winding-number test; distances by the spherical law of cosines (the code uses the haversine form); the closest
approach by walking the forecast track minute by minute, which agrees with the code to 0.1 km, and in time to 2
minutes for a county within 100 km of the track and 15 minutes for one 500 km off; the quadrant a county lies in
from the signs of the differences in latitude and longitude. The comments marked "apart from the code" give those
figures. Whether a centre is within a radius between two forecast positions was not worked out apart from the code,
except on the made-up track; nor was how far a forecast moved between two advisories (shift).
Requests are answered from the samples by replacing dibwatch.http.fetch; the clock is moved by replacing config.utcnow."""
import atexit, copy, datetime, io, json, math, os, shutil, struct, sys, tempfile, zipfile
tmp = tempfile.mkdtemp(prefix="dib-cyclones-"); atexit.register(shutil.rmtree, tmp, ignore_errors=True)
os.environ["DIB_DATA"] = tmp                      # before any dibwatch import: config reads it once
os.environ["DIB_ENV_FILE"] = os.path.join(tmp, "no-such.env")     # so a settings file beside the code cannot change the outcome
for k in ("DIB_DB", "DIB_USERS_DB", "DIB_ONGOING_DAYS", "DIB_LATE_DAYS"): os.environ.pop(k, None)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from dibwatch import alerts as A, config as C, db, geo, http
from dibwatch.feeds import discover, cyclones as Cy

fails = []; n_checks = 0
def check(what, got, want=True):
    global n_checks
    n_checks += 1
    if got != want: fails.append(what); print(f"FAIL {what}: got {got!r}, want {want!r}")
def raw(name):
    with open(os.path.join(ROOT, "tests", "fixtures", "cyclones", name), "rb") as f: return f.read()
def doc(name): return json.loads(raw(name).decode("utf-8"))
T = datetime.datetime
clock = [T(2022, 9, 28, 12, 0, 0)]
C.utcnow = lambda: clock[0]
def at(*a): clock[0] = T(*a)

# ---- the Center's zips, built again from the values read_zip() gave for them ----
def dbf(rows, fields):
    width = {k: max([len(str(r.get(k) or "")) for r in rows] + [1]) for k in fields}
    out = struct.pack("<4BIHH20x", 3, 124, 1, 1, len(rows), 32 + 32 * len(fields) + 1, 1 + sum(width.values()))
    for k in fields: out += k.encode().ljust(11, b"\0") + b"C" + b"\0" * 4 + bytes([width[k]]) + b"\0" * 15
    return out + b"\r" + b"".join(b" " + b"".join(str(r.get(k) or "").ljust(width[k]).encode("latin-1") for k in fields) for r in rows) + b"\x1a"
def shp(records):
    body = b""
    for n, rings in enumerate(records, 1):
        pts = [p for r in rings for p in r]; xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
        rec = (struct.pack("<i4d2i", 5, min(xs), min(ys), max(xs), max(ys), len(rings), len(pts)) + struct.pack(f"<{len(rings)}i", *[sum(len(r) for r in rings[:i]) for i in range(len(rings))])
               + b"".join(struct.pack("<2d", *p) for p in pts))
        body += struct.pack(">2i", n, len(rec) // 2) + rec
    return struct.pack(">7i", 9994, 0, 0, 0, 0, 0, (100 + len(body)) // 2) + struct.pack("<2i8d", 1000, 5, *[0.0] * 8) + body
def make_zip(d, stem):
    """A zip laid out as the Center's: <stem>_5day_pts.dbf, <stem>_5day_pgn.shp and .dbf, <stem>_forecastradii.dbf, whichever the values hold."""
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        if d.get("points"): z.writestr(f"{stem}_5day_pts.dbf", dbf(d["points"], Cy.POINT_FIELDS))
        if d.get("cones"):
            z.writestr(f"{stem}_5day_pgn.dbf", dbf(d["cones"], ("FCSTPRD", "ADVISNUM"))); z.writestr(f"{stem}_5day_pgn.shp", shp([c["rings"] for c in d["cones"]]))
        if d.get("radii"): z.writestr(f"{stem}_forecastradii.dbf", dbf(d["radii"], Cy.RADII_FIELDS))
    return b.getvalue()
EMPTY = {"points": [], "cones": [], "radii": []}
def files(storm, number):
    """(track and cone, wind radii) of one saved advisory, as read_zip() gives them."""
    d = doc(f"{storm}_{number}.json")
    return dict(EMPTY, **d["five"]), dict(EMPTY, **d["fcst"])

# ---- a made-up database: 22 counties at their real centres; 16 hold enough spending to be watched ----
db.connect()
db.w("CREATE TABLE counties (fips VARCHAR, name VARCHAR, state VARCHAR, lon DOUBLE, lat DOUBLE)")
db.w("""INSERT INTO counties VALUES ('12123','Taylor','FL',-83.6029,30.0471), ('12073','Leon','FL',-84.2775,30.4574), ('12095','Orange','FL',-81.3232,28.5137), ('12009','Brevard','FL',-80.7318,28.2933),
        ('12057','Hillsborough','FL',-82.3084,27.9291), ('12031','Duval','FL',-81.6703,30.3327), ('12103','Pinellas','FL',-82.7318,27.9294), ('12071','Lee','FL',-81.8203,26.5791),
        ('12086','Miami-Dade','FL',-80.5618,25.6164), ('13067','Cobb','GA',-84.5766,33.9417), ('13121','Fulton','GA',-84.4675,33.7895), ('13153','Houston','GA',-83.6661,32.4599),
        ('01089','Madison','AL',-86.5508,34.7637), ('21067','Fayette','KY',-84.4586,38.0428), ('28059','Jackson','MS',-88.6374,30.5441), ('48201','Harris','TX',-95.3925,29.8567),
        ('48157','Fort Bend','TX',-95.7685,29.5274), ('48167','Galveston','TX',-95.0463,29.3994), ('06073','San Diego','CA',-116.7356,33.0336), ('06065','Riverside','CA',-115.9954,33.7435),
        ('06037','Los Angeles','CA',-118.2174,34.3583), ('15001','Hawaii','HI',-155.5209,19.6014)""")
db.w("CREATE TABLE county_spend (sector VARCHAR, fips VARCHAR, usa_name VARCHAR, amount DOUBLE, share DOUBLE, rank INTEGER)")
db.w("INSERT INTO county_spend VALUES ('aero','01089','MADISON',2.0e10,0.2,1), ('aero','12095','ORANGE',1.0e10,0.1,2)")
db.w("""INSERT INTO all_spend VALUES ('all','06037','LOS ANGELES',3.8e10,0.05,1), ('all','06073','SAN DIEGO',3.6e10,0.05,2), ('all','01089','MADISON',2.9e10,0.04,3), ('all','12095','ORANGE',2.2e10,0.03,4),
        ('all','12009','BREVARD',1.7e10,0.02,5), ('all','12031','DUVAL',8.6e9,0.01,6), ('all','48201','HARRIS',7.2e9,0.01,7), ('all','12057','HILLSBOROUGH',7.0e9,0.01,8), ('all','13067','COBB',6.2e9,0.01,9),
        ('all','12103','PINELLAS',3.2e9,0.01,10), ('all','13153','HOUSTON',3.0e9,0.01,11), ('all','21067','FAYETTE',2.8e9,0.01,12), ('all','48157','FORT BEND',3.1e8,0.001,13), ('all','12073','LEON',9.0e7,0.001,14),
        ('all','15001','HAWAII',6.0e7,0.001,15), ('all','12123','TAYLOR',3.0e7,0.001,16), ('all','12071','LEE',1.0e7,0.0001,17)""")
watch = {**A.monitored("all"), **A.monitored()}
check("watched: sixteen counties; Lee is under the floor; Fulton, Miami-Dade, Jackson, Galveston and Riverside hold nothing", sorted(watch),
      ["01089", "06037", "06073", "12009", "12031", "12057", "12073", "12095", "12103", "12123", "13067", "13153", "15001", "21067", "48157", "48201"])
CENTRES = Cy._centres()
check("the feed is found by name, with what the server needs", [(m.NAME, m.LABEL, m.ORDER, m.POLL_SECONDS, m.ALERT_KIND, m.ALERT_MIN_LEVEL) for m in discover() if m.NAME == "cyclones"],
      [("cyclones", "Tropical cyclone forecasts", 240, 1800, "cyclone", "yellow")])
check("it has what a live feed has", [callable(getattr(Cy, f, None)) for f in ("poll", "seed", "evaluate", "counts", "in_force")], [True] * 5)

# ---- the list: parsing ----
TODAY, SAMPLE = doc("CurrentStorms_2026-12-20.json"), doc("CurrentStorms_sample.json")
check("the list of 2026-12-20: no storm", (TODAY, Cy.parse_list(TODAY)), ({"activeStorms": []}, []))
s = {r["storm_id"]: r for r in Cy.parse_list(SAMPLE)}
check("the Center's sample: two storms", sorted(s), ["al082023", "ep092023"])
f = s["al082023"]
check("Tropical Storm Franklin as the list gives it", (f["basin"], f["name"], f["storm_type"], f["title"], f["lon"], f["lat"], f["wind_kt"], f["pressure_mb"], f["updated"], f["url"]),
      ("al", "Franklin", "TS", "Tropical Storm Franklin", -70.2, 14.5, 45.0, 1002.0, "2023-08-22T03:00:00Z", "https://www.nhc.noaa.gov/graphics_at3.shtml"))
check("its newest advisory and that advisory's two files", (f["advisory"], f["issued"], f["five_url"], f["radii_url"]),
      ("6", "2023-08-22T03:00:00Z", "https://www.nhc.noaa.gov/gis/forecast/archive/al082023_5day_006.zip", "https://www.nhc.noaa.gov/gis/forecast/archive/al082023_fcst_006.zip"))
h = s["ep092023"]
check("Hilary on its last advisory: listed, with no forecast files", (h["title"], h["storm_type"], h["wind_kt"], h["advisory"], h["issued"], h["five_url"], h["radii_url"], h["url"]),
      ("Post-Tropical Cyclone Hilary", "PTC", 25.0, None, None, None, None, "https://www.nhc.noaa.gov/graphics_ep4.shtml"))
check("advisory numbers as text", [Cy.advisory_number(x) for x in ("010", "010A", "7", "10.0", "1b", "", None, "ten")], ["10", "10A", "7", "10", "1B", None, None, None])
FRANKLIN = next(e for e in SAMPLE["activeStorms"] if e["id"] == "al082023")
def entry(storm, name, kind, number, issued, lon, lat, wind):
    """NOT real: Franklin's entry from the Center's sample, rewritten to name another storm, advisory and issue time and that advisory's files."""
    e = copy.deepcopy(FRANKLIN); stamp = issued.replace("Z", ".000Z"); five, fcst = Cy.past_urls(storm, number)
    e.update(id=storm, name=name, classification=kind, intensity=str(wind), latitudeNumeric=lat, longitudeNumeric=lon, lastUpdate=stamp)
    for v in e.values():
        if isinstance(v, dict) and "advNum" in v: v.update(advNum=f"{int(number.rstrip('A')):03d}{'A' if number.endswith('A') else ''}", issuance=stamp)
    e["trackCone"]["zipFile"] = e["forecastTrack"]["zipFile"] = five; e["forecastWindRadiiGIS"]["zipFile"] = e["initialWindExtent"]["zipFile"] = fcst
    return e
def listing(*entries): return json.dumps({"activeStorms": list(entries)})
left = []
other = [dict(FRANKLIN, id="wp012024", name="Ewiniar"), dict(FRANKLIN, id=None, name="Nameless"), "junk", entry("al092024", "Helene", "HU", "10A", "2024-09-26T00:00:00Z", -86.6, 23.0, 75)]
check("NOT real: an entry with another basin's id, with no id, or that is not an entry is left out and named; the rest are read", ([(r["storm_id"], r["advisory"], r["issued"]) for r in Cy.parse_list({"activeStorms": other}, left)], left),
      ([("al092024", "10A", "2024-09-26T00:00:00Z")], ["Ewiniar (wp012024): not an Atlantic, East Pacific or Central Pacific storm id", "Nameless (no id): not an Atlantic, East Pacific or Central Pacific storm id",
                                                        "? (no id): not an Atlantic, East Pacific or Central Pacific storm id"]))
check("where a past advisory's files stay", (Cy.past_urls("al092024", "10"), Cy.past_urls("cp012024", "10a")[0]),
      (("https://www.nhc.noaa.gov/gis/forecast/archive/al092024_5day_010.zip", "https://www.nhc.noaa.gov/gis/forecast/archive/al092024_fcst_010.zip"), "https://www.nhc.noaa.gov/gis/forecast/archive/cp012024_5day_010A.zip"))

# ---- the forecast files: Helene's advisory 10, from the Center's own bytes ----
Z5, ZR = raw("al092024_5day_010.zip"), raw("al092024_fcst_010.zip")
members = zipfile.ZipFile(io.BytesIO(Z5))
check("the members kept", (sorted(members.namelist()), zipfile.ZipFile(io.BytesIO(ZR)).namelist()),
      (["al092024-010_5day_pgn.dbf", "al092024-010_5day_pgn.shp", "al092024-010_5day_pts.dbf"], ["al092024_2024092521_forecastradii.dbf"]))
table = Cy.read_dbf(members.read("al092024-010_5day_pts.dbf"))
check("the forecast points table: 8 positions, 23 columns", (len(table), len(table[0]), table[0]["ADVDATE"], table[0]["FLDATELBL"], table[0]["TCDIR"]), (8, 23, "400 PM CDT Wed Sep 25 2024", "2024-09-25 1:00 PM Wed CDT", "355.0"))
whole = Cy.read_shp(members.read("al092024-010_5day_pgn.shp"))
check("the cone as the file has it: one polygon of one ring, 1,506 vertices, closed", ([len(parts) for parts in whole], len(whole[0][0]), whole[0][0][0] == whole[0][0][-1], whole[0][0][0]), ([1], 1506, True, [-86.70267, 22.25697]))
five, fcst = Cy.read_zip(Z5), Cy.read_zip(ZR)
check("what is read from the first zip: 8 positions and the cone, no radii", (len(five["points"]), len(five["cones"]), five["radii"], sorted(five["points"][0]) == sorted(Cy.POINT_FIELDS)), (8, 1, [], True))
check("the position at hour 0", five["points"][0], {"ADVDATE": "400 PM CDT Wed Sep 25 2024", "ADVISNUM": "10", "BASIN": "AL", "FCSTPRD": "120", "GUST": "90.0", "LAT": "22.5", "LON": "-86.6", "MAXWIND": "75.0",
                                                    "MSLP": "978.0", "SSNUM": "1.0", "STORMNAME": "Hurricane Helene", "STORMSRC": "Tropical Cyclone", "STORMTYPE": "HU", "TAU": "0", "TCDVLP": "Hurricane", "VALIDTIME": "25/1800"})
ring = five["cones"][0]["rings"][0]
check("the cone thinned: 121 of the 1,506 vertices, still closed, for 120 hours", (five["cones"][0]["FCSTPRD"], five["cones"][0]["ADVISNUM"], len(five["cones"][0]["rings"]), len(ring), ring[0] == ring[-1], ring[0]), ("120", "10", 1, 121, True, [-86.7027, 22.257]))
def off(p, line):
    """How far a point is from a line of vertices, in degrees (longitude at its width at that latitude)."""
    best = 9.0
    for (x0, y0), (x1, y1) in zip(line, line[1:]):
        k = math.cos(math.radians(p[1])); ax, ay, dx, dy = (p[0] - x0) * k, p[1] - y0, (x1 - x0) * k, y1 - y0
        g = 0.0 if dx == dy == 0 else max(0.0, min(1.0, (ax * dx + ay * dy) / (dx * dx + dy * dy)))
        best = min(best, ((ax - g * dx) ** 2 + (ay - g * dy) ** 2) ** 0.5)
    return best
check("no vertex left out is more than 0.005 degrees (half a kilometre) from the outline kept", max(off(p, ring) for p in whole[0][0]) <= 0.0051)
check("the box of the cone is the same: 91.1 W to 83.5 W, 22.2 N to 39.5 N", ([round(v, 1) for v in Cy._bbox(ring)], [round(v, 1) for v in Cy._bbox(whole[0][0])]), ([-91.1, 22.2, -83.5, 39.5], [-91.1, 22.2, -83.5, 39.5]))
check("what is read from the second zip: 13 radii rows", (len(fcst["radii"]), fcst["points"], fcst["cones"], fcst["radii"][0], fcst["radii"][12]),
      (13, [], [], {"RADII": "34.0", "STORMID": "al092024", "ADVNUM": "10", "VALIDTIME": "2024092521", "SYNOPTIME": "2024092518", "TAU": "0.0", "NE": "210.0", "SE": "300.0", "SW": "90.0", "NW": "120.0"},
       {"RADII": "34.0", "STORMID": "al092024", "ADVNUM": "10", "VALIDTIME": "2024092718", "SYNOPTIME": "2024092518", "TAU": "48.0", "NE": "50.0", "SE": "30.0", "SW": "0.0", "NW": "0.0"}))
def refused(data):
    try: Cy.read_zip(data); return None
    except ValueError as e: return str(e)[:45]
check("something that is not a zip, or a zip cut short, is refused", (refused(b"<html>busy</html>"), refused(Z5[:9000])), ("not a zip of forecast shapefiles: BadZipFile:",) * 2)
cut = io.BytesIO()
with zipfile.ZipFile(cut, "w") as z: z.writestr("x_5day_pts.dbf", members.read("al092024-010_5day_pts.dbf")[:3000])
check("a table shorter than it says is refused", refused(cut.getvalue()), "an attribute table shorter than it says")
nothing = io.BytesIO()
with zipfile.ZipFile(nothing, "w") as z: z.writestr("readme.txt", "no shapefiles here")
check("a zip with none of the files gives nothing, and nothing builds no advisory", (Cy.read_zip(nothing.getvalue()), Cy.build({"storm_id": "al092024"}, EMPTY, EMPTY)), (EMPTY, None))
check("thinning: a vertex on a straight side goes, a corner stays, the ends stay", Cy.thin([[0, 0], [1, 0.001], [2, 0], [2, 1], [2, 2], [1, 2.001], [0, 2], [0, 1], [0, 0]]), [[0, 0], [2, 0], [2, 2], [0, 2], [0, 0]])
check("a ring that runs anticlockwise is a hole and is left out; clockwise is kept", [len(Cy.read_zip(make_zip({"cones": [{"FCSTPRD": "120", "ADVISNUM": "1", "rings": rings}]}, "x"))["cones"][0]["rings"])
                                                                                    for rings in ([[[0, 0], [0, 2], [2, 2], [2, 0], [0, 0]], [[0.5, 0.5], [1.5, 0.5], [1.5, 1.5], [0.5, 1.5], [0.5, 0.5]]],)], [1])
NAMES = ["al092024_001", "al092024_006", "al092024_010A", "al092024_014", "al092024_015", "al092024_016", "al092022_023", "al142024_019", "al022024_039", "cp012024_010", "ep092023_014"]
same = []
for name in NAMES:
    a, b = files(*name.split("_"))
    same.append(Cy.read_zip(make_zip(a, name.replace("_", "-"))) == a and Cy.read_zip(make_zip(b, name)) == b)
check("the eleven saved advisories come back the same through a zip built from them", same, [True] * 11)
check("and so does Helene's advisory 10 from the Center's bytes", (Cy.read_zip(make_zip(five, "a")), Cy.read_zip(make_zip(fcst, "a"))), (five, fcst))

# ---- one advisory from the two files ----
H10 = Cy.build({"storm_id": "al092024", "advisory": "010", "issued": "2024-09-25T21:00:00Z"}, five, fcst)
check("Helene, advisory 10", (H10["storm_id"], H10["advisory"], H10["issued"], H10["synoptic"], H10["title"], H10["status"], H10["lon"], H10["lat"], H10["wind_kt"], H10["gust_kt"], H10["max_forecast_kt"], H10["forecast_hours"], H10["crosses_180"]),
      ("al092024", "10", "2024-09-25T21:00:00Z", "2024-09-25T18:00:00Z", "Hurricane Helene", "Hurricane", -86.6, 22.5, 75.0, 90.0, 115.0, 93.0, False))
# the forecast advisory's own text: 22.5N 86.6W AT 25/2100Z; 26/0600Z 24.1N 86.2W 95 KT; 26/1800Z 27.4N 85.2W 115 KT; 27/0600Z 32.1N 84.6W 70 KT INLAND; 27/1800Z 36.1N 86.0W 35 KT POST-TROP
check("its positions: at issue time, then 12-hourly from the forecast's own hour (18:00), which is 9, 21, 33 ... hours after issue", [(p["valid_time"], p["kind"], p["tau_hours"], p["lon"], p["lat"], p["wind_kt"], p["status"]) for p in H10["points"]],
      [("2024-09-25T21:00:00Z", "now", 0.0, -86.6, 22.5, 75.0, "Hurricane"), ("2024-09-26T06:00:00Z", "forecast", 9.0, -86.2, 24.1, 95.0, "Hurricane"),
       ("2024-09-26T18:00:00Z", "forecast", 21.0, -85.2, 27.4, 115.0, "Major Hurricane"), ("2024-09-27T06:00:00Z", "forecast", 33.0, -84.6, 32.1, 70.0, "Hurricane"),
       ("2024-09-27T18:00:00Z", "forecast", 45.0, -86.0, 36.1, 35.0, "Post-Tropical Cyclone"), ("2024-09-28T06:00:00Z", "forecast", 57.0, -88.1, 37.1, 25.0, "Post-Tropical Cyclone"),
       ("2024-09-28T18:00:00Z", "forecast", 69.0, -88.7, 36.8, 20.0, "Post-Tropical Cyclone"), ("2024-09-29T18:00:00Z", "forecast", 93.0, -88.0, 37.0, 15.0, "Post-Tropical Cyclone")])
check("the wind radii at each position, nautical miles NE SE SW NW: none past the fifth", [p["radii"] for p in H10["points"]],
      [{34: [210.0, 300.0, 90.0, 120.0], 50: [60.0, 60.0, 40.0, 40.0], 64: [20.0, 20.0, 0.0, 0.0]}, {34: [270.0, 270.0, 120.0, 120.0], 50: [80.0, 80.0, 50.0, 40.0], 64: [30.0, 40.0, 25.0, 20.0]},
       {34: [270.0, 270.0, 140.0, 140.0], 50: [80.0, 100.0, 50.0, 40.0], 64: [40.0, 50.0, 25.0, 20.0]}, {34: [270.0, 270.0, 70.0, 60.0], 50: [40.0, 50.0, 20.0, 20.0], 64: [20.0, 25.0, 0.0, 0.0]},
       {34: [50.0, 30.0, 0.0, 0.0]}, {}, {}, {}])
check("the cone is one polygon; 13 wind areas for the map", (H10["cone"]["type"], len(H10["cone"]["coordinates"][0]), H10["cone_rings"] == [ring], len(H10["wind_areas"]), [(a["valid_time"], a["kt"], a["nm"], len(a["ring"])) for a in H10["wind_areas"][:1]]),
      ("Polygon", 121, True, 13, [("2024-09-25T21:00:00Z", 34, [210.0, 300.0, 90.0, 120.0], 29)]))
area = H10["wind_areas"][0]["ring"]
# 210 nautical miles is 388.9 km, 300 is 555.6, 90 is 166.7, 120 is 222.2
check("a wind area's outline: each quadrant at its own distance from the position, and closed", ([round(geo.km(-86.6, 22.5, *area[i])) for i in (0, 3, 6, 7, 10, 14, 17, 21, 24, 27)], area[0] == area[-1]),
      ([389, 389, 389, 556, 556, 167, 167, 222, 222, 222], True))
check("with no issue time from a list it is the radii file's time at hour 0", (lambda a: (a["issued"], a["synoptic"], a["advisory"]))(Cy.build({"storm_id": "al092024"}, five, fcst)), ("2024-09-25T21:00:00Z", "2024-09-25T18:00:00Z", "10"))
check("and with no radii file three hours after the forecast's own hour, counted back from the first forecast position; no wind areas then",
      (lambda a: (a["issued"], a["synoptic"], a["wind_areas"], [p["valid_time"] for p in a["points"][:2]]))(Cy.build({"storm_id": "al092024"}, five, None)), ("2024-09-25T21:00:00Z", "2024-09-25T18:00:00Z", [], ["2024-09-25T21:00:00Z", "2024-09-26T06:00:00Z"]))
A5, AR = files("al092024", "010A")
H10A = Cy.build({"storm_id": "al092024"}, A5, AR)
check("advisory 10A, three hours on: a new position, the same forecast; its hour 0 is marked 25/2100 in the points and the forecast still counts from 18:00",
      (H10A["advisory"], H10A["issued"], H10A["synoptic"], A5["points"][0]["VALIDTIME"], H10A["lat"], [p["valid_time"] for p in H10A["points"][1:]] == [p["valid_time"] for p in H10["points"][1:]]),
      ("10A", "2024-09-26T00:00:00Z", "2024-09-25T18:00:00Z", "25/2100", 23.0, True))
I5, IR = files("al092022", "023")
I23 = Cy.build({"storm_id": "al092022"}, I5, IR)
check("Ian's advisory 23, a special advisory at 11:00 on a forecast from 06:00", (I23["title"], I23["status"], I23["advisory"], I23["issued"], I23["synoptic"], I23["wind_kt"], I23["lon"], I23["lat"], I23["points"][1]["valid_time"], I23["points"][1]["tau_hours"]),
      ("Hurricane Ian", "Hurricane", "23", "2022-09-28T11:00:00Z", "2022-09-28T06:00:00Z", 135.0, -82.8, 25.9, "2022-09-28T18:00:00Z", 7.0))
P5, PR = files("al092024", "001")
H1 = Cy.build({"storm_id": "al092024"}, P5, PR)
check("Helene's first advisory, before it had a name: the files' two words for it at hour 0 are wrong and the title is used",
      (H1["title"], H1["status"], P5["points"][0]["STORMSRC"], P5["points"][0]["TCDVLP"], H1["issued"], H1["wind_kt"], H1["max_forecast_kt"], H1["forecast_hours"], H1["points"][1]["status"]),
      ("Potential Tropical Cyclone Nine", "Potential Tropical Cyclone", "Post-Tropical Cyclone", "Subtropical Depression", "2024-09-23T15:00:00Z", 25.0, 95.0, 117.0, "Tropical Depression"))
check("times in the files' forms", (Cy._day_near("26/0600", T(2024, 9, 25, 21)), Cy._day_near("01/0000", T(2024, 9, 30, 21)), Cy._day_near("31/1800", T(2025, 1, 1, 3)), Cy._day_near("x", T(2024, 1, 1)), Cy._hour("2024092521"), Cy._hour(""),
                                    Cy._date_of("400 PM CDT Wed Sep 25 2024"), Cy._date_of("1100 AM EDT Mon Sep 23 2024"), Cy._date_of("soon"), Cy.zulu("2024-09-27T03:00:00Z")),
      (T(2024, 9, 26, 6), T(2024, 10, 1), T(2024, 12, 31, 18), None, T(2024, 9, 25, 21), None, T(2024, 9, 25, 12), T(2024, 9, 23, 12), None, "27 Sep 03:00Z"))

# ---- counties: Helene's advisory 10 ----
def tied(adv, centres=None): return {r["fips"]: r for r in Cy.reach(adv, CENTRES if centres is None else centres)}
def brief(r): return (r["tie"], r["area_kt"], r["km"], r["closest_time"][5:16], r["wind_kt"], r["wind_time"] and r["wind_time"][5:16], r["lead_hours"], r["level"])
t10 = tied(H10)
# Apart from the code, on the whole cone: it holds the centres of Leon, Cobb, Fulton, Houston and Madison and no other of the 22.
check("of the 22 counties, 13 are tied; Fayette, Jackson, the three in Texas and the three in the West are not", sorted(t10), ["01089", "12009", "12031", "12057", "12071", "12073", "12086", "12095", "12103", "12123", "13067", "13121", "13153"])
check("inside the cone: Leon, Cobb, Fulton, Houston and Madison", sorted(f for f, r in t10.items() if r["in_cone"]), ["01089", "12073", "13067", "13121", "13153"])
# closest approach, apart from the code: Leon 50.7 km at 27 Sep 01:56, 85.2 kt; Houston 95.5 km at 06:22, 68.9 kt; Cobb 59.2 km at 11:05, 55.2 kt; Fulton 64.3 km at 10:35, 56.6 kt; Madison 89.3 km at 14:40, 44.7 kt
check("Leon (Tallahassee): inside the cone, 51 km from the forecast track, closest approach 27 September 01:56 at 85 kt: red. Between two forecast positions it is also within the 64 kt radius",
      (brief(t10["12073"]), t10["12073"]["closest_hours"], t10["12073"]["basis"]), (("cone", 64, 50.7, "09-27T01:56", 85.2, "09-26T14:00", 28.9, "red"), 28.9, "the county's centre is inside the forecast cone, and within the forecast 64 kt wind radius"))
check("Houston, Georgia: inside the cone at 69 kt, red; Cobb and Fulton at 55 and 57 kt, orange; Madison, Alabama at 45 kt with no wind radius over it, yellow", [brief(t10[f]) for f in ("13153", "13067", "13121", "01089")],
      [("cone", 34, 95.5, "09-27T06:21", 69.0, "09-26T20:00", 33.4, "red"), ("cone", 34, 59.2, "09-27T11:04", 55.2, "09-27T00:00", 38.1, "orange"), ("cone", 34, 64.3, "09-27T10:35", 56.6, "09-26T23:00", 37.6, "orange"),
       ("cone", None, 89.3, "09-27T14:39", 44.7, None, 41.7, "yellow")])
# Taylor, which the centre reached 30 hours later (advisory 15 put it 33 km from Taylor's centre), is 120.4 km east of this advisory's track and outside its cone. At the forecast positions it is within the 34 kt radius only (333 km NE of the 26/18:00 position, radius 270 nm = 500 km)
check("Taylor: outside the cone; within the 50 kt radius between positions, so orange by wind, from the first hour a radius covers it", (brief(t10["12123"]), t10["12123"]["basis"]),
      (("wind", 50, 120.4, "09-27T01:03", 88.5, "09-26T13:00", 16.0, "orange"), "the county's centre is outside the forecast cone and within the forecast 50 kt wind radius"))
# Orange is 400 km NE of the 26/18:00 position (34 kt radius 500 km there); Brevard 450; Hillsborough 291; Pinellas 250; Duval 474 and, SE of the 27/06:00 position, 341; Lee 347 km SE of the 26/18:00 position
check("the Florida peninsula: outside the cone, within the 34 kt radius: yellow", [brief(t10[f])[:2] + brief(t10[f])[7:] for f in ("12095", "12009", "12057", "12103", "12031", "12071", "12086")], [("wind", 34, "yellow")] * 7)
check("and how far the track passes, with the storm's forecast wind then", [(t10[f]["km"], t10[f]["wind_kt"]) for f in ("12095", "12009", "12057", "12103", "12031", "12071")],
      [(362.0, 100.9), (422.8, 102.4), (275.3, 107.3), (234.1, 107.7), (300.5, 84.1), (347.1, 115.0)])
check("the level for a wind", [Cy.level_of(w) for w in (None, 0, 33.9, 34, 49.9, 50, 63.9, 64, 150)], [None, None, None, "yellow", "yellow", "orange", "orange", "red", "red"])
check("the time a county's level goes by: closest approach inside the cone, the first hour under a radius outside it", (Cy.when_of(t10["12073"]), Cy.when_of(t10["12123"])), ("2024-09-27T01:56:00Z", "2024-09-26T13:00:00Z"))
check("a level counts from 72 hours before that time to 12 hours after", [Cy.fires(t10["12073"], now) for now in ("2024-09-24T01:55:00Z", "2024-09-24T01:56:00Z", "2024-09-25T22:00:00Z", "2024-09-27T13:56:00Z", "2024-09-27T13:57:00Z")],
      [False, True, True, True, False])
check("a county with no level never counts", Cy.fires(dict(t10["12073"], level=None), "2024-09-25T22:00:00Z"), False)

# ---- NOT real: a track of two positions made up to show how radii are read between positions ----
def made(first, second):
    return {"storm_id": "al992024", "advisory": "1", "issued": "2024-09-01T00:00:00Z", "lon": -90.0, "lat": 25.0, "cone_rings": [],
            "points": [{"valid_time": "2024-09-01T00:00:00Z", "kind": "now", "lon": -90.0, "lat": 25.0, "wind_kt": 60.0, "radii": first},
                       {"valid_time": "2024-09-01T12:00:00Z", "kind": "forecast", "lon": -90.0, "lat": 31.0, "wind_kt": 40.0, "radii": second}]}
# The two positions are 667.2 km apart on one meridian, so the storm moves 55.6 km an hour. A centre at 28 N, 88.9 W is 108.0 km east of the line
# (1.1 degrees of longitude at 28 N) and 350.6 km from each position. 100 nautical miles is 185.2 km. Four hours along, the position is 111.2 km short of
# abreast and 155.0 km from the centre; three hours along, 166.8 km short and 198.7 km away.
MID = [("mid", -88.9, 28.0), ("far", -86.0, 28.0)]
R = [100.0] * 4
both = tied(made({34: R}, {34: R}), MID)
check("a centre 351 km from both positions and 108 km from the line between them is within a 100 nm radius carried along the line, from the fourth hour", (sorted(both), brief(both["mid"])),
      (["mid"], ("wind", 34, 108.0, "09-01T06:00", 50.0, "09-01T04:00", 4.0, "yellow")))
check("when only one position has the radius it counts at that position alone, and the centre is not reached", (tied(made({34: R}, {}), MID), tied(made({}, {34: R}), MID)), ({}, {}))
check("a radius is read by quadrant: with none to the east, a centre to the east is not reached; with none to the west it is", (sorted(tied(made({34: [0.0, 0.0, 100.0, 100.0]}, {34: [0.0, 0.0, 100.0, 100.0]}), MID)),
                                                                                                                          sorted(tied(made({34: [100.0, 100.0, 0.0, 0.0]}, {34: [100.0, 100.0, 0.0, 0.0]}), MID))), ([], ["mid"]))
# a centre at 28 N, 89.5 W is 49.1 km east of the line; the storm is abreast of it at hour 6, at 50 kt
check("a centre within 100 km of the track is tied by the track, at the storm's wind when it is abreast, radius or no radius", [brief(r) for r in Cy.reach(made({}, {}), [("near", -89.5, 28.0)]) + Cy.reach(made({34: R}, {34: R}), [("near", -89.5, 28.0)])],
      [("track", None, 49.1, "09-01T06:00", 50.0, None, 6.0, "orange"), ("track", 34, 49.1, "09-01T06:00", 50.0, "09-01T03:00", 6.0, "orange")])
check("bearings and quadrants", [round(Cy._bearing(-90, 25, x, y)) for x, y in ((-90, 26), (-89, 25), (-90, 24), (-91, 25), (-89, 26))], [0, 90, 180, 270, 42])
check("why a county is tied, in words", [Cy.basis_words(*x) for x in (("cone", None), ("cone", 64), ("track", None), ("track", 50), ("wind", 34))],
      ["the county's centre is inside the forecast cone", "the county's centre is inside the forecast cone, and within the forecast 64 kt wind radius", "the county's centre is outside the forecast cone and within 100 km of the forecast track",
       "the county's centre is outside the forecast cone and within 100 km of the forecast track, and within the forecast 50 kt wind radius", "the county's centre is outside the forecast cone and within the forecast 34 kt wind radius"])

# ---- the other storms ----
def one(storm, number):
    a = Cy.build({"storm_id": storm}, *files(storm, number))
    return a, tied(a)
# Ian's centre came ashore that afternoon: the Center's public advisories put it 40 km WNW of Fort Myers (Lee County) at 18:00 and 10 km E of Punta Gorda at 21:00. Apart from the code: the whole cone holds Orange, Brevard, Hillsborough and Duval; Lee is 55.9 km from the track and outside the cone; Pinellas 99.8 km and outside
I23, ti = one("al092022", "023")
check("Ian, advisory 23: Lee is outside the cone, 56 km from the track at 127 kt, and within the 64 kt radius: red; Hillsborough inside the cone at 84 kt, red; Pinellas outside it, 99.8 km from the track at 93 kt, red; "
      "Orange and Brevard inside at 57 and 56 kt, orange; Duval inside at 45 kt, yellow; Miami-Dade by wind alone, yellow",
      [brief(ti[f]) for f in ("12071", "12057", "12095", "12009", "12103", "12031", "12086")],
      [("track", 64, 55.9, "09-28T19:45", 127.0, "09-28T11:00", 8.8, "red"), ("cone", 50, 64.3, "09-29T05:06", 84.1, "09-28T12:00", 18.1, "red"), ("cone", 50, 9.6, "09-29T15:16", 56.8, "09-28T17:00", 28.3, "orange"),
       ("cone", 50, 53.0, "09-29T15:47", 55.5, "09-28T18:00", 28.8, "orange"), ("track", 50, 99.8, "09-29T03:05", 93.3, "09-28T12:00", 16.1, "red"), ("cone", 34, 90.2, "09-30T09:48", 45.0, "09-29T00:00", 46.8, "yellow"),
       ("wind", 34, 216.9, "09-28T15:33", 135.0, "09-28T11:00", 0.0, "yellow")])
M19, tm = one("al142024", "019")
# apart from the code: the whole cone holds Hillsborough, Orange and Brevard; Leon is 364 km NW of the 10 Oct 06:00 position and Taylor 287 km, inside its 34 kt radius of 200 nm (370 km) to the north-west
check("Milton, advisory 19, three hours before the public advisory that said it was close to making landfall: Hillsborough, Orange and Brevard inside the cone, red; Pinellas outside it, 50 km from the track, red; Duval, Lee, Miami-Dade and, far to the north, Leon and Taylor within the 34 kt radius, yellow",
      (M19["title"], M19["issued"], M19["wind_kt"], [(f,) + brief(tm[f])[:3] + brief(tm[f])[7:] for f in sorted(tm)]),
      ("Hurricane Milton", "2024-10-09T21:00:00Z", 105.0, [("12009", "cone", 50, 6.5, "red"), ("12031", "wind", 34, 237.8, "yellow"), ("12057", "cone", 64, 24.5, "red"), ("12071", "wind", 34, 123.9, "yellow"),
                                                          ("12073", "wind", 34, 363.5, "yellow"), ("12086", "wind", 34, 285.1, "yellow"), ("12095", "cone", 50, 36.9, "red"), ("12103", "track", 50, 50.1, "red"),
                                                          ("12123", "wind", 34, 287.3, "yellow")]))
B39, tb = one("al022024", "039")
check("Beryl, advisory 39, whose public text says the centre 'makes landfall near Matagorda Texas': Fort Bend inside the cone at 62 kt, orange; Harris and Galveston outside it, 45 and 83 km from the track at 59 and 63 kt, orange",
      (B39["title"], B39["issued"], B39["wind_kt"], [(f,) + brief(tb[f]) for f in sorted(tb)]),
      ("Hurricane Beryl", "2024-07-08T09:00:00Z", 70.0, [("48157", "cone", 50, 12.4, "07-08T13:41", 62.2, "07-08T09:00", 4.7, "orange"), ("48167", "track", 50, 83.4, "07-08T13:21", 62.7, "07-08T09:00", 4.4, "orange"),
                                                         ("48201", "track", 50, 44.9, "07-08T15:28", 59.2, "07-08T09:00", 6.5, "orange")]))
N10, tn = one("cp012024", "010")
check("Hone, advisory 10, Central Pacific: the cone passes south of the island of Hawaii and holds no centre; the county is within the 34 kt radius, 156 km from the track",
      (N10["title"], N10["issued"], N10["lon"], N10["lat"], [(f,) + brief(tn[f]) for f in sorted(tn)]),
      ("Tropical Storm Hone", "2024-08-24T21:00:00Z", -153.2, 17.7, [("15001", "wind", 34, 155.6, "08-25T09:49", 56.6, "08-25T05:00", 8.0, "yellow")]))
Y14, ty = one("ep092023", "014")
check("Hilary, advisory 14, East Pacific: San Diego inside the cone, the track 2 km from its centre at 50 kt, orange; Riverside outside it, 85 km from the track at 48 kt, yellow; Los Angeles, 101 km from the track and under no radius, not tied",
      (Y14["title"], Y14["issued"], [(f,) + brief(ty[f]) for f in sorted(ty)]),
      ("Hurricane Hilary", "2023-08-19T21:00:00Z", [("06065", "track", 34, 85.2, "08-20T23:58", 47.6, "08-20T17:00", 27.0, "yellow"), ("06073", "cone", 34, 2.1, "08-20T22:46", 50.0, "08-20T19:00", 25.8, "orange")]))

# ---- NOT real: Hone's forecast moved 25.5 degrees west, so that it runs across the 180th meridian ----
W5, WR = copy.deepcopy(files("cp012024", "010"))
for p in W5["points"]: p["LON"] = str(round((float(p["LON"]) - 25.5 + 180) % 360 - 180, 1))          # written the way the files write a longitude, -180 to 180
W5["cones"][0]["rings"] = [[[round((x - 25.5 + 180) % 360 - 180, 4), y] for x, y in r] for r in W5["cones"][0]["rings"]]
WEST = Cy.build({"storm_id": "cp012024"}, W5, WR)
xs = [x for x, _ in WEST["cone_rings"][0]]
check("the storm is at 178.7 W; the forecast crosses the meridian, and the cone is one unbroken ring that runs past -180", (WEST["lon"], WEST["crosses_180"], N10["crosses_180"], [p["lon"] for p in WEST["points"]][-1], min(xs) < -180 < max(xs),
                                                                                                                       max(abs(a - b) for a, b in zip(xs, xs[1:])) < 5),
      (-178.7, True, False, 162.5, True, True))
# Hawaii County's centre moved the same 25.5 degrees is at 178.9791 E, which is -181.0209 in the storm's frame
moved = [dict(r, fips=None) for r in Cy.reach(WEST, [("x", 178.9791, 19.6014)])] + [dict(r, fips=None) for r in Cy.reach(WEST, [("x", -181.0209, 19.6014)])]
check("a centre the other side of the meridian is reached as before, however its longitude is written", [brief(r) for r in moved], [brief(tn["15001"])] * 2)
check("longitudes in one frame", (Cy.near(-178.5, 179), Cy.near(179, -178.5), Cy.plain(181.5), Cy.plain(-181.0209), Cy.unwrap([[179, 0], [-179, 1], [-177, 2]]), Cy.unwrap([[-179, 0], [179, 1]], ref=-178.7)),
      (181.5, -181, -178.5, 178.9791, [[179.0, 0.0], [181.0, 1.0], [183.0, 2.0]], [[-179.0, 0.0], [-181.0, 1.0]]))

# ---- passes, with requests answered from the samples ----
web, asked, named = {}, [], []
def serve(storm, number, data=None):
    """Put one advisory's two zips where the Center keeps them. data: (track and cone, radii) as read_zip() gives them; the Center's own bytes for Helene's advisory 10."""
    u5, ur = Cy.past_urls(storm, number)
    if data is None: web[u5], web[ur] = Z5, ZR
    else: web[u5], web[ur] = make_zip(data[0], f"{storm}-{number}"), make_zip(data[1], f"{storm}_x")
    return [u5, ur]
def fake_fetch(url, body=None, **kw):
    asked.append(url); named.append((kw.get("hosts"), kw.get("min_interval")))
    if isinstance(web.get(url), Exception): raise web[url]
    if url not in web: raise RuntimeError(f"{url} -> HTTP 404: not in the samples")
    return web[url] if isinstance(web[url], bytes) else web[url].encode("utf-8")
http.fetch = fake_fetch
def go(*entries):
    """One pass on a list of these entries; returns what poll() returns and the requests it made after the list."""
    web[Cy.LIST] = listing(*entries); del asked[:]
    new = Cy.poll()
    return new, asked[1:]
def snap(): return [db.q(f"SELECT * FROM {t} ORDER BY ALL") for t in ("cyclone_storms", "cyclone_advisories", "cyclone_points", "cyclone_advisory_counties")]
def storm_row(storm): return (db.q("SELECT title, storm_type, listed_advisory, latest_advisory, latest_issued, is_current FROM cyclone_storms WHERE storm_id = ?", [storm]) or [None])[0]
def alert_row(alert_id): return (db.q("SELECT status, level, severity, effective, expires, last_change FROM alerts WHERE alert_id = ?", [alert_id]) or [None])[0]
def hist(alert_id): return [(r["change"], r["level"], r["from_level"]) for r in db.q("SELECT * FROM alert_history WHERE alert_id = ? ORDER BY recorded_at", [alert_id])]
def summary(): return json.loads(db.get_meta("cyclones:summary"))
def levels(rec): return {f: rec["detail"]["levels"][f] for f in sorted(rec["counties"])}
NONE = {"new": [], "open": [], "ended": []}

# Ian, 28 September 2022. NOT real: the list entry
at(2022, 9, 28, 12, 0)
IAN = entry("al092022", "Ian", "HU", "23", "2022-09-28T11:00:00Z", -82.8, 25.9, 135)
files_ian = serve("al092022", "23", files("al092022", "023"))
new, more = go(IAN)
check("a storm not held: the list, then its two files", (new, more, asked[0]), (["al092022#23"], files_ian, "https://www.nhc.noaa.gov/CurrentStorms.json"))
check("every request names the Center's host and is paced", set(named), {(("www.nhc.noaa.gov",), 1)})
check("the figures of the pass", (summary(), json.loads(db.get_meta("cyclones:unresolved")), db.get_meta("cyclones:poll_warning")),
      ({"read": 1, "kept": 0, "waiting": 0, "no_forecast": 0, "listed": 1, "failed": 0, "unresolved": 0, "current": 1}, {"count": 0, "examples": []}, ""))
check("the storm's row", storm_row("al092022"), {"title": "Hurricane Ian", "storm_type": "HU", "listed_advisory": "23", "latest_advisory": "23", "latest_issued": T(2022, 9, 28, 11), "is_current": True})
check("counts beside the feed's status", Cy.counts(), {"current": 1, "tied": 1, "advisories_held": 1})
check("stored: one advisory, 8 positions, 7 counties", [len(x) for x in snap()], [1, 1, 8, 7])
r = Cy.in_force()[0]
check("the storm as a panel reads it", (r["storm_id"], r["title"], r["advisory"], r["issued"], r["status"], r["wind_kt"], r["lon"], r["lat"], r["level"], r["advisory_level"], r["source"], r["is_current"], r["url"], r["advisories_held"],
                                        r["previous_advisory"], r["shift"], r["geometry"]["type"], len(r["points"]), len(r["wind_areas"])),
      ("al092022", "Hurricane Ian", "23", "2022-09-28T11:00:00Z", "Hurricane", 135.0, -82.8, 25.9, "red", "red", "National Hurricane Center", True, "https://www.nhc.noaa.gov/graphics_at3.shtml", 1, None, None, "Polygon", 8, 13))
check("its counties, soonest first, as stored", [(c["fips"], c["name"], c["state"]) + brief(c) + (c["alerting"],) for c in r["counties"]],
      [(f, n, "FL") + brief(ti[f]) + (True,) for f, n in (("12086", "Miami-Dade"), ("12071", "Lee"), ("12103", "Pinellas"), ("12057", "Hillsborough"), ("12095", "Orange"), ("12009", "Brevard"), ("12031", "Duval"))])
check("by county", ([x["storm_id"] for x in Cy.in_force(fips="12071")], Cy.in_force(fips="48201")), (["al092022"], []))
recs = Cy.evaluate(watch)
check("one alert record", [x["alert_id"] for x in recs], ["cyclones:al092022"])
a = recs[0]
check("the record's keys", sorted(a), ["alert_id", "counties", "detail", "effective", "event", "expires", "geometry", "headline", "keep_onset", "kind", "lat", "level", "lon", "severity", "source"])
check("the record: red, for Pinellas beside the track and Hillsborough inside the cone. Lee, also red, is not watched", (a["kind"], a["event"], a["level"], a["severity"], a["effective"], a["expires"], a["source"], a["lon"], a["lat"], a["keep_onset"], levels(a)),
      ("cyclone", "Hurricane Ian", "red", "Hurricane, 135 kt", "2022-09-28T11:00:00Z", "2022-09-30T09:48:37Z", "National Hurricane Center", -82.8, 25.9, False,
       {"12009": "orange", "12031": "yellow", "12057": "red", "12095": "orange", "12103": "red"}))
check("its area is the cone", (a["geometry"]["type"], a["geometry"] == I23["cone"], len(a["geometry"]["coordinates"][0])), ("Polygon", True, 103))
check("its headline leads with the county at the highest level, the soonest of them", a["headline"],
      "Hurricane Ian: Pinellas County, FL is outside the forecast cone, within 100 km of the forecast track and within the forecast 50 kt wind radius; closest approach forecast 29 Sep 03:05Z, 93 kt, forecast track 100 km from the county's centre. "
      "4 more watched counties are at a level (2 red, 2 orange, 1 yellow in all). National Hurricane Center advisory 23, issued 28 Sep 11:00Z; the storm's maximum wind then was 135 kt. "
      "The wind is the storm's forecast maximum, not the wind in the county.")
d = a["detail"]
check("its detail: the storm and the advisory", (d["storm_id"], d["hazard"], d["origin_name"], d["name"], d["storm_type"], d["status"], d["basin"], d["center"], d["advisory"], d["advisory_time"], d["updated"], d["url"], d["areas"],
                                                 d["storm_wind_kt"], d["storm_gust_kt"], d["max_forecast_kt"], d["forecast_hours"], d["forecast_to"], d["advisory_level"], d["by_level"], d["lead_hours"], d["past_hours"]),
      ("al092022", "cyclone", "Hurricane Ian", "Ian", "HU", "Hurricane", "Atlantic", "National Hurricane Center", "23", "2022-09-28T11:00:00Z", "2022-09-28T11:00:00Z", "https://www.nhc.noaa.gov/graphics_at3.shtml", "FL",
       135.0, 165.0, 135.0, 91.0, "2022-10-02T06:00:00Z", "red", {"red": 2, "orange": 2, "yellow": 1}, 72, 12))
check("per county: the distance to the track, why it is tied, when the track is closest and the storm's wind then", ({f: (d["km"][f], d["tie"][f], d["closest_time"][f], d["wind_kt"][f], d["area_kt"].get(f), d["wind_time"].get(f)) for f in sorted(d["km"])}, d["basis"]["12103"], d["basis"]["12031"]),
      ({"12009": (53.0, "cone", "2022-09-29T15:47:29Z", 55.5, 50, "2022-09-28T18:00:00Z"), "12031": (90.2, "cone", "2022-09-30T09:48:37Z", 45.0, 34, "2022-09-29T00:00:00Z"),
        "12057": (64.3, "cone", "2022-09-29T05:06:10Z", 84.1, 50, "2022-09-28T12:00:00Z"), "12095": (9.6, "cone", "2022-09-29T15:16:46Z", 56.8, 50, "2022-09-28T17:00:00Z"),
        "12103": (99.8, "track", "2022-09-29T03:05:50Z", 93.3, 50, "2022-09-28T12:00:00Z")},
       "the county's centre is outside the forecast cone and within 100 km of the forecast track, and within the forecast 50 kt wind radius", "the county's centre is inside the forecast cone, and within the forecast 34 kt wind radius"))
check("the county the headline leads with, the reason for the level, and the counts", (d["closest_approach"], d["level_reason"], d["counties_tied"], d["watched_tied"], d["watched_later"], d["previous_advisory"], d["shift"], d["advisories_held"], d["crosses_180"]),
      ({"fips": "12103", "name": "Pinellas", "state": "FL", "tie": "track", "time": "2022-09-29T03:05:50Z", "wind_kt": 93.3, "km": 99.8, "area_kt": 50, "wind_time": "2022-09-28T12:00:00Z"},
       "Red: the storm's forecast maximum wind at closest approach to Pinellas, FL is 64 kt or more (hurricane strength).", 7, 5, 0, None, None, 1, False))
check("and a ready sentence saying how the counties are tied", d["counties_note"],
      "Counties are tied by their centre: inside the forecast cone, or outside it and within 100 km of the forecast track or within a forecast 34, 50 or 64 kt wind radius. The cone is where the storm's centre is likely to track, not the area of damage, "
      "and a county the cone crosses without holding its centre is not listed. The wind given is the storm's forecast maximum at closest approach, not the wind in the county; the distance is from the county's centre to the forecast track. "
      "Closest approach: Pinellas, FL 29 Sep 03:05Z, 93 kt, 100 km (outside the forecast cone and within 100 km of the forecast track, and within the forecast 50 kt wind radius); "
      "Hillsborough, FL 29 Sep 05:06Z, 84 kt, 64 km (inside the forecast cone, and within the forecast 50 kt wind radius); "
      "Orange, FL 29 Sep 15:16Z, 57 kt, 10 km (inside the forecast cone, and within the forecast 50 kt wind radius); Brevard, FL 29 Sep 15:47Z, 56 kt, 53 km (inside the forecast cone, and within the forecast 50 kt wind radius); "
      "Duval, FL 30 Sep 09:48Z, 45 kt, 90 km (inside the forecast cone, and within the forecast 34 kt wind radius).")
check("no record when no watched county is tied; a watch list of Lee alone is red; one of Miami-Dade alone is yellow by wind", (Cy.evaluate({"48201": 7.2e9}), [(x["level"], x["detail"]["level_reason"], x["headline"].split(", forecast track")[0]) for w in ("12071", "12086") for x in Cy.evaluate({w: 1.0e7})]),
      ([], [("red", "Red: the storm's forecast maximum wind at closest approach to Lee, FL is 64 kt or more (hurricane strength).",
             "Hurricane Ian: Lee County, FL is outside the forecast cone, within 100 km of the forecast track and within the forecast 64 kt wind radius; closest approach forecast 28 Sep 19:45Z, 127 kt"),
            ("yellow", "Yellow: Miami-Dade, FL is within the forecast 34 kt wind radius.",
             "Hurricane Ian: Miami-Dade County, FL is outside the forecast cone, within the forecast 34 kt wind radius from 28 Sep 11:00Z; closest approach forecast 28 Sep 15:33Z, 135 kt")]))
check("stored by the alert code", A.evaluate_feed(Cy), {"new": ["cyclones:al092022"], "open": ["cyclones:al092022"], "ended": []})
al = next(x for x in A.current("all") if x["alert_id"] == "cyclones:al092022")
check("the alert as the dashboard reads it", (al["kind"], al["level"], al["severity"], [c["fips"] for c in al["counties"]], al["dollars_at_risk"], al["began"], al["found_running"], al["detail"]["origin_name"], al["geometry"]["type"]),
      ("cyclone", "red", "Hurricane, 135 kt", ["12095", "12009", "12031", "12057", "12103"], 2.2e10 + 1.7e10 + 8.6e9 + 7.0e9 + 3.2e9, "2022-09-28T11:00:00Z", False, "Hurricane Ian", "Polygon"))
at(2022, 9, 28, 12, 30); before = snap()
check("a second pass with the same advisory in the list asks for the list only", (go(IAN), summary()["kept"], summary()["read"]), (([], []), 1, 0))
check("and changes only the time the storm's row was read", ([dict(x, fetched_at=None) for x in snap()[0]], snap()[1:], str(snap()[0][0]["fetched_at"])), ([dict(x, fetched_at=None) for x in before[0]], before[1:], "2022-09-28 12:30:00"))

# Hilary, 19 August 2023. NOT real: the list entry
at(2023, 8, 19, 22, 0)
files_hil = serve("ep092023", "14", files("ep092023", "014"))
new, more = go(entry("ep092023", "Hilary", "HU", "14", "2023-08-19T21:00:00Z", -114.1, 23.8, 95))
check("another storm, and Ian no longer listed", (new, more, storm_row("al092022")["is_current"], storm_row("ep092023")["is_current"], Cy.counts()), (["ep092023#14"], files_hil, False, True, {"current": 1, "tied": 1, "advisories_held": 2}))
res = A.evaluate_feed(Cy); a = Cy.evaluate(watch)[0]
check("Ian's alert ends; Hilary's opens at orange for San Diego. Riverside is not watched, and Los Angeles is not tied", (res, a["level"], levels(a), a["source"], a["detail"]["basin"], a["detail"]["watched_tied"], a["detail"]["counties_tied"]),
      ({"new": ["cyclones:ep092023"], "open": ["cyclones:ep092023"], "ended": ["cyclones:al092022"]}, "orange", {"06073": "orange"}, "National Hurricane Center", "East Pacific", 1, 2))
check("its headline", a["headline"], "Hurricane Hilary: San Diego County, CA is inside the forecast cone and within the forecast 34 kt wind radius; closest approach forecast 20 Aug 22:46Z, 50 kt, forecast track 2 km from the county's centre. "
      "National Hurricane Center advisory 14, issued 19 Aug 21:00Z; the storm's maximum wind then was 95 kt. The wind is the storm's forecast maximum, not the wind in the county.")
check("Ian's rows are kept", (alert_row("cyclones:al092022")["status"], db.q("SELECT count(*) n FROM cyclone_advisory_counties WHERE storm_id = 'al092022'")[0]["n"]), ("ENDED", 7))

# The Center's own sample of the list, 22 August 2023: Franklin with files that are not among the samples, and Hilary on its last advisory
at(2023, 8, 22, 4, 0)
web[Cy.LIST] = raw("CurrentStorms_sample.json"); del asked[:]
new = Cy.poll()
check("the sample list: Franklin's file is asked for and is not there, so its second is not asked for; Hilary has none to ask for", (new, asked[1:]), ([], ["https://www.nhc.noaa.gov/gis/forecast/archive/al082023_5day_006.zip"]))
check("an advisory that cannot be read is a part failure: the pass goes on and says so", (db.get_meta("cyclones:poll_warning"), summary()),
      ("1 advisory not read, so the storm keeps the one it had: Tropical Storm Franklin advisory 6: RuntimeError: https://www.nhc.noaa.gov/gis/forecast/archive/al082023_5day_006.zip -> HTTP 404: not in the samples",
       {"read": 0, "kept": 0, "waiting": 0, "no_forecast": 1, "listed": 2, "failed": 1, "unresolved": 0, "current": 0}))
check("Franklin is stored with no advisory and is not current; Hilary, listed as post-tropical with no forecast files, is no longer current and keeps its advisory", (storm_row("al082023"), storm_row("ep092023")),
      ({"title": "Tropical Storm Franklin", "storm_type": "TS", "listed_advisory": "6", "latest_advisory": None, "latest_issued": None, "is_current": False},
       {"title": "Post-Tropical Cyclone Hilary", "storm_type": "PTC", "listed_advisory": None, "latest_advisory": "14", "latest_issued": T(2023, 8, 19, 21), "is_current": False}))
check("so Hilary's alert ends", (A.evaluate_feed(Cy), Cy.in_force(), Cy.counts()), ({"new": [], "open": [], "ended": ["cyclones:ep092023"]}, [], {"current": 0, "tied": 0, "advisories_held": 2}))
line = Cy.seed()
check("the summary line of a seed", line, "2 storms listed, 0 with a current forecast: none; 0 advisories read, 0 already held, 1 storms listed with no forecast files; 0 unresolved; "
      "warning: 1 advisory not read, so the storm keeps the one it had: Tropical Storm Franklin advisory 6: RuntimeError: https://www.nhc.noaa.gov/gis/forecast/archive/al082023_5day_006.zip -> HTTP 404: not in the samples")

# Beryl, 8 July 2024, and Hone, 24 August 2024. NOT real: the list entries
at(2024, 7, 8, 10, 0)
serve("al022024", "39", files("al022024", "039"))
go(entry("al022024", "Beryl", "HU", "39", "2024-07-08T09:00:00Z", -96.0, 28.6, 70))
res = A.evaluate_feed(Cy); a = Cy.evaluate(watch)[0]
check("Beryl: orange for Harris and Fort Bend; Galveston is not watched. Both are orange, and Fort Bend leads because closest approach to it is sooner", (res["new"], a["level"], levels(a), a["detail"]["closest_approach"]["fips"], a["detail"]["level_reason"], a["expires"], a["detail"]["tie"]),
      (["cyclones:al022024"], "orange", {"48157": "orange", "48201": "orange"}, "48157", "Orange: the storm's forecast maximum wind at closest approach to Fort Bend, TX is 50 to 63 kt.", "2024-07-08T15:28:37Z", {"48157": "cone", "48201": "track"}))
check("its headline", a["headline"].split(" National")[0], "Hurricane Beryl: Fort Bend County, TX is inside the forecast cone and within the forecast 50 kt wind radius; closest approach forecast 8 Jul 13:41Z, 62 kt, forecast track 12 km from the county's centre. "
      "1 more watched county is at a level (2 orange in all).")
at(2024, 8, 24, 22, 0)
serve("cp012024", "10", files("cp012024", "010"))
HONE = entry("cp012024", "Hone", "TS", "10", "2024-08-24T21:00:00Z", -153.2, 17.7, 55)
go(HONE)
res = A.evaluate_feed(Cy); a = Cy.evaluate(watch)[0]
check("Hone: yellow for Hawaii County, from the Central Pacific Hurricane Center", (res, a["level"], levels(a), a["source"], a["detail"]["center"], a["detail"]["basin"], a["detail"]["tie"], a["detail"]["km"]),
      ({"new": ["cyclones:cp012024"], "open": ["cyclones:cp012024"], "ended": ["cyclones:al022024"]}, "yellow", {"15001": "yellow"}, "Central Pacific Hurricane Center", "Central Pacific Hurricane Center", "Central Pacific", {"15001": "wind"}, {"15001": 155.6}))
check("its headline", a["headline"], "Tropical Storm Hone: Hawaii County, HI is outside the forecast cone, within the forecast 34 kt wind radius from 25 Aug 05:00Z; closest approach forecast 25 Aug 09:49Z, 57 kt, forecast track 156 km from the county's centre. "
      "Central Pacific Hurricane Center advisory 10, issued 24 Aug 21:00Z; the storm's maximum wind then was 55 kt. The wind is the storm's forecast maximum, not the wind in the county.")

# ---- Helene, 23 to 27 September 2024, advisory by advisory. NOT real: the list entries. The two sites are real towns at their real positions; their figures are made up ----
db.w("INSERT INTO sites VALUES ('sub:FL:tallahassee', 'subaward_town', 'Tallahassee', 'FL', '12073', -84.25227, 30.45353, 'made up for this test', 'town'), ('sub:FL:perry', 'subaward_town', 'Perry', 'FL', '12123', -83.58227, 30.10905, 'made up for this test', 'town')")
db.w("INSERT INTO site_figures VALUES ('sub:FL:tallahassee', 'subaward_usd', 8.9e7, 'USD', 'FY2024 to FY2026', 'made up for this test'), ('sub:FL:perry', 'subaward_usd', 7.8e6, 'USD', 'FY2024 to FY2026', 'made up for this test')")
def helene(number, issued, kind, lon, lat, wind, name="Helene"): return entry("al092024", name, kind, number, issued, lon, lat, wind)
HEL = "cyclones:al092024"
at(2024, 9, 23, 16, 0)
serve("al092024", "1", files("al092024", "001"))
new, more = go(helene("1", "2024-09-23T15:00:00Z", "PTC", -82.0, 17.6, 25, name="Nine"))
r = Cy.in_force()[0]
check("advisory 1: a disturbance of 25 kt forecast to reach 95 kt. Hone, not listed, is no longer current", (new, r["title"], r["status"], r["wind_kt"], r["max_forecast_kt"], r["level"], r["advisory_level"], storm_row("cp012024")["is_current"]),
      (["al092024#1"], "Potential Tropical Cyclone Nine", "Potential Tropical Cyclone", 25.0, 95.0, "yellow", "red", False))
# apart from the code, on the whole cone: it holds Taylor, Leon, Duval, Pinellas, Cobb, Fulton, Houston, Madison and Fayette; closest approach to Taylor is forecast 26 Sep 22:42 at 68 kt, to Leon 23:32 at 66 kt
check("12 of the 22 counties are tied; those the cone holds further out than 72 hours, or at under 34 kt, raise nothing",
      [(c["fips"], c["tie"], c["level"], c["lead_hours"], c["alerting"]) for c in r["counties"]],
      [("12071", "wind", "yellow", 62.0, True), ("12057", "wind", "yellow", 64.0, True), ("12095", "wind", "yellow", 69.0, True), ("12103", "cone", "red", 73.5, False), ("12123", "cone", "red", 79.7, False),
       ("12073", "cone", "red", 80.5, False), ("12031", "cone", "orange", 82.0, False), ("13153", "cone", "yellow", 87.5, False), ("13121", "cone", None, 95.4, False), ("13067", "cone", None, 96.1, False),
       ("01089", "cone", None, 103.1, False), ("21067", "cone", None, 110.3, False)])
a = Cy.evaluate(watch)[0]
check("the alert opens at yellow, for the two watched counties within the 34 kt radius inside 72 hours; five more watched counties are at a level further ahead", (A.evaluate_feed(Cy)["new"], a["level"], levels(a), a["detail"]["watched_tied"], a["detail"]["watched_later"],
                                                                                                                                                       a["effective"], a["expires"], a["severity"], a["event"]),
      ([HEL], "yellow", {"12057": "yellow", "12095": "yellow"}, 10, 5, "2024-09-23T15:00:00Z", "2024-09-26T12:00:00Z", "Potential Tropical Cyclone, 25 kt", "Potential Tropical Cyclone Nine"))
at(2024, 9, 23, 23, 0)
check("seven hours later, with no new advisory, the list alone is asked for", go(helene("1", "2024-09-23T15:00:00Z", "PTC", -82.0, 17.6, 25, name="Nine")), ([], []))
a = Cy.evaluate(watch)[0]
check("but closest approach to Taylor and Pinellas is now inside 72 hours, so the same alert is raised to red", (A.evaluate_feed(Cy), a["level"], levels(a), hist(HEL), a["detail"]["closest_approach"]["fips"]),
      ({"new": [], "open": [HEL], "ended": []}, "red", {"12057": "yellow", "12095": "yellow", "12103": "red", "12123": "red"}, [("opened", "yellow", None), ("raised", "red", "yellow")], "12103"))
at(2024, 9, 24, 22, 0)
serve("al092024", "6", files("al092024", "006"))
new, more = go(helene("6", "2024-09-24T21:00:00Z", "TS", -84.7, 19.7, 45))
a = Cy.evaluate(watch)[0]; res = A.evaluate_feed(Cy)
# apart from the code: Taylor 65.2 km from the track at 27 Sep 02:24, 72 kt; Leon 6.5 km at 03:12, 69 kt; both inside the whole cone
check("advisory 6, Tropical Storm Helene: the same alert, red for Taylor and Leon inside the cone", (new, res, a["event"], a["level"], levels(a), a["detail"]["closest_approach"]["fips"], a["detail"]["km"]["12073"], a["detail"]["closest_time"]["12073"], a["detail"]["wind_kt"]["12073"]),
      (["al092024#6"], {"new": [], "open": [HEL], "ended": []}, "Tropical Storm Helene", "red", {"12009": "yellow", "12031": "yellow", "12057": "yellow", "12073": "red", "12095": "yellow", "12103": "yellow", "12123": "red", "13067": "yellow", "13153": "orange"},
       "12123", 6.5, "2024-09-27T03:11:35Z", 69.4))
check("it began with the first advisory of the run, and names the advisory before and how far the forecast moved", (a["effective"], a["detail"]["previous_advisory"], a["detail"]["shift"], a["detail"]["advisories_held"], alert_row(HEL)["effective"]),
      ("2024-09-23T15:00:00Z", "1", {"km": 224, "valid_time": "2024-09-26T06:00:00Z"}, 2, "2024-09-23T15:00:00Z"))
al = next(x for x in A.current("all") if x["alert_id"] == HEL)
check("sites inside the cone are listed as inside the area (the wording is the shared one for any drawn area)", [(s["name"], s["inside"], s["basis"]) for s in al.get("near") or []],
      [("Tallahassee", True, "inside the warned area"), ("Perry", True, "inside the warned area")])
at(2024, 9, 25, 22, 0)
files_10 = serve("al092024", "10")
new, more = go(helene("10", "2024-09-25T21:00:00Z", "HU", -86.6, 22.5, 75))
a = Cy.evaluate(watch)[0]; res = A.evaluate_feed(Cy)
check("advisory 10, from the Center's own bytes: stored as it was built above", (new, more, [(c["fips"],) + brief(c) for c in Cy.in_force()[0]["counties"]] == [(x["fips"],) + brief(x) for x in sorted(t10.values(), key=lambda x: (x["lead_hours"], x["fips"]))]),
      (["al092024#10"], files_10, True))
check("the forecast moved west: Taylor is now outside the cone and orange by wind; Leon and Houston are red", (res, a["level"], levels(a), a["detail"]["closest_approach"]["fips"], a["detail"]["by_level"], a["detail"]["shift"]),
      ({"new": [], "open": [HEL], "ended": []}, "red", {"01089": "yellow", "12009": "yellow", "12031": "yellow", "12057": "yellow", "12073": "red", "12095": "yellow", "12103": "yellow", "12123": "orange", "13067": "orange", "13153": "red"},
       "12073", {"red": 2, "orange": 2, "yellow": 6}, {"km": 158, "valid_time": "2024-09-28T18:00:00Z"}))
check("its headline", a["headline"], "Hurricane Helene: Leon County, FL is inside the forecast cone and within the forecast 64 kt wind radius; closest approach forecast 27 Sep 01:56Z, 85 kt, forecast track 51 km from the county's centre. "
      "9 more watched counties are at a level (2 red, 2 orange, 6 yellow in all). National Hurricane Center advisory 10, issued 25 Sep 21:00Z; the storm's maximum wind then was 75 kt. "
      "The wind is the storm's forecast maximum, not the wind in the county.")
al = next(x for x in A.current("all") if x["alert_id"] == HEL)
check("a site outside the cone is listed by its distance from it", [(s["name"], s["inside"], s["basis"]) for s in al.get("near") or []], [("Tallahassee", True, "inside the warned area"), ("Perry", False, "about 36 km from the warned area")])
m = Cy.forecast_map()
check("the forecast for a map: the cone, the track, 8 positions and 13 wind areas", ({k: sum(1 for f in m["features"] if f["properties"]["layer"] == k) for k in ("cone", "track", "point", "wind_area")}, m["features"][1]["geometry"]["coordinates"][:2],
                                                                                    m["features"][2]["properties"]),
      ({"cone": 1, "track": 1, "point": 8, "wind_area": 13}, [[-86.6, 22.5], [-86.2, 24.1]],
       {"storm_id": "al092024", "title": "Hurricane Helene", "advisory": "10", "issued": "2024-09-25T21:00:00Z", "layer": "point", "kind": "now", "valid_time": "2024-09-25T21:00:00Z", "tau_hours": 0.0, "wind_kt": 75.0, "gust_kt": 90.0, "status": "Hurricane"}))
at(2024, 9, 26, 1, 0)
serve("al092024", "10A", files("al092024", "010A"))
new, more = go(helene("10A", "2024-09-26T00:00:00Z", "HU", -86.6, 23.0, 75))
a = Cy.evaluate(watch)[0]
check("advisory 10A, between the six-hourly ones: a new advisory with the same forecast; the alert does not change", (new, storm_row("al092024")["latest_advisory"], A.evaluate_feed(Cy), a["level"], a["detail"]["advisory"], a["detail"]["previous_advisory"], a["detail"]["shift"]["km"],
                                                                                                                  hist(HEL)), (["al092024#10A"], "10A", {"new": [], "open": [HEL], "ended": []}, "red", "10A", "10", 0, [("opened", "yellow", None), ("raised", "red", "yellow")]))

# ---- a failed fetch leaves what was stored as it was ----
at(2024, 9, 26, 22, 0); before = snap(); open_before = db.q("SELECT * FROM alerts ORDER BY 1")
files_14 = serve("al092024", "14", files("al092024", "014"))
H14 = helene("14", "2024-09-26T21:00:00Z", "HU", -84.6, 27.9, 110)
def fails_with(answer):
    web[Cy.LIST] = answer
    try: Cy.poll(); return None
    except Exception as e: return f"{type(e).__name__}: {e}"
check("the list fails: the pass raises, for the server to record", fails_with(RuntimeError("https://www.nhc.noaa.gov/CurrentStorms.json -> HTTP 503: Service Unavailable")),
      "RuntimeError: https://www.nhc.noaa.gov/CurrentStorms.json -> HTTP 503: Service Unavailable")
check("every row as before, and the alert open", (snap(), db.q("SELECT * FROM alerts ORDER BY 1")), (before, open_before))
check("a reply that is not JSON is a failure, not an empty list", (fails_with("<html>busy</html>")[:16], snap() == before), ("JSONDecodeError:", True))
check("nor is a reply of the wrong shape", (fails_with("[]"), fails_with('{"activeStorms": null}'), fails_with("{}"), snap() == before), ("RuntimeError: the CurrentStorms.json reply is not a list of storms",) * 3 + (True,))
keep = web[files_14[1]]; web[files_14[1]] = RuntimeError("fcst -> HTTP 500")
new, more = go(H14)
check("the second file of a new advisory fails: nothing of that advisory is stored, the storm keeps advisory 10A and stays current", (new, more, storm_row("al092024"), snap()[1:] == before[1:]),
      ([], files_14, {"title": "Hurricane Helene", "storm_type": "HU", "listed_advisory": "14", "latest_advisory": "10A", "latest_issued": T(2024, 9, 26, 0), "is_current": True}, True))
check("the pass says so, and the alert stays as it was", (db.get_meta("cyclones:poll_warning"), summary()["failed"], A.evaluate_feed(Cy), alert_row(HEL)["level"]),
      ("1 advisory not read, so the storm keeps the one it had: Hurricane Helene advisory 14: RuntimeError: fcst -> HTTP 500", 1, {"new": [], "open": [HEL], "ended": []}, "red"))
web[files_14[1]] = "<html>busy</html>"
new, more = go(H14)
check("the next pass asks again; a file that is not a zip is the same part failure", (new, more, db.get_meta("cyclones:poll_warning")),
      ([], files_14, "1 advisory not read, so the storm keeps the one it had: Hurricane Helene advisory 14: ValueError: not a zip of forecast shapefiles: BadZipFile: File is not a zip file"))
# NOT real: the entry with its file on another host
away = copy.deepcopy(H14); away["trackCone"]["zipFile"] = "https://example.org/al092024_5day_014.zip"
new, more = go(away)
check("NOT real: a file the list places on another host is not asked for", (new, more, db.get_meta("cyclones:poll_warning")),
      ([], [], "1 advisory not read, so the storm keeps the one it had: Hurricane Helene advisory 14: ValueError: a forecast file that is not on www.nhc.noaa.gov: https://example.org/al092024_5day_014.zip"))
web[files_14[1]] = keep
new, more = go(H14)
a = Cy.evaluate(watch)[0]; res = A.evaluate_feed(Cy)
# apart from the code: the whole cone now holds Taylor (43.3 km, 27 Sep 02:35, 98 kt) and not Leon, which is 29.7 km from the track
check("it answers: advisory 14 is read and the warning clears. Taylor is back inside the cone; Leon is outside it, 30 km from the track, and red", (new, more, db.get_meta("cyclones:poll_warning"), res, a["level"], levels(a), a["detail"]["tie"]["12073"], a["detail"]["tie"]["12123"]),
      (["al092024#14"], files_14, "", {"new": [], "open": [HEL], "ended": []}, "red",
       {"12009": "yellow", "12031": "yellow", "12057": "yellow", "12073": "red", "12095": "yellow", "12103": "orange", "12123": "red", "13067": "orange", "13153": "red"}, "track", "cone"))
at(2024, 9, 27, 4, 0)
serve("al092024", "15", files("al092024", "015"))
new, more = go(helene("15", "2024-09-27T03:00:00Z", "HU", -83.9, 29.9, 120))
a = Cy.evaluate(watch)[0]; A.evaluate_feed(Cy)
# apart from the code: Taylor is 33 km NE of the position at 03:00, inside its 64 kt radius of 50 nm (93 km); the track passes 28.9 km from its centre at 03:19, 118 kt. The public advisory of that hour: "very close to making landfall in the Florida Big Bend"
check("advisory 15, 120 kt, the centre about to come ashore: Taylor inside the cone and the 64 kt radius, closest approach 03:19 at 118 kt", (a["level"], [(k, a["detail"][k]["12123"]) for k in ("tie", "km", "closest_time", "wind_kt", "area_kt", "wind_time", "levels")], a["severity"], a["detail"]["by_level"]),
      ("red", [("tie", "cone"), ("km", 28.9), ("closest_time", "2024-09-27T03:19:05Z"), ("wind_kt", 117.7), ("area_kt", 64), ("wind_time", "2024-09-27T03:00:00Z"), ("levels", "red")], "Hurricane, 120 kt", {"red": 3, "orange": 1, "yellow": 5}))
# apart from the code: Leon is outside the whole cone, 34.8 km from the track at 04:16, 111 kt
check("the headline leads with Taylor, the soonest of the red counties; Leon, outside the cone and 35 km from the track, is red too", (a["detail"]["closest_approach"]["fips"], [(k, a["detail"][k]["12073"]) for k in ("tie", "km", "closest_time", "wind_kt", "levels")]),
      ("12123", [("tie", "track"), ("km", 34.8), ("closest_time", "2024-09-27T04:16:09Z"), ("wind_kt", 110.8), ("levels", "red")]))
at(2024, 9, 27, 10, 0)
serve("al092024", "16", files("al092024", "016"))
new, more = go(helene("16", "2024-09-27T09:00:00Z", "TS", -83.0, 32.8, 60))
a = Cy.evaluate(watch)[0]; res = A.evaluate_feed(Cy)
# apart from the code: Houston is 72.9 km from the track (60 kt), Cobb 95.8 km (50.1 kt), both outside the whole cone; Duval and Fayette are within the 34 kt radius only
check("advisory 16, a tropical storm over Georgia: Florida's Gulf coast is behind it and no longer tied; the alert is lowered to orange, for Houston and Cobb beside the track",
      (res, a["level"], levels(a), a["effective"], hist(HEL)[-1], [c["fips"] for c in al["counties"]] != sorted(a["counties"])),
      ({"new": [], "open": [HEL], "ended": []}, "orange", {"12031": "yellow", "13067": "orange", "13153": "orange", "21067": "yellow"}, "2024-09-23T15:00:00Z", ("lowered", "orange", "red"), True))
check("seven advisories of Helene are held, each with its own counties", db.q("SELECT advisory, level, (SELECT count(*) FROM cyclone_advisory_counties k WHERE k.storm_id = a.storm_id AND k.advisory = a.advisory) n FROM cyclone_advisories a WHERE storm_id = 'al092024' ORDER BY issued"),
      [{"advisory": "1", "level": "red", "n": 12}, {"advisory": "6", "level": "red", "n": 13}, {"advisory": "10", "level": "red", "n": 13}, {"advisory": "10A", "level": "red", "n": 13}, {"advisory": "14", "level": "red", "n": 12},
       {"advisory": "15", "level": "red", "n": 11}, {"advisory": "16", "level": "orange", "n": 5}])
at(2024, 9, 28, 6, 30)
check("the same advisory 21 hours on: the hours the counties' levels count for are past, and the alert ends though the storm is still listed", (go(helene("16", "2024-09-27T09:00:00Z", "TS", -83.0, 32.8, 60)), Cy.counts()["current"], [c["alerting"] for c in Cy.in_force()[0]["counties"]],
                                                                                                                                                   Cy.in_force()[0]["level"], A.evaluate_feed(Cy)),
      (([], []), 1, [False] * 5, "none", {"new": [], "open": [], "ended": [HEL]}))
at(2024, 9, 28, 9, 30)
check("and past 24 hours with no newer advisory the storm has no current forecast", (go(helene("16", "2024-09-27T09:00:00Z", "TS", -83.0, 32.8, 60)), storm_row("al092024")["is_current"], Cy.in_force()), (([], []), False, []))

# ---- a past advisory read back by its address ----
before = snap(); del asked[:]
check("reading advisory 10 back from the archive asks for its two files and stores the same rows; the storm does not become current",
      (Cy.backfill("al092024", ["10"]), asked, [[dict(x, fetched_at=None) for x in t] for t in snap()] == [[dict(x, fetched_at=None) for x in t] for t in before], storm_row("al092024")["latest_advisory"], storm_row("al092024")["is_current"]),
      (1, files_10, True, "16", False))

# ---- NOT real: two storms in one list. Milton's advisory 19 of 9 October 2024 with Hone's of 24 August, and room for one storm a pass ----
at(2024, 10, 9, 22, 0); limit = Cy.MAX_FETCH; Cy.MAX_FETCH = 1
files_mil = serve("al142024", "19", files("al142024", "019"))
MILTON = entry("al142024", "Milton", "MH", "19", "2024-10-09T21:00:00Z", -83.4, 26.9, 105)
LATER = entry("cp012024", "Hone", "TS", "11", "2024-08-25T03:00:00Z", -154.0, 18.0, 55)      # an advisory of Hone that is not held; its files are Hone's advisory 10 again
web[Cy.past_urls("cp012024", "11")[0]], web[Cy.past_urls("cp012024", "11")[1]] = web[Cy.past_urls("cp012024", "10")[0]], web[Cy.past_urls("cp012024", "10")[1]]
new, more = go(MILTON, LATER)
check("with room for one storm the one advised last is read; the other waits and is named", (new, more, summary()["waiting"], db.get_meta("cyclones:poll_warning")), (["al142024#19"], files_mil, 1, "1 more storm waits for the next pass"))
Cy.MAX_FETCH = limit
new, more = go(MILTON, LATER)
check("and is read on the next pass. Its advisory is seven weeks old, so it is listed and not current", (new, len(more), db.get_meta("cyclones:poll_warning"), storm_row("cp012024")["latest_advisory"], storm_row("cp012024")["is_current"], Cy.counts()),
      (["cp012024#11"], 2, "", "11", False, {"current": 1, "tied": 1, "advisories_held": 13}))
a = Cy.evaluate(watch); res = A.evaluate_feed(Cy)
check("Milton: one alert, red for Pinellas beside the track and for Hillsborough, Orange and Brevard inside the cone", (res, [x["alert_id"] for x in a], a[0]["level"], levels(a[0]), a[0]["detail"]["closest_approach"]["fips"]),
      ({"new": ["cyclones:al142024"], "open": ["cyclones:al142024"], "ended": []}, ["cyclones:al142024"], "red",
       {"12009": "red", "12031": "yellow", "12057": "red", "12073": "yellow", "12095": "red", "12103": "red", "12123": "yellow"}, "12103"))

# ---- the list as it was on 2026-12-20: no storm ----
at(2026, 12, 20, 18, 0)
web[Cy.LIST] = raw("CurrentStorms_2026-12-20.json"); del asked[:]
check("an empty list that answers is taken at its word: one request, nothing new, nothing current, Milton's alert ends", (Cy.poll(), asked, Cy.counts(), Cy.in_force(), Cy.evaluate(watch), A.evaluate_feed(Cy), summary()),
      ([], [Cy.LIST], {"current": 0, "tied": 0, "advisories_held": 13}, [], [], {"new": [], "open": [], "ended": ["cyclones:al142024"]},
       {"read": 0, "kept": 0, "waiting": 0, "no_forecast": 0, "listed": 0, "failed": 0, "unresolved": 0, "current": 0}))
check("every storm and advisory read is still held", ([len(x) for x in snap()[:2]], Cy.seed()), ([7, 13], "0 storms listed, 0 with a current forecast: none; 0 advisories read, 0 already held, 0 storms listed with no forecast files; 0 unresolved"))

print(f"cyclones: {n_checks} checks, FAILED " + ", ".join(fails) if fails else f"cyclones: all {n_checks} checks passed")
sys.exit(1 if fails else 0)
