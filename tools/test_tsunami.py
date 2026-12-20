"""Offline check of the tsunami feed: reading a center's Atom feed and a CAP document, the level of each part of a
message, forecast zones to counties, what is in force, the alert records, a warning rising and being cancelled as one
alert, and a failed fetch leaving what was stored as it was.
Run:  .venv/bin/python tools/test_tsunami.py      (no network; uses a throwaway data folder with a made-up database)

The samples under tests/fixtures/tsunami/ were fetched from www.tsunami.gov and www.weather.gov on 2026-12-20 and are whole unless said:
  paaq_atom.xml, paaq_cap.xml   the National center's feed and CAP document that day: information statement 1, M7.2 near the Kuril Islands (2026-12-18 12:54 UTC)
  pheb_atom.xml, pheb_cap.xml   the Pacific center's: information statement 1 for Guam and the Marianas, M5.6 east of Guguan (2026-12-18 22:28 UTC)
  pheb_hawaii_2026-06-17_cap.xml    the Pacific center's local information statement for Hawaii of 2026-06-17, still served at its address
  paaq_2024-12-05_1_cap.xml, _2, _3   REAL PAST MESSAGES, still served: the National center's tsunami WARNING of 2024-12-05 for northern California and southern
                                Oregon (M7.3 off Cape Mendocino, event so1aq0): the warning, its continuation 35 minutes later, and the cancellation
  paaq_2025-07-29_1_cap.xml, _2, _15  REAL PAST MESSAGES: three of the National center's messages after the M8.8 Kamchatka earthquake (event t06p1k): an advisory
                                for the western Aleutians; then a warning there, an advisory for the eastern Aleutians and a watch from Mexico to Chignik
                                Bay; then, 13 hours on, a warning for Del Norte County, advisories for most of the west coast, and two cancelled stretches
  zone_page.html                the part of https://www.weather.gov/gis/ZoneCounty that describes and links the zone-to-county file
  zones.dbx                     125 of the 4,875 lines of bp16ap26.dbx: every zone the samples name, and Hawaii's, Guam's and three of the Northern Marianas'

So the warning path runs on real CAP documents. What is NOT real, and each place says so:
  - the feed ENTRY that pointed at a past message. A feed holds only the latest message, so the entries of 2024 and 2025 are gone; entry() below is the
    National center's entry of 2026-12-20 with its address, category, title, time, epicentre and magnitude rewritten to the past message's.
    What a feed's title and category read during a real warning has therefore not been seen;
  - a Pacific center warning. No past one could be fetched (its event ids could not be found), so the Hawaii and Guam warnings are those centers' real
    statements with the event name rewritten;
  - a test message, a threat message, a zone missing from the file, a county code, a SAME code and a polygon: rewritten documents.

The county lists in the checks were read off zones.dbx by eye and with a separate script, apart from the feed's code. Dollar figures are made up.
Requests are answered from the samples by replacing dibwatch.http.fetch; the clock is moved by replacing config.utcnow."""
import atexit, datetime, json, os, shutil, sys, tempfile
tmp = tempfile.mkdtemp(prefix="dib-tsunami-"); atexit.register(shutil.rmtree, tmp, ignore_errors=True)
os.environ["DIB_DATA"] = tmp                      # before any dibwatch import: config reads it once
for k in ("DIB_DB", "DIB_USERS_DB", "DIB_ONGOING_DAYS", "DIB_LATE_DAYS"): os.environ.pop(k, None)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from dibwatch import alerts as A, config as C, db, http
from dibwatch.feeds import discover, nws as N, tsunami as T

fails = []; n_checks = 0
def check(what, got, want=True):
    global n_checks
    n_checks += 1
    if got != want: fails.append(what); print(f"FAIL {what}: got {got!r}, want {want!r}")
def raw(name):
    with open(os.path.join(ROOT, "tests", "fixtures", "tsunami", name), encoding="utf-8") as f: return f.read()
D = datetime.datetime
clock = [D(2026, 12, 20, 13, 0, 0)]
C.utcnow = lambda: clock[0]
def at(*a): clock[0] = D(*a)

def entry(day, event, number, product, category, title, updated, lat, lon, magnitude, region, entry_id):
    """NOT a real feed: the National center's feed of 2026-12-20 rewritten to point at another message (see the top of this file)."""
    t = raw("paaq_atom.xml")
    for old, new in (("/events/PAAQ/2026/12/18/tq8rv9/1/WEAK53/", f"/events/PAAQ/{day}/{event}/{number}/{product}/"), ("<strong>Category:</strong> Information", f"<strong>Category:</strong> {category}"),
                     ("Tsunami Information Statement Number 1", title), ("WEAK53.txt", f"{product}.txt"), ("2026-12-18T13:05:56Z", updated), ("<geo:lat>43.800</geo:lat>", f"<geo:lat>{lat}</geo:lat>"),
                     ("<geo:long>147.700</geo:long>", f"<geo:long>{lon}</geo:long>"), ("7.2(Mwp)", f"{magnitude}(Mwp)"), ("near the Kuril Islands, Russia", region),
                     ("urn:uuid:dd9dac9e-d560-4ece-9ed2-8adcf8aa4bf9", entry_id)):
        assert old in t, old
        t = t.replace(old, new)
    return t
def mendocino(n, updated, category="Warning"):
    return entry("2024/12/05", "so1aq0", n, "WEAK51", category, f"Public Tsunami Message Number {n}", updated, "40.348", "-124.733", "7.3", "45 miles SW of Eureka, California", f"urn:uuid:made-up-so1aq0-{n}")
def kamchatka(n, updated, category="Warning"):
    return entry("2025/07/29", "t06p1k", n, "WEAK51", category, f"Public Tsunami Message Number {n}", updated, "52.200", "160.000", "8.8", "315 miles SW of Bering I., Komandorski", f"urn:uuid:made-up-t06p1k-{n}")

# ---- the zone-to-county file ----
PAGE = raw("zone_page.html")
check("the page links two files; the newest whose date has come is used, and before either has come the earlier one",
      [T.pick_zone_file(PAGE, datetime.date(*d)) for d in ((2026, 12, 20), (2026, 4, 16), (2026, 4, 15), (2025, 3, 18), (2024, 12, 5))],
      ["bp16ap26.dbx", "bp16ap26.dbx", "bp18mr25.dbx", "bp18mr25.dbx", "bp18mr25.dbx"])
check("a file the page only mentions as no longer valid (bp01my18.dbx) is not a candidate; a page with no link gives none",
      ("bp01my18.dbx" in PAGE, T.pick_zone_file(PAGE.replace("bp18mr25", "bp18xx25").replace("bp16ap26", "bp16xx26"), datetime.date(2026, 12, 20)), T.pick_zone_file("<html>moved</html>", datetime.date(2026, 12, 20))), (True, None, None))
bad = []
PAIRS = T.parse_zones(raw("zones.dbx") + "\nnot|a|line\nXX|12|short\n", bad)
ZONES = {}
for z, f, zn, c, st in PAIRS: ZONES.setdefault(z, []).append((f, c, zn))
check("125 lines are 125 zone and county pairs over 113 zones; two lines that do not read are counted", (len(PAIRS), len(ZONES), len(bad)), (125, 113, 2))
# the file is not always right: HI|050 is "South Haleakala", which is on Maui, and the file lists it under Hawaii County
check("a zone the file puts in the wrong county is taken as the file gives it", ZONES["HIZ050"], [("15001", "Hawaii", "South Haleakala")])
# CA|101|EKA|Coastal Del Norte|CA101|Del Norte|06015|...   and the three lines of CA|506, the four of CA|508
check("a zone in one county, and zones across several", (ZONES["CAZ101"], [f for f, _, _ in ZONES["CAZ506"]], [c for _, c, _ in ZONES["CAZ508"]], ZONES["GUZ001"]),
      ([("06015", "Del Norte", "Coastal Del Norte")], ["06041", "06055", "06097"], ["Alameda", "Contra Costa", "San Mateo", "Santa Clara"], [("66010", "Guam", "Guam")]))

