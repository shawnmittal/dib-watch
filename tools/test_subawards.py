"""Offline check of the subawards feed: reading a subaward record, the three rules that set wrong amounts aside, net
figures with de-obligations, records listed twice, county totals, placing towns with the gazetteer, the rows written to
sites and site_figures, and how an alert picks those sites up.
Run:  .venv/bin/python tools/test_subawards.py      (no network; uses a throwaway data folder)

The samples under tests/fixtures/subawards/ are real replies saved from the live run of 2026-12-20, cut down:
  up.json, down.json   26 subaward records as the search returned them (23 of $1M or more, one of them listed twice,
                       and 3 de-obligations), cut to the fields the feed reads. The subrecipient's street address is
                       not among them: the feed drops it before anything is kept.
  counts.json, sums.json, geography.json   the source's own counts and sums for the whole pull, and its county totals
                       for the counties in the sample
  awards.json          USAspending's page for three prime awards, cut to the figures read (the full page also carries
                       officers' names and pay, which the feed never keeps)
  place.txt, cousubs.txt, zcta.txt   lines of the Census Gazetteer 2025 files; place-2024.txt, two lines in the older layout
  counties.geojson, counties.json    ten counties as the seed job writes them: shapes, and name, state and centre
The figures checked were added up by hand from those files."""
import atexit, gzip, json, os, shutil, sys, tempfile
from urllib.parse import unquote
tmp = tempfile.mkdtemp(prefix="dib-subawards-"); atexit.register(shutil.rmtree, tmp, ignore_errors=True)
os.environ["DIB_DATA"] = tmp                      # before any dibwatch import: config reads it once
for k in ("DIB_DB", "DIB_USERS_DB"): os.environ.pop(k, None)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from dibwatch import config as C, db, geo, sites as S
from dibwatch.feeds import subawards as SA

fails = []; n_checks = 0
def check(what, got, want=True):
    global n_checks
    n_checks += 1
    if got != want: fails.append(what); print(f"FAIL {what}: got {got!r}, want {want!r}")
def near(what, got, want, tol=0.006):
    global n_checks
    n_checks += 1
    if got is None or abs(got - want) > tol: fails.append(what); print(f"FAIL {what}: got {got!r}, want {want!r}")
def fx(name):
    with open(C.FIXTURES / "subawards" / name, encoding="utf-8") as f: return json.load(f) if name.endswith("json") else f.read()
q = db.q
one = lambda sql, p=None: list(q(sql, p)[0].values())[0]
up, down = fx("up.json")["results"], fx("down.json")["results"]
row = lambda sid, usd, rows=up: next(x for x in rows if x["Sub-Award ID"] == sid and x["Sub-Award Amount"] == usd)

# ---- the network, replaced by the saved replies ----
asked = []
def fake_post(path, body=None):
    asked.append(path)
    amounts = ((body or {}).get("filters") or {}).get("award_amounts"); which = "all" if not amounts else "up" if "lower_bound" in amounts[0] else "down"
    if path == "search/spending_by_award/": return {"results": (up if body["order"] == "desc" else down) if body["page"] == 1 else []}
    if path == "search/spending_by_award_count/": return fx("counts.json")[which]
    if path == "search/spending_over_time/": return fx("sums.json")[which]
    if path == "search/spending_by_geography/": return fx("geography.json")
    if path.startswith("awards/"):
        a = fx("awards.json").get(unquote(path[7:-1]))
        if a: return a
        raise RuntimeError(f"{SA.API}{path} -> HTTP 404: no such award")
    raise AssertionError(f"unexpected request {path}")
SA._post = fake_post
SA._download = lambda kind: fx(f"{kind}.txt")

# ---- a made-up database: the ten counties, three of them above the spend floor ----
db.connect()
db.w("CREATE TABLE counties (fips VARCHAR, name VARCHAR, state VARCHAR, lon DOUBLE, lat DOUBLE)")
db.w("INSERT INTO counties VALUES (?,?,?,?,?)", fx("counties.json"), many=True)
db.w("INSERT INTO all_spend VALUES ('all','48439','TARRANT',6.3e10,0.05,1), ('all','06037','LOS ANGELES',3.8e10,0.03,2), ('all','09001','FAIRFIELD',1.0e7,0.0001,900)")
db.w("CREATE TABLE county_spend (sector VARCHAR, fips VARCHAR, usa_name VARCHAR, amount DOUBLE, share DOUBLE, rank INTEGER)")
db.w("INSERT INTO county_spend VALUES ('aero','48113','DALLAS',2.0e7,0.001,5), ('semis','48113','DALLAS',1.0e7,0.001,5), ('aero','08041','EL PASO',2.0e7,0.001,6)")
centres = {r["fips"]: (r["name"], r["state"], r["lon"], r["lat"]) for r in q("SELECT * FROM counties")}
find = SA.county_finder(fx("counties.geojson"), centres)
C.GEO.mkdir(parents=True, exist_ok=True); shutil.copy(C.FIXTURES / "subawards" / "counties.geojson", C.GEO / "counties.geojson")   # where the seed job writes the county shapes

