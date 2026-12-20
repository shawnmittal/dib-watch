"""Seed job: pulls the public data, keys it by county FIPS, scores it and writes the DuckDB file.

Run with the app stopped:   .venv/bin/python -m dibwatch.seed                      (every step)
                            .venv/bin/python -m dibwatch.seed spend dc              (chosen steps)
                            .venv/bin/python -m dibwatch.seed spend:all suppliers:all scores   (refresh one view and leave the others as they are)
                            .venv/bin/python -m dibwatch.seed --if-empty            (seed only when nothing is there yet; the container runs this at start)
                            .venv/bin/python -m dibwatch.seed --list                (every step, and which ones a plain run leaves out)

The steps after "replay" are the feed modules in dibwatch/feeds that have a seed() of their own. A feed that marks
itself SEED_DEFAULT = False (it is slow or optional) runs only when named.
"""
import collections, datetime, json, math, os, sys, threading, time, types
from concurrent.futures import ThreadPoolExecutor
from . import config as C, http, sources as S, geo
from .db import connect, q, w, bulk, set_meta, tables, tx
from .feeds import discover

FETCH = threading.Lock()   # two first visits to the same county must not both insert its rows

def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)
def replace(table, ddl, rows):
    """Put rows in place of a table's rows. In the seed command the table is made again from its columns. Inside the
    running server (the engine locked: a scheduled refresh, dibwatch/runs.py) the table stays and its rows are
    swapped in one transaction from a loading table, so a reader sees the old rows or the new and never an empty or a
    half-loaded table, and the views over it stand."""
    from . import db
    if db.LOCKED and q("SELECT 1 FROM information_schema.tables WHERE table_name = ?", [table]):
        tx([(f"DELETE FROM {table}", [])] + db.staged(table, rows))
    else:
        w(f"CREATE OR REPLACE TABLE {table} ({ddl})")
        bulk(table, rows)
    log(f"  {table}: {len(rows)} rows")

def shapes():
    topo = S.us_atlas()
    feats, rows = [], []
    for fips, name, coords in geo.decode(topo, "counties"):
        if not fips or fips[:2] not in C.STATE_FIPS: continue
        lon, lat = geo.centroid(coords); st = C.STATE_FIPS[fips[:2]]
        rows.append((fips, name, st, lon, lat))
        feats.append({"type": "Feature", "properties": {"fips": fips, "name": name, "state": st}, "geometry": {"type": "MultiPolygon", "coordinates": coords}})
    C.GEO.mkdir(parents=True, exist_ok=True)
    (C.GEO / "counties.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": feats}, separators=(",", ":")))
    states = [{"type": "Feature", "properties": {"name": n}, "geometry": {"type": "MultiPolygon", "coordinates": c}} for _, n, c in geo.decode(topo, "states")]
    (C.GEO / "states.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": states}, separators=(",", ":")))
    replace("counties", "fips VARCHAR, name VARCHAR, state VARCHAR, lon DOUBLE, lat DOUBLE", rows)

SPEND_DDL = "sector VARCHAR, fips VARCHAR, usa_name VARCHAR, amount DOUBLE, share DOUBLE, rank INTEGER"
def spend(only=None):
    """County totals for every view, or only the views named. The All DIB view goes to its own table."""
    out = {"county_spend": [], "all_spend": []}
    for s in C.VIEWS:
        if only and s["id"] not in only: continue
        res = [(f, n, a) for f, n, a in S.county_totals(s["naics"]) if len(f) == 5 and a]
        total = sum(a for _, _, a in res if a > 0)
        if not total: raise RuntimeError(f"USAspending returned no spending for the view '{s['id']}'. Check the NAICS codes and the window in config.py.")
        res.sort(key=lambda r: -r[2])
        for i, (f, n, a) in enumerate(res):
            out[tables(s["id"])["spend"]].append((s["id"], f, n, a, a / total if a > 0 else None, i + 1 if a > 0 else None))
        log(f"  {s['id']}: {len(res)} counties, ${total/1e9:.1f}B, top {res[0][1]} {100*res[0][2]/total:.1f}%")
    for table, rows in out.items():
        if not only: replace(table, SPEND_DDL, rows)
        elif rows:
            w(f"DELETE FROM {table} WHERE sector IN (SELECT unnest(?))", [list(only)]); bulk(table, rows); log(f"  {table}: {len(rows)} rows replaced")

