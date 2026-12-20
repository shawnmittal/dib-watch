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
ABOUT = {...}             # what the feed is, for the feed page and the schedule: title, publisher, pages, terms, ties,
                          # alerts, and for a feed that is not polled its interval (every) or the feeds it follows (after)
def refresh(): ...        # optional: what the scheduler runs in place of seed(); raise feeds.Unchanged when the source has not changed
```

Run a seed step with `.venv/bin/python -m dibwatch.seed <name>` (the app stopped: one process owns the database file).
The server calls `poll()` every `POLL_SECONDS`, then `alerts.evaluate_feed(feed)`, which stores what `evaluate()`
returns and ends the alerts of `ALERT_KIND` it no longer returns.

## The run record and the schedule

Every pass of `poll()` and every run of `seed()` or `refresh()` is one row in `feed_runs`, written by
`dibwatch/runs.py`; a feed does nothing for that. What a feed adds is `ABOUT` (the keys are listed at the top of
`runs.py`): give `every` and `why` for a feed that is not polled, `held` and `newest` so the page can say what it
holds and how old its newest record is, and `keys` (SQL giving a key and a hash per row) so a refresh that changed
nothing is recorded as unchanged. A step that runs inside the server must write the way readers can live with:
replace a table's rows in one `db.tx()` after loading them into a table nobody reads (`db.staged()`), and never
bind tens of thousands of values one at a time while holding the write lock (`db.bulk()` and `db.lit()` write
literal text in chunks). A run's `detail.longest_write_s` says how long its longest write held the lock.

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

## What is fetched

Every request for outside data goes through `dibwatch/http.py`, the older sources in `dibwatch/sources.py` and the
news files included. The client opens only http and https addresses that resolve to public addresses, connects to
the address it checked, never follows a redirect from https to http, and keeps a redirect on the host that was
asked. A call that sends a key or reads from a shared bucket names its hosts (`hosts=`) and is held to them. The
model server is the one thing not reached this way: it is the operator's own and usually on a private address.

Checked live on 2026-12-20 with one request each: `api.usaspending.gov`, `api.datacommons.org`, `www.fema.gov`,
`api.weather.gov`, `mesonet.agron.iastate.edu`, `cdn.jsdelivr.net`, `www2.census.gov`, `volcanoes.usgs.gov`,
`tgftp.nws.noaa.gov` and `storage.googleapis.com` (GDELT's bucket) all answered and none redirected. The feeds added since
(`earthquake.usgs.gov`, `www.tsunami.gov`, `www.weather.gov`, `www.nhc.noaa.gov`) were checked the same day when
each was built, and name their hosts. So no call
lists a redirect target. A source that starts to redirect fails with a message naming where it was sent; the fix
is one host added to that call (`redirect_hosts=`). `tools/test_http.py` checks the rules offline.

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

### earthquakes: USGS earthquakes, PAGER level and ShakeMap

`dibwatch/feeds/earthquakes.py`, order 230, read every 5 minutes. Earthquakes in or near the United States are kept
in `earthquake_events` (one row per earthquake, refreshed in place) with the counties each is tied to, and the
distance, in `earthquake_event_counties`. `earthquakes.in_force()` returns the current rows with their counties.

Publisher: US Geological Survey, Earthquake Hazards Program. Its terms page,
`https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits`, read on 2026-12-20, says:
"USGS-authored or produced data and information are considered to be in the U.S. Public Domain" and "When using
information from USGS information products, publications, or websites, we ask that proper credit be given." No key
and no account. The feed's own page says of the past-week lists: "Updated every minute."

- `https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/4.5_week.geojson`: GeoJSON, every earthquake of
  magnitude 4.5 or more in the past seven days, worldwide (79 KB on the day). Each entry has the magnitude, place,
  position, depth, origin time, the PAGER alert level (`alert`), the ShakeMap's highest intensity (`mmi`), the ids
  the event has had and the list of products it has.
- `.../summary/significant_week.geojson`: the "significant" earthquakes of the week (3 KB). USGS counts an
  earthquake as significant by magnitude, felt reports and PAGER level, so this is how one under magnitude 4.5 with a
  PAGER level of yellow or higher arrives. That reading of "significant" comes from the field's description ("This
  value is determined on a number of factors, including: magnitude, maximum MMI, felt reports, and estimated impact")
  and was not tested: no such earthquake was in the list.
- `https://earthquake.usgs.gov/earthquakes/feed/v1.0/detail/<id>.geojson`: one event's page with all its products
  (60 to 120 KB). Read only to find the event's preferred ShakeMap, and only for an earthquake that is kept, lists a
  ShakeMap, and has changed at the source since the page was last read; at most 10 pages a pass, largest first.
