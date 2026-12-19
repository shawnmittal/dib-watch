"""Offline checks for the news feed's matching rules: no database, no network, no model.  Usage: .venv/bin/python tools/news_test.py"""
import json, pathlib, sys
root = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))
from dibwatch import config as C, news as N

book = json.loads(C.NEWS_NAMES.read_text())
rows = [("THE BOEING COMPANY", "53033", "WA", 19e9), ("THE BOEING COMPANY", "29189", "MO", 30e9), ("ELECTRIC BOAT CORPORATION", "09011", "CT", 3.5e9),
        ("GENERAL DYNAMICS LAND SYSTEMS INC.", "26099", "MI", 5e9), ("ROLLS-ROYCE CORPORATION", "18097", "IN", 3e9), ("RAYTHEON COMPANY", "04019", "AZ", 9e9),
        ("ACCURATE ENERGETIC SYSTEMS, LLC", "47081", "TN", 36e6), ("UNITED STATES MARINE INC", "28047", "MS", 1e8), ("AARDVARK", "06037", "CA", 1e6)]
sup, index = N.build_index(book, rows)

def gkg(title, locs="", themes="", url=None):
    c = [""] * 27
    c[1], c[3], c[4], c[7], c[10], c[26] = "20261218120000", "example.com", url or "https://example.com/" + str(abs(hash(title))), themes, locs, f"<PAGE_TITLE>{title}</PAGE_TITLE>"
    return "\t".join(c)
TN = "3#Bucksnort, Tennessee, United States#US#USTN#TN081#35.9#-87.6#123#10"; DC = "3#Washington, District of Columbia, United States#US#USDC#DC001#38.9#-77#1#5"
WA = "2#Washington, United States#US#USWA##47.4#-121.5#WA#3"; UK = "1#United Kingdom#UK#UK##54#-2#UK#9"
FILE = [gkg("Boeing to cut 835 jobs in Washington state", WA),
        gkg("Explosion at Accurate Energetic Systems plant leaves several missing", TN, "MANMADE_DISASTER_IMPLIED;KILL"),
        gkg("Accurate Energetic Systems wins award", UK),
        gkg("Nvidia RTX 5090 shortage hits gamers", ""),
        gkg("General Dynamics Electric Boat workers vote to strike", ""),
        gkg("United States Marine dies in training accident", "3#Gulfport, Mississippi, United States#US#USMS#MS047#30.3#-89#9#4"),
        gkg("Protest and fire near the Capitol", DC, "DISASTER_FIRE"),
        gkg("Blast at Tennessee explosives plant rattles homes", TN, "MANMADE_DISASTER_IMPLIED"),
        gkg("County fair opens this weekend", TN, "MANMADE_DISASTER_IMPLIED"),
        gkg("Rolls-Royce &amp; partners unveil engine", "")]
arts, hits, n = N.read_gkg(FILE + [FILE[0]], sup, index, {"47081": 5e7, "11001": 9e9})
has = lambda supplier, start: any(a["supplier"] == supplier and a["title"].startswith(start) for a in arts); bad = 0
def check(name, ok):
    global bad; bad += not ok; print("ok  " if ok else "FAIL", name)
check("a repeated URL is read once", n == len(FILE))
check("a hand-written name matches with no location", has("Boeing", "Boeing to cut 835 jobs"))
check("a legal name matches when the article mentions its state", has("Accurate Energetic Systems", "Explosion at Accurate"))
check("a legal name is dropped when the article does not mention its state", not any(a["title"].endswith("wins award") for a in arts))
check("RTX graphics cards do not match Raytheon", not any("Nvidia" in a["title"] for a in arts))
check("a site drops its parent company", {a["supplier"] for a in arts if "Electric Boat" in a["title"]} == {"Electric Boat"})
check("a skipped legal name never matches", not any("Marine dies" in a["title"] for a in arts))
check("page titles are unescaped", any(a["title"].startswith("Rolls-Royce & partners") for a in arts))
check("incident headlines land in the monitored county", sorted(h["title"][:5] for h in hits if h["fips"] == "47081") == ["Blast", "Explo"])
check("Washington DC is left out of the county rule", not any(h["fips"] == "11001" for h in hits))
art = lambda fips, states, hint: {"fips": json.dumps(fips), "states": json.dumps(states), "state_hint": hint}
check("a state in the headline picks that state's sites", N.place(art([], ["WA"], "WA"), sup["Boeing"]) == {"53033"})
check("a state with no tracked site gives no county", N.place(art(["29189"], [], "SC"), sup["Boeing"]) == set())
check("with no state in the headline, places in the text are used", N.place(art(["29189", "06037"], ["MO", "CA"], None), sup["Boeing"]) == {"29189"})
check("a hand-written name with no place stays unplaced", N.place(art([], ["TX"], None), sup["Boeing"]) == set())
check("a legal name falls back to its sites in the states mentioned", N.place(art([], ["TN"], None), sup["Accurate Energetic Systems"]) == {"47081"})
check("file names step back in quarter hours", N.slot_names(N.when("2026-12-18T12:07"), 0.5) == ["20261218120000.gkg.csv.zip", "20261218114500.gkg.csv.zip"])
check("a reply with an array is read", N.first_json('Here you go:\n[{"i": 1, "disruption": false}]') == [{"i": 1, "disruption": False}])
check("a reply with one object per line is read as a list", N.first_json('{"i": 1}\n{"i": 2}') == [{"i": 1}, {"i": 2}])
check("a reply with a single object is read", N.first_json('```json\n{"incident": true, "site": null}\n```') == {"incident": True, "site": None})
print("PASS" if not bad else f"{bad} FAILED"); sys.exit(1 if bad else 0)
