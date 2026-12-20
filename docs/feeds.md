# Writing a feed

A feed is one module in `dibwatch/feeds/`. It pulls one public source and writes it to the database keyed by county
FIPS. The seed job and the server find feeds by file name, so adding one touches no shared file.

The first sources (USAspending county totals, Data Commons, FEMA declarations, GDELT news) were written before this
folder existed and still live in `dibwatch/seed.py`, `dibwatch/sources.py` and `dibwatch/news.py`. New sources go here.

## The module

```python
"""One line saying what the feed is. Shown by `python -m dibwatch.seed --list`."""
NAME = "volcanoes"        # same as the file name
LABEL = "Volcano notices" # what the dashboard's feed table calls it
NOTE = "One sentence on what it is and how often it changes."
ORDER = 220               # live signals 200-299, second-tier and other slow data 300-399
def seed(): ...           # optional: pull once, write the feed's tables, return a one-line summary
SEED_DEFAULT = False      # optional: the plain seed job leaves this feed out; it runs when named
def poll(): ...           # optional, live feeds: one pass, returns ids of new items
POLL_SECONDS = 900        # with poll()
ALERT_KIND = "volcano"    # with evaluate()
def evaluate(watch): ...  # optional: the alerts in force, as records for alerts.store(); watch is {county fips: dollars}
def counts(): ...         # optional: a small dict shown beside the feed's status
```

Run a seed step with `.venv/bin/python -m dibwatch.seed <name>` (the app stopped: one process owns the database file).
The server calls `poll()` every `POLL_SECONDS`, then `alerts.evaluate_feed(feed)`, which stores what `evaluate()`
returns and ends the alerts of `ALERT_KIND` it no longer returns.

## An alert record

`evaluate(watch)` returns a list of dicts in the shape `alerts.store()` takes:

| Key | Meaning |
| --- | --- |
| `alert_id` | One id per source event, stable across the source's later messages, so an update refreshes the alert and does not raise a new one. Prefix it with the feed name. |
| `event` | Short name shown as the card's title. |
| `level` | `red`, `orange`, `yellow` or `green`, on the scale every kind shares. `severity` may carry the source's own word. |
| `headline` | One or two sentences in the source's words. |
| `effective`, `expires` | The source's own start and end, ISO text in UTC (`feeds/_base.utc()`), or None. |
| `source` | The publisher's name. |
| `counties` | `{fips: None}` for every county the event touches that is in `watch`. Leave out an event that touches none. |
| `detail` | A dict of what the card and the brief need: `url`, `areas`, `updated`, and for an event with a point of origin `origin_name`. |
| `lon`, `lat`, `geometry` | A position, and the event's own area as GeoJSON when the source gives one. |
| `dollars_at_risk`, `supplier_count`, `county_count` | Optional; worked out again for the view when the alert is read. |
| `keep_onset` | True when a later message restates the start: the first start is kept while the event stays in force. |

A change of `level` between two passes is recorded as raised or lowered, and a raised level takes an acknowledged
alert back to open. See the top of `dibwatch/alerts.py`.

## Rules

1. **Key everything by county FIPS** (five digits, text). The `counties` table has every county with its name, state
   and centre (`lon`, `lat`); `config.STATE_FIPS` and `config.STATE_ABBR` turn state codes. Turn a point into the
   county it falls in with `feeds/_base.county_at(lon, lat)`, which reads the county shapes; turn an area into
   counties with `geo.inside()` on the county centres, and use `geo.km()` for a distance.
2. **Never drop a row silently.** Count what did not resolve, put the count and the worst examples in the summary
   string, and store them with `db.set_meta("<name>:unresolved", ...)`.
3. **Figures of different kinds are never added.** Subaward dollars are part of prime obligations, not on top of them.
   Keep a figure's own unit, period and source beside it.
4. **Detail tables are yours.** Declare them in your module with `db.register("CREATE TABLE IF NOT EXISTS ...")` and
   name them after the feed. Write with `db.tx` or `db.bulk`, so a reader never sees half a refresh. DuckDB refuses
   `at`, `first`, `last` and `source` as bare column aliases. After the server has locked the engine it reads no file,
   so a poll writes rows with `db.w`/`db.tx`, never `COPY`.
5. **All requests go through `dibwatch/http.py`** (`fetch`, `get_json`, `get_text`). It sends the generic client name
   and retries. Pass `min_interval=` for any host that punishes bursts: at least 1 second for USAspending with no more
   than 2 requests in flight. Never send contact details or use a browser's client name. If a site refuses the
   client, stop and report it.
6. **Keep what is slow to fetch** under `config.CACHE/<name>/`, and raw live responses under
   `config.CAPTURES/<name>/` (`feeds/_base.capture()`), so a rerun does not ask again and past days can be replayed.
