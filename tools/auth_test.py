"""Sign-in and permission test against a running server that still has its first admin's one-time password.

It creates two accounts (t-viewer, t-analyst), walks every rule it can reach over HTTP, and deletes them again. It
changes the admin's password to the value of DIB_TEST_NEW_PASSWORD, starts and clears a replay, and leaves five
failed sign-ins for a made-up username in the audit log, so point it at a test instance, not one people are using.

Usage:  DIB_URL=http://127.0.0.1:8611 DIB_TEST_ADMIN=admin DIB_TEST_PASSWORD=<one-time> DIB_TEST_NEW_PASSWORD=<new> python tools/auth_test.py
If the admin's password was already changed, give the current one in both variables.
To test the idle limit, start the server with a short one (DIB_SESSION_IDLE_HOURS=0.025 is 90 seconds; a session
notes activity at most once a minute, so not shorter) and give the same number of seconds here as
DIB_TEST_IDLE_SECONDS. That part takes that long to run and is skipped without it.
"""
import http.cookiejar, json, os, secrets, sys, threading, time, urllib.error, urllib.request

B = os.environ.get("DIB_URL", "http://127.0.0.1:8611")
ADMIN, PW, NEW = os.environ.get("DIB_TEST_ADMIN", "admin"), os.environ["DIB_TEST_PASSWORD"], os.environ["DIB_TEST_NEW_PASSWORD"]
bad = 0

class Browser:
    """One browser profile: its own cookies and CSRF token."""
    def __init__(self):
        self.jar = http.cookiejar.CookieJar(); self.csrf = ""
        self.open = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar)).open
    def call(self, method, path, body=None, headers=None, token=True):
        h = {"Content-Type": "application/json"} if body is not None else {}
        if token and method != "GET": h["X-CSRF-Token"] = self.csrf
        h.update(headers or {})
        data = body if isinstance(body, bytes) else None if body is None else json.dumps(body).encode()
        try:
            with self.open(urllib.request.Request(B + path, data, h, method=method), timeout=120) as r: status, raw, head = r.status, r.read(), r.headers
        except urllib.error.HTTPError as e: status, raw, head = e.code, e.read(), e.headers
        try: out = json.loads(raw)
        except ValueError: out = raw.decode(errors="replace")
        return status, out, head
    def sign_in(self, username, password, new=None):
        s, d, h = self.call("POST", "/api/login", {"username": username, "password": password})
        if s == 200:
            self.csrf = d["csrf"]
            if d["must_change"] and new: assert self.call("POST", "/api/password", {"current": password, "new": new})[0] == 200
        return s, d, h

def check(label, got, want, any_of=False):
    global bad
    ok = got in want if any_of else got == want
    bad += not ok; print(f"{'ok  ' if ok else 'FAIL'} {label}" + ("" if ok else f": got {got!r}, wanted {want!r}"))

anon = Browser()
print("-- without a session")
for path in ("/api/meta", "/api/alerts", "/api/alerts/history", "/api/sector/all", "/api/county/28059", "/api/search?q=boeing", "/api/ask/status", "/api/brief/x", "/api/stream", "/api/users", "/api/audit", "/api/me"):
    check(f"GET {path} refused", anon.call("GET", path)[0], 401)
for method, path in (("POST", "/api/ask"), ("POST", "/api/alerts/x/ack"), ("POST", "/api/alerts/seen"), ("POST", "/api/replay/zeta-2020"), ("DELETE", "/api/replay"), ("POST", "/api/users"), ("PUT", "/api/prefs"), ("POST", "/api/logout"), ("POST", "/api/password")):
    check(f"{method} {path} refused", anon.call(method, path, {})[0], (401, 403), any_of=True)
