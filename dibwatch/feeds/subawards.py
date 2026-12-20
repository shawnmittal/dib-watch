"""Second tier: what Defense prime contractors report paying to subcontractors, by county and by town (USAspending subawards).

DIB-Watch knows prime contracts by county. USAspending also publishes subawards: whom a prime paid, when, how much and
where. This feed reads the Defense subawards dated inside config.WINDOW that are MIN_USD ($1,000,000) or more in either
direction, and writes
  subawards           one row per record counted, with the county and the town it was put in
  subaward_counties   second-tier dollars, suppliers and primes by county, all contracts
  subaward_sectors    the same for each of the five sectors, by the NAICS code of the prime award (each row carries it)
  subaward_left_out   every record that was read and not counted, with the reason
  sites, site_figures the towns the records name, each with a position (kind 'subaward_town'), so an alert can list
                      the sites inside a warning's own area (dibwatch/sites.py)

READ THIS BEFORE USING A FIGURE FROM THESE TABLES
  - Subaward dollars are NOT additional to prime obligations. They are money a prime passed on out of its own award.
    They have a measure of their own (subaward_usd) and are never added to county_spend, all_spend or anything else.
  - They are reported by the prime contractor to SAM.gov, not by the government, and only at $30,000 or more.
    USAspending's own page "Subaward Data Quality" says: "Duplication of subaward records is common. Prime recipients
    often re-report data covering all subawards they have issued to date under a prime award ... This kind of
    re-reporting can lead to substantial duplication of data ... and result in excessively large subaward amounts
    which sometimes exceed the prime award amount." A record the source lists more than once, alike in prime award,
    subaward number, date, amount, subrecipient, description and both places, is counted once (`reports` says how
    many times it was listed). Nothing subtler is removed, so totals can still run high.
  - The amount field holds plain mistakes, some of them in the billions: a purchase order number typed where the
    amount should be. Three mechanical rules set such records aside (subaward_left_out), and nothing else is judged:
      1. the amount equals the subaward's own number (number 6580183271, amount $6,580,183,271);
      2. the amount is a whole number of ten digits or more with the length and the first four digits of at least
         FAMILY of the same prime's subaward numbers (a prime whose orders are numbered 4106237100, 4106382460 ...
         reporting an amount of $4,106,662,315);
      3. the record is CHECK_USD or more and larger than the whole prime award it is reported under (the larger of
         the award's obligations and its value with all options, from the award's own page). USAspending's
         glossary: "sub-award amounts generally should not exceed the Current Award Amount for their associated
         prime award". This rule also catches money that may be real and is reported under the wrong award;
         those records are listed too.
    A wrong amount under CHECK_USD that passes rules 1 and 2 is not caught.
  - A figure is net and keeps its sign. A negative record is a de-obligation and is part of every total.
  - Where. A record has a place of performance and the subrecipient's own address, and the place of performance is
    often empty (only "USA"): on 2026-12-20 for about a quarter of the records dated up to November 2024, for nearly
    all dated December 2024 and for every one dated after 2025-01-19. Such a record is put at the subrecipient's
    address; `basis` says which was used ('performed' or 'subrecipient'). Where a record gives both, they name the
    same town four times in five; the summary has the counts.
  - The window is by the date of the subaward, not of the prime award's obligations.
  - Scope. Only records of MIN_USD or more in either direction are read. The source's own count and sum of the
    records under that line are in the summary (subawards:summary). To read more, lower MIN_USD and raise MAX_PAGES.

Sources and terms, checked live on 2026-12-20 (docs/feeds.md has the detail):
  - USAspending API, api.usaspending.gov/api/v2: search/spending_by_award with "spending_level": "subawards" (100 rows
    a page), spending_by_award_count, spending_by_geography, spending_over_time, awards/<id>. A US Government
    service: no key, no account, no agreement asked. Its site links one notice, on the use of Dun & Bradstreet
    data, whose text was not read; this feed uses no D&B number. One request at a time, PACE seconds apart.
  - Census Bureau Gazetteer Files, 2025: places, county subdivisions and ZIP code tabulation areas, each with a
    representative point. A work of the US Government, not subject to copyright in the United States (17 USC 105).
    The Bureau publishes its data as open data and asks to be cited as the source. Three downloads of about 1 MB,
    kept under cache/subawards/gazetteer.

A town is placed at the gazetteer place or county subdivision of its name in its state (confidence 'town'), else at
the centre of its ZIP code area ('zip'), else at the centre of the county the record names ('county': not a position
for the town, only for the county)."""
import gzip, hashlib, io, json, os, re, shutil, time, zipfile
from urllib.parse import quote
from .. import config as C, db, geo, http, sources
from .. import sites as _sites   # declares the sites and site_figures tables this feed fills
from ..db import q

NAME = "subawards"
LABEL = "Second-tier suppliers"
NOTE = "Subawards of $1M or more that Defense primes report to SAM.gov (USAspending), by county and town. Part of prime obligations, never added to them. Loaded by hand, not on a timer."
ORDER = 300
SEED_DEFAULT = False      # some 500 requests at one a second: ten minutes or more, so the plain seed job leaves it out
ABOUT = {"title": "Second tier (subawards)", "publisher": "USAspending.gov (reported by prime contractors to SAM.gov); Census Bureau Gazetteer", "pages": [("USAspending.gov", "https://www.usaspending.gov/"), ("Gazetteer files", "https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html")],
         "terms": "Works of the US Government; the API asks for no key or account.", "ties": ["counties", "sites"], "every": 30 * 86400, "optional": True, "min_gap": 86400,
         "why": "Primes report a subaward by the end of the month after it is made, so a month is as often as the records change. A full pull is some 500 requests at one a second, about 17 minutes; the scheduler refreshes it only once it has been loaded by name.",
         "held": ("SELECT count(*) FROM subawards", "subaward records"), "newest": "SELECT max(action_date) FROM subawards", "keys": "SELECT fips, hash(subaward_usd, records) FROM subaward_counties"}

API = "https://api.usaspending.gov/api/v2/"
PACE = 1.1                # seconds between two requests; one request at a time
PAGE = 100                # the most the search gives in one page
MIN_USD = 1_000_000       # records of this much or more, in either direction, are read. Lower it to read more.
MAX_PAGES = 400           # per direction; a direction that would need more is stopped and said to be cut
CHECK_USD = 50_000_000    # the prime award's own page is read for records of this size or more (rule 3 above)
FAMILY = 3                # rule 2: this many of the prime's subaward numbers must share the amount's length and first four digits
MAX_CHECKS = 250          # prime award pages read in one run, largest record first; the rest are counted as not checked
MIN_ROWS = 1000           # fewer rows than this means the service answered with something else; nothing is written
MIN_SITE_USD = 30_000     # a town becomes a site when its records net to at least this (the reporting threshold for one subaward)
FAR_KM = 100              # a gazetteer entry outside the county a record names is still taken as the town within this distance of the county centre
EDGE_KM = 40              # a point just off the simplified county outlines (a coast, a river) goes to the nearest county centre within this distance
GAZ = "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2025_Gazetteer/2025_Gaz_{kind}_national.zip"
POP, SUB = "Sub-Award Primary Place of Performance", "Sub-Recipient Location"
FIELDS = ["Sub-Award ID", "Sub-Awardee Name", "Sub-Award Date", "Sub-Award Amount", "Awarding Sub Agency", "Prime Award ID", "Prime Recipient Name", "Sub-Award Description",
          "Sub-Recipient UEI", POP, SUB, "NAICS"]