# ---- one record ----
x = row("6538818664", 54988234.0); r = SA.parse_row(x)
check("a record: who was paid, by whom, under which award", (r["subrecipient"], r["uei"], r["prime_recipient"], r["prime_award_id"], r["prime_internal_id"]),
      ("GOODRICH CORPORATION", "M5F4KN9X3757", "LOCKHEED MARTIN CORPORATION", "N0001923C0003", "CONT_AWD_N0001923C0003_9700_-NONE-_-NONE-"))
check("a record: amount, date, the prime award's NAICS and the sector it falls in", (r["usd"], r["day"], r["naics"], r["sector"]), (54988234.0, "2024-04-01", "336411", "aero"))
check("a record: the place of performance, with the county the record names", r["pop"], {"country": "USA", "state": "TX", "town": "HALTOM CITY", "zip": "76137", "fips": "48439"})
check("NAICS to sector: by the codes in config.SECTORS", [SA.sector_of(n) for n in ("336414", "336611", "336992", "332993", "334413", "334511", "541330", None)], ["aero", "ships", "vehicles", "munitions", "semis", None, None, None])
check("a place the prime did not give", SA._where({"location_country_code": "USA", "state_code": None, "city_name": None, "county_code": None, "zip5": None}), {"country": "USA", "state": None, "town": None, "zip": None, "fips": None})
check("a county is named only for a state the county list holds", (SA._where({"location_country_code": "USA", "state_code": "GU", "city_name": "DEDEDO", "county_code": "010"})["fips"], SA._where({"location_country_code": "ARE", "city_name": "DUBAI"})["fips"]), (None, None))
with_address = dict(x, **{SA.SUB: dict(x[SA.SUB], address_line1="1 MADE UP STREET")})
check("the street address is dropped before a page is kept", "MADE UP" in json.dumps(SA._trim_page({"results": [with_address]})), False)
check("and a record reads the same with or without it", SA.parse_row(with_address), r)
check("no sample holds a street address", "address" in json.dumps([up, down]), False)

# ---- where a record is put ----
def located(sid, usd, rows=up):
    r = SA.parse_row(row(sid, usd, rows)); why = SA.locate(r); return why, r["basis"], r["town"], r["state"], r["zip"], r["named"]
check("a place of performance is used when the record gives one", located("355708", 13328222.6), (None, "performed", "FT WORTH", "TX", "76179", "48439"))
check("a record with no place of performance goes to the subrecipient's address", located("2754647-00", 49729676.0), (None, "subrecipient", "HALTOM CITY", "TX", "76137", "48439"))
check("an address with no county code names no county", located("A000102880", 20420117.0), (None, "subrecipient", "GRAND PRAIRIE", "TX", "75052", None))
check("a subrecipient abroad and no place of performance: not placed", located("L5CPKG0205 MOD3", 2046266.45)[:2], (SA.ABROAD, None))
check("no place at either end: not placed", located("13SEA 212521", 4513645.0)[:2], (SA.NO_PLACE, None))
check("Guam is not in the county list", located("09.07.16", 2104495.66)[:4], (SA.NOT_MAPPED, "subrecipient", "DEDEDO", "GU"))

# ---- records listed twice ----
rows, info = SA.collect({"up": up, "down": down})
check("rows read, in each direction", info["source_rows"], {"up": 23, "down": 3})
check("25 different records: one is listed twice and counted once", (info["distinct"], info["repeats"], [(r["subrecipient"], r["usd"], r["reports"]) for r in rows if r["reports"] > 1]), (25, 1, [("THE ELECTRIC HEATER CO", 2038203.2, 2)]))
near("the dollars of the repeat", info["repeats_usd"], 2038203.20)
near("everything read, repeats and wrong amounts included", info["read_usd"], 15013560465.57)
check("largest first", [r["usd"] for r in rows[:3]] + [rows[-1]["usd"]], [6580183271.0, 4203176897.0, 4106662315.0, -82075264.0])

# ---- the three rules for wrong amounts ----
by_id = lambda sid, usd: next(r for r in rows if r["subaward_id"] == sid and r["usd"] == usd)
check("rule 1: the amount is the subaward's own number", (SA.own_number(by_id("6580183271", 6580183271.0)), SA.own_number(by_id("4106502955", 1121498.2)), SA.own_number({"subaward_id": "15", "usd": 15.0})), (True, False, False))
check("the prime's order numbers, by length and first four digits", SA.families(rows)["LOCKHEED MARTIN CORPORATION"], {(10, "6538"): 1, (10, "6580"): 1, (10, "4106"): 4, (10, "6537"): 2})
ids, over = SA.to_check(rows)
check("prime awards whose page is read: those of records of $50M or more, largest first, the own-number record left out", (ids, over),
      (["CONT_AWD_W31P4Q23C0036_9700_-NONE-_-NONE-", "CONT_AWD_W31P4Q24C0022_9700_-NONE-_-NONE-", "CONT_AWD_N0001923C0003_9700_-NONE-_-NONE-"], 0))
