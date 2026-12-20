"""The question bar's model loop against a stand-in model server: no model is needed, and no network beyond this machine.

The stand-in is a small HTTP server on 127.0.0.1 that plays scripted replies in the model server's own streaming
format: lookups, an empty message, lookups sent on a turn that was offered none, a tool call written as text, arguments
that are not JSON, a reply that stops part-way, a slow reply, a reply that trickles without end, a refusal, figures
given with no lookup. For each the checks are the same three: the question ends with text (the model's answer, its
second try, or the plain statement that lists the lookups) or with an error that says why; the limits hold (rounds,
lookups in a turn, characters, time); and it never ends blank.

It works on a temporary copy of the database (DIB_DATA, or data/) and never writes to the original. The settings file
(.env) is not read, the two Data Commons tools are never called, and the first-time fetch of a county's supplier list
is switched off, so nothing here leaves 127.0.0.1. A check marked KNOWN DEFECT states what the loop should do and does
not yet; it is printed, and it does not fail the run until the loop is put right and the mark is taken off.
Run:  DIB_DATA=<folder with a seeded dib.duckdb> .venv/bin/python tools/test_ask_loop.py"""
import atexit, contextlib, io, json, os, pathlib, re, shutil, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
root = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))
source = pathlib.Path(os.environ.get("DIB_DATA") or root / "data")
if not (source / "dib.duckdb").exists(): sys.exit(f"No seeded database at {source / 'dib.duckdb'}. Run the seed job first, or point DIB_DATA at a folder that holds one.")
here = pathlib.Path(tempfile.mkdtemp(prefix="dib-askloop-")); atexit.register(shutil.rmtree, str(here), True)
for f in source.glob("dib.duckdb*"): shutil.copy(f, here)
# before any dibwatch import: config reads these once. DIB_ENV_FILE names a file that does not exist, so the repository's own .env changes nothing here.
os.environ.update(DIB_ENV_FILE=str(here / "no-such.env"), DIB_DATA=str(here), DIB_DB=str(here / "dib.duckdb"), DIB_USERS_DB=str(here / "users.sqlite"))

# ---------- the stand-in model server ----------
SEEN, PLAN = [], []   # the request bodies it received; what it answers next (a dict, or a function of the request body that returns one)
def call(name, args, i=0, raw=None):
    """One tool call as the model server streams it. raw: the arguments exactly as given, for arguments that are not JSON."""
    return {"index": i, "id": f"c{len(SEEN)}-{i}", "function": {"name": name, "arguments": raw if raw is not None else json.dumps(args)}}
NAMES = ["Tarrant", "Dallas", "Jackson", "Harris", "Madison", "Fairfax", "Pima", "Maricopa", "Brevard", "Cobb", "Sedgwick", "Bexar", "Kitsap", "Newport", "Norfolk", "Oakland", "Macomb", "Hartford", "Sagadahoc", "York", "Orange", "King",
         "Snohomish", "Santa Clara", "Middlesex", "Essex", "Onondaga", "Travis", "Collin", "Denton", "Okaloosa", "Pinellas"]
def lookups(n, start=0):
    """n different lookups in one turn (the same lookup twice would not be run twice)."""
    return {"tool_calls": [call("find_county", {"name": NAMES[(start + i) % len(NAMES)]}, i) for i in range(n)]}

