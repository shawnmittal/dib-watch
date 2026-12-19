"""Accounts, sessions and the audit log.

These live in a SQLite file of their own (data/users.sqlite), never in the DuckDB file, so a query written by the model
cannot read a password hash or a session. Passwords are stored as scrypt hashes. A session is a random token held in a
cookie; only its SHA-256 is stored, so a copy of the file does not let anyone sign in.

Roles, each including the one before:   viewer    read the dashboard and ask questions
                                        analyst   acknowledge alerts, start and clear replays
                                        admin     manage accounts and read the audit log

Command line, run with the same DIB_DATA as the app (it is safe while the app runs):
    python -m dibwatch.auth add <username> [--role admin|analyst|viewer] [--name "Full Name"]
    python -m dibwatch.auth reset <username>
    python -m dibwatch.auth disable <username>        (signs the account out at once; enable undoes it)
    python -m dibwatch.auth list
add and reset print a one-time password, which has to be changed at the first sign-in.

Settings (environment or .env):
    DIB_ADMIN_USER, DIB_ADMIN_PASSWORD   create the first admin when there are no accounts yet (also one-time)
    DIB_COOKIE_SECURE                    1 = cookie only over HTTPS, 0 = never; default follows the request
    DIB_SESSION_IDLE_HOURS               sign out after this long without a request, default 12
    DIB_SESSION_MAX_HOURS                sign out this long after signing in whatever happens, default 168
"""
import base64, collections, contextlib, datetime, hashlib, hmac, json, os, re, secrets, sqlite3, sys, threading, time
from fastapi import Depends, HTTPException, Request
from . import config as C

ROLES = ("viewer", "analyst", "admin")
COOKIE = "dib_session"
USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{1,31}$")
N, R, P = 2 ** 16, 8, 2                 # scrypt cost: 64 MiB and about a quarter of a second per password
HASHING = threading.BoundedSemaphore(2)   # so a burst of sign-ins cannot take more than 128 MiB
FAIL_WINDOW = 15 * 60                   # failed sign-ins are counted over this many seconds ...
FAIL_LIMITS = {"pair": 5, "user": 20, "ip": 50}   # ... per username and address together, per username, and per address
AUDIT_KEEP = 50_000                     # newest audit rows kept

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, name TEXT, role TEXT NOT NULL, pw TEXT NOT NULL,
  must_change INTEGER NOT NULL DEFAULT 0, disabled INTEGER NOT NULL DEFAULT 0, created TEXT, last_login TEXT, prefs TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL, csrf TEXT NOT NULL, created REAL NOT NULL, seen REAL NOT NULL, ip TEXT);
