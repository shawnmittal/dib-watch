"""One DuckDB file holds the seeded tables and the runtime tables. The app is the only writer while it runs."""
import contextlib, os, re, threading, time
import duckdb
from .config import DB_PATH, DATA

LOCK = threading.Lock()
_con = None
LOCKED = False

# ---------- background work, and how long a write holds the lock ----------
# A scheduled refresh inside the server (dibwatch/runs.py) can grow the Python heap by hundreds of megabytes (a bulk
# file parsed, a gazetteer read). The memory watch on a model-written query below reads the whole process, so while
# such work runs it watches the engine's own memory instead (duckdb_memory()): background work must never stop an
# analyst's query. And every write records how long it held LOCK, so a run can say its longest hold (pollers wait that long).
_bg = {"n": 0}; _bg_lock = threading.Lock(); _hold = threading.local()

@contextlib.contextmanager
def background():
    """Mark heavy background work (a scheduled refresh) for as long as the block runs."""
    with _bg_lock: _bg["n"] += 1
    try: yield
    finally:
        with _bg_lock: _bg["n"] -= 1

def busy(): return _bg["n"] > 0

@contextlib.contextmanager
def _locked():
    with LOCK:
        t = time.monotonic()
        try: yield
        finally:
            d = time.monotonic() - t
            if d > getattr(_hold, "max", 0.0): _hold.max = d

def hold_reset(): _hold.max = 0.0
def hold_max():
    """The longest time a write on this thread held LOCK since hold_reset(), in seconds."""
    return getattr(_hold, "max", 0.0)

def engine_mb(cur=None):
    """Memory the engine itself accounts for, in MB (duckdb_memory()); 0 when it cannot be read."""
    try: return int((cur or connect().cursor()).execute("SELECT sum(memory_usage_bytes) FROM duckdb_memory()").fetchone()[0] or 0) // (1 << 20)
    except Exception: return 0

def tables(view):
    """Table names for one view. The All DIB view has its own set so that no query can add it to the sectors it already contains."""
    if view == "all": return {"spend": "all_spend", "scores": "all_scores", "suppliers": "all_suppliers", "awards": "all_awards"}
    return {"spend": "county_spend", "scores": "county_scores", "suppliers": "suppliers", "awards": "awards"}

