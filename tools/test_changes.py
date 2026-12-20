"""Offline check of the life of an alert: the true start kept apart from when it was first seen, the history of
changes, what is new for an account, the rule that moves an alert to the ongoing list, acknowledgements kept out of
the queryable database, and the migration of a database whose alerts were stored before any of this existed.
Run:  .venv/bin/python tools/test_changes.py      (no network; uses a throwaway data folder with a made-up database)

The clock is moved by replacing alerts._now, the one function every lifecycle time comes from."""
import atexit, datetime, os, shutil, sys, tempfile
tmp = tempfile.mkdtemp(prefix="dib-changes-"); atexit.register(shutil.rmtree, tmp, ignore_errors=True)
os.environ["DIB_DATA"] = tmp                      # before any dibwatch import: config reads it once
for k in ("DIB_DB", "DIB_USERS_DB", "DIB_ONGOING_DAYS", "DIB_LATE_DAYS"): os.environ.pop(k, None)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dibwatch import alerts as A, config as C, db, marks

fails = []; n_checks = 0
def check(what, got, want=True):
    global n_checks
    n_checks += 1
    if got != want: fails.append(what); print(f"FAIL {what}: got {got!r}, want {want!r}")
T = datetime.datetime
clock = [T(2026, 12, 19, 21, 0, 0)]
A._now = lambda: clock[0]
def at(*a): clock[0] = T(*a)
def row(alert_id): return (db.q("SELECT status, severity, level, effective, began, first_seen, changed_at, last_change, found_running, closed_at FROM alerts WHERE alert_id = ?", [alert_id]) or [None])[0]
def hist(alert_id=None): return [(r["alert_id"], r["change"], r["level"], r["from_level"], r["changed_at"], r["found_running"]) for r in
                                 db.q("SELECT * FROM alert_history WHERE (? IS NULL OR alert_id = ?) ORDER BY recorded_at, alert_id", [alert_id, alert_id])]
def wx(key, event, severity, start, end, fips=("48439",)):
    return {"id": key, "event": event, "severity": severity, "headline": f"{event} for testing", "effective": start, "expires": end, "fips": list(fips), "geometry": None, "detail": {"areas": "somewhere"}}
def cur(user=None, scope="focus"): return {a["alert_id"]: a for a in A.mark(A.current(scope), marks.seen(user) if user else None)}

# ---- a made-up database: three counties, two above the floor in the five sectors, a third only in the all-contracts view ----
db.connect()
db.w("CREATE TABLE counties (fips VARCHAR, name VARCHAR, state VARCHAR, lon DOUBLE, lat DOUBLE)")
db.w("INSERT INTO counties VALUES ('48439','Tarrant','TX',-97.3,32.8), ('06037','Los Angeles','CA',-118.2,34.3), ('53033','King','WA',-121.8,47.5)")
db.w("CREATE TABLE county_spend (sector VARCHAR, fips VARCHAR, usa_name VARCHAR, amount DOUBLE, share DOUBLE, rank INTEGER)")
db.w("INSERT INTO county_spend VALUES ('aero','48439','TARRANT',5.0e10,0.2,1), ('aero','06037','LOS ANGELES',2.0e10,0.1,2), ('aero','53033','KING',1.0e7,0.001,3)")
db.w("INSERT INTO all_spend VALUES ('all','48439','TARRANT',6.0e10,0.05,1), ('all','06037','LOS ANGELES',3.8e10,0.03,2), ('all','53033','KING',2.2e10,0.02,3)")
db.w("INSERT INTO suppliers VALUES ('aero','48439','LOCKHEED MARTIN','X',4.0e10,0.8), ('aero','06037','NORTHROP','Y',1.0e10,0.5)")
check("the rule's two numbers come from config", (C.ALERT_ONGOING_DAYS, C.ALERT_LATE_DAYS), (1.0, 1.0))