# ---- a made-up database: the counties the zone sample names in the states (not Guam or the Marianas, which the real counties table does not hold either) ----
db.connect()
db.w("CREATE TABLE counties (fips VARCHAR, name VARCHAR, state VARCHAR, lon DOUBLE, lat DOUBLE)")
db.w("INSERT INTO counties VALUES (?, ?, ?, NULL, NULL)", sorted({(f, c, st) for z, f, zn, c, st in PAIRS if st in C.STATE_ABBR}), many=True)
db.w("UPDATE counties SET lon = -157.9739, lat = 21.4587 WHERE fips = '15003'"); db.w("UPDATE counties SET lon = -156.3403, lat = 20.7933 WHERE fips = '15009'")   # the real centres of Honolulu and Maui
KNOWN = {r["fips"] for r in db.q("SELECT fips FROM counties")}
check("55 counties in five states", (len(KNOWN), sorted({f[:2] for f in KNOWN})), (55, ["02", "06", "15", "41", "53"]))
db.w("CREATE TABLE county_spend (sector VARCHAR, fips VARCHAR, usa_name VARCHAR, amount DOUBLE, share DOUBLE, rank INTEGER)")
db.w("INSERT INTO county_spend VALUES ('aero','06037','LOS ANGELES',2.5e10,0.2,1), ('aero','53061','SNOHOMISH',9.0e9,0.1,2)")
db.w("""INSERT INTO all_spend VALUES ('all','06037','LOS ANGELES',2.5e10,0.05,1), ('all','53061','SNOHOMISH',9.0e9,0.02,2), ('all','06075','SAN FRANCISCO',6.0e8,0.01,3), ('all','15003','HONOLULU',5.0e8,0.01,4),
        ('all','02016','ALEUTIANS WEST',1.3e8,0.001,5), ('all','06023','HUMBOLDT',4.0e7,0.001,6), ('all','06015','DEL NORTE',3.0e7,0.001,7), ('all','06055','NAPA',1.0e6,0.0001,8)""")
watch = {**A.monitored("all"), **A.monitored()}
check("watched: seven counties; Napa is under the floor", sorted(watch), ["02016", "06015", "06023", "06037", "06075", "15003", "53061"])
check("the feed is found by name, with what the server needs", [(m.NAME, m.LABEL, m.ORDER, m.POLL_SECONDS, m.ALERT_KIND, m.ALERT_MIN_LEVEL) for m in discover() if m.NAME == "tsunami"],
      [("tsunami", "Tsunami messages", 210, 120, "tsunami", "yellow")])

# ---- the scale, and zone codes ----
check("levels", [T.level_of(x) for x in ("Tsunami Warning", "Warning", "Tsunami Advisory", "Tsunami Watch", "Tsunami Information", "Information", "Tsunami Cancellation", "Tsunami Threat Message", "Threat", None)],
      ["red", "red", "orange", "yellow", "none", "none", "none", "none", "none", "none"])
check("a cancelling message, a test and an exercise are none whatever the part is called",
      [T.level_of("Tsunami Warning", "Cancel"), T.level_of("Tsunami Warning", "Alert", "Test"), T.level_of("Tsunami Warning", "Alert", "Exercise"), T.level_of("Tsunami Warning", "Update", "Actual")], ["none", "none", "none", "red"])
check("zone codes: letters carry over, a run is spelled out, the time at the end is not a zone",
      (T.ugc("PZZ530-531-CAZ043-354-340>342-300149-"), T.ugc("GUZ001-MPZ001>003-190042-"), T.ugc("CAZ101"), T.ugc("CAC015-023"), T.ugc("530-531"), T.ugc(None)),
      (["PZZ530", "PZZ531", "CAZ043", "CAZ354", "CAZ340", "CAZ341", "CAZ342"], ["GUZ001", "MPZ001", "MPZ002", "MPZ003"], ["CAZ101"], ["CAC015", "CAC023"], [], []))
check("a CAP link is fetched only from the centers' site, over https, with no user name and no other port",
      [T.on_host(u) for u in ("https://www.tsunami.gov/events/x.xml", "https://tsunami.gov/x", "HTTPS://WWW.TSUNAMI.GOV/x", "http://www.tsunami.gov/x", "https://www.tsunami.gov.evil.example/x",
                              "https://www.tsunami.gov@evil.example/x", "https://www.tsunami.gov:8443/x", "https://169.254.169.254/latest/meta-data/", "file:///etc/passwd", "", None)],
      [True, True, True, False, False, False, False, False, False, False, False])

# ---- the feeds as they were on 2026-12-20: two information statements ----
k = T.parse_atom(raw("paaq_atom.xml"))
check("one entry", len(k), 1)
k = k[0]
check("National center entry", (k["office"], k["event"], k["number"], k["product"], k["category"], k["magnitude"], k["magnitude_type"], k["lat"], k["lon"], k["updated"], k["region"], k["feed_title"]),
      ("PAAQ", "tq8rv9", 1, "WEAK53", "Information", 7.2, "Mwp", 43.8, 147.7, "2026-12-18T13:05:56Z", "near the Kuril Islands, Russia", "Tsunami Information Statement Number 1"))
check("its links and note", (k["cap_url"], k["bulletin_url"], k["note"][:81]),
      ("https://www.tsunami.gov/events/PAAQ/2026/12/18/tq8rv9/1/WEAK53/PAAQCAP.xml", "https://www.tsunami.gov/events/PAAQ/2026/12/18/tq8rv9/1/WEAK53/WEAK53.txt",
       "* There is no tsunami danger for the U.S. West Coast, British Columbia, or Alaska"))
kc = T.parse_cap(raw("paaq_cap.xml"))
check("its CAP document", (kc["identifier"], kc["sent"], kc["status"], kc["msg_type"], len(kc["infos"])), ("PAAQ-1-tq8rv9", "2026-12-18T13:05:56Z", "Actual", "Alert", 1))
i = kc["infos"][0]
check("its one part: a statement, with the earthquake as its area and no zone", (i["event"], i["severity"], i["onset"], i["expires"], i["params"]["EventOriginTime"], i["vtec"], i["areas"]),
      ("Tsunami Information", "Minor", None, "2026-12-18T14:05:56Z", "2026-12-18T12:54:45-00:00", None, [{"desc": "near the Kuril Islands, Russia", "polygons": [], "circle": "43.8,147.7 0.0", "ugc": [], "same": []}]))
kr = T.build(k, kc, ZONES, KNOWN)
check("the row", (kr["message_id"], kr["center"], kr["event_id"], kr["product"], kr["message_number"], kr["source_id"], kr["event"], kr["raw_level"], kr["level"], kr["sent"], kr["onset"], kr["expires"], kr["lon"], kr["lat"], kr["url"], kr["cap_url"]),
      ("ntwc:tq8rv9:WEAK53", "ntwc", "tq8rv9", "WEAK53", 1, "PAAQ-1-tq8rv9", "Tsunami Information", "Information", "none", "2026-12-18T13:05:56Z", "2026-12-18T12:54:45Z", "2026-12-18T14:05:56Z", 147.7, 43.8,
       "https://www.tsunami.gov/events/PAAQ/2026/12/18/tq8rv9/1/WEAK53/WEAK53.txt", "https://www.tsunami.gov/events/PAAQ/2026/12/18/tq8rv9/1/WEAK53/PAAQCAP.xml"))
check("its headline, and nothing tied or unresolved: a statement names no coast", (kr["headline"], kr["counties"], kr["areas"], kr["geometry"], kr["extra"]["unresolved"], kr["extra"]["other_zones"], kr["extra"]["depth"], kr["extra"]["cap_read"]),
      ("Tsunami Information Statement Number 1: magnitude 7.2 earthquake, near the Kuril Islands, Russia", [], None, None, [], [], "65 kilometers", True))