for path in ("/", "/login", "/admin", "/healthz", "/readyz", "/static/app.js"): check(f"GET {path} is public", anon.call("GET", path)[0], 200)
for path in ("/docs", "/redoc", "/openapi.json", "/static/../dibwatch/auth.py", "/static/data/../../users.sqlite", "/static/%2e%2e/.env"): check(f"GET {path} is not served", anon.call("GET", path)[0], 404)
s, d, h = anon.call("GET", "/")
for name in ("Content-Security-Policy", "X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy"): check(f"header {name} set", bool(h.get(name)), True)
check("no inline script allowed by the policy", "script-src 'self'" in (h.get("Content-Security-Policy") or ""), True)
check("API answers are not cached", anon.call("GET", "/api/me")[2].get("Cache-Control"), "no-store")
check("oversized request refused", anon.call("POST", "/api/login", b"{" + b" " * 70000 + b"}", {"Content-Type": "application/json"})[0], 413)
check("sign-in from another site refused", anon.call("POST", "/api/login", {"username": ADMIN, "password": PW}, {"Origin": "https://evil.example"})[0], 403)
for origin in ("null", "evil.example", "file://", "https://"): check(f"sign-in with Origin '{origin}' refused", anon.call("POST", "/api/login", {"username": ADMIN, "password": PW}, {"Origin": origin})[0], 403)
check("a refused request carries the security headers too", bool(anon.call("POST", "/api/login", b"{" + b" " * 70000 + b"}", {"Content-Type": "application/json"})[2].get("Content-Security-Policy")), True)
check("wrong password refused", anon.call("POST", "/api/login", {"username": ADMIN, "password": "not-the-password"})[0], 401)
check("unknown user refused the same way", anon.call("POST", "/api/login", {"username": "nobody-here", "password": "not-the-password"})[0], 401)

print("-- admin")
admin = Browser(); s, me, h = admin.sign_in(ADMIN, PW)
check("admin signs in", s, 200)
cookie = h.get("Set-Cookie", "")
check("cookie is HttpOnly and SameSite=Strict", "httponly" in cookie.lower() and "samesite=strict" in cookie.lower(), True)
if me.get("must_change"):
    check("one-time password: data is refused until it is changed", admin.call("GET", "/api/meta")[0], 403)
    check("weak new password refused", admin.call("POST", "/api/password", {"current": PW, "new": "short"})[0], 400)
    check("new password containing the username refused", admin.call("POST", "/api/password", {"current": PW, "new": f"xx-{ADMIN}-yy-123456"})[0], 400)
    check("wrong current password refused", admin.call("POST", "/api/password", {"current": "nope", "new": NEW})[0], 403)
    check("password changed", admin.call("POST", "/api/password", {"current": PW, "new": NEW})[0], 200)
check("data is served after that", admin.call("GET", "/api/meta")[0], 200)
check("change without the CSRF header refused", admin.call("PUT", "/api/prefs", {"sector": "ships"}, token=False)[0], 403)
check("change from another site refused", admin.call("PUT", "/api/prefs", {"sector": "ships"}, {"Origin": "https://evil.example"})[0], 403)
check("change with a wrong CSRF token refused", admin.call("PUT", "/api/prefs", {"sector": "ships"}, {"X-CSRF-Token": "x" * 32})[0], 403)
check("change from a sandboxed frame (Origin null) refused", admin.call("PUT", "/api/prefs", {"sector": "ships"}, {"Origin": "null"})[0], 403)
check("settings saved", admin.call("PUT", "/api/prefs", {"sector": "ships", "weights": {"concentration": 0.5, "workforce": 0.25, "hazard": 0.25}, "junk": "x" * 100})[1],
      {"weights": {"concentration": 0.5, "workforce": 0.25, "hazard": 0.25}, "sector": "ships"})
check("settings come back with the account", admin.call("GET", "/api/me")[1]["prefs"].get("sector"), "ships")
admin.call("PUT", "/api/prefs", {})

for name in ("t-viewer", "t-analyst"):   # clear leftovers from an earlier run
    for u in admin.call("GET", "/api/users")[1]["users"]:
        if u["username"] == name: admin.call("DELETE", f"/api/users/{u['id']}")