7. **Standard library and DuckDB only.** No new package. The image runs Python 3.12; the code also has to run on 3.9.
8. **Parsing is separate from fetching.** Put the parsing in functions that take the downloaded text or JSON, so the
   test can run them on a saved sample.
9. **A test that runs offline:** `tools/test_<name>.py`, in the style of `tools/test_changes.py`. It sets `DIB_DATA` to
   a temporary folder before importing `dibwatch`, builds the few tables it needs, runs your parsing on small real
   samples saved under `tests/fixtures/<name>/` (trimmed to well under 200 KB in total), and checks figures you have
   verified by hand. Exit code 1 on any failure.
10. **Then one live run**, and report the real figures: row counts, totals, the top five, what did not resolve, how
    long it took.
11. **A live feed records its own successes and failures.** A poll that fails must leave what it stored before as it
    was (end nothing, mark nothing as gone) and raise, so the server records the failure. The server keeps each
    poller's last success and last failure in `meta` (`app:polled:<name>`, `app:poll_failed:<name>`,
    `app:poll_error:<name>`) and shows them on the page. A part failure the pass survived goes in
    `db.set_meta("<name>:poll_warning", text)` (empty when there is none). Do not retry for minutes inside a poll
    that runs every five: try once more and leave the rest to the next poll.
12. **Say what the source's terms are** in the module's docstring and in the section below: who publishes it, the
    licence or disclaimer, and what was found when it was checked live, with the date.

## The feeds

### nws: Weather Service warnings

`https://api.weather.gov/alerts/active?severity=Severe,Extreme`, every 5 minutes. A work of the US Government, in the
public domain; the API asks for a client name in the User-Agent and nothing else.

One alert per event, keyed by the event's VTEC line (office, phenomenon, significance, event number, year), so the
Weather Service's continuations and updates refresh one alert. Segments of an event are merged; a segment that
cancels, expires or upgrades its part is left out. Checked live on 2026-12-20: 136 messages were 45 events over
counties, 15 of them in more than one message and 18 with a polygon; 19 messages were not warnings and 21 named
marine zones only.

### volcanoes: volcano alert levels and ash advisories

Two sources, read every 15 minutes, kept in `volcano_notices` (one row per volcano and source, refreshed in place)
with the counties each row is tied to, and the distance, in `volcano_notice_counties`. `volcanoes.in_force()` returns
the rows in force with their counties.

- `https://volcanoes.usgs.gov/vsc/api/volcanoApi/elevated`: JSON, one request, every US volcano above NORMAL / GREEN
  with its alert level, aviation colour code, position, latest notice and the time the level changed. Publisher: US
  Geological Survey, Volcano Hazards Program. Its terms page,
  `https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits`, says: "USGS-authored or
  produced data and information are considered to be in the U.S. Public Domain" and "When using information from USGS
  information products, publications, or websites, we ask that proper credit be given."
- `https://tgftp.nws.noaa.gov/data/raw/fv/`: the Weather Service file server. The folder listing, then
  `fvxxNN.knes..txt`, each the latest advisory in one of the Washington Volcanic Ash Advisory Center's slots, as
  plain ICAO text under 1 KB. Publisher: NOAA. `https://www.weather.gov/disclaimer` says: "The information on National
  Weather Service (NWS) Web pages are in the public domain, unless specifically noted otherwise, and may be used
  without charge for any lawful purpose so long as you do not: 1) claim it is your own (e.g., by claiming copyright
  for NWS information -- see below), 2) use it in a manner that implies an endorsement or affiliation with NOAA/NWS,
  or 3) modify its content and then present it as official government material." A slot file is fetched only when
  the listing shows a new time or size for it and it is under two days old, so a pass with nothing new is two
  requests.

Level. USGS, the higher of the alert level and the aviation colour code: WARNING or RED red, WATCH or ORANGE orange,
ADVISORY or YELLOW yellow, NORMAL or GREEN green, UNASSIGNED none. An ash advisory has no severity word, so its
level is our reading of the top of the ash, observed or forecast: any ash yellow, FL300 or higher orange, FL450 or
higher red. An advisory is in force while it is under 24 hours old and reports ash. The two heights and the
distances below are starting values and have not been tested against past eruptions.

Counties. Two tests are used, and each stored tie says which in `basis`.
- A volcano level is tied first to the county the volcano stands in. That comes from the county shapes the seed job
  writes (`config.GEO/counties.geojson`), through `feeds/_base.county_at(lon, lat, near_km=25)`: the county whose
  shape contains the point, or failing that the county with a corner of its shape within 25 km, which is how a
  volcano on an island the simplified shapes leave out is found (Kasatochi, 2 km off the nearest corner of Aleutians
  West). `county_at` honours holes (a city that is its own county), takes a longitude either side of the 180th
  meridian, keeps the shapes in memory, and returns None when there is no shapes file. Any feed can use it.