g = T.parse_atom(raw("pheb_atom.xml"))[0]
check("Pacific center entry", (g["office"], g["event"], g["number"], g["product"], g["category"], g["magnitude"], g["lat"], g["lon"], g["updated"], g["region"]),
      ("PHEB", "26352050", 1, "WEGM42", "Information", 5.6, 17.34, 146.1, "2026-12-18T22:42:32Z", "ABOUT 16 MILES EAST OF GUGUAN"))
gc = T.parse_cap(raw("pheb_cap.xml"))
gr = T.build(g, gc, ZONES, KNOWN)
check("Pacific center row: its zones are in a parameter, and a statement ties none of them", (gr["message_id"], gr["center"], gr["level"], gr["onset"], gr["extra"]["segments"][0]["zones"], gr["counties"], gr["extra"]["unresolved"]),
      ("ptwc:26352050:WEGM42", "ptwc", "none", "2026-12-18T22:28:12Z", ["GUZ001", "MPZ001", "MPZ002", "MPZ003"], [], []))
hc = T.parse_cap(raw("pheb_hawaii_2026-06-17_cap.xml"))
hz = T.ugc(hc["infos"][0]["params"]["NWSUGC"])     # HIZ001-003-006>007-009-016>018-023-026-029>035-037>050-051>054-171418-
check("the Hawaii statement of 2026-06-17: 35 zones, every one in the zone file", (hc["identifier"], hc["infos"][0]["event"], len(hz), hz[:6], hz[-2:], [z for z in hz if z not in ZONES]),
      ("PHEB-1-26168050", "Tsunami Information", 35, ["HIZ001", "HIZ003", "HIZ006", "HIZ007", "HIZ009", "HIZ016"], ["HIZ053", "HIZ054"], []))
check("the feed entry alone, when the CAP document cannot be read: the category for a level, no county, and it says so",
      (lambda r: (r["level"], r["event"], r["onset"], r["counties"], r["extra"]["cap_read"], r["extra"]["unresolved"]))(T.build(k, None, ZONES, KNOWN)),
      ("none", "Tsunami Information", "2026-12-18T13:05:56Z", [], False, ["the CAP document was not read: no zones, so no county"]))

# ---- REAL: the warning of 2024-12-05 (the CAP documents; the entries are rewritten) ----
w1 = T.parse_cap(raw("paaq_2024-12-05_1_cap.xml"))
check("message 1", (w1["identifier"], w1["sent"], w1["status"], w1["msg_type"], len(w1["infos"])), ("PAAQ-1-so1aq0", "2024-12-05T18:49:53Z", "Actual", "Alert", 1))
i = w1["infos"][0]
check("its part: a warning with a VTEC line, thirteen zones and no polygon", (i["event"], i["severity"], i["urgency"], i["certainty"], i["onset"], i["expires"], i["vtec"], i["vtec_action"], i["areas"][0]["ugc"], i["areas"][0]["polygons"], i["areas"][0]["same"]),
      ("Tsunami Warning", "Extreme", "Immediate", "Likely", "2024-12-05T18:49:53Z", "2024-12-05T20:49:53Z", "PAAQ.TS.W.0022", "NEW",
       ["PZZ530", "PZZ531", "CAZ006", "CAZ505", "CAZ506", "CAZ508", "CAZ509", "CAZ109", "CAZ104", "CAZ103", "CAZ101", "ORZ021", "ORZ022"], [], []))
we = T.parse_atom(mendocino(1, "2024-12-05T18:49:53Z"))[0]
r1 = T.build(we, w1, ZONES, KNOWN)
check("the row", (r1["message_id"], r1["event"], r1["raw_level"], r1["level"], r1["sent"], r1["onset"], r1["expires"], r1["lon"], r1["lat"], r1["message_number"], r1["areas"]),
      ("ntwc:so1aq0:WEAK51", "Tsunami Warning", "Warning", "red", "2024-12-05T18:49:53Z", "2024-12-05T18:44:24Z", "2024-12-05T20:49:53Z", -124.733, 40.348, 1,
       "Coastal areas between and including Davenport, California (10 miles NW of Santa Cruz) to Douglas/Lane Line, Oregon (10 miles SW of Florence)"))
# by zones.dbx: CA006 San Francisco; CA505 Marin, Sonoma; CA506 Marin, Napa, Sonoma; CA508 Alameda, Contra Costa, San Mateo, Santa Clara; CA509 San Mateo, Santa Cruz; CA109 Mendocino;
# CA104, CA103 Humboldt; CA101 Del Norte; OR021 Coos, Curry, Douglas; OR022 Curry
MENDOCINO = {"06001": ["CAZ508"], "06013": ["CAZ508"], "06015": ["CAZ101"], "06023": ["CAZ104", "CAZ103"], "06041": ["CAZ505", "CAZ506"], "06045": ["CAZ109"], "06055": ["CAZ506"], "06075": ["CAZ006"],
             "06081": ["CAZ508", "CAZ509"], "06085": ["CAZ508"], "06087": ["CAZ509"], "06097": ["CAZ505", "CAZ506"], "41011": ["ORZ021"], "41015": ["ORZ021", "ORZ022"], "41019": ["ORZ021"]}
check("fifteen counties, each with the zones that tie it: twelve in California from Santa Cruz to Del Norte, with Napa by an inland zone, and three in Oregon", {f: zs for f, lv, ev, zs, b in r1["counties"]}, MENDOCINO)
check("every one at the warning's level, tied by zone", {(lv, ev, b) for f, lv, ev, zs, b in r1["counties"]}, {("red", "Tsunami Warning", T.BY_ZONE)})
check("the two marine zones are not counties: counted apart, and nothing is unresolved", (r1["extra"]["other_zones"], r1["extra"]["unresolved"]), (["PZZ530", "PZZ531"], []))
check("the part is kept with the row", [(s["event"], s["level"], s["vtec"], s["vtec_action"], len(s["zones"]), s["expires"]) for s in r1["extra"]["segments"]], [("Tsunami Warning", "red", "PAAQ.TS.W.0022", "NEW", 13, "2024-12-05T20:49:53Z")])
w3 = T.parse_cap(raw("paaq_2024-12-05_3_cap.xml"))
r3 = T.build(T.parse_atom(mendocino(3, "2024-12-05T19:54:32Z", "Information"))[0], w3, ZONES, KNOWN)
check("message 3, the cancellation: an Update whose part is called Tsunami Cancellation; the same row, no level, no county",
      (w3["msg_type"], w3["infos"][0]["vtec_action"], r3["message_id"], r3["event"], r3["raw_level"], r3["level"], r3["counties"], r3["extra"]["unresolved"], len(r3["extra"]["segments"][0]["zones"])),
      ("Update", "CAN", "ntwc:so1aq0:WEAK51", "Tsunami Cancellation", "Cancellation", "none", [], [], 13))

# ---- REAL: three messages after the Kamchatka earthquake of 2025-07-29 ----
k1 = T.build(T.parse_atom(kamchatka(1, "2025-07-29T23:35:37Z", "Advisory"))[0], T.parse_cap(raw("paaq_2025-07-29_1_cap.xml")), ZONES, KNOWN)
check("message 1: an advisory for the western Aleutians, one county by three zones", (k1["message_id"], k1["level"], k1["raw_level"], k1["onset"], k1["sent"], k1["expires"], k1["counties"]),
      ("ntwc:t06p1k:WEAK51", "orange", "Advisory", "2025-07-29T23:24:56Z", "2025-07-29T23:35:37Z", "2025-07-30T02:05:37Z", [("02016", "orange", "Tsunami Advisory", ["AKZ787", "AKZ795", "AKZ791"], T.BY_ZONE)]))
k2 = T.build(T.parse_atom(kamchatka(2, "2025-07-30T00:19:26Z"))[0], T.parse_cap(raw("paaq_2025-07-29_2_cap.xml")), ZONES, KNOWN)
check("message 2: three parts, each with its level and VTEC key", [(s["event"], s["level"], s["vtec"], s["vtec_action"], len(s["zones"])) for s in k2["extra"]["segments"]],
      [("Tsunami Warning", "red", "PAAQ.TS.W.0016", "NEW", 3), ("Tsunami Advisory", "orange", "PAAQ.TS.Y.0016", "EXA", 2), ("Tsunami Watch", "yellow", "PAAQ.TS.A.0016", "NEW", 75)])