cache = C.CACHE / SA.NAME / "test"
awards = SA._awards(cache, rows)
check("an award's page, cut to the figures read", awards["CONT_AWD_W31P4Q23C0036_9700_-NONE-_-NONE-"], {"id": "CONT_AWD_W31P4Q23C0036_9700_-NONE-_-NONE-", "obligations": 2064842083.0, "potential": 2876138192.77, "subaward_count": 287, "total_subaward_usd": 4436137717.0})
ghost = dict(by_id("6538818664", 54988234.0), prime_internal_id="CONT_AWD_NOT_THERE", usd=6.0e7)
check("an award the source has no page for is left out, and asked for once", (SA._awards(cache, [ghost]), SA._awards(cache, [ghost]), asked.count("awards/CONT_AWD_NOT_THERE/")), ({}, {}, 1))
SA.screen(rows, awards)
check("set aside, with the reason", {(r["subrecipient"], r["usd"]): r["left"] for r in rows if r["left"]},
      {("NORTHROP GRUMMAN SYSTEMS CORPORATION", 6580183271.0): SA.OWN_NUMBER, ("LEADING TECHNOLOGY COMPOSITES INC", 4106662315.0): SA.ORDER_NUMBER, ("TRIO MANUFACTURING INC", 4203176897.0): SA.OVER_PRIME})
check("rule 2 says which numbers the amount is like", by_id("FYAQJSR3A631", 4106662315.0)["note"], "4 subaward numbers of LOCKHEED MARTIN CORPORATION have 10 digits and begin 4106")
check("rule 3 gives both figures", by_id("DNRBCSK2PEG1", 4203176897.0)["note"], "prime award W31P4Q23C0036 is $2.88B with all options; this record is $4.20B")
check("rule 3 leaves a record under the award's value alone: same award, $23.2M", by_id("4203132572", 23171880.0)["left"], None)
check("a de-obligation of $82.1M under a $24.8B award is kept", by_id("6537910684", -82075264.0)["left"], None)
small = [dict(by_id("4203132572", 23171880.0), usd=4.9e7), dict(by_id("4203132572", 23171880.0), usd=-3.0e9, key="neg")]
SA.screen(small, {"CONT_AWD_W31P4Q23C0036_9700_-NONE-_-NONE-": {"obligations": 1.0e6, "potential": 2.0e6}})
check("rule 3 is for records of CHECK_USD or more, in either direction", [r["left"] for r in small], [None, SA.OVER_PRIME])

# ---- the gazetteer ----
check("names, as records and the gazetteer write them", [SA.town_key(n) for n in ("FT. WORTH", "Fort Worth", "N CHARLESTON", "St. Louis", "MT VERNON", "EGLIN AFB", "Wilkes-Barre", "O'FALLON")],
      ["fort worth", "fort worth", "north charleston", "saint louis", "mount vernon", "eglin air force base", "wilkes barre", "ofallon"])
check("spellings tried for a record's town", SA.town_keys("CRANBERRY TWP"), ["cranberry township", "cranberry", "cranberrytownship", "cranberry township city", "cranberry township town"])
check("the Census descriptor comes off, and joined names are also found by their first part",
      [SA.gaz_names(n) for n in ("Fort Worth city", "Nashville-Davidson metropolitan government (balance)", "San Buenaventura (Ventura) city", "Urban Honolulu CDP", "Franklin township", "Lake of the Woods CDP")],
      [("Fort Worth", ["fort worth"]), ("Nashville-Davidson", ["nashville davidson", "nashville"]), ("San Buenaventura (Ventura)", ["san buenaventura ventura", "san buenaventura", "ventura"]),
       ("Urban Honolulu", ["urban honolulu", "honolulu"]), ("Franklin", ["franklin"]), ("Lake of the Woods", ["lake of the woods"])])
gaz = SA.parse_gazetteer(fx("place.txt"), "place")
check("a place: position, kind, land area, name and code", gaz[("TX", "fort worth")], [(-97.34857, 32.78195, "place", 911703455.0, "Fort Worth", "4827000")])
check("the layout of earlier years reads the same", SA.parse_gazetteer(fx("place-2024.txt"), "place")[("TX", "haltom city")][0][:2], gaz[("TX", "haltom city")][0][:2])
for k, v in SA.parse_gazetteer(fx("cousubs.txt"), "cousub").items(): gaz.setdefault(k, []).append(v[0]) if len(v) == 1 else gaz.setdefault(k, []).extend(v)
check("county subdivisions: the legal ones are kept, the statistical one is not", (len(gaz[("NJ", "franklin")]), gaz[("CT", "stratford")][0][2:6], [e[2] for e in gaz[("TX", "fort worth")]]), (5, ("cousub", 45275801.0, "Stratford", "0912074190"), ["place"]))
hit = lambda st, town: next((gaz[(st, k)][0][4] for k in SA.town_keys(town) if (st, k) in gaz), None)
check("found under another spelling", [hit("VA", "MC LEAN"), hit("ID", "BOISE"), hit("MA", "BRAINTREE"), hit("MO", "ST LOUIS"), hit("CA", "VENTURA"), hit("HI", "HONOLULU"), hit("TN", "NASHVILLE"), hit("TX", "FORTH WORTH")],
      ["McLean", "Boise City", "Braintree Town", "St. Louis", "San Buenaventura (Ventura)", "Urban Honolulu", "Nashville-Davidson", None])