- Then to every other county whose centre is within 50 km of the volcano at yellow or lower, 100 km at orange,
  200 km at red. These ties are by centre only and are approximate.
- The stored distance is always from the volcano to the county's centre. For the volcano's own county it says how
  large the county is, not how far anyone is from the volcano: Great Sitkin stands in the Aleutians West Census
  Area, whose centre is 646 km away.
- A volcano in no county's shape and with no centre in reach is tied to none and counted as unresolved. Without the
  shapes file the USGS levels are not read: the pass says so and leaves the stored rows as they were.
- An ash advisory: every county whose centre lies inside one of its polygons (observed or estimated, and forecast
  at +6, +12 and +18 hours). The polygons are the alert's `geometry`. A cloud narrower than a county can pass
  between centres and tie none.

Alerts. One per row, id `volcanoes:usgs:<volcano number>` or `volcanoes:vaac:<volcano number>`, raised at orange or
higher for a county in the watch list; yellow and lower are stored and raise nothing. A change of level arrives as
the same alert. `detail` carries `origin_name` (the volcano), `home_county`, `km` and `basis` per county, and
`counties_note`, a sentence saying how the counties are tied. A volcano with both a USGS level and an ash advisory has two alerts,
from two publishers and over different counties; each names the other in `detail.also`.

Checked live on 2026-12-20 (UTC) with the generic client name; neither service refused it. USGS listed 3 volcanoes:
Great Sitkin at WATCH / ORANGE since 2021-07-23, which stands in Aleutians West (centre 646 km away); Kilauea at
ADVISORY / YELLOW, which stands in Hawaii County (centre 32 km away); Ahyi Seamount in the Northern Mariana
Islands at ADVISORY / YELLOW, in no county's shape, tied to none and counted as unresolved. The folder listed 64 files, 8 of them Washington slots; 6 were
under two days old and were read: 4 advisories with ash (Popocatepetl to FL190, Sangay to FL220, Fuego to FL140,
Santa Maria to FL130, all yellow) and 2 closing advisories with no ash. No ash lay over a US county. One alert was
proposed, for Great Sitkin. The first pass took 6.7 seconds and 8 requests; the next took 0.7 seconds and 2.

Not read:
- The Anchorage centre's advisories (`fvak*.pawu` in the same folder). It is also a Weather Service office and its
  area is Alaska, which has most of the country's active volcanoes, so ash over Alaska's boroughs is not seen here.
- The other centres' files in the folder (Darwin, London, Montreal, Tokyo, Toulouse, Wellington and others): other
  governments' products, whose terms were not read.
- Levels for volcanoes outside the United States: USGS lists US volcanoes only. The Washington centre's advisories
  for foreign volcanoes are stored, and tie a county only when a polygon reaches one.
- Counties for Guam, the Northern Mariana Islands and American Samoa: the `counties` table has none, so their
  volcanoes are stored and tied to nothing.

Tested on rewritten samples only: on the day no advisory lay over a US county and Great Sitkin was the one volcano
at ORANGE. So ash over counties, a level rising to red and falling back, a volcano tied to its own county though
that county's centre is out of reach (Mount Spurr), one found by the nearest shape (Kasatochi) and the end of an ash
episode are checked in `tools/test_volcanoes.py` on the saved samples with a position, a level or a polygon rewritten; the
test says which.

### tsunami: messages from the two US tsunami warning centers

`dibwatch/feeds/tsunami.py`, order 210, read every 2 minutes. Kept in `tsunami_messages` (one row per event and
product, refreshed by each later message) with the counties each row is tied to, and each county's own level, in
`tsunami_message_counties`. `tsunami.in_force()` returns the rows in force with their counties.

- `https://www.tsunami.gov/events/xml/PAAQAtom.xml` (National Tsunami Warning Center, Palmer: Alaska, the west
  coast, the Atlantic and Gulf coasts) and `https://www.tsunami.gov/events/xml/PHEBAtom.xml` (Pacific Tsunami Warning
  Center, Honolulu: Hawaii, the territories, and messages for other countries). Each is an Atom feed of about 2 KB
  that holds only the center's latest message, with the earthquake's position and magnitude, a category word and a
  link to the message as a CAP 1.2 document (4 to 40 KB). The feeds are read every pass. The CAP document is fetched
  only when the entry has changed, and only from `www.tsunami.gov` over https, so a quiet pass is two requests.
- `https://www.weather.gov/gis/ZoneCounty`: the Weather Service's "County-Public Forecast Zones Correlation file",
  pipe-delimited text of 350 KB, one line per forecast zone and county. The page links the file in force and the
  next one (`bp16ap26.dbx` is the file of 16 April 2026); the newest whose date has come is used. Kept in
  `tsunami_zones` and under `cache/tsunami/`, and looked for again every 30 days.