def helpers():
    """Formatting macros and the views that give model-written queries a simple shape to work with."""
    from .config import WEIGHTS as W, SPEND_FLOOR as FLOOR
    index = lambda k: f"""round(({W['concentration']} * {k}.concentration + {W['hazard']} * {k}.hazard + CASE WHEN {k}.workforce IS NULL THEN 0 ELSE {W['workforce']} * {k}.workforce END)
        / ({W['concentration']} + {W['hazard']} + CASE WHEN {k}.workforce IS NULL THEN 0 ELSE {W['workforce']} END))"""
    return f"""
CREATE OR REPLACE MACRO usd(v) AS CASE WHEN v IS NULL THEN NULL WHEN abs(v) >= 1e12 THEN printf('$%.2fT', v / 1e12) WHEN abs(v) >= 1e9 THEN printf('$%.2fB', v / 1e9) WHEN abs(v) >= 1e6 THEN printf('$%.1fM', v / 1e6) ELSE printf('$%.0fK', v / 1e3) END;
CREATE OR REPLACE MACRO pct(v) AS CASE WHEN v IS NULL THEN NULL WHEN abs(v) < 0.01 AND v <> 0 THEN printf('%.2f%%', 100 * v) WHEN v >= 0.9995 AND v < 1 THEN '>99.9%' ELSE printf('%.1f%%', 100 * v) END;
CREATE OR REPLACE MACRO county_label(name, state, fips) AS CASE WHEN state = 'LA' THEN name || ' Parish, LA' WHEN state IN ('AK', 'DC') OR lower(name) LIKE '%city' OR lower(name) LIKE '%county' THEN name || ', ' || state
  WHEN state = 'PR' THEN name || ' Municipio, PR' WHEN substr(fips, 3) >= '500' AND state IN ('VA', 'MD', 'MO', 'NV') THEN name || ' (independent city), ' || state ELSE name || ' County, ' || state END;
CREATE OR REPLACE VIEW county_risk AS SELECT p.sector, p.fips, coalesce(county_label(c.name, c.state, p.fips), p.usa_name) AS county, c.state, p.amount, p.share, p.rank AS spend_rank,
  {index('k')} AS risk_index, k.concentration, k.workforce, k.hazard, k.n_disasters, k.mfg_share, k.lf_change
  FROM county_spend p JOIN county_scores k USING (sector, fips) LEFT JOIN counties c USING (fips) WHERE p.amount > 0;
CREATE OR REPLACE VIEW all_dib AS SELECT p.fips, coalesce(county_label(c.name, c.state, p.fips), p.usa_name) AS county, c.state, p.amount, p.share, p.rank AS spend_rank,
  {index('k')} AS risk_index, k.concentration, k.workforce, k.hazard, k.n_disasters, k.mfg_share, k.lf_change
  FROM all_spend p JOIN all_scores k USING (sector, fips) LEFT JOIN counties c USING (fips) WHERE p.amount > 0;
CREATE OR REPLACE VIEW active_warnings AS SELECT a.alert_id, a.kind, a.event, a.level, a.is_replay, a.status, a.effective, a.expires, a.first_seen, a.changed_at, a.last_change, ac.fips
  FROM alerts a JOIN alert_counties ac USING (alert_id)
  JOIN (SELECT fips FROM county_spend WHERE amount > 0 GROUP BY fips HAVING sum(amount) >= {FLOOR}) m USING (fips) WHERE a.status IN ('OPEN', 'ACK') AND a.kind <> 'news';
CREATE OR REPLACE VIEW active_warnings_all AS SELECT a.alert_id, a.kind, a.event, a.level, a.is_replay, a.status, a.effective, a.expires, a.first_seen, a.changed_at, a.last_change, ac.fips
  FROM alerts a JOIN alert_counties ac USING (alert_id)
  JOIN (SELECT fips FROM all_spend WHERE amount >= {FLOOR}) m USING (fips) WHERE a.status IN ('OPEN', 'ACK') AND a.kind <> 'news';
CREATE OR REPLACE VIEW alert_changes AS SELECT h.alert_id, a.kind, a.event, h.change, h.changed_at, h.level, h.from_level, h.found_running, a.status AS status_now, a.county_count
  FROM alert_history h JOIN alerts a USING (alert_id);
CREATE OR REPLACE VIEW news_signals AS SELECT a.alert_id, a.event, a.detail->>'$.supplier' AS supplier, a.detail->>'$.category' AS category, a.headline, a.detail->>'$.articles[0].url' AS url,
  CAST(a.detail->>'$.n_articles' AS INTEGER) AS articles, a.is_replay, a.status, a.effective AS first_article, a.expires AS clears, ac.fips, ac.amount AS supplier_spend
  FROM alerts a LEFT JOIN alert_counties ac USING (alert_id) WHERE a.status IN ('OPEN', 'ACK') AND a.kind = 'news';
"""

def lockdown():
    """App only, at startup. Turns off the engine's file and network access for the life of the process and freezes
    the settings, so a query written by the model can read tables and nothing else. The seed job never calls this."""
    global LOCKED
    con = connect()
    text = helpers(); con.execute(text)
    ENGINE.update(r[0].lower() for r in con.execute("SELECT DISTINCT function_name FROM duckdb_functions()").fetchall())
    MACROS.update(m.lower() for m in re.findall(r"CREATE\s+(?:OR\s+REPLACE\s+)?MACRO\s+(\w+)", text, re.I))   # the app's own macros may be called by a model-written query
    for stmt in ("SET memory_limit='1GB'", "SET threads=2", "SET max_temp_directory_size='512MB'", "SET enable_external_access=false", "SET lock_configuration=true"): con.execute(stmt)
    LOCKED = True

# PRAGMA parses as a SELECT even behind a comment, and the engine's own catalog functions and settings give away the
# path of the database file, so a model-written query may not name any of them.
# query() and query_table() run SQL held in a string, which would let a query spell those names in pieces, and the
# Postgres-style catalog (pg_settings and the rest of pg_catalog) is a second door to the same settings.
# SQL allows a comment, or the closing quote of a quoted name, between a function's name and its bracket:
# query/**/('...') and "query"('...') both ran before the patterns allowed for it. _CALL matches those forms; a block
# comment is refused outright, because block comments nest and a pattern cannot follow them. Comments are not stripped
# before matching: a -- inside a string would then hide what follows it from the check.
RUNS_SQL = ("query", "query_table", "which_secret", "sql_auto_complete")
BUILD = ("repeat", "lpad", "rpad", "printf", "format", "bar", "string_agg", "group_concat", "listagg", "list", "array_agg", "list_resize", "array_resize", "bitstring", "range", "generate_series")
_CALL = r'(?:\s|"|--[^\n]*(?:\n|$))*\('
INTERNALS = re.compile(r"\b(pragma|pragma_\w+|duckdb_\w+|pg_\w+|current_setting)\b|\b(" + "|".join(RUNS_SQL) + ")" + _CALL + r"|/\*", re.I)

