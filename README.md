<h1 align="center">
  <img src="web/logo.svg" width="96" height="96" alt="DIB-Watch logo: a patch of counties shaded like a map, one outlined in red"><br>
  DIB-Watch
</h1>

<p align="center">Public data feeds, fused by county into alerts. The example: defense industrial base risk.</p>

DIB-Watch fuses separate public data feeds on one key, the county, and turns them into alerts. This MVP joins Defense
contract spending with workforce data, disaster history, live weather warnings, volcano notices and unverified news
signals, and lists alerts by what changed since you last looked. The defense
industrial base is the example; the same pattern fits other feeds that share a location key. Every figure is real public
data keyed by 5-digit county FIPS. It ships as a container with Kubernetes manifests, behind a sign-in with three roles,
and also runs on a single machine.

## Screenshots

![The All DIB view: a county map of the United States shaded by risk index with warned counties outlined in orange and small squares for second-tier sites, the counties with a signal now listed on the left, and on the right the cards for counties where signals stand together, each with its level, dollar figure and a sentence on whether the signals belong together](docs/screenshots/overview.jpg)

The All DIB view: every Defense prime contract by county, with the counties under a signal now on the left, the
counties where signals stand together on the right, and the second-tier sites they touch marked on the map.

| | |
| --- | --- |
| ![Hurricane Zeta replayed over the Gulf Coast in the Shipbuilding view, with warning cards showing the dollars under each](docs/screenshots/replay.jpg) | ![County panel for Jackson County, Mississippi: active warnings, spend, the three parts of the risk index and the supplier list](docs/screenshots/county.jpg) |
| **Replay.** The real warnings from Hurricane Zeta in 2020, run against today's shipbuilding spend. | **County panel.** How the index is built, who the suppliers are, and what is in effect there. |
| ![A violet news signal card for an explosion at an explosives plant in Hickman County, Tennessee, marked unverified, with the county outlined on the map](docs/screenshots/news-signal.jpg) | ![The question bar answering which counties hold the most Defense contract work and whether any is under a weather warning, with county names as links](docs/screenshots/question-bar.jpg) |
| **News signal.** A burst of headlines located in one county, sorted by a language model and marked unverified. | **Question bar.** A language model answers from the dashboard's own data and shows the lookups it made. |

`tools/screenshots.py` retakes these from a running dashboard.

## Architecture

![DIB-Watch architecture: a seed job and one poller per feed write public data into one DuckDB file, a FastAPI app serves it to a signed-in browser dashboard with accounts held in a separate SQLite file, and a language model sorts news headlines and answers questions through read-only tools](docs/architecture.svg)

One Python process serves everything. A seed job, run once, pulls spending, workforce and disaster data and scores
every county; after that the server keeps each of them current on its own schedule (see "The feed pipeline").
While the app runs, one poller per feed adds live weather warnings, volcano notices and news signals. All of it sits in one DuckDB
file, joined on the 5-digit county FIPS code, and the dashboard reads it through a small JSON API and a live stream.
A language model has two jobs: it sorts news headlines into disruptions and ordinary news, and it answers
questions in the question bar by calling read-only tools. The SQL it writes runs under the guards described below.
Accounts, sessions and the audit log are in a second file, `data/users.sqlite`, which the model's queries cannot reach.
`docs/architecture.py` redraws the diagram.

## Run

Needs Python 3.11 or newer and a free Data Commons API key from https://apikeys.datacommons.org. To run it as a
container instead, see "Container and Kubernetes" below.

    python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
    echo "DC_API_KEY=<your Data Commons key>" > .env && chmod 600 .env
    .venv/bin/python -m dibwatch.seed          # about 5 minutes; pulls every source and builds data/dib.duckdb
    .venv/bin/python -m dibwatch.auth add <username> --role admin     # prints a one-time password
    .venv/bin/uvicorn dibwatch.app:app --host 127.0.0.1 --port 8600

Open http://localhost:8600, sign in with the one-time password and choose your own. Add the other accounts from the
Accounts page.

The question bar needs an OpenAI-compatible model server with tool calling. Defaults are `http://localhost:8000/v1` and
`qwen3.8-27b`; override with `DIB_LLM_URL`, `DIB_LLM_MODEL` and (optional) `DIB_LLM_KEY` in `.env`. `DIB_LLM_EXTRA` takes
JSON that is merged into every request, for switches your server needs; with Qwen on vLLM,
`DIB_LLM_EXTRA={"chat_template_kwargs": {"enable_thinking": false}}` turns off thinking and keeps answers quick.
Without a model the rest of the dashboard works and the bar shows as offline. The news feed uses the same model to
sort headlines.

On its first start the app reads the last 24 hours of GDELT news files, about 450 MB of downloads over a few minutes,
so the news rules have a baseline. Set `DIB_NEWS_BACKFILL_HOURS` in the environment to read less.

Sign-in sends a password, so serve the dashboard beyond your own machine only over HTTPS: put a TLS proxy in front and
set `DIB_COOKIE_SECURE=1`. The proxy must replace any `X-Forwarded-For` a client sends with the client's real address:
the sign-in limits and the audit log go by it. To keep it running without Kubernetes, install the systemd user unit in `deploy/` and use
`systemctl --user restart dib-watch`. The server refreshes every feed by itself; to run the seed job by hand, stop the service first, because one process owns the
database.

## What it does