zcta = SA.parse_zcta(fx("zcta.txt"))
check("a ZIP code area's centre", (zcta["76179"], len(zcta)), ((-97.43428, 32.90992), 5))
check("the county a point falls in", [find(-97.34857, 32.78195, "TX"), find(-97.02074, 32.67893, "TX"), find(-73.12799, 41.20569, "CT"), find(-77.18045, 39.08923, "MA")], ["48439", "48113", "09001", None])
franklin = gaz[("NJ", "franklin")]; pick = lambda cands, named: (lambda e: e and (e[2], e[5]))(SA.choose(cands, named, centres, find))
check("five Franklins in New Jersey: the one in the county the record names", (pick(franklin, "34035"), pick(franklin, "34015"), pick(franklin, "34037")), (("cousub", "3403524900"), ("cousub", "3401524840"), ("place", "3424930")))
check("with no county named: a place before a county subdivision", pick(franklin, None), ("place", "3424930"))
check("a place before a district of the same name in the same county", pick(gaz[("VA", "springfield")], "51059"), ("place", "5174592"))
check("a town of that name 100 km and more from the county the record names is another town", (pick(gaz[("VA", "springfield")], "51003"), round(geo.km(-77.18392, 38.78157, centres["51003"][2], centres["51003"][3]))), (None, 146))

# ---- counties and site keys for the records ----
found = SA.place(rows, gaz, zcta, centres, find)
got = lambda sid, usd: (lambda r: (r["fips"], r["fips_basis"], r["spot"] and r["spot"][0], r["left"]))(by_id(sid, usd))
check("FT WORTH: the gazetteer's Fort Worth, in the county the record names", got("355708", 13328222.6), ("48439", "record", "town", None))
check("FORTH WORTH is in no gazetteer: the centre of its ZIP code area", got("2319155", 7360863.0), ("48439", "record", "zip", None))
check("no county named: the county the town's position falls in", (got("A000102880", 20420117.0), got("LRIP LOT 7/8", 1012862.44), got("4501742569", 1055278.4)), (("48113", "position", "town", None), ("48439", "position", "town", None), ("06037", "position", "zip", None)))
check("Connecticut: the record's county code is a planning region the county list does not hold, so the town's position decides", (SA.parse_row(row("4500731677", 2038203.2))["pop"]["fips"], got("4500731677", 2038203.2), found["county_code_unknown"]), ("09120", ("09001", "position", "town", None), 2))
check("SCHRIEVER SFB: not in the gazetteer and its ZIP code is no ZIP code area, so only the county is known", got("POR000000016754", 9800894.19), ("08041", "record", "county", None))
check("a record whose state, county code and ZIP code contradict each other gets no county", got("GDIT-46755", 2049081.58), (None, None, None, SA.NO_COUNTY))
check("a record set aside still says where it was", (by_id("FYAQJSR3A631", 4106662315.0)["town"], by_id("FYAQJSR3A631", 4106662315.0)["state"], by_id("FYAQJSR3A631", 4106662315.0)["fips"]), ("WICHITA", "KS", None))
check("left out, by reason", {k: (v["records"], v["usd"]) for k, v in SA.left_out(rows).items()},
      {SA.OWN_NUMBER: (1, 6580183271.0), SA.OVER_PRIME: (1, 4203176897.0), SA.ORDER_NUMBER: (1, 4106662315.0), SA.NO_PLACE: (1, 4513645.0), SA.NOT_MAPPED: (1, 2104495.66), SA.NO_COUNTY: (1, 2049081.58), SA.ABROAD: (1, 2046266.45)})

# ---- the whole step, from the saved replies ----
before = len(asked)
try: SA.seed(lambda m: None); refused = False
except RuntimeError as e: refused = "expected thousands" in str(e)
check("26 rows where thousands are expected: refused, nothing written, the failure recorded", (refused, one("SELECT count(*) FROM subawards"), one("SELECT count(*) FROM sites"), SA.summary()["state"], SA.summary()["loaded"]), (True, 0, 0, "failing", False))
SA.MIN_ROWS = 1
line = SA.seed(lambda m: None)
check("the step ran; the summary states the totals, what was set aside, what was not read and that the sample is short of the source's count",
      [w in line for w in ("18 subawards of $1.0M or more ($110.8M net; part of prime obligations, NOT additional to them)", "set aside as wrong amounts 3 ($14.89B)", "not placed in a county 4 ($10.7M)",
                           "1 repeated records counted once ($2.0M)", "not read, under $1.0M: 413,754 records", "SHORT of the source's count: {'up': 29283, 'down': 441}", "10 towns made sites: 7 placed by name, 2 by ZIP code, 1 at a county centre only")], [True] * 7)
check("requests: two counts and a page each way were already kept from the refused run; then three award pages, three sums, the county totals", (asked[before:before + 5], sorted(asked[before + 5:])),
      (["search/spending_by_award_count/"] * 3 + ["search/spending_by_award/"] * 2, sorted(["awards/CONT_AWD_W31P4Q23C0036_9700_-NONE-_-NONE-/", "awards/CONT_AWD_W31P4Q24C0022_9700_-NONE-_-NONE-/", "awards/CONT_AWD_N0001923C0003_9700_-NONE-_-NONE-/"] + ["search/spending_over_time/"] * 3 + ["search/spending_by_geography/"])))