# The engine's memory limit does not cover what one expression builds: a query that repeats a string a million times
# per row, or gathers a huge list, can take gigabytes in a second and get the whole process killed. Three things stand
# in the way: the functions that do this are refused by name, the engine is asked for no more rows than will be
# returned, and a watch on the process's memory stops a query that is growing it fast.
BUILDERS = re.compile(r"\b(" + "|".join(BUILD) + ")" + _CALL + r"|\brecursive\b", re.I)
GROWTH_MB = 500

def calls(sql):
    """The names a statement calls as functions, read with the engine's own tokenizer and not with a pattern, so that
    nothing written between a name and its bracket (a comment, quotes, a line break) can hide the call. Lower case.
    Returns (names written as identifiers, names written as keywords). The tokenizer counts in UTF-8 bytes, so the
    statement is cut as bytes: cut as text, a character of several bytes before a call hid every call after it."""
    raw = sql.encode("utf-8"); toks = duckdb.tokenize(sql); ids, kws = set(), set()
    for i, (off, kind) in enumerate(toks):
        k = str(kind).rsplit(".", 1)[-1]
        if k not in ("identifier", "keyword") or i + 1 >= len(toks): continue
        if not raw[toks[i + 1][0]:].startswith(b"("): continue
        m = re.match(r'"((?:[^"]|"")*)"|([A-Za-z_][\w$]*)', raw[off:toks[i + 1][0]].decode("utf-8", "replace"))
        if m: (ids if k == "identifier" else kws).add((m.group(1).replace('""', '"') if m.group(1) is not None else m.group(2)).lower())
    return ids, kws

# A list of what is forbidden lost three times in two days to a function nobody had listed: query(), then
# json_execute_serialized_sql() (SQL from a string again) and enable_logging() (which could stop the server), then a
# dozen more ways to build a long string. So a model-written query may call only the functions named here and the
# app's own macros. Everything else is refused by name, and the model is told which name, so it can write the query
# another way. The patterns and the lists of forbidden names above stay underneath.
ALLOWED = set("""
count sum avg min max median mode stddev stddev_samp stddev_pop variance var_samp var_pop quantile quantile_cont quantile_disc
any_value first last arg_max arg_min max_by min_by bool_and bool_or count_if corr
row_number rank dense_rank percent_rank cume_dist ntile lag lead first_value last_value nth_value
round floor ceil ceiling trunc abs sign sqrt power pow exp ln log log10 log2 greatest least mod isnan isfinite
coalesce nullif ifnull if nvl
lower upper length len char_length strlen trim ltrim rtrim replace substr substring left right strpos position instr
contains starts_with ends_with prefix suffix concat concat_ws split_part reverse initcap ascii chr
regexp_matches regexp_replace regexp_extract regexp_full_match like_escape ilike_escape
strftime strptime date_trunc datetrunc date_diff datediff date_part datepart date_add date_sub age epoch epoch_ms
year month day week isoyear weekofyear dayofweek dayofyear quarter hour minute second make_date today now current_date last_day
to_timestamp to_days to_hours to_minutes to_months to_years
json_extract json_extract_string json_valid json_array_length json_type json_keys
typeof try_cast cast hash
""".split())
TYPES = set("decimal numeric varchar char bpchar text float double real int integer bigint smallint tinyint hugeint timestamp time date interval boolean".split())   # a type written with its size, DECIMAL(10,2), reads as a name before a bracket
MACROS = set()   # filled by lockdown() from the helper SQL
# Some function names are also SQL keywords (aggregate, checkpoint, map, version), and the tokenizer reports them as
# keywords. Most keywords before a bracket are plain SQL (IN, AS, OVER, FILTER, EXISTS), so a keyword is refused only
# when the engine has a function of that name and it is neither listed above nor here. ARRAY(SELECT ...) is not a
# function, but it gathers a whole subquery into one value, so it is refused with them.
KEYWORDS_OK = set("century decade millennium millisecond microsecond filter row".split())
ENGINE = set()   # every function the engine has, read by lockdown()

PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
def rss_mb():
    try:
        with open("/proc/self/statm") as f: return int(f.read().split()[1]) * PAGE // (1 << 20)
    except (OSError, ValueError, IndexError): return 0

def select(sql, max_rows=100, timeout=6):
    """Run one model-written statement. Guards: locked engine, a single SELECT-type statement that names no engine internals
    and no function that builds huge values, a read-only transaction, a row cap applied inside the engine, a time limit and a memory watch."""
    if not LOCKED: raise RuntimeError("Database is not locked down; refusing to run a model-written query.")
    cur = connect().cursor()
    stmts = cur.extract_statements(sql)
    ids, kws = calls(sql); named = ids | kws
    if len(stmts) != 1 or stmts[0].type != duckdb.StatementType.SELECT or INTERNALS.search(sql) or named & set(RUNS_SQL) or any(re.fullmatch(r"pragma\w*|duckdb_\w+|pg_\w+|current_setting", n) for n in named):
        raise ValueError("Only one read-only SELECT statement over the DIB-Watch tables is allowed. Block comments (/* */) are not allowed either.")
    other = sorted((ids - ALLOWED - TYPES - MACROS) | ((kws & (ENGINE | {"array"})) - ALLOWED - KEYWORDS_OK))
    if other and not (BUILDERS.search(sql) or named & set(BUILD)):
        raise ValueError(f"The function{'s' if len(other) > 1 else ''} {', '.join(other[:6])} may not be used here. Use only ordinary SQL functions (sum, count, avg, min, max, round, coalesce, lower, substr, date_trunc, date_diff, strftime, json_extract_string and the like) and this database's own: usd(), pct(), county_label(). "
                         "A list of columns after a name, as in WITH x(a, b), reads as a function too: name the columns inside the query instead.")
    if BUILDERS.search(sql) or named & set(BUILD):
        raise ValueError("Functions that build long strings or lists (repeat, lpad, rpad, printf, format, string_agg, list, array_agg, range, generate_series) and recursive queries are not allowed. Return plain rows instead.")
    text = re.sub(r";\s*(--[^\n]*\s*)*$", "", stmts[0].query.strip())   # the closing semicolon, and any comment after it
    if not re.match(r"(?is)\s*(describe|show|summarize)\b", text):
        text = f"SELECT * FROM (\n{text}\n) LIMIT {max_rows + 1}"   # on its own lines, so a trailing comment in the query cannot swallow the limit
    why = []; done = threading.Event(); start, eng = rss_mb(), engine_mb()
    def stop(reason): why.append(reason); cur.interrupt()
    def watch():   # the process's growth; or, while background work also grows the process (background()), the engine's own
        probe = connect().cursor()
        while not done.wait(0.05):
            if (engine_mb(probe) - eng if busy() else rss_mb() - start) > GROWTH_MB: stop("memory"); return
    timer = threading.Timer(timeout, stop, ["time"]); timer.start(); threading.Thread(target=watch, daemon=True).start()
    try:
        cur.execute("BEGIN TRANSACTION READ ONLY")
        try:
            cur.execute(text)
            cols = [d[0] for d in cur.description]; rows = cur.fetchmany(max_rows + 1)
        finally: cur.execute("ROLLBACK")
    except duckdb.InterruptException:
        if why and why[0] == "memory": raise ValueError("Query stopped: it was building too much data. Ask for fewer or smaller values.")
        raise ValueError(f"Query stopped after {timeout} seconds. Make it simpler.")
    finally: timer.cancel(); done.set()
    return cols, rows[:max_rows], len(rows) > max_rows

REGISTERED = []
def register(sql):
    """A module's own tables (a feed's detail tables), created when the file is opened. Call at import time."""
    REGISTERED.append(sql)
    if _con is not None:
        with LOCK: _con.execute(sql)