- Publisher of all three: NOAA, National Weather Service. tsunami.gov links `https://www.weather.gov/disclaimer` as
  its disclaimer. Read on 2026-12-20, it says: "The information on National Weather Service (NWS) Web pages are in
  the public domain, unless specifically noted otherwise, and may be used without charge for any lawful purpose so
  long as you do not: 1) claim it is your own (e.g., by claiming copyright for NWS information -- see below), 2) use
  it in a manner that implies an endorsement or affiliation with NOAA/NWS, or 3) modify its content and then present
  it as official government material." And: "Timely delivery of data and products from this server through the
  Internet is not guaranteed." This feed is a view of the messages for an analyst, not a way to receive a warning.

Level. One message carries several parts (CAP `info` blocks), each with its own event name and stretch of coast: a
warning for one coast, an advisory for the next, a watch beyond, and stretches that have been cancelled. Each part's
level is read from its name: Tsunami Warning red, Tsunami Advisory orange, Tsunami Watch yellow; Tsunami
Information, Tsunami Cancellation and anything else none. A county takes the highest level of the parts that name
it. The row takes the highest of all its parts. A message whose CAP status is not `Actual` (a test or an exercise)
is none throughout. The Pacific center's threat messages for other countries are stored with the word Threat and
level none: they name countries, not US coasts, so they tie no county and raise nothing.

In force. A row is in force when it is at yellow or higher and either it is still its center's latest message and
under 24 hours old, or it has left the feed and has not reached its own CAP expiry. The second half is there because
a feed shows one message at a time, so a statement about another earthquake can push a standing warning off it. Its
weak side: the centers set each message to expire 2 to 2.5 hours after it is sent and replace it sooner (the first
messages of the two real events read here came 30 to 44 minutes apart), so a warning off the feed for longer than
that drops out here, and its alert ends, until its next update brings it back. The cancellation is
the same row at level none, which ends the alert for certain.

Counties. The CAP documents were read for what they give: no polygon, no county code and no SAME code; each part
lists the Weather Service public forecast zones it covers (UGC codes, `CAZ101` is Coastal Del Norte), in its area
and in a parameter. So the route to a county is the zone file above.
- A county is tied when a zone of a part at yellow or higher lies in it; `tsunami_message_counties` keeps the level,
  the part's name and the zone codes.