made = {}
for name, role in (("t-viewer", "viewer"), ("t-analyst", "analyst")):
    s, d, _ = admin.call("POST", "/api/users", {"username": name, "name": "Test " + role, "role": role}); check(f"admin creates {name}", s, 200); made[name] = d.get("one_time_password")
check("duplicate username refused", admin.call("POST", "/api/users", {"username": "t-viewer", "role": "viewer"})[0], 409)
check("bad username refused", admin.call("POST", "/api/users", {"username": "../etc", "role": "viewer"})[0], 400)
check("bad role refused", admin.call("POST", "/api/users", {"username": "t-other", "role": "root"})[0], 400)
ids = {u["username"]: u["id"] for u in admin.call("GET", "/api/users")[1]["users"]}
check("no password hash in the account list", any("pw" in u or "prefs" in u for u in admin.call("GET", "/api/users")[1]["users"]), False)
check("admin cannot disable themself", admin.call("PATCH", f"/api/users/{ids[ADMIN]}", {"disabled": True})[0], 400)
check("admin cannot demote themself", admin.call("PATCH", f"/api/users/{ids[ADMIN]}", {"role": "viewer"})[0], 400)
check("admin cannot delete themself", admin.call("DELETE", f"/api/users/{ids[ADMIN]}")[0], 400)
check("admin cannot reset their own password from the accounts page (it would lock them out)", admin.call("POST", f"/api/users/{ids[ADMIN]}/reset")[0], 400)
check("and is still signed in", admin.call("GET", "/api/users")[0], 200)
check("a change that changes nothing is refused", admin.call("PATCH", f"/api/users/{ids['t-viewer']}", {"role": None})[0], 400)
check("disabled must be true or false", admin.call("PATCH", f"/api/users/{ids['t-viewer']}", {"disabled": "false"})[0], 400)
check("the viewer is still active after those", next(u for u in admin.call("GET", "/api/users")[1]["users"] if u["username"] == "t-viewer")["disabled"], 0)

print("-- viewer")
viewer = Browser(); vpw = secrets.token_urlsafe(14)
check("viewer signs in and sets a password", viewer.sign_in("t-viewer", made["t-viewer"], vpw)[0], 200)
check("viewer reads data", viewer.call("GET", "/api/alerts")[0], 200)
check("viewer may ask (an empty question gets past the permission check)", viewer.call("POST", "/api/ask", {"question": ""})[0], 400)
check("viewer reads the history of changes", viewer.call("GET", "/api/alerts/history?days=2")[0], 200)
check("a viewer who has never marked the list has no mark", viewer.call("GET", "/api/alerts")[1]["seen_at"], None)
s, d, _ = viewer.call("POST", "/api/alerts/seen", {}); check("viewer marks the alert list as seen (it changes nothing anyone else sees)", (s, bool(d.get("seen_at"))), (200, True))
check("the mark is this account's own", (viewer.call("GET", "/api/alerts")[1]["seen_at"] == d.get("seen_at"), admin.call("GET", "/api/alerts")[1]["seen_at"] == d.get("seen_at")), (True, False))
check("nothing is new for the viewer straight after marking", viewer.call("GET", "/api/alerts?scope=all")[1]["counts"]["new_for_you"], 0)
for method, path in (("POST", "/api/replay/zeta-2020"), ("DELETE", "/api/replay"), ("POST", "/api/alerts/x/ack"), ("POST", "/api/users"), ("GET", "/api/users"), ("GET", "/api/audit"), ("POST", f"/api/users/{ids[ADMIN]}/reset"), ("DELETE", f"/api/users/{ids[ADMIN]}")):
    check(f"viewer {method} {path} refused", viewer.call(method, path, {} if method == "POST" else None)[0], 403)
check("one-time password no longer works", Browser().sign_in("t-viewer", made["t-viewer"])[0], 401)