CREATE TABLE IF NOT EXISTS audit (id INTEGER PRIMARY KEY, at TEXT NOT NULL, username TEXT, action TEXT NOT NULL, detail TEXT, ip TEXT);
"""

class Refused(Exception):
    """A request the account rules turn down. status is the HTTP status the API answers with."""
    def __init__(self, msg, status=400): super().__init__(msg); self.status = status

def now(): return C.utcnow().strftime("%Y-%m-%d %H:%M:%S")
def hours(name, default): return float(os.environ.get(name) or default) * 3600

@contextlib.contextmanager
def con():
    """One short-lived connection per call. SQLite locks the file for each write, and the writes here are tiny."""
    c = sqlite3.connect(str(C.USERS_DB), timeout=10, isolation_level=None); c.row_factory = sqlite3.Row
    try: yield c
    finally: c.close()

def rows(sql, params=()):
    with con() as c: return [dict(r) for r in c.execute(sql, params).fetchall()]

def run(sql, params=()):
    with con() as c: return c.execute(sql, params).lastrowid

def init():
    """Create the file on first use, drop sessions that have run out, and make the first admin if the environment names one."""
    C.USERS_DB.parent.mkdir(parents=True, exist_ok=True)
    with con() as c:
        c.execute("PRAGMA journal_mode=WAL"); c.executescript(SCHEMA)
    for f in C.USERS_DB.parent.glob(C.USERS_DB.name + "*"): os.chmod(f, 0o600)
    prune()
    name, pw = os.environ.get("DIB_ADMIN_USER", "").strip().lower(), os.environ.get("DIB_ADMIN_PASSWORD", "").strip("\r\n")   # a secret made from a file often ends in a newline nobody typed
    if rows("SELECT 1 FROM users LIMIT 1"): return
    if name and pw:
        create_user(name, "Administrator", "admin", password=pw)
        audit(name, "account_created", "first admin, from DIB_ADMIN_USER")
        print(f"auth: created the first admin account '{name}'. Its password must be changed at the first sign-in.", flush=True)
    else:
        print("auth: there are no accounts yet. Create the first with:  python -m dibwatch.auth add <username> --role admin", flush=True)

def prune():
    """Drop sessions that have run out and audit rows past the newest AUDIT_KEEP. Runs at startup, at every sign-in and every 500 audit rows."""
    run("DELETE FROM sessions WHERE seen < ? OR created < ?", [time.time() - hours("DIB_SESSION_IDLE_HOURS", 12), time.time() - hours("DIB_SESSION_MAX_HOURS", 168)])
    run("DELETE FROM audit WHERE id <= (SELECT max(id) FROM audit) - ?", [AUDIT_KEEP])

# ---------- passwords ----------
def b64(b): return base64.b64encode(b).decode()

def hash_pw(pw, salt=None, n=N, r=R, p=P):
    salt = salt or secrets.token_bytes(16)
    if not HASHING.acquire(timeout=8): raise Refused("The server is busy checking other sign-ins. Try again in a moment.", 503)   # never let a flood of sign-ins tie up every worker thread
    try: h = hashlib.scrypt(pw.encode(), salt=salt, n=n, r=r, p=p, maxmem=256 * n * r, dklen=32)
    finally: HASHING.release()
    return f"scrypt${n}${r}${p}${b64(salt)}${b64(h)}"

def check_pw(pw, stored):
    try:
        kind, n, r, p, salt, _ = stored.split("$")
        return kind == "scrypt" and hmac.compare_digest(hash_pw(pw, base64.b64decode(salt), int(n), int(r), int(p)), stored)
    except (ValueError, TypeError): return False

NOBODY = None   # a hash to check against when the username does not exist, so that case takes as long as a wrong password
def nobody():
    global NOBODY
    if NOBODY is None: NOBODY = hash_pw(secrets.token_urlsafe(16))
    return NOBODY

def password_problem(pw, username=""):
    """Why a password is not acceptable, or None. Length is the rule that matters; the rest catch the obvious."""
    if not isinstance(pw, str) or len(pw) < 12: return "Use at least 12 characters."
    if len(pw) > 200: return "Use at most 200 characters."
    if len(set(pw)) < 5: return "Use more than a few different characters."
    if username and username.lower() in pw.lower(): return "Do not put the username in the password."
    return None

def one_time_password(): return secrets.token_urlsafe(12)

# ---------- accounts ----------
CHANGING = threading.RLock()   # one account change at a time, so two admins acting at once cannot both pass the last-admin check
PUBLIC = "id, username, name, role, must_change, disabled, created, last_login"

def list_users(): return rows(f"SELECT {PUBLIC} FROM users ORDER BY username")

def get_user(user_id):
    u = rows(f"SELECT {PUBLIC} FROM users WHERE id=?", [user_id])
    if not u: raise Refused("Unknown account.", 404)
    return u[0]

def create_user(username, name, role, password=None):
    """Returns the one-time password. A password given here (the first admin's) is one-time as well."""
    username = str(username or "").strip().lower()
    if not USERNAME.match(username): raise Refused("A username is 2 to 32 characters: lower-case letters, digits, dot, dash or underscore, starting with a letter or digit.")
    if role not in ROLES: raise Refused("Unknown role.")
    if password is not None and password_problem(password, username): raise Refused("The password given for the new account is too weak. " + password_problem(password, username))
    pw = password or one_time_password()
    try: run("INSERT INTO users (username, name, role, pw, must_change, created) VALUES (?,?,?,?,1,?)", [username, str(name or "").strip()[:80], role, hash_pw(pw), now()])
    except sqlite3.IntegrityError: raise Refused("That username is taken.", 409)
    return pw

def other_admins(user_id):
    return rows("SELECT count(*) n FROM users WHERE role='admin' AND NOT disabled AND id<>?", [user_id])[0]["n"]

def update_user(user_id, actor_id, role=None, disabled=None, name=None):
    with CHANGING: return _update_user(user_id, actor_id, role, disabled, name)

def _update_user(user_id, actor_id, role, disabled, name):
    u = get_user(user_id)
    if role is not None and role not in ROLES: raise Refused("Unknown role.")
    if disabled is not None and not isinstance(disabled, bool): raise Refused("disabled must be true or false.")
    if name is not None and not isinstance(name, str): raise Refused("The name must be text.")
    losing_admin = u["role"] == "admin" and not u["disabled"] and ((role is not None and role != "admin") or disabled)
    if losing_admin and user_id == actor_id: raise Refused("You cannot take away your own admin access. Ask another admin.")
    if losing_admin and not other_admins(user_id): raise Refused("This is the only active admin account.")
    if role is not None: run("UPDATE users SET role=? WHERE id=?", [role, user_id])
    if name is not None: run("UPDATE users SET name=? WHERE id=?", [str(name).strip()[:80], user_id])
    if disabled is not None:
        run("UPDATE users SET disabled=? WHERE id=?", [1 if disabled else 0, user_id])
        if disabled: run("DELETE FROM sessions WHERE user_id=?", [user_id])
    return get_user(user_id)

def reset_password(user_id, actor_id=None):
    """Give the account a new one-time password and sign it out everywhere. Not for your own account: the reset signs
    you out before you could read the new password, and the Password page changes your own."""
    if actor_id is not None and user_id == actor_id: raise Refused("Use the Password link to change your own password.")
    get_user(user_id); pw = one_time_password(); h = hash_pw(pw)
    with CHANGING:
        run("UPDATE users SET pw=?, must_change=1 WHERE id=?", [h, user_id]); run("DELETE FROM sessions WHERE user_id=?", [user_id])
    return pw

def delete_user(user_id, actor_id):
    with CHANGING:
        u = get_user(user_id)
        if user_id == actor_id: raise Refused("You cannot delete your own account.")
        if u["role"] == "admin" and not u["disabled"] and not other_admins(user_id): raise Refused("This is the only active admin account.")
        run("DELETE FROM sessions WHERE user_id=?", [user_id]); run("DELETE FROM users WHERE id=?", [user_id])
    return u

def change_password(user, current, new, keep_token):
    """The signed-in user changes their own password. Every other session of theirs ends."""
    stored = rows("SELECT pw FROM users WHERE id=?", [user["id"]])[0]["pw"]
    key = ("user", user["username"])   # wrong guesses here count like failed sign-ins, so a stolen session cannot be used to guess the password
    with FAILS_LOCK:
        if len(_recent(key)) >= FAIL_LIMITS["user"]: raise Refused(f"Too many wrong passwords. Wait {FAIL_WINDOW // 60} minutes and try again.", 429)
    if not check_pw(str(current or "")[:1000], stored):
        with FAILS_LOCK: FAILS[key].append(time.time())
        raise Refused("The current password is not right.", 403)
    problem = password_problem(new, user["username"])
    if problem: raise Refused(problem)
    if check_pw(new, stored): raise Refused("The new password must differ from the current one.")
    run("UPDATE users SET pw=?, must_change=0 WHERE id=?", [hash_pw(new), user["id"]])
    run("DELETE FROM sessions WHERE user_id=? AND token_hash<>?", [user["id"], digest(keep_token)])

def set_prefs(user_id, prefs):
    """Per-user dashboard settings: the risk index weights and the view last looked at. Anything else is dropped."""
    out = {}
    w = prefs.get("weights") if isinstance(prefs, dict) else None
    if isinstance(w, dict) and set(w) == set(C.WEIGHTS) and all(isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1 for v in w.values()):
        out["weights"] = {k: round(float(w[k]), 2) for k in C.WEIGHTS}
    if isinstance(prefs, dict) and prefs.get("sector") in {v["id"] for v in C.VIEWS}: out["sector"] = prefs["sector"]
    run("UPDATE users SET prefs=? WHERE id=?", [json.dumps(out), user_id])
    return out

# ---------- audit ----------
def audit(username, action, detail="", ip=""):
    n = run("INSERT INTO audit (at, username, action, detail, ip) VALUES (?,?,?,?,?)", [now(), username, action, str(detail)[:300], ip])
    if n and n % 500 == 0: prune()   # a server that runs for months still keeps the log to its size

def audit_log(limit=200):
    return rows("SELECT at, username, action, detail, ip FROM audit ORDER BY id DESC LIMIT ?", [max(1, min(int(limit), 1000))])

# ---------- signing in ----------
FAILS = collections.defaultdict(collections.deque)   # in memory: the app is one process, and a restart forgiving old failures is fine
FAILS_LOCK = threading.Lock()

def _recent(key):
    d = FAILS[key]
    while d and d[0] < time.time() - FAIL_WINDOW: d.popleft()
    return d

def digest(token): return hashlib.sha256((token or "").encode()).hexdigest()

def sign_in(username, password, ip):
    """Check a username and password. Returns (session token, account) or raises Refused."""
    username = str(username or "").strip().lower()[:64]; password = str(password or "")[:1000]
    keys = {"pair": ("pair", username, ip), "user": ("user", username), "ip": ("ip", ip)}
    with FAILS_LOCK:
        if len(FAILS) > 5000:   # forget names and addresses whose failures have aged out
            for k in [k for k in list(FAILS) if not _recent(k)]: del FAILS[k]
        if any(len(_recent(k)) >= FAIL_LIMITS[kind] for kind, k in keys.items()):
            raise Refused(f"Too many failed sign-ins. Wait {FAIL_WINDOW // 60} minutes and try again.", 429)
        mark = time.time()   # counted as a failure before the slow password check, so a burst of guesses sent at once is held to the same limits
        for k in keys.values(): FAILS[k].append(mark)
    def forgive():
        with FAILS_LOCK:
            for k in keys.values():
                if mark in FAILS[k]: FAILS[k].remove(mark)
    try:
        u = rows("SELECT * FROM users WHERE username=?", [username])
        ok = check_pw(password, u[0]["pw"] if u else nobody()) and bool(u) and not u[0]["disabled"]
    except Exception: forgive(); raise   # too busy to check: not a wrong guess
    if not ok:
        audit(username[:32], "sign_in_failed", "", ip)
        raise Refused("That username and password do not match an active account.", 401)
    forgive()
    with FAILS_LOCK: FAILS.pop(keys["pair"], None)
    token = secrets.token_urlsafe(32)
    run("INSERT INTO sessions (token_hash, user_id, csrf, created, seen, ip) VALUES (?,?,?,?,?,?)", [digest(token), u[0]["id"], secrets.token_urlsafe(24), time.time(), time.time(), ip])
    me = session_user(token)
    if not me or rows("SELECT pw FROM users WHERE id=?", [u[0]["id"]])[0]["pw"] != u[0]["pw"]:   # disabled, deleted or reset while the password was being checked
        sign_out(token); raise Refused("That username and password do not match an active account.", 401)
    run("UPDATE users SET last_login=? WHERE id=?", [now(), u[0]["id"]])
    audit(username, "sign_in", "", ip); prune()
    return token, me

def sign_out(token): run("DELETE FROM sessions WHERE token_hash=?", [digest(token)])

def session_user(token, touch=True):
    """The account a session token belongs to, or None when the session is unknown, has run out, or the account is disabled.
    touch=False looks without counting as activity: the idle limit is about what the person does, not what an open page fetches by itself."""
    if not token: return None
    t = time.time()
    r = rows(f"""SELECT u.id, u.username, u.name, u.role, u.must_change, u.prefs, s.csrf, s.seen, s.token_hash FROM sessions s JOIN users u ON u.id = s.user_id
                 WHERE s.token_hash=? AND NOT u.disabled AND s.seen > ? AND s.created > ?""",
             [digest(token), t - hours("DIB_SESSION_IDLE_HOURS", 12), t - hours("DIB_SESSION_MAX_HOURS", 168)])
    if not r: return None
    u = r[0]
    if touch and t - u.pop("seen") > 60: run("UPDATE sessions SET seen=? WHERE token_hash=?", [t, u["token_hash"]])
    u.pop("seen", None)
    del u["token_hash"]
    try: u["prefs"] = json.loads(u["prefs"] or "{}")
    except ValueError: u["prefs"] = {}
    u["must_change"] = bool(u["must_change"])
    return u

# ---------- the cookie ----------
def secure(request):
    setting = os.environ.get("DIB_COOKIE_SECURE", "")
    return setting == "1" or (setting != "0" and request.url.scheme == "https")

def cookie_name(request): return "__Host-" + COOKIE if secure(request) else COOKIE   # the prefix makes a browser refuse the cookie unless it is Secure and host-only

def token_of(request): return request.cookies.get(cookie_name(request))

def set_cookie(response, request, token):
    response.set_cookie(cookie_name(request), token, max_age=int(hours("DIB_SESSION_MAX_HOURS", 168)), path="/", httponly=True, secure=secure(request), samesite="strict")

def clear_cookie(response, request):
    response.delete_cookie(cookie_name(request), path="/", httponly=True, secure=secure(request), samesite="strict")

def client_ip(request): return request.client.host if request.client else ""

# ---------- what a route can ask for ----------
def user(request: Request):
    """Anyone signed in, including someone who still has to change a one-time password. The alert stream and the
    refreshes it sets off (marked X-Background by the page) do not keep an unattended session alive."""
    background = request.url.path == "/api/stream" or request.headers.get("x-background") == "1"
    u = session_user(token_of(request), touch=not background)
    if not u: raise HTTPException(401, "Sign in first.")
    return u

def active(u: dict = Depends(user)):
    if u["must_change"]: raise HTTPException(403, "Change your one-time password first.")
    return u

def role(minimum):
    def check(u: dict = Depends(active)):
        if ROLES.index(u["role"]) < ROLES.index(minimum): raise HTTPException(403, f"This needs the {minimum} role.")
        return u
    return check

def csrf(request: Request, u: dict = Depends(user)):
    """Every request that changes something must carry the session's own token in a header, which a page on another site cannot read or send."""
    if not hmac.compare_digest(request.headers.get("x-csrf-token", ""), u["csrf"]): raise HTTPException(403, "Missing or wrong CSRF token. Reload the page.")

# ---------- command line ----------
def main(argv):
    C.load_env(); os.environ.pop("DIB_ADMIN_USER", None); init()
    cmd = argv[0] if argv else ""
    def opt(flag, default):
        return argv[argv.index(flag) + 1] if flag in argv and argv.index(flag) + 1 < len(argv) else default
    try:
        if cmd == "add" and len(argv) > 1:
            pw = create_user(argv[1], opt("--name", ""), opt("--role", "viewer")); audit("command line", "account_created", f"{argv[1].lower()} as {opt('--role', 'viewer')}")
            print(f"Created {argv[1].lower()} ({opt('--role', 'viewer')}). One-time password: {pw}")
        elif cmd == "reset" and len(argv) > 1:
            u = rows("SELECT id FROM users WHERE username=?", [argv[1].lower()])
            if not u: sys.exit("Unknown account.")
            pw = reset_password(u[0]["id"]); audit("command line", "password_reset", argv[1].lower())   # no actor: the command line may reset anyone
            print(f"One-time password for {argv[1].lower()}: {pw}")
        elif cmd in ("disable", "enable") and len(argv) > 1:
            u = rows("SELECT id FROM users WHERE username=?", [argv[1].lower()])
            if not u: sys.exit("Unknown account.")
            update_user(u[0]["id"], None, disabled=cmd == "disable"); audit("command line", "account_changed", f"{argv[1].lower()}: disabled={cmd == 'disable'}")
            print(f"{argv[1].lower()} is now {cmd}d.")
        elif cmd == "list":
            for u in list_users(): print(f"{u['username']:<24} {u['role']:<8} {'disabled' if u['disabled'] else 'active':<9} last sign-in {u['last_login'] or 'never'}")
        else: sys.exit(__doc__)
    except Refused as e: sys.exit(str(e))

if __name__ == "__main__":
    main(sys.argv[1:])