- The whole county is tied though only its shore is warned. A coastal zone is often a strip ("Los Angeles County
  Beaches"), but the tie is to the county, and the dollars counted are the county's. Some listed zones reach inland:
  "North Bay Interior Valleys" is in the list for San Francisco Bay and brings Napa County with it.
- Marine zones (`PZZ530`) and British Columbia's (`BCZ098`) are not counties. They are counted
  (`zones_that_are_not_counties`) and tie nothing.
- Unresolved, counted with examples in `tsunami:unresolved` and in the row's `extra`: a land zone that is not in the
  file; a zone whose county is not in the `counties` table (Guam, the Northern Marianas, American Samoa, the Virgin
  Islands: a warning for Guam is stored at red and tied to nothing); a part at yellow or higher that ties no county.
- The file names today's counties and the `counties` table still holds Valdez-Cordova, Alaska, which became the
  Chugach and Copper River census areas in 2019. Their zones are tied to Valdez-Cordova. Two counties in the table
  have no zone: that one, and Kalawao, Hawaii.
- The file is taken as it is, and it is not always right: zone `HIZ050`, "South Haleakala", is on Maui and is listed
  under Hawaii County.
- Zones are renumbered about once a year. A message is tied with the file loaded at the time; when a new file is
  loaded the feed reads the current messages again.
- Read too, though no document seen carries them: a UGC county code (`CAC015`), a SAME or FIPS6 geocode, and for a
  part with no code at all a polygon, tied to the counties whose centre lies inside it (a polygon over water and a
  thin shore would tie none).

Alerts. One per row, id `tsunami:<center>:<event id>:<product>` (`tsunami:ntwc:t06p1k:WEAK51`), raised at yellow or
higher for a county in the watch list. **The alert's level is the highest among the watched counties it ties, not
the message's highest anywhere**: a warning for the Aleutians with a watch for California is yellow to a watch list
that holds only California, and `detail.message_level` says the message is red somewhere. A watch that becomes a
warning for a watched county is the same alert, raised. `effective` is the earthquake's origin time, which does not
move between messages; `expires` is the latest message's CAP expiry, which the centers push forward with every
update. `lon` and `lat` are the epicentre, which can be an ocean away from the counties. `detail` carries the
message (`message_id`, `center`, `center_name`, `event_id`, `product`, `message_number`, `source_id`, `event`,
`raw_level`, `message_level`, `message_event`), times and links (`onset`, `updated`, `url`, `cap_url`), the
earthquake (`origin_name`, `earthquake_time`, `magnitude`, `magnitude_type`, `depth`), per county `levels`,
`events`, `zones` and `basis`, and `counties_tied`, `counties_note`, `expires_note`, `areas`.

The same warning from two feeds. The Weather Service feed (`nws`) may carry a tsunami warning by county. The
centers' own documents mark a Tsunami Warning Extreme and an Advisory or a Watch Moderate, and that feed asks for
Severe and Extreme warnings only, so an advisory or a watch would not be there. The two are not merged,
and one warning can stand as two alerts, of kind `tsunami` and of kind `weather`. To link them later: each part of a
National center message carries a VTEC line (`/O.NEW.PAAQ.TS.W.0016...`), which is what `nws` keys its alerts by, so
`detail.vtec` lists the keys (`PAAQ.TS.W.0016`) and `detail.nws_alert_ids` the ids `nws` would give
(`nws:PAAQ.TS.W.0016:2025`). Not verified: that the Weather Service API sends the same line for a tsunami warning,
since none was in force on the day. The Pacific center's documents read here carry no VTEC line.

Checked live on 2026-12-20 (UTC) with the generic client name; neither site refused it. A seed made 6 requests in 8.5
seconds (the zone page, the zone file, two feeds, two CAP documents); the next pass made 2 in 2.0 seconds. The zone
file `bp16ap26.dbx` had 4,875 lines: 4,848 zone and county pairs, 4,080 zones, 3,269 counties, no line unread. The
counties it names that the `counties` table does not hold are the two Alaska census areas above and 49 in Guam,
American Samoa, the Northern Marianas, the Virgin Islands, Micronesia, the Marshall Islands and Palau. Both feeds
held an information statement: the National center's number 1 for a magnitude 7.2 earthquake near the Kuril Islands
(2026-12-18 12:54 UTC), and the Pacific center's number 1 for Guam and the Marianas, magnitude 5.6 east of Guguan
(22:28 UTC). 2 rows stored, 0 in force, 0 unresolved, no alert proposed over 814 watched counties.

Checked on real past messages. tsunami.gov still serves a past message at its address (a folder listing is refused
with 403, so an address has to be known). Seven CAP documents of two National center events were fetched that day
with the same client name, six are in the test, and three were run against the full zone file and the seeded
county list:

| Message | Counties tied | In the watch list | All-contract dollars in the tied counties |
| --- | --- | --- | --- |
| 2024-12-05, warning for northern California and southern Oregon (M7.3 off Cape Mendocino), message 1 | 15 red | 8 | $12.27B; largest Santa Clara $7.88B, Contra Costa $1.97B, Alameda $1.35B, San Mateo $0.50B, San Francisco $0.32B |
| 2025-07-30, Kamchatka M8.8, message 2: warning for the western Aleutians, advisory to Chignik Bay, watch from Mexico to Chignik Bay | 1 red, 1 orange, 49 yellow | 31 | $102.32B; largest Los Angeles $38.37B, San Diego $36.30B, Santa Clara $7.88B, Orange $5.39B, Ventura $4.61B |
| 2025-07-30, message 15: warning for Del Norte County, advisories for most of the west coast | 1 red, 31 orange | 22 (Del Norte is not one, so the alert would be orange) | $17.37B; largest Santa Clara $7.88B, Santa Barbara $2.15B, Contra Costa $1.97B |

Every land zone in them is in the zone file of April 2026 and nothing was unresolved; the 2 marine and 4 British
Columbia zones tied nothing. The second row is the county rule's weakness in figures: a watch for the shore of Los
Angeles and San Diego counties counts $74.7B of contracts that are mostly inland.

Tested on rewritten samples only, and `tools/test_tsunami.py` says where:
- The feed entry during a warning. A feed holds only the latest message, so the entries that pointed at the past
  messages are gone; the test rewrites the entry of 2026-12-20 to point at them. What a feed's title and category
  word read during a real warning has not been seen. The level and the counties come from the CAP document, and the
  category is used only when that cannot be read.
- Any warning from the Pacific center. Its past event ids could not be found (seven guessed addresses were refused
  and no more were tried), so the Hawaii and Guam warnings in the test are that center's real information statements
  with the event name rewritten. In those statements the zones are in a parameter and not in the area, and the test
  takes a warning to be laid out the same way.
- A threat message, a test message, a zone missing from the file, a county code, a SAME code and a polygon.
- A warning left on the feed for 24 hours, and one pushed off it by another message.

Not read:
- The bulletin text (`WEAK51.txt`) and the event JSON beside each CAP document. The JSON has the end points of each
  warned stretch of coast and forecast arrival times and wave heights at named places, which would place a warning
  on the shore instead of on whole counties.
- Counties for the Pacific and Caribbean territories other than Puerto Rico: the `counties` table has none.
- Other countries' coasts, and the centers' messages for them.
- Whether a redirect stays on tsunami.gov: `dibwatch/http.py` follows redirects wherever they lead, and only the
  first address of a CAP link is checked.

`tools/test_tsunami.py`: offline, 129 checks, on 13 files under `tests/fixtures/tsunami/` (121 KB). Run on Python
3.9 with DuckDB 1.4.5 and on Python 3.12 with DuckDB 1.5.6.

### subawards: the second tier (USAspending)

`dibwatch/feeds/subawards.py`, order 300. A seed step with no poll: `python -m dibwatch.seed subawards`. The plain
seed job leaves it out (`SEED_DEFAULT = False`) because a full pull is some 500 requests at one a second.

Prime contracts are known by county. This feed adds whom the primes paid: the Defense subawards dated inside the
window (FY2024 to FY2026) that are $1,000,000 or more in either direction, by county, and the towns they name as
sites with a position, so an alert can list what lies inside a warning's own area (`dibwatch/sites.py`).

**The one rule: subaward dollars are part of prime obligations and are never added to them.** A subaward is money a
prime passed on out of its own award. It has a measure of its own (`subaward_usd`) in tables of its own and is never
added to `county_spend`, `all_spend`, an award's amount or anything else. USAspending's glossary, read on the day:
"To avoid double-counting the overall value of a prime award, do not sum up sub-award amounts and prime award
obligations or outlays." The five sector figures are parts of the county figure and are not added to it either.

**What a subaward record is, and is not.**

- It is reported by the prime contractor to SAM.gov, not by the government, and only for a subaward of $30,000 or
  more, by the end of the month after the subaward was made.
- USAspending's page "Subaward Data Quality" (read on the day from the site's own script, since the page is drawn in
  the browser): "Duplication of subaward records is common. Prime recipients often re-report data covering all
  subawards they have issued to date under a prime award, even though they should only report subaward actions that
  occurred in the specific month in question ... This kind of re-reporting can lead to substantial duplication of
  data for these prime recipients and result in excessively large subaward amounts which sometimes exceed the prime
  award amount."
