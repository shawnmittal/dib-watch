# DIB-Watch prototype

A local prototype of the DIB-Watch concept: Defense contract spending by county, joined with workforce
data, disaster history and live weather warnings. Every figure is real public data keyed by 5-digit county FIPS.

## Run

    python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
    echo "DC_API_KEY=<your Data Commons key>" > .env && chmod 600 .env
    .venv/bin/python -m dibwatch.seed          # about 3 minutes; pulls every source and builds data/dib.duckdb
    .venv/bin/uvicorn dibwatch.app:app --host 0.0.0.0 --port 8600

The question bar needs an OpenAI-compatible model server with tool calling. Defaults are `http://airig:8000/v1` and
`qwen3.8-27b`; override with `DIB_LLM_URL`, `DIB_LLM_MODEL` and (optional) `DIB_LLM_KEY` in `.env`. Without a model the
rest of the dashboard works and the bar shows as offline.

Open http://localhost:8600. On ainuc it runs as a user service: `systemctl --user restart dib-watch`
(unit file in `deploy/`). Stop the service before rerunning the seed job, because one process owns the database.

## What it does

- **Map and ranking:** counties shaded by a 0 to 100 risk index for one of five sectors. Weights are adjustable on the page.
- **County panel:** spend, share of the sector, how the index is built, suppliers, largest contracts (linked to
  USAspending.gov), workforce trends from Data Commons with source and date, and federal disaster declarations.
- **Live warnings:** polls the Weather Service every 5 minutes, keeps warnings over counties with at least $25M of
  monitored spend, and pushes new ones to open browsers. Every raw response is saved under `data/captures/`.
- **Replay:** runs real warnings from a past storm (Iowa Environmental Mesonet archive) through the same matching
  code, applied to today's spending. Replayed alerts are labelled REPLAY everywhere.
- **Search:** counties, suppliers and contract descriptions.
- **Question bar:** plain-English questions answered by a local model (Qwen 3.8 27B on airig by default) that calls
  read-only tools over this database and the hosted Data Commons MCP server. One tool lets the model write its own
  SQL query for counts, totals and filters; the query is shown under the answer. The answer streams in with the lookups
  it made, its sources, and county names that open the county panel. Follow-up questions keep the last three answers.

## Sources

| Source | Used for | Endpoint |
| --- | --- | --- |
| USAspending.gov | County totals, suppliers, contracts (DoD, FY2024 to FY2026, place of performance) | `spending_by_geography`, `spending_by_category/recipient`, `spending_by_award` |
| Data Commons | Unemployment, labor force, manufacturing workers, population, income | `api.datacommons.org/v2/observation` |
| Data Commons MCP server | Question bar: variable search and values for any place | `api.datacommons.org/mcp` (`search_indicators`, `get_observations`) |
| OpenFEMA | Disaster declarations since FY2016, COVID-19 left out | `DisasterDeclarationsSummaries` |
| National Weather Service | Active warnings | `api.weather.gov/alerts/active` |
| Iowa Environmental Mesonet | Past warnings for replay | `api/1/vtec/county_zone.geojson` |
| us-atlas (Census boundaries) | County and state shapes | `us-atlas@3.0.1/counties-10m.json` |

## Risk index

Three sub-scores, each 0 to 100, mixed with adjustable weights (default 60 / 20 / 20):

- **Concentration:** the county's share of national sector spend on a square-root scale that reaches 100 at 20%.
- **Workforce:** percentile of a thin manufacturing workforce and a shrinking labor force. Context only, not validated.
- **Hazard:** percentile of distinct federal disaster declarations since FY2016.

Weather warnings are a separate flag and do not change the index.

## Model-written queries

The model's SQL runs under five guards, set up in `dibwatch/db.py`:

1. At startup the app turns off the database engine's file and network access and freezes its settings (`lockdown()`).
   The seed job does not, because it loads tables from files.
2. Only one statement is accepted, and it must be a SELECT.
3. It runs inside a read-only transaction that is rolled back.
4. It is stopped after 6 seconds.
5. At most 100 rows go back to the model.

`.venv/bin/python tools/guard_test.py` tries about 45 hostile statements (file reads, network reads, writes, setting
changes) against a temporary copy of the database and exits non-zero if any gets through.

## Layout

- `dibwatch/config.py`: sectors, window, weights, spend floor, replay events
- `dibwatch/seed.py`: seed job, one function per step (`shapes spend suppliers dc fema scores replay`)
- `dibwatch/app.py`: API, poller, alert stream; `dibwatch/alerts.py`: alert matching, shared by live and replay
- `dibwatch/ask.py`: question bar: the eight tools, the system prompt and the model loop
- `tools/guard_test.py`: guard test for model-written queries
- `web/`: dashboard in plain JavaScript; `web/map.js` draws the map on a 2D canvas (no WebGL, no map library)
- `tools/clickthrough.py`: headless-browser walk through the demo path, saves screenshots (needs Playwright)

## Known gaps

- No threshold-rule editor yet.
- The question bar uses a local model in place of the design's Gemini. A model-written query can be wrong while
  looking right (a bad join or filter), so the query text is shown under each answer for checking.
- Supplier and contract tables cover the top 25 counties per sector plus any county opened since, so supplier totals
  from a query are partial. County spend totals are complete.
- The question bar has no login and is limited to two questions at a time.
- Suppliers are prime contractors by place of performance. Sub-awards are not loaded.
- Suppliers and trend lines are pre-loaded for the top 25 counties per sector; other counties fetch on first click.
- FY2026 is incomplete because Defense contract data is published about 90 days late.
- Territories without a county shape (Guam and others) are not drawn.