kept_text = b"".join(gzip.open(f).read() for f in (C.CACHE / SA.NAME).rglob("*.json.gz"))
check("nothing kept under the cache folder holds a street address, an officer or a recipient block", [w in kept_text for w in (b"address", b"officer", b"executive", b"recipient_name")], [False] * 4)

# ---- the records table ----
check("18 records counted, 7 left out", (one("SELECT count(*) FROM subawards"), one("SELECT count(*) FROM subaward_left_out"), one("SELECT count(*) FROM subawards_load")), (18, 7, 0))
near("net dollars of the records counted", one("SELECT sum(subaward_usd) FROM subawards"), 110786290.68)
check("by the place used", {r["basis"]: r["n"] for r in q("SELECT basis, count(*) AS n FROM subawards GROUP BY 1")}, {"performed": 12, "subrecipient": 6})
check("by where the county came from", {r["fips_basis"]: r["n"] for r in q("SELECT fips_basis, count(*) AS n FROM subawards GROUP BY 1")}, {"record": 14, "position": 4})
check("one stored record", q("SELECT subaward_id, action_date, subaward_usd, subrecipient, subrecipient_uei, prime_recipient, prime_award_id, naics, sector, basis, town, state, zip, fips, fips_basis, site_id, subrecipient_town, subrecipient_state, reports FROM subawards WHERE subaward_id = '4500731677'"),
      [{"subaward_id": "4500731677", "action_date": __import__("datetime").date(2024, 7, 16), "subaward_usd": 2038203.2, "subrecipient": "THE ELECTRIC HEATER CO", "subrecipient_uei": "RJGEKQDTZKT8", "prime_recipient": "HUNTINGTON INGALLS INCORPORATED",
        "prime_award_id": "N0002416C2116", "naics": "336611", "sector": "ships", "basis": "performed", "town": "STRATFORD", "state": "CT", "zip": "06615", "fips": "09001", "fips_basis": "position", "site_id": "sub:CT:stratford",
        "subrecipient_town": "STRATFORD", "subrecipient_state": "CT", "reports": 2}])
check("the records left out, with reason and note", q("SELECT subrecipient, reason, note, town, state FROM subaward_left_out WHERE subaward_usd > 1e9 ORDER BY subaward_usd DESC"),
      [{"subrecipient": "NORTHROP GRUMMAN SYSTEMS CORPORATION", "reason": SA.OWN_NUMBER, "note": "subaward number 6580183271", "town": "EL SEGUNDO", "state": "CA"},
       {"subrecipient": "TRIO MANUFACTURING INC", "reason": SA.OVER_PRIME, "note": "prime award W31P4Q23C0036 is $2.88B with all options; this record is $4.20B", "town": "EL SEGUNDO", "state": "CA"},
       {"subrecipient": "LEADING TECHNOLOGY COMPOSITES INC", "reason": SA.ORDER_NUMBER, "note": "4 subaward numbers of LOCKHEED MARTIN CORPORATION have 10 digits and begin 4106", "town": "WICHITA", "state": "KS"}])

# ---- county totals ----
cty = {r["fips"]: r for r in q("SELECT * FROM subaward_counties")}
check("five counties", sorted(cty), ["06037", "08041", "09001", "48113", "48439"])
near("Tarrant: 54,988,234.00 + 49,729,676.00 - 82,075,264.00 + 13,328,222.60 + 3,500,000.00 + 7,360,863.00 + 1,121,498.20 + 1,012,862.44 - 2,451,836.00", cty["48439"]["subaward_usd"], 46514256.24)
check("Tarrant: nine records, six subrecipients, five primes; the largest subrecipient by net dollars", (cty["48439"]["records"], cty["48439"]["subrecipients"], cty["48439"]["primes"], cty["48439"]["top_subrecipient"]), (9, 6, 5, "GOODRICH CORPORATION"))
near("Tarrant: Goodrich nets 54,988,234.00 + 49,729,676.00 - 82,075,264.00", cty["48439"]["top_subrecipient_usd"], 22642646.00)
near("Tarrant: by place of performance: 54,988,234.00 - 82,075,264.00 + 13,328,222.60 + 3,500,000.00 + 7,360,863.00 - 2,451,836.00", cty["48439"]["performed_usd"], -5349780.40)
near("Tarrant: by the subrecipient's address: 49,729,676.00 + 1,121,498.20 + 1,012,862.44", cty["48439"]["by_address_usd"], 51864036.64)
near("Tarrant: the source's own county total, kept beside it and not added", cty["48439"]["source_performed_usd"], 644747916.73)
near("Los Angeles: 23,171,880.00 + 1,293,898.50 + 1,094,997.45 + 1,055,278.40 - 3,336,046.30", cty["06037"]["subaward_usd"], 23280008.05)
check("Los Angeles: the two wrong amounts in El Segundo are in no figure", (cty["06037"]["records"], cty["06037"]["top_subrecipient"]), (5, "REINHOLD INDUSTRIES INC"))
near("El Paso, Colorado: 9,800,894.19 + 8,732,812.00", cty["08041"]["subaward_usd"], 18533706.19)
near("Fairfield, Connecticut: the record listed twice counts once", cty["09001"]["subaward_usd"], 2038203.20)
check("Fairfield: the source lists no total under the old county code", cty["09001"]["source_performed_usd"], None)
near("Dallas: one record, placed by its town", cty["48113"]["subaward_usd"], 20420117.00)
near("the counties add up to the records", sum(c["subaward_usd"] for c in cty.values()), 110786290.68)
sec = {(r["sector"], r["fips"]): r["subaward_usd"] for r in q("SELECT * FROM subaward_sectors")}
check("sector rows", sorted(sec), [("aero", "06037"), ("aero", "48113"), ("aero", "48439"), ("ships", "09001"), ("vehicles", "48439")])
near("Tarrant, aerospace", sec[("aero", "48439")], 33186033.64)
near("Tarrant, armored vehicles", sec[("vehicles", "48439")], 13328222.60)
near("Los Angeles, aerospace: the Torrance record is under a NAICS code of no sector", sec[("aero", "06037")], 22185010.60)

