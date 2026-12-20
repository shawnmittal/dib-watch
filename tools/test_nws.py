"""Offline check of the Weather Service feed: one alert per event however many messages carry it, segments merged,
what is left out, counties from codes or from the polygon, and that an update refreshes the alert it belongs to.
Run:  .venv/bin/python tools/test_nws.py      (no network; reads tests/fixtures/nws and uses a throwaway data folder)

The sample is eight real messages from 2026-12-20, cut to the fields the parser reads: a winter storm warning in five
segments, a flood warning with a polygon, a marine warning and a watch. The cases the sample does not hold (a
cancelled segment, a raised severity, a message with no VTEC line, one with a polygon and no codes) are made by
rewriting those real messages, and are marked as such below."""
import atexit, copy, json, os, shutil, sys, tempfile
tmp = tempfile.mkdtemp(prefix="dib-nws-"); atexit.register(shutil.rmtree, tmp, ignore_errors=True)
os.environ["DIB_DATA"] = tmp
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); sys.path.insert(0, ROOT)
from dibwatch import alerts as A, db
from dibwatch.feeds import nws

fails = []; n_checks = 0
def check(what, got, want=True):
    global n_checks
    n_checks += 1
    if got != want: fails.append(what); print(f"FAIL {what}: got {got!r}, want {want!r}")
doc = json.load(open(os.path.join(ROOT, "tests", "fixtures", "nws", "active-2026-12-20.json")))
WS, FL = "nws:KPQR.WS.W.0006:2026", "nws:KTBW.FL.W.0032:2026"

# ---- parsing the real sample ----
skipped = {}; ev = {e["id"]: e for e in nws.parse(doc, skipped, centres=lambda: [])}
check("eight messages are two events over counties", sorted(ev), [WS, FL])
check("a marine warning and a watch are left out, and counted", skipped, {"no county": 1, "not a warning": 1})
w = ev[WS]
check("five segments of one winter storm warning are one event", (w["event"], w["detail"]["messages"], w["severity"]), ("Winter Storm Warning", 5, "Severe"))
check("with every county of every segment, once", (len(w["fips"]), w["fips"][:3], w["fips"][-3:]), (14, ["41005", "41007", "41009"], ["53011", "53015", "53059"]))
check("the earliest start and the latest end, in UTC", (w["effective"], w["expires"]), ("2026-12-19T22:10:00Z", "2026-12-22T12:00:00Z"))
check("a zone-based warning has no area of its own", (w["geometry"], w["detail"]["footprint"]), (None, "counties"))
f = ev[FL]
check("the flood warning keeps the polygon the source drew", (f["fips"], f["detail"]["footprint"], f["geometry"]["type"], len(f["geometry"]["coordinates"][0][0])), (["12115"], "polygon", "MultiPolygon", 5))
check("and the source's own link and area names", (f["detail"]["url"].startswith("https://api.weather.gov/alerts/"), f["detail"]["areas"]), (True, "Sarasota, FL"))

# ---- cases made by rewriting the real messages ----
def variant(fn):
    d = copy.deepcopy(doc); fn(d["features"]); return {e["id"]: e for e in nws.parse(d, {}, centres=lambda: [("12115", -82.3, 27.2), ("12081", -82.4, 27.5)])}
def seg(features, county): return next(x for x in features if county in x["properties"]["geocode"]["SAME"] and "WS.W" in str(x["properties"]["parameters"].get("VTEC")))
def cancel(features):
    p = seg(features, "053059")["properties"]; p["parameters"]["VTEC"] = [p["parameters"]["VTEC"][0].replace(".CON.", ".CAN.")]
check("a cancelled segment takes its counties out of the event", [c for c in variant(cancel)[WS]["fips"] if c.startswith("53")], [])
def worse(features): seg(features, "041057")["properties"]["severity"] = "Extreme"
check("the highest severity of any segment is the event's", variant(worse)[WS]["severity"], "Extreme")
def no_vtec(features):
    p = next(x for x in features if x["properties"]["event"] == "Flood Warning")["properties"]; p["parameters"].pop("VTEC"); p["parameters"]["AWIPSidentifier"] = ["FLWTBW"]
check("a message with no VTEC line is keyed by its product and event name", [k for k in variant(no_vtec) if "FLWTBW" in k], ["nws:FLWTBW:flood-warning"])
def no_codes(features): next(x for x in features if x["properties"]["event"] == "Flood Warning")["properties"]["geocode"] = {}
check("a message with a polygon and no codes takes the counties whose centre is inside it", variant(no_codes)[FL]["fips"], ["12115"])
def ended(features): next(x for x in features if x["properties"]["event"] == "Flood Warning")["properties"]["messageType"] = "Cancel"
check("a cancellation message raises nothing", FL in variant(ended), False)

# ---- stored as alerts: one per event, and an update with new message ids refreshes it ----
db.connect()
db.w("CREATE TABLE counties (fips VARCHAR, name VARCHAR, state VARCHAR, lon DOUBLE, lat DOUBLE)")
db.w("INSERT INTO counties VALUES ('41051','Multnomah','OR',-122.4,45.5), ('12115','Sarasota','FL',-82.3,27.2), ('41067','Washington','OR',-123.1,45.6)")
db.w("CREATE TABLE county_spend (sector VARCHAR, fips VARCHAR, usa_name VARCHAR, amount DOUBLE, share DOUBLE, rank INTEGER)")
db.w("INSERT INTO county_spend VALUES ('semis','41051','MULTNOMAH',4.0e8,0.01,1), ('semis','41067','WASHINGTON',9.0e8,0.02,2), ('aero','12115','SARASOTA',6.0e7,0.001,3)")
db.w("INSERT INTO all_spend VALUES ('all','41051','MULTNOMAH',9.0e8,0.001,1), ('all','41067','WASHINGTON',1.5e9,0.002,2), ('all','12115','SARASOTA',1.0e8,0.0001,3)")
r = A.ingest_live(list(ev.values()), nws.SOURCE)
check("two alerts raised", sorted(r["new"]), [WS, FL])
cur = {a["alert_id"]: a for a in A.current()}
check("the winter storm is kept over the two counted counties, with their dollars", ([c["fips"] for c in cur[WS]["counties"]], cur[WS]["dollars_at_risk"], cur[WS]["level"]), (["41067", "41051"], 1.3e9, "orange"))
check("the flood warning carries its area", (cur[FL]["geometry"]["type"], cur[FL]["detail"]["footprint"]), ("MultiPolygon", "polygon"))
later = copy.deepcopy(doc)
for x in later["features"]: x["properties"]["id"] = x["properties"]["@id"] = x["id"] = (x["id"] or "") + ".next"   # the Weather Service gives every update a new id
r = A.ingest_live(nws.parse(later, {}, centres=lambda: []), nws.SOURCE)
check("an update with new message ids raises nothing new and ends nothing", (r["new"], r["ended"], len(db.q("SELECT 1 FROM alerts"))), ([], [], 2))
check("and writes no history row beyond the two openings", [h["change"] for h in A.history()], ["opened", "opened"])
r = A.ingest_live([e for e in nws.parse(copy.deepcopy(doc), {}, centres=lambda: []) if e["id"] != FL], nws.SOURCE)
check("an event the source no longer lists is ended", r["ended"], [FL])

print(f"nws: {n_checks} checks, FAILED " + ", ".join(fails) if fails else f"nws: all {n_checks} checks passed")
sys.exit(1 if fails else 0)