def fetch_suppliers(view_id, fips):
    """Fetch and store suppliers and top awards for one county and view. Also used by the app on first click."""
    s = next(x for x in C.VIEWS if x["id"] == view_id); t = tables(view_id)
    if fips[:2] not in C.STATE_FIPS: return   # spending is also reported for territories, which this prototype does not map
    st, county = C.STATE_FIPS[fips[:2]], fips[2:]
    tot = (q(f"SELECT amount FROM {t['spend']} WHERE sector=? AND fips=?", [view_id, fips]) or [{"amount": None}])[0]["amount"]
    rec = S.recipients(s["naics"], st, county); aw = S.awards(s["naics"], st, county)
    ops = [(f"DELETE FROM {t['suppliers']} WHERE sector=? AND fips=?", [view_id, fips]), (f"DELETE FROM {t['awards']} WHERE sector=? AND fips=?", [view_id, fips])]
    if rec: ops.append((f"INSERT INTO {t['suppliers']} VALUES (?,?,?,?,?,?)", [(view_id, fips, n, u, a, a / tot if tot and tot > 0 else None) for n, u, a in rec], True))
    if aw: ops.append((f"INSERT INTO {t['awards']} VALUES (?,?,?,?,?,?,?,?,?)", [(view_id, fips) + r for r in aw], True))
    ops += [("DELETE FROM fetched WHERE sector=? AND fips=? AND kind='suppliers'", [view_id, fips]), ("INSERT INTO fetched VALUES (?,?,'suppliers',now())", [view_id, fips])]
    tx(ops)   # one transaction: a second request for the same county replaces these rows instead of adding to them

def suppliers(only=None):
    jobs = [(s["id"], r["fips"]) for s in C.VIEWS if not only or s["id"] in only
            for r in q(f"SELECT fips FROM {tables(s['id'])['spend']} WHERE sector=? AND rank<=? ORDER BY rank", [s["id"], C.TOP_N])]
    done = 0
    with ThreadPoolExecutor(2) as ex:
        for _ in ex.map(http.carry(lambda j: fetch_suppliers(*j)), jobs):   # carry: the helper threads' requests count on this run's meter
            done += 1
            if done % 25 == 0: log(f"  suppliers {done}/{len(jobs)}")
    for v in ("", "all"): log(f"  {tables(v)['suppliers']}: {q(f'SELECT count(*) n FROM ' + tables(v)['suppliers'])[0]['n']} rows, {tables(v)['awards']}: {q('SELECT count(*) n FROM ' + tables(v)['awards'])[0]['n']} rows")

STATS = ["UnemploymentRate_Person", "Count_Person_InLaborForce", "Count_Worker_NAICSManufacturing", "Count_Person", "Median_Income_Household"]
SERIES = ["UnemploymentRate_Person", "Count_Person_InLaborForce"]
def fetch_series(fips_list):
    """Five years of monthly history for the given counties. Also used by the app on first click."""
    cutoff = f"{datetime.date.today().year - 5}-01"
    for i in range(0, len(fips_list), 20):
        chunk = fips_list[i:i + 20]
        rows = [r for r in S.dc_observations(SERIES, dcids=["geoId/" + f for f in chunk]) if r[2] >= cutoff]
        with FETCH:
            w("DELETE FROM county_series WHERE fips IN (SELECT unnest(?::VARCHAR[]))", [chunk])
            bulk("county_series", rows)
            w("DELETE FROM fetched WHERE kind='series' AND fips IN (SELECT unnest(?::VARCHAR[]))", [chunk])
            w("INSERT INTO fetched VALUES ('', ?, 'series', now())", [(f,) for f in chunk], many=True)