# ---- sites ----
st = {r["site_id"]: r for r in q("SELECT * FROM sites")}
fig = {(r["site_id"], r["measure"]): r for r in q("SELECT * FROM site_figures")}
check("ten towns are sites; El Segundo, whose one counted record is a de-obligation, is not", sorted(st),
      ["sub:CA:chatsworth", "sub:CA:hawthorne", "sub:CA:santa-fe-springs", "sub:CA:torrance", "sub:CO:schriever-sfb:08041", "sub:CT:stratford", "sub:TX:fort-worth", "sub:TX:forth-worth", "sub:TX:grand-prairie", "sub:TX:haltom-city"])
check("Fort Worth: three spellings, one site, at the gazetteer's position", {k: st["sub:TX:fort-worth"][k] for k in ("kind", "name", "state", "fips", "lon", "lat", "confidence")},
      {"kind": "subaward_town", "name": "Fort Worth", "state": "TX", "fips": "48439", "lon": -97.34857, "lat": 32.78195, "confidence": "town"})
check("the spellings that came to Fort Worth", sorted(r["town"] for r in q("SELECT DISTINCT town FROM subawards WHERE site_id = 'sub:TX:fort-worth'")), ["FORT WORTH", "FT WORTH", "FT. WORTH"])
near("Fort Worth: 13,328,222.60 + 3,500,000.00 + 1,121,498.20 + 1,012,862.44 - 2,451,836.00", fig[("sub:TX:fort-worth", "subaward_usd")]["value"], 16510747.24)
check("Fort Worth: four subrecipients in five records", (fig[("sub:TX:fort-worth", "subrecipients")]["value"], fig[("sub:TX:fort-worth", "subawards")]["value"]), (4.0, 5.0))
check("a figure carries its unit, period and source", {k: fig[("sub:TX:fort-worth", "subaward_usd")][k] for k in ("unit", "period", "source")}, {"unit": "US dollars", "period": "FY2024 to FY2026, by the date of the subaward", "source": SA.SOURCE})
near("Haltom City: net of a de-obligation", fig[("sub:TX:haltom-city", "subaward_usd")]["value"], 22642646.00)
check("Haltom City: one subrecipient, three records", (fig[("sub:TX:haltom-city", "subrecipients")]["value"], fig[("sub:TX:haltom-city", "subawards")]["value"]), (1.0, 3.0))
check("FORTH WORTH: a site of its own at the centre of ZIP code 76179, marked so", (st["sub:TX:forth-worth"]["name"], st["sub:TX:forth-worth"]["lon"], st["sub:TX:forth-worth"]["lat"], st["sub:TX:forth-worth"]["fips"], st["sub:TX:forth-worth"]["confidence"], "ZIP code area 76179" in st["sub:TX:forth-worth"]["source"]),
      ("Forth Worth", -97.43428, 32.90992, "48439", "zip", True))
check("Grand Prairie: the county its position falls in", (st["sub:TX:grand-prairie"]["fips"], st["sub:TX:grand-prairie"]["confidence"]), ("48113", "town"))
check("Stratford: placed from the county subdivisions file", (st["sub:CT:stratford"]["lon"], st["sub:CT:stratford"]["lat"], st["sub:CT:stratford"]["fips"], "county subdivision" in st["sub:CT:stratford"]["source"]), (-73.12799, 41.20569, "09001", True))
check("the town that cannot be placed: two spellings, one site at the county's centre, marked 'county', its id carrying the county",
      {k: st["sub:CO:schriever-sfb:08041"][k] for k in ("name", "state", "fips", "lon", "lat", "confidence")}, {"name": "Schriever SFB", "state": "CO", "fips": "08041", "lon": centres["08041"][2], "lat": centres["08041"][3], "confidence": "county"})
near("its figure", fig[("sub:CO:schriever-sfb:08041", "subaward_usd")]["value"], 18533706.19)
check("how the sites were placed", {r["confidence"]: r["n"] for r in q("SELECT confidence, count(*) AS n FROM sites GROUP BY 1")}, {"town": 7, "zip": 2, "county": 1})
near("the sites add up to the records at a site", sum(v["value"] for (_, m), v in fig.items() if m == "subaward_usd"), 110786290.68 + 3336046.30)
check("the El Segundo de-obligation is in the county's total and at no site", q("SELECT fips, town, site_id, subaward_usd FROM subawards WHERE site_id IS NULL"), [{"fips": "06037", "town": "EL SEGUNDO", "site_id": None, "subaward_usd": -3336046.3}])