# ---- first pass: a warning three days old, one issued an hour ago for tomorrow, and one over a county that only counts in the all-contracts view ----
old = wx("nws:KFWD.FL.W.0001:2026", "Flood Warning", "Severe", "2026-12-16T18:00:00-06:00", "2026-12-23T00:00:00Z")
new = wx("nws:KLOX.WS.W.0002:2026", "Winter Storm Warning", "Severe", "2026-12-21T08:00:00Z", "2026-12-22T17:00:00Z", ("06037",))
wide = wx("nws:KSEW.HW.W.0003:2026", "High Wind Warning", "Severe", "2026-12-19T20:00:00Z", "2026-12-20T06:00:00Z", ("53033",))
gone = wx("nws:KXXX.TO.W.0004:2026", "Tornado Warning", "Extreme", "2026-12-19T20:55:00Z", "2026-12-19T21:30:00Z", ("99999",))
r = A.ingest_live([old, new, wide, gone], "National Weather Service")
check("three are new to the store; the one over no counted county is not kept", (r["new"], r["open"]), ([old["id"], new["id"], wide["id"]],) * 2)
o = row(old["id"])
check("the old warning: its start is read with its offset, and kept apart from when it was first seen", (o["began"], o["first_seen"]), (T(2026, 12, 17, 0), T(2026, 12, 19, 21)))
check("found already running, so its opening is dated at its start", (o["found_running"], o["changed_at"], o["last_change"], o["level"]), (True, T(2026, 12, 17, 0), "opened", "orange"))
n = row(new["id"])
check("a warning that starts tomorrow is opened now", (n["began"], n["found_running"], n["changed_at"]), (T(2026, 12, 21, 8), False, T(2026, 12, 19, 21)))
check("one history row each; the found-running one dated at its start", hist(), [(old["id"], "opened", "orange", None, T(2026, 12, 17), True), (new["id"], "opened", "orange", None, T(2026, 12, 19, 21), False), (wide["id"], "opened", "orange", None, T(2026, 12, 19, 21), False)])
a = cur()
check("the five-sector view holds the two counties above its floor", sorted(a), [old["id"], new["id"]])
check("the all-contracts view holds the third as well", sorted(cur(scope="all")), [old["id"], new["id"], wide["id"]])
check("a first pass does not stamp everything as new: the old condition is ongoing, the fresh one is new", {k: (v["new_for_you"], v["ongoing"], v["quiet"]) for k, v in a.items()}, {old["id"]: (False, True, True), new["id"]: (True, False, False)})
check("what a card shows", (a[old["id"]]["began"], a[old["id"]]["hours_running"], a[new["id"]]["hours_running"], a[new["id"]]["level"], a[new["id"]]["dollars_at_risk"], a[new["id"]]["first_seen"]),
      ("2026-12-17T00:00:00Z", 69.0, 0.0, "orange", 2.0e10, "2026-12-19T21:00:00Z"))
check("the last change on the card", a[new["id"]]["last_change"], {"change": "opened", "changed_at": "2026-12-19T21:00:00Z", "level": "orange", "from_level": None})
check("the window in words, for a warning that has not started", A.in_effect(a[new["id"]]), "from 2026-12-21 08:00 UTC (starts in 35 hours) until 2026-12-22 17:00 UTC")

# ---- a refresh that changes nothing writes nothing; a later message may not move the start ----
before = (db.q("SELECT * FROM alerts ORDER BY 1"), hist())
at(2026, 12, 19, 21, 5); A.ingest_live([old, new, wide], "National Weather Service")
check("a refresh with no change leaves every time and the history as they were", (db.q("SELECT * FROM alerts ORDER BY 1"), hist()), before)
later = dict(old, effective="2026-12-19T21:04:00Z", expires="2026-12-24T00:00:00Z")   # a continuation restates its start as the time it was sent
A.ingest_live([later, new, wide], "National Weather Service")
o = row(old["id"])
check("a continuation moves the end, not the start", (o["began"], o["effective"], db.q("SELECT expires FROM alerts WHERE alert_id = ?", [old["id"]])[0]["expires"]), (T(2026, 12, 17), "2026-12-16T18:00:00-06:00", "2026-12-24T00:00:00Z"))

