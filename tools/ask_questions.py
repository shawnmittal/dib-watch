"""The question set for the question bar, run through the REAL model. A tool for the maintainer, not an offline test:
it needs the model server named in .env (DIB_LLM_URL and the rest) and takes a few minutes.

For each question in tools/ask_questions.json it runs ask.answer() and prints one row: seconds, model turns, lookups,
characters of results gathered, lookups that failed (a model-written query the engine or the guard refused, most
often), how it ended (answer, second_try or no_text; see ask.answer), whether the answer has text, and whether the
facts that must hold do (the "must", "any" and "must_not" patterns, and "max_secs"). It ends
with the totals and exits 1 when an answer was blank or a check failed.

It works on a temporary copy of the database (DIB_DATA, or data/) and never writes to the original. At most two
questions run at once, which is also the question bar's own limit; the model server is shared.

Run:  .venv/bin/python tools/ask_questions.py                     every question
      .venv/bin/python tools/ask_questions.py --only hint_hii,sql_count
      .venv/bin/python tools/ask_questions.py --out /some/folder   also keep each answer and its events as JSON
      .venv/bin/python tools/ask_questions.py --env /path/to/.env  read the model settings from another file
      .venv/bin/python tools/ask_questions.py --one               one question at a time (cleaner timings)
      .venv/bin/python tools/ask_questions.py --rounds 2          give the model fewer turns, to see how the last turn and the second try behave"""
import argparse, atexit, json, os, pathlib, re, shutil, sys, tempfile, threading, time
from concurrent.futures import ThreadPoolExecutor
root = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(root))
ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
ap.add_argument("--only", default="", help="comma-separated question ids")
ap.add_argument("--out", default="", help="folder for one JSON file per question")
ap.add_argument("--env", default="", help="a .env file to read the model settings from (default: the repository's)")
ap.add_argument("--one", action="store_true", help="one question at a time")
ap.add_argument("--rounds", type=int, default=0, help="model turns a question may take, in place of ask.MAX_ROUNDS")
ap.add_argument("--file", default=str(root / "tools" / "ask_questions.json"), help="the question file")
args = ap.parse_args()

source = pathlib.Path(os.environ.get("DIB_DATA") or root / "data") / "dib.duckdb"
if not source.exists(): sys.exit(f"No seeded database at {source}. Run the seed job first, or point DIB_DATA at a folder that holds one.")
here = pathlib.Path(tempfile.mkdtemp(prefix="dib-askq-")); atexit.register(shutil.rmtree, str(here), True)
for f in source.parent.glob("dib.duckdb*"): shutil.copy(f, here)
os.environ["DIB_DATA"] = str(here); os.environ.pop("DIB_DB", None)   # before any dibwatch import: config reads it once
if args.env:   # the settings hold a key: they are read, never printed
    for line in pathlib.Path(args.env).read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1); os.environ.setdefault(k.strip(), v.strip())
from dibwatch import ask, config as C
from dibwatch import db
db.lockdown()
if args.rounds: ask.MAX_ROUNDS = max(1, args.rounds)
st = ask.status()
if not st["ok"]: sys.exit(f"The model is not reachable ({st['model']}): {st['detail']}. This tool needs it; the offline test is tools/ask_test.py.")

# time spent inside the model, turn by turn, without changing what is sent
turns = threading.local(); real_stream = ask.llm_stream
def timed_stream(messages, final, **kw):
    t = time.time(); rec = {"final": final, "tools": kw.get("tools", True), "chars_in": sum(len(str(m.get("content") or "")) for m in messages)}; turns.list.append(rec)
    try:
        for d in real_stream(messages, final, **kw):
            if len(d) == 1 and "finish" in d: rec["finish"] = d["finish"]
            yield d
    finally: rec["secs"] = round(time.time() - t, 1)
ask.llm_stream = timed_stream

