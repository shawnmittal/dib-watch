"""Thin clients for the public data services. Standard library only."""
import json, os, time, urllib.error, urllib.parse, urllib.request
from .config import UA, WINDOW

def _call(url, body=None, headers=None, tries=5, timeout=120):
    h = {"User-Agent": UA, "Accept": "application/geo+json, application/json"}
    if body is not None: h["Content-Type"] = "application/json"
    h.update(headers or {})
    data = json.dumps(body).encode() if body is not None else None
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, h), timeout=timeout) as f:
                return json.load(f)
        except urllib.error.HTTPError as e:
            if e.code in (403, 429, 500, 502, 503, 504) and i < tries - 1: time.sleep(4 * (i + 1)); continue
            raise RuntimeError(f"{url.split('?')[0]} -> HTTP {e.code}: {e.read().decode()[:200]}")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if i < tries - 1: time.sleep(2 * (i + 1)); continue
            raise RuntimeError(f"{url.split('?')[0]} -> {e}")

# ---- USAspending
USA = "https://api.usaspending.gov"
def _usa(path, body):
    # USAspending sits behind a filter that refuses bursts; a plain client name and retries get through.
    return _call(USA + path, body, {"User-Agent": "dib-watch-prototype/0.1"})
def _filters(naics, state=None, county=None):
    f = {"agencies": [{"type": "awarding", "tier": "toptier", "name": "Department of Defense"}],
         "award_type_codes": ["A", "B", "C", "D"], "time_period": [{"start_date": WINDOW[0], "end_date": WINDOW[1]}]}
    if naics: f["naics_codes"] = {"require": naics}   # no codes: every industry
    if state: f["place_of_performance_locations"] = [{"country": "USA", "state": state, "county": county}]
    return f
def county_totals(naics):
    r = _usa("/api/v2/search/spending_by_geography/", {"scope": "place_of_performance", "geo_layer": "county", "filters": _filters(naics)})
    return [(x["shape_code"], x["display_name"], x["aggregated_amount"]) for x in r.get("results", []) if x.get("shape_code")]
def recipients(naics, state, county, limit=10):
    r = _usa("/api/v2/search/spending_by_category/recipient/", {"filters": _filters(naics, state, county), "limit": limit, "page": 1})
    return [(x.get("name") or "Unknown", x.get("uei") or x.get("code") or "", x.get("amount") or 0.0) for x in r.get("results", [])]
def awards(naics, state, county, limit=5):
    fields = ["Award ID", "Recipient Name", "Award Amount", "Description", "Start Date", "End Date"]
    r = _usa("/api/v2/search/spending_by_award/", {"filters": _filters(naics, state, county), "fields": fields, "limit": limit, "page": 1, "sort": "Award Amount", "order": "desc"})
    return [(x.get("Award ID"), x.get("Recipient Name"), float(x.get("Award Amount") or 0), (x.get("Description") or "")[:300], x.get("Start Date"), x.get("End Date"), x.get("generated_internal_id")) for x in r.get("results", [])]

# ---- Data Commons
ALL_COUNTIES = "country/USA<-containedInPlace+{typeOf:County}"
def dc_observations(variables, date=None, dcids=None):
    """Rows of (fips, variable, date, value, source, source_url). date None returns every observation."""
    body = {"select": ["entity", "variable", "value", "date"], "variable": {"dcids": variables},
            "entity": {"dcids": dcids} if dcids else {"expression": ALL_COUNTIES}}
    if date: body["date"] = date
    r = _call("https://api.datacommons.org/v2/observation", body, {"X-API-Key": os.environ.get("DC_API_KEY", "")})
    facets, out = r.get("facets", {}), []
    for var, ents in r.get("byVariable", {}).items():
        for ent, v in ents.get("byEntity", {}).items():
            fs = v.get("orderedFacets") or []
            if not fs or not ent.startswith("geoId/"): continue
            meta = facets.get(fs[0]["facetId"], {})
            src = meta.get("importName") or meta.get("provenanceId", "").split("/")[-1] or "Data Commons"
            for ob in fs[0].get("observations", []):
                out.append((ent[6:], var, str(ob["date"]), float(ob["value"]), src, meta.get("provenanceUrl", "")))
    return out

# ---- OpenFEMA
def fema_declarations(since_fy=2016):
    rows, skip = [], 0
    while True:
        q = urllib.parse.urlencode({"$filter": f"fyDeclared ge {since_fy}", "$top": 10000, "$skip": skip,
                                    "$select": "disasterNumber,fipsStateCode,fipsCountyCode,incidentType,declarationType,fyDeclared,declarationTitle,declarationDate"})
        part = _call("https://www.fema.gov/api/open/v2/DisasterDeclarationsSummaries?" + q)["DisasterDeclarationsSummaries"]
        rows += part; skip += len(part)
        if len(part) < 10000: return rows

# ---- Weather
def nws_active():
    return _call("https://api.weather.gov/alerts/active?severity=Severe,Extreme", tries=2, timeout=40)
def iem_events(valid):
    return _call("https://mesonet.agron.iastate.edu/api/1/vtec/county_zone.geojson?valid=" + urllib.parse.quote(valid), timeout=180)
def us_atlas():
    return _call("https://cdn.jsdelivr.net/npm/us-atlas@3.0.1/counties-10m.json")