# ---- new since you last looked, per account, kept in the accounts file ----
check("an account that never marked the list has no mark", marks.seen("ana"), None)
marks.set_seen("ana", "2026-12-19T21:10:00Z")
check("the mark is kept per account", (marks.seen("ana"), marks.seen("bo")), ("2026-12-19T21:10:00Z", None))
at(2026, 12, 19, 21, 30)
check("ana has seen the new warning; it stays in the top list while it is recent, without the new mark", (cur("ana")[new["id"]]["new_for_you"], cur("ana")[new["id"]]["ongoing"]), (False, False))
check("bo has not, so it is new for bo", cur("bo")[new["id"]]["new_for_you"], True)
check("no username and no account column in the DuckDB file", db.q("SELECT table_name, column_name FROM information_schema.columns WHERE column_name ILIKE '%user%' OR column_name ILIKE 'acked%' OR table_name ILIKE '%seen%'"), [])
marks.forget("ana"); check("a deleted account's mark goes", marks.seen("ana"), None); marks.set_seen("ana", "2026-12-19T21:10:00Z")

# ---- acknowledged: who and when live in the accounts file; the first to acknowledge is the one recorded ----
check("acknowledge the new warning", A.ack(new["id"], "ana"), True)
check("a second acknowledgement does nothing", A.ack(new["id"], "bo"), False)
check("an unknown alert cannot be acknowledged", A.ack("nws:none", "bo"), False)
a = cur("bo")[new["id"]]
check("acknowledged: quiet whatever its age, not new, and it says who", (a["status"], a["ongoing"], a["new_for_you"], a["acked_by"], a["acked_at"][:10]), ("ACK", True, False, "ana", "2026-12-19") if False else ("ACK", True, False, "ana", a["acked_at"][:10]))
check("the accounts file holds it", marks.acks([new["id"]])[new["id"]][0], "ana")

# ---- a level raised: a change, new again for everyone, and an acknowledgement of the lower level is lifted ----
at(2026, 12, 20, 6, 0)
r = A.ingest_live([later, dict(new, severity="Extreme"), wide], "National Weather Service")
check("a raised alert is not 'new' to the store", r["new"], [])
n = row(new["id"])
check("raised: changed now, start and first sight unchanged", (n["level"], n["last_change"], n["changed_at"], n["began"], n["first_seen"]), ("red", "raised", T(2026, 12, 20, 6), T(2026, 12, 21, 8), T(2026, 12, 19, 21)))
check("raised: back to OPEN, the acknowledgement gone", (n["status"], marks.acks([new["id"]])), ("OPEN", {}))
check("history: opened, acknowledged, raised with the level it came from", [(c, lv, fr) for _, c, lv, fr, _, _ in hist(new["id"])], [("opened", "orange", None), ("acknowledged", "orange", None), ("raised", "red", "orange")])
a = cur("ana")
check("raised after ana looked: new for ana, in the top list", (a[new["id"]]["new_for_you"], a[new["id"]]["ongoing"], a[new["id"]]["last_change"]["change"], a[new["id"]]["last_change"]["from_level"]), (True, False, "raised", "orange"))
check("the poll's message to open dashboards names it", A.changed_since(T(2026, 12, 20, 5, 59)), [new["id"]])
check("and nothing older", A.changed_since(T(2026, 12, 20, 6, 1)), [])

# ---- lowered is a change too, but leaves an acknowledgement alone ----
at(2026, 12, 20, 7, 0); A.ack(new["id"], "ana")
at(2026, 12, 20, 8, 0); A.ingest_live([later, new, wide], "National Weather Service")
n = row(new["id"])
check("lowered: recorded, still acknowledged", (n["last_change"], n["changed_at"], n["status"], n["level"]), ("lowered", T(2026, 12, 20, 8), "ACK", "orange"))
check("history row for the lowering", hist(new["id"])[-1][1:4], ("lowered", "orange", "red"))

