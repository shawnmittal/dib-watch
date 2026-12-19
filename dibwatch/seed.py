"""Seed job: pulls the public data, keys it by county FIPS, scores it and writes the DuckDB file.

Run with the app stopped:   .venv/bin/python -m dibwatch.seed            (every step)
                            .venv/bin/python -m dibwatch.seed spend dc    (chosen steps)
"""
import collections, datetime, json, math, sys, time
from concurrent.futures import ThreadPoolExecutor
from . import config as C, sources as S, geo
from .db import connect, q, w, bulk, set_meta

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
    (C.WEB / "data").mkdir(parents=True, exist_ok=True)
    (C.WEB / "data" / "counties.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": feats}, separators=(",", ":")))
    states = [{"type": "Feature", "properties": {"name": n}, "geometry": {"type": "MultiPolygon", "coordinates": c}} for _, n, c in geo.decode(topo, "states")]
    (C.WEB / "data" / "states.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": states}, separators=(",", ":")))
    replace("counties", "fips VARCHAR, name VARCHAR, state VARCHAR, lon DOUBLE, lat DOUBLE", rows)

def spend():
    rows = []
    for s in C.SECTORS:
        res = [(f, n, a) for f, n, a in S.county_totals(s["naics"]) if len(f) == 5 and a]
        total = sum(a for _, _, a in res if a > 0)
        res.sort(key=lambda r: -r[2])
        for i, (f, n, a) in enumerate(res):
            rows.append((s["id"], f, n, a, a / total if a > 0 else None, i + 1 if a > 0 else None))
        log(f"  {s['id']}: {len(res)} counties, ${total/1e9:.1f}B, top {res[0][1]} {100*res[0][2]/total:.1f}%")
    replace("county_spend", "sector VARCHAR, fips VARCHAR, usa_name VARCHAR, amount DOUBLE, share DOUBLE, rank INTEGER", rows)

def fetch_suppliers(sector_id, fips):
    """Fetch and store suppliers and top awards for one county and sector. Also used by the app on first click."""
    s = next(x for x in C.SECTORS if x["id"] == sector_id)
    st, county = C.STATE_FIPS[fips[:2]], fips[2:]
    tot = (q("SELECT amount FROM county_spend WHERE sector=? AND fips=?", [sector_id, fips]) or [{"amount": None}])[0]["amount"]
    rec = S.recipients(s["naics"], st, county); aw = S.awards(s["naics"], st, county)
    w("DELETE FROM suppliers WHERE sector=? AND fips=?", [sector_id, fips]); w("DELETE FROM awards WHERE sector=? AND fips=?", [sector_id, fips])
    if rec: w("INSERT INTO suppliers VALUES (?,?,?,?,?,?)", [(sector_id, fips, n, u, a, a / tot if tot and tot > 0 else None) for n, u, a in rec], many=True)
    if aw: w("INSERT INTO awards VALUES (?,?,?,?,?,?,?,?,?)", [(sector_id, fips) + r for r in aw], many=True)
    w("DELETE FROM fetched WHERE sector=? AND fips=? AND kind='suppliers'", [sector_id, fips])
    w("INSERT INTO fetched VALUES (?,?,'suppliers',now())", [sector_id, fips])

def suppliers():
    jobs = [(s["id"], r["fips"]) for s in C.SECTORS for r in q("SELECT fips FROM county_spend WHERE sector=? AND rank<=? ORDER BY rank", [s["id"], C.TOP_N])]
    done = 0
    with ThreadPoolExecutor(2) as ex:
        for _ in ex.map(lambda j: fetch_suppliers(*j), jobs):
            done += 1
            if done % 25 == 0: log(f"  suppliers {done}/{len(jobs)}")
    log(f"  suppliers: {q('SELECT count(*) n FROM suppliers')[0]['n']} rows, awards: {q('SELECT count(*) n FROM awards')[0]['n']} rows")

