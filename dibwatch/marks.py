"""Who acknowledged which alert, and when each account last looked at the alert list.

Both are kept in the accounts file (data/users.sqlite), not in the DuckDB file: they are keyed by username, and
usernames stay out of reach of model-written queries. A query can see that an alert is acknowledged (its status) but
never by whom."""
import threading
from . import auth

SCHEMA = """
CREATE TABLE IF NOT EXISTS acks (item TEXT PRIMARY KEY, username TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS alert_seen (username TEXT PRIMARY KEY, at TEXT NOT NULL);
"""
_ready, _lock = set(), threading.Lock()

def _init():
    path = str(auth.C.USERS_DB)
    if path in _ready: return
    with _lock:
        auth.C.USERS_DB.parent.mkdir(parents=True, exist_ok=True)
        with auth.con() as c: c.executescript(SCHEMA)
        _ready.add(path)

# ---------- acknowledgements ----------
def ack(item, username, at):
    """Record the first acknowledgement of an alert. False when someone already holds it."""
    _init()
    with auth.con() as c: return c.execute("INSERT OR IGNORE INTO acks VALUES (?, ?, ?)", [item, username, at]).rowcount == 1

def acks(items=None):
    """{alert id: (username, time)} for the ids given, or for all of them."""
    _init()
    want = None if items is None else set(items)
    return {r["item"]: (r["username"], r["at"]) for r in auth.rows("SELECT item, username, at FROM acks") if want is None or r["item"] in want}

def unack(items):
    """Forget acknowledgements: the alert came back after ending, its level was raised, or it was a replay that was cleared."""
    items = list(items)
    if not items: return
    _init()
    with auth.con() as c: c.executemany("DELETE FROM acks WHERE item = ?", [(i,) for i in items])

# ---------- last looked ----------
def seen(username):
    """The time this account last marked the alert list as seen ('2026-12-19T21:08:46Z'), or None if it never has."""
    _init()
    r = auth.rows("SELECT at FROM alert_seen WHERE username = ?", [username])
    return r[0]["at"] if r else None

def set_seen(username, at):
    _init()
    auth.run("INSERT INTO alert_seen VALUES (?, ?) ON CONFLICT (username) DO UPDATE SET at = excluded.at", [username, at])
    return at

def forget(username):
    """An account was deleted: drop its mark. Its acknowledgements stay, as the audit log's rows do."""
    _init()
    auth.run("DELETE FROM alert_seen WHERE username = ?", [username])