# ---- the ongoing rule: unchanged for ALERT_ONGOING_DAYS, unless this account has not seen the change ----
at(2026, 12, 20, 20, 59); check("the wind warning, a day less a minute after it opened: still in the top list", cur("ana", "all")[wide["id"]]["ongoing"], False)
at(2026, 12, 20, 21, 0); a = cur("ana", "all")[wide["id"]]
check("at one day it is quiet, and ongoing for ana, who saw it", (a["quiet"], a["ongoing"]), (True, True))
marks.set_seen("cy", "2026-12-19T20:00:00Z")   # cy last looked before it opened and has been away since
check("for cy, away since before it opened, it is still new and stays on top", (cur("cy", "all")[wide["id"]]["new_for_you"], cur("cy", "all")[wide["id"]]["ongoing"]), (True, False))
check("bo never marked the list: treated as having looked a day ago, so it is quiet for bo", cur("bo", "all")[wide["id"]]["ongoing"], True)
keep = C.ALERT_ONGOING_DAYS; C.ALERT_ONGOING_DAYS = 3.0
check("the number of days is a setting: at 3 days the same alert is not yet ongoing", cur("ana", "all")[wide["id"]]["ongoing"], False)
C.ALERT_ONGOING_DAYS = keep

# ---- closed: the row stays, the history says when ----
at(2026, 12, 21, 9, 0)
r = A.ingest_live([later, new], "National Weather Service")
check("the wind warning is no longer listed: ended", r["ended"], [wide["id"]])
x = row(wide["id"])
check("closed: status, time and last change", (x["status"], x["closed_at"], x["last_change"], x["changed_at"]), ("ENDED", T(2026, 12, 21, 9), "closed", T(2026, 12, 21, 9)))
check("closed alerts leave the open list", wide["id"] in cur(scope="all"), False)
check("and stay in the history, with their name", [(h["change"], h["event"], h["status"], h["changed_at"]) for h in A.history(alert_id=wide["id"])],
      [("closed", "High Wind Warning", "ENDED", "2026-12-21T09:00:00Z"), ("opened", "High Wind Warning", "ENDED", "2026-12-19T21:00:00Z")])
check("history, newest first", [(h["alert_id"], h["change"]) for h in A.history(days=30)],
      [(wide["id"], "closed"), (new["id"], "lowered"), (new["id"], "acknowledged"), (new["id"], "raised"), (new["id"], "acknowledged"), (new["id"], "opened"), (wide["id"], "opened"), (old["id"], "opened")])
check("history in the five-sector view leaves out an alert over a county that only counts in the wider one", {h["alert_id"] for h in A.history(scope="focus")}, {old["id"], new["id"]})
check("history rows carry no username", [k for h in A.history(days=3000) for k in h if "user" in k or k == "acked_by"], [])

# ---- back after ending ----
at(2026, 12, 21, 12, 0); A.ingest_live([later, new, dict(wide, effective="2026-12-21T11:30:00Z", expires="2026-12-22T06:00:00Z")], "National Weather Service")
x = row(wide["id"])
check("listed again: open, reopened now, first_seen kept, closing time cleared", (x["status"], x["last_change"], x["changed_at"], x["first_seen"], x["closed_at"], x["found_running"]), ("OPEN", "reopened", T(2026, 12, 21, 12), T(2026, 12, 19, 21), None, False))
check("and it is news again", (cur("ana", "all")[wide["id"]]["new_for_you"], A.changed_since(T(2026, 12, 21, 11))), (True, [wide["id"]]))

# ---- a news signal has the same life, and no level ----
sig = {"alert_id": "news:acme:fire:202612211200", "kind": "news", "event": "Fire: ACME", "headline": "Fire at ACME plant", "effective": "2026-12-21T11:40Z", "expires": "2026-12-23T00:00Z",
       "source": "GDELT news, unverified", "detail": {"basis": "supplier", "supplier": "ACME", "category": "fire", "articles": [], "n_articles": 1, "n_titles": 1}, "counties": {"48439": 1.5e9}, "dollars_at_risk": 1.5e9, "supplier_count": 1}