def checks(item, text, secs):
    """The names of the checks that failed."""
    bad = []; has = lambda pat: re.search(pat, text, re.I | re.S) is not None
    bad += [f"missing /{p}/" for p in item.get("must", []) if not has(p)]
    if item.get("any") and not any(has(p) for p in item["any"]): bad.append("none of " + " | ".join(item["any"]))
    bad += [f"has /{p}/" for p in item.get("must_not", []) if has(p)]
    if item.get("max_secs") and secs > item["max_secs"]: bad.append(f"over {item['max_secs']} s")
    return bad

def run(item):
    turns.list = []; t = time.time(); ev = []; text = ""
    try:
        for e in ask.answer(item["q"]): ev.append(e)
    except Exception as e: ev.append({"t": "error", "msg": f"crashed: {type(e).__name__}: {e}"[:300]})
    for e in ev:
        if e["t"] == "text": text += e["d"]
        elif e["t"] == "reset": text = ""
    secs = round(time.time() - t, 1); last = ev[-1] if ev else {}
    if last.get("t") == "error": text = ""
    out = {"id": item["id"], "q": item["q"], "seconds": secs, "turns": len(turns.list), "lookups": sum(1 for e in ev if e["t"] == "step"), "failed": sum(1 for e in ev if e["t"] == "step_done" and e.get("failed")), "chars": last.get("chars"),
           "ended": last.get("ended") or last.get("t") or "nothing", "error": last.get("msg"), "cause": last.get("cause"), "nonempty": bool(text.strip()),
           "model_secs": round(sum(r.get("secs", 0) for r in turns.list), 1), "lookup_secs": round(sum(e.get("secs", 0) for e in ev if e["t"] == "step_done"), 1),
           "failed_checks": checks(item, text, secs) if text.strip() else ["no text"], "answer": text, "turn_log": turns.list, "events": ev}
    if args.out: pathlib.Path(args.out).mkdir(parents=True, exist_ok=True); (pathlib.Path(args.out) / f"{item['id']}.json").write_text(json.dumps(out, default=str, indent=1))
    return out

items = json.load(open(args.file))["questions"]
if args.only: items = [x for x in items if x["id"] in args.only.split(",")]
print(f"{len(items)} questions, model {st['model']}, {'one' if args.one else 'two'} at a time, {ask.MAX_ROUNDS} turns a question\n")
print(f"{'id':<20} {'secs':>6} {'model':>6} {'turns':>5} {'lookups':>7} {'failed':>6} {'chars':>7}  {'ended':<10} {'text':<5} checks")
rows = []
with ThreadPoolExecutor(1 if args.one else 2) as ex:
    for r in ex.map(run, items):
        rows.append(r)
        print(f"{r['id']:<20} {r['seconds']:>6} {r['model_secs']:>6} {r['turns']:>5} {r['lookups']:>7} {r['failed']:>6} {str(r['chars'] if r['chars'] is not None else '-'):>7}  {r['ended']:<10} {'yes' if r['nonempty'] else 'NO':<5} "
              + ("ok" if not r["failed_checks"] else "FAIL: " + "; ".join(r["failed_checks"])) + (f"  [{r['error'] or r['cause']}]" if r["error"] or r["cause"] else ""), flush=True)
lost = sum(r["failed"] for r in rows); blank = [r["id"] for r in rows if not r["nonempty"]]; failed = [r["id"] for r in rows if r["failed_checks"]]
secs = sorted(r["seconds"] for r in rows)
print(f"\n{len(rows)} questions: {len(rows) - len(blank)} with text, {len(blank)} blank{' (' + ', '.join(blank) + ')' if blank else ''}; {len(rows) - len(failed)} passed their checks, {len(failed)} did not"
      + (f" ({', '.join(failed)})" if failed else "") + f". {lost} lookups failed. Seconds: median {secs[len(secs) // 2] if secs else 0}, longest {secs[-1] if secs else 0}, total {round(sum(secs), 1)}.")
db.close()
sys.exit(1 if blank or failed else 0)
