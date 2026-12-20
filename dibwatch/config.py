"""Settings for the DIB-Watch prototype. Change sectors or the window here, then rerun the seed job."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"

def load_env():
    """Read the settings file into the environment. A variable the process was started with wins over the file.

    This runs once, just below, when this module is first imported: before any setting in this file is worked out, and
    before any other module of the package reads the environment (the package imports this one first). So a setting
    in the file takes effect whichever way the code is started: the server, the seed job, the account command line.
    The file is ROOT/.env, or the one DIB_ENV_FILE names (a path that does not exist reads nothing).

    One KEY=value to a line, read the way systemd reads an EnvironmentFile, so the same file can be given to the
    service unit: a line that starts with # or ; is a comment, spaces round the key and the value go, and one pair of
    matching quotes round the whole value goes. Text after the value is part of it: there are no comments at the end of
    a line. The one setting this cannot reach is FORWARDED_ALLOW_IPS, which uvicorn reads before it imports the app; it
    has to be in the process's own environment (deploy/dib-watch.service gives the unit this file for that reason)."""
    f = Path(os.environ.get("DIB_ENV_FILE") or ROOT / ".env")
    try: lines = f.read_text(encoding="utf-8").splitlines()
    except OSError: return
    for line in lines:
        line = line.strip()
        if not line or line[0] in "#;" or "=" not in line: continue
        k, v = line.split("=", 1); k, v = k.strip(), v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'": v = v[1:-1]
        if k: os.environ.setdefault(k, v)
load_env()   # before anything below reads the environment

# Everything the app writes sits under DATA. DIB_DATA moves it out of the code folder, which is how the container image
# works: the code is read-only and DIB_DATA is a mounted volume.
DATA = Path(os.environ.get("DIB_DATA") or ROOT / "data")
DB_PATH = Path(os.environ.get("DIB_DB") or DATA / "dib.duckdb")   # DIB_DB points a test run at a copy
USERS_DB = Path(os.environ.get("DIB_USERS_DB") or DATA / "users.sqlite")   # accounts, sessions and the audit log; kept out of the DuckDB file so no model-written query can read it
CAPTURES = DATA / "captures"
CACHE = DATA / "cache"                       # downloads worth keeping between seed runs
FIXTURES = ROOT / "tests" / "fixtures"       # saved responses the offline tests read
GEO = DATA / "geo" if os.environ.get("DIB_DATA") else WEB / "data"   # county and state shapes written by the seed job, served at /static/data
REPLAY = ROOT / "data" / "replay"                                    # replay files ship with the code

# Each sector is a set of NAICS codes; a 4-digit code matches every 6-digit code under it.
SECTORS = [
    {"id": "aero", "naics": ["3364"], "label": "Aerospace products and parts", "short": "Aerospace"},
    {"id": "ships", "naics": ["3366"], "label": "Ship and boat building", "short": "Shipbuilding"},
    {"id": "vehicles", "naics": ["336992"], "label": "Military armored vehicles", "short": "Armored vehicles"},
    {"id": "munitions", "naics": ["332992", "332993", "332994"], "label": "Ammunition and ordnance", "short": "Munitions"},
    {"id": "semis", "naics": ["3344"], "label": "Semiconductors and electronic components", "short": "Semiconductors"},
]
# The whole base: every DoD prime contract whatever the industry. It already contains the five sectors, so it is held
# in its own tables (all_spend, all_scores, all_suppliers, all_awards) and is never added to them.
ALL = {"id": "all", "naics": [], "label": "All Defense prime contracts, every industry", "short": "All DIB", "full_at": 0.05}
VIEWS = [ALL] + SECTORS
FULL_AT = 0.20                  # the concentration score reaches 100 when a county holds this share of a view's national spend; a view can set its own
WINDOW = ("2023-10-01", "2026-09-30")
WINDOW_LABEL = "FY2024 to FY2026"
TOP_N = 25                      # counties per view whose suppliers are fetched during seeding
WEIGHTS = {"concentration": 0.60, "workforce": 0.20, "hazard": 0.20}
SPEND_FLOOR = 25_000_000        # a county needs this much spend (the five sectors added up, or all contracts in the All DIB view) before a warning counts
POLL_SECONDS = 300
UA = "(dib-watch-prototype, no-contact)"