# ---- the summary, and a second run ----
s = SA.summary(); f = s["figures"]
check("summary: state and scope", (s["state"], s["loaded"], s["error"], "of $1.0M or more in either direction" in s["scope"], "never added" in s["caveat"]), ("ok", True, None, True, True))
check("summary: records, counties, sites", (f["records"], f["counties"], f["sites"], f["sites_by"], f["subrecipients"], f["primes"], f["towns_small"]), (18, 5, 10, {"town": 7, "zip": 2, "county": 1}, 15, 10, 1))
check("summary: what the source holds and what was not read", (f["source_records"], f["read_rows"], f["not_read_records"], f["source_counts"], f["short"], f["cut"]), (413780, 26, 413754, {"up": 29306, "down": 444}, {"up": 29283, "down": 441}, []))
near("summary: the source's sum of every record, less those not read, is what was read", f["source_usd"] - f["not_read_usd"], 15013560465.57, 0.02)
check("summary: left out by reason", {k: v["records"] for k, v in f["left_out"].items()}, {SA.OWN_NUMBER: 1, SA.OVER_PRIME: 1, SA.ORDER_NUMBER: 1, SA.NO_PLACE: 1, SA.NOT_MAPPED: 1, SA.NO_COUNTY: 1, SA.ABROAD: 1})
check("summary: award pages", (f["awards_wanted"], f["awards_checked"], f["awards_no_page"], f["awards_over_cap"]), (3, 3, 0, 0))
check("summary: where both places are given they name the same town in 8 of 12", (f["both_places_given"], f["both_places_same_town"]), (12, 8))
check("summary: counties above the spend floor in either view, and how many have records and sites", (f["counties_watched"], f["counties_watched_with_records"], f["counties_watched_with_sites"]), (3, 3, 3))
check("summary: negative records are counted in, not dropped", (f["negative_records"], f["negative_usd"]), (3, -87863146.3))
check("summary: largest counties and towns", ([c["county"] for c in f["top_counties"]], [t["town"] for t in f["top_towns"]]),
      (["Tarrant, TX", "Los Angeles, CA", "Dallas, TX", "El Paso, CO", "Fairfield, CT"], ["Santa Fe Springs, CA", "Haltom City, TX", "Grand Prairie, TX", "Schriever SFB, CO", "Fort Worth, TX"]))
check("the list of what did not resolve is stored", (sorted(s["left_out"]["left_out"]) == sorted(f["left_out"]), [t[:3] for t in s["left_out"]["towns_not_in_gazetteer"]], s["left_out"]["left_out"][SA.ABROAD]["examples"][0]["subrecipient"]),
      (True, [["CO", "Schriever SFB", "county"], ["TX", "Forth Worth", "zip"], ["CA", "Chatsworth", "zip"]], "SKA INTERNATIONAL GROUP FZCO"))
check("counts for the feed table", SA.counts(), {"records": 18, "counties": 5, "towns": 10})
snap = [q(f"SELECT * FROM {t} ORDER BY ALL") for t in ("subawards", "subaward_sectors", "subaward_left_out", "sites", "site_figures")]; n_asked = len(asked)
SA.seed(lambda m: None)
check("a second run the same day asks for nothing and stores the same rows, not twice", (len(asked) - n_asked, [q(f"SELECT * FROM {t} ORDER BY ALL") for t in ("subawards", "subaward_sectors", "subaward_left_out", "sites", "site_figures")] == snap, SA.summary()["figures"]["from_cache"]), (0, True, 12))
db.w("INSERT INTO sites VALUES ('other:1', 'plant', 'Somebody else''s site', 'TX', '48439', -97.3, 32.8, 'made up', 'high')")
SA.seed(lambda m: None)
check("a reload replaces this feed's sites and leaves another kind alone", (one("SELECT count(*) FROM sites WHERE kind = 'subaward_town'"), one("SELECT count(*) FROM sites WHERE kind = 'plant'")), (10, 1))
db.w("DELETE FROM sites WHERE site_id = 'other:1'")

# ---- reading: one county ----
c = SA.county("48439")
near("county(): the total", c["subaward_usd"], 46514256.24)
check("county(): counts and the two bases", (c["held"], c["view"], c["records"], c["subrecipients"], c["primes"], round(c["performed_usd"], 2), round(c["by_address_usd"], 2), c["source_performed_usd"]), (True, "all", 9, 6, 5, -5349780.40, 51864036.64, 644747916.73))
check("county(): largest subrecipients, net", [(x["subrecipient"], round(x["subaward_usd"], 2), x["records"]) for x in c["top_subrecipients"][:3]], [("GOODRICH CORPORATION", 22642646.00, 3), ("ELBITAMERICA, INC.", 10876386.60, 2), ("COLLINS ELBIT VISION SYSTEMS, LLC", 7360863.00, 1)])
check("county(): the primes a subrecipient works under, and its towns", (c["top_subrecipients"][0]["under"], c["top_subrecipients"][0]["towns"], c["top_subrecipients"][1]["towns"]),
      ([{"prime_recipient": "BOEING COMPANY, THE", "subaward_usd": 49729676.0, "records": 1}, {"prime_recipient": "LOCKHEED MARTIN CORPORATION", "subaward_usd": -27087030.0, "records": 2}], ["HALTOM CITY"], ["FT WORTH", "FORT WORTH"]))