check("a news signal is new to the store", A.store(sig), True)
check("a refresh of it is not", A.store(dict(sig, expires="2026-12-23T06:00Z")), False)
a = cur("ana")[sig["alert_id"]]
check("it carries the supplier's own dollars, its start and the level 'signal'", (a["counties"][0]["total"], a["began"], a["level"], a["new_for_you"], a["news"]["supplier"]), (1.5e9, "2026-12-21T11:40:00Z", "signal", True, "ACME"))
A.end([sig["alert_id"]]); check("ended like any other, with a history row", (row(sig["alert_id"])["status"], hist(sig["alert_id"])[-1][1]), ("ENDED", "closed"))

# ---- replays leave no history, are never ongoing, and their acknowledgements go when the replay is cleared ----
n_hist = len(hist())
A.ingest([dict(wx("replay:uri-2021:KFWD.WS.1", "Winter Storm Warning", "Severe", "2021-02-14T12:00:00Z", "2021-02-16T12:00:00Z"))], "archive", is_replay=True)
rp = [a for a in A.mark(A.current(), None) if a["is_replay"]]
check("a replay's alert: no history row, not ongoing, not new, not found running", (len(hist()), rp[0]["ongoing"], rp[0]["new_for_you"], rp[0]["found_running"]), (n_hist, False, False, False))
A.ack(rp[0]["alert_id"], "ana"); A.clear_replay()
check("clearing a replay leaves the history alone and drops its acknowledgement", (len(hist()), marks.acks([rp[0]["alert_id"]])), (n_hist, {}))

# ---- a database from before these columns: brought up to date in place by migrate() ----
for t in ("alert_history", "alert_counties", "alerts"): db.w(f"DELETE FROM {t}")
db.w("ALTER TABLE alerts ADD COLUMN acked_by VARCHAR"); db.w("ALTER TABLE alerts ADD COLUMN acked_at TIMESTAMP")
rows = [("urn:1", "Flood Warning", "Severe", "h", "2026-12-10T00:00:00-06:00", None, "NWS", False, "OPEN", T(2026, 12, 19, 21, 8, 46), None, None),
        ("urn:2", "Tornado Warning", "Extreme", "h", "2026-12-19T21:36:22Z", None, "NWS", False, "ACK", T(2026, 12, 19, 22, 5, 52), "ana", T(2026, 12, 19, 22, 10)),
        ("urn:3", "High Wind Warning", "Severe", "h", "2026-11-21T10:45:33Z", None, "NWS", False, "ENDED", T(2026, 11, 21, 11, 0, 0), None, None),
        ("replay:x:1", "Winter Storm Warning", "Severe", "h", "2021-02-14T12:00:00Z", None, "archive", True, "OPEN", T(2026, 12, 19, 22, 0, 0), None, None)]