PLACE_FIELDS = ("location_country_code", "state_code", "city_name", "county_code", "zip5")   # what is kept of a location; the subrecipient's street address is not
US = ("USA", "US")
KIND = "subaward_town"
SOURCE = "USAspending subawards, reported by prime contractors to SAM.gov"
PERIOD = f"{C.WINDOW_LABEL}, by the date of the subaward"
CAVEAT = ("Subawards are reported by prime contractors to SAM.gov, not by the government, and only at $30,000 or more. USAspending says duplicate records are common and that subaward amounts "
          "sometimes exceed the prime award. Subaward dollars are money a prime passed on out of its own award: they are part of prime obligations and are never added to them or to anything else.")
OWN_NUMBER = "the amount is the subaward's own number"
ORDER_NUMBER = "the amount reads as one of the prime's order numbers"
OVER_PRIME = "larger than the whole prime award"
ABROAD = "no place of performance, and the subrecipient is abroad"
NO_PLACE = "no place given"
NOT_MAPPED = "in a territory the county list does not hold"
NO_COUNTY = "no county could be found"

db.register("""
-- One row per subaward record counted. subaward_usd is NOT additional to prime obligations: it is money a prime passed on, self-reported by the prime. Never add it to county_spend, all_spend or an award's amount.
CREATE TABLE IF NOT EXISTS subawards (subaward_key VARCHAR, subaward_id VARCHAR, action_date DATE, subaward_usd DOUBLE, description VARCHAR, subrecipient VARCHAR, subrecipient_uei VARCHAR,
  prime_award_id VARCHAR, prime_internal_id VARCHAR, prime_recipient VARCHAR, sub_agency VARCHAR, naics VARCHAR, sector VARCHAR,   -- naics is the prime award's; sector is the config.SECTORS id it falls in, or NULL
  basis VARCHAR,                                                             -- 'performed': the record's place of performance. 'subrecipient': it gave none, so the subrecipient's address
  town VARCHAR, state VARCHAR, zip VARCHAR, fips VARCHAR, fips_basis VARCHAR,   -- the place used, as the record writes it. fips_basis 'record': the record names the county. 'position': the county the town's position falls in
  site_id VARCHAR,                                                           -- the town's row in sites; NULL when the record names no town or the town's records net under the site threshold
  subrecipient_town VARCHAR, subrecipient_state VARCHAR,                     -- where the subrecipient is, whichever place was used
  reports INTEGER);                                                          -- times the source lists the identical record; it is counted once
CREATE TABLE IF NOT EXISTS subawards_load AS SELECT * FROM subawards LIMIT 0;   -- where a reload lands before it is swapped in; empty between reloads
-- Second-tier dollars by county, all contracts. performed_usd + by_address_usd = subaward_usd (the two bases). source_performed_usd is USAspending's own county total by place of performance:
-- every size of record, the ones set aside and the repeats included, records without a place of performance not. It is there to compare, never to add.
CREATE TABLE IF NOT EXISTS subaward_counties (fips VARCHAR, subaward_usd DOUBLE, records INTEGER, subrecipients INTEGER, primes INTEGER, top_subrecipient VARCHAR, top_subrecipient_usd DOUBLE,
  performed_usd DOUBLE, by_address_usd DOUBLE, source_performed_usd DOUBLE, period VARCHAR, fetched_at TIMESTAMP);
-- The same by sector of the prime award. Each row is a part of the county's row in subaward_counties: never add a sector to it.
CREATE TABLE IF NOT EXISTS subaward_sectors (sector VARCHAR, fips VARCHAR, subaward_usd DOUBLE, records INTEGER, subrecipients INTEGER, primes INTEGER, top_subrecipient VARCHAR, top_subrecipient_usd DOUBLE);
-- Records read and not counted, with the reason. Not part of any figure.
CREATE TABLE IF NOT EXISTS subaward_left_out (subaward_key VARCHAR, reason VARCHAR, note VARCHAR, subaward_id VARCHAR, action_date DATE, subaward_usd DOUBLE, subrecipient VARCHAR, prime_recipient VARCHAR,
  prime_award_id VARCHAR, prime_internal_id VARCHAR, town VARCHAR, state VARCHAR, reports INTEGER);
""")

def _usd(v): return "n/a" if v is None else ("-" if v < 0 else "") + (f"${abs(v)/1e9:.2f}B" if abs(v) >= 1e9 else f"${abs(v)/1e6:.1f}M" if abs(v) >= 1e6 else f"${abs(v)/1e3:.0f}K")
def _text(v): return " ".join(str(v or "").split())

# ---------- requests ----------
_run = {"requests": 0, "cached": 0}

def _post(path, body=None):
    """The one place this feed touches USAspending. The test swaps it for saved samples. body None is a GET."""
    _run["requests"] += 1
    return http.get_json(API + path, body, min_interval=PACE)

def _cached(cache, name, path, body=None, trim=None):
    """A reply kept for the day under the cache folder (cut by `trim` first), so a run that stopped part way picks up where it was."""
    f = cache / f"{name}.json.gz"
    if f.exists():
        _run["cached"] += 1
        with gzip.open(f, "rt", encoding="utf-8") as h: return json.load(h)
    r = _post(path, body)
    if trim: r = trim(r)
    cache.mkdir(parents=True, exist_ok=True); part = cache / f"{name}.part"
    with gzip.open(part, "wt", encoding="utf-8") as h: json.dump(r, h)
    os.replace(part, f)
    return r

def _filters(direction=None):
    """The existing Defense prime-contract filters (sources._filters), for subawards performed in the United States or with no place of performance.
    'up' adds records of MIN_USD or more, 'down' de-obligations of MIN_USD or more; None is every size."""
    f = dict(sources._filters([]), place_of_performance_scope="domestic")
    if direction: f["award_amounts"] = [{"lower_bound": MIN_USD} if direction == "up" else {"upper_bound": -MIN_USD}]
    return f

def _trim_page(r):
    """A page of the search, cut to what the feed reads. The subrecipient's street address is dropped here and never stored."""
    out = []
    for x in r.get("results") or []:
        y = {k: x.get(k) for k in FIELDS if k not in (POP, SUB)}; y["prime_award_generated_internal_id"] = x.get("prime_award_generated_internal_id")
        for k in (POP, SUB): y[k] = {f: (x.get(k) or {}).get(f) for f in PLACE_FIELDS}
        out.append(y)
    return {"results": out}

def _trim_award(r):
    """A prime award's page, cut to the four figures read. The full page also carries officers' names and pay, which are never kept."""
    return {"id": r.get("generated_unique_award_id"), "obligations": r.get("total_obligation"), "potential": r.get("base_and_all_options"), "subaward_count": r.get("subaward_count"), "total_subaward_usd": r.get("total_subaward_amount")}

def _count(cache, direction):
    """How many subawards the source says a direction holds (None: every size)."""
    r = _cached(cache, f"count-{direction or 'all'}", "search/spending_by_award_count/", {"filters": _filters(direction), "spending_level": "subawards"})
    return int((r.get("results") or {}).get("subcontracts") or 0)