- `https://earthquake.usgs.gov/pdl/products/<ShakeMap id>/contents/download/cont_mmi.json`: that ShakeMap's lines
  of equal intensity as GeoJSON (1 to 43 KB). Read once per ShakeMap. Its address is taken from the event page and
  is fetched only when it is on `earthquake.usgs.gov`.

A pass with nothing new is two requests.

Kept. An earthquake (explosions and quarry blasts are counted and left out) whose epicentre is inside a county's
shape, or within a reach of a county's outline that grows with magnitude: 30 km under magnitude 5.5, 60 km under 6.5,
150 km under 7.5, 300 km from 7.5. Everything else in the lists is counted as far from any county and not stored.
An earthquake is current while it is in the lists, which is seven days from its origin time; one USGS deletes or
revises to under 4.5 stops being current at the next pass, and its row stays.

Level. USGS's PAGER alert level as given: green, yellow, orange, red. PAGER is USGS's estimate of deaths and
losses; it comes some 20 to 30 minutes after a large earthquake and is revised. An earthquake of magnitude 6.5 or
more with no PAGER level yet is shown at yellow until PAGER says otherwise, and `level_basis` says so: that is our
reading, not the source's. Under 6.5 with no PAGER level there is no level.

Counties. Each stored tie says which rule made it in `basis`; `km` is always from the epicentre to the county's
centre, so for a large county it says how large the county is.
- The county the epicentre is in, from the county shapes (`feeds/_base.county_at`), or failing that the county whose
  outline is nearest within 25 km, which is how an epicentre just offshore is placed (the Manhattan Beach
  earthquake below is 5.1 km off the Los Angeles County outline).
- With a ShakeMap, every county whose shape meets the area where the ShakeMap estimates intensity VI or more. VI is
  "strong" shaking, where light damage begins. This is what the source itself gives, and it was checked live (below).
  The contour file holds lines, not areas, so the area is built with care: a line counts only when it is closed and
  holds the epicentre or a line of higher intensity, because a closed line can also ring a patch of lower intensity;
  a line cut by the map's edge is open and is not used. A shape meets the area when a corner of the shape is inside
  it or a corner of the area is inside the shape; an area that crosses a shape between corners without holding one is
  missed. When the ShakeMap shows no intensity VI anywhere, only the first rule applies.
- With no ShakeMap yet, or one whose VI line cannot be used: every county whose centre is within the reach above.
  This is a guess from magnitude alone and is replaced when the ShakeMap is read.
- The reach, the 25 km and the choice of intensity VI are starting values and have not been tested against past
  earthquakes.
- An earthquake kept and tied to no county (offshore, with strong shaking reaching no county) is stored and counted.
  One whose place names Guam, the Northern Mariana Islands or American Samoa is counted as unresolved and not
  stored: the `counties` table has none for them. A place written only as "Mariana Islands region" is not caught by
  that and counts as far.
- Without the county shapes file nothing is read: the pass raises and leaves the stored rows as they were.

Alerts. One per earthquake, id `earthquakes:<USGS event id>`, kind `earthquake`, raised at yellow or higher for a
county in the watch list; green and no level are stored and raise nothing. A change of PAGER level arrives as the
same alert. USGS can change an event's id when another network's solution becomes the preferred one; the list names
every id an event has had, and a row keeps the id it was first stored under. `effective` is the origin time and there
is no `expires`; the alert ends when the earthquake leaves the lists or falls under yellow. `geometry` is the area of
intensity VI or more when there is one. `detail` carries `origin_name` ("the M 5.0 epicentre"), `url` (the event's
page), `km` and `basis` per county, `home_county`, `tie_rule` (`shakemap` or `distance`), `reach_km`, `magnitude`,
`depth_km`, `raw_level`, `level_basis`, `max_intensity`, `felt`, `tsunami_flag`, `current_until` and
`counties_note`, a sentence saying how the counties are tied.

