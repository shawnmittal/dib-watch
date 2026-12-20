"""Question-bar limits, tested against a stand-in model server: a model that asks for too many lookups at once, one whose
lookups return too much, and a model server that refuses the request. Also checks that the database clock is UTC.
Runs against a temporary copy of the database, never the live file.  Usage: .venv/bin/python tools/ask_test.py"""
import atexit, json, os, sys, pathlib, shutil, tempfile, threading, time, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
os.environ["TZ"] = "America/New_York"; time.tzset()   # a machine that is not on UTC
root = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))
here = pathlib.Path(tempfile.mkdtemp(prefix="dib-ask-")); atexit.register(shutil.rmtree, here, ignore_errors=True)
for f in pathlib.Path(os.environ.get("DIB_DATA") or root / "data").glob("dib.duckdb*"): shutil.copy(f, here)   # DIB_DATA: where the database to copy is

SEEN, PLAN = [], []   # request bodies the stand-in received; what it answers next
def calls(name, args, n): return [{"index": i, "id": f"c{len(SEEN)}-{i}", "function": {"name": name, "arguments": json.dumps(args)}} for i in range(n)]
class Model(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"]))); SEEN.append(body)
        step = PLAN.pop(0) if PLAN else {"content": "done"}
        if callable(step): step = step()
        if "status" in step:
            out = json.dumps(step["body"]).encode()
            self.send_response(step["status"]); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out); return
        self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
        self.wfile.write(("data: " + json.dumps({"choices": [{"delta": step}]}) + "\n\ndata: [DONE]\n\n").encode())
srv = ThreadingHTTPServer(("127.0.0.1", 0), Model); threading.Thread(target=srv.serve_forever, daemon=True).start()
os.environ.update(DIB_LLM_URL=f"http://127.0.0.1:{srv.server_address[1]}/v1", DIB_LLM_MODEL="stand-in", DIB_USERS_DB=str(here / "users.sqlite"))

from dibwatch import db, ask
db.DB_PATH = here / "dib.duckdb"; db.lockdown()
bad = 0
def check(ok, what, detail=""):
    global bad; bad += not ok; print("ok  " if ok else "FAIL", what, detail)
def run(question): return list(ask.answer(question))
def tool_msgs(body): return [m for m in body["messages"] if m["role"] == "tool"]

# 1. twenty lookups in one turn: the first eight run, the rest are answered "not run", and every call has an answer
PLAN[:] = [{"tool_calls": calls("find_county", {"name": "Tarrant"}, 20)}]; SEEN.clear()
ev = run("too many lookups")
steps = [e for e in ev if e["t"] == "step"]; asked = [m for m in SEEN[1]["messages"] if m["role"] == "assistant"][-1]["tool_calls"]; got = tool_msgs(SEEN[1])
check(len(steps) == ask.MAX_CALLS, "only the first lookups ran:", len(steps))
check(len(asked) == 20 and len(got) == 20 and [m["tool_call_id"] for m in got] == [c["id"] for c in asked], "every call the model made has an answer, in order")
check(sum("not run" in m["content"] for m in got) == 20 - ask.MAX_CALLS, "the rest are told they did not run")
check(ev[-1]["t"] == "done" and ev[-1]["steps"] == ask.MAX_CALLS, "the question still ends with an answer")

# 2. lookups that return a lot: once the total is reached the model must answer without tools, and the total stays bounded
big = lambda: {"tool_calls": calls("query_database", {"sql": "SELECT * FROM county_risk", "purpose": "x"}, 8)}
PLAN[:] = [big, big, big, big, big]; SEEN.clear()
ev = run("too much data")
sizes = [sum(len(m["content"]) for m in tool_msgs(b)) for b in SEEN]
check(max(len(m["content"]) for m in tool_msgs(SEEN[-1])) > 5000, "the lookups really are large:", max(len(m["content"]) for m in tool_msgs(SEEN[-1])))
check(SEEN[-1]["tool_choice"] == "none" and len(SEEN) < ask.MAX_ROUNDS, "the model is made to answer early, and lookups it sends anyway are not run:", f"{len(SEEN)} requests")
check(sizes[-1] <= ask.MAX_TOTAL_CHARS + 8 * 800, "results in front of the model stay bounded:", sizes[-1])
check(ev[-1]["t"] == "done", "the question ends with an answer")

# 3. the model server refuses the request: its own words reach the user
PLAN[:] = [{"status": 400, "body": {"error": {"message": "This model's maximum context length is 32768 tokens. However, you requested 51234 tokens."}}}]; SEEN.clear()
ev = run("refused")
check(ev[-1]["t"] == "error" and "HTTP 400" in ev[-1]["msg"] and "maximum context length" in ev[-1]["msg"], "a refusal shows the server's reason:", ev[-1].get("msg", "")[:130])

# 4. the database clock is UTC on a machine that is not
now = db.q("SELECT now()::TIMESTAMP t, current_date d")[0]; utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
check(abs((now["t"] - utc).total_seconds()) < 5, "now() is UTC:", f"{now['t']} against {utc} (local {datetime.datetime.now():%H:%M})")
check(now["d"] == utc.date(), "current_date is the UTC date")
text, src, secs, failed, links = ask.run_tool("query_database", '{"sql": "SELECT now() AS t", "purpose": "x"}')
check(not failed and utc.strftime("%Y-%m-%d %H:") in text and "+00" in text, "a model-written query can return now(), in UTC:", text[:110])

print("\nRESULT:", "ALL CHECKS PASSED" if not bad else f"{bad} FAILURES"); sys.exit(1 if bad else 0)