lv2 = {f: lv for f, lv, ev, zs, b in k2["counties"]}
# the watch runs from the Mexican border to Chignik Bay: 75 zones, of them 2 marine and 4 of British Columbia. California: the twelve counties of the 2024 warning and San Diego, Orange, Los Angeles,
# Ventura, Santa Barbara, San Luis Obispo and Monterey. Oregon: Curry, Coos, Douglas, Lane, Lincoln, Tillamook, Clatsop. Washington: Pacific, Grays Harbor, Jefferson, Clallam, San Juan, Island,
# Skagit, Snohomish, Whatcom. Alaska: fourteen boroughs from Ketchikan to Lake and Peninsula
check("the row is red; 51 counties: Aleutians West red, Aleutians East orange, 49 on watch", (k2["level"], k2["raw_level"], len(lv2), sorted(f for f, v in lv2.items() if v == "red"), sorted(f for f, v in lv2.items() if v == "orange"),
      len([f for f, v in lv2.items() if v == "yellow"])), ("red", "Warning", 51, ["02016"], ["02013"], 49))
check("the watch by state: 14 in Alaska, 19 in California, 7 in Oregon, 9 in Washington", [len([f for f, v in lv2.items() if v == "yellow" and f[:2] == s]) for s in ("02", "06", "41", "53")], [14, 19, 7, 9])
check("a county under two parts takes the higher, with that part's zones: Aleutians West is in the warning by three zones and in the advisory by a fourth (AKZ785)",
      [c for c in k2["counties"] if c[0] == "02016"], [("02016", "red", "Tsunami Warning", ["AKZ787", "AKZ795", "AKZ791"], T.BY_ZONE)])
check("Los Angeles on watch by its four coastal zones", [c[3] for c in k2["counties"] if c[0] == "06037"], [["CAZ362", "CAZ366", "CAZ367", "CAZ087"]])
check("marine and British Columbia zones tie nothing and are not unresolved", (k2["extra"]["other_zones"], k2["extra"]["unresolved"]), (["PZZ530", "PZZ531", "BCZ098", "BCZ099", "BCZ096", "BCZ097"], []))
# the real counties table still holds Valdez-Cordova (02261), which became the Chugach (02063) and Copper River census areas in 2019; the zone file has the new ones
old_list = T.build(T.parse_atom(kamchatka(2, "2025-07-30T00:19:26Z"))[0], T.parse_cap(raw("paaq_2025-07-29_2_cap.xml")), ZONES, (KNOWN - {"02063"}) | {"02261"})
check("a county list that holds the former Valdez-Cordova gets the Chugach zones under it, and nothing is unresolved",
      ([c for c in k2["counties"] if c[0] == "02063"], [c for c in old_list["counties"] if c[0] in ("02063", "02261")], len(old_list["counties"]), old_list["extra"]["unresolved"]),
      ([("02063", "yellow", "Tsunami Watch", ["AKZ731", "AKZ735", "AKZ728"], T.BY_ZONE)], [("02261", "yellow", "Tsunami Watch", ["AKZ731", "AKZ735", "AKZ728"], T.BY_ZONE)], 51, []))
k15 = T.build(T.parse_atom(kamchatka(15, "2025-07-30T13:20:08Z"))[0], T.parse_cap(raw("paaq_2025-07-29_15_cap.xml")), ZONES, KNOWN)
check("message 15: two cancelled stretches, a warning and three advisories in one message", [(s["event"], s["level"], s["vtec_action"], len(s["zones"])) for s in k15["extra"]["segments"]],
      [("Tsunami Cancellation", "none", "CAN", 4), ("Tsunami Cancellation", "none", "CAN", 2), ("Tsunami Warning", "red", "CON", 1), ("Tsunami Advisory", "orange", "CON", 18), ("Tsunami Advisory", "orange", "CON", 16), ("Tsunami Advisory", "orange", "CON", 3)])
lv15 = {f: lv for f, lv, ev, zs, b in k15["counties"]}
check("32 counties: Del Norte red, 31 orange; the cancelled stretch (Aleutians East) and the coast south of Rincon Point (Ventura, Los Angeles, Orange, San Diego) are gone",
      (len(lv15), sorted(f for f, v in lv15.items() if v == "red"), len([f for f, v in lv15.items() if v == "orange"]), [f in lv15 for f in ("02013", "06111", "06037", "06059", "06073")], lv15["02016"], lv15["06023"]),
      (32, ["06015"], 31, [False] * 5, "orange", "orange"))
check("the expiry is the latest among the parts still in force, not a cancelled part's", (k15["expires"], k15["areas"].count(";"), k15["event"]), ("2025-07-30T15:50:08Z", 3, "Tsunami Warning"))

# ---- NOT real: rewritten documents ----
test_msg = T.build(we, T.parse_cap(raw("paaq_2024-12-05_1_cap.xml").replace("<status>Actual</status>", "<status>Test</status>")), ZONES, KNOWN)
check("a test message (the 2024 warning with its status rewritten): no level, no county", (test_msg["level"], test_msg["raw_level"], test_msg["counties"], test_msg["extra"]["status"]), ("none", "Test: Warning", [], "Test"))
gone = T.build(we, T.parse_cap(raw("paaq_2024-12-05_1_cap.xml").replace("<value>CAZ101</value>", "<value>CAZ999</value>")), ZONES, KNOWN)
check("a land zone that is not in the file (rewritten) is unresolved and named; the other counties are tied", (len(gone["counties"]), "06015" in {c[0] for c in gone["counties"]}, gone["extra"]["unresolved"]), (14, False, ["CAZ999: not in the zone file"]))
guam_cap = raw("pheb_cap.xml").replace("<event>Tsunami Information</event>", "<event>Tsunami Warning</event>").replace("<expires>2026-12-18T23:42:32-00:00</expires>", "<expires>2026-12-19T01:42:32-00:00</expires>")
guam = T.build(dict(g, category="Warning"), T.parse_cap(guam_cap), ZONES, KNOWN)
check("a warning for Guam and the Marianas (the Pacific center's statement with its event rewritten): red, and tied to no county, because the county list holds none there; each is named",
      (guam["level"], guam["counties"], guam["extra"]["unresolved"]),
      ("red", [], ["GUZ001: Guam (66010) is not in the county list", "MPZ001: Rota (69100) is not in the county list", "MPZ002: Tinian (69120) is not in the county list", "MPZ003: Saipan (69110) is not in the county list",
                   "Tsunami Warning for ABOUT 16 MILES EAST OF GUGUAN: tied to no county"]))
hawaii_cap = raw("pheb_hawaii_2026-06-17_cap.xml").replace("<event>Tsunami Information</event>", "<event>Tsunami Warning</event>").replace("<expires>2026-06-17T13:18:29-00:00</expires>", "<expires>2026-06-17T15:18:29-00:00</expires>")
he = dict(g, office="PHEB", event="26168050", number=1, product="WEHW40", category="Warning", updated="2026-06-17T12:18:29Z", cap_url=None, bulletin_url=None)
hawaii = T.build(he, T.parse_cap(hawaii_cap), ZONES, KNOWN)
# by zones.dbx: Kauai (15007) zones 001, 003, 029 to 031; Honolulu (15003) 006, 007, 009, 032 to 035; Maui (15009) 016 to 018, 037 to 049; Hawaii (15001) 023, 026, 050 to 054.
# Kalawao County (15005) has no zone of its own
check("a warning for Hawaii (the statement of 2026-06-17 with its event rewritten): four counties, by the zones in the parameter", ([(c[0], c[1], len(c[3])) for c in hawaii["counties"]], hawaii["extra"]["unresolved"], hawaii["url"]),
      ([("15001", "red", 7), ("15003", "red", 7), ("15007", "red", 5), ("15009", "red", 16)], [], None))