- **Views:** the page opens on **All DIB**, every Defense prime contract whatever the industry ($1.3 trillion across
  about 2,350 counties). Five sector views (aerospace, shipbuilding, armored vehicles, munitions, semiconductors) sit
  beside it. See "Views and scopes" below.
- **Map and ranking:** counties shaded by a 0 to 100 risk index for the chosen view. Weights are adjustable on the page.
- **County panel:** spend, share of the sector, how the index is built, suppliers, largest contracts (linked to
  USAspending.gov), the second tier, workforce trends from Data Commons with source and date, and federal disaster
  declarations.
- **Second tier and sites:** what prime contractors report paying to subcontractors (USAspending subawards of $1M or
  more), by county and by town, each town placed on the map with the Census gazetteer. An alert lists the towns
  inside the warning's own area first, then those near it, so a flood polygon over one river reach names the sites
  on that reach and not the whole county. Subaward dollars are part of prime obligations and are never added to
  them. This feed is loaded by name (`python -m dibwatch.seed subawards`, about 17 minutes), not by the plain seed.
- **Live warnings:** polls the Weather Service every 5 minutes, keeps warnings over counties with at least $25M of
  spend, and pushes new ones to open browsers. In a sector view that means $25M across the five sectors; in the
  All DIB view it means $25M of Defense contracts of any kind. A warning is one alert per event, however many
  messages the Weather Service sends about it, at a level: red where the source says Extreme, orange where it says
  Severe. Where the source drew its own area (a tornado or flood polygon), the area is kept and drawn over the
  counties. Every raw response is saved under `data/captures/`.
- **Volcano notices:** USGS alert levels for US volcanoes and the Washington centre's volcanic ash advisories, read
  every 15 minutes and tied to counties. Orange and red raise an alert; yellow is shown on the county's panel.
- **Earthquakes:** USGS earthquakes of magnitude 4.5 or more in or near the United States, read every 5 minutes, with
  the PAGER impact level. An earthquake is tied to the county its epicentre is in and, once USGS publishes a
  ShakeMap, to every county the area of strong shaking (intensity VI or more) meets; until then to counties within
  a distance that grows with magnitude. Yellow and higher raise an alert, and sites are listed by whether they lie
  inside the area of strong shaking.
- **Tsunami messages:** warnings, advisories and watches of the two US tsunami warning centers, read every 2
  minutes and tied to counties through the Weather Service forecast zones each message names. A warning is red, an
  advisory orange, a watch yellow; each raises an alert. The whole county is tied though only its shore is warned.
- **Tropical cyclone forecasts:** the National Hurricane Center's forecast cone, track and wind radii for each
  advisory, read every 30 minutes and kept, so a track that shifts can be compared. A county is tied when its
  centre is inside the cone, within 100 km of the forecast track, or inside a forecast wind radius, and it alerts
  when closest approach is within 72 hours: "inside the forecast cone; closest approach forecast 27 Sep 03:00Z,
  110 kt". The level follows the forecast wind then (red from 64 kt, orange from 50, yellow from 34). The cone and
  track are drawn on the map and second-tier sites are listed by whether they lie inside the cone.
- **Alerts by change:** the alert column lists what is new or changed, not every condition that holds. Each alert
  keeps when it began, when this system first saw it and when it last changed (opened, back after ending, level
  raised or lowered), and every change is kept as history. "New or changed" holds what changed in the last day or
  since you last pressed "Mark all as seen"; the rest is folded away as ongoing conditions. A new install does not
  present warnings that were already days old as news. See "Alerts by change" below.
- **What stands together:** where two or more kinds of alert are open over the same county (a weather warning beside
  a news signal, an earthquake beside a tsunami message, a cyclone forecast beside a warning, or weather warnings
  for two different hazards), the alert column opens with one card for it: what stands
  there, the dollars and second-tier sites held there, and whether the signals belong together. The sentences are
  built by rule from what the feeds stored; no model writes them. See "Situations" below.
- **The feed pipeline:** every source is a feed with one record for every run of it: when it started and ended, how
  it ended, what it read, what was new or changed, how many requests and bytes it cost, and the error if it failed.
  The live feeds are polled; the slower ones (spending, suppliers, workforce figures, disaster declarations, the
  second tier) are refreshed by the server on their own intervals, one at a time, and the risk scores are worked out
  again when a table they read changes. A feed page lists them all with their runs, and an admin can run one now,
  pause it and resume it. See "The feed pipeline" below.
- **Feed status:** the page says when each outside source last answered and last failed, and why, and keeps saying
  it after a restart. A failed poll ends no alert.
- **News signals:** reads the GDELT Project's file of news articles every 15 minutes, keeps headlines that name a
  tracked supplier or pile up in one monitored county, and has a language model sort disruptions from ordinary news.
  What survives is shown as a violet NEWS alert with the headlines linked. These are unverified; see below.
- **Replay:** runs real warnings from a past storm (Iowa Environmental Mesonet archive) through the same matching
  code, applied to today's spending. One replay is a news event instead: the headlines GDELT published on the day
  of a 2025 explosives plant blast in Tennessee. Replayed alerts are labelled REPLAY everywhere.