def _sum(cache, direction):
    """The source's own sum of the same records, by spending_over_time."""
    r = _cached(cache, f"sum-{direction or 'all'}", "search/spending_over_time/", {"group": "fiscal_year", "filters": _filters(direction), "spending_level": "subawards"})
    return sum(float(x.get("aggregated_amount") or 0.0) for x in r.get("results") or [])

def _by_county(cache):
    """{fips: the source's own subaward total by place of performance}, every size of record."""
    r = _cached(cache, "geography-county", "search/spending_by_geography/", {"scope": "place_of_performance", "geo_layer": "county", "filters": _filters(), "spending_level": "subawards"},
                lambda r: {"results": [{"shape_code": x.get("shape_code"), "aggregated_amount": x.get("aggregated_amount")} for x in r.get("results") or []]})
    return {x["shape_code"]: float(x.get("aggregated_amount") or 0.0) for x in r.get("results") or [] if x.get("shape_code")}

def _pages(cache, direction, log=None):
    """Every row of a direction, largest first, and whether it was cut at MAX_PAGES. Read until a page comes back short: `hasNext` is not to be trusted far in."""
    rows, cut = [], False
    for page in range(1, MAX_PAGES + 2):
        if page > MAX_PAGES: cut = True; break
        r = _cached(cache, f"{direction}-{page:04d}", "search/spending_by_award/", {"filters": _filters(direction), "fields": FIELDS, "limit": PAGE, "page": page, "sort": "Sub-Award Amount",
                                                                                   "order": "desc" if direction == "up" else "asc", "spending_level": "subawards"}, _trim_page)
        got = r.get("results") or []; rows += got
        if log and page % 50 == 0: log(f"  {NAME}: '{direction}' page {page}, {len(rows):,} rows")
        if len(got) < PAGE: break
    return rows, cut

def _awards(cache, rows, log=None):
    """{prime award id: its obligations and its value with all options} for the awards to_check() names, one request each. An award the source has no page for is left out."""
    ids, _ = to_check(rows); out = {}
    for i, iid in enumerate(ids):
        name = "award-" + hashlib.sha1(iid.encode()).hexdigest()[:16]
        try: a = _cached(cache, name, f"awards/{quote(iid, safe='')}/", None, _trim_award)
        except RuntimeError as e:
            if "HTTP 404" not in str(e): raise
            a = {"id": iid, "missing": True}; cache.mkdir(parents=True, exist_ok=True)
            with gzip.open(cache / f"{name}.json.gz", "wt", encoding="utf-8") as h: json.dump(a, h)
        if not a.get("missing") and a.get("id") == iid: out[iid] = a
        if log and (i + 1) % 50 == 0: log(f"  {NAME}: prime award pages {i + 1}/{len(ids)}")
    return out

def _download(kind):
    """The text of one Census Gazetteer file ('place', 'cousubs', 'zcta'), downloaded once and kept under the cache folder."""
    url = GAZ.format(kind=kind); f = C.CACHE / NAME / "gazetteer" / url.rsplit("/", 1)[1]
    if not f.exists():
        _run["requests"] += 1
        raw = http.fetch(url, min_interval=2, max_bytes=30_000_000)
        f.parent.mkdir(parents=True, exist_ok=True); f.write_bytes(raw)
    with zipfile.ZipFile(io.BytesIO(f.read_bytes())) as z: return z.read(z.namelist()[0]).decode("utf-8", "replace")

def gazetteer():
    """(places and county subdivisions by state and name, ZIP code areas), from the three Census files."""
    gaz = parse_gazetteer(_download("place"), "place")
    for k, v in parse_gazetteer(_download("cousubs"), "cousub").items(): gaz.setdefault(k, []).extend(v)
    return gaz, parse_zcta(_download("zcta"))

# ---------- parsing a record (no network) ----------
def _where(d):
    """One location of a record: country, state, town and ZIP as written, and the county FIPS when the record names a county of a mapped state."""
    d = d or {}; g = lambda k: _text(d.get(k)).upper() or None
    country, state, code = g("location_country_code"), g("state_code"), g("county_code")
    named = country in US and state in C.STATE_ABBR and bool(code) and re.fullmatch(r"\d{3}", code)
    return {"country": country, "state": state, "town": g("city_name"), "zip": (g("zip5") or "")[:5] or None, "fips": C.STATE_ABBR[state] + code if named else None}

def sector_of(naics):
    """The config.SECTORS id a NAICS code falls in, or None. The code is the prime award's: a subaward has none of its own."""
    return next((s["id"] for s in C.SECTORS if any(str(naics or "").startswith(n) for n in s["naics"])), None)

def parse_row(x):
    """One search result as this feed holds it, before it is given a county. The subrecipient's street address is not kept."""
    pop, sub = _where(x.get(POP)), _where(x.get(SUB))
    naics = x.get("NAICS"); naics = (naics.get("code") if isinstance(naics, dict) else naics) or None
    desc, name, usd = _text(x.get("Sub-Award Description")), _text(x.get("Sub-Awardee Name")) or "Unknown", float(x.get("Sub-Award Amount") or 0.0)
    ident = (x.get("prime_award_generated_internal_id"), x.get("Sub-Award ID"), x.get("Sub-Award Date"), usd, name, desc, pop["state"], pop["town"], sub["country"], sub["state"], sub["town"])
    return {"key": hashlib.sha1(json.dumps(ident).encode()).hexdigest()[:20], "subaward_id": x.get("Sub-Award ID"), "day": x.get("Sub-Award Date") or None, "usd": usd, "description": desc[:300],
            "subrecipient": name, "uei": x.get("Sub-Recipient UEI") or None, "prime_award_id": x.get("Prime Award ID"), "prime_internal_id": x.get("prime_award_generated_internal_id"),
            "prime_recipient": _text(x.get("Prime Recipient Name")) or "Unknown", "sub_agency": x.get("Awarding Sub Agency"), "naics": naics, "sector": sector_of(naics), "pop": pop, "sub": sub}

def collect(by_direction):
    """{direction: [search results]} -> (rows, info). A record the source lists more than once is one row, with `reports` saying how many times."""
    held, info = {}, {"source_rows": {d: len(v) for d, v in by_direction.items()}, "read_usd": 0.0}
    for results in by_direction.values():
        for x in results:
            r = parse_row(x); info["read_usd"] += r["usd"]
            if r["key"] in held: held[r["key"]]["reports"] += 1
            else: r["reports"] = 1; held[r["key"]] = r
    rows = sorted(held.values(), key=lambda r: (-r["usd"], r["key"]))
    info.update(distinct=len(rows), repeats=sum(r["reports"] - 1 for r in rows), repeats_usd=sum(r["usd"] * (r["reports"] - 1) for r in rows))
    return rows, info

def own_number(r):
    """Rule 1: the amount is the subaward's own number, typed in the wrong field."""
    s = str(r["subaward_id"] or "").strip()
    return bool(re.fullmatch(r"\d{7,}", s)) and float(s) == abs(r["usd"])

def families(rows):
    """{prime: {(digits, first four digits): how many of its subaward numbers}}, for the all-digit numbers of ten digits or more. Rule 2 reads an amount against these."""
    out = {}
    for r in rows:
        s = str(r["subaward_id"] or "").strip()
        if re.fullmatch(r"\d{10,}", s): f = out.setdefault(r["prime_recipient"], {}); f[(len(s), s[:4])] = f.get((len(s), s[:4]), 0) + 1
    return out