A failed pass. Either list failing, or answering with something that is not a list, raises and changes nothing. A
ShakeMap that cannot be read is a part failure: the earthquake keeps the ShakeMap it had, or is tied by distance,
`earthquakes:poll_warning` names it, and it is asked for again on the next pass.

Checked live on 2026-12-20 at 18:09 UTC with the generic client name; the service did not refuse it. The two lists
held 115 entries, 112 distinct events, all earthquakes. 1 was kept: M 5.7 in the Rat Islands, Alaska, 146 km deep
and 34 km off the outline of Aleutians West, PAGER green. Its ShakeMap tops out at intensity III, so it is tied to
no county. 110 were far from any county, among them four off Alaska (M 5.4, M 4.8 and two of M 4.6), 40 to 109 km
from the nearest outline against a reach of 30. 1 was unresolved: M 5.6, 244 km north of Saipan. Three entries were at
PAGER yellow, all abroad (Turkey, Japan, China). No alert was proposed. The first pass took 3.2 seconds and 4
requests (145 KB); the next took 2.1 seconds and 2 requests (81 KB).

Because the week held nothing under a county, the same code was also run live on the 24 earthquakes of
`significant_month.geojson`, a list the feed does not otherwise read: 13 were in or near the United States, and
their 13 event pages and 13 contour files were read in 26 seconds (27 requests, 1.5 MB). 12 were tied to a county
and 1, 33 km offshore of the Kenai Peninsula, to none. One ShakeMap had intensity VI or more: M 7.4, 295 km ESE of Attu Station, Alaska
(30 November), whose VI line is one closed line of 36 points that meets Aleutians West and no other county. The
other twelve top out under VI, and the eleven with an epicentre in or beside a county are tied to that county only: M 5.0 off Manhattan Beach, California
(28 November, highest intensity 5.87) to Los Angeles County, M 5.2 near Minto, Alaska to Yukon-Koyukuk, M 4.4 near
Silver Springs, Nevada to Lyon County. Every one of the 13 was PAGER green or had no level.

Not read:
- Earthquakes under magnitude 4.5 that are not "significant". They are in other lists (`2.5_week.geojson` held 402
  entries, 245 of them within 100 km of a county) and on the day none of those had a PAGER level above green.
- Tsunami warnings. The list's `tsunami` flag is kept as a flag and named in the headline. USGS says of it: "The
  existence or value of this flag does not indicate if a tsunami actually did or will exist." Warnings are NOAA's.
- The PAGER loss and exposure figures, felt reports ("Did You Feel It?"), aftershock forecasts, and the ShakeMap
  grid. The grid would give the intensity at any point and so at each site; it is 15 MB an event.
- Earthquakes in Guam, the Northern Mariana Islands and American Samoa are read and tied to nothing, for want of
  counties.

Tested on rewritten samples only: no earthquake in or near the United States was at PAGER yellow or higher on the
day, or in the month. So every alert is checked in `tools/test_earthquakes.py` on real entries with one field
rewritten, and the test says which: a PAGER level of yellow, a rise to orange and a fall back to green; magnitude
6.5 or more with no PAGER level; the tie by distance (a magnitude raised to 6.6 with no ShakeMap); a ShakeMap area
that reaches counties beyond the epicentre's own (the Manhattan Beach contour file with every value raised by 3.5,
which also gives a line cut by the map's edge and closed lines that are left out); an event whose id changes; a
ShakeMap that cannot be read; an earthquake that leaves the lists. The M 7.4's ShakeMap area and the county it
meets are real; an alert carrying that area is not, since PAGER gave it green.

`tools/test_earthquakes.py`: offline, 121 checks, on 9 of the week's 112 entries, the significant list whole, the
two entries from the month list, one explosion, three event pages cut down to their ShakeMap products, three contour
files and four county shapes under `tests/fixtures/earthquakes/` (93 KB). Distances were worked out apart from the
code. Run on Python 3.9 with DuckDB 1.4.5 and on Python 3.12 with DuckDB 1.5.6.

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