def dc():
    latest = S.dc_observations(STATS, date="LATEST")
    lf_dates = collections.Counter(r[2] for r in latest if r[1] == "Count_Person_InLaborForce")
    if not lf_dates: raise RuntimeError("Data Commons returned no labor force figures. Check DC_API_KEY in .env.")
    lf_date = lf_dates.most_common(1)[0][0]
    prior = f"{int(lf_date[:4]) - 1}{lf_date[4:]}"
    before = [(f, v + "@prior", d, val, s, u) for f, v, d, val, s, u in S.dc_observations(["Count_Person_InLaborForce"], date=prior)]
    replace("county_stats", "fips VARCHAR, variable VARCHAR, date VARCHAR, value DOUBLE, source VARCHAR, source_url VARCHAR", latest + before)
    log(f"  labor force dates: latest {lf_date}, prior {prior}")
    top = [r["fips"] for r in q("SELECT fips FROM county_spend WHERE rank<=? UNION SELECT fips FROM all_spend WHERE rank<=?", [C.TOP_N, C.TOP_N])]
    fetch_series(top)
    log(f"  county_series: {q('SELECT count(*) n FROM county_series')[0]['n']} rows for {len(top)} counties")

def fema():
    raw = S.fema_declarations()
    seen, rows, bio, statewide = set(), [], 0, 0
    for r in raw:
        if r["incidentType"] == "Biological": bio += 1; continue
        if r["fipsCountyCode"] == "000": statewide += 1; continue
        key = (r["fipsStateCode"] + r["fipsCountyCode"], r["disasterNumber"])
        if key in seen: continue
        seen.add(key)
        rows.append((key[0], r["disasterNumber"], r["incidentType"], r["declarationType"], r["fyDeclared"], r["declarationTitle"], (r.get("declarationDate") or "")[:10]))
    replace("hazards", "fips VARCHAR, disaster_number INTEGER, incident_type VARCHAR, declaration_type VARCHAR, fy INTEGER, title VARCHAR, declared VARCHAR", rows)
    set_meta("fema_note", f"{len(raw)} rows since FY2016; {bio} COVID-19 rows and {statewide} statewide rows left out")

def pct_rank(values):
    """Map each value to its percentile (0 to 100) within the list."""
    s = sorted(values); n = len(s)
    import bisect
    return {v: 100 * (bisect.bisect_left(s, v) + bisect.bisect_right(s, v)) / (2 * n) for v in set(values)}

SCORE_DDL = "sector VARCHAR, fips VARCHAR, concentration DOUBLE, workforce DOUBLE, hazard DOUBLE, mfg_share DOUBLE, lf_change DOUBLE, n_disasters INTEGER"
def scores():
    stat = collections.defaultdict(dict)
    for r in q("SELECT fips, variable, value FROM county_stats"): stat[r["fips"]][r["variable"]] = r["value"]
    ndis = {r["fips"]: r["n"] for r in q("SELECT fips, count(*) n FROM hazards GROUP BY fips")}
    all_fips = [r["fips"] for r in q("SELECT fips FROM counties")]
    hz = pct_rank([ndis.get(f, 0) for f in all_fips])
    full = {v["id"]: v.get("full_at", C.FULL_AT) for v in C.VIEWS}
    for view in ("all", ""):   # the workforce score ranks a county against the others in the same table: all contracts, or the five sectors
        t = tables(view)
        monitored = [r["fips"] for r in q(f"SELECT DISTINCT fips FROM {t['spend']} WHERE amount > 0")]
        if not monitored: continue
        mfg, lfc = {}, {}
        for f in monitored:
            s = stat.get(f, {}); lf, lf0, m = s.get("Count_Person_InLaborForce"), s.get("Count_Person_InLaborForce@prior"), s.get("Count_Worker_NAICSManufacturing")
            if lf and m is not None: mfg[f] = m / lf
            if lf and lf0: lfc[f] = lf / lf0 - 1
        pm, pl = pct_rank(list(mfg.values())), pct_rank(list(lfc.values()))
        rows = []
        for r in q(f"SELECT sector, fips, share FROM {t['spend']} WHERE amount > 0"):
            f = r["fips"]
            # Concentration: square-root scale that reaches 100 at the view's full_at share of national spend (20% for a sector, 5% for all contracts).
            conc = min(100.0, 100 * math.sqrt(r["share"] / full[r["sector"]])) if r["share"] else 0.0
            parts = [100 - pm[mfg[f]]] if f in mfg else []
            if f in lfc: parts.append(100 - pl[lfc[f]])
            work = sum(parts) / len(parts) if parts else None
            rows.append((r["sector"], f, round(conc, 1), None if work is None else round(work, 1), round(hz[ndis.get(f, 0)], 1), mfg.get(f), lfc.get(f), ndis.get(f, 0)))
        replace(t["scores"], SCORE_DDL, rows)

