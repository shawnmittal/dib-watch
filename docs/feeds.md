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
   and centre (`lon`, `lat`); `config.STATE_FIPS` and `config.STATE_ABBR` turn state codes. Turn a point or an area
   into counties with `geo.inside()` on the county centres, or `geo.km()` for a distance.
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