### cyclones: tropical cyclone forecasts from the National Hurricane Center

`dibwatch/feeds/cyclones.py`, order 240, read every 30 minutes. For each storm with advisories in force it reads the
forecast track, the cone and the wind radii of every new advisory, keeps each advisory, and ties the forecast to
counties, so an alert can say "Leon County, FL is inside the forecast cone; closest approach forecast 27 Sep 01:56Z,
85 kt" a day before the storm arrives. `cyclones.in_force()` returns the storms with a current forecast, each with
its newest advisory and its counties.

**No storm had a forecast when this was built (2026-12-20).** The list read `{"activeStorms": []}`. So the live path,
a new advisory arriving for a running storm, has not been seen, and a list entry for a storm near land has not been
seen. The forecast itself was read from past advisories, which the Center keeps at the addresses a live one has.

Publisher: NOAA, National Weather Service: the National Hurricane Center (Atlantic, East Pacific) and the Central
Pacific Hurricane Center, on one site. Its terms page, `https://www.nhc.noaa.gov/disclaimer.shtml`, read on
2026-12-20, says: "The information on government servers are in the public domain, unless specifically annotated
otherwise, and may be used freely by the public. This information shall not be modified in content and then presented
as offical government material." The same page says the server "is however not an official source for these
products". The metadata inside the forecast files adds: "Acknowledgement of the National Oceanic and Atmospheric
Administration, National Weather Service, National Centers for Environmental Prediction or the National Hurricane
Center would be appreciated in products derived from these data." No key and no account. This feed is a view of the
forecast for an analyst, not a way to receive a warning.

- `https://www.nhc.noaa.gov/CurrentStorms.json`: the storms with advisories now. Each entry has the storm's id
  (`al092024`: basin, number, year), name, kind (`TS`, `HU`, `PTC`), wind, pressure, position, and for each product
  the advisory number, the issue time in UTC and the address of its files. Read every pass; 24 bytes with no storm.
  The Center publishes a sample of it with four storms (`.../productexamples/NHC_JSON_Sample.json`, of 22 August
  2023), which is where the layout of an entry was read.
- `https://www.nhc.noaa.gov/gis/forecast/archive/<storm>_5day_<advisory>.zip` (`trackCone.zipFile` in the list):
  shapefiles, 28 to 45 KB. Read from it: the forecast points table (`_5day_pts.dbf`: each position's hour, latitude,
  longitude, maximum wind, gust, kind of storm) and the cone polygon (`_5day_pgn.shp`, 1,000 to 2,500 vertices). The
  same zip holds the track as a line and the coastal watch and warning lines, which are not read.
- `https://www.nhc.noaa.gov/gis/forecast/archive/<storm>_fcst_<advisory>.zip` (`forecastWindRadiiGIS.zipFile`):
  shapefiles, 28 to 106 KB. Read from it: the table of forecast wind radii (`_forecastradii.dbf`), one row per
  forecast time and wind speed (34, 50, 64 kt) with four distances in nautical miles, one per quadrant, and the times
  in UTC. The polygons beside the table are not read: the four distances say the same thing.

Both zips are fetched once per advisory, when the list names an advisory that is not held, at most six storms a pass
and none after two have failed. The addresses come from the list and are fetched only when they are https on
`www.nhc.noaa.gov`. A shapefile is read with the standard library (`read_dbf`, `read_shp`, `read_zip`); a file inside
a zip over 5 MB is not opened. A pass with nothing new is one request.

Why this source and not GDACS. A sister project reads cyclone forecasts from GDACS, which relays the Hurricane
Center's and other warning centres' forecasts for every basin, and its mechanism (per-advisory storage, closest
approach, the level by wind, the window of hours) is what is used here. The source is the Center itself, because for
storms that reach a US county it is simpler and better founded:

| | National Hurricane Center (checked here) | GDACS (as the sister project found it; not checked here) |
| --- | --- | --- |
| Cone | the Center's own | GDACS's own, drawn round the relayed track |
| Wind radii | four distances per wind speed, one per quadrant | a circle at the largest of the four |
| Requests for a new advisory | 2, 55 to 150 KB together | 3, 260 to 670 KB together, on a service that now and then answers HTTP 400 when its database is busy |
| Terms | public domain, quoted above | not read for this feed |
| Basins | Atlantic, East Pacific, Central Pacific | every basin |
| Delay behind the warning centre | none: the Center's own files | not known |

The basins GDACS adds hold no US county: Guam, the Northern Mariana Islands and American Samoa have none in the
`counties` table. GDACS was reached once on the day (its list of cyclones answered in 0.7 seconds with two storms,
neither of them current) and nothing more of it was read.

Also checked at the Center and not used:
- `https://mapservices.weather.noaa.gov/tropical/rest/services/tropical/NHC_tropical_weather/MapServer`: NOAA's map
  service, 400 layers, with forecast points, track, cone and wind radii per storm slot (`AT1` and so on) as GeoJSON.
  Layers 6 and 8 (AT1 forecast points and cone) answered `{"type":"FeatureCollection","features":[]}`. With no storm
  there is nothing to check a parser against, and the service keeps no past advisory, so it could not be tested.
- The same products as KMZ (`.../storm_graphics/api/AL092024_010adv_CONE.kmz`, `_TRACK.kmz`). The track file gives
  its times as local time in words ("400 PM CDT Wed Sep 25 2024"); the shapefile tables give hours in UTC.

Kept. Every storm in the list is stored (`cyclone_storms`); the Center lists the three basins from which a storm
reaches a US county. An entry whose id is not `al`, `ep` or `cp` is counted as unresolved and not stored. A storm
listed with no forecast files (its last advisory) is stored without a forecast. Every advisory read is kept for good
(`cyclone_advisories`, `cyclone_points`, `cyclone_advisory_counties`), so two forecasts can be compared;
`detail.shift` says how far the forecast moved since the advisory before. A storm has a current forecast while the
list names forecast files for it and its newest advisory held is under 24 hours old.

Times. The forecast counts from a fixed hour (00, 06, 12, 18 UTC) and the advisory is issued three hours later, so
the forecast positions are 9, 21, 33 ... hours after the issue time. An advisory between the six-hourly ones (`10A`)
carries a new position and the same forecast. The issue time is the list's; for a past advisory read by its address
it is the radii table's time at hour 0.

Counties. A county is tied by its centre, in one of three ways, and each stored tie says which in `tie` and in words
in `basis`:
- **cone**: the centre is inside the forecast cone. The cone is the Center's own. Its files say of it: "The cone
  represents the probable track of the center of a tropical cyclone ... the entire track of a tropical cyclone can be
  expected to remain within the cone roughly 60-70% of the time. It is important to note that the area affected by a
  tropical cyclone can extend well beyond the confines of the cone".
- **track**: the centre is outside the cone and the forecast track passes within 100 km of it. The cone is narrow in
  the first day, some 50 km either side at 12 hours, so the county a storm is about to cross can lie outside it: at
  Helene's advisory 14, six hours before the centre came ashore, Leon County (Tallahassee) was outside the cone and
  30 km from the track.
- **wind**: the centre is outside both and within a forecast 34, 50 or 64 kt wind radius: nearer a forecast position
  than the distance the Center gives for the quadrant the county lies in. Between two forecast positions (12 hours
  apart) the position and the radii are read hourly on a straight line, where both positions have that radius; where
  only one has it, it counts at that position alone. Reading between positions is ours, not the Center's: without it
  a fast storm's wind field steps over counties (Helene moved 520 km between two positions). The Center gives 64 kt
  radii to 48 hours ahead and the others to 72.
- For every tied county the closest approach of the forecast track to its centre is stored: the distance (`km`), the
  earliest time at that distance (`closest_time`) and the storm's forecast maximum wind then (`wind_kt`), read
  between the two forecast positions either side. A county inside the cone or near the track that is also within a
  radius has the radius in `area_kt` and in its basis.
- The test is on the centre only. A county the cone crosses without holding its centre is not tied by the cone.
- The cone is thinned before it is stored and tested, so that it can be an alert's `geometry`: a vertex is left out
  when it lies within 0.005 degrees (about half a kilometre) of the outline the others draw. Over the 74 past
  advisories read, the whole cones held 18,451 county centres and the thinned ones differed on 12.