- The window is by the date of the subaward, not of the prime award's obligations, so the two are not the same
  period of the same money.
- A figure is net and keeps its sign. A negative record is a de-obligation and is part of every total.
- Only the second tier is here. What a subcontractor pays its own suppliers is not reported anywhere.
- The NAICS code on a record is the prime award's. A subaward has none of its own, so "aerospace" here means work
  under an aerospace prime award, whatever the subcontractor makes.

**Endpoints** (`https://api.usaspending.gov/api/v2/`, checked live on 2026-12-20, client name as `dibwatch/http.py`
sends it, one request at a time, 1.1 seconds apart):

| What | Result |
| --- | --- |
| `POST search/spending_by_award/` with `"spending_level": "subawards"` | Takes the filters the prime-contract steps use (`sources._filters`: Defense as awarding agency, award types A to D, the window). 100 rows a page, sorted by `Sub-Award Amount`. `place_of_performance_scope: "domestic"` keeps records performed in the United States and records with no place of performance. `award_amounts` with a `lower_bound` or an `upper_bound` cuts by size, negative bounds included. `hasNext` turns `false` far in while pages follow, so pages are read until one comes back short. |
| Fields read | `Sub-Award ID`, `Sub-Awardee Name`, `Sub-Recipient UEI`, `Sub-Award Date`, `Sub-Award Amount`, `Sub-Award Description`, `Prime Award ID`, `Prime Recipient Name`, `Awarding Sub Agency`, `NAICS`, `prime_award_generated_internal_id`, and of the two places (`Sub-Award Primary Place of Performance`, `Sub-Recipient Location`) the country, state, city, county code and ZIP code. The subrecipient's street address is dropped before a page is kept. |
| `POST search/spending_by_award_count/` | The size of a question before it is read. Both directions returned exactly the number of rows it gave. |
| `POST search/spending_over_time/` | The source's own sum of the same records. The rows read add up to it to the cent. |
| `POST search/spending_by_geography/` (`geo_layer: "county"`, subawards) | The source's own total by county of the place of performance, every size of record: 1,441 counties, $83.9B. Kept beside each county (`source_performed_usd`) to compare, never added. It counts the wrong amounts below and leaves out every record with no place of performance. |
| `GET awards/<id>/` | A prime award's obligations and its value with all options, for rule 3 below. The page also carries officers' names and pay; only four figures are kept. |

Pacing: the 302 requests for counts and pages took 12 minutes 52 seconds. The first 50 pages came at 1.4 seconds
each, pages 100 to 150 at 4.4 seconds. No request failed. The client retries a 403 quietly, so a refused burst would
show only as slower pages.