PHEN = {"TO": "Extreme", "HU": "Extreme", "EW": "Extreme", "SS": "Extreme", "BZ": "Extreme", "HI": "Extreme", "IS": "Severe", "WS": "Severe", "TR": "Severe",
        "TI": "Severe", "FF": "Severe", "SV": "Severe", "HW": "Severe", "WC": "Severe", "EH": "Severe"}
def replay():
    cents = collections.defaultdict(list)
    for r in q("SELECT fips, state, lon, lat FROM counties"): cents[r["state"]].append((r["fips"], r["lon"], r["lat"]))
    C.REPLAY.mkdir(parents=True, exist_ok=True)
    for ev in C.REPLAY_EVENTS:
        if ev.get("kind") == "news":   # headlines from the GDELT archive instead of weather warnings
            from . import news
            out = news.build_replay(ev)
            (C.REPLAY / f"{ev['id']}.json").write_text(json.dumps(out, indent=0))
            log(f"  replay {ev['id']}: {out['read']} articles read, kept {len(out['articles'])} naming a supplier and {len(out['hits'])} incident headlines in monitored counties"); continue
        groups = {}
        for f in S.iem_events(ev["valid"]).get("features", []):
            p = f["properties"]; ugc = p.get("ugc") or ""
            if p.get("significance") != "W" or p.get("phenomena") not in PHEN or ugc[:2] not in ev["states"]: continue
            if ugc[2] == "C": fips = [C.STATE_ABBR[ugc[:2]] + ugc[3:]]
            else: fips = [c for c, x, y in cents[ugc[:2]] if f.get("geometry") and geo.contains(f["geometry"], x, y)]
            key = (p["wfo"], p["phenomena"], p["eventid"])
            g = groups.setdefault(key, {"id": f"replay:{ev['id']}:{p['wfo']}.{p['phenomena']}.{p['eventid']}", "event": p["event_label"], "severity": PHEN[p["phenomena"]],
                                        "headline": f"{p['event_label']} issued by NWS {p['wfo']}", "effective": p["utc_issue"], "expires": p["utc_expire"], "fips": set()})
            g["fips"].update(fips)
        alerts = [dict(g, fips=sorted(g["fips"])) for g in groups.values() if g["fips"]]
        out = {"id": ev["id"], "label": ev["label"], "valid": ev["valid"], "source": "Iowa Environmental Mesonet archive of National Weather Service warnings", "alerts": alerts}
        (C.REPLAY / f"{ev['id']}.json").write_text(json.dumps(out, indent=1))
        log(f"  replay {ev['id']}: {len(alerts)} warnings, {len({c for a in alerts for c in a['fips']})} counties, types {collections.Counter(a['event'] for a in alerts).most_common(4)}")

STEPS = {"shapes": shapes, "spend": spend, "suppliers": suppliers, "dc": dc, "fema": fema, "scores": scores, "replay": replay}

# ---------- the steps above as feeds: what each is, and how often the running server refreshes it (dibwatch/runs.py) ----------
# These sources were written before dibwatch/feeds/ existed. Each is declared here the way a feed module declares
# itself, so the feed page lists them beside the others and the server's scheduler keeps them current. "replay" is
# not one: its files ship with the code. A step is a function of this module, so a step's summary is what it logs.
DAY = 86400
_USA = ("USAspending.gov", [("USAspending.gov", "https://www.usaspending.gov/")], "A work of the US Government; the API asks for no key or account.")
def _spend_keys(): return "SELECT sector || ':' || fips, hash(amount) FROM county_spend UNION ALL SELECT sector || ':' || fips, hash(amount) FROM all_spend"
def _newest_stat():
    r = q("SELECT max(date) d FROM county_stats WHERE variable = 'UnemploymentRate_Person'")
    return None, (f"unemployment figures to {r[0]['d']}" if r and r[0]["d"] else None)
def _newest_fema():
    r = q("SELECT max(declared) d FROM hazards")
    try: return (datetime.date.fromisoformat(r[0]["d"]) if r and r[0]["d"] else None), None
    except ValueError: return None, None
def _summary(fn, *tables_):
    """A step as the scheduler calls it: run it, and say what it left in its tables."""
    def run():
        fn()
        return ", ".join(f"{t}: {q(f'SELECT count(*) n FROM {t}')[0]['n']:,} rows" for t in tables_)
    return run