- A storm near the 180th meridian is worked out in one unbroken frame of longitude round its position, and its cone
  and wind areas are stored in that frame (a longitude can pass -180). Tested on a made-up case only.

Level, per county. The three wind speeds are the Center's own classes; the 100 km and the hours are first settings
and are not tuned.

| Tied by | Level |
| --- | --- |
| cone or track | by the storm's forecast maximum wind at closest approach, because the centre may pass over: red at 64 kt or more (hurricane), orange at 50 to 63, yellow at 34 to 49 (tropical storm), none under 34 |
| wind | by the strongest radius over the centre: red 64 kt, orange 50, yellow 34 |
| cone or track, and within a radius | the higher of the two |

A county's level counts only while the forecast time it goes by (closest approach; for a tie by wind alone the first
hour a radius covers it) is within 72 hours ahead and no more than 12 hours past. A county further ahead is stored
and shown and raises nothing yet. The 12 hours bridge the wait for the next advisory. The wind for the cone and the
track is the storm's maximum, not the wind in the county, and every headline says so.

Alerts. One per storm, id `cyclones:<storm id>` (`cyclones:al092024`), kind `cyclone`, raised while the storm has a
current forecast and a county in the watch list is at yellow or higher inside the window. **The alert's level is the
highest among the watched counties, not the storm's highest anywhere** (`detail.advisory_level` keeps that). A later
advisory refreshes the same alert; the window reaching a county raises it with no new advisory; a forecast that moves
away lowers and then ends it. `effective` is the issue time of the first advisory of the unbroken run for which the
rule held; `expires` is the latest forecast time among the counties. `geometry` is the cone; `lon` and `lat` are the
storm's position at issue time; `severity` is the storm's kind and wind ("Hurricane, 75 kt"). The headline leads with
the county at the highest level, then the soonest, then the one with the most dollars. `detail` carries the storm
(`storm_id`, `origin_name`, `name`, `storm_type`, `status`, `basin`, `center`, `url`, `storm_wind_kt`,
`storm_gust_kt`), the advisory (`advisory`, `advisory_time`, `updated`, `max_forecast_kt`, `forecast_hours`,
`forecast_to`, `previous_advisory`, `shift`, `advisories_held`, `crosses_180`), per county `km`, `basis`, `tie`,
`closest_time`, `wind_kt`, `levels`, `area_kt` and `wind_time`, and `closest_approach` (the county the headline leads
with), `level_reason`, `advisory_level`, `by_level`, `counties_tied`, `watched_tied`, `watched_later` (watched
counties at a level further ahead than 72 hours), `lead_hours`, `past_hours`, `areas`, `hazard` and `counties_note`.
`cyclones.features()` and `cyclones.forecast_map()` give the cone, the forecast line, the positions and the wind
areas as GeoJSON for a map layer; nothing calls them yet.

The same storm from two feeds. The Weather Service's hurricane and tropical storm warnings for counties are what
`nws` reads, as alerts of kind `weather` (not seen: none was in force). The two are not merged: a storm can stand as
a `cyclone` alert, from the forecast, and as `weather` alerts, from the warnings. The warnings are the official word
for a county; the forecast is earlier and wider.

A failed pass. The list failing, or answering with something that is not a list of storms, raises and changes
nothing. An advisory whose files cannot be read, are not zips of shapefiles or are on another host is a part
failure: nothing of that advisory is stored, the storm keeps the advisory it had, `cyclones:poll_warning` names it,
and it is asked for again on the next pass.

Checked live on 2026-12-20 between 18:18 and 18:50 UTC with the generic client name; the site did not refuse it and
did not redirect. The list held no storm; a seed took 0.8 seconds and one request, and proposed no alert over 814
watched counties. 148 zips of 74 past advisories of six storms were fetched through the feed's own functions, one
request at a time at least a second apart (the first two answered in 0.1 and 1.0 seconds): Helene (2024, advisories 1 to 16 and
10A), Ian (2022, 8 to 25), Milton (2024, 1 to 21), Beryl (2024, 28 to 40), Hone (2024, Central Pacific, 8, 10, 12)
and Hilary (2023, East Pacific, 14, 16). All 74 built. Twelve were run against the seeded county list and are in
the test:

| Advisory | Counties tied (cone, track, wind) | Watched counties at a level inside the window | All-contract dollars in those |
| --- | --- | --- | --- |
| Helene 1, 23 Sep 2024 15:00, a 25 kt disturbance | 817 (802, 0, 15) | 8 yellow | $29.70B; Orange FL $21.79B and Hillsborough FL $6.99B, both by the 34 kt radius |
| Helene 6, 24 Sep 21:00, 45 kt | 570 (503, 0, 67) | 4 red, 12 orange, 57 yellow | $94.61B |
| Helene 10, 25 Sep 21:00, 75 kt | 548 (332, 2, 214) | 12 red, 16 orange, 82 yellow | $141.33B; largest Madison AL $28.82B (inside the cone at 45 kt, yellow), Orange FL $21.79B, Brevard FL $17.05B, Duval FL $8.57B, Hillsborough FL $6.99B (all by the 34 kt radius) |
| Helene 14, 26 Sep 21:00, 110 kt | 470 (179, 62, 229) | 16 red, 13 orange, 89 yellow | $115.32B |
| Helene 15, 27 Sep 03:00, 120 kt, about to come ashore | 464 (163, 73, 228) | 12 red, 24 orange, 72 yellow | $110.82B |
| Helene 16, 27 Sep 09:00, 60 kt over Georgia | 419 (132, 71, 216) | 13 orange, 83 yellow | $53.15B |
| Ian 23, 28 Sep 2022 11:00, 135 kt | 314 (278, 7, 29) | 8 red, 4 orange, 29 yellow | $80.87B; Orange FL and Brevard FL inside the cone, orange; Hillsborough FL red |
| Milton 19, 9 Oct 2024 21:00, 105 kt | 79 (7, 13, 59) | 12 red, 2 orange, 24 yellow | $79.26B; Orange FL, Brevard FL and Hillsborough FL inside the cone, red |
| Beryl 39, 8 Jul 2024 09:00, 70 kt at landfall | 373 (340, 25, 8) | 3 red, 7 orange, 2 yellow | $10.87B; Harris TX $7.22B, 45 km from the track, orange |
| Hone 10, 24 Aug 2024 21:00, 55 kt | 1 (0, 0, 1) | 1 yellow | $0.06B: Hawaii County, by the 34 kt radius |
| Hilary 14, 19 Aug 2023 21:00, 95 kt | 10 (3, 2, 5) | 1 orange, 7 yellow | $49.83B; San Diego CA $36.30B inside the cone, the track 2 km from its centre, orange |

Helene 10A is the twelfth, with the forecast of 10. With the second tier loaded, Helene's advisory 10 holds 51
second-tier sites inside the cone among its alerting counties ($9.27B in subawards, Huntsville $6.18B of it).

The rule against each advisory as it stood. Every advisory of four storms was run as of its own issue time, for the
watched county the centre went on to cross or pass beside. Where the centre came ashore is from the Center's public
advisories, fetched the same day: Helene's of 27 September 03:00, "very close to making landfall in the Florida Big
Bend"; Ian's of 28 September 18:00 and 21:00, the centre 40 km from Fort Myers and then 10 km east of Punta Gorda;
Milton's of 10 October 00:00, "close to making landfall along the coast of west-central Florida"; Beryl's of 8 July
09:00, "makes landfall near Matagorda Texas".

| Storm, county | Cone first over the county's centre | County's level first counted | Then |
| --- | --- | --- | --- |
| Helene 2024, Taylor FL | advisory 1, 23 Sep 15:00, 84 hours before the centre arrived | advisory 3, 24 Sep 03:00, 72 hours before, red | red at every advisory to 15 but one: at advisory 10 the track lay 120 km west and Taylor was orange by the 50 kt radius. Not tied at 16 |
| Ian 2022, Lee FL | advisory 18, 27 Sep 15:00, a little over a day before | advisory 11, 25 Sep 21:00, yellow by the 34 kt radius, about three days before; orange at 17; red from 18 | red to advisory 25. Until 27 September the forecast track ran to the north, toward Tampa, and Lee was 120 to 245 km from it |
| Milton 2024, Sarasota FL | advisory 1, 5 Oct 15:00, 105 hours before | advisory 6, 6 Oct 21:00, 75 hours before, red | red at every advisory to 20 |
| Beryl 2024, Matagorda TX | advisory 28, 5 Jul 15:00, at under 34 kt | advisory 30, 6 Jul 03:00, 54 hours before, orange | between orange and red five times in ten advisories, as the forecast wind at closest approach moved between 58 and 75 kt |