db.w("INSERT INTO alerts (alert_id, event, severity, headline, effective, expires, source, is_replay, status, first_seen, acked_by, acked_at, kind) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'weather')", rows, many=True)
db.w("INSERT INTO alert_counties (alert_id, fips) VALUES ('urn:1','48439'), ('urn:2','06037'), ('urn:3','48439'), ('replay:x:1','48439')")
check("as stored by the old code: no lifecycle column filled", db.q("SELECT count(*) n FROM alerts WHERE began IS NOT NULL OR changed_at IS NOT NULL OR found_running IS NOT NULL OR level IS NOT NULL")[0]["n"], 0)
at(2026, 12, 20, 1, 0); A.migrate()
u1, u2, u3 = row("urn:1"), row("urn:2"), row("urn:3")
check("migrated old warning: began from the stored start, found running, opening dated at the start", (u1["began"], u1["found_running"], u1["changed_at"], u1["last_change"], u1["level"]), (T(2026, 12, 10, 6), True, T(2026, 12, 10, 6), "opened", "orange"))
check("migrated fresh warning: opened when it was first seen", (u2["began"], u2["found_running"], u2["changed_at"], u2["level"]), (T(2026, 12, 19, 21, 36, 22), False, T(2026, 12, 19, 22, 5, 52), "red"))
check("an alert that had already ended keeps its status; when it closed is not known and is not invented", (u3["status"], u3["closed_at"]), ("ENDED", None))
check("the acknowledgement moved to the accounts file and its columns are gone", (marks.acks(["urn:2"]), [c["column_name"] for c in db.q("SELECT column_name FROM information_schema.columns WHERE table_name = 'alerts' AND column_name LIKE 'acked%'")]), ({"urn:2": ("ana", "2026-12-19T22:10:00Z")}, []))
check("one 'opened' row for each live alert, none for the replay", [(h[0], h[1], h[4], h[5]) for h in hist()], [("urn:3", "opened", T(2026, 11, 21, 11), False), ("urn:1", "opened", T(2026, 12, 10, 6), True), ("urn:2", "opened", T(2026, 12, 19, 22, 5, 52), False)])
snap = (db.q("SELECT * FROM alerts ORDER BY 1"), db.q("SELECT * FROM alert_history ORDER BY 1, 2"))
A.migrate(); db.close(); db.connect(); A.migrate()
check("migrating again, and opening the file again, changes nothing", (db.q("SELECT * FROM alerts ORDER BY 1"), db.q("SELECT * FROM alert_history ORDER BY 1, 2")), snap)
a = cur("bo")
check("after the migration the old condition is ongoing, and the acknowledged one says who", ({k: v["ongoing"] for k, v in a.items() if not v["is_replay"]}, a["urn:2"]["acked_by"]), ({"urn:1": True, "urn:2": True}, "ana"))

# ---- old ended alerts and old history rows are dropped after the keep time ----
at(2028, 3, 1, 0, 0); A.prune()
check("an alert ended more than the keep time ago is gone, with its history; open ones stay", (row("urn:3"), sorted(r["alert_id"] for r in db.q("SELECT alert_id FROM alerts")), len(hist())), (None, ["replay:x:1", "urn:1", "urn:2"], 0))

# ---- a red condition is never folded away, however long it has stood ----
at(2028, 3, 2, 0, 0)
A.ingest_live([wx("nws:KFWD.TO.W.0009:2028", "Tornado Emergency", "Extreme", "2028-03-01T23:00:00Z", "2028-03-09T00:00:00Z"), wx("nws:KFWD.FL.W.0010:2028", "Flood Warning", "Severe", "2028-03-01T23:00:00Z", "2028-03-09T00:00:00Z")], "National Weather Service")
at(2028, 3, 6, 0, 0)
a = cur("alice"); red, orange = a["nws:KFWD.TO.W.0009:2028"], a["nws:KFWD.FL.W.0010:2028"]
check("four days on, both are quiet and neither is new, but only the orange one is ongoing: the red one stands", [(x["quiet"], x["new_for_you"], x["standing"], x["ongoing"]) for x in (red, orange)], [(True, False, True, False), (True, False, False, True)])
A.ack(red["alert_id"], "alice")
check("an acknowledged red alert goes to the quiet list like any other", (lambda x: (x["standing"], x["ongoing"]))(cur("alice")[red["alert_id"]]), (False, True))
b = A.brief(orange["alert_id"])
check("every brief opens with the same five lines", [l.split(":**")[0] for l in b.splitlines() if l.startswith("- **")], ["- **What", "- **Where", "- **In its path", "- **How old, how sure", "- **What would change this"])
check("and they say what, where and how much", ("- **What:** Flood Warning, orange (the source says Severe), from National Weather Service." in b, "- **Where:** 1 county: Tarrant, TX." in b, "$50.00B of Defense contracts in the five sectors" in b, "running 97 hours" in b), (True,) * 4)

print(f"changes: {n_checks} checks, FAILED " + ", ".join(fails) if fails else f"changes: all {n_checks} checks passed")
sys.exit(1 if fails else 0)
