"""What the feed modules share: one form for times, and keeping raw responses. Not a feed (the underscore keeps it out of the list)."""
import datetime, gzip
from .. import config as C

def utc(text):
    """Any ISO time a source sends ('2026-12-20T03:50:00+10:00', '2026-12-18 20:19:40', '...Z') as 'YYYY-MM-DDTHH:MM:SSZ' in UTC.
    A time with no offset is taken as UTC. None for nothing or nonsense."""
    if not text: return None
    t = str(text).strip().replace("Z", "+00:00").replace("-00:00", "+00:00")
    try: d = datetime.datetime.fromisoformat(t)
    except ValueError: return None
    if d.tzinfo is not None: d = d.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")

def capture(feed, tag, raw, suffix="json", keep=500):
    """Keep one raw response as it came under captures/<feed>/, and drop the oldest beyond `keep` for that tag."""
    d = C.CAPTURES / feed; d.mkdir(parents=True, exist_ok=True)
    with gzip.open(d / f"{C.utcnow().strftime('%Y%m%dT%H%M%SZ')}-{tag}.{suffix}.gz", "wb") as f: f.write(raw if isinstance(raw, bytes) else str(raw or "").encode())
    for old in sorted(d.glob(f"*-{tag}.{suffix}.gz"))[:-keep]: old.unlink()
