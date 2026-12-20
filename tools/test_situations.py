"""Offline check of situations: which counties get a card, how counties under the same alerts share one, the
second-tier sites inside the drawn areas, and the sentences and the reading, word for word.
Run:  .venv/bin/python tools/test_situations.py      (no network; uses a throwaway data folder with a made-up database)

Every alert here is made up and stored through alerts.store(), the way a feed stores its own. The clock is moved by
replacing alerts._now."""
import atexit, datetime, json, os, shutil, sys, tempfile
tmp = tempfile.mkdtemp(prefix="dib-situations-"); atexit.register(shutil.rmtree, tmp, ignore_errors=True)
os.environ["DIB_DATA"] = tmp                      # before any dibwatch import: config reads it once
os.environ["DIB_ENV_FILE"] = os.path.join(tmp, "no.env")
for k in ("DIB_DB", "DIB_USERS_DB", "DIB_ONGOING_DAYS", "DIB_LATE_DAYS"): os.environ.pop(k, None)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dibwatch import alerts as A, config as C, db, situations as S, sites   # noqa: F401  (sites declares its tables)

fails = []; n_checks = 0
def check(what, got, want=True):
    global n_checks
    n_checks += 1
    if got != want: fails.append(what); print(f"FAIL {what}: got {got!r}, want {want!r}")
T = datetime.datetime
clock = [T(2026, 12, 20, 12, 0, 0)]
A._now = lambda: clock[0]

# ---- a made-up database: four counties above the floor, one town in each of two ----
db.connect()
db.w("CREATE TABLE counties (fips VARCHAR, name VARCHAR, state VARCHAR, lon DOUBLE, lat DOUBLE)")
db.w("INSERT INTO counties VALUES ('02020','Anchorage','AK',-149.9,61.2), ('02122','Kenai Peninsula','AK',-151.3,60.5), ('06037','Los Angeles','CA',-118.2,34.3), ('47081','Hickman','TN',-87.5,35.8), ('53033','King','WA',-121.8,47.5)")
db.w("CREATE TABLE county_spend (sector VARCHAR, fips VARCHAR, usa_name VARCHAR, amount DOUBLE, share DOUBLE, rank INTEGER)")
db.w("INSERT INTO county_spend VALUES ('aero','02020','ANCHORAGE',2.0e9,0.1,1), ('aero','02122','KENAI',1.0e8,0.01,4), ('aero','06037','LOS ANGELES',2.0e10,0.1,2), ('munitions','47081','HICKMAN',3.0e8,0.01,3), ('aero','53033','KING',1.0e7,0.001,5)")
db.w("INSERT INTO all_spend VALUES ('all','02020','ANCHORAGE',5.0e9,0.05,1), ('all','02122','KENAI',4.0e8,0.01,4), ('all','06037','LOS ANGELES',3.8e10,0.03,2), ('all','47081','HICKMAN',3.5e8,0.01,3), ('all','53033','KING',2.2e10,0.02,5)")
db.w("INSERT INTO sites VALUES ('sub:AK:anchorage','subaward_town','Anchorage','AK','02020',-149.9,61.2,'t','town'), ('sub:AK:eagle-river','subaward_town','Eagle River','AK','02020',-149.57,61.32,'t','town'), ('sub:AK:kenai','subaward_town','Kenai','AK','02122',-151.26,60.55,'t','town')")
db.w("INSERT INTO site_figures VALUES ('sub:AK:anchorage','subaward_usd',4.0e8,'USD','p','s'), ('sub:AK:eagle-river','subaward_usd',5.0e6,'USD','p','s'), ('sub:AK:kenai','subaward_usd',2.0e7,'USD','p','s')")
box = lambda w, s, e, n: {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}
def rec(aid, kind, event, level, began, fips, geometry=None, detail=None, **more):
    return dict({"alert_id": aid, "kind": kind, "event": event, "level": level, "headline": event, "effective": began, "expires": "2026-12-25T00:00:00Z", "source": "made up",
                 "counties": {f: None for f in fips}, "detail": dict(detail or {}, **({"footprint": "polygon"} if geometry else {})), "geometry": geometry}, **more)
def cards(scope="focus"): return S.current(scope, A.mark(A.current(scope)))

# ---- one kind is not a situation, however many alerts ----
A.store(rec("nws:A", "weather", "Winter Storm Warning", "orange", "2026-12-20T06:00:00Z", ["02020", "02122"], box(-150.2, 61.0, -149.7, 61.3)))
A.store(rec("nws:B", "weather", "Blizzard Warning", "orange", "2026-12-20T08:00:00Z", ["02020"]))
A.store(rec("nws:C", "weather", "Flood Warning", "orange", "2026-12-20T08:00:00Z", ["06037"]))
check("two weather warnings for the same hazard over one county: no card", cards(), [])