What this shows and does not:
- The lead is capped by the rule's own 72 hours. The cone was over Taylor and Sarasota a day earlier than that.
- These are the advisories' own issue times. A user has less: the files appear some minutes after the issue time
  (not measured, with no storm running) and the list is read every 30 minutes.
- Four cases, all storms that came. Nothing here counts how often a county is at red for a storm that turns away.
- The level moves when a forecast wind crosses 50 or 64 kt between advisories, and each move is a "raised" or a
  "lowered" in the alert's history (Beryl). It also moves when the track shifts a county out of the cone (Helene 10).
- The wind field of a large storm is wide and so is a five-day cone. Helene's advisory 10 counted $141B of contracts
  in 110 watched counties, 82 of them at yellow: Orange County, Florida, 360 km from the track, by the 34 kt radius,
  and Madison County, Alabama, inside the cone at 45 kt. The dollars are whole counties', as for every alert.

Not read:
- The coastal watch and warning lines in the same zip, storm surge products, wind speed probabilities, the
  arrival-time graphics, the advisory text, and the outlook areas for storms that have not formed.
- Storms of the West Pacific and other basins, which the Center does not list. Counties for Guam, the Northern
  Mariana Islands, American Samoa and the Virgin Islands: the `counties` table has none, so a cone over the Virgin
  Islands ties nothing and is not counted as unresolved.
- Past positions of the storm (the best track).
- Rain and inland flooding, which the forecast track does not describe. Helene's worst damage inland was from rain.

Not verified:
- A list entry during a real storm near land, and whether its `trackCone.zipFile` is the archive address (it is in the
  Center's sample).
- How long after the issue time the files appear, and whether the list names an advisory before its files are there.
  If it does, the pass records a part failure and asks again 30 minutes later.
- The kind words in a live list beyond `TD`, `TS` and `PTC` (the sample's). The files use `HU`, `MH`, `TS`, `TD`,
  `STS`, `STD`, `PC`.
- A position's status is the files' own word and is not always right: a forecast position after the storm has left
  the tropics reads "Post-Tropical Cyclone" in one column and "Subtropical Storm" in another (the first is kept), and
  a potential tropical cyclone's first position reads "Post-Tropical Cyclone" (the storm's title is used instead).
- A cone in more than one part, a storm across the 180th meridian, and a Central Pacific list entry.

Tested on rewritten samples only, and `tools/test_cyclones.py` says where: every list with a storm in it (the list
holds only the present, so the Center's sample entry for Tropical Storm Franklin is rewritten to name each storm,
advisory, issue time and files); two storms in one list; a forecast across the 180th meridian (Hone's moved 25.5
degrees west); a file that fails, is not a zip or is on another host; radii read between positions, on a made-up
track of two positions. The advisories themselves are real: Helene's advisory 10 is read from the Center's own bytes
(the two zips with the files the feed does not read taken out), and eleven more are saved as the feed's reader gave
them (the tables' columns it reads, and the cone thinned) and are put back into zips by the test.

`tools/test_cyclones.py`: offline, 134 checks, on 15 files under `tests/fixtures/cyclones/` (99 KB), with a made-up
database of 22 counties at their real centres. Which centres each cone holds was worked out apart from the code on
the Center's whole cones with a winding-number test, the distances with the spherical law of cosines, and the
closest approach by walking the track minute by minute (it agrees to 0.1 km, and in time to 2 minutes within 100 km
of the track and 15 minutes at 500 km). Run on Python 3.9 with DuckDB 1.4.5 and on Python 3.12 with DuckDB 1.5.6.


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