def to_check(rows):
    """(the prime awards whose page is read for rule 3, how many more were over CHECK_USD and are not read). Largest record first."""
    ids = list(dict.fromkeys(r["prime_internal_id"] for r in sorted(rows, key=lambda r: -abs(r["usd"])) if abs(r["usd"]) >= CHECK_USD and r["prime_internal_id"] and not own_number(r)))
    return ids[:MAX_CHECKS], max(0, len(ids) - MAX_CHECKS)

def screen(rows, awards):
    """Set aside the records the three rules catch: r['left'] is the reason, r['note'] the figures. awards is {prime award id: {'obligations', 'potential'}}."""
    fam = families(rows)
    for r in rows:
        r["left"] = r["note"] = None
        a = awards.get(r["prime_internal_id"]) or {}; cap = max(float(a.get("obligations") or 0.0), float(a.get("potential") or 0.0))
        whole = str(int(abs(r["usd"]))) if abs(r["usd"]) >= 1e9 and r["usd"] == int(r["usd"]) else ""
        alike = fam.get(r["prime_recipient"], {}).get((len(whole), whole[:4]), 0)
        if own_number(r): r["left"], r["note"] = OWN_NUMBER, f"subaward number {r['subaward_id']}"
        elif alike >= FAMILY: r["left"], r["note"] = ORDER_NUMBER, f"{alike} subaward numbers of {r['prime_recipient']} have {len(whole)} digits and begin {whole[:4]}"
        elif abs(r["usd"]) >= CHECK_USD and cap > 0 and abs(r["usd"]) > cap:
            r["left"], r["note"] = OVER_PRIME, f"prime award {r['prime_award_id']} is {_usd(cap)} with all options; this record is {_usd(r['usd'])}"

def locate(r):
    """Choose the place a record is put at: its place of performance, or the subrecipient's address when it gives none. Returns the reason it cannot be placed, or None."""
    pop, sub = r["pop"], r["sub"]
    if pop["state"] and pop["country"] in US: basis, at = "performed", pop
    elif sub["state"] and sub["country"] in US: basis, at = "subrecipient", sub
    else:
        r.update(basis=None, state=None, town=sub["town"], zip=None, named=None)
        return ABROAD if sub["country"] and sub["country"] not in US else NO_PLACE
    r.update(basis=basis, state=at["state"], town=at["town"], zip=at["zip"], named=at["fips"])
    return None if at["state"] in C.STATE_ABBR else NOT_MAPPED

# ---------- the gazetteer (no network) ----------
_SHORT = {"st": "saint", "ste": "sainte", "ft": "fort", "mt": "mount", "hts": "heights", "spgs": "springs", "twp": "township", "boro": "borough", "jct": "junction", "afb": "air force base"}
_COMPASS = {"n": "north", "s": "south", "e": "east", "w": "west"}

def town_key(name):
    """A town's name in the form both the records and the gazetteer are matched in: 'FT. WORTH' and 'Fort Worth' are 'fort worth', 'N CHARLESTON' is 'north charleston'."""
    t = re.sub(r"[^a-z0-9]+", " ", re.sub(r"[.'`’]", "", str(name or "").lower().replace("&", " and "))).split()
    t = [_SHORT.get(w, w) for w in t]
    if len(t) > 1 and t[0] in _COMPASS: t[0] = _COMPASS[t[0]]
    return " ".join(t)

def town_keys(town):
    """The spellings to try for a town as a record writes it, most exact first: as written, without a bracket or what follows a comma, without a
    closing 'township', 'borough', 'city', 'village' or 'town', without an opening 'city of', each also with its spaces closed up ('MC LEAN' is McLean),
    and last with 'city' or 'town' added (the gazetteer has Boise as 'Boise City' and Braintree as 'Braintree Town')."""
    k = town_key(town); base = town_key(re.sub(r"\(.*?\)", " ", str(town or "")).split(",")[0])
    out = [k, base]
    for v in (k, base): out.append(re.sub(r" (township|borough|city|village|town)$", "", v))
    out.append(re.sub(r"^(city|town|village|borough|township) of ", "", base))
    out += [v.replace(" ", "") for v in out] + [base + " city", base + " town"]
    return [v for i, v in enumerate(out) if v.strip() and v not in out[:i]]

def gaz_names(name):
    """(the name without the Census descriptor, the keys it is found under). 'Fort Worth city' is Fort Worth; 'Nashville-Davidson metropolitan
    government (balance)' is also found as Nashville, 'San Buenaventura (Ventura) city' as Ventura, 'Urban Honolulu CDP' as Honolulu."""
    words = name.split(); n = len(words)
    while n > 1 and (words[n - 1][:1].islower() or words[n - 1] in ("CDP", "CCD", "UT") or words[n - 1] == "(balance)"): n -= 1
    shown = " ".join(words[:n]); keys = [town_key(shown)]
    m = re.match(r"(.+?)\s*\((.+?)\)$", shown)
    if m: keys += [town_key(m.group(1)), town_key(m.group(2))]
    joined = re.search(r"government|\(balance\)|urban county", name) or shown.endswith(" County")
    if joined and re.search(r"[-/]", shown): keys.append(town_key(re.split(r"[-/]", shown)[0]))
    if shown.startswith("Urban "): keys.append(town_key(shown[6:]))
    return shown, [k for i, k in enumerate(keys) if k and k not in keys[:i]]

def _table(text):
    """Rows of a Gazetteer file as dicts. The 2025 files are split by '|', earlier years by tabs with padded cells; the header names the columns either way."""
    lines = text.lstrip("﻿").splitlines()
    if not lines: return
    sep = "|" if "|" in lines[0] else "\t"; head = [h.strip() for h in lines[0].split(sep)]
    for line in lines[1:]:
        c = [v.strip() for v in line.split(sep)]
        if len(c) >= len(head): yield dict(zip(head, c))

def parse_gazetteer(text, kind):
    """{(state, name key): [(lon, lat, kind, land area, name, GEOID)]} from the places file (kind 'place') or the county subdivisions file ('cousub').
    Of the county subdivisions only the legal ones are kept (towns, townships, districts); the statistical ones are areas drawn for the census, not towns."""
    out = {}
    for c in _table(text):
        if kind == "cousub" and c.get("FUNCSTAT") in ("S", "F"): continue
        try: lon, lat, land = float(c["INTPTLONG"]), float(c["INTPTLAT"]), float(c.get("ALAND") or 0)
        except (KeyError, ValueError): continue
        shown, keys = gaz_names(c.get("NAME") or "")
        for k in dict.fromkeys(keys + [k.replace(" ", "") for k in keys]):   # each name also with its spaces closed up
            out.setdefault((c.get("USPS"), k), []).append((round(lon, 5), round(lat, 5), kind, land, shown, c.get("GEOID")))
    return out

def parse_zcta(text):
    """{ZIP code: (lon, lat)} from the ZIP code tabulation areas file."""
    out = {}
    for c in _table(text):
        try: out[c["GEOID"]] = (round(float(c["INTPTLONG"]), 5), round(float(c["INTPTLAT"]), 5))
        except (KeyError, ValueError): continue
    return out