check("county(): the primes that pass the most on", [(x["prime_recipient"], round(x["subaward_usd"], 2)) for x in c["top_primes"][:2]], [("BOEING COMPANY, THE", 57090539.00), ("BAE SYSTEMS LAND & ARMAMENTS L.P.", 13328222.60)])
check("county(): its towns, by their dollars in this county", [(t["site_id"], t["name"], round(t["subaward_usd"], 2), t["records"], t["subrecipients"], t["confidence"]) for t in c["towns"]],
      [("sub:TX:haltom-city", "Haltom City", 22642646.00, 3, 1, "town"), ("sub:TX:fort-worth", "Fort Worth", 16510747.24, 5, 4, "town"), ("sub:TX:forth-worth", "Forth Worth", 7360863.00, 1, 1, "zip")])
check("county(): the largest record, with a date as text", (c["largest"][0]["subaward_usd"], c["largest"][0]["action_date"], c["largest"][0]["site_id"]), (54988234.0, "2024-04-01", "sub:TX:haltom-city"))
check("county(): the sectors, parts of the total", {k: round(v, 2) for k, v in c["sectors"].items()}, {"aero": 33186033.64, "vehicles": 13328222.60})
v = SA.county("48439", "vehicles")
check("county() for one sector", (v["view"], v["held"], round(v["subaward_usd"], 2), v["records"], [x["subrecipient"] for x in v["top_subrecipients"]], [t["name"] for t in v["towns"]], "sectors" in v), ("vehicles", True, 13328222.60, 1, ["ELBITAMERICA, INC."], ["Fort Worth"], False))
la = SA.county("06037")
check("county(): dollars at no site are said", (round(la["no_town_usd"], 2), la["no_town_records"], la["towns_total"]), (-3336046.30, 1, 4))
check("county() for a county with nothing", {k: SA.county("51059")[k] for k in ("held", "subaward_usd", "records", "top_subrecipients", "towns")}, {"held": False, "subaward_usd": None, "records": 0, "top_subrecipients": [], "towns": []})

# ---- an alert lists the sites inside its own area first ----
area = {"type": "Polygon", "coordinates": [[[-97.40, 32.75], [-97.25, 32.75], [-97.25, 32.85], [-97.40, 32.85], [-97.40, 32.75]]]}
alert = {"alert_id": "nws:test", "kind": "weather", "event": "Flash Flood Warning", "counties": [{"fips": "48439"}, {"fips": "48113"}], "detail": {}, "geometry": area, "lon": None, "lat": None}
S.tie([alert])
check("tie(): four sites in the two counties, two inside the warned area", (alert["near_total"], alert["near_inside"]), (4, 2))
check("tie(): inside first, largest first; then by distance", [(n["site_id"], n["inside"], n["km"]) for n in alert["near"]],
      [("sub:TX:haltom-city", True, None), ("sub:TX:fort-worth", True, None), ("sub:TX:forth-worth", False, 7), ("sub:TX:grand-prairie", False, 23)])
check("tie(): the line an alert shows", [n["text"] for n in alert["near"][:3]],
      ["Haltom City, TX (inside the warned area): $22.6M in subawards to 1 second-tier supplier", "Fort Worth, TX (inside the warned area): $16.5M in subawards to 4 second-tier suppliers", "Forth Worth, TX (about 7 km from the warned area): $7.4M in subawards to 1 second-tier supplier"])
check("tie(): the note says what the list is", ("never added" in alert["near_note"], "sites inside it are listed first" in alert["near_note"]), (True, True))
plain = {"alert_id": "nws:test2", "kind": "weather", "event": "Winter Storm Warning", "counties": [{"fips": "06037"}], "detail": {}, "geometry": None, "lon": None, "lat": None}
S.tie([plain])
check("tie(): with no area drawn, the county's sites largest first", [(n["name"], n["basis"]) for n in plain["near"]], [("Santa Fe Springs", "in a county the event names"), ("Hawthorne", "in a county the event names"), ("Torrance", "in a county the event names"), ("Chatsworth", "in a county the event names")])

# ---- a failure leaves what is stored ----
SA._post = lambda path, body=None: (_ for _ in ()).throw(RuntimeError("https://api.usaspending.gov/api/v2/ -> HTTP 403: refused"))
shutil.rmtree(C.CACHE / SA.NAME)
try: SA.seed(lambda m: None); raised = False
except RuntimeError: raised = True
check("the service refuses: the step raises, the failure is recorded, the last load stays", (raised, SA.summary()["state"], "HTTP 403" in (SA.summary()["error"] or ""), one("SELECT count(*) FROM subawards"), one("SELECT count(*) FROM sites"), SA.summary()["figures"]["records"]), (True, "failing", True, 18, 10, 18))

print(f"subawards: {n_checks} checks, FAILED " + ", ".join(fails) if fails else f"subawards: all {n_checks} checks passed")
sys.exit(1 if fails else 0)
