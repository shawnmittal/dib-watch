"""Seed job: pulls the public data, keys it by county FIPS, scores it and writes the DuckDB file.

Run with the app stopped:   .venv/bin/python -m dibwatch.seed                      (every step)
                            .venv/bin/python -m dibwatch.seed spend dc              (chosen steps)
                            .venv/bin/python -m dibwatch.seed spend:all suppliers:all scores   (refresh one view and leave the others as they are)
                            .venv/bin/python -m dibwatch.seed --if-empty            (seed only when nothing is there yet; the container runs this at start)
                            .venv/bin/python -m dibwatch.seed --list                (every step, and which ones a plain run leaves out)

The steps after "replay" are the feed modules in dibwatch/feeds that have a seed() of their own. A feed that marks
itself SEED_DEFAULT = False (it is slow or optional) runs only when named.
"""
import collections, datetime, json, math, os, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from . import config as C, sources as S, geo
from .db import connect, q, w, bulk, set_meta, tables, tx
from .feeds import discover

FETCH = threading.Lock()   # two first visits to the same county must not both insert its rows

def log(*a): print(time.strftime("%H:%M:%S"), *a, flush=True)
def replace(table, ddl, rows):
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
        for _ in ex.map(lambda j: fetch_suppliers(*j), jobs):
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
FEEDS = {m.NAME: m for m in discover() if hasattr(m, "seed")}      # feed modules with a seed step of their own, run after the steps above
DEFAULT = list(STEPS) + [n for n, m in FEEDS.items() if getattr(m, "SEED_DEFAULT", True)]
SEEDED = {"counties", "county_spend", "county_scores", "county_stats", "hazards"}
def seeded():
    """True when a full seed has finished: the tables the app needs, the map shapes and the finish mark are all there."""
    have = {r["table_name"] for r in q("SELECT table_name FROM information_schema.tables")}
    return SEEDED <= have and (C.GEO / "counties.geojson").exists() and bool(q("SELECT 1 FROM meta WHERE key='seeded_at'"))

def main(argv):
    C.load_env(); connect()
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
    failed = []
    for arg in (argv or DEFAULT):   # "spend:all" runs a step for the named views only
        name, _, only = arg.partition(":")
        log(arg)
        if name in STEPS: STEPS[name](only.split(",")) if only else STEPS[name]()
        else:
            try: log(f"  {FEEDS[name].seed()}")
            except Exception as e:   # a later feed that is down must not undo the base seed; the summary says which
                failed.append(name); log(f"  FAILED: {type(e).__name__}: {str(e)[:300]}"); continue
        set_meta(f"seeded:{name}", C.utcnow().strftime("%Y-%m-%d %H:%M UTC"))
    if any(a.partition(":")[0] in STEPS for a in (argv or DEFAULT)): set_meta("seeded_at", C.utcnow().strftime("%Y-%m-%d %H:%M UTC"))   # a run of feed steps alone does not re-date the base data
    log("done" if not failed else f"done, with failures: {failed}")
    if failed and not if_empty: sys.exit(1)

if __name__ == "__main__":
    main(sys.argv[1:])