def county_finder(shapes, centres):
    """find(lon, lat, state) -> the FIPS of the county of that state the point falls in, or None. shapes is the counties GeoJSON the seed job writes;
    centres is {fips: (name, state, lon, lat)}. The outlines are simplified, so a point on a coast or a river can fall just outside every county:
    it then goes to the nearest county centre of the state within EDGE_KM."""
    by, memo = {}, {}
    for f in shapes.get("features") or []:
        rings = geo.polygons(f.get("geometry")); fips = (f.get("properties") or {}).get("fips")
        if not rings or not fips: continue
        xs = [p[0] for r in rings for p in r]; ys = [p[1] for r in rings for p in r]
        by.setdefault(fips[:2], []).append((min(xs), min(ys), max(xs), max(ys), fips, f["geometry"]))
    def find(lon, lat, state):
        k = (lon, lat, state)
        if k not in memo:
            hit = next((fips for x0, y0, x1, y1, fips, g in by.get(C.STATE_ABBR.get(state), []) if x0 <= lon <= x1 and y0 <= lat <= y1 and geo.inside(g, lon, lat)), None)
            if not hit:
                d, f = min(((geo.km(lon, lat, c[2], c[3]), f) for f, c in centres.items() if c[1] == state and c[2] is not None), default=(None, None))
                hit = f if d is not None and d <= EDGE_KM else None
            memo[k] = hit
        return memo[k]
    return find

def choose(cands, named, centres, find):
    """The gazetteer entry a record's town is taken to be, or None. With a county named by the record: an entry in that county first, then a place
    before a county subdivision, then the nearest to the county's centre; an entry outside the county and more than FAR_KM from its centre is another
    town of the same name, and is refused. With no county named: a place before a county subdivision, then the larger."""
    c = centres.get(named)
    def rank(e):
        if not c: return (False, e[2] != "place", -e[3])
        return (find(e[0], e[1], c[1]) != named, e[2] != "place", geo.km(e[0], e[1], c[2], c[3]))
    best = min(cands, key=rank)
    if c:
        out, _, d = rank(best)
        if out and d > FAR_KM: return None
    return best

def place(rows, gaz, zcta, centres, find):
    """Give each record that is still counted a county (r['fips'], r['fips_basis']) and, where it names a town, the key of its site (r['spot']).
    A record that cannot be given a county is left out with the reason. Returns counts of how the towns were found."""
    info = {"county_code_unknown": 0}
    for r in rows:
        r["fips"] = r["fips_basis"] = r["spot"] = r["site_id"] = None
        why = locate(r)          # also for a record already set aside, so the list of what was left out says where it was
        if r["left"]: continue
        if why: r["left"] = why; continue
        st, town, named = r["state"], r["town"], r["named"]
        if named and named not in centres: info["county_code_unknown"] += 1; named = None   # a county code the county list does not hold
        zpos = zcta.get(r["zip"]); pos = None
        if zpos and not find(zpos[0], zpos[1], st): zpos = None   # a ZIP code of another state: the record contradicts itself, and the ZIP is not used
        if town:
            cands = next((gaz[(st, k)] for k in town_keys(town) if (st, k) in gaz), None)
            e = choose(cands, named, centres, find) if cands else None
            if e: r["spot"] = ("town", st, e[5], e); pos = (e[0], e[1])
            elif zpos: r["spot"] = ("zip", st, town_key(town)); pos = zpos
            elif named: r["spot"] = ("county", st, town_key(town), named)
        else: pos = zpos
        r["fips"], r["fips_basis"] = (named, "record") if named else (find(pos[0], pos[1], st) if pos else None, "position")
        if not r["fips"]: r["left"], r["fips_basis"], r["spot"] = NO_COUNTY, None, None
    return info

# ---------- sites and county figures (no network) ----------
def _slug(s): return re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")
def _who(r): return r["uei"] or r["subrecipient"]
def _title(s): return " ".join(w if re.fullmatch(r"AFB|SFB|ARB|ANGB|NAS|AFS|JB|II|III", w) else w.capitalize() for w in str(s).replace(",", " ").split())   # a town not in the gazetteer keeps the record's spelling

def build(rows, zcta, centres, find):
    """(site rows, figure rows, info) from the placed records; sets each record's site_id. One site per town: every spelling that comes to the same
    gazetteer entry is one site under the gazetteer's name. A town whose records net under MIN_SITE_USD is not made a site."""
    groups = {}
    for r in rows:
        if not r["left"] and r["spot"]: groups.setdefault(r["spot"][:3] if r["spot"][0] == "town" else r["spot"], []).append(r)
    made, info = [], {"towns": len(groups), "small": 0, "small_usd": 0.0, "by": {"town": 0, "zip": 0, "county": 0}, "usd_by": {"town": 0.0, "zip": 0.0, "county": 0.0}, "not_in_gazetteer": []}
    for key, mine in sorted(groups.items(), key=lambda kv: str(kv[0])):
        usd = sum(r["usd"] for r in mine); how, st = key[0], key[1]
        if usd < MIN_SITE_USD: info["small"] += 1; info["small_usd"] += usd; continue
        spelt = {}; named = {}
        for r in mine:
            spelt[r["town"]] = spelt.get(r["town"], 0.0) + abs(r["usd"])
            if r["fips"]: named[r["fips"]] = named.get(r["fips"], 0.0) + abs(r["usd"])
        most = max(sorted(named), key=lambda f: named[f]); written = _title(max(sorted(spelt), key=lambda t: spelt[t]))
        if how == "town":
            e = mine[0]["spot"][3]; lon, lat, name = e[0], e[1], e[4]
            note = f"position: Census Gazetteer 2025, the {'place' if e[2] == 'place' else 'county subdivision'} of that name"
        elif how == "zip":
            zips = {}
            for r in mine: zips[r["zip"]] = zips.get(r["zip"], 0.0) + abs(r["usd"])
            z = max(sorted(zips), key=lambda k: zips[k]); (lon, lat), name = zcta[z], written
            note = f"position: centre of ZIP code area {z} (Census Gazetteer 2025); no place of that name in the state"
        else:
            lon, lat, name = centres[key[3]][2], centres[key[3]][3], written
            note = "position: the county's centre only; the town is not in the gazetteer and the record gives no usable ZIP code"
        fips = key[3] if how == "county" else (find(lon, lat, st) or most)
        if how != "town": info["not_in_gazetteer"].append((st, name, how, round(usd)))
        info["by"][how] += 1; info["usd_by"][how] += usd
        made.append({"base": f"sub:{st}:{_slug(name)}", "name": name, "state": st, "fips": fips, "lon": lon, "lat": lat, "note": note, "how": how, "usd": usd, "rows": mine})
    # A readable id that stays the same from run to run. A town the gazetteer has owns the plain id; the county is added only where two such towns of a
    # state share a name, and for a town placed by ZIP code that shares its name with one of them. A town known by its county only always carries the county.
    order = {"town": 0, "zip": 1, "county": 2}; made.sort(key=lambda s: (order[s["how"]], s["base"], s["fips"], s["lon"], s["lat"]))
    shared = {}
    for s in made: shared[(s["how"], s["base"])] = shared.get((s["how"], s["base"]), 0) + 1
    sites, figs, used = [], [], set()
    for s in made:
        plain = shared[(s["how"], s["base"])] == 1 and (s["how"] == "town" or (s["how"] == "zip" and ("town", s["base"]) not in shared))
        sid = s["base"] if plain else f"{s['base']}:{s['fips']}"
        n = 1
        while sid in used: n += 1; sid = f"{s['base']}:{s['fips']}-{n}"
        used.add(sid)
        for r in s["rows"]: r["site_id"] = sid
        sites.append((sid, KIND, s["name"], s["state"], s["fips"], s["lon"], s["lat"], f"{SOURCE}; {s['note']}", s["how"]))
        figs += [(sid, "subaward_usd", float(s["usd"]), "US dollars", PERIOD, SOURCE), (sid, "subrecipients", float(len({_who(r) for r in s["rows"]})), "subrecipients", PERIOD, SOURCE),
                 (sid, "subawards", float(len(s["rows"])), "subaward records", PERIOD, SOURCE)]
    info["not_in_gazetteer"].sort(key=lambda u: -u[3])
    return sites, figs, info