threat = T.build(dict(g, category="Threat", product="WEPA40"), T.parse_cap(raw("pheb_cap.xml").replace("<event>Tsunami Information</event>", "<event>Tsunami Threat Message</event>")), ZONES, KNOWN)
check("a threat message for other countries (rewritten; none was seen): stored under its word, with no level and no county", (threat["message_id"], threat["raw_level"], threat["level"], threat["counties"]), ("ptwc:26352050:WEPA40", "Threat", "none", []))
coded = raw("paaq_2024-12-05_1_cap.xml")
a0, a1 = coded.index("<area>"), coded.index("</area>")
by_code = T.build(we, T.parse_cap(coded[:a0] + "<area><areaDesc>Del Norte and Humboldt</areaDesc><geocode><valueName>UGC</valueName><value>CAC015</value></geocode><geocode><valueName>SAME</valueName><value>006023</value></geocode>"
                                                      "<geocode><valueName>SAME</valueName><value>066010</value></geocode>" + coded[a1:]), ZONES, KNOWN)
check("county codes (rewritten: no document seen carries one): a UGC county code and a SAME code each give the county; one outside the list is named",
      (by_code["counties"], by_code["extra"]["unresolved"]), ([("06015", "red", "Tsunami Warning", ["CAC015"], T.BY_COUNTY_CODE), ("06023", "red", "Tsunami Warning", [], T.BY_COUNTY_CODE)], ["county code 66010: not in the county list"]))
# a box from 21 N to 22 N and 157 W to 159 W holds Honolulu's centre (21.4587 N, 157.9739 W) and not Maui's (20.7933 N, 156.3403 W)
boxed = T.build(we, T.parse_cap(coded[:a0].replace("<valueName>NWSUGC</valueName>", "<valueName>none</valueName>") + "<area><areaDesc>Oahu</areaDesc><polygon>21.0,-159.0 22.0,-159.0 22.0,-157.0 21.0,-157.0 21.0,-159.0</polygon>" + coded[a1:]), ZONES, KNOWN, T._centres())
check("a polygon and no code (rewritten: no document seen carries one): the counties whose centre is inside, and the polygon is the row's geometry",
      (boxed["counties"], boxed["geometry"]), ([("15003", "red", "Tsunami Warning", [], T.BY_POLYGON)], {"type": "MultiPolygon", "coordinates": [[[[-159.0, 21.0], [-159.0, 22.0], [-157.0, 22.0], [-157.0, 21.0], [-159.0, 21.0]]]]}))
def refused(text_):
    try: T.parse_cap(text_); return "read"
    except ValueError as e: return str(e)
check("a document that declares a DTD or an entity is refused unread",
      [refused('<?xml version="1.0"?><!DOCTYPE alert [<!ENTITY x SYSTEM "file:///etc/passwd">]>' + raw("paaq_cap.xml").split("?>", 1)[1]), refused(raw("paaq_cap.xml"))],
      ["the document declares a DTD or an entity; not read", "read"])

# ---- the Weather Service feed would key the same warning the same way ----
check("nws.py reads the same VTEC line to the id this feed gives in detail", N._key({"parameters": {"VTEC": ["/O.NEW.PAAQ.TS.W.0022.241205T1849Z-000000T0000Z/"]}, "sent": "2024-12-05T10:49:53-08:00"}), ("nws:PAAQ.TS.W.0022:2024", "NEW"))

# ---- polling. Requests are answered from this table; an exception is raised; an address not in it fails the test ----
web, asked = {}, []
real_fetch = http.fetch
def fetch(url, **kw):
    asked.append(url)
    if url not in web: raise AssertionError(f"asked for an address the test did not expect: {url}")
    if isinstance(web[url], Exception): raise web[url]
    return web[url].encode()
http.fetch = fetch
PAAQ, PHEB = T.FEEDS["PAAQ"], T.FEEDS["PHEB"]
def cap_url(day, event, n, product="WEAK51"): return f"https://www.tsunami.gov/events/PAAQ/{day}/{event}/{n}/{product}/PAAQCAP.xml"
def row(i): return (db.q("SELECT * FROM tsunami_messages WHERE message_id = ?", [i]) or [None])[0]
def tied(i): return {r["fips"]: r["level"] for r in db.q("SELECT fips, level FROM tsunami_message_counties WHERE message_id = ?", [i])}
def snap(): return (db.q("SELECT * EXCLUDE (fetched_at) FROM tsunami_messages ORDER BY 1"), db.q("SELECT * FROM tsunami_message_counties ORDER BY 1, 2"))
def alert_row(i): return db.q("SELECT status, level, severity, effective, expires, last_change FROM alerts WHERE alert_id = ?", [i])[0]
def hist(i): return [(r["change"], r["level"], r["from_level"]) for r in db.q("SELECT change, level, from_level FROM alert_history WHERE alert_id = ? ORDER BY recorded_at, changed_at", [i])]
T.ZONES_MIN_ROWS = 100                          # the sample has 125 pairs, the real file 4,875
WARN, AID = "ntwc:so1aq0:WEAK51", "tsunami:ntwc:so1aq0:WEAK51"
web.update({PHEB: raw("pheb_atom.xml"), g["cap_url"]: raw("pheb_cap.xml"), PAAQ: mendocino(1, "2024-12-05T18:49:53Z"), cap_url("2024/12/05", "so1aq0", 1): raw("paaq_2024-12-05_1_cap.xml"),
            T.ZONES_PAGE: RuntimeError("https://www.weather.gov/gis/ZoneCounty -> HTTP 503: busy")})

# the first pass, six minutes after the warning; the zone file cannot be fetched
at(2024, 12, 5, 18, 55)
check("first pass: both messages are new", sorted(T.poll()), [WARN, "ptwc:26352050:WEGM42"])
check("five requests: the zone page, each feed and each CAP document", asked, [T.ZONES_PAGE, PAAQ, cap_url("2024/12/05", "so1aq0", 1), PHEB, g["cap_url"]])
check("with no zone file the warning is stored, in force, and tied to no county", (row(WARN)["level"], row(WARN)["is_current"], tied(WARN), T.counts()), ("red", True, {}, {"in_force": 1, "messages": 2}))
check("and the pass says so", db.get_meta("tsunami:poll_warning"), "zone-to-county file not fetched (RuntimeError: https://www.weather.gov/gis/ZoneCounty -> HTTP 503: busy); no zone can be tied to a county until it is")
un = json.loads(db.get_meta("tsunami:unresolved"))
check("every land zone is counted as unresolved, and the warning as tied to no county: 11 zones and the part itself", (un["count"], un["examples"][0], un["zones_that_are_not_counties"]), (12, "ntwc:so1aq0:WEAK51 CAZ006: not in the zone file", 2))
check("no county, no alert", A.evaluate_feed(T), {"new": [], "open": [], "ended": []})
# the next pass gets the file. Neither listed file's date has come by this clock, so the earlier one is asked for
web[T.ZONES_PAGE] = PAGE; web[T.ZONES_DIR + "bp18mr25.dbx"] = raw("zones.dbx")
at(2024, 12, 5, 18, 57); del asked[:]
check("next pass: nothing new", T.poll(), [])
check("the zone file is fetched, and both messages are read again because the zones changed", asked, [T.ZONES_PAGE, T.ZONES_DIR + "bp18mr25.dbx", PAAQ, cap_url("2024/12/05", "so1aq0", 1), PHEB, g["cap_url"]])
check("the zone table", (db.q("SELECT count(*) n, count(DISTINCT zone) z FROM tsunami_zones")[0], {k: v for k, v in json.loads(db.get_meta("tsunami:zones")).items() if k != "tried"}),
      ({"n": 125, "z": 113}, {"file": "bp18mr25.dbx", "pairs": 125, "zones": 113, "bad_lines": 0, "loaded": "2024-12-05T18:57:00Z"}))