# ---- a second kind over two of the counties: one card for the counties under the same alerts, another for the county with one more ----
A.store(rec("volcanoes:usgs:1", "volcano", "Mount Spurr at WATCH / ORANGE", "orange", "2026-12-19T00:00:00Z", ["02020", "02122"], None, {"origin_name": "Mount Spurr"}, lon=-152.25, lat=61.3))
c = cards()
check("two cards: Anchorage (three alerts) and Kenai Peninsula (two)", [(s["id"], s["kinds"], [a["alert_id"] for a in s["alerts"]]) for s in c],
      [("situation:02020", ["volcano", "weather"], ["volcanoes:usgs:1", "nws:A", "nws:B"]), ("situation:02122", ["volcano", "weather"], ["volcanoes:usgs:1", "nws:A"])])
a = c[0]
check("level is the highest official level; dollars are the county's in the view", (a["level"], a["standing"], a["total"], a["agreement"]), ("orange", False, 2.0e9, "independent"))
check("sites: the town inside the drawn area first, the other after it", [(x["name"], x["inside"], x["inside_all"]) for x in a["sites"]], [("Anchorage", True, False), ("Eagle River", False, False)])
check("the sentences, word for word", a["sentences"], [
    "Two kinds of signal stand over Anchorage, AK: a volcano notice (Mount Spurr at WATCH / ORANGE, orange, since 19 Dec 00:00Z), a weather warning (Winter Storm Warning, orange, since 20 Dec 06:00Z) and a weather warning (Blizzard Warning, orange, since 20 Dec 08:00Z).",
    f"$2.00B of Defense contracts in the five sectors ({C.WINDOW_LABEL}) is performed there, and 1 second-tier site of those listed lies inside a drawn area (Anchorage).",
    "The official hazards are of different kinds and come from different sources: neither explains the other, and the county carries both at once."])
check("the all-contracts view counts the county's whole figure", [s["total"] for s in cards("all")], [5.0e9, 4.0e8])
check("Los Angeles, under one kind, has no card", [s for s in c if "06037" in s["fips"]], [])

# ---- counties under exactly the same alerts share one card ----
A.end(["nws:B"])
c = cards()
check("with the extra warning ended the two counties are under the same two alerts: one card, largest county first", [(s["id"], [x["fips"] for x in s["counties"]], s["total"]) for s in c], [("situation:02020+02122", ["02020", "02122"], 2.1e9)])
check("and the sentence names both", c[0]["sentences"][0].startswith("Two kinds of signal stand over two counties (Anchorage, AK and Kenai Peninsula, AK): a volcano notice"), True)
check("held in the plural", c[0]["sentences"][1].startswith(f"$2.10B of Defense contracts in the five sectors ({C.WINDOW_LABEL}) are performed there"), True)

# ---- two drawn areas: a site inside both is named first ----
A.store(rec("tsunami:ntwc:1", "tsunami", "Tsunami Warning", "red", "2026-12-20T11:00:00Z", ["02020"], box(-150.0, 61.1, -149.8, 61.25), {"origin_name": "Gulf of Alaska"}))
A.store(rec("earthquakes:us1", "earthquake", "M 7.9 earthquake, Gulf of Alaska", "orange", "2026-12-20T10:55:00Z", ["02020"], None, {"origin_name": "the epicentre"}, lon=-148.0, lat=59.5))
c = cards(); a = next(s for s in c if s["fips"] == ["02020"])
check("a red official alert makes the card standing, and it sorts first", (c[0]["id"], a["level"], a["standing"], a["kinds"]), ("situation:02020", "red", True, ["tsunami", "earthquake", "volcano", "weather"]))
check("the site inside both drawn areas", [(x["name"], x["inside_all"]) for x in a["sites"]], [("Anchorage", True), ("Eagle River", False)])
check("an earthquake and a tsunami message are linked; the volcano and the weather are not", (a["agreement"], a["reading"]),
      ("linked", "The tsunami message and the earthquake are one event seen by two sources. The official hazards are of different kinds and come from different sources: neither explains the other, and the county carries both at once."))
check("the second sentence names the site inside every area", a["sentences"][1], f"$2.00B of Defense contracts in the five sectors ({C.WINDOW_LABEL}) is performed there, and 1 second-tier site of those listed lies inside every drawn area (Anchorage).")
A.end(["volcanoes:usgs:1", "nws:A"])
a = cards()[0]
check("with only the earthquake and the tsunami message left, linked and nothing more", (a["kinds"], a["agreement"], a["reading"]), (["tsunami", "earthquake"], "linked", "The tsunami message and the earthquake are one event seen by two sources."))
A.end(["tsunami:ntwc:1", "earthquakes:us1"])
check("everything ended: no card", cards(), [])

# ---- a news signal beside an official warning ----
def news(aid, event, cat, began, fips, n=18):
    return {"alert_id": aid, "kind": "news", "event": event, "headline": event, "effective": began, "expires": "2026-12-22T00:00:00Z", "source": "GDELT news, unverified",
            "detail": {"basis": "county", "category": cat, "n_titles": n, "n_articles": n + 5, "articles": []}, "counties": {f: None for f in fips}, "dollars_at_risk": 3.0e8, "supplier_count": 0, "county_count": len(fips)}
