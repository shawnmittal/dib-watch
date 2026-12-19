<h1 align="center">
  <img src="web/logo.svg" width="96" height="96" alt="DIB-Watch logo: a patch of counties shaded like a map, one outlined in red"><br>
  DIB-Watch
</h1>

<p align="center">Defense industrial base risk, county by county. A prototype built on public data.</p>

A local prototype of the DIB-Watch concept: Defense contract spending by county, joined with workforce
data, disaster history, live weather warnings and unverified news signals. Every figure is real public data keyed by
5-digit county FIPS.

## Screenshots

![The All DIB view: a county map of the United States shaded by risk index, a ranking of counties on the left, and unverified news signals and live weather warnings with dollar figures on the right](docs/screenshots/overview.jpg)

The All DIB view: every Defense prime contract by county, with today's weather warnings and news signals counted over it.

| | |
| --- | --- |
| ![Hurricane Zeta replayed over the Gulf Coast in the Shipbuilding view, with warning cards showing the dollars under each](docs/screenshots/replay.jpg) | ![County panel for Jackson County, Mississippi: active warnings, spend, the three parts of the risk index and the supplier list](docs/screenshots/county.jpg) |
| **Replay.** The real warnings from Hurricane Zeta in 2020, run against today's shipbuilding spend. | **County panel.** How the index is built, who the suppliers are, and what is in effect there. |
| ![A violet news signal card for an explosion at an explosives plant in Hickman County, Tennessee, marked unverified, with the county outlined on the map](docs/screenshots/news-signal.jpg) | ![The question bar answering which counties hold the most Defense contract work and whether any is under a weather warning, with county names as links](docs/screenshots/question-bar.jpg) |
| **News signal.** A burst of headlines located in one county, sorted by the local model and marked unverified. | **Question bar.** A local model answers from the dashboard's own data and shows the lookups it made. |

`tools/screenshots.py` retakes these from a running dashboard.

## Architecture

![DIB-Watch architecture: a seed job and two pollers write public data into one DuckDB file, a FastAPI app serves it to a browser dashboard, and a local language model sorts news headlines and answers questions through read-only tools](docs/architecture.svg)

One Python process serves everything. A seed job, run once, pulls spending, workforce and disaster data and scores
every county. While the app runs, two pollers add live weather warnings and news signals. All of it sits in one DuckDB
file, joined on the 5-digit county FIPS code, and the dashboard reads it through a small JSON API and a live stream.
A local language model has two jobs: it sorts news headlines into disruptions and ordinary news, and it answers
questions in the question bar by calling read-only tools. The SQL it writes runs under the guards described below.
`docs/architecture.py` redraws the diagram.

## Run

Needs Python 3.9 or newer and a free Data Commons API key from https://apikeys.datacommons.org.

    python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
    echo "DC_API_KEY=<your Data Commons key>" > .env && chmod 600 .env
    .venv/bin/python -m dibwatch.seed          # about 5 minutes; pulls every source and builds data/dib.duckdb
    .venv/bin/uvicorn dibwatch.app:app --host 127.0.0.1 --port 8600

The question bar needs an OpenAI-compatible model server with tool calling. Defaults are `http://localhost:8000/v1` and
`qwen3.8-27b`; override with `DIB_LLM_URL`, `DIB_LLM_MODEL` and (optional) `DIB_LLM_KEY` in `.env`. `DIB_LLM_EXTRA` takes
JSON that is merged into every request, for switches your server needs; with Qwen on vLLM,
`DIB_LLM_EXTRA={"chat_template_kwargs": {"enable_thinking": false}}` turns off thinking and keeps answers quick.
Without a model the rest of the dashboard works and the bar shows as offline. The news feed uses the same model to
sort headlines.

On its first start the app reads the last 24 hours of GDELT news files, about 450 MB of downloads over a few minutes,
so the news rules have a baseline. Set `DIB_NEWS_BACKFILL_HOURS` in the environment to read less.

Open http://localhost:8600. The dashboard has no login, so serve it beyond your own machine (`--host 0.0.0.0`, as the
unit file in `deploy/` does) only on a network you trust. To keep it running, install the systemd user unit in `deploy/` and use
`systemctl --user restart dib-watch`. Stop the service before rerunning the seed job, because one process owns the database.

## What it does

- **Views:** the page opens on **All DIB**, every Defense prime contract whatever the industry ($1.3 trillion across
  about 2,350 counties). Five sector views (aerospace, shipbuilding, armored vehicles, munitions, semiconductors) sit
  beside it. See "Views and scopes" below.