BASE = [
    types.SimpleNamespace(NAME="shapes", ORDER=10, seed=_summary(shapes, "counties"), __doc__="County and state shapes, and each county's name and centre.",
        ABOUT={"title": "County shapes", "publisher": "us-atlas (US Census Bureau boundaries)", "pages": [("us-atlas", "https://github.com/topojson/us-atlas")], "terms": "Census Bureau boundary files, public domain; us-atlas is ISC licensed.",
               "ties": ["counties"], "why": "County boundaries change every few years. It is loaded by the seed command and run again only when asked for.", "held": ("SELECT count(*) FROM counties", "counties")}),
    types.SimpleNamespace(NAME="spend", ORDER=20, seed=_summary(spend, "county_spend", "all_spend"), __doc__="Defense prime contract obligations by county, for the five sectors and for all contracts.",
        ABOUT={"title": "Contract spending by county", "publisher": _USA[0], "pages": _USA[1], "terms": _USA[2], "ties": ["counties"], "every": 7 * DAY, "min_gap": 6 * 3600,
               "why": "USAspending is updated daily, but Defense contract data is published about 90 days late and revised for months. A week keeps the totals current without asking for them every day.",
               "held": ("SELECT (SELECT count(*) FROM county_spend) + (SELECT count(*) FROM all_spend)", "county and view rows"), "keys": _spend_keys()}),
    types.SimpleNamespace(NAME="suppliers", ORDER=30, seed=_summary(suppliers, "suppliers", "awards", "all_suppliers", "all_awards"), __doc__="Prime contractors and largest contracts for the 25 largest counties of each view.",
        ABOUT={"title": "Suppliers and contracts", "publisher": _USA[0], "pages": _USA[1], "terms": _USA[2], "ties": ["counties"], "every": 30 * DAY, "after": ["spend"], "min_gap": 6 * 3600,
               "why": "It follows the spending: when the county totals change, the supplier lists of the largest counties are read again (about 300 requests, one a second). Counties opened on the page since are refreshed when they are next opened.",
               "held": ("SELECT (SELECT count(*) FROM suppliers) + (SELECT count(*) FROM all_suppliers)", "supplier rows")}),
    types.SimpleNamespace(NAME="dc", ORDER=40, seed=_summary(dc, "county_stats", "county_series"), __doc__="Workforce and income figures for every county, with five years of history for the largest.",
        ABOUT={"title": "Workforce and income", "publisher": "Data Commons (BLS, Census Bureau)", "pages": [("Data Commons", "https://datacommons.org/")], "terms": "Data Commons asks for a free API key; the figures keep their sources' terms (BLS and Census Bureau, public domain).",
               "ties": ["counties"], "every": 30 * DAY, "min_gap": 6 * 3600, "why": "The unemployment and labor force figures are monthly; the others yearly.",
               "held": ("SELECT count(*) FROM county_stats", "county figures"), "newest": _newest_stat, "keys": "SELECT fips || ':' || variable, hash(date, value) FROM county_stats"}),
    types.SimpleNamespace(NAME="fema", ORDER=50, seed=_summary(fema, "hazards"), __doc__="Federal disaster declarations by county since FY2016.",
        ABOUT={"title": "Disaster declarations", "publisher": "FEMA (OpenFEMA)", "pages": [("OpenFEMA", "https://www.fema.gov/about/openfema")], "terms": "This product uses the FEMA OpenFEMA API, but is not endorsed by FEMA.",
               "ties": ["counties"], "every": 7 * DAY, "min_gap": 6 * 3600, "why": "Declarations are added as they are made; a week is soon enough for a ten-year count.",
               "held": ("SELECT count(*) FROM hazards", "county declarations"), "newest": _newest_fema, "keys": "SELECT fips || ':' || disaster_number, hash(title) FROM hazards"}),
    types.SimpleNamespace(NAME="scores", ORDER=60, seed=_summary(scores, "county_scores", "all_scores"), __doc__="The three parts of the risk index for every county and view, worked out from the tables above.",
        ABOUT={"title": "Risk scores", "publisher": "worked out here", "ties": ["counties"], "derived": True, "after": ["spend", "dc", "fema"], "why": "It asks no source: it runs after the spending, the workforce figures or the declarations change.",
               "held": ("SELECT (SELECT count(*) FROM county_scores) + (SELECT count(*) FROM all_scores)", "county and view rows"),
               "keys": "SELECT sector || ':' || fips, hash(concentration, workforce, hazard) FROM county_scores UNION ALL SELECT sector || ':' || fips, hash(concentration, workforce, hazard) FROM all_scores"}),
]
FEEDS = {m.NAME: m for m in discover() if hasattr(m, "seed")}      # feed modules with a seed step of their own, run after the steps above
DEFAULT = list(STEPS) + [n for n, m in FEEDS.items() if getattr(m, "SEED_DEFAULT", True)]
SEEDED = {"counties", "county_spend", "county_scores", "county_stats", "hazards"}
def seeded():
    """True when a full seed has finished: the tables the app needs, the map shapes and the finish mark are all there."""
    have = {r["table_name"] for r in q("SELECT table_name FROM information_schema.tables")}
    return SEEDED <= have and (C.GEO / "counties.geojson").exists() and bool(q("SELECT 1 FROM meta WHERE key='seeded_at'"))