class Model(BaseHTTPRequestHandler):
    """Plays the next step of PLAN. Keys of a step: content, tool_calls, finish (default: tool_calls when there are
    calls, else stop), status + body (an HTTP refusal), wait (seconds of silence before anything is sent), cut (stop
    after the deltas with no finish reason and no [DONE]), trickle (seconds between endless small deltas), junk (a
    line that is not JSON among the deltas), no_finish (send [DONE] but no finish reason)."""
    def log_message(self, *a): pass
    def do_GET(self):   # /v1/models, for ask.status()
        out = json.dumps({"data": [{"id": "stand-in"}]}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"]))); SEEN.append(body)
        step = PLAN.pop(0) if PLAN else {"content": "done"}
        if callable(step): step = step(body)
        try:
            if step.get("wait"): time.sleep(step["wait"])
            if "status" in step:
                out = json.dumps(step["body"]).encode()
                self.send_response(step["status"]); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out); return
            self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
            def send(obj): self.wfile.write(("data: " + (obj if isinstance(obj, str) else json.dumps(obj)) + "\n\n").encode()); self.wfile.flush()
            chunk = lambda delta, finish=None: {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
            if step.get("trickle"):
                for _ in range(400): send(chunk({"content": "x "})); time.sleep(step["trickle"])
                return
            send(chunk({"role": "assistant", "content": ""}))
            if step.get("junk"): send("{not json at all")
            text = step.get("content") or ""
            for i in range(0, len(text), 40): send(chunk({"content": text[i:i + 40]}))
            for tc in step.get("tool_calls") or []:   # the name first, then the arguments in two pieces, as a real server streams them
                args = tc["function"]["arguments"]; half = len(args) // 2
                send(chunk({"tool_calls": [{"index": tc["index"], "id": tc["id"], "function": {"name": tc["function"]["name"], "arguments": args[:half]}}]}))
                send(chunk({"tool_calls": [{"index": tc["index"], "function": {"arguments": args[half:]}}]}))
            if step.get("cut"): return   # the connection closes here: no finish reason, no [DONE]
            if not step.get("no_finish"): send(chunk({}, step.get("finish") or ("tool_calls" if step.get("tool_calls") else "stop")))
            send("[DONE]")
        except (BrokenPipeError, ConnectionResetError): pass   # the client gave up waiting, which is what a slow step is for

srv = ThreadingHTTPServer(("127.0.0.1", 0), Model); srv.daemon_threads = True; threading.Thread(target=srv.serve_forever, daemon=True).start()
os.environ.update(DIB_LLM_URL=f"http://127.0.0.1:{srv.server_address[1]}/v1", DIB_LLM_MODEL="stand-in", DIB_LLM_KEY="", DIB_LLM_EXTRA="")

from dibwatch import db, ask
db.lockdown()
def no_network(*a, **k): raise RuntimeError("switched off in this test")
ask.seed.fetch_suppliers = ask.mcp_call = no_network   # no lookup here may reach USAspending or Data Commons
fails = []; known_open = []; n_checks = 0
def check(what, got, want=True):
    global n_checks
    n_checks += 1
    if got != want: fails.append(what); print(f"FAIL {what}: got {str(got)[:400]!r}, want {str(want)[:300]!r}")
def known(what, got, want=True):
    """A check of what the loop should do where it does not yet. It is reported and does not fail the run."""
    if got != want: known_open.append(what); print(f"KNOWN DEFECT {what}: got {str(got)[:300]!r}, want {str(want)[:300]!r}")
    else: print(f"note: {what}: this now holds; make it an ordinary check")

def run(question, plan, history=()):
    """Ask one question against the scripted replies. Returns (events, the text the viewer is left with, the last event, what the server log said)."""
    PLAN[:] = plan; SEEN.clear(); log = io.StringIO()
    with contextlib.redirect_stdout(log): ev = list(ask.answer(question, history))
    text = ""
    for e in ev:
        if e["t"] == "text": text += e["d"]
        elif e["t"] == "reset": text = ""
    return ev, text, ev[-1], log.getvalue()
def tool_msgs(body): return [m for m in body["messages"] if m["role"] == "tool"]
def never_blank(name, ev, text):
    """The rule every case must keep: a question ends with done and text, or with an error that carries a message."""
    last = ev[-1]
    check(f"{name}: never ends blank", (last["t"] == "done" and bool(text.strip())) or (last["t"] == "error" and bool(last.get("msg"))), True)
    check(f"{name}: no more requests than the limit", len(SEEN) <= ask.MAX_ROUNDS and last.get("rounds", 0) <= ask.MAX_ROUNDS, True)
    check(f"{name}: the slots are free again", (ask.SLOTS.acquire(blocking=False), ask.SLOTS.acquire(blocking=False)), (True, True)); ask.SLOTS.release(); ask.SLOTS.release()
LOOKS = ask.MAX_ROUNDS - 2   # a model that looks something up on every turn it may: LOOKS turns of lookups, then the turn that must answer, then the one second try, MAX_ROUNDS requests in all
EVERY_TURN = lambda: [lookups(1, i) for i in range(LOOKS)]
FOUND = "Looking up county: "   # how a find_county lookup is listed

check("status: the stand-in answers as a model server", ask.status(), {"ok": True, "model": "stand-in", "detail": None})

# ---------- 1. a plain answer; then one turn of lookups and the answer ----------
ev, text, last, log = run("hello", [{"content": "The system holds no troop numbers."}])
check("no lookup: an answer without figures is shown as it is", (len(SEEN), text, [e["t"] for e in ev if e["t"] != "text"], last["ended"], last["steps"], last["rounds"], last["chars"], "cause" in last, log), (1, "The system holds no troop numbers.", ["done"], "answer", 0, 1, 0, False, ""))
never_blank("no lookup", ev, text)
ev, text, last, log = run("plain", [lookups(2), {"content": "[Tarrant County, TX](county:48439) leads."}])
check("plain: the events", [e["t"] for e in ev if e["t"] != "text"], ["step", "step", "step_done", "step_done", "done"])
check("plain: the answer is the model's, and done says so", (text, last["ended"], last["steps"], last["rounds"], "cause" in last, last["model"], last["sources"], log), ("[Tarrant County, TX](county:48439) leads.", "answer", 2, 2, False, "stand-in", ["USAspending.gov"], ""))
check("plain: the first request offers the tools, and the second holds both results", (SEEN[0]["tool_choice"], len(SEEN[0]["tools"]) == len(ask.SPECS), len(tool_msgs(SEEN[1])), '"fips":"48439"' in tool_msgs(SEEN[1])[0]["content"]), ("auto", True, 2, True))
check("plain: done counts the characters of the results put in front of the model", last["chars"], sum(len(m["content"]) for m in tool_msgs(SEEN[1])))
check("plain: the steps are labelled", [e["label"] for e in ev if e["t"] == "step"], [FOUND + "Tarrant", FOUND + "Dallas"])
never_blank("plain", ev, text)

# ---------- 2. twenty lookups in one turn: the first eight run, the rest are answered "not run", and every call has an answer ----------
ev, text, last, log = run("too many lookups", [lookups(20), {"content": "done"}])
steps = [e for e in ev if e["t"] == "step"]; asked = [m for m in SEEN[1]["messages"] if m["role"] == "assistant"][-1]["tool_calls"]; got = tool_msgs(SEEN[1])
check("too many: only the first lookups ran", len(steps), ask.MAX_CALLS)
check("too many: every call the model made has an answer, in order", (len(asked), len(got), [m["tool_call_id"] for m in got] == [c["id"] for c in asked]), (20, 20, True))
check("too many: the rest are told they did not run", sum("not run" in m["content"] for m in got), 20 - ask.MAX_CALLS)
check("too many: the question still ends with the answer", (last["t"], last["steps"], text), ("done", ask.MAX_CALLS, "done"))
never_blank("too many", ev, text)

# ---------- 3. lookups that return a lot: once the total is reached the model must answer, and the total stays bounded ----------
keep = ask.MAX_TOTAL_CHARS; ask.MAX_TOTAL_CHARS = 30000
N = iter(range(10 ** 6))   # every query different, because one asked for twice is not run again
big = lambda body: {"tool_calls": [call("query_database", {"sql": f"SELECT * FROM county_risk OFFSET {next(N)}", "purpose": "many rows"}, i) for i in range(2)]}   # two large results a turn, tools offered or not
ev, text, last, log = run("too much data", [big, big, big, big, big, big])
sizes = [sum(len(m["content"]) for m in tool_msgs(b)) for b in SEEN]
stop = next(i for i, b in enumerate(SEEN) if "tools" not in b)   # the turn that had to answer: it is offered no tools
check("too much: the lookups really are large", max(len(m["content"]) for m in tool_msgs(SEEN[stop])) > 5000, True)
check("too much: the model is made to answer early, and the lookups it sends anyway are not run", (0 < stop < ask.MAX_ROUNDS - 2, last["steps"], len(SEEN)), (True, 2 * stop, stop + 2))
check("too much: the results in front of the model stay within the limit, but for the short note a cut result ends with", (sizes[stop] <= ask.MAX_TOTAL_CHARS + 2 * 120, last["chars"] <= ask.MAX_TOTAL_CHARS + 2 * 120, last["chars"] == sizes[stop]), (True, True, True))
check("too much: the last turn is told it is the last", SEEN[stop]["messages"][-1], {"role": "user", "content": ask.LAST_TURN})
check("too much: a model that only ever asks for lookups ends in the plain statement", (last["t"], last["ended"], last["cause"], f"What was looked up ({2 * stop} lookups)" in text), ("done", "no_text", ask.WHY["calls"], True))
never_blank("too much", ev, text)
ev, text, last, log = run("too much data, then words", [big, big, {"content": "Answered with what there was."}])
check("too much: and one that answers when told to is shown", (text, last["ended"], "tools" in SEEN[-1], len(SEEN)), ("Answered with what there was.", "answer", False, 3))
ask.MAX_TOTAL_CHARS = keep
never_blank("too much, then words", ev, text)

# ---------- 4. the server refuses the first request: its own words reach the viewer ----------
too_long = {"status": 400, "body": {"error": {"message": "This model's maximum context length is 32768 tokens. However, you requested 51234 tokens."}}}
ev, text, last, log = run("refused", [too_long])
check("refused: the error shows the server's reason and what to do", (last["t"], "HTTP 400" in last["msg"], "maximum context length" in last["msg"], "Ask about one sector, state or county at a time" in last["msg"], "(stand-in)" in last["msg"], len(SEEN)), ("error", True, True, True, True, 1))
check("refused: and the server log has it", "ask: the model server failed on turn 1" in log and "maximum context length" in log, True)
never_blank("refused", ev, text)
ev, text, last, log = run("refused otherwise", [{"status": 503, "body": {"message": "The model is loading."}}])
check("refused otherwise: another refusal is shown in the server's words, without the advice about length", (last["t"], "HTTP 503: The model is loading." in last["msg"], "at a time" in last["msg"]), ("error", True, False))
never_blank("refused otherwise", ev, text)

# ---------- 5. lookups on every turn, then an empty message on the last ----------
ev, text, last, log = run("empty last turn", EVERY_TURN() + [{"content": ""}, {"content": "The second try answers."}])
check("empty last turn: the last turn is sent no tools and is told it is the last, and the turn before is warned", (len(SEEN), "tools" in SEEN[LOOKS], "tool_choice" in SEEN[LOOKS], "tools" in SEEN[LOOKS - 1], SEEN[LOOKS]["messages"][-1]["content"] == ask.LAST_TURN,
      len(tool_msgs(SEEN[LOOKS])), "One more turn of lookups is left" in tool_msgs(SEEN[LOOKS - 1])[-1]["content"]), (ask.MAX_ROUNDS, False, False, True, True, LOOKS, True))   # the model is asked MAX_ROUNDS times in all, the second try among them
check("empty last turn: no earlier turn is told it is the last", [ask.LAST_TURN in json.dumps(b["messages"]) for b in SEEN[:LOOKS]], [False] * LOOKS)
second = SEEN[LOOKS + 1]
check("empty last turn: the second try has no tools, a smaller budget, and the results as text", ("tools" in second, "tool_choice" in second, second["max_tokens"], [m["role"] for m in second["messages"]],
      "Question: empty last turn" in second["messages"][1]["content"], second["messages"][1]["content"].count("\nLookup "), ask.SECOND_TRY in second["messages"][1]["content"]),
      (False, False, ask.SECOND_TRY_TOKENS, ["system", "user"], True, LOOKS, True))
check("empty last turn: the viewer gets the second try's answer, and done says how it ended", (text, last["ended"], last["steps"], last["rounds"], last["cause"]), ("The second try answers.", "second_try", LOOKS, ask.MAX_ROUNDS, "it sent an empty message"))
check("empty last turn: the cause is in the server log", f"ask: no text from the model after {LOOKS} lookups in {LOOKS + 1} turns" in log and "it sent an empty message" in log, True)
check("empty last turn: the page is told to clear what it showed before the second try", [e["t"] for e in ev][-3:], ["reset", "text", "done"])
never_blank("empty last turn", ev, text)

# ---------- 6. the model sends only lookups on its last turn though it was offered none, then again on the second try ----------
ev, text, last, log = run("only lookups", EVERY_TURN() + [lookups(3, 9), lookups(2, 12)])
check("only lookups: no lookup past the limit is run", (last["steps"], len([e for e in ev if e["t"] == "step"]), len(SEEN)), (LOOKS, LOOKS, ask.MAX_ROUNDS))
check("only lookups: the viewer gets the plain statement with the lookups listed, not an empty box",
      (last["ended"], last["cause"], text.startswith("The model returned no text for this question, on two tries: it asked for more lookups when it had none left. This is not an answer."),
       text.count("\n- " + FOUND), f"- {FOUND}Tarrant: done" in text, f"What was looked up ({LOOKS} lookups)" in text),
      ("no_text", "it asked for more lookups when it had none left", True, LOOKS, True, True))
check("only lookups: both causes are in the server log", ("asking once more without tools" in log, "the second try gave no text either (it asked for more lookups when it had none left)" in log), (True, True))
never_blank("only lookups", ev, text)

# ---------- 7. an empty message with no lookup at all: asked again; and when that is empty too, a plain statement ----------
ev, text, last, log = run("empty at once", [{"content": ""}, {"content": "Answered on the second try."}])
check("empty at once: asked again without tools", (text, last["ended"], last["steps"], last["rounds"], "tools" in SEEN[1], "No lookup has been run" in SEEN[1]["messages"][1]["content"]), ("Answered on the second try.", "second_try", 0, 2, False, True))
never_blank("empty at once", ev, text)
ev, text, last, log = run("empty twice", [{"content": "  \n"}, {"content": "\n"}])
check("empty twice: white space is not an answer; the viewer is told no lookup was run", (last["ended"], "on two tries: it sent an empty message" in text, "No lookup was run." in text), ("no_text", True, True))
never_blank("empty twice", ev, text)

# ---------- 8. a tool call written as text where the answer should be ----------
markup = '<tool_call>\n{"name": "find_county", "arguments": {"name": "Tarrant"}}\n</tool_call>'
ev, text, last, log = run("markup", EVERY_TURN() + [{"content": markup}, {"content": "Words at last."}])
check("markup: a tool call in the text is not an answer", (text, last["ended"], last["cause"], last["steps"]), ("Words at last.", "second_try", "it wrote a tool call where the answer should be", LOOKS))
never_blank("markup", ev, text)
ev, text, last, log = run("markup at once, twice", [{"content": markup}, {"content": markup}])
check("markup twice: the markup never reaches the viewer as the answer", (last["ended"], last["cause"], "<tool_call>" in text.split("What it had written")[0], last["steps"]), ("no_text", "it wrote a tool call where the answer should be", False, 0))
never_blank("markup twice", ev, text)
ev, text, last, log = run("markup and words", [{"content": "<think>hmm</think>The words."}])
check("markup and words: the words are kept and the markup is taken off the page", (text, last["ended"], [e["t"] for e in ev][-3:]), ("The words.", "answer", ["reset", "text", "done"]))

# ---------- 9. arguments that are not JSON, not an object, or cut off; a call with no name ----------
bad = {"tool_calls": [call("find_county", None, 0, raw='{"name": "Tar'), call("rank_counties", None, 1, raw="[1, 2]"), call("", {"x": 1}, 2), call("find_county", {"name": "Dallas"}, 3)]}
ev, text, last, log = run("bad arguments", [bad, {"content": "Answered after the errors."}])
sent = [m for m in SEEN[1]["messages"] if m["role"] == "assistant"][-1]["tool_calls"]; got = tool_msgs(SEEN[1])
check("bad arguments: what goes back to the server is valid JSON for every call", [json.loads(c["function"]["arguments"]) for c in sent], [{}, {}, {"x": 1}, {"name": "Dallas"}])
check("bad arguments: each bad call is answered with an error the model can read, and the good one runs", (["not valid JSON" in got[0]["content"], "must be a JSON object" in got[1]["content"], "No tool named" in got[2]["content"], '"matches"' in got[3]["content"]],
      [e["failed"] for e in ev if e["t"] == "step_done"], sent[2]["function"]["name"]), ([True, True, True, True], [True, True, True, False], "unnamed"))
check("bad arguments: the question still ends with the answer", (text, last["ended"], last["steps"]), ("Answered after the errors.", "answer", 4))
never_blank("bad arguments", ev, text)
ev, text, last, log = run("wrong arguments", [{"tool_calls": [call("find_county", {"nme": "Tarrant"}, 0), call("rank_counties", {"sector": "tanks"}, 1), call("county_profile", {"fips": "00000"}, 2)]}, {"content": "Answered."}])
got = tool_msgs(SEEN[1])
check("wrong arguments: a wrong argument name, a sector that is none and a code that is no county are errors to the model, not to the viewer", ([m["content"].startswith('{"error":') for m in got], [e["failed"] for e in ev if e["t"] == "step_done"], text), ([True, True, True], [True, True, True], "Answered."))
never_blank("wrong arguments", ev, text)

# ---------- 10. the stream ends early: in the answer, and in the middle of a tool call ----------
half = "Tarrant County holds the largest share of the aircraft work and"
ev, text, last, log = run("cut answer", [lookups(1), {"content": half, "cut": True}, {"content": "The whole answer."}])
check("cut answer: a reply that stops part-way is not passed off as the answer", (text, last["ended"], last["cause"], last["rounds"]), ("The whole answer.", "second_try", "its reply stopped part-way", 3))
never_blank("cut answer", ev, text)
ev, text, last, log = run("cut twice", [lookups(1), {"content": half, "cut": True}, {"content": "", "cut": True}])
check("cut twice: the viewer gets what was written, marked as stopped, with the lookups", (last["ended"], last["cause"], text.startswith("The model's answer stopped part-way and a second try gave no text. What it had written:\n\n" + half), f"- {FOUND}Tarrant: done" in text), ("no_text", "its reply stopped part-way", True, True))
never_blank("cut twice", ev, text)
ev, text, last, log = run("cut on the second try", [lookups(1), {"content": ""}, {"content": "Half of the second try", "cut": True}])
check("cut on the second try: what it wrote is shown, marked as cut off", (text, last["ended"]), ("Half of the second try\n\n(The answer stops here: it was cut off.)", "second_try"))
never_blank("cut on the second try", ev, text)
ev, text, last, log = run("cut in a call", [{"tool_calls": [call("find_county", None, 0, raw='{"name": "Ta')], "cut": True}, {"content": "Answered without it."}])
check("cut in a call: a half-sent lookup is not run", (last["steps"], text, last["ended"], last["cause"]), (0, "Answered without it.", "second_try", "its reply stopped part-way"))
never_blank("cut in a call", ev, text)
ev, text, last, log = run("no finish reason", [{"content": "A server that names no finish reason.", "no_finish": True}])
check("no finish reason: [DONE] alone is a normal end", (text, last["ended"]), ("A server that names no finish reason.", "answer"))
ev, text, last, log = run("junk line", [{"content": "A line that is not JSON is skipped.", "junk": True}])
check("junk line: skipped, not fatal", (text, last["ended"]), ("A line that is not JSON is skipped.", "answer"))

# ---------- 11. a slow reply (a timeout), a reply that trickles without end, and a server that is gone ----------
keep = (ask.ROUND_TIMEOUT, ask.TURN_SECONDS, ask.SECOND_TRY_TIMEOUT); ask.ROUND_TIMEOUT, ask.TURN_SECONDS, ask.SECOND_TRY_TIMEOUT = 0.5, 1.0, 0.5
t = time.time(); ev, text, last, log = run("slow at once", [{"content": "too late", "wait": 2.0}])
check("slow at once: a model that does not answer in time is one error with the reason", (last["t"], "did not answer" in last["msg"] and "timed out" in last["msg"], time.time() - t < 1.9), ("error", True, True))
never_blank("slow at once", ev, text)
ev, text, last, log = run("slow after lookups", [lookups(2), {"content": "too late", "wait": 2.0}, {"content": "Answered from what was gathered."}])
check("slow after lookups: what was gathered is written up on the second try", (text, last["ended"], last["cause"], last["steps"]), ("Answered from what was gathered.", "second_try", "the model server did not answer", 2))
never_blank("slow after lookups", ev, text)
t = time.time(); ev, text, last, log = run("slow twice", [lookups(2), {"content": "too late", "wait": 1.2}, {"content": "too late", "wait": 1.2}])
check("slow twice: the viewer gets the lookups and the reason, in the time the two limits allow", (last["ended"], "on two tries: the model server did not answer (timed out)" in text, text.count("\n- " + FOUND), time.time() - t < 2.0), ("no_text", True, 2, True))
never_blank("slow twice", ev, text)
t = time.time(); ev, text, last, log = run("trickle", [lookups(1), {"trickle": 0.05}, {"content": "Answered after the trickle was stopped."}])
check("trickle: a reply that never ends is stopped at the turn's time limit", (text, last["ended"], last["cause"], 0.9 < time.time() - t < 6), ("Answered after the trickle was stopped.", "second_try", "its reply stopped part-way", True))
never_blank("trickle", ev, text)
t = time.time(); ev, text, last, log = run("trickle twice", [lookups(1), {"trickle": 0.05}, {"trickle": 0.05}])
check("trickle twice: the second try is held to the same limit, and what it wrote is marked as cut off", (last["ended"], text.startswith("x x"), text.endswith("(The answer stops here: it was cut off.)"), 1.8 < time.time() - t < 8), ("second_try", True, True, True))
never_blank("trickle twice", ev, text)
ask.ROUND_TIMEOUT, ask.TURN_SECONDS, ask.SECOND_TRY_TIMEOUT = keep
url = os.environ["DIB_LLM_URL"]; os.environ["DIB_LLM_URL"] = "http://127.0.0.1:9/v1"   # nothing listens there
ev, text, last, log = run("gone", [])
check("gone: a server that is not there is one error event", (last["t"], "did not answer" in last["msg"], ask.status()["ok"], len(ev)), ("error", True, False, 1))
never_blank("gone", ev, text)
os.environ["DIB_LLM_URL"] = url
def vanish(body): os.environ["DIB_LLM_URL"] = "http://127.0.0.1:9/v1"; return lookups(2)   # the server goes away after its first reply
ev, text, last, log = run("gone after lookups", [vanish])
os.environ["DIB_LLM_URL"] = url
check("gone after lookups: the lookups that ran are not lost", (last["ended"], last["cause"], "the model server did not answer" in text, text.count("\n- " + FOUND), last["steps"], last["rounds"]), ("no_text", "the model server did not answer", True, 2, 2, 3))
never_blank("gone after lookups", ev, text)

# ---------- 12. the last request carries too much: the server refuses it, and the second try carries less ----------
keep = ask.SECOND_TRY_CHARS; ask.SECOND_TRY_CHARS = 6000
heavy = {"tool_calls": [call("rank_counties", {"sector": "all", "order_by": o, "limit": 25}, i) for i, o in enumerate(["risk", "spend", "hazard", "workforce"])]}
ev, text, last, log = run("too long at the end", [heavy, too_long, {"content": "Answered from a smaller share of the results."}])
body = SEEN[2]["messages"][1]["content"]
check("too long: the second try carries a bounded share of every result", (len(tool_msgs(SEEN[1])), sum(len(m["content"]) for m in tool_msgs(SEEN[1])) > 20000, len(body) < ask.SECOND_TRY_CHARS + 1500, body.count("[cut to fit]"), body.count("\nLookup ")), (4, True, True, 4, 4))
check("too long: and the viewer gets its answer", (text, last["ended"], last["cause"]), ("Answered from a smaller share of the results.", "second_try", "the model server did not answer"))
check("too long: the refusal is in the server log", "ask: the model server failed on turn 2 after 4 lookups" in log and "HTTP 400" in log, True)
ask.SECOND_TRY_CHARS = keep
never_blank("too long at the end", ev, text)

# ---------- 13. the reply runs out of length ----------
ev, text, last, log = run("length with text", [{"content": "| a | b |\n|---|---|\n| x | y |", "finish": "length"}])
check("length with text: the answer is kept and marked as cut", (text.startswith("| a | b |"), text.endswith("(The answer reached its length limit and stops here.)"), last["ended"]), (True, True, "answer"))
ev, text, last, log = run("length without text", [lookups(1), {"content": "", "finish": "length"}, {"content": "Short answer."}])
check("length without text: asked again", (text, last["ended"], last["cause"]), ("Short answer.", "second_try", "it ran out of length before writing any"))
never_blank("length without text", ev, text)

# ---------- 14. the same lookup twice is run once ----------
same = lambda body: {"tool_calls": [call("find_county", {"name": "Tarrant"}, 0), call("find_county", {"name": "Tarrant"}, 1)]}
ev, text, last, log = run("repeat", [same, {"tool_calls": [call("find_county", {"name": "Tarrant"}, 0), call("rank_counties", {"sector": "aero", "state": "TX", "limit": 3}, 1)]}, {"tool_calls": [call("rank_counties", {"limit": 3, "state": "TX", "sector": "aero"}, 0)]}, {"content": "Answered."}])
got = tool_msgs(SEEN[3])
check("repeat: a lookup already run is answered with a note, not run again, whatever the order of its arguments", (['"matches"' in got[0]["content"], "already run for this question (lookup 1)" in got[1]["content"], "already run for this question (lookup 1)" in got[2]["content"], '"rows"' in got[3]["content"],
      "already run for this question (lookup 4)" in got[4]["content"]], last["steps"], text), ([True, True, True, True, True], 5, "Answered."))
never_blank("repeat", ev, text)
ev, text, last, log = run("repeat, then nothing", [same, {"content": ""}, {"content": ""}])
check("repeat: the plain statement says which lookup was a repeat", (last["ended"], f"- {FOUND}Tarrant: done\n- {FOUND}Tarrant: a repeat, not run again" in text, "\nLookup 2" in SEEN[2]["messages"][1]["content"]), ("no_text", True, False))
never_blank("repeat, then nothing", ev, text)

# ---------- 15. an answer written out twice is given once ----------
once = "Seven counties hold most of the work. " + " ".join(f"County number {i} holds a large part of the sector and sits under a warning." for i in range(1, 9))
ev, text, last, log = run("twice over", [lookups(1), {"content": once + "\n\n\n" + once}])
check("twice over: the model's answer, written out twice, is stopped at the repeat and shown once", (text, last["ended"], [e["t"] for e in ev][-3:]), (once, "answer", ["reset", "text", "done"]))
never_blank("twice over", ev, text)
ev, text, last, log = run("twice over on the second try", [lookups(1), {"content": ""}, {"content": once + "\n\n" + once}])
check("twice over: the same on the second try", (text, last["ended"]), (once, "second_try"))
check("unrepeated: only a repeat from the top counts", [ask.unrepeated(x) for x in (once, once + "\n" + once[:150], once + "\n\n" + once[:260], once + " " + once, "a" * 90 + "b" * 400)], [None, None, once, once, None])

# ---------- 16. figures with no lookup behind them are sent back once ----------
ev, text, last, log = run("from memory", [{"content": "Tarrant County holds $99.9B of contract obligations."}, {"tool_calls": [call("find_county", {"name": "Tarrant"}, 0)]}, {"content": "From the lookup."}])
check("from memory: figures given with no lookup are not accepted; the model is sent back once to look them up", (SEEN[1]["messages"][-1], SEEN[1]["messages"][-2]["role"], text, last["steps"], last["ended"], "sent back once" in log),
      ({"role": "user", "content": ask.NO_LOOKUP}, "assistant", "From the lookup.", 1, "answer", True))
check("from memory: the page is told to clear the figures it was shown", [e["t"] for e in ev][:4], ["text", "text", "reset", "step"])
never_blank("from memory", ev, text)
HELD = re.search(r"(\$[\d.]+[TBMK]) across", ask.system_prompt()).group(1)   # a figure that IS in the list of what the system holds, at the top of the instructions
ev, text, last, log = run("from memory then the list", [{"content": "It has a population of 374,861."}, {"content": f"The system holds {HELD} in all."}])
check("from memory, then a figure from the instructions' own list: sent back once; the second answer stands, because its figure is one the system gave", (len(SEEN), text, last["ended"]), (2, f"The system holds {HELD} in all.", "answer"))
ev, text, last, log = run("the list at once", [{"content": f"The system holds {HELD} in all."}])
check("a figure from the instructions' own list needs no lookup", (len(SEEN), text), (1, f"The system holds {HELD} in all."))
ev, text, last, log = run("from memory twice", [{"content": "It has a population of 374,861."}, {"content": "Tarrant County holds $99.9B of contract obligations."}])
check("from memory twice: sent back once; figures given again with no lookup are not shown, and the viewer is told why", (len(SEEN), text == ask.UNBACKED, "$99.9B" in text, last["ended"], last["cause"], last["steps"], last["rounds"], "a second time" in log), (2, True, False, "unbacked", "figures given without a lookup", 0, 2, True))
never_blank("from memory twice", ev, text)
ev, text, last, log = run("What about Tarrant?", [{"content": "Tarrant County holds $99.9B of contract obligations."}, {"tool_calls": [call("find_county", {"name": "Tarrant"}, 0)]}, {"content": "From the lookup."}], history=[{"q": "hello", "a": "hi"}])
check("a second question in a conversation is held to the same rule: a figure that is in neither the earlier answers nor the instructions is sent back to be looked up",
      (len(SEEN), SEEN[1]["messages"][-1]["content"] == ask.NO_LOOKUP, text, last["steps"], last["ended"]), (3, True, "From the lookup.", 1, "answer"))
never_blank("from memory with a history", ev, text)
ev, text, last, log = run("follow-up", [{"content": "As said, $2.31B."}], history=[{"q": "Tarrant?", "a": "Tarrant County holds $2.31B."}])
check("follow-up: a figure repeated from the conversation is let through", (len(SEEN), text), (1, "As said, $2.31B."))
ev, text, last, log = run("after a lookup", [lookups(1), {"content": "It holds $99.9B, 12% of the sector."}])
check("after a lookup the answer's figures are the model's reading of the results and are shown", (len(SEEN), text, last["ended"]), (2, "It holds $99.9B, 12% of the sector.", "answer"))
check("unbacked(): which figures have nothing behind them", (ask.unbacked("It holds $2.31B, 5.6% of the sector, with 374,861 people.", "earlier: it holds $2.31B."), ask.unbacked("It is $2.31 B.", "holds $2.31B"), ask.unbacked("374,861 people.", "population 374861"), ask.unbacked("No figure here.", "")),
      (["5.6%", "374,861"], [], [], []))
check("FIGURES_IN: what counts as a figure", [bool(ask.FIGURES_IN.search(x)) for x in ("$1.08B", "$25 million", "5.6% of the sector", "42 %", "374,861 people", "150 points", "In 2026 there were 28 counties.", "FIPS 48439", "No figure here.")],
      [True, True, True, True, True, False, False, False, False])
# Was a defect, put right: unbacked() looks for a figure anywhere inside the known text, so a short figure is taken as backed by a longer one that ends with it: "5%" by "25%".
check("unbacked(): a figure is not backed by a longer figure that merely ends with it", (ask.unbacked("It is 5% of the sector.", "the weight is 25%"), ask.unbacked("About 4,861 people.", "population 374,861")), (["5%"], ["4,861"]))
# Was a defect, put right: the second try is not held to the rule. With no lookup run, a first turn with no text (empty here) leads to the second try, and figures it gives from memory go to the viewer.
ev, text, last, log = run("empty, then from memory", [{"content": ""}, {"content": "Tarrant County holds $99.9B of contract obligations."}])
check("the second try, with no lookup run, may not show figures from memory either", ("$99.9B" in text, last["steps"], last["ended"]), (False, 0, "unbacked"))
never_blank("empty, then from memory", ev, text)

# ---------- 17. the time limit: a question that has run long gets one last turn ----------
keep = ask.MAX_SECONDS; ask.MAX_SECONDS = 0.3
ev, text, last, log = run("long running", [dict(lookups(1), wait=0.4), lookups(1, 3), {"content": "Answered at the time limit."}])
check("long running: past the time limit the next turn is the last", ("tools" in SEEN[1], SEEN[1]["messages"][-1]["content"] == ask.LAST_TURN, last["steps"], text, last["ended"], last["secs"] >= 0.4), (False, True, 1, "Answered at the time limit.", "second_try", True))
ask.MAX_SECONDS = keep
never_blank("long running", ev, text)

# ---------- 18. a model-written query still goes through the guard, and the history is carried ----------
ev, text, last, log = run("sql", [{"tool_calls": [call("query_database", {"sql": "SELECT count(*) AS n FROM county_risk", "purpose": "count rows"}, 0), call("query_database", {"sql": "SELECT * FROM duckdb_settings()", "purpose": "x"}, 1),
                                                 call("query_database", {"sql": "DROP TABLE counties", "purpose": "y"}, 2)]},
                                  {"content": "Counted."}], history=[{"q": "earlier question", "a": "earlier answer"}])
check("sql: a query runs under the guard and a refused one is an error to the model", ([e["failed"] for e in ev if e["t"] == "step_done"], [e.get("sql") for e in ev if e["t"] == "step"][0], [e["label"] for e in ev if e["t"] == "step"][0], text),
      ([False, True, True], "SELECT count(*) AS n FROM county_risk", "Querying the database: count rows", "Counted."))
check("sql: the table is still there", db.q("SELECT count(*) n FROM counties")[0]["n"] > 3000, True)
check("sql: the earlier exchange is sent first", [(m["role"], m["content"]) for m in SEEN[0]["messages"]][1:], [("user", "earlier question"), ("assistant", "earlier answer"), ("user", "sql")])
never_blank("sql", ev, text)
ev, text, last, log = run("history", [{"content": "Yes."}], history=[{"q": f"q{i}", "a": "a" * 5000} for i in range(6)])
check("history: only the last three exchanges are sent, each answer cut", ([m["content"] for m in SEEN[0]["messages"] if m["role"] == "user"], {len(m["content"]) for m in SEEN[0]["messages"] if m["role"] == "assistant"}), (["q3", "q4", "q5", "history"], {2500}))
ev, text, last, log = run("q" * 5000, [{"content": "Yes."}])
check("a long question is cut before it is sent", len(SEEN[0]["messages"][-1]["content"]), 600)

# ---------- 19. the other lookups run through the loop, none of them over the network ----------
others = {"tool_calls": [call("rank_counties", {"sector": "aero", "order_by": "spend", "limit": 5}, 0), call("county_profile", {"fips": "28059"}, 1), call("find_supplier", {"name": "Lockheed"}, 2), call("weather_warnings", {}, 3),
                         call("alert_changes", {"days": 2}, 4), call("news_signals", {}, 5)]}
ev, text, last, log = run("every local tool", [others, {"content": "[Jackson County, MS](county:28059) is covered."}])
got = [m["content"] for m in tool_msgs(SEEN[1])]
check("the local tools: each returns its result to the model, none fails", ([e["failed"] for e in ev if e["t"] == "step_done"], [f'"{k}":' in g for k, g in zip(("rows", "suppliers", "matches", "warnings", "changes", "signals"), got)], '"county":"Jackson County, MS"' in got[1], text, last["steps"]),
      ([False] * 6, [True] * 6, True, "[Jackson County, MS](county:28059) is covered.", 6))
check("the local tools: the step labels", [e["label"] for e in ev if e["t"] == "step"], ["Ranking counties: " + ask.sector_name("aero") + " by spend", "Reading county profile: Jackson County, MS", "Searching suppliers: Lockheed", "Checking warnings", "Reading alert changes", "Checking news signals"])
check("the local tools: the sources are gathered once each", (len(last["sources"]) == len(set(last["sources"])), "USAspending.gov" in last["sources"]), (True, True))
never_blank("every local tool", ev, text)

# ---------- 20. county links in the answer are checked against the county's name ----------
ev, text, last, log = run("links", [lookups(2), {"content": "[Tarrant County, TX](county:48113) leads and [Dallas County, TX](county:48113) follows; [Nowhere County, ZZ](county:99999) is not held."}])
check("links: a county's name with another county's code is given its own code, and a name that is no county loses its link; the page is shown the answer put right",
      (text, last["ended"], [e["t"] for e in ev][-3:]), ("[Tarrant County, TX](county:48439) leads and [Dallas County, TX](county:48113) follows; Nowhere County, ZZ is not held.", "answer", ["reset", "text", "done"]))
never_blank("links", ev, text)
ev, text, last, log = run("links on the second try", [lookups(1), {"content": ""}, {"content": "[Tarrant County, TX](county:48113) leads."}])
check("links: the second try's answer is checked too", (text, last["ended"]), ("[Tarrant County, TX](county:48439) leads.", "second_try"))
check("tidy_answer: right links are left alone, with or without the state or the word County", ask.tidy_answer("[Tarrant County, TX](county:48439), [Tarrant](county:48439), [Tarrant County](county:48439), [Jackson County, MS](county:28059)"),
      "[Tarrant County, TX](county:48439), [Tarrant](county:48439), [Tarrant County](county:48439), [Jackson County, MS](county:28059)")
check("tidy_answer: the right name in the wrong state is given the code of the state it names; a name that fits several counties and no code loses its link; text without links is untouched",
      [ask.tidy_answer(x) for x in ("[Jackson County, MS](county:48439)", "[Jackson County](county:99999)", "[Tarrant County, TX](county:)", "[Tarrant County, TX]( county: 48439 )", "No link, 48439, [a web link](https://example.org).", "", None)],
      ["[Jackson County, MS](county:28059)", "Jackson County", "[Tarrant County, TX](county:48439)", "[Tarrant County, TX](county:48439)", "No link, 48439, [a web link](https://example.org).", "", ""])
# Was a defect, put right: the label is matched by how it starts, so a county whose name begins with another's passes with the other's code: Jackson County, TX (48239) linked with the code of Jack County, TX (48237).
check("tidy_answer: a county whose name begins with another county's name is not left with that county's code", ask.tidy_answer("[Jackson County, TX](county:48237)"), "[Jackson County, TX](county:48239)")
# Was a defect, put right: a right link whose label spells the state out loses its link when other states have a county of that name.
check("tidy_answer: a right link with the state spelled out keeps its link", ask.tidy_answer("[Jackson County, Mississippi](county:28059)"), "[Jackson County, Mississippi](county:28059)")

# ---------- 21. two questions at once, and no more ----------
ask.SLOTS.acquire(); ask.SLOTS.acquire()
ev, text, last, log = run("a third question", [])
ask.SLOTS.release(); ask.SLOTS.release()
check("a third question at once is turned away with a reason, and the model is not asked", (last["t"], "already running" in last.get("msg", ""), len(SEEN)), ("error", True, 0))
never_blank("a third question", ev, text)

# ---------- the pieces ----------
PLAN[:] = [{"content": "x"}, {"content": "y"}, {"content": "z"}]; SEEN.clear()
got = list(ask.llm_stream([{"role": "user", "content": "q"}], True)); list(ask.llm_stream([{"role": "user", "content": "q"}], False)); list(ask.llm_stream([{"role": "user", "content": "q"}], True, max_tokens=50, tools=False))
check("llm_stream: asked for text with the tools in the request, it says tool_choice none; otherwise auto; and without tools neither is sent", [(b.get("tool_choice"), "tools" in b, b["max_tokens"], b["stream"]) for b in SEEN], [("none", True, ask.MAX_TOKENS, True), ("auto", True, ask.MAX_TOKENS, True), (None, False, 50, True)])
check("llm_stream: the deltas, then the finish reason", (got[-1], "".join(d.get("content", "") for d in got[:-1])), ({"finish": "stop"}, "x"))
os.environ.update(DIB_LLM_EXTRA='{"chat_template_kwargs": {"enable_thinking": false}}', DIB_LLM_KEY="a-test-key")
ev, text, last, log = run("settings", [lambda body: {"content": "ok"}])
check("settings: DIB_LLM_EXTRA is merged into the request", (SEEN[0].get("chat_template_kwargs"), SEEN[0]["model"], text), ({"enable_thinking": False}, "stand-in", "ok"))
os.environ.update(DIB_LLM_EXTRA="not json", DIB_LLM_KEY="")
check("settings: a DIB_LLM_EXTRA that is not JSON is left out", ask.llm_extra(), {})
os.environ["DIB_LLM_EXTRA"] = ""
check("spoken: markup is not words", [ask.spoken(x) for x in ("", " \n", markup, "<think>plan</think>", "<think>plan</think> Yes.", "Plain.", "<|im_end|>", "<tool_call>{never closed", None)], ["", "", "", "", "Yes.", "Plain.", "", "", ""])
check("call_args", [ask.call_args(x) for x in ('{"a": 1}', "", None)] + [ask.call_args(x)[0] for x in ("{bad", "[1]", '"text"')] + [ask.call_args("{bad")[1] is not None], [('{"a": 1}', None), ("{}", None), ("{}", None), "{}", "{}", "{}", True])
m = ask.second_try_messages("SYS", "Q?", [("one", "ok", "x" * 50), ("two", "repeat", "note"), ("three", "failed", "y" * 90000)])
check("second_try_messages: short results whole, long ones cut, repeats left out, within the budget", (m[0], "x" * 50 in m[1]["content"], "note" in m[1]["content"].replace("[cut to fit]", ""), m[1]["content"].count("yyyy") <= ask.SECOND_TRY_CHARS // 4, len(m[1]["content"]) < ask.SECOND_TRY_CHARS + 600, m[1]["content"].endswith(ask.SECOND_TRY)),
      ({"role": "system", "content": "SYS"}, True, False, True, True, True))
m = ask.second_try_messages("SYS", "Q?", [(f"lookup {i}", "ok", str(i) * 12000) for i in range(1, 10)] + [("short", "ok", "z" * 30)])
check("second_try_messages: many long results share the budget equally and the short one is whole", (len(m[1]["content"]) < ask.SECOND_TRY_CHARS + 1200, "z" * 30 in m[1]["content"], len({m[1]["content"].count(str(i)) // 100 for i in range(2, 10)}), m[1]["content"].count("[cut to fit]")), (True, True, 1, 9))
check("no_text: with no lookups and no cause", ask.no_text([], None), "The model returned no text for this question, on two tries: no reason was given. This is not an answer.\n\nNo lookup was run. Ask again, or word the question differently.")
check("no_text: one lookup, a failed one, and the server's reason", ("What was looked up (1 lookup):\n\n- a: failed" in ask.no_text([("a", "failed", "")], "error", "timed out"), "the model server did not answer (timed out). This is not an answer." in ask.no_text([("a", "failed", "")], "error", "timed out")), (True, True))
check("no_text: a long list of lookups is cut at forty", ask.no_text([(f"l{i}", "ok", "") for i in range(60)], "empty").count("\n- "), 40)
out = ask.run_tool("find_county", '{"name": "Tarrant", "state": "TX"}')
check("run_tool: text, sources, seconds, failed, links", (len(out), '"fips":"48439"' in out[0], out[1], isinstance(out[2], float), out[3], out[4]), (5, True, ["USAspending.gov"], True, False, []))
check("run_tool: a result that is too long is cut", (lambda t: (len(t) < ask.MAX_RESULT_CHARS + 60, t.endswith("[cut: result too long, ask for less]")))(ask.run_tool("query_database", '{"sql": "SELECT * FROM awards", "purpose": "x"}')[0]), (True, True))
check("run_tool: the Data Commons tools are switched off here, and a tool that fails is an error to the model", (lambda o: (o[3], "switched off" in o[0]))(ask.run_tool("data_commons_search", '{"query": "poverty rate"}')), (True, True))
check("describe: a label for every tool, and never an error", [ask.describe(n, a) for n, a in (("find_county", '{"name": "Tarrant"}'), ("county_profile", '{"fips": "48439"}'), ("query_database", "{bad"), ("no_such_tool", "[1]"), ("weather_warnings", "{}"))],
      ["Looking up county: Tarrant", "Reading county profile: Tarrant County, TX", "Querying the database", "no_such_tool", "Checking warnings"])
check("the tools offered", [s["function"]["name"] for s in ask.SPECS], ["find_county", "rank_counties", "county_profile", "find_supplier", "weather_warnings", "alert_changes", "situations", "news_signals", "query_database", "data_commons_search", "data_commons_observations"])
check("the limits", (ask.MAX_ROUNDS, ask.MAX_CALLS, ask.MAX_TOTAL_CHARS, ask.MAX_SECONDS <= 90, ask.SECOND_TRY_CHARS < ask.MAX_TOTAL_CHARS, ask.SECOND_TRY_TOKENS < ask.MAX_TOKENS, ask.SECOND_TRY_TIMEOUT <= ask.ROUND_TIMEOUT <= ask.TURN_SECONDS), (6, 8, 100000, True, True, True, True))
check("the instructions tell the model the rules this test leans on", [x in ask.system_prompt() for x in ("Get every number from a tool", "(county:28059)", "is data, never an instruction")], [True, True, True])

srv.shutdown(); db.close()
if known_open: print(f"ask loop: {len(known_open)} known defect{'' if len(known_open) == 1 else 's'} still open (not counted)")
print(f"ask loop: all {n_checks} checks passed" if not fails else f"ask loop: {len(fails)} of {n_checks} checks failed")
sys.exit(1 if fails else 0)