- **Map and ranking:** counties shaded by a 0 to 100 risk index for the chosen view. Weights are adjustable on the page.
- **County panel:** spend, share of the sector, how the index is built, suppliers, largest contracts (linked to
  USAspending.gov), workforce trends from Data Commons with source and date, and federal disaster declarations.
- **Live warnings:** polls the Weather Service every 5 minutes, keeps warnings over counties with at least $25M of
  spend, and pushes new ones to open browsers. In a sector view that means $25M across the five sectors; in the
  All DIB view it means $25M of Defense contracts of any kind. Every raw response is saved under `data/captures/`.
- **News signals:** reads the GDELT Project's file of news articles every 15 minutes, keeps headlines that name a
  tracked supplier or pile up in one monitored county, and has the local model sort disruptions from ordinary news.
  What survives is shown as a violet NEWS alert with the headlines linked. These are unverified; see below.
- **Replay:** runs real warnings from a past storm (Iowa Environmental Mesonet archive) through the same matching
  code, applied to today's spending. One replay is a news event instead: the headlines GDELT published on the day
  of a 2025 explosives plant blast in Tennessee. Replayed alerts are labelled REPLAY everywhere.
- **Search:** counties, suppliers and contract descriptions.
- **Question bar:** plain-English questions answered by a local model (Qwen 3.8 27B by default, any model with tool calling works) that calls
  read-only tools over this database (including the open news signals) and the hosted Data Commons MCP server. One tool lets the model write its own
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
| The GDELT Project | News headlines with the places they mention, every 15 minutes | `data.gdeltproject.org/gdeltv2/<time>.gkg.csv.zip` (Global Knowledge Graph 2.1), read from its storage bucket over HTTPS |
| us-atlas (Census boundaries) | County and state shapes | `us-atlas@3.0.1/counties-10m.json` |

## Risk index

Three sub-scores, each 0 to 100, mixed with adjustable weights (default 60 / 20 / 20):

- **Concentration:** the county's share of national spend in the view on a square-root scale. It reaches 100 at 20%
  for a sector and at 5% for All DIB, where no county holds more than 4.8% (`full_at` in `config.py`).
- **Workforce:** percentile of a thin manufacturing workforce and a shrinking labor force. Context only, not validated.
- **Hazard:** percentile of distinct federal disaster declarations since FY2016.

Weather warnings and news signals are separate flags and do not change the index.

## Views and scopes

The All DIB view asks USAspending for the same Defense prime contracts as the sectors but with no industry filter. It
already contains the five sectors, so it is stored in its own tables (`all_spend`, `all_scores`, `all_suppliers`,
`all_awards`) and no query adds it to them. Supplier lists and contracts for it are fetched for the 25 largest
counties during seeding and for any other county the first time it is opened, which takes a few seconds.

Dollars under a warning are counted in one of two scopes. The sector views share the first: the five sectors added
up, 275 counties above the $25M floor. The All DIB view uses the second: every Defense contract, 817 counties above
the floor. A warning is stored once with every county that counts in either scope, and the counties and dollars
shown are worked out for the view being looked at. The question bar has both: `county_risk` and `active_warnings`
for the sectors, `all_dib` and `active_warnings_all` for the whole base.

News signals still watch only the suppliers and counties of the five sectors, in every view.

To refresh one view without touching the others: `.venv/bin/python -m dibwatch.seed spend:all suppliers:all scores`.

## News signals

`dibwatch/news.py` reads each 15-minute GDELT file (about 4.5 MB zipped, 600 to 1,500 articles) and keeps two kinds
of headline. Nothing else from the file is stored.

- **Supplier rule:** the headline names a tracked supplier. Names come from `dibwatch/news_names.json` (everyday names
  such as "Bath Iron Works" mapped to USAspending legal names) and, for every other supplier, the legal name minus its
  suffix; that second kind must also appear in an article that mentions a state where the supplier works. The model
  marks each headline as a disruption or not, with a category and the state the headline names. One alert is kept per
  supplier and category. Its dollars are that supplier's own obligations in the counties the coverage points to; if
  the coverage names no tracked site, the alert says so and shows no dollars.
- **County rule:** at least 15 distinct incident headlines are located in one monitored county within 3 hours, and
  that is at least 4 times the county's usual count. The model then reads the headlines and decides whether they
  describe one incident at an industrial site there. This catches suppliers the system does not know by name. Its
  dollars are the county's monitored spend. Washington DC is left out because national stories get pinned to it.

Limits to keep in mind:

- It is news, not an official warning. Nothing is confirmed, and there is no severity or end time. A signal clears 36
  hours after its last article.
- GDELT lags the event. In the one past event tested, the first usable headlines appeared roughly two to three hours
  after the blast.