**What was found live on 2026-12-20.**

- The source lists 413,780 Defense subawards in the window that are performed in the United States or give no place
  of performance, $292.2B by its own sum. 29,306 are $1M or more and 444 are de-obligations of $1M or more: 7% of
  the records and, wrong amounts included, 84% of the dollars.
- **The amount field holds plain mistakes, some in the billions.** The largest "subaward" is $6,580,183,271 to a
  subcontractor whose subaward number is 6580183271. Three mechanical rules set such records aside. They go to
  `subaward_left_out` with the reason and are in no figure:
  1. the amount equals the subaward's own number: 22 records, $60.10B;
  2. the amount is a whole number of ten digits or more with the length and first four digits of at least three of
     the same prime's subaward numbers (a prime whose orders are numbered 4106237100, 4106382460 ... reporting
     $4,106,662,315): 4 records, $17.01B;
  3. the record is $50M or more and larger than the whole prime award it is reported under (the larger of the
     award's obligations and its value with all options): 26 records, $7.44B net, one of them a de-obligation of
     $2.05B. 195 award pages were read for this, and all 195 were there. The glossary: "sub-award amounts generally
     should not exceed the Current Award Amount for their associated prime award." This rule also catches money that
     may be real and is reported under the wrong award (a $75.6M subaward under a $2.0M order).

  Together 52 records and $84.55B, a third of what the records of $1M or more add up to. A wrong amount under $50M
  that passes rules 1 and 2 is not caught.
- **Repeats.** 704 rows repeat another row in prime award, subaward number, date, amount, subrecipient, description
  and both places ($2.29B). Each is counted once; `reports` says how many times it was listed. Beyond that, 4,567 of
  the records counted share their prime award and subaward number with another one that differs in date or amount
  ($34.18B). Those may be changes or the re-reporting the source warns of, and are all kept, so totals can still run
  high. The third largest town shows it: Bryan, Texas is $3.51B, and five records to one subrecipient under one
  subaward number make $3.55B of that.
- **Most records give no place of performance.** A record has a place of performance and the subrecipient's own
  address. The place of performance is empty (only "USA") on about a quarter of the records dated up to November
  2024, on nearly all dated December 2024 and on every one dated after 2025-01-19. Such a record is placed at the
  subrecipient's address, and `basis` says which was used: 8,954 records by place of performance ($44.7B) and 18,712
  by address ($104.8B). Where a record gives both, they name the same town in 7,263 of 8,946.
- **Connecticut.** The records name Connecticut's planning regions (codes 09110 to 09190), which the county list
  does not hold: it has the eight counties. 490 records name a county code the list does not hold, nearly all of
  them these. Such a record gets the county its town's position falls in.
- **Records that contradict themselves** are stored as written: a town in one state with a ZIP code of another, or
  a county 150 km from the town. A ZIP code of another state is not used. 9 records give no usable county at all.
- A prime written two ways ("BOEING COMPANY, THE" and "THE BOEING COMPANY") counts as two primes. A subrecipient
  is told apart by its UEI.

**Scope, and what is left out.** Read: records of `MIN_USD` ($1,000,000) or more in either direction, largest
first, up to `MAX_PAGES` (400) pages a direction. Nothing was cut. Not read: 384,030 records under $1M, $47.58B by
the source's own sum, 23% of the dollars that are neither wrong amounts nor repeats. To read more, lower `MIN_USD`
and raise `MAX_PAGES`: $500,000 is 51,352 records, 514 pages. Of the 29,750 rows read:

| | Records | Dollars |
| --- | --- | --- |
| Counted | 27,666 | $149.49B net |
| Repeats of a counted record | 704 | $2.29B |
| Set aside as wrong amounts (the three rules) | 52 | $84.55B |
| No place of performance, and the subrecipient is abroad | 1,241 | $8.00B |
| In a territory the county list does not hold (Guam 64, Northern Marianas 10) | 74 | $249.6M |
| No county could be found | 9 | $23.0M |
| No place given at either end | 4 | $18.1M |

The counts and the largest examples of each are in `meta` under `subawards:unresolved`, the totals under
`subawards:summary`.

**Towns.** A town is a row in `sites` of kind `subaward_town` with three figures in `site_figures`: `subaward_usd`
(net), `subrecipients` (distinct by UEI) and `subawards` (records). Its id is `sub:<state>:<town>`
(`sub:TX:fort-worth`). The county is added only where two towns of a state share a name, and always for a town
known by its county alone (`sub:CO:schriever-sfb:08041`). A town whose records net under $30,000 is not made a site
(8 towns, net -$346.3M); its records stay in the county's total.

Positions come from the **Census Bureau's Gazetteer Files, 2025**
(`https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2025_Gazetteer/`): places (32,350), county subdivisions
(36,427, of which the legal ones are used: towns, townships, districts) and ZIP code tabulation areas (33,791), each
with a representative point. Three downloads of about 1 MB, kept under `cache/subawards/gazetteer/`. Terms: a work
of the US Government, not subject to copyright in the United States (17 USC 105). The Bureau's open-data page says
it shares "its public data as open data", and its citation page asks that it be named as the source. No key, no
account. The files answered the plain client name.

- A town is matched by name inside its state: as written, then without "township", "city" and the like, with
  "FT", "ST", "MT", "N" and "AFB" spelled out, and with its spaces closed up ("MC LEAN"). `confidence` is `town`.
- A name found more than once in a state goes to the entry in the county the record names, then to a place before
  a county subdivision, then to the nearest. An entry outside that county and more than 100 km from its centre is
  another town of the same name and is refused.
- A town the gazetteer does not have (Hanover, Maryland; Chatsworth, a part of Los Angeles; "FORTH WORTH") is
  placed at the centre of its ZIP code area: `confidence` is `zip`.
- Failing both, the site sits at the centre of the county the record names and `confidence` is `county`. That is a
  position for the county, not for the town, and an alert should not say such a site is inside a drawn area.
- `sites.fips` is the county the position falls in. It can differ from the county a record names when a town lies
  across a county line (880 records, $4.24B); the county totals follow the record.
- The county outlines the seed job writes are simplified, so a point on a coast or a river can fall just outside
  every county; it goes to the nearest county centre of its state within 40 km.

**One live run (2026-12-20, 03:28 to 03:53 UTC, into a copy of a seeded database).** The pull was made once through
the feed's own functions and kept in the day's cache: 504 requests (3 counts, 299 pages, 195 award pages, 3 sums,
the county totals, 3 gazetteer files) in 16 minutes 44 seconds. `python -m dibwatch.seed subawards` then read those
501 replies and took 24 seconds; a rerun the same day does the same.

- 27,666 records, $149.49B net, 7,804 subrecipients under 1,013 primes and 7,062 prime awards, in 999 counties.
  376 records are negative (-$5.27B) and no county is negative overall.
- Of the 817 counties above the spend floor in either view, 623 have second-tier records and 618 have at least one
  site. Those 623 hold 96% of the all-contracts prime dollars above the floor. 97 of the 100 counties whose
  suppliers the seed job fetches have records.
- Largest counties: Fairfax, Virginia $8.08B; Madison, Alabama $6.92B; Los Angeles, California $6.53B; Santa
  Clara, California $4.23B; San Diego, California $3.80B.
- 2,683 towns are sites: 2,356 placed by name ($144.53B), 284 by ZIP code ($5.05B), 43 at a county centre only
  ($256.9M). Largest: Huntsville, Alabama $6.18B; Sunnyvale, California $3.63B; Bryan, Texas $3.51B; El Segundo,
  California $2.75B; Nashua, New Hampshire $2.67B.
- By sector of the prime award: aerospace $52.85B, shipbuilding $13.62B, munitions $6.30B, armored vehicles $3.77B,
  semiconductors $1.08B; $71.88B is under prime awards of no tracked sector.
- 529 counties the source lists hold only records under $1M ($411.2M by place of performance) and have no row here.

**Not verified.** Whether a kept amount is right: only the three rules were applied. Whether records sharing a
subaward number are changes or re-reports. Whether a record placed by the subrecipient's address is performed
there. USAspending's own terms page was not read: the API asks for no key, account or agreement, and the site links
one notice, "Limitation on Permissible Use of Dun & Bradstreet, Inc. (D&B) Data", whose text was not read (the feed
uses the UEI, which SAM.gov issues, and no D&B number).

**Tables and reading.** `subawards` (one row per record counted), `subaward_counties`, `subaward_sectors`,
`subaward_left_out`, and the feed's rows in `sites` and `site_figures`; a reload replaces all of them in one
transaction, and a failed run leaves the last load as it was and is recorded (`subawards:failed_at`,
`subawards:error`). `county(fips, view)` gives a county's total, its largest subrecipients with the primes they
work under, the primes that pass the most on, the largest records and its towns; `summary()` the totals, the
coverage and what was left out; `counts()` three numbers for the feed table. Pages are kept for the day under
`cache/subawards/<day>/` (9 MB), so a run that stops part way picks up where it was.

`tools/test_subawards.py`: offline, 127 checks, on 26 real records, three award pages, 31 gazetteer lines and ten
county shapes under `tests/fixtures/subawards/` (42 KB), with every figure added up by hand. Run on Python 3.9 with
DuckDB 1.4.5 and on Python 3.12 with DuckDB 1.5.6.