STATS = ["UnemploymentRate_Person", "Count_Person_InLaborForce", "Count_Worker_NAICSManufacturing", "Count_Person", "Median_Income_Household"]
SERIES = ["UnemploymentRate_Person", "Count_Person_InLaborForce"]
def fetch_series(fips_list):
    """Five years of monthly history for the given counties. Also used by the app on first click."""
    cutoff = f"{datetime.date.today().year - 5}-01"
    for i in range(0, len(fips_list), 20):
        chunk = fips_list[i:i + 20]
        rows = [r for r in S.dc_observations(SERIES, dcids=["geoId/" + f for f in chunk]) if r[2] >= cutoff]
        w("DELETE FROM county_series WHERE fips IN (SELECT unnest(?))", [chunk])
        bulk("county_series", rows)
        w("DELETE FROM fetched WHERE kind='series' AND fips IN (SELECT unnest(?))", [chunk])
        w("INSERT INTO fetched VALUES ('', ?, 'series', now())", [(f,) for f in chunk], many=True)

def dc():
    latest = S.dc_observations(STATS, date="LATEST")
    lf_dates = collections.Counter(r[2] for r in latest if r[1] == "Count_Person_InLaborForce")
    lf_date = lf_dates.most_common(1)[0][0]
    prior = f"{int(lf_date[:4]) - 1}{lf_date[4:]}"
    before = [(f, v + "@prior", d, val, s, u) for f, v, d, val, s, u in S.dc_observations(["Count_Person_InLaborForce"], date=prior)]
    replace("county_stats", "fips VARCHAR, variable VARCHAR, date VARCHAR, value DOUBLE, source VARCHAR, source_url VARCHAR", latest + before)
    log(f"  labor force dates: latest {lf_date}, prior {prior}")
    top = [r["fips"] for r in q("SELECT DISTINCT fips FROM county_spend WHERE rank<=?", [C.TOP_N])]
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

def scores():
    stat = collections.defaultdict(dict)
    for r in q("SELECT fips, variable, value FROM county_stats"): stat[r["fips"]][r["variable"]] = r["value"]
    ndis = {r["fips"]: r["n"] for r in q("SELECT fips, count(*) n FROM hazards GROUP BY fips")}
    all_fips = [r["fips"] for r in q("SELECT fips FROM counties")]
    hz = pct_rank([ndis.get(f, 0) for f in all_fips])
    monitored = [r["fips"] for r in q("SELECT DISTINCT fips FROM county_spend WHERE amount > 0")]
    mfg, lfc = {}, {}
    for f in monitored:
        s = stat.get(f, {}); lf, lf0, m = s.get("Count_Person_InLaborForce"), s.get("Count_Person_InLaborForce@prior"), s.get("Count_Worker_NAICSManufacturing")
        if lf and m is not None: mfg[f] = m / lf
        if lf and lf0: lfc[f] = lf / lf0 - 1
    pm, pl = pct_rank(list(mfg.values())), pct_rank(list(lfc.values()))
    rows = []
    for r in q("SELECT sector, fips, share FROM county_spend WHERE amount > 0"):
        f = r["fips"]
        # Concentration: square-root scale that reaches 100 at 20% of national sector spend.
        conc = min(100.0, 100 * math.sqrt(r["share"] / 0.20)) if r["share"] else 0.0
        parts = [100 - pm[mfg[f]]] if f in mfg else []
        if f in lfc: parts.append(100 - pl[lfc[f]])
        work = sum(parts) / len(parts) if parts else None
        rows.append((r["sector"], f, round(conc, 1), None if work is None else round(work, 1), round(hz[ndis.get(f, 0)], 1), mfg.get(f), lfc.get(f), ndis.get(f, 0)))
    replace("county_scores", "sector VARCHAR, fips VARCHAR, concentration DOUBLE, workforce DOUBLE, hazard DOUBLE, mfg_share DOUBLE, lf_change DOUBLE, n_disasters INTEGER", rows)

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
def main(argv):
    C.load_env(); connect()
    for name in (argv or list(STEPS)):
        log(name); STEPS[name]()
    set_meta("seeded_at", datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"))
    log("done")

if __name__ == "__main__":
    main(sys.argv[1:])
