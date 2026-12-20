"""Offline check of the settings file: .env is read before anything looks at the environment, whichever module is imported first.
Run:  .venv/bin/python tools/test_env.py      (no network; each case is a fresh Python process with its own settings file)

Before this was fixed the file was read by the server after its imports, so the settings that are worked out when a
module is imported (the data folder, the two alert windows, the notice limit) never took a value from the file."""
import json, os, pathlib, shutil, subprocess, sys, tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
tmp = pathlib.Path(tempfile.mkdtemp(prefix="dib-env-"))
import atexit; atexit.register(shutil.rmtree, str(tmp), True)
fails = []
def check(what, got, want):
    if got != want: fails.append(what); print(f"FAIL {what}: got {got!r}, want {want!r}")

NAMES = ("DIB_DATA", "DIB_DB", "DIB_USERS_DB", "DIB_ONGOING_DAYS", "DIB_LATE_DAYS", "DIB_LLM_URL", "DIB_LLM_MODEL", "DIB_LLM_KEY",
         "DIB_LLM_EXTRA", "DIB_COOKIE_SECURE", "DIB_SESSION_IDLE_HOURS", "DIB_ASK_PER_HOUR", "DIB_POLLERS", "DIB_ADMIN_USER", "DIB_ADMIN_PASSWORD",
         "DC_API_KEY", "FORWARDED_ALLOW_IPS", "QUOTED", "SINGLE", "HASH", "SPACED")
def run(code, file_text, **env):
    """What a fresh process prints (as JSON) when its settings file holds file_text and its environment adds env."""
    f = tmp / "settings.env"
    if file_text is None: f.unlink(missing_ok=True)
    else: f.write_text(file_text)
    e = {k: v for k, v in os.environ.items() if k not in NAMES}
    e.update(DIB_ENV_FILE=str(f), PYTHONPATH=os.pathsep.join(x for x in (str(ROOT), os.environ.get("PYTHONPATH")) if x), PYTHONDONTWRITEBYTECODE="1", **env)   # the code first, then wherever the packages are (the image keeps them on PYTHONPATH)
    out = subprocess.run([sys.executable, "-c", code], cwd=tmp, env=e, capture_output=True, text=True)
    if out.returncode: return f"exit {out.returncode}: {out.stderr.strip()[-300:]}"
    return json.loads(out.stdout.strip().splitlines()[-1])

data = tmp / "elsewhere"
FILE = f"""# a comment line
; another
DIB_DATA={data}
DIB_ONGOING_DAYS=3
DIB_LATE_DAYS = 21
DIB_SESSION_IDLE_HOURS=5
DIB_ASK_PER_HOUR=9
DIB_COOKIE_SECURE=1
DIB_LLM_URL=http://127.0.0.1:9/from-file
DIB_LLM_EXTRA={{"chat_template_kwargs": {{"enable_thinking": false}}}}
QUOTED="two words"
SINGLE='{{"k": 1}}'
HASH=abc # kept
not a setting
"""

# ---- the settings worked out when a module is imported take their value from the file ----
SERVER = ("import json, os; from dibwatch import app, ask, config as C; from dibwatch import auth; "
          "print(json.dumps({'data': str(C.DATA), 'db': str(C.DB_PATH), 'users': str(C.USERS_DB), 'geo': str(C.GEO), 'ongoing': C.ALERT_ONGOING_DAYS, 'late': C.ALERT_LATE_DAYS, "
          "'ask_per_hour': app.ASK_PER_HOUR, 'idle': auth.hours('DIB_SESSION_IDLE_HOURS', 12), "
          "'llm': ask.llm_settings()[0], 'extra': ask.llm_extra(), 'cookie': os.environ.get('DIB_COOKIE_SECURE')}))")
check("the server's imports: every setting in the file is in force, those read on import as well as those read later", run(SERVER, FILE),
      {"data": str(data), "db": str(data / "dib.duckdb"), "users": str(data / "users.sqlite"), "geo": str(data / "geo"), "ongoing": 3.0, "late": 21.0, "ask_per_hour": 9,
       "idle": 5 * 3600.0, "llm": "http://127.0.0.1:9/from-file", "extra": {"chat_template_kwargs": {"enable_thinking": False}}, "cookie": "1"})
got = run(SERVER, FILE, DIB_ONGOING_DAYS="2", DIB_COOKIE_SECURE="0")
check("a variable the process was started with wins over the file", [got.get(k) for k in ("ongoing", "cookie", "late")] if isinstance(got, dict) else got, [2.0, "0", 21.0])
got = run(SERVER, None)
check("no file: the defaults", [got.get(k) for k in ("data", "ongoing", "late", "ask_per_hour", "cookie")] if isinstance(got, dict) else got,
      [str(ROOT / "data"), 1.0, 1.0, 60, None])

# ---- whichever module is imported first, the file has been read by the time it runs ----
SHOW = "import json, os; print(json.dumps([os.environ.get('DIB_LLM_URL'), os.environ.get('DIB_ONGOING_DAYS')]))"
for module in ("dibwatch", "dibwatch.config", "dibwatch.ask", "dibwatch.auth", "dibwatch.http", "dibwatch.db", "dibwatch.feeds.nws", "dibwatch.seed", "dibwatch.alerts", "dibwatch.app"):
    check(f"import {module} alone: the file is read", run(f"import {module}; " + SHOW, FILE), ["http://127.0.0.1:9/from-file", "3"])

# ---- how a line is read: the same as a systemd EnvironmentFile, so the service unit can be given the same file ----
check("quotes round a whole value go, quotes inside stay, text after the value is part of it, and a line with no = is passed over",
      run("import json, os, dibwatch; print(json.dumps([os.environ.get(k) for k in ('QUOTED', 'SINGLE', 'HASH', 'DIB_LLM_EXTRA', 'DIB_LATE_DAYS')]))", FILE),
      ["two words", '{"k": 1}', "abc # kept", '{"chat_template_kwargs": {"enable_thinking": false}}', "21"])

# ---- the unit: it names the settings file, and it does not order itself after a target the user manager does not have ----
unit = (ROOT / "deploy" / "dib-watch.service").read_text()
live = [l.strip() for l in unit.splitlines() if l.strip() and not l.lstrip().startswith("#")]
check("the unit gives uvicorn the settings file, and has no network-online.target", ([l for l in live if l.startswith("EnvironmentFile=")], [l for l in live if "network-online" in l]),
      (["EnvironmentFile=-%h/Documents/dib-watch/.env"], []))

print(f"env: {len(fails)} failed" if fails else "env: all checks passed")
sys.exit(1 if fails else 0)