def rollup(rows, by_county=None, now=None):
    """(subaward_counties rows, subaward_sectors rows) from the placed records. by_county is the source's own total by place of performance, kept beside each county to compare."""
    now = now or C.utcnow(); by_county = by_county or {}; cty, sec = {}, {}
    for r in rows:
        if r["left"]: continue
        for into, key in ((cty, r["fips"]), (sec, (r["sector"], r["fips"]))):
            if into is sec and not r["sector"]: continue
            a = into.setdefault(key, {"usd": 0.0, "n": 0, "subs": {}, "primes": set(), "performed": 0.0, "subrecipient": 0.0})
            a["usd"] += r["usd"]; a["n"] += 1; a["primes"].add(r["prime_recipient"]); a[r["basis"]] += r["usd"]
            s = a["subs"].setdefault(_who(r), [r["subrecipient"], 0.0]); s[1] += r["usd"]
    top = lambda a: max(a["subs"].values(), key=lambda s: (s[1], s[0]))
    counties = [(f, round(a["usd"], 2), a["n"], len(a["subs"]), len(a["primes"]), top(a)[0], round(top(a)[1], 2), round(a["performed"], 2), round(a["subrecipient"], 2), by_county.get(f), PERIOD, now) for f, a in sorted(cty.items())]
    sectors = [(s, f, round(a["usd"], 2), a["n"], len(a["subs"]), len(a["primes"]), top(a)[0], round(top(a)[1], 2)) for (s, f), a in sorted(sec.items())]
    return counties, sectors

def left_out(rows):
    """{reason: records, dollars and the largest examples} for the records read and not counted."""
    out = {}
    for r in sorted((r for r in rows if r["left"]), key=lambda r: -abs(r["usd"])):
        o = out.setdefault(r["left"], {"records": 0, "usd": 0.0, "examples": []}); o["records"] += 1; o["usd"] += r["usd"]
        if len(o["examples"]) < 5: o["examples"].append({"subrecipient": r["subrecipient"], "prime": r["prime_recipient"], "prime_award_id": r["prime_award_id"], "usd": r["usd"], "town": r.get("town"), "state": r.get("state"), "note": r["note"]})
    for o in out.values(): o["usd"] = round(o["usd"], 2)
    return out

# ---------- writing ----------
def _row(r):
    return (r["key"], r["subaward_id"], r["day"], r["usd"], r["description"], r["subrecipient"], r["uei"], r["prime_award_id"], r["prime_internal_id"], r["prime_recipient"], r["sub_agency"], r["naics"], r["sector"],
            r["basis"], r["town"], r["state"], r["zip"], r["fips"], r["fips_basis"], r["site_id"], r["sub"]["town"], r["sub"]["state"] if r["sub"]["country"] in US else r["sub"]["country"], r["reports"])

def _inserts(table, rows):
    """The rows as operations for db.tx(). Inside the running server (the engine locked) they are written as literal
    text, a few hundred rows a statement: bound one value at a time, these 12,000 rows held the write lock for 17
    seconds, and a poller or an acknowledgement waits that long."""
    if not rows: return []
    if db.LOCKED: return [(f"INSERT INTO {table} VALUES " + ",".join("(" + ",".join(map(db.lit, r)) + ")" for r in rows[i:i + db.BULK_CHUNK]), []) for i in range(0, len(rows), db.BULK_CHUNK)]
    return [(f"INSERT INTO {table} VALUES ({','.join('?' * len(rows[0]))})", rows, True)]

def store(rows, zcta, centres, find, by_county=None, now=None):
    """Replace everything this feed holds, its sites among them, in one transaction. Returns build()'s info and the row counts."""
    site_rows, figs, info = build(rows, zcta, centres, find)
    counties, sectors = rollup(rows, by_county, now)
    kept = [_row(r) for r in rows if not r["left"]]
    gone = [(r["key"], r["left"], r["note"], r["subaward_id"], r["day"], r["usd"], r["subrecipient"], r["prime_recipient"], r["prime_award_id"], r["prime_internal_id"], r.get("town"), r.get("state"), r["reports"]) for r in rows if r["left"]]
    mine = f"(SELECT site_id FROM sites WHERE kind = '{KIND}')"
    # The records go in through a file into a table nobody reads, then across in the one transaction: quick, and a reader never sees half a reload.
    db.w("DELETE FROM subawards_load"); db.bulk("subawards_load", kept)
    ops = [(f"DELETE FROM site_figures WHERE site_id IN {mine}", []), (f"DELETE FROM sites WHERE kind = '{KIND}'", []), ("DELETE FROM subawards", []), ("DELETE FROM subaward_counties", []),
           ("DELETE FROM subaward_sectors", []), ("DELETE FROM subaward_left_out", []), ("INSERT INTO subawards SELECT * FROM subawards_load", []), ("DELETE FROM subawards_load", [])]
    ops += _inserts("subaward_counties", counties) + _inserts("subaward_sectors", sectors) + _inserts("subaward_left_out", gone) + _inserts("sites", site_rows) + _inserts("site_figures", figs)
    db.tx(ops)
    info.update(records=len(kept), counties=len(counties), sector_rows=len(sectors), sites=len(site_rows))
    return info

def _watched():
    """The counties above the floor in either view: the ones a warning counts for (as the views in db.helpers define them)."""
    have = {r["table_name"] for r in q("SELECT table_name FROM information_schema.tables")}
    out = {r["fips"] for r in q("SELECT fips FROM all_spend WHERE amount >= ?", [C.SPEND_FLOOR])}
    if "county_spend" in have: out |= {r["fips"] for r in q("SELECT fips FROM county_spend WHERE amount > 0 GROUP BY fips HAVING sum(amount) >= ?", [C.SPEND_FLOOR])}
    return out