def main(argv):
    try: connect()
    except Exception as e:   # DuckDB lets one process open the file for writing: the server, when it is running
        if "lock" in str(e).lower(): sys.exit(f"The database is open in another process, most likely the server ({C.DB_PATH}). The server refreshes every feed by itself "
                                              "(its feed page shows when each runs next, and an admin can run one at once there). To run this command, stop the server first.")
        raise
    if "--list" in argv:
        for name in STEPS: print(f"{name:12} base")
        for name, m in FEEDS.items(): print(f"{name:12} feed{'' if name in DEFAULT else ', only when named'}  {(m.__doc__ or '').strip().splitlines()[0]}")
        return
    if_empty = "--if-empty" in argv
    if if_empty:   # container start: seed a new volume once, leave a seeded one alone
        if seeded(): return log("already seeded, nothing to do")
        shipped = all((C.REPLAY / f"{ev['id']}.json").exists() for ev in C.REPLAY_EVENTS)
        argv = [s for s in DEFAULT if not (s == "replay" and shipped)]   # the replay files come with the code
    argv = [a for a in argv if not a.startswith("--")]
    if (not argv or "dc" in argv) and not os.environ.get("DC_API_KEY"):   # say so now, not several minutes into the run
        sys.exit("DC_API_KEY is not set. Get a free key at https://apikeys.datacommons.org and put DC_API_KEY=<key> in .env.")
    unknown = [a for a in argv if a.partition(":")[0] not in STEPS and a not in FEEDS]
    if unknown: sys.exit(f"Unknown step {unknown}. Run with --list to see the steps.")
    from . import runs   # every step writes its row to feed_runs (kind 'seed'), so the feed page shows it beside the server's own runs
    if runs.recover(): log("runs left marked as running by a process that stopped are marked interrupted")
    base = {m.NAME: m for m in BASE}; failed = []
    for arg in (argv or DEFAULT):   # "spend:all" runs a step for the named views only
        name, _, only = arg.partition(":")
        log(arg)
        if name in STEPS:   # a base step that fails stops the job: nothing after it can be built without it
            if name not in base: STEPS[name](); set_meta(f"seeded:{name}", C.utcnow().strftime("%Y-%m-%d %H:%M UTC")); continue   # replay: files, not a feed
            outcome, out = runs.run_step(name, "seed", note=f"views {only}" if only else None, fn=(lambda n=name, o=only: STEPS[n](o.split(","))) if only else None, module=base[name])
            if outcome == "failed": sys.exit(f"{name} failed: {out}")
            log(f"  {out}"); continue
        outcome, out = runs.run_step(name, "seed", module=FEEDS[name])   # a later feed that is down must not undo the base seed; the summary says which
        if outcome == "failed": failed.append(name); log(f"  FAILED: {str(out)[:300]}"); continue
        log(f"  {out}")
    if any(a.partition(":")[0] in STEPS for a in (argv or DEFAULT)): set_meta("seeded_at", C.utcnow().strftime("%Y-%m-%d %H:%M UTC"))   # a run of feed steps alone does not re-date the base data
    log("done" if not failed else f"done, with failures: {failed}")
    if failed and not if_empty: sys.exit(1)

if __name__ == "__main__":
    main(sys.argv[1:])