check("the warning now has its fifteen counties, and nothing is unresolved", (tied(WARN), db.get_meta("tsunami:poll_warning"), json.loads(db.get_meta("tsunami:unresolved"))),
      ({f: "red" for f in MENDOCINO}, "", {"count": 0, "examples": [], "zones_that_are_not_counties": 2}))
check("the file is kept under the cache folder", os.path.exists(os.path.join(str(C.CACHE), "tsunami", "bp18mr25.dbx")))
check("raw responses are kept", sorted({f.split("-", 1)[1] for f in os.listdir(os.path.join(str(C.CAPTURES), "tsunami"))}), ["PAAQ-atom.xml.gz", "PAAQ-cap.xml.gz", "PHEB-atom.xml.gz", "PHEB-cap.xml.gz"])
f = T.in_force()
check("in force: the warning, with its counties by name", ([(r["message_id"], r["level"], r["source"], len(r["counties"])) for r in f], [(c["name"], c["state"], c["zones"]) for c in f[0]["counties"] if c["fips"] in ("06023", "06055")]),
      ([(WARN, "red", "NWS National Tsunami Warning Center", 15)], [("Humboldt", "CA", "CAZ104, CAZ103"), ("Napa", "CA", "CAZ506")]))
check("in force for one county, and by level", (len(T.in_force(fips="06075")), len(T.in_force(fips="06037")), len(T.in_force(min_level="red")), len(T.messages())), (1, 0, 1, 2))

# the alert
recs = T.evaluate(watch)
check("one alert record", [(a["alert_id"], a["kind"], a["event"], a["severity"], a["level"], a["effective"], a["expires"], a["source"], a["lon"], a["lat"], a["geometry"], a["keep_onset"]) for a in recs],
      [(AID, "tsunami", "Tsunami Warning", "Warning", "red", "2024-12-05T18:44:24Z", "2024-12-05T20:49:53Z", "NWS National Tsunami Warning Center", -124.733, 40.348, None, True)])
a = recs[0]; d = a["detail"]
check("its counties are the watched ones the warning ties: Del Norte, Humboldt and San Francisco, not Napa (under the floor) nor Los Angeles (not warned)", a["counties"], {"06015": None, "06023": None, "06075": None})
check("its headline: the center's sentence, then the earthquake", a["headline"], "A tsunami Warning is now in effect which includes the coastal areas of California and Oregon from Davenport, California (10 miles NW of Santa Cruz) "
      "to Douglas/Lane Line, Oregon (10 miles SW of Florence). Magnitude 7.3 earthquake, 45 miles SW of Eureka, California, at 2024-12-05T18:44:24Z.")
check("detail: what the message is", (d["message_id"], d["hazard"], d["center"], d["center_name"], d["event_id"], d["product"], d["message_number"], d["source_id"], d["event"], d["raw_level"], d["message_level"], d["message_event"]),
      (WARN, "tsunami", "ntwc", "NWS National Tsunami Warning Center", "so1aq0", "WEAK51", 1, "PAAQ-1-so1aq0", "Tsunami Warning", "Warning", "red", "Tsunami Warning"))
check("detail: times, links and the earthquake", (d["onset"], d["updated"], d["url"], d["cap_url"], d["origin_name"], d["earthquake_time"], d["magnitude"], d["magnitude_type"], d["depth"]),
      ("2024-12-05T18:44:24Z", "2024-12-05T18:49:53Z", "https://www.tsunami.gov/events/PAAQ/2024/12/05/so1aq0/1/WEAK51/WEAK51.txt", "https://www.tsunami.gov/events/PAAQ/2024/12/05/so1aq0/1/WEAK51/PAAQCAP.xml",
       "45 miles SW of Eureka, California", "2024-12-05T18:44:24Z", 7.3, "Mwp", "13 kilometers"))
check("detail: each county's level, part, zones and tie", (d["levels"], d["events"]["06015"], d["zones"], d["basis"]["06075"], d["counties_tied"]),
      ({"06015": "red", "06023": "red", "06075": "red"}, "Tsunami Warning", {"06015": "CAZ101", "06023": "CAZ104, CAZ103", "06075": "CAZ006"}, T.BY_ZONE, 15))
check("detail: a sentence on how the counties are tied", d["counties_note"], "Counties are those a forecast zone named in the message lies in. The whole county is tied though only its shore is warned, and a zone can reach inland: "
      "Del Norte, CA Warning (CAZ101); Humboldt, CA Warning (CAZ104, CAZ103); San Francisco, CA Warning (CAZ006).")
check("detail: the link to the Weather Service feed's alert for the same warning", (d["vtec"], d["nws_alert_ids"], d["nws_alert_ids"][0] == N._key({"parameters": {"VTEC": [w1["infos"][0]["params"]["VTEC"]]}, "sent": "2024-12-05T10:49:53-08:00"})[0]),
      (["PAAQ.TS.W.0022"], ["nws:PAAQ.TS.W.0022:2024"], True))
check("no record when no tied county is watched", T.evaluate({"06037": 2.5e10, "53061": 9.0e9}), [])
check("stored by the alert code", A.evaluate_feed(T), {"new": [AID], "open": [AID], "ended": []})
al = next(x for x in A.current("all") if x["alert_id"] == AID)
check("the alert as the dashboard reads it", (al["kind"], al["level"], al["severity"], sorted(c["fips"] for c in al["counties"]), al["dollars_at_risk"], al["began"], al["found_running"], al["detail"]["origin_name"]),
      ("tsunami", "red", "Warning", ["06015", "06023", "06075"], 6.0e8 + 4.0e7 + 3.0e7, "2024-12-05T18:44:24Z", False, "45 miles SW of Eureka, California"))

# a pass that changes nothing
at(2024, 12, 5, 18, 59); del asked[:]
before = (snap(), db.q("SELECT * FROM alerts ORDER BY 1"), db.q("SELECT * FROM alert_history ORDER BY 1, 2"))
check("nothing new, and two requests: neither entry has changed", (T.poll(), asked), ([], [PAAQ, PHEB]))
check("the same alert; no time and no history row written", (A.evaluate_feed(T), (snap(), db.q("SELECT * FROM alerts ORDER BY 1"), db.q("SELECT * FROM alert_history ORDER BY 1, 2")) == before), ({"new": [], "open": [AID], "ended": []}, True))

# REAL message 2, the continuation
at(2024, 12, 5, 19, 26); del asked[:]
web[PAAQ] = mendocino(2, "2024-12-05T19:24:52Z"); web[cap_url("2024/12/05", "so1aq0", 2)] = raw("paaq_2024-12-05_2_cap.xml")
check("message 2 is not a new row; one CAP document is fetched", (T.poll(), asked), ([], [PAAQ, cap_url("2024/12/05", "so1aq0", 2), PHEB]))
x = row(WARN)
check("the row is refreshed: number, id, times; the start is still the earthquake", (x["message_number"], x["source_id"], x["sent"], x["onset"], x["expires"], x["level"], len(tied(WARN))),
      (2, "PAAQ-2-so1aq0", D(2024, 12, 5, 19, 24, 52), D(2024, 12, 5, 18, 44, 24), D(2024, 12, 5, 21, 24, 52), "red", 15))
check("the same alert, with the later expiry and no new history", (A.evaluate_feed(T), alert_row(AID)["expires"], hist(AID)), ({"new": [], "open": [AID], "ended": []}, "2024-12-05T21:24:52Z", [("opened", "red", None)]))