def _seed(log):
    t0 = time.time(); _run.update(requests=0, cached=0)
    day = C.utcnow().strftime("%Y-%m-%d"); cache = C.CACHE / NAME / day
    shapes = C.GEO / "counties.geojson"
    centres = {r["fips"]: (r["name"], r["state"], r["lon"], r["lat"]) for r in q("SELECT fips, name, state, lon, lat FROM counties")} if q("SELECT 1 FROM information_schema.tables WHERE table_name = 'counties'") else {}
    if not centres or not shapes.exists(): raise RuntimeError("No county list or county shapes yet. Run the 'shapes' seed step first.")
    counts = {d: _count(cache, d) for d in (None, "up", "down")}
    log(f"  {NAME}: the source lists {counts[None]:,} Defense subawards in the window performed in the United States or with no place of performance; {counts['up']:,} of {_usd(MIN_USD)} or more and {counts['down']:,} de-obligations of that size")
    by, cut = {}, []
    for d in ("up", "down"):
        by[d], c = _pages(cache, d, log)
        if c: cut.append(d)
    rows, info = collect(by)
    if len(rows) < MIN_ROWS: raise RuntimeError(f"USAspending returned {len(rows)} subawards of {_usd(MIN_USD)} or more; expected thousands. Nothing written.")
    awards = _awards(cache, rows, log); wanted, unread = to_check(rows)
    screen(rows, awards)
    sums = {d: _sum(cache, d) for d in (None, "up", "down")}; by_county = _by_county(cache)
    gaz, zcta = gazetteer()
    find = county_finder(json.loads(shapes.read_text()), centres)
    found = place(rows, gaz, zcta, centres, find)
    b = store(rows, zcta, centres, find, by_county)
    kept = [r for r in rows if not r["left"]]; gone = left_out(rows)
    usd = sum(r["usd"] for r in kept); both = [r for r in kept if r["basis"] == "performed" and r["sub"]["country"] in US and r["sub"]["town"]]
    counties, _ = rollup(rows, by_county); watched = _watched(); have = {c[0] for c in counties}
    placed = {s["site_id"]: s for s in q(f"SELECT site_id, name, state, fips FROM sites WHERE kind = '{KIND}'")}
    top_towns = q(f"SELECT s.name, s.state, f.value FROM sites s JOIN site_figures f USING (site_id) WHERE s.kind = '{KIND}' AND f.measure = 'subaward_usd' ORDER BY f.value DESC, s.site_id LIMIT 5")
    top_counties = sorted(counties, key=lambda c: -c[1])[:5]
    read_rows = sum(info["source_rows"].values()); short = {d: counts[d] - info["source_rows"][d] for d in ("up", "down") if counts[d] != info["source_rows"][d] and d not in cut}
    s = {"records": len(kept), "subaward_usd": round(usd, 2), "subrecipients": len({_who(r) for r in kept}), "primes": len({r["prime_recipient"] for r in kept}), "prime_awards": len({r["prime_internal_id"] for r in kept}),
         "counties": len(counties), "counties_watched": len(watched), "counties_watched_with_records": len(watched & have), "counties_watched_with_sites": len(watched & {p["fips"] for p in placed.values()}),
         "performed_records": sum(1 for r in kept if r["basis"] == "performed"), "performed_usd": round(sum(r["usd"] for r in kept if r["basis"] == "performed"), 2),
         "by_address_records": sum(1 for r in kept if r["basis"] == "subrecipient"), "by_address_usd": round(sum(r["usd"] for r in kept if r["basis"] == "subrecipient"), 2),
         "both_places_given": len(both), "both_places_same_town": sum(1 for r in both if r["pop"]["state"] == r["sub"]["state"] and town_key(r["pop"]["town"]) == town_key(r["sub"]["town"])),
         "county_from_record": sum(1 for r in kept if r["fips_basis"] == "record"), "county_from_position": sum(1 for r in kept if r["fips_basis"] == "position"), "county_code_unknown": found["county_code_unknown"],
         "negative_records": sum(1 for r in kept if r["usd"] < 0), "negative_usd": round(sum(r["usd"] for r in kept if r["usd"] < 0), 2),
         "by_sector": {x["id"]: round(sum(r["usd"] for r in kept if r["sector"] == x["id"]), 2) for x in C.SECTORS}, "no_sector_usd": round(sum(r["usd"] for r in kept if not r["sector"]), 2),
         "sites": b["sites"], "sites_by": b["by"], "sites_usd_by": {k: round(v, 2) for k, v in b["usd_by"].items()}, "town_names": b["towns"], "towns_small": b["small"], "towns_small_usd": round(b["small_usd"], 2),
         "records_no_town": sum(1 for r in kept if not r["spot"]), "records_at_site": sum(1 for r in kept if r["site_id"]),
         "source_records": counts[None], "source_usd": round(sums[None], 2), "source_counts": {"up": counts["up"], "down": counts["down"]}, "source_sums": {"up": round(sums["up"], 2), "down": round(sums["down"], 2)},
         "read_rows": read_rows, "read_usd": round(info["read_usd"], 2), "read_by": info["source_rows"], "not_read_records": counts[None] - read_rows, "not_read_usd": round(sums[None] - info["read_usd"], 2),
         "repeats": info["repeats"], "repeats_usd": round(info["repeats_usd"], 2), "left_out": {k: {"records": v["records"], "usd": v["usd"]} for k, v in gone.items()},
         "awards_checked": len(awards), "awards_wanted": len(wanted), "awards_no_page": len(wanted) - len(awards), "awards_over_cap": unread, "short": short, "cut": cut,
         "source_counties": len(by_county), "source_counties_without_records": len(set(by_county) - have), "source_counties_without_records_usd": round(sum(v for f, v in by_county.items() if f not in have), 2),
         "top_counties": [{"fips": c[0], "county": f"{centres[c[0]][0]}, {centres[c[0]][1]}", "subaward_usd": c[1]} for c in top_counties], "top_towns": [{"town": f"{t['name']}, {t['state']}", "subaward_usd": t["value"]} for t in top_towns],
         "min_usd": MIN_USD, "check_usd": CHECK_USD, "max_pages": MAX_PAGES, "min_site_usd": MIN_SITE_USD, "period": PERIOD, "newest": max((r["day"] for r in kept if r["day"]), default=None),
         "requests": _run["requests"], "from_cache": _run["cached"], "seconds": round(time.time() - t0)}
    db.set_meta(f"{NAME}:summary", json.dumps(s))
    db.set_meta(f"{NAME}:unresolved", json.dumps({"left_out": gone, "towns_not_in_gazetteer": b["not_in_gazetteer"][:40], "towns_not_in_gazetteer_count": len(b["not_in_gazetteer"]), "not_read_records": s["not_read_records"], "not_read_usd": s["not_read_usd"]}))
    for old in (C.CACHE / NAME).iterdir():   # pages of earlier days are not read again
        if old.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", old.name) and old.name != day: shutil.rmtree(old, ignore_errors=True)
    wrong = (OWN_NUMBER, ORDER_NUMBER, OVER_PRIME)
    aside = sum(gone.get(k, {}).get("records", 0) for k in wrong); aside_usd = sum(gone.get(k, {}).get("usd", 0.0) for k in wrong)
    nowhere = sum(v["records"] for k, v in gone.items() if k not in wrong); nowhere_usd = sum(v["usd"] for k, v in gone.items() if k not in wrong)
    return (f"{len(kept):,} subawards of {_usd(MIN_USD)} or more ({_usd(usd)} net; part of prime obligations, NOT additional to them), {s['subrecipients']:,} subrecipients under {s['primes']:,} primes in {len(counties):,} counties "
            f"({s['counties_watched_with_records']} of the {len(watched)} above the floor); top " + ", ".join(f"{c['county']} {_usd(c['subaward_usd'])}" for c in s["top_counties"])
            + f"; {b['sites']:,} towns made sites: {b['by']['town']:,} placed by name, {b['by']['zip']:,} by ZIP code, {b['by']['county']:,} at a county centre only; top " + ", ".join(f"{t['town']} {_usd(t['subaward_usd'])}" for t in s["top_towns"])
            + f"; set aside as wrong amounts {aside:,} ({_usd(aside_usd)}); not placed in a county {nowhere:,} ({_usd(nowhere_usd)}); {info['repeats']:,} repeated records counted once ({_usd(info['repeats_usd'])}); "
            + f"not read, under {_usd(MIN_USD)}: {s['not_read_records']:,} records ({_usd(s['not_read_usd'])} by the source's sum); "
            + (f"SHORT of the source's count: {short}; " if short else "row counts match the source's; ") + (f"CUT at {MAX_PAGES} pages: {cut}; " if cut else "nothing cut; ")
            + f"{_run['requests']} requests, {_run['cached']} replies from today's cache, {s['seconds']} s")