print("-- analyst")
analyst = Browser(); apw = secrets.token_urlsafe(14)
check("analyst signs in and sets a password", analyst.sign_in("t-analyst", made["t-analyst"], apw)[0], 200)
check("analyst cannot list accounts", analyst.call("GET", "/api/users")[0], 403)
check("unknown replay refused", analyst.call("POST", "/api/replay/..%2f..%2fetc")[0], 404)
s, d, _ = analyst.call("POST", "/api/replay/zeta-2020"); check("analyst starts a replay", s, 200)
if s == 200:
    check("replay says who started it", d.get("by"), "t-analyst")
    al = [a for a in viewer.call("GET", "/api/alerts?scope=all")[1]["alerts"] if a["is_replay"]]
    check("the viewer sees the replay too", len(al) > 0, True)
    if al:
        aid = urllib.request.quote(al[0]["alert_id"], safe="")
        check("analyst acknowledges an alert", analyst.call("POST", f"/api/alerts/{aid}/ack")[0], 200)
        seen = next(a for a in viewer.call("GET", "/api/alerts?scope=all")[1]["alerts"] if a["alert_id"] == al[0]["alert_id"])
        check("the acknowledgement carries the analyst's name", (seen["status"], seen["acked_by"], bool(seen["acked_at"])), ("ACK", "t-analyst", True))
        check("a replay's alert is never listed as ongoing or new, acknowledged or not", (seen["ongoing"], seen["new_for_you"]), (False, False))
        check("a replay leaves nothing in the history of changes", [h for h in viewer.call("GET", "/api/alerts/history?scope=all&days=1&limit=500")[1]["changes"] if h["alert_id"].startswith("replay:")], [])
        check("brief is served to a signed-in user", viewer.call("GET", f"/api/brief/{aid}?scope=all")[0], 200)
    check("analyst clears the replay", analyst.call("DELETE", "/api/replay")[0], 200)
check("acknowledging an alert that does not exist records nothing", analyst.call("POST", "/api/alerts/no-such-alert/ack")[1].get("acknowledged"), False)
opened = []
try:
    for i in range(8):
        r = analyst.open(urllib.request.Request(B + "/api/stream"), timeout=30); r.readline(); opened.append(r)
    try: analyst.open(urllib.request.Request(B + "/api/stream"), timeout=30); check("a ninth open alert stream for one account is refused", "opened", 429)
    except urllib.error.HTTPError as e: check("a ninth open alert stream for one account is refused", e.code, 429)
finally:
    for r in opened: r.close()
for i in range(40):   # the server notices the closed streams within a moment
    try: r = analyst.open(urllib.request.Request(B + "/api/stream"), timeout=30); r.readline(); r.close(); break
    except urllib.error.HTTPError: time.sleep(0.5); r = None
check("after closing them a stream opens again", r is not None, True)

print("-- sessions")
second = Browser(); second.sign_in("t-analyst", apw)
check("a second session works", second.call("GET", "/api/meta")[0], 200)
apw2 = secrets.token_urlsafe(14)
check("analyst changes password", analyst.call("POST", "/api/password", {"current": apw, "new": apw2})[0], 200)
check("that ends the other session", second.call("GET", "/api/meta")[0], 401)
check("and keeps this one", analyst.call("GET", "/api/meta")[0], 200)
check("admin disables the viewer", admin.call("PATCH", f"/api/users/{ids['t-viewer']}", {"disabled": True})[0], 200)
check("the viewer is signed out at once", viewer.call("GET", "/api/meta")[0], 401)
check("a disabled account cannot sign in", Browser().sign_in("t-viewer", vpw)[0], 401)
s, d, _ = admin.call("POST", f"/api/users/{ids['t-analyst']}/reset"); check("admin resets the analyst's password", s, 200)
check("the analyst is signed out", analyst.call("GET", "/api/meta")[0], 401)
check("the old password no longer works", Browser().sign_in("t-analyst", apw2)[0], 401)
check("the new one-time password does", Browser().sign_in("t-analyst", d.get("one_time_password"))[0], 200)
out = Browser(); out.sign_in("t-analyst", d.get("one_time_password"), secrets.token_urlsafe(14))
check("sign out", out.call("POST", "/api/logout")[0], 200)
check("signed out means signed out", out.call("GET", "/api/me")[0], 401)

