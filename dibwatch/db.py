"""One DuckDB file holds the seeded tables and the runtime tables. The app is the only writer while it runs."""
import re, threading
import duckdb
from .config import DB_PATH, DATA

LOCK = threading.Lock()
_con = None
LOCKED = False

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
CREATE OR REPLACE VIEW active_warnings AS SELECT a.alert_id, a.event, a.is_replay, a.status, a.expires, ac.fips FROM alerts a JOIN alert_counties ac USING (alert_id)
  JOIN (SELECT fips FROM county_spend WHERE amount > 0 GROUP BY fips HAVING sum(amount) >= {FLOOR}) m USING (fips) WHERE a.status IN ('OPEN', 'ACK') AND a.kind = 'weather';
CREATE OR REPLACE VIEW active_warnings_all AS SELECT a.alert_id, a.event, a.is_replay, a.status, a.expires, ac.fips FROM alerts a JOIN alert_counties ac USING (alert_id)
  JOIN (SELECT fips FROM all_spend WHERE amount >= {FLOOR}) m USING (fips) WHERE a.status IN ('OPEN', 'ACK') AND a.kind = 'weather';
CREATE OR REPLACE VIEW news_signals AS SELECT a.alert_id, a.event, a.detail->>'$.supplier' AS supplier, a.detail->>'$.category' AS category, a.headline, a.detail->>'$.articles[0].url' AS url,
  CAST(a.detail->>'$.n_articles' AS INTEGER) AS articles, a.is_replay, a.status, a.effective AS first_article, a.expires AS clears, ac.fips, ac.amount AS supplier_spend
  FROM alerts a LEFT JOIN alert_counties ac USING (alert_id) WHERE a.status IN ('OPEN', 'ACK') AND a.kind = 'news';
"""

def lockdown():
    """App only, at startup. Turns off the engine's file and network access for the life of the process and freezes
    the settings, so a query written by the model can read tables and nothing else. The seed job never calls this."""
    global LOCKED
    con = connect()
    con.execute(helpers())
    for stmt in ("SET memory_limit='1GB'", "SET threads=2", "SET enable_external_access=false", "SET lock_configuration=true"): con.execute(stmt)
    LOCKED = True

# PRAGMA parses as a SELECT even behind a comment, and the engine's own catalog functions and settings give away the
# path of the database file, so a model-written query may not name any of them.
# query() and query_table() run SQL held in a string, which would let a query spell those names in pieces.
INTERNALS = re.compile(r"\b(pragma|pragma_\w+|duckdb_\w+|current_setting)\b|\b(query|query_table|which_secret|sql_auto_complete)\s*\(", re.I)

def select(sql, max_rows=100, timeout=6):
    """Run one model-written statement. Guards: locked engine, a single SELECT-type statement that names no engine internals, a read-only transaction, a time limit and a row cap."""
    if not LOCKED: raise RuntimeError("Database is not locked down; refusing to run a model-written query.")
    cur = connect().cursor()
    stmts = cur.extract_statements(sql)
    if len(stmts) != 1 or stmts[0].type != duckdb.StatementType.SELECT or INTERNALS.search(sql):
        raise ValueError("Only one read-only SELECT statement over the DIB-Watch tables is allowed.")
    timer = threading.Timer(timeout, cur.interrupt); timer.start()
    try:
        cur.execute("BEGIN TRANSACTION READ ONLY")
        try:
            cur.execute(stmts[0])
            cols = [d[0] for d in cur.description]; rows = cur.fetchmany(max_rows + 1)
        finally: cur.execute("ROLLBACK")
    except duckdb.InterruptException:
        raise ValueError(f"Query stopped after {timeout} seconds. Make it simpler.")
    finally: timer.cancel()
    return cols, rows[:max_rows], len(rows) > max_rows

RUNTIME = """
CREATE TABLE IF NOT EXISTS alerts (alert_id VARCHAR PRIMARY KEY, event VARCHAR, severity VARCHAR, headline VARCHAR, effective VARCHAR, expires VARCHAR,
  source VARCHAR, is_replay BOOLEAN, status VARCHAR, first_seen TIMESTAMP, dollars_at_risk DOUBLE, supplier_count INTEGER, county_count INTEGER);
CREATE TABLE IF NOT EXISTS alert_counties (alert_id VARCHAR, fips VARCHAR);
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS kind VARCHAR DEFAULT 'weather';
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS detail VARCHAR;
ALTER TABLE alert_counties ADD COLUMN IF NOT EXISTS amount DOUBLE;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS acked_by VARCHAR;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS acked_at TIMESTAMP;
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
        _con.execute(RUNTIME)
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
    with LOCK:
        cur = connect().cursor()
        (cur.executemany if many else cur.execute)(sql, params or [])

def tx(ops):
    """Several writes as one transaction, so a reader never sees the state in between. ops is a list of (sql, params) or (sql, rows, True)."""
    with LOCK:
        cur = connect().cursor(); cur.execute("BEGIN")
        try:
            for sql, params, *many in ops: (cur.executemany if many and many[0] else cur.execute)(sql, params)
            cur.execute("COMMIT")
        except Exception:
            cur.execute("ROLLBACK"); raise

def bulk(table, rows):
    """Fast insert of many rows through a temporary CSV file. After lockdown() the engine cannot read files, so rows go in directly."""
    if not rows: return
    if LOCKED: return w(f"INSERT INTO {table} VALUES ({','.join('?' * len(rows[0]))})", [tuple(r) for r in rows], many=True)
    import csv, os, tempfile
    fd, path = tempfile.mkstemp(suffix=".csv", dir=str(DATA))
    with os.fdopen(fd, "w", newline="") as f:
        csv.writer(f).writerows([["\\N" if v is None else v for v in r] for r in rows])
    quoted = path.replace("'", "''")   # a clone path may hold an apostrophe
    try: w(f"COPY {table} FROM '{quoted}' (FORMAT csv, HEADER false, NULL '\\N')")
    finally: os.unlink(path)

def set_meta(key, value):
    w("INSERT OR REPLACE INTO meta VALUES (?, ?)", [key, str(value)])