def seed(log=None):
    """The step. A failure leaves what was stored before as it was and is recorded (subawards:failed_at, subawards:error) beside the last success (subawards:ok_at)."""
    stamp = lambda: C.utcnow().strftime("%Y-%m-%d %H:%M UTC")
    try: out = _seed(log or (lambda m: print(m, flush=True)))
    except Exception as e:
        db.set_meta(f"{NAME}:failed_at", stamp()); db.set_meta(f"{NAME}:error", f"{type(e).__name__}: {str(e)[:300]}"); db.set_meta(f"{NAME}:last", "failed"); raise
    db.set_meta(f"{NAME}:ok_at", stamp()); db.set_meta(f"{NAME}:last", "ok")
    return out

# ---------- reading: for the dashboard, which need not know the tables ----------
def counts():
    """Shown beside the feed's status."""
    s = json.loads(db.get_meta(f"{NAME}:summary") or "{}")
    return {"records": s.get("records", 0), "counties": s.get("counties", 0), "towns": s.get("sites", 0)}

def summary():
    """Totals, coverage and what was left out, with when the feed last loaded and last failed."""
    m = {r["key"]: r["value"] for r in q("SELECT key, value FROM meta WHERE key LIKE 'subawards:%'")}
    s = json.loads(m.get(f"{NAME}:summary") or "null"); ok, bad = m.get(f"{NAME}:ok_at"), m.get(f"{NAME}:failed_at")
    state = "never loaded" if not ok and not bad else "failing" if m.get(f"{NAME}:last") == "failed" else "ok"
    return {"loaded": bool(s), "state": state, "last_success": ok, "last_failure": bad, "error": m.get(f"{NAME}:error") if state == "failing" else None,
            "period": PERIOD, "source": SOURCE, "caveat": CAVEAT, "figures": s, "left_out": json.loads(m.get(f"{NAME}:unresolved") or "null"),
            "scope": f"Defense subawards dated in {C.WINDOW_LABEL} of {_usd(MIN_USD)} or more in either direction, performed in the United States or, where the record gives no place of performance, placed at the subrecipient's address. "
                     "Smaller records are not read; figures.not_read_records and figures.not_read_usd are the source's own count and sum of them."}

def county(fips, view="all", n=10):
    """The second tier of one county: its total, its largest subrecipients with the primes they work under, the primes that pass the most on, the largest
    records and its towns. view is 'all' or a sector id (the sector of the prime award). Every dollar figure is subaward dollars and nothing else."""
    sector = view if view and view != "all" else None
    head = q("SELECT * FROM subaward_sectors WHERE sector = ? AND fips = ?", [sector, fips]) if sector else q("SELECT * FROM subaward_counties WHERE fips = ?", [fips])
    where, p = ("fips = ? AND sector = ?", [fips, sector]) if sector else ("fips = ?", [fips])
    who = "coalesce(subrecipient_uei, subrecipient)"
    subs = q(f"""SELECT {who} AS id, arg_max(subrecipient, subaward_usd) AS subrecipient, any_value(subrecipient_uei) AS uei, sum(subaward_usd) AS subaward_usd, count(*) AS records, count(DISTINCT prime_recipient) AS primes
                 FROM subawards WHERE {where} GROUP BY 1 ORDER BY subaward_usd DESC, id LIMIT ?""", p + [n])
    ids = [s["id"] for s in subs]; under, towns_of = {}, {}
    for r in q(f"SELECT {who} AS id, prime_recipient, sum(subaward_usd) AS subaward_usd, count(*) AS records FROM subawards WHERE {where} AND {who} IN (SELECT unnest(?::VARCHAR[])) GROUP BY 1, 2 ORDER BY 3 DESC, 2", p + [ids]):
        under.setdefault(r.pop("id"), []).append(r)
    for r in q(f"SELECT {who} AS id, town, sum(subaward_usd) AS subaward_usd FROM subawards WHERE {where} AND town IS NOT NULL AND {who} IN (SELECT unnest(?::VARCHAR[])) GROUP BY 1, 2 ORDER BY 3 DESC, 2", p + [ids]):
        towns_of.setdefault(r["id"], []).append(r["town"])
    for s in subs: i = s.pop("id"); s["under"] = under.get(i, [])[:3]; s["towns"] = towns_of.get(i, [])[:3]
    primes = q(f"SELECT prime_recipient, sum(subaward_usd) AS subaward_usd, count(*) AS records, count(DISTINCT {who}) AS subrecipients FROM subawards WHERE {where} GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT ?", p + [n])
    big = q(f"""SELECT subaward_id, action_date, subaward_usd, subrecipient, description, prime_recipient, prime_award_id, prime_internal_id, town, state, basis, sector, site_id, reports
                FROM subawards WHERE {where} ORDER BY subaward_usd DESC, subaward_key LIMIT ?""", p + [n])
    for r in big: r["action_date"] = str(r["action_date"]) if r["action_date"] else None
    towns = q(f"""SELECT s.site_id, s.name, s.state, s.lon, s.lat, s.confidence, sum(a.subaward_usd) AS subaward_usd, count(*) AS records, count(DISTINCT coalesce(a.subrecipient_uei, a.subrecipient)) AS subrecipients
                  FROM subawards a JOIN sites s ON s.site_id = a.site_id WHERE {' AND '.join('a.' + c for c in where.split(' AND '))} GROUP BY ALL ORDER BY subaward_usd DESC, s.site_id""", p)
    no_town = q(f"SELECT coalesce(sum(subaward_usd), 0) AS usd, count(*) AS n FROM subawards WHERE {where} AND site_id IS NULL", p)[0]
    h = head[0] if head else {}
    out = {"fips": fips, "view": sector or "all", "held": bool(head), "subaward_usd": h.get("subaward_usd"), "records": h.get("records", 0), "subrecipients": h.get("subrecipients", 0), "primes": h.get("primes", 0),
           "top_subrecipients": subs, "top_primes": primes, "largest": big, "towns": towns[:15], "towns_total": len(towns), "no_town_usd": no_town["usd"], "no_town_records": no_town["n"],
           "period": PERIOD, "source": SOURCE, "caveat": CAVEAT,
           "note": f"Records of {_usd(MIN_USD)} or more in either direction; net figures. A town's figure here counts its records that name this county. 'performed' is the record's place of performance; "
                   "records dated from December 2024 on give none and are placed at the subrecipient's address ('subrecipient')."}
    if not sector:
        out.update(performed_usd=h.get("performed_usd"), by_address_usd=h.get("by_address_usd"), source_performed_usd=h.get("source_performed_usd"),
                   sectors={r["sector"]: r["subaward_usd"] for r in q("SELECT sector, subaward_usd FROM subaward_sectors WHERE fips = ? ORDER BY 2 DESC", [fips])})
    return out