A.store(rec("nws:D", "weather", "Ice Storm Warning", "orange", "2026-12-20T02:00:00Z", ["47081"]))
A.store(news("news:county:47081:explosion", "Explosion in Hickman County, TN", "explosion", "2026-12-20T09:00:00Z", ["47081"]))
a = cards()[0]
check("an explosion beside an ice storm: two things that share a county", (a["kinds"], a["level"], a["agreement"], a["reading"]),
      (["weather", "news"], "orange", "separate", "The news signal and the official warning are two things that share a county: it is sorted as explosion, which the hazard does not explain."))
check("the first sentence calls the signal unverified and counts its headlines", a["sentences"][0],
      "Two kinds of signal stand over Hickman, TN: a weather warning (Ice Storm Warning, orange, since 20 Dec 02:00Z) and an unverified news signal (Explosion in Hickman County, TN, 18 headlines).")
A.end(["news:county:47081:explosion"])
A.store(news("news:county:47081:outage", "Power outage in Hickman County, TN", "outage", "2026-12-20T09:00:00Z", ["47081"]))
a = cards()[0]
check("an outage that began after the storm may follow from it, and the card says nothing confirms it", (a["agreement"], a["reading"]),
      ("may_follow", "The news signal is sorted as outage, which a hazard of this kind can cause, and its coverage began after the hazard did: it may be a consequence. Read the articles; nothing here confirms it."))
A.end(["news:county:47081:outage"])
A.store(news("news:county:47081:closure", "Plant closure in Hickman County, TN", "closure", "2026-12-19T09:00:00Z", ["47081"]))
a = cards()[0]
check("coverage that began before the storm is not its consequence", (a["agreement"], a["reading"]),
      ("separate", "The news signal and the official warning are two things that share a county: its coverage began before the hazard did (19 Dec 09:00Z against 20 Dec 02:00Z)."))

# ---- who is looking, a replay, and the plain text ----
check("a card is new when one of its alerts is new for the account", a["new_for_you"], True)
clock[0] = T(2026, 12, 23, 12)
check("three days on, nothing on it is new", cards()[0]["new_for_you"], False)
clock[0] = T(2026, 12, 20, 12)
A.end(["nws:D"])
A.store(rec("replay:zeta", "weather", "Hurricane Warning", "red", "2020-10-28T14:00:00Z", ["47081"]), is_replay=True)
a = cards()[0]
check("a card that holds a replay gives no reading and is never standing", (a["is_replay"], a["agreement"], a["standing"], a["reading"]),
      (True, None, False, "One of these is a replay of a past event applied to today's data, so the two are not read against each other."))
text = S.text(a)
check("the brief's text: title, the alerts with the replay marked, the county and its dollars, the rule", (text.startswith("# What stands over Hickman, TN\n\nTwo kinds of signal stand over Hickman, TN:"), "- Hurricane Warning (weather, red, REPLAY, since 28 Oct 14:00Z)" in text, "- Hickman, TN (47081): $300.0M" in text, S.RULE in text), (True,) * 4)
check("a situation is plain data: it can be sent as JSON", bool(json.dumps(cards())), True)

# ---- weather warnings for different hazards count as two (the loosened rule) ----
check("the hazard is read from the warning's name; the first line that matches wins; an unknown name is its own hazard",
      [S.hazard({"kind": "weather", "event": e}) for e in ("Flash Flood Warning", "Wind Chill Warning", "High Wind Warning", "Red Flag Warning", "Storm Surge Warning", "Severe Thunderstorm Warning", "Avalanche Warning")] + [S.hazard({"kind": "volcano", "event": "x"})],
      ["weather: flood", "weather: winter", "weather: wind", "weather: fire", "weather: tropical", "weather: tornado and thunderstorm", "weather: avalanche warning", "volcano"])
db.w("DELETE FROM alert_counties"); db.w("DELETE FROM alerts")
A.store(rec("nws:K1", "weather", "Flood Warning", "orange", "2026-12-20T03:00:00Z", ["06037"]))
A.store(rec("nws:K2", "weather", "Flash Flood Warning", "red", "2026-12-20T04:00:00Z", ["06037"]))
check("a flood warning and a flash flood warning are one hazard: no card", cards(), [])
A.store(rec("nws:K3", "weather", "High Wind Warning", "orange", "2026-12-20T05:00:00Z", ["06037"]))
check("a wind warning beside them makes a card of one kind and two hazards, read as one source",
      [(s["fips"], s["kinds"], s["hazards"], s["level"], s["agreement"], s["sentences"][0], s["reading"]) for s in cards()],
      [(["06037"], ["weather"], ["flood", "wind"], "red", "one_source", "Two weather hazards stand over Los Angeles, CA: Flash Flood Warning (red, since 20 Dec 04:00Z), Flood Warning (orange, since 20 Dec 03:00Z) and High Wind Warning (orange, since 20 Dec 05:00Z).",
        "The weather warnings are for different hazards (flood and wind) and come from one source: they may be one weather system or two, and the county carries both at once.")])

print(f"situations: all {n_checks} checks passed" if not fails else f"situations: {len(fails)} of {n_checks} checks failed")
sys.exit(1 if fails else 0)