# Alerts are shown by change, not by condition (dibwatch/alerts.py, "the life of an alert").
# ALERT_ONGOING_DAYS: an open alert whose last change (opened, back after ending, level raised or lowered) is this many
#   days old or more is an ongoing condition: it moves to the quiet list until it changes again.
# ALERT_LATE_DAYS: an alert the system first sees more than this many days after the condition began was already
#   running, so its opening is dated at the condition's own start, not at the time it was first seen. A new install,
#   or a restart after a long stop, then does not present old conditions as news. Never shorter than ALERT_ONGOING_DAYS.
ALERT_ONGOING_DAYS = float(os.environ.get("DIB_ONGOING_DAYS") or 1)
ALERT_LATE_DAYS = max(float(os.environ.get("DIB_LATE_DAYS") or 1), ALERT_ONGOING_DAYS)
HISTORY_KEEP_DAYS = 400         # rows of alert_history older than this are dropped, with the ended alerts they belong to

# Real past events offered by the replay button. Times are UTC; warnings come from the Iowa Environmental Mesonet archive.
REPLAY_EVENTS = [
    {"id": "uri-2021", "label": "Winter Storm Uri, Texas", "valid": "2021-02-15T12:00:00Z", "states": ["TX", "OK", "LA", "AR"]},
    {"id": "zeta-2020", "label": "Hurricane Zeta, Gulf Coast", "valid": "2020-10-28T22:00:00Z", "states": ["LA", "MS", "AL"]},
    {"id": "ian-2022", "label": "Hurricane Ian, Florida", "valid": "2022-09-28T20:00:00Z", "states": ["FL"]},
    # A news replay: the headlines GDELT published in the hours up to "valid", run through dibwatch/news.py.
    {"id": "blast-2025", "kind": "news", "label": "Explosives plant blast, Tennessee", "valid": "2025-10-10T18:00:00Z", "hours": 4},
]

# News signals: the GDELT Project publishes a file of the news articles it has read every 15 minutes. See dibwatch/news.py.
# The files live in a public Google Cloud Storage bucket. Reading the bucket directly is used here because GDELT's own
# host name (data.gdeltproject.org) can go on answering "not found" for a file for an hour after it has been published.
NEWS_URL = "https://storage.googleapis.com/data.gdeltproject.org/gdeltv2/"
NEWS_MAX_BYTES = 60_000_000      # a 15-minute file is about 5 MB zipped and 25 MB unzipped; anything far larger is refused
NEWS_NAMES = ROOT / "dibwatch" / "news_names.json"
NEWS_POLL_SECONDS = 300
NEWS_BACKFILL_HOURS = int(os.environ.get("DIB_NEWS_BACKFILL_HOURS", 24))   # how far back to read after a start or an outage
NEWS_TTL_HOURS = 36             # a signal clears this long after its last article
NEWS_KEEP_DAYS = 8              # stored headlines older than this are dropped
NEWS_SPIKE_HOURS = 3            # county rule: distinct incident headlines located in one county inside this window ...
NEWS_SPIKE_MIN = 15             # ... at least this many ...
NEWS_SPIKE_TIMES = 4            # ... and this many times what is usual for that county
NEWS_SKIP_COUNTIES = {"11001"}  # national stories get pinned to Washington DC, so the county rule leaves it out

def utcnow():
    """The time now as a plain UTC value, which is how every time in the database is kept."""
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)

STATE_FIPS = {"01": "AL", "02": "AK", "04": "AZ", "05": "AR", "06": "CA", "08": "CO", "09": "CT", "10": "DE", "11": "DC", "12": "FL", "13": "GA",
              "15": "HI", "16": "ID", "17": "IL", "18": "IN", "19": "IA", "20": "KS", "21": "KY", "22": "LA", "23": "ME", "24": "MD", "25": "MA",
              "26": "MI", "27": "MN", "28": "MS", "29": "MO", "30": "MT", "31": "NE", "32": "NV", "33": "NH", "34": "NJ", "35": "NM", "36": "NY",
              "37": "NC", "38": "ND", "39": "OH", "40": "OK", "41": "OR", "42": "PA", "44": "RI", "45": "SC", "46": "SD", "47": "TN", "48": "TX",
              "49": "UT", "50": "VT", "51": "VA", "53": "WA", "54": "WV", "55": "WI", "56": "WY", "72": "PR"}
STATE_ABBR = {v: k for k, v in STATE_FIPS.items()}