# ---- failures end nothing ----
good = dict(web); before = snap(); open_before = db.q("SELECT * FROM alerts ORDER BY 1")
at(2024, 12, 5, 19, 28); web[PAAQ] = RuntimeError("https://www.tsunami.gov/events/xml/PAAQAtom.xml -> timed out")
check("the National center's feed times out and the Pacific center's answers: the pass goes on", T.poll(), [])
check("and says so", db.get_meta("tsunami:poll_warning"), "PAAQ feed not read (RuntimeError: https://www.tsunami.gov/events/xml/PAAQAtom.xml -> timed out); its rows are as the last good pass left them")
check("the warning is still in force with its counties, and its alert open and unchanged", (snap(), A.evaluate_feed(T), db.q("SELECT * FROM alerts ORDER BY 1")), (before, {"new": [], "open": [AID], "ended": []}, open_before))
web[PHEB] = RuntimeError("https://www.tsunami.gov/events/xml/PHEBAtom.xml -> HTTP 503: busy")
try: T.poll(); raised = None
except RuntimeError as e: raised = str(e)
check("neither feed answers: the pass raises, for the server to record", raised, "PAAQ feed not read (RuntimeError: https://www.tsunami.gov/events/xml/PAAQAtom.xml -> timed out); its rows are as the last good pass left them; "
      "PHEB feed not read (RuntimeError: https://www.tsunami.gov/events/xml/PHEBAtom.xml -> HTTP 503: busy); its rows are as the last good pass left them")
check("and nothing has changed", (snap(), db.q("SELECT * FROM alerts ORDER BY 1")), (before, open_before))
web.update(good)
for what, reply in (("a reply that is not XML", "<html>busy"), ("a feed with no entry", raw("paaq_atom.xml").split("<entry>")[0] + "</feed>"),
                    ("an entry whose address names no event", mendocino(2, "2024-12-05T19:24:52Z").replace("/events/PAAQ/2024/12/05/so1aq0/2/WEAK51/", "/somewhere/else/")),
                    ("a feed that declares an entity", mendocino(2, "2024-12-05T19:24:52Z").replace("<feed ", '<!DOCTYPE feed [<!ENTITY x "y">]><feed ', 1))):
    web[PAAQ] = reply; T.poll()
    check(f"{what} is a failure of that feed, not a reading that the warning is gone", (db.get_meta("tsunami:poll_warning")[:20], snap() == before, A.evaluate_feed(T)["open"]), ("PAAQ feed not read (", True, [AID]))
# a later message whose CAP document cannot be fetched. NOT real: message 2's entry with a later time and number
web[PAAQ] = mendocino(4, "2024-12-05T19:40:00Z"); web[cap_url("2024/12/05", "so1aq0", 4)] = RuntimeError("PAAQCAP.xml -> HTTP 500")
at(2024, 12, 5, 19, 41); del asked[:]; T.poll()
check("a new message whose CAP document fails: the stored row keeps its level and counties, and the pass says so", (asked, snap() == before, db.get_meta("tsunami:poll_warning"), A.evaluate_feed(T)["open"]),
      ([PAAQ, cap_url("2024/12/05", "so1aq0", 4), PHEB], True, "PAAQ CAP document not read (RuntimeError: PAAQCAP.xml -> HTTP 500); the stored row is kept", [AID]))
del asked[:]; T.poll()
check("and it is asked for again on the next pass", asked, [PAAQ, cap_url("2024/12/05", "so1aq0", 4), PHEB])
for bad_link in ("http://www.tsunami.gov", "https://www.tsunami.gov.evil.example", "https://www.tsunami.gov@evil.example", "file://", "http://169.254.169.254"):
    web[PAAQ] = mendocino(4, "2024-12-05T19:40:00Z").replace('href="https://www.tsunami.gov/events/PAAQ/2024/12/05/so1aq0/4/WEAK51/PAAQCAP.xml"', f'href="{bad_link}/events/PAAQ/2024/12/05/so1aq0/4/WEAK51/PAAQCAP.xml"')
    del asked[:]; T.poll()
    check(f"a CAP link that is not https on the centers' site is never asked for: {bad_link}", (asked, "the CAP link is not an https address on www.tsunami.gov; not fetched" in db.get_meta("tsunami:poll_warning"), snap() == before), ([PAAQ, PHEB], True, True))
web.update(good); T.poll()
check("both answer again: the warning clears", (db.get_meta("tsunami:poll_warning"), snap() == before), ("", True))

# ---- pushed off the feed by another message. NOT a real sequence: the statement of 2026-12-18 served in 2024 ----
web[PAAQ] = raw("paaq_atom.xml"); web[k["cap_url"]] = raw("paaq_cap.xml")
at(2024, 12, 5, 19, 45)
check("another message takes the feed: it is a new row", T.poll(), ["ntwc:tq8rv9:WEAK53"])
check("the warning has left the feed and has not reached its expiry (21:24:52): still in force, alert open", (row(WARN)["is_current"], A.evaluate_feed(T)["open"]), (True, [AID]))
at(2024, 12, 5, 21, 25); T.poll()
check("past its expiry and still off the feed: no longer in force, and its alert ends. This is the rule's weak side: the real warning could still stand", (row(WARN)["is_current"], A.evaluate_feed(T)), (False, {"new": [], "open": [], "ended": [AID]}))
web.update(good); at(2024, 12, 5, 21, 27); T.poll()
check("back on the feed: in force again, and the alert reopens under the same id", (row(WARN)["is_current"], A.evaluate_feed(T), hist(AID)), (True, {"new": [], "open": [AID], "ended": []}, [("opened", "red", None), ("closed", "red", None), ("reopened", "red", None)]))
# a feed that goes on listing a message for more than a day with no update
at(2024, 12, 6, 19, 25); T.poll()
check("24 hours and one minute after its last message, still listed: no longer in force", (row(WARN)["is_current"], A.evaluate_feed(T)["ended"]), (False, [AID]))
at(2024, 12, 5, 21, 29); T.poll(); A.evaluate_feed(T)

# REAL message 3, the cancellation
at(2024, 12, 5, 19, 56)
web[PAAQ] = mendocino(3, "2024-12-05T19:54:32Z", "Information"); web[cap_url("2024/12/05", "so1aq0", 3)] = raw("paaq_2024-12-05_3_cap.xml")
check("the cancellation is the same row", T.poll(), [])
x = row(WARN)
check("no level, not in force, no county; the row stays", (x["level"], x["raw_level"], x["event"], x["is_current"], x["message_number"], tied(WARN), T.counts()), ("none", "Cancellation", "Tsunami Cancellation", False, 3, {}, {"in_force": 0, "messages": 3}))
check("its alert ends", (A.evaluate_feed(T), alert_row(AID)["status"]), ({"new": [], "open": [], "ended": [AID]}, "ENDED"))

# ---- REAL: Kamchatka, through the poller. A watch becomes a warning as the same alert ----
KAM, KID = "ntwc:t06p1k:WEAK51", "tsunami:ntwc:t06p1k:WEAK51"
at(2025, 7, 29, 23, 40); del asked[:]
web[PAAQ] = kamchatka(1, "2025-07-29T23:35:37Z", "Advisory"); web[cap_url("2025/07/29", "t06p1k", 1)] = raw("paaq_2025-07-29_1_cap.xml")
check("message 1 is a new row", T.poll(), [KAM])
check("the zone table is 236 days old, so the page is read again; it names the same file, which is in the cache and is not fetched", (asked, json.loads(db.get_meta("tsunami:zones"))["loaded"]),
      ([T.ZONES_PAGE, PAAQ, cap_url("2025/07/29", "t06p1k", 1), PHEB], "2025-07-29T23:40:00Z"))
check("an advisory for Aleutians West: an alert at orange", (A.evaluate_feed(T), alert_row(KID)["level"], alert_row(KID)["severity"], db.q("SELECT fips FROM alert_counties WHERE alert_id = ?", [KID])),
      ({"new": [KID], "open": [KID], "ended": []}, "orange", "Advisory", [{"fips": "02016"}]))
at(2025, 7, 30, 0, 25)
web[PAAQ] = kamchatka(2, "2025-07-30T00:19:26Z"); web[cap_url("2025/07/29", "t06p1k", 2)] = raw("paaq_2025-07-29_2_cap.xml")
check("message 2 refreshes the row: 51 counties", (T.poll(), len(tied(KAM)), row(KAM)["level"]), ([], 51, "red"))
a = T.evaluate(watch)[0]
check("six watched counties: Aleutians West under the warning, five on watch; San Francisco, Los Angeles and Snohomish among them",
      (a["level"], a["event"], a["detail"]["levels"]), ("red", "Tsunami Warning", {"02016": "red", "06015": "yellow", "06023": "yellow", "06037": "yellow", "06075": "yellow", "53061": "yellow"}))
