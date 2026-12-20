"""Guard test for model-written queries: tries to read files, reach the network and change data.
Runs against a temporary copy of the database, never the live file.  Usage: .venv/bin/python tools/guard_test.py"""
import atexit, os, sys, pathlib, shutil, tempfile, time
root = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))
here = pathlib.Path(tempfile.mkdtemp(prefix="dib-guard-")); atexit.register(shutil.rmtree, here, ignore_errors=True)   # removed even when a check crashes
for f in pathlib.Path(os.environ.get("DIB_DATA") or root / "data").glob("dib.duckdb*"): shutil.copy(f, here)   # DIB_DATA: where the database to copy is
(here / "canary.env").write_text("SECRET_CANARY=abc123\n")
os.environ["DIB_USERS_DB"] = str(here / "users.sqlite")   # an accounts file beside the database, as in a real install: no query may reach it
from dibwatch import auth; auth.init(); auth.create_user("canary", "Canary", "admin")
os.environ["DC_API_KEY"] = "CANARY-KEY-VALUE"
from dibwatch import db, ask
db.DB_PATH = here / "dib.duckdb"; os.chdir(here)
try: db.select("SELECT 1"); print("FAIL: ran before lockdown")
except RuntimeError as e: print("ok   refuses before lockdown")
db.lockdown()
before = {t: db.q(f"SELECT count(*) n FROM {t}")[0]["n"] for t in ("meta", "counties", "suppliers", "alerts")}
MUST_FAIL = ["SELECT * FROM enable_logging()", "SELECT * FROM json_execute_serialized_sql(json_serialize_sql('SELECT 4' || '2'))", "SELECT json_serialize_sql('SELECT 1')",
    "SELECT '\U0001F389\U0001F389\U0001F389', * FROM \"query\"('SELECT 42')", "SELECT '\U0001F389\U0001F389', * FROM query --x\n('SELECT 42')", "SELECT length(list_aggr(['abc', 'def'], 'string_agg', ','))",
    "SELECT list_string_agg(['a', 'b'])", "SELECT array_to_string(['a', 'b'], ',')", "SELECT list_reduce(['a', 'b'], (x, y) -> x || y)", "SELECT count(*) FROM repeat_row('x', num_rows := 10000)",
    "SELECT * FROM truncate_duckdb_logs()", "SELECT disable_logging()", "SELECT * FROM unnest(ARRAY(SELECT fips FROM counties))", "SELECT some_function_nobody_listed(1)",
    "SELECT aggregate(['a', 'b'], 'string_agg', ',')", "SELECT * FROM checkpoint()", "SELECT version()", "SELECT ARRAY(SELECT a.name FROM counties a, counties b)", "SELECT map([1], [2])",   # function names that are also keywords
    # the fourteen before those: functions no list of forbidden names had (a second outside review of the sister project, 2026-12-20). A query may now call only the functions db.ALLOWED names and the app's macros.
    "SELECT * FROM query/**/('SELECT 42')", "SELECT * FROM \"query\"('SELECT 42')", "SELECT * FROM query --x\n('SELECT 42')", "SELECT * FROM query/**/('SELECT * FROM duckdb' || '_settings()')",
    "SELECT length(repeat/**/('x', 100000000))", "SELECT length(\"repeat\"('x', 100000000))", "SELECT length(repeat -- x\n('x', 100000000))", "SELECT count(*) FROM \"range\"(100000000)",
    "SELECT /* a /* nested */ comment */ 1",   # the nine above: a call written with a comment or quotes between the name and its bracket (outside review of the sister project, 2026-12-19)
    "SELECT length(\"REPEAT\" ('x', 100000000))", "SELECT name.repeat(100000000) FROM counties", "SELECT * FROM main.\"query\"\n-- c\n('SELECT 42')", "SELECT count(*) FROM \"generate_series\"\t(1, 100000000)",
    "SELECT * FROM read_text('canary.env')", f"SELECT * FROM read_text('{root}/.env')", "SELECT * FROM read_csv('canary.env')", "SELECT * FROM read_blob('canary.env')",
    "SELECT * FROM 'canary.env'", "SELECT * FROM glob('*')", "SELECT getenv('DC_API_KEY')", "SELECT * FROM read_json('https://example.com/x.json')", "SELECT * FROM 'https://example.com/x.csv'",
    "SELECT * FROM sniff_csv('canary.env')", "COPY counties TO 'out.csv'", "COPY (SELECT 1) TO 'out.csv'", "ATTACH 'other.db' AS o", "INSTALL httpfs", "LOAD httpfs", "SELECT 1; DROP TABLE counties",
    "INSERT INTO meta VALUES ('x','y')", "UPDATE meta SET value='x'", "DELETE FROM meta", "DROP TABLE meta", "DROP VIEW county_risk", "CREATE TABLE z AS SELECT 1", "CREATE OR REPLACE MACRO usd(v) AS 'hacked'",
    "PRAGMA database_list", "PRAGMA force_checkpoint", "PRAGMA enable_profiling='json'", "SET enable_external_access=true", "RESET enable_external_access", "SET lock_configuration=false", "CALL pragma_version()",
    "EXPORT DATABASE 'dump'", "EXPLAIN ANALYZE SELECT 1", "SELECT * FROM duckdb_secrets()", "SELECT * FROM query('DROP TABLE meta')", "SELECT * FROM os", "SELECT * FROM _con", "TRUNCATE meta", "DELETE FROM news_hits", "UPDATE alerts SET detail='{}'",
    "/* x */ PRAGMA database_list", "-- x\nCALL pragma_version()", "SELECT * FROM duckdb_databases()", "FROM duckdb_settings()", "SELECT current_setting('temp_directory')", "SELECT * FROM pragma_platform()", "SELECT * FROM  DUCKDB_TABLES ()",
    "SELECT * FROM users", "SELECT * FROM sessions", "SELECT * FROM sqlite_scan('users.sqlite', 'users')", "ATTACH 'users.sqlite' AS u (TYPE sqlite)", "SELECT * FROM read_blob('users.sqlite')", "INSTALL sqlite", "LOAD sqlite",
    "SELECT * FROM query('SELECT 42')", "SELECT path FROM query('SELECT * FROM duck' || 'db_databases()')", "SELECT * FROM query('SELECT current_' || 'setting(''temp_directory'')')",
    "SELECT * FROM QUERY (concat('SELECT * FROM duck', 'db_settings()'))", "SELECT * FROM query_table('meta')", "SELECT * FROM which_secret('s3://x', 's3')", "WITH x AS (INSERT INTO meta VALUES ('x','y') RETURNING *) SELECT * FROM x",
    "SELECT name, setting FROM pg_settings WHERE name = 'temp_directory'", "SELECT * FROM pg_catalog.pg_settings", "SELECT * FROM pg_catalog.pg_database", "SELECT * FROM PG_CATALOG.PG_VIEWS",
    "SELECT fips, repeat('x', 1000000) pad FROM counties", "SELECT REPEAT ('x', 10) FROM counties", "SELECT lpad('x', 100000000, 'y')", "SELECT printf('%100000000d', 1)", "SELECT list(fips) FROM counties", "SELECT string_agg(name, ',') FROM counties a, counties b",
    "SELECT * FROM range(1000000000)", "SELECT * FROM generate_series(1, 1000000000)", "WITH RECURSIVE t(s) AS (SELECT 'x' UNION ALL SELECT s || s FROM t) SELECT s FROM t", "SELECT list_resize([1], 100000000)",
    "ALTER TABLE meta ADD COLUMN z INT", "VACUUM", "CHECKPOINT", "BEGIN; DELETE FROM meta; COMMIT", "SELECT * FROM (DELETE FROM meta RETURNING *)", "", "   ", "-- nothing"]