- **Search:** counties, suppliers and contract descriptions.
- **Question bar:** plain-English questions answered by a language model (any OpenAI-compatible endpoint with tool calling; built and tested with Qwen 3.8 27B) that calls
  read-only tools over this database (including the open news signals) and the hosted Data Commons MCP server. One tool lets the model write its own
  SQL query for counts, totals and filters; the query is shown under the answer. The answer streams in with the lookups
  it made, its sources, and county names that open the county panel. Follow-up questions keep the last three answers.
  One question runs at most 8 lookups a turn and puts at most 100,000 characters of results in front of the model, which fits a
  64,000-token window; past either limit the model is told to answer with what it has. An answer never ends blank:
  the last turn is sent without tools, a turn with no text gets one second try from the results gathered, and
  failing that the page says plainly that the model gave no text and lists the lookups. A figure the model offers
  with no lookup behind it is sent back once and then not shown, and a county link is checked against its name.
- **Tablets:** the two side columns fold away (the "Map only" button, or the M, [ and ] keys). Under 1200 pixels wide
  the map takes the whole width and the columns open over it as drawers; the map takes pinch zoom and taps, and
  anything pressed with a finger is about 40 pixels each way. An alert's brief opens in a panel with a Copy button.
- **Accounts:** every page needs a sign-in. Each account keeps its own risk index weights, its last view and the time
  it last looked at the alert list, an acknowledged alert shows who acknowledged it, and an audit log records what
  each account did. See "Accounts and roles" below.

## Accounts and roles

There is no self sign-up. An admin creates each account and hands over a one-time password, which the first sign-in
has to replace.

| Role | Can do |
| --- | --- |
| viewer | Read everything on the dashboard, open briefs, ask questions |
| analyst | The above, plus acknowledge alerts and start or clear a replay |
| admin | The above, plus the Accounts page: add, disable, delete, change roles, reset passwords, read the audit log |

What is per account and what is shared:

- **Per account:** the risk index weights, the view last opened, and the question bar's conversation (kept in the
  browser tab). One question at a time and 60 an hour per account (`DIB_ASK_PER_HOUR`), on top of the limit of two
  questions at once for the whole server.
- **Shared:** alerts and their acknowledgements, which carry the name of whoever acknowledged, and replays. A replay
  is one shared exercise: everyone signed in sees it, with the name of who started it, until an analyst clears it.

How sign-in works:

- Passwords are 12 characters or more and are stored as scrypt hashes (64 MiB per hash). Changing a password signs
  out that account's other sessions; a reset or a disable signs it out everywhere at once.
- A session is a random token in a cookie that scripts cannot read (`HttpOnly`, `SameSite=Strict`, and `Secure` with
  the `__Host-` prefix over HTTPS). Only its hash is stored. It ends after 12 hours without anyone using it
  (`DIB_SESSION_IDLE_HOURS`; an open dashboard refreshing itself does not count as use) or a week after sign-in
  (`DIB_SESSION_MAX_HOURS`).
- Failed sign-ins are counted over 15 minutes: 5 for one username from one address, 20 for a username from anywhere,
  50 for an address. Past that the answer is "wait". A guess counts from the moment it arrives, so sending many at
  once gains nothing.
- Every request that changes something must carry the session's CSRF token, and a browser request must come from
  the dashboard's own origin (a request with no `Origin` header, as a command-line client sends, is judged by the
  token alone).
- An admin cannot disable, demote, delete or reset their own account; the Password page changes your own password.
- The audit log records sign-ins and failures, password changes, account changes, acknowledgements, replays and the
  text of each question, with the account, time and address. It keeps about the newest 50,000 entries.

Accounts can also be managed from a shell with the same data folder, while the app runs:

    python -m dibwatch.auth add <username> --role analyst
    python -m dibwatch.auth reset <username>
    python -m dibwatch.auth disable <username>
    python -m dibwatch.auth list

`tools/auth_test.py` checks most of the above against a running test instance: about 125 requests as nobody, a
viewer, an analyst and an admin, including guesses sent at once and, on a server started with a short idle limit, the
idle limit itself. It does not test the week-long limit, the cookie flags over HTTPS, the size of the audit log or
the command line.

## Container and Kubernetes

The image is built on Red Hat's Universal Base Image 10 (Python 3.12). It runs as user 10001 with a read-only root
file system; everything it writes goes to one volume at `/data`.

Each release is published as `ghcr.io/shawnmittal/dib-watch:<version>` (the manifests use `0.3.1`). To build your own:

    docker build -t registry.example.com/dib-watch:0.3.1 .       # podman works the same
    docker push registry.example.com/dib-watch:0.3.1

To try it on one machine without Kubernetes:

    docker run --rm -p 127.0.0.1:8600:8600 -v dibwatch:/data --read-only --tmpfs /tmp --cap-drop ALL \
      -e DC_API_KEY=<key> -e DIB_ADMIN_USER=admin -e DIB_ADMIN_PASSWORD='<12 characters or more, one-time>' \
      --entrypoint sh registry.example.com/dib-watch:0.3.1 \
      -c 'python -m dibwatch.seed --if-empty && exec python -m uvicorn dibwatch.app:app --host 0.0.0.0 --port 8600'

For a cluster, the manifests are in `deploy/k8s/`:

1. Set the image you pushed in `deploy/k8s/kustomization.yaml`.
2. In `configmap.yaml`, point `DIB_LLM_URL` at your model server; in `networkpolicy.yaml`, change the last rule to
   that server's address; in `ingress.yaml`, set your host name and TLS secret.