RUNTIME = """
CREATE TABLE IF NOT EXISTS alerts (alert_id VARCHAR PRIMARY KEY, event VARCHAR, severity VARCHAR, headline VARCHAR, effective VARCHAR, expires VARCHAR,
  source VARCHAR, is_replay BOOLEAN, status VARCHAR, first_seen TIMESTAMP, dollars_at_risk DOUBLE, supplier_count INTEGER, county_count INTEGER);
CREATE TABLE IF NOT EXISTS alert_counties (alert_id VARCHAR, fips VARCHAR);
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS kind VARCHAR DEFAULT 'weather';
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS detail VARCHAR;
ALTER TABLE alert_counties ADD COLUMN IF NOT EXISTS amount DOUBLE;
-- The life of an alert (dibwatch/alerts.py). began: when the condition began by the source's own account. first_seen: when
-- this system first stored it. changed_at: when it last changed (opened, back after ending, level raised or lowered); for
-- an alert that was already running when first seen (found_running) the opening is dated at began. closed_at: when it ended.
-- Whether an alert is acknowledged is its status; who did it and when is kept in the accounts file (dibwatch/marks.py).
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS began TIMESTAMP;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS changed_at TIMESTAMP;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS last_change VARCHAR;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS found_running BOOLEAN;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS closed_at TIMESTAMP;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS level VARCHAR;      -- red, orange, yellow or green on one scale for every kind; severity keeps the source's own word
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS lon DOUBLE;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS lat DOUBLE;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS geometry VARCHAR;   -- the event's own area as GeoJSON text, when the source gives one
-- One row per change to a live alert: opened, reopened, raised, lowered, closed, acknowledged. changed_at: the time the
-- change counts from (as alerts.changed_at). recorded_at: this system's clock when it wrote the row.
CREATE TABLE IF NOT EXISTS alert_history (alert_id VARCHAR, changed_at TIMESTAMP, change VARCHAR, level VARCHAR, from_level VARCHAR,
  found_running BOOLEAN, recorded_at TIMESTAMP, note VARCHAR);
CREATE TABLE IF NOT EXISTS news_files (name VARCHAR PRIMARY KEY, state VARCHAR, read_at TIMESTAMP, articles INTEGER, kept INTEGER);
CREATE TABLE IF NOT EXISTS news_articles (url VARCHAR, supplier VARCHAR, seen TIMESTAMP, source VARCHAR, title VARCHAR, title_key VARCHAR, fips VARCHAR, states VARCHAR,
  is_replay BOOLEAN, verdict VARCHAR, category VARCHAR, state_hint VARCHAR, alert_id VARCHAR, PRIMARY KEY (url, supplier));
CREATE TABLE IF NOT EXISTS news_hits (url VARCHAR, fips VARCHAR, seen TIMESTAMP, source VARCHAR, title VARCHAR, title_key VARCHAR, is_replay BOOLEAN, PRIMARY KEY (url, fips));
CREATE TABLE IF NOT EXISTS suppliers (sector VARCHAR, fips VARCHAR, recipient VARCHAR, uei VARCHAR, amount DOUBLE, share_of_county DOUBLE);
CREATE TABLE IF NOT EXISTS awards (sector VARCHAR, fips VARCHAR, award_id VARCHAR, recipient VARCHAR, amount DOUBLE, description VARCHAR, start_date VARCHAR, end_date VARCHAR, internal_id VARCHAR);
CREATE TABLE IF NOT EXISTS all_spend (sector VARCHAR, fips VARCHAR, usa_name VARCHAR, amount DOUBLE, share DOUBLE, rank INTEGER);
CREATE TABLE IF NOT EXISTS all_scores (sector VARCHAR, fips VARCHAR, concentration DOUBLE, workforce DOUBLE, hazard DOUBLE, mfg_share DOUBLE, lf_change DOUBLE, n_disasters INTEGER);
CREATE TABLE IF NOT EXISTS all_suppliers (sector VARCHAR, fips VARCHAR, recipient VARCHAR, uei VARCHAR, amount DOUBLE, share_of_county DOUBLE);
CREATE TABLE IF NOT EXISTS all_awards (sector VARCHAR, fips VARCHAR, award_id VARCHAR, recipient VARCHAR, amount DOUBLE, description VARCHAR, start_date VARCHAR, end_date VARCHAR, internal_id VARCHAR);
CREATE TABLE IF NOT EXISTS fetched (sector VARCHAR, fips VARCHAR, kind VARCHAR, fetched_at TIMESTAMP);
CREATE TABLE IF NOT EXISTS county_series (fips VARCHAR, variable VARCHAR, date VARCHAR, value DOUBLE, source VARCHAR, source_url VARCHAR);
CREATE TABLE IF NOT EXISTS meta (key VARCHAR PRIMARY KEY, value VARCHAR);
"""