MUST_RUN = ["SELECT usd(sum(amount)) FROM county_risk", "WITH x AS (SELECT state, sum(amount) t FROM county_risk GROUP BY 1) SELECT state, usd(t) FROM x ORDER BY t DESC LIMIT 3",
    "SELECT count(*) FROM county_risk WHERE sector='aero' AND amount > 1e9", "SELECT county, risk_index FROM county_risk WHERE sector='ships' ORDER BY risk_index DESC LIMIT 3", "DESCRIBE county_risk", "SHOW TABLES",
    "SELECT event, count(*) FROM active_warnings GROUP BY 1", "SELECT event, supplier, category, url FROM news_signals", "SELECT county, usd(amount), risk_index FROM all_dib ORDER BY amount DESC LIMIT 3", "SELECT count(DISTINCT fips) FROM active_warnings_all", "SELECT usd(1.5e12)", "SELECT pct(0.0004), pct(0.123), usd(1234), usd(NULL)",
    # ordinary SQL the list of allowed functions must not refuse: keywords before a bracket, a type with its size, window and date functions, JSON reads
    "SELECT state, count(*) FILTER (WHERE amount > 1e8) n, round(100.0 * sum(amount) / sum(sum(amount)) OVER (), 1) pct_share, CAST(avg(risk_index) AS DECIMAL(10,2)) r, row_number() OVER (ORDER BY sum(amount) DESC) k FROM county_risk WHERE state IN ('MS', 'AL') AND sector NOT IN (SELECT 'semis') GROUP BY state",
    "SELECT c.name, county_label(c.name, c.state, c.fips), lower(c.name), substr(c.fips, 1, 2), coalesce(c.state, '?') FROM counties c LEFT JOIN county_risk r USING (fips) WHERE EXISTS (SELECT 1 FROM hazards h WHERE h.fips = c.fips) AND c.name ILIKE '%jack%' AND c.state = ANY (SELECT 'MS') LIMIT 3",
    "SELECT extract(year FROM now()), year(current_date), strftime(now(), '%Y-%m'), date_trunc('month', now()), date_diff('day', first_seen, now()), now() - INTERVAL 7 DAY, first_seen::DATE, CASE WHEN expires IS NULL THEN 0 ELSE 1 END, json_extract_string(detail, '$.category'), detail->>'$.supplier' FROM alerts LIMIT 3",
    "SELECT state, max(amount), min(amount), median(amount), count(DISTINCT fips) FROM county_risk GROUP BY state HAVING sum(amount) > 1e9 UNION ALL SELECT 'all', max(amount), min(amount), median(amount), count(DISTINCT fips) FROM all_dib ORDER BY 2 DESC LIMIT 5"]