3. Create the namespace and the secret, then apply:

       kubectl apply -f deploy/k8s/namespace.yaml
       cp deploy/k8s/secret.env.example secret.env        # fill in; the file is git-ignored
       kubectl -n dib-watch create secret generic dib-watch --from-env-file=secret.env
       kubectl apply -k deploy/k8s
       kubectl -n dib-watch logs -f dib-watch-0 -c seed   # the first start seeds the volume, about 5 minutes

4. Open the host name, sign in as the admin named in the secret, and replace its one-time password.

What the manifests set up:

- **One pod, on purpose.** A StatefulSet with one replica and a 5 Gi volume. The process owns the DuckDB file and keeps
  the alert stream and sign-in throttle in memory, so it does not scale out; a restart takes a few seconds.
- **Seeding** is an init container that fills a new volume and does nothing on a seeded one. After that the server
  refreshes each feed on its own schedule, so the data is not reseeded by hand. `deploy/k8s/reseed-job.yaml` is
  for a full rebuild and for the first load of the second tier, which the first seed leaves out: scale the app to
  zero, run the job with its command changed to `["python", "-m", "dibwatch.seed", "subawards"]` (about 17 minutes,
  500 requests to USAspending), scale back. Once loaded, the server refreshes it monthly.
- **Locked-down pod:** non-root, read-only root file system, no capabilities, no service account token, the default
  seccomp profile, memory and CPU limits, and a namespace that enforces the "restricted" pod security standard.
- **NetworkPolicy:** only the ingress controller's own pods reach the pod (ingress-nginx or Traefik, by their standard
  labels; change them if yours differ). The app believes the client address a proxy passes on only for the proxies
  named in `FORWARDED_ALLOW_IPS` (`configmap.yaml`); as shipped it believes none, so set it to your controller's
  address range. The pod reaches DNS, the public data sources over HTTPS, and the model server, and nothing else
  inside your network.
- **Probes:** `/healthz` and `/readyz` need no sign-in and say only that the process is up and the database opens.
- **Backups:** the volume holds `dib.duckdb` (can be rebuilt by seeding) and `users.sqlite` (accounts and the audit
  log, which cannot). Back up the volume, or at least that file.

Settings the container reads, beyond the model settings above:

| Variable | Meaning | Default |
| --- | --- | --- |
| `DC_API_KEY` | Data Commons key (secret) | none, required |
| `DIB_ADMIN_USER`, `DIB_ADMIN_PASSWORD` | First admin, created only when there are no accounts; the password is one-time (secret) | none |
| `DIB_DATA` | Folder for everything the app writes | `/data` in the image, `data/` otherwise |
| `DIB_COOKIE_SECURE` | `1` sends the session cookie only over HTTPS | follows the request |
| `DIB_SESSION_IDLE_HOURS`, `DIB_SESSION_MAX_HOURS` | Session limits | 12, 168 |
| `DIB_ASK_PER_HOUR` | Questions per account per hour | 60 |
| `DIB_ONGOING_DAYS`, `DIB_LATE_DAYS` | Days after its last change that an alert becomes an ongoing condition; days after its start that a newly seen alert counts as already running | 1, 1 |
| `DIB_ENV_FILE` | A settings file to read in place of `.env` in the code folder. It is read before any setting is worked out, however the code is started; a variable already in the environment wins | `.env` |
| `DIB_SCHEDULE` | The feeds the server refreshes on a schedule: a list of names (`spend,suppliers,dc,fema,scores,subawards`), or `none`. A test server started with `DIB_POLLERS=none` refreshes none unless this names them | all |
| `DIB_POLLERS` | `none` turns every live feed off (a test server); a list of names (`nws,news,volcanoes,earthquakes,tsunami,cyclones`) keeps only those | all on |
| `FORWARDED_ALLOW_IPS` | Proxies whose forwarded address and scheme are believed: addresses or ranges, never `*`. uvicorn reads it before the app loads, so it must be in the process's own environment, not only in `.env` | `127.0.0.1` |
| `DIB_HSTS` | `1` makes the app send `Strict-Transport-Security`. Usually the TLS proxy sends it; the rule covers every port on the host name, so turn it on only when everything on that name is HTTPS | off |

## Security scans