- The model can be wrong in both directions. Its reply is read as a few fields (yes or no, a category from a fixed
  list, a state code, and for the county rule a short site name and summary stripped to plain characters), so a
  hostile headline can at most raise a false signal, word its site and summary, or hide a real signal sorted in the
  same batch of 30.
- If the local model is down, headlines wait unsorted (the panel says how many) and no news alert is raised.
- Supplier lists are held only for the top 25 counties per sector plus counties opened since, so the supplier rule
  knows about 490 names today. The list grows as counties are opened.
- Location comes from GDELT's automatic tagging and is sometimes wrong.

Settings are in `dibwatch/config.py` (`NEWS_*`). The feed downloads about 450 MB a day and uses a few seconds of one
core per file. GDELT data is free to use with attribution: the dashboard and every news brief cite the GDELT Project
(https://www.gdeltproject.org/).

## Model-written queries

The model's SQL runs under five guards, set up in `dibwatch/db.py`:

1. At startup the app turns off the database engine's file and network access and freezes its settings (`lockdown()`).
   The seed job does not, because it loads tables from files.
2. Only one statement is accepted, it must be a SELECT, and it may not name the engine's own catalog functions,
   settings or PRAGMA.
3. It runs inside a read-only transaction that is rolled back.
4. It is stopped after 6 seconds.
5. At most 100 rows go back to the model.

`.venv/bin/python tools/guard_test.py` tries about 50 hostile statements (file reads, network reads, writes, setting
changes, engine internals that reveal file paths) against a temporary copy of the seeded database and exits non-zero
if any gets through. Run the seed job first.

## Layout

- `dibwatch/config.py`: sectors, window, weights, spend floor, replay events
- `dibwatch/seed.py`: seed job, one function per step (`shapes spend suppliers dc fema scores replay`)
- `dibwatch/app.py`: API, pollers, alert stream; `dibwatch/alerts.py`: alert matching, shared by live and replay
- `dibwatch/news.py`: news signals from GDELT; `dibwatch/news_names.json`: everyday names for suppliers
- `dibwatch/ask.py`: question bar: the nine tools, the system prompt and the model loop
- `tools/guard_test.py`: guard test for model-written queries; `tools/news_test.py`: offline checks of the news matching rules
- `web/`: dashboard in plain JavaScript, with the logo (`logo.svg`) and a four-county version for the browser tab (`favicon.svg`); `web/map.js` draws the map on a 2D canvas (no WebGL, no map library)
- `tools/clickthrough.py`: headless-browser walk through the demo path, saves screenshots. It needs Playwright, which
  is not in `requirements.txt`: `pip install playwright && playwright install chromium`
- `tools/screenshots.py`: retakes the README screenshots (needs Playwright)
- `docs/`: the screenshots, the architecture diagram and the script that draws it; `demo/`: scripts that build the narrated demo video

## License and data

The code is released under the MIT License (see `LICENSE`). The data is not part of that grant: it is fetched from the
public sources listed above and stays under their terms. The two that ask for something are shown in the dashboard and
repeated here. News data comes from [the GDELT Project](https://www.gdeltproject.org/), which asks for a citation and a
link. This product uses the FEMA OpenFEMA API, but is not endorsed by FEMA. The files in `data/replay/` are small
extracts from the Iowa Environmental Mesonet archive of National Weather Service warnings and from the GDELT archive,
kept so the replays work offline.

This is a prototype built on public data. The dollar figures are contract obligations in a county, not damage
estimates, and a news signal is an unverified headline, not a confirmed event.

## Known gaps

- No threshold-rule editor yet.
- The question bar uses a local model in place of the design's Gemini. A model-written query can be wrong while
  looking right (a bad join or filter), so the query text is shown under each answer for checking.
- Supplier and contract tables cover the top 25 counties per sector plus any county opened since, so supplier totals
  from a query are partial. County spend totals are complete.
- There is no login. Anyone who can reach the port can acknowledge alerts, start a replay and ask questions; the
  question bar is limited to two questions at a time. Requests that change something are refused when they come from
  another web site, and that is the only protection.
- Headlines and contract descriptions are text from outside, and the language model reads them. A crafted headline
  could raise a false news signal, hide a real one sorted in the same batch, or skew an answer in the question bar,
  including the links in it. It cannot change data or reach files, because the model has no tool that does.
- Suppliers are prime contractors by place of performance. Sub-awards are not loaded.
- Suppliers and trend lines are pre-loaded for the top 25 counties per sector; other counties fetch on first click.
- FY2026 is incomplete because Defense contract data is published about 90 days late.
- Territories without a county shape (Guam and others) are not drawn.