print("-- questions")
if admin.call("GET", "/api/ask/status")[1].get("ok"):   # needs the model; skipped when it is offline
    ask = lambda b: b.open(urllib.request.Request(B + "/api/ask", json.dumps({"question": "Which county has the most shipbuilding spend?"}).encode(), {"Content-Type": "application/json", "X-CSRF-Token": b.csrf}, method="POST"), timeout=120)
    r = ask(admin); first = json.loads(r.readline())
    check("a question starts streaming", first.get("t") in ("step", "text"), True)
    try: ask(admin); check("a second question at the same time is refused", "answered", 429)
    except urllib.error.HTTPError as e: check("a second question at the same time is refused", e.code, 429)
    r.close()   # walk away mid-answer, as a closed tab does
    for i in range(60):
        try: r2 = ask(admin); break
        except urllib.error.HTTPError: time.sleep(1); r2 = None
    check("after a dropped connection the account can ask again", r2 is not None, True)
    if r2:
        events = [json.loads(line) for line in r2 if line.strip()]
        check("and the answer finishes", events[-1].get("t"), "done")
else: print("skip the model is offline")

print("-- throttle")
t = Browser(); codes = [t.call("POST", "/api/login", {"username": "t-throttle", "password": f"wrong-{i}"})[0] for i in range(6)]
check("five wrong passwords, then a wait", codes, [401] * 5 + [429])
burst = []
def guess(i): burst.append(Browser().call("POST", "/api/login", {"username": "t-burst", "password": f"wrong-{i}"})[0])
threads = [threading.Thread(target=guess, args=(i,)) for i in range(16)]
for th in threads: th.start()
for th in threads: th.join()
check("sixteen guesses sent at once: five are checked, the rest wait", (burst.count(401), burst.count(429)), (5, 11))

print("-- audit and clean-up")
log = admin.call("GET", "/api/audit?limit=300")[1]["entries"]
acts = {e["action"] for e in log}
check("audit log has the events", {"sign_in", "sign_in_failed", "password_changed", "account_created", "account_changed", "password_reset", "replay_started", "replay_cleared", "alert_acknowledged", "sign_out"} <= acts, True)
check("audit log holds no password", any(p and p in json.dumps(log) for p in (PW, NEW, vpw, apw, apw2, made["t-viewer"], made["t-analyst"])), False)
for name in ("t-viewer", "t-analyst"): check(f"admin deletes {name}", admin.call("DELETE", f"/api/users/{ids[name]}")[0], 200)
print("-- idle limit")
idle = float(os.environ.get("DIB_TEST_IDLE_SECONDS") or 0)
if idle:
    quiet = Browser(); quiet.sign_in(ADMIN, NEW); busy = Browser(); busy.sign_in(ADMIN, NEW)
    stream = quiet.open(urllib.request.Request(B + "/api/stream"), timeout=120); stream.readline()
    end = time.time() + idle + 5
    while time.time() < end:
        quiet.call("GET", "/api/alerts", headers={"X-Background": "1"}); busy.call("GET", "/api/alerts"); time.sleep(5)
    check("a session whose page only refreshes itself runs out", quiet.call("GET", "/api/me")[0], 401)
    check("a session somebody is using stays", busy.call("GET", "/api/me")[0], 200)
    stream.close(); busy.call("POST", "/api/logout")
else: print("skip no DIB_TEST_IDLE_SECONDS given")
print("ALL CHECKS PASSED" if not bad else f"{bad} CHECKS FAILED"); sys.exit(1 if bad else 0)