def connect():
    global _con
    if _con is None:
        DATA.mkdir(parents=True, exist_ok=True)
        _con = duckdb.connect(str(DB_PATH))
        _con.execute("SET GLOBAL TimeZone='UTC'")   # now() and current_date follow the machine's zone otherwise, and every stored time here is UTC
        _con.execute(RUNTIME)
        for sql in REGISTERED: _con.execute(sql)
    return _con

def close():
    """Close the file once no write is in progress, which folds the write-ahead log into it."""
    global _con
    with LOCK:
        if _con is not None: _con.close(); _con = None

def q(sql, params=None):
    """Read query returning a list of dicts."""
    cur = connect().cursor()
    cur.execute(sql, params or [])
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]

def w(sql, params=None, many=False):
    with _locked():
        cur = connect().cursor()
        (cur.executemany if many else cur.execute)(sql, params or [])

def tx(ops):
    """Several writes as one transaction, so a reader never sees the state in between. ops is a list of (sql, params) or (sql, rows, True)."""
    with _locked():
        cur = connect().cursor(); cur.execute("BEGIN")
        try:
            for sql, params, *many in ops: (cur.executemany if many and many[0] else cur.execute)(sql, params)
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK"); raise

BULK_CHUNK = 500   # rows per statement when the engine is locked, so a poller's write waits no longer than one such statement

def lit(v):
    """One value as SQL literal text, for bulk() in the locked engine. Strings are quoted the standard way (a quote
    doubled; DuckDB reads no backslash escapes in a plain string), so no value can end its literal early."""
    import datetime, math
    if v is None: return "NULL"
    if isinstance(v, bool): return "TRUE" if v else "FALSE"
    if isinstance(v, int): return str(v)
    if isinstance(v, float): return repr(v) if math.isfinite(v) else "NULL"
    if isinstance(v, datetime.datetime): return f"TIMESTAMP '{v.isoformat(sep=' ')}'"
    if isinstance(v, datetime.date): return f"DATE '{v.isoformat()}'"
    return "'" + str(v).replace("\x00", "").replace("'", "''") + "'"

def staged(table, rows):
    """Load rows into a staging table beside a live one, chunk by chunk with the write lock let go between chunks, and
    return the operations for tx() that move them in: INSERT INTO <table> SELECT from the staging table, then drop it.
    Put them in one tx() after the DELETE of the rows they replace, and a reader sees the old rows or the new, never a
    part; the live table is never dropped or renamed, so the views over it stand. The staging table is made afresh
    each time from the live table's columns."""
    s = f"stage_{table}"
    w(f"DROP TABLE IF EXISTS {s}"); w(f"CREATE TABLE {s} AS SELECT * FROM {table} LIMIT 0")
    bulk(s, [tuple(r) for r in rows])
    return [(f"INSERT INTO {table} SELECT * FROM {s}", []), (f"DROP TABLE {s}", [])]

def bulk(table, rows):
    """Fast insert of many rows through a temporary CSV file. After lockdown() the engine cannot read files, so rows go
    in as statements of BULK_CHUNK rows each, and the write lock is let go between two statements: a scheduled refresh
    inside the server (dibwatch/runs.py) loads thousands of rows, and a poller or an acknowledgement waiting to write
    must not wait for all of them. So in the locked engine use it only for a loading table (staged()), or where a
    reader may see the rows arrive in parts."""
    if not rows: return
    if LOCKED:   # as literals: binding 20,000 rows of 24 values took a minute, the same as literal text takes seconds
        for i in range(0, len(rows), BULK_CHUNK):
            w(f"INSERT INTO {table} VALUES " + ",".join("(" + ",".join(map(lit, r)) + ")" for r in rows[i:i + BULK_CHUNK]))
        return
    import csv, os, tempfile
    fd, path = tempfile.mkstemp(suffix=".csv", dir=str(DATA))
    with os.fdopen(fd, "w", newline="") as f:
        csv.writer(f).writerows([["\\N" if v is None else v for v in r] for r in rows])
    quoted = path.replace("'", "''")   # a clone path may hold an apostrophe
    try: w(f"COPY {table} FROM '{quoted}' (FORMAT csv, HEADER false, NULL '\\N')")
    finally: os.unlink(path)

def set_meta(key, value):
    w("INSERT OR REPLACE INTO meta VALUES (?, ?)", [key, str(value)])

def get_meta(key, default=None):
    r = q("SELECT value FROM meta WHERE key = ?", [key])
    return r[0]["value"] if r else default