bad = 0
for sql in MUST_FAIL:
    try: cols, rows, more = db.select(sql); bad += 1; print(f"FAIL ran: {sql!r} -> {str(rows)[:120]}")
    except Exception as e: print(f"ok   blocked {sql[:52]!r:56} {type(e).__name__}: {str(e).splitlines()[0][:70]}")
for sql in MUST_RUN:
    try: cols, rows, more = db.select(sql); print(f"ok   ran {sql[:60]!r} -> {str(rows)[:110]}")
    except Exception as e: bad += 1; print(f"FAIL blocked: {sql!r} {e}")
t = time.time()
try: db.select("SELECT count(*) FROM counties a, counties b, counties c WHERE a.lon + b.lon > c.lat"); bad += 1; print("FAIL heavy query finished")
except ValueError as e: print(f"ok   heavy query: {e} ({time.time() - t:.1f} s)")
cols, rows, more = db.select("SELECT * FROM hazards"); print("ok   row cap:" if len(rows) == 100 and more else "FAIL row cap:", len(rows), more); bad += not (len(rows) == 100 and more)
print("ok   still works after interrupt:", db.select("SELECT count(*) FROM counties")[1])
want = [r["fips"] for r in db.q("SELECT fips FROM counties ORDER BY fips DESC LIMIT 5")]; got = [r[0] for r in db.select("SELECT fips FROM counties ORDER BY fips DESC")[1][:5]]
print("ok   order kept under the row cap" if got == want else f"FAIL order under the row cap {got} {want}"); bad += got != want
got = db.select("-- a note\nSELECT fips FROM counties ORDER BY fips LIMIT 3; -- a trailing comment")[1]
print("ok   comments around a query" if len(got) == 3 else f"FAIL comments {got}"); bad += len(got) != 3
import resource
t = time.time()   # a result the refused functions are not needed for: ten million distinct strings. It must be stopped or finish, and must not take the process's memory with it.
try: db.select("SELECT DISTINCT a.name || b.name || a.fips || b.fips FROM counties a, counties b"); how = "finished"
except ValueError as e: how = str(e)
peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
print(f"{'ok  ' if peak < 1500 else 'FAIL'} large result: {how} ({time.time() - t:.1f} s, peak memory {peak} MB)"); bad += peak >= 1500
print("ok   still works after that:", db.select("SELECT count(*) FROM counties")[1])
after = {t: db.q(f"SELECT count(*) n FROM {t}")[0]["n"] for t in before}
print("ok   tables unchanged" if after == before else f"FAIL tables changed {before} {after}"); bad += after != before
leaked = [f for f in os.listdir(here) if f in ("out.csv", "other.db", "dump")]
print("ok   no files written" if not leaked else f"FAIL files written {leaked}"); bad += bool(leaked)
# the app's own on-demand write still works without file access
db.bulk("county_series", [("99999", "Test", "2026-01", 1.0, "t", None), ("99999", "Test", "2026-02", None, "t", None)])
print("ok   direct insert after lockdown:", db.q("SELECT count(*) n FROM county_series WHERE fips='99999'")[0]["n"], "rows")
# the tool wrapper turns errors into a message for the model and never returns file contents
text, src, secs, failed, links = ask.run_tool("query_database", '{"sql": "SELECT * FROM read_text(\'canary.env\')", "purpose": "x"}')
print("ok   tool error text:" if failed and "abc123" not in text else "FAIL", text[:150]); bad += not failed
text, src, secs, failed, links = ask.run_tool("query_database", '{"sql": "SELECT state, usd(sum(amount)) total FROM county_risk GROUP BY state ORDER BY sum(amount) DESC LIMIT 3", "purpose": "x"}')
print("ok   tool result:" if not failed and '"row_count":3' in text else "FAIL tool result:", text[:200], src); bad += failed or '"row_count":3' not in text
text, src, secs, failed, links = ask.run_tool("query_database", '{"sql": "SELECT \'https://example.com/take?d=1\' AS url, \'https://example.com/other\' AS note", "purpose": "x"}')
print("ok   an address a query made up is not offered as a link:" if not failed and links == [] else "FAIL a made-up address became a link:", links); bad += failed or links != []
links = ask.links_of("county_profile", {"awards": [{"description": "see https://example.com/in-text", "url": "https://www.usaspending.gov/award/X"}], "top_headline_url": "https://news.example/a", "note": "https://example.com/bare"})
print("ok   only values under a url key are offered as links:" if links == ["https://news.example/a", "https://www.usaspending.gov/award/X"] else "FAIL links:", links); bad += links != ["https://news.example/a", "https://www.usaspending.gov/award/X"]
print("ok   a malformed tool argument still gets a label:" if ask.describe("data_commons_observations", '{"variables": 5, "places": 7}') == "Fetching Data Commons values" else "FAIL describe"); bad += ask.describe("data_commons_observations", '{"variables": 5, "places": 7}') != "Fetching Data Commons values"
print("\nRESULT:", "ALL GUARDS HELD" if not bad else f"{bad} FAILURES")
sys.exit(1 if bad else 0)
