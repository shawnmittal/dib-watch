"""Settings for the DIB-Watch prototype. Change sectors or the window here, then rerun the seed job."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
WEB = ROOT / "web"
DB_PATH = DATA / "dib.duckdb"
CAPTURES = DATA / "captures"
REPLAY = DATA / "replay"

# Each sector is a set of NAICS codes; a 4-digit code matches every 6-digit code under it.
SECTORS = [
    {"id": "aero", "naics": ["3364"], "label": "Aerospace products and parts", "short": "Aerospace"},
    {"id": "ships", "naics": ["3366"], "label": "Ship and boat building", "short": "Shipbuilding"},
    {"id": "vehicles", "naics": ["336992"], "label": "Military armored vehicles", "short": "Armored vehicles"},
    {"id": "munitions", "naics": ["332992", "332993", "332994"], "label": "Ammunition and ordnance", "short": "Munitions"},
    {"id": "semis", "naics": ["3344"], "label": "Semiconductors and electronic components", "short": "Semiconductors"},
]
WINDOW = ("2023-10-01", "2026-09-30")
WINDOW_LABEL = "FY2024 to FY2026"
TOP_N = 25                      # counties per sector whose suppliers are fetched during seeding
WEIGHTS = {"concentration": 0.60, "workforce": 0.20, "hazard": 0.20}
SPEND_FLOOR = 25_000_000        # a county needs this much monitored spend before an alert counts
POLL_SECONDS = 300
UA = "(dib-watch-prototype, no-contact)"

# Real past events offered by the replay button. Times are UTC; warnings come from the Iowa Environmental Mesonet archive.
REPLAY_EVENTS = [
    {"id": "uri-2021", "label": "Winter Storm Uri, Texas", "valid": "2021-02-15T12:00:00Z", "states": ["TX", "OK", "LA", "AR"]},
    {"id": "zeta-2020", "label": "Hurricane Zeta, Gulf Coast", "valid": "2020-10-28T22:00:00Z", "states": ["LA", "MS", "AL"]},
    {"id": "ian-2022", "label": "Hurricane Ian, Florida", "valid": "2022-09-28T20:00:00Z", "states": ["FL"]},
]

def load_env():
    f = ROOT / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1); os.environ.setdefault(k.strip(), v.strip())

STATE_FIPS = {"01": "AL", "02": "AK", "04": "AZ", "05": "AR", "06": "CA", "08": "CO", "09": "CT", "10": "DE", "11": "DC", "12": "FL", "13": "GA",
              "15": "HI", "16": "ID", "17": "IL", "18": "IN", "19": "IA", "20": "KS", "21": "KY", "22": "LA", "23": "ME", "24": "MD", "25": "MA",
              "26": "MI", "27": "MN", "28": "MS", "29": "MO", "30": "MT", "31": "NE", "32": "NV", "33": "NH", "34": "NJ", "35": "NM", "36": "NY",
              "37": "NC", "38": "ND", "39": "OH", "40": "OK", "41": "OR", "42": "PA", "44": "RI", "45": "SC", "46": "SD", "47": "TN", "48": "TX",
              "49": "UT", "50": "VT", "51": "VA", "53": "WA", "54": "WV", "55": "WI", "56": "WY", "72": "PR"}
STATE_ABBR = {v: k for k, v in STATE_FIPS.items()}
