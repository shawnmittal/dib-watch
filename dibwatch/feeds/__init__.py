"""Live feeds and later data sources. Each module in this folder is one feed and is found by name; nothing else lists them.

A feed module defines:
    NAME     the feed's name, same as the file name
    LABEL    what the dashboard calls it; NOTE, one sentence on what it is
    ORDER    an integer; lower runs first in a seed and is listed first (signals 200-299, second-tier data 300-399)
and may define:
    seed()            pull the source once and write the feed's tables; returns a short summary string
    poll()            one pass of a live feed, called by the app every POLL_SECONDS; returns the ids of new items
    evaluate(watch)   the alerts in force by this feed, as records for alerts.evaluate_feed(); ALERT_KIND names their kind
    SEED_DEFAULT      False for a feed the plain seed job leaves out (it is slow, or optional); it is run by name
    refresh()         what the server's scheduler runs in place of seed() (dibwatch/runs.py): a cheaper check that
                      raises Unchanged when the source has not changed, so nothing is parsed or written again
    ABOUT             what the feed is, for the feed page: title, publisher, pages, terms, what it ties to, the alerts
                      it can raise, and for a feed that is not polled its refresh interval (every) or the feeds it
                      follows (after). dibwatch/runs.py lists every key.

The older sources (USAspending county totals, Data Commons, FEMA, GDELT news) are still in dibwatch/seed.py and
dibwatch/news.py. See docs/feeds.md for the rules every feed follows."""
import importlib, pkgutil

class Unchanged(Exception):
    """Raised by a feed's refresh() when the source has not changed since the last run: the run is recorded as
    'unchanged' and nothing is written. The message says how that was known."""

def discover():
    """Feed modules sorted by ORDER."""
    mods = [importlib.import_module(f"{__name__}.{m.name}") for m in pkgutil.iter_modules(__path__) if not m.name.startswith("_")]
    return sorted((m for m in mods if hasattr(m, "NAME")), key=lambda m: (getattr(m, "ORDER", 500), m.__name__))