check("its headline is the warning part's", a["headline"], "A tsunami Warning is now in effect which includes the coastal areas of Alaska from Samalga Pass, Alaska (30 miles SW of Nikolski) to Attu, Alaska. "
      "Magnitude 8.8 earthquake, 315 miles SW of Bering I., Komandorski, at 2025-07-29T23:24:56Z.")
check("each part that touches a watched county gives its VTEC key", (a["detail"]["vtec"], a["detail"]["nws_alert_ids"], a["detail"]["message_level"]), (["PAAQ.TS.W.0016", "PAAQ.TS.A.0016"], ["nws:PAAQ.TS.W.0016:2025", "nws:PAAQ.TS.A.0016:2025"], "red"))
ca = T.evaluate({f: 1.0 for f in ("06015", "06037", "06075")})[0]
check("to a watch list with only California the same message is a watch, yellow, with the watch part's headline and key",
      (ca["level"], ca["event"], ca["severity"], ca["headline"][:72], ca["detail"]["vtec"], ca["detail"]["message_level"], ca["detail"]["message_event"]),
      ("yellow", "Tsunami Watch", "Watch", "A tsunami Watch is now in effect which includes the coastal areas of Cal", ["PAAQ.TS.A.0016"], "red", "Tsunami Warning"))
check("the same alert, raised from orange to red", (A.evaluate_feed(T), alert_row(KID)["level"], alert_row(KID)["last_change"], alert_row(KID)["effective"], hist(KID)),
      ({"new": [], "open": [KID], "ended": []}, "red", "raised", "2025-07-29T23:24:56Z", [("opened", "orange", None), ("raised", "red", "orange")]))
at(2025, 7, 30, 13, 25)
web[PAAQ] = kamchatka(15, "2025-07-30T13:20:08Z"); web[cap_url("2025/07/29", "t06p1k", 15)] = raw("paaq_2025-07-29_15_cap.xml")
check("message 15: 32 counties", (T.poll(), len(tied(KAM)), tied(KAM)["06015"], tied(KAM)["02016"], "06037" in tied(KAM)), ([], 32, "red", "orange", False))
a = T.evaluate(watch)[0]
check("five watched counties; Del Norte is now under the warning and Los Angeles is out", (a["level"], a["detail"]["levels"], a["headline"][:98]),
      ("red", {"02016": "orange", "06015": "red", "06023": "orange", "06075": "orange", "53061": "orange"}, "The tsunami Warning remains in effect for the coastal areas of California from Humboldt/Del Norte "))
check("to a watch list with only Aleutians West it has come down from red to orange", (lambda x: (x["level"], x["event"], x["detail"]["vtec"]))(T.evaluate({"02016": 1.0})[0]), ("orange", "Tsunami Advisory", ["PAAQ.TS.Y.0016"]))
check("the alert stays red and loses Los Angeles", (A.evaluate_feed(T)["open"], alert_row(KID)["level"], [r["fips"] for r in db.q("SELECT fips FROM alert_counties WHERE alert_id = ? ORDER BY 1", [KID])], hist(KID)[-1]),
      ([KID], "red", ["02016", "06015", "06023", "06075", "53061"], ("raised", "red", "orange")))

# ---- NOT real: a Hawaii warning from the Pacific center through the poller (the statement of 2026-06-17 with its event and its feed entry rewritten) ----
at(2026, 6, 17, 12, 20); del asked[:]
hw_cap = "https://www.tsunami.gov/events/PHEB/2026/06/17/26168050/1/WEHW40/PHEBCAP.xml"
web[PHEB] = raw("pheb_atom.xml").replace("/events/PHEB/2026/12/18/26352050/1/WEGM42/", "/events/PHEB/2026/06/17/26168050/1/WEHW40/").replace("<strong>Category:</strong> Information", "<strong>Category:</strong> Warning").replace("2026-12-18T22:42:32Z", "2026-06-17T12:18:29Z")
web[hw_cap] = hawaii_cap; web[T.ZONES_DIR + "bp16ap26.dbx"] = raw("zones.dbx")
web[PAAQ] = raw("paaq_atom.xml")
check("a new row from the Pacific center", T.poll(), ["ptwc:26168050:WEHW40"])
check("by this clock the page's newer file has come: it is fetched, and every listed message is read again", asked, [T.ZONES_PAGE, T.ZONES_DIR + "bp16ap26.dbx", PAAQ, k["cap_url"], PHEB, hw_cap])
check("four Hawaii counties; the alert holds the one that is watched", (tied("ptwc:26168050:WEHW40"), A.evaluate_feed(T)["new"], db.q("SELECT fips FROM alert_counties WHERE alert_id = 'tsunami:ptwc:26168050:WEHW40'")),
      ({"15001": "red", "15003": "red", "15007": "red", "15009": "red"}, ["tsunami:ptwc:26168050:WEHW40"], [{"fips": "15003"}]))
al = next(x for x in A.current("all") if x["alert_id"] == "tsunami:ptwc:26168050:WEHW40")
check("its source and its key for the other feed: the statement carries no VTEC line, so none", (al["source"], al["detail"]["center"], al["detail"]["vtec"], al["detail"]["nws_alert_ids"], al["detail"]["zones"]["15003"][:14]),
      ("NWS Pacific Tsunami Warning Center", "ptwc", [], [], "HIZ006, HIZ007"))
check("the Kamchatka row left the feed a year ago and is long past its expiry: its alert has ended", alert_row(KID)["status"], "ENDED")

# ---- a seed: the zone file and both messages again, and a line saying what is held ----
at(2026, 12, 20, 13, 0); del asked[:]
web[PHEB] = raw("pheb_atom.xml"); web[T.ZONES_PAGE] = PAGE
line = T.seed()
check("a seed asks for the page (the file is in the cache) and reads both messages again", asked, [T.ZONES_PAGE, PAAQ, k["cap_url"], PHEB, g["cap_url"]])
check("its summary", line, "5 tsunami messages held, 0 in force; latest: ptwc Information (2026-12-18T22:42:32Z) Tsunami Information Statement Number 1: magnitude 5.6 earthquake, ABOUT 16 MILES EAST OF GUGUAN; "
      "ntwc Information (2026-12-18T13:05:56Z) Tsunami Information Statement Number 1: magnitude 7.2 earthquake, near the Kuril Islands, Russia; zone file bp16ap26.dbx: 113 zones, 125 zone and county pairs; "
      "0 unresolved, 0 marine or foreign zones")
check("every alert has ended", (A.evaluate_feed(T)["open"], T.counts()), ([], {"in_force": 0, "messages": 5}))
web[T.ZONES_PAGE] = "<html>moved</html>"; at(2027, 2, 1, 0, 0); T.poll()
check("a zone page with no file on it, with a copy in the table: the stored copy is used, the pass says so, and it is not asked again for an hour",
      (db.get_meta("tsunami:poll_warning"), db.q("SELECT count(*) n FROM tsunami_zones")[0]["n"]),
      ("zone-to-county file not fetched (RuntimeError: the Weather Service page lists no zone-to-county file); the stored copy is used", 125))
del asked[:]; at(2027, 2, 1, 0, 30); T.poll(); half = list(asked); del asked[:]; at(2027, 2, 1, 1, 1); T.poll()
check("half an hour later it is not asked for; after an hour it is", (half, asked), ([PAAQ, PHEB], [T.ZONES_PAGE, PAAQ, PHEB]))
http.fetch = real_fetch

print(f"tsunami: {n_checks} checks, FAILED " + ", ".join(fails) if fails else f"tsunami: all {n_checks} checks passed")
sys.exit(1 if fails else 0)