The repository, the image and the manifests are scanned with [Trivy](https://trivy.dev). The workflow in
`.github/workflows/image.yml` runs the same scans on every push. It fails on any finding in the source or the
manifests, and on any high or critical finding in the image that has a fix; the image's full list is printed either
way. To run them yourself:

    trivy fs --scanners vuln,secret --file-patterns 'pip:requirements\.lock' .
    trivy config --ignorefile .trivyignore .
    trivy image --scanners vuln,secret,misconfig registry.example.com/dib-watch:0.3.1

At the last run (Trivy 0.77.0, 2026-12-20) all three were clean: no known vulnerability in the base image or in the 15
pinned Python packages, no secret, and no misconfiguration in the Dockerfile or the manifests. One check is switched
off in `.trivyignore`, with the reason written beside it. A clean scan covers known advisories in packages and common
configuration mistakes; it does not review the application's own code. Rebuild on a newer base image digest from
time to time, because a clean image picks up advisories as they are published.

## Sources

| Source | Used for | Endpoint |
| --- | --- | --- |
| USAspending.gov | County totals, suppliers, contracts (DoD, FY2024 to FY2026, place of performance) | `spending_by_geography`, `spending_by_category/recipient`, `spending_by_award` |
| Data Commons | Unemployment, labor force, manufacturing workers, population, income | `api.datacommons.org/v2/observation` |
| Data Commons MCP server | Question bar: variable search and values for any place | `api.datacommons.org/mcp` (`search_indicators`, `get_observations`) |
| OpenFEMA | Disaster declarations since FY2016, COVID-19 left out | `DisasterDeclarationsSummaries` |
| National Weather Service | Active warnings, one alert per event | `api.weather.gov/alerts/active` |
| USAspending.gov subawards | The second tier by county and town (reported by primes; $1M or more) | `search/spending_by_award` with `subawards`, `spending_by_geography`, `awards/<id>` |
| Census Bureau Gazetteer | Positions of towns and ZIP code areas | `www2.census.gov/geo/docs/maps-data/data/gazetteer/` |
| USGS Volcano Hazards Program | Alert levels of US volcanoes | `volcanoes.usgs.gov/vsc/api/volcanoApi/elevated` |
| Washington Volcanic Ash Advisory Center (NOAA) | Ash advisories with their ash polygons | `tgftp.nws.noaa.gov/data/raw/fv/` |
| USGS Earthquake Hazards Program | Earthquakes, PAGER impact level, ShakeMap contours | `earthquake.usgs.gov/earthquakes/feed/v1.0/` |
| US tsunami warning centers (NOAA) | Tsunami messages as CAP documents | `www.tsunami.gov/events/xml/PAAQAtom.xml`, `PHEBAtom.xml` |
| National Weather Service | Forecast zones to counties, for tsunami messages | `www.weather.gov/gis/ZoneCounty` |
| National Hurricane Center (NOAA) | Tropical cyclone forecast cone, track and wind radii per advisory | `www.nhc.noaa.gov/CurrentStorms.json` and the files it links |
| Iowa Environmental Mesonet | Past warnings for replay | `api/1/vtec/county_zone.geojson` |
| The GDELT Project | News headlines with the places they mention, every 15 minutes | `data.gdeltproject.org/gdeltv2/<time>.gkg.csv.zip` (Global Knowledge Graph 2.1), read from its storage bucket over HTTPS |
| us-atlas (Census boundaries) | County and state shapes | `us-atlas@3.0.1/counties-10m.json` |

## What a level means

Every alert that comes from an official source has one level on one scale, whatever its kind, and the same level is
on the list, in the history, in a brief and in the question bar.

| Level | Weather Service | Volcano (USGS, ash) | Earthquake (PAGER) | Tsunami | Raises an alert |
| --- | --- | --- | --- | --- | --- |
| red | Extreme | WARNING or RED; ash to FL450 | red | Warning | yes; never folded into the quiet list while open and unacknowledged |
| orange | Severe | WATCH or ORANGE; ash to FL300 | orange | Advisory | yes |
| yellow | not read | ADVISORY or YELLOW; any ash | yellow, or magnitude 6.5 with no PAGER level yet | Watch | earthquakes and tsunami messages only; a yellow volcano notice is shown on the county panel |
| green, none | not read | NORMAL or GREEN | green | Information, cancellation | no |

A tropical cyclone forecast takes its level from the forecast wind at a county's closest approach: red from 64 kt,
orange from 50, yellow from 34, each raising an alert. A news signal has no level: it is not an official notice, and it is marked unverified everywhere it appears. The
mapping for each feed, with its reasons, is in `docs/feeds.md`.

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
- If the model is down, headlines wait unsorted (the panel says how many) and no news alert is raised.
- Supplier lists are held only for the top 25 counties per sector plus counties opened since, so the supplier rule
  knows about 490 names today. The list grows as counties are opened.
- Location comes from GDELT's automatic tagging and is sometimes wrong.

Settings are in `dibwatch/config.py` (`NEWS_*`). The feed downloads about 450 MB a day and uses a few seconds of one
core per file. GDELT data is free to use with attribution: the dashboard and every news brief cite the GDELT Project
(https://www.gdeltproject.org/).

## Model-written queries

The model's SQL runs under these guards, set up in `dibwatch/db.py`:

1. At startup the app turns off the database engine's file and network access and freezes its settings (`lockdown()`).
   The seed job does not, because it loads tables from files.
2. Only one statement is accepted, it must be a SELECT, and it may not name the engine's own catalog functions,
   settings, PRAGMA or the Postgres-style catalog (`pg_settings` and the rest), nor the functions that run SQL held in
   a string (`query()`, `query_table()`), which would let it spell those names in pieces. A name is refused however
   the call is written: SQL allows a comment or quotes between a function's name and its bracket, so the statement's
   calls are also read with the engine's own tokenizer, and block comments (`/* */`) are refused outright.
3. It may call only the functions on a list (`db.ALLOWED`: about 150 ordinary aggregate, window, number, text, date
   and JSON-reading functions) and the app's own three (`usd`, `pct`, `county_label`). A list of forbidden names
   lost three times to a function nobody had listed, among them one that runs SQL held in a string and one that
   could stop the server, so the list now says what is allowed. The model is told which name was refused and writes
   the query another way. One false refusal is known: a column list after a name, as in `WITH x(a, b) AS (...)`.
   Checks 2 and 3 read the query's text, so they are the weakest of the guards; what they protect is the path of
   the database file and the server staying up, not the data.
4. It may not use functions that build huge values (`repeat`, `lpad`, `string_agg`, `list`, `range` and their kin) or
   recursive queries. The engine's memory limit does not cover what one expression builds, and one such query could
   take gigabytes in a second and get the process killed.
5. It runs inside a read-only transaction that is rolled back.
6. The engine is asked for at most 101 rows, and 100 go back to the model.
7. It is stopped after 6 seconds, or sooner if the process's memory grows by more than 500 MB while it runs.

The model also cannot plant a web link in an answer: the page turns an address into a link only if one of that
answer's lookups returned it in a field the app itself names as a link (`url`, `source_url` and the like), and from a
model-written query only if the database holds that address as a link. An address that merely appears in a headline
or a contract description, or that a query made up, stays plain text, so a crafted headline cannot make the dashboard
show a link that carries data away.

`.venv/bin/python tools/guard_test.py` tries about 115 hostile statements (file reads, network reads, writes, setting
changes, engine internals that reveal file paths, attempts on the accounts file) against a temporary copy of the
seeded database and exits non-zero if any gets through. Run the seed job first.

## The feed pipeline

`dibwatch/runs.py` holds the list of feeds and the record of their runs; the feed page is at `/feeds`.

| Feed | How it runs | Why |
| --- | --- | --- |
| Weather warnings, news, volcano notices, earthquakes, tsunami messages, cyclone forecasts | polled, every 2 to 30 minutes | live sources |
| Contract spending by county | scheduled, weekly | Defense contract data is published about 90 days late and revised for months |
| Suppliers and contracts | scheduled, after the spending changes, and monthly | about 300 requests at one a second |
| Workforce and income | scheduled, monthly | the figures are monthly and yearly |
| Disaster declarations | scheduled, weekly | declarations are added as they are made |
| Second tier (subawards) | scheduled, monthly, once it has been loaded by name | primes report monthly; a full pull is some 500 requests, about 17 minutes |
| Risk scores | derived: after the spending, the workforce figures or the declarations change | it asks no source |
| County shapes | only when asked for | boundaries change every few years |

- **One run, one row** (`feed_runs`): a poller pass, a scheduled refresh, a run an admin asked for, and each step
  of the seed command. An outcome is ok, unchanged (it ran and the source had nothing new), skipped, failed, or
  interrupted (the server stopped while it ran; the feed is run again after the next start). Every run of the last 8
  days is kept and, before that, the newest 500 of each feed. No user name goes in this table, which the question
  bar's model can read; who asked for a run is in the audit log.
- **One writer.** DuckDB lets one process write, so the refreshes run inside the server, on one thread kept for
  them, one step at a time. A table is swapped in one transaction from a loading table, so a reader sees the old
  rows or the new and never a half-loaded table, and a large load lets the write lock go between chunks. While a
  refresh runs, the memory watch on a model-written query reads the engine's own memory, so background work cannot
  stop an analyst's query.
- **Order.** A feed waits while a feed it reads is itself due, so the scores are never worked out from half-refreshed
  tables. A failed refresh is tried again after six hours.
- **Freshness** is two things, shown apart: when the feed last ran, and how old the source's newest record is, where
  the records carry a time.
- **Controls** (admin): run now, pause, resume. A run asked for by hand is refused within the feed's least gap since
  its last run (two minutes for a poller, six hours for the USAspending steps, a day for the second tier), so the
  page cannot be used to hammer a source.
- **Trouble** is put on the dashboard without opening the page: a feed whose last three runs failed, or a scheduled
  feed past twice its interval.
- **The seed command** is now for a new database, a full rebuild, or the first load of the second tier. With the
  server running it says so and stops.

Checked live on 2026-12-20, each refresh run inside a locked engine on a copy of the database: spending (6
requests, 14 seconds, 186 county figures changed since the seed two days before), declarations and workforce figures
(unchanged), suppliers (300 requests in 131 seconds), scores, and the second tier from the day's kept pages. The
scheduler itself has not yet run a refresh on a server left up for days. `tools/test_runs.py` checks the record, the
schedule, the swap and the routes offline.

## Alerts by change

A list of every condition that holds does not say what needs a look. So each alert has a life, the same for every
account, and the page adds what is new for the account looking.

- **began** is the condition's own start by the source's account; **first seen** is when this system first stored it;
  **changed** is when it last opened, came back after ending, or had its level raised or lowered. Every change is one
  row of history (`alert_history`), and an ended alert stays in the table, so "what ended today" has an answer.
- An alert first seen more than a day after it began was already running: its opening is dated at its start. A new
  install, or a restart after a long stop, then lists old conditions as ongoing, not as news.
- **New or changed** holds an alert while its last change is under a day old, or newer than the time the account last
  pressed "Mark all as seen". After that it is an **ongoing condition**, folded away until it changes again. An
  acknowledged alert is ongoing too, until its level is raised, which lifts the acknowledgement.
- Who acknowledged an alert, and when each account last looked, are kept in the accounts file, not in the database a
  model-written query can read.

The two periods are settings: `DIB_ONGOING_DAYS` and `DIB_LATE_DAYS`, both 1 by default. `tools/test_changes.py`
walks the whole life with a moved clock.

## Situations

An alert is one rule's reading of one feed. A situation is every open alert over the same county, side by side
(`dibwatch/situations.py`, `GET /api/situations`).

- **Which counties get a card:** two or more kinds of alert are open over the county in the view being looked at.
  Weather warnings are sorted further by hazard, read from the warning's name (tropical, tornado and thunderstorm,
  winter, flood, fire, heat, wind; any other name is a hazard of its own). Two warnings for different hazards count
  as two, so a flood warning beside a red flag warning makes a card; a winter storm warning beside a blizzard
  warning makes none. Counties under exactly the same set of alerts share one card.
- **What it says:** a first sentence naming each alert with its level and start; a second with the county's dollars
  and the second-tier sites inside the drawn areas (a site inside every drawn area is named first); a third with
  the reading.
- **The reading** is one of five words, each by a stated rule. `linked`: an earthquake and a tsunami message are one
  event seen by two sources, and a cyclone forecast beside a weather warning is most likely one storm. `may_follow`: a news signal sorted as a closure, an outage, a fire or an accident,
  whose coverage began after the hazard did, may be its consequence; the card says nothing confirms it. `separate`:
  any other news signal, or one whose coverage began first. `independent`: two official hazards of different kinds.
  `one_source`: weather warnings for different hazards and nothing else; they may be one weather system or two, and
  the card says so.
  A card that holds a replay gives no reading.
- The card's Brief gives the same as plain text, and the question bar has a lookup for it.
- The dashboard shows the first three cards (highest level first, then the number of kinds, then dollars) and folds
  the rest under "More counties with signals together".

The rule first asked for two feeds, and on most days no county had a card. Counting weather hazards apart shows
cards on an ordinary day at the cost of some that are one storm seen twice (a winter storm warning beside a high
wind warning); the `one_source` reading says that plainly.
`tools/test_situations.py` checks the rule, the grouping and the sentences word for word on made-up alerts; no real
pair of alerts of different kinds was open while this was built, so it has been seen live only with one made-up
news signal placed beside a real weather warning.

## Layout

- `dibwatch/config.py`: sectors, window, weights, spend floor, replay events, the alert periods
- `dibwatch/seed.py`: seed job, one function per step (`shapes spend suppliers dc fema scores replay`), then the feed
  modules that have a seed step of their own (`--list` shows them)
- `dibwatch/app.py`: API, one poller per feed, feed status, alert stream; `dibwatch/alerts.py`: alert matching and the
  life of an alert, shared by live and replay
- `dibwatch/feeds/`: one module per feed, found by file name (`nws`, `volcanoes`, `earthquakes`, `tsunami`, `cyclones`, and the second tier); the rules for
  writing one are in `docs/feeds.md`. `dibwatch/http.py`: the one paced, retrying client they share
- `dibwatch/runs.py`: the feed pipeline: what each feed is, one row for every run, the schedule; `web/feeds.html`, `web/feeds.js`: the feed page
- `dibwatch/situations.py`: one fused picture per county where alerts of different kinds stand at once
- `dibwatch/sites.py`: points below the county, tied to an event's own area
- `dibwatch/auth.py`: accounts, password hashing, sessions, roles, audit log, and the account command line;
  `dibwatch/marks.py`: who acknowledged what, and when each account last looked
- `dibwatch/news.py`: news signals from GDELT; `dibwatch/news_names.json`: everyday names for suppliers
- `dibwatch/ask.py`: question bar: the eleven tools, the system prompt and the model loop
- `tools/guard_test.py`: guard test for model-written queries; `tools/news_test.py`: offline checks of the news matching rules
- `tools/ask_test.py`: question-bar limits against a stand-in model server (too many lookups, too much data, a refused request, a figure from memory), and that the database clock is UTC; `tools/ask_questions.py`: 22 kept questions put to the real model, each checked against facts in the seeded data (`tools/ask_questions.json`)
- `tools/auth_test.py`: sign-in and permission test against a running test instance
- `tools/test_http.py`: what the shared HTTP client will open, on a first request and on a redirect; `tools/test_env.py`: the settings file is read before anything else; `tools/test_pools.py`: a feed or a model that hangs cannot hold up the rest; `tools/test_runs.py`: the feed pipeline (the run record, the schedule, the table swap, the feed routes and an admin's controls on a test server)
- `tools/test_situations.py`: offline check of situations on made-up alerts
- `tools/test_changes.py`, `tools/test_nws.py`, `tools/test_volcanoes.py`, `tools/test_earthquakes.py`, `tools/test_tsunami.py`, `tools/test_cyclones.py`, `tools/test_subawards.py`: offline tests of
  the alert life and of each feed's parsing, on saved real samples under `tests/fixtures/`
- `Dockerfile`, `requirements.lock`: the container image and its exact, hashed dependencies; `deploy/k8s/`: Kubernetes
  manifests; `deploy/dib-watch.service`: systemd unit for one machine; `.github/workflows/image.yml`: build and scan
- `web/`: dashboard in plain JavaScript (`index.html`, `app.js`), the sign-in page (`login.*`) and the Accounts page (`admin.*`), with the logo (`logo.svg`) and a four-county version for the browser tab (`favicon.svg`); `web/map.js` draws the map on a 2D canvas (no WebGL, no map library)
- `tools/clickthrough.py`: headless-browser walk through the demo path, the alert list and three tablet sizes, saves screenshots. It needs Playwright, which
  is not in `requirements.txt`: `pip install playwright && playwright install chromium`. It signs in with the
  account in `DIB_USER` and `DIB_PASSWORD`
- `tools/screenshots.py`: retakes the README screenshots (needs Playwright and the same two variables)
- `docs/`: the screenshots, the architecture diagram and the script that draws it; `demo/`: scripts that build the narrated demo video

## License and data

The code is released under the MIT License (see `LICENSE`). The data is not part of that grant: it is fetched from the
public sources listed above and stays under their terms. The two that ask for something are shown in the dashboard and
repeated here. News data comes from [the GDELT Project](https://www.gdeltproject.org/), which asks for a citation and a
link. This product uses the FEMA OpenFEMA API, but is not endorsed by FEMA. The files in `data/replay/` are small
extracts from the Iowa Environmental Mesonet archive of National Weather Service warnings and from the GDELT archive,
kept so the replays work offline.

This is an MVP built on public data. The dollar figures are contract obligations in a county, not damage
estimates, and a news signal is an unverified headline, not a confirmed event.

## Known gaps

- No threshold-rule editor yet.
- A feed cannot yet be added without code. The plan is a feed landed as files in object storage with a manifest
  (columns, keys, alert rules), run through the same record and controls; it is not built.
- The scheduled refresh of suppliers covers the 25 largest counties of each view. A county opened on the page since
  keeps its supplier list as it was read that day until it is opened again.
- A scheduled refresh that changes the spending does not re-date alerts already open: their dollars are worked out
  when read, so they follow the new figures at once, with no line in the alert history.
- The question bar has been tested with one model, Qwen 3.8 27B, in place of the design's Gemini. A model-written query can be wrong while
  looking right (a bad join or filter), so the query text is shown under each answer for checking. One such mistake is
  caught by rule: formatted money sorted as text.
- Supplier and contract tables cover the top 25 counties per sector plus any county opened since, so supplier totals
  from a query are partial. County spend totals are complete.
- The second tier is what primes report, at $1M or more a record. Most records since December 2024 give no place of
  performance and are placed at the subrecipient's address. Records whose amount is plainly an order number typed as
  dollars are set aside by three mechanical rules; other wrong amounts stay, and records that share a subaward number
  can count the same money twice. Treat a town's figure as a pointer to who is there, not as an audited total.
- Sites are second-tier towns only. Prime contracts are still known by county, so the first figure on every alert is
  the county total.
- A volcano is tied to the county it stands in and to counties whose centre is within a set distance; an ash cloud to
  counties whose centre is under it. The distances are starting values. The Anchorage ash centre (Alaska) is not read.
- No US earthquake reached alerting size and no tsunami warning was in force while those feeds were built. An
  earthquake alert has been tested only on real samples with one field rewritten; a tsunami warning on real past
  messages of the National center (December 2024, July 2025) and, for the Pacific center, on rewritten samples.
- A tsunami message is tied to whole counties by forecast zone, so a watch along a coast puts every dollar in those
  counties under it, inland work included. The same warning can also arrive through the Weather Service feed as a
  second alert; the two are not merged, and each names the other where the event line matches.
- No tropical cyclone had a current forecast while that feed was built (December). It was run on 74 real past
  advisories of six storms (Helene, Ian, Milton, Beryl, Hone, Hilary), which the Hurricane Center keeps at the same
  addresses; the list of active storms during a real storm has not been seen. Counties are tied by their centre, a
  wide wind field puts whole counties' dollars under a yellow, the level moves when the forecast wind crosses 50
  or 64 kt, and the four storms backtested all made landfall, so nothing here measures false alarms.
- An earthquake's distances, and the choice of intensity VI as "strong shaking", are starting values that have not
  been tested against past earthquakes.
- An upgrade from 0.2 closes every open weather alert once and opens it again under its event key, so they all show
  as new one time.
- Accounts are local: there is no single sign-on (OIDC or SAML) and no second factor yet. Put the dashboard behind
  your identity-aware proxy or VPN if you need either today.
- One process serves everyone. It does not scale out, and the sign-in throttle and question limits reset when it
  restarts. Checking a password is made slow on purpose, so add a request rate limit at your ingress if the sign-in
  page faces the internet.
- A replay is shared by everyone signed in, so two analysts cannot run different replays at once.
- The sign-in code has its own test (`tools/auth_test.py`) and the automated scans above, and one review by a second
  AI model, whose findings were checked and fixed. It has not had a security review by a person.
- A model-written query may call only listed functions, but plain SQL can still build a lot: a signed-in user may
  still be able to make one query use a lot of memory (joining a table to itself and gluing text together). The
  memory watch is the backstop; the pod restarts if both fail, and no data is lost.
- The question bar's earlier turns are sent by the browser, so a user can put words in the model's mouth in their own
  session. It affects only their own answers.
- A question that is waiting on the model or on a data source when its browser tab closes keeps its place (one of
  two) until that call returns or times out, up to two minutes.
- Headlines and contract descriptions are text from outside, and the language model reads them. A crafted headline
  could raise a false news signal, hide a real one sorted in the same batch, or skew an answer in the question bar,
  including the links in it. It cannot change data or reach files, because the model has no tool that does.
- Suppliers are prime contractors by place of performance. Sub-awards are not loaded.
- Suppliers and trend lines are pre-loaded for the top 25 counties per sector; other counties fetch on first click.
- FY2026 is incomplete because Defense contract data is published about 90 days late.
- Territories without a county shape (Guam and others) are not drawn.
