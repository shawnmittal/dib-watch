"""Offline check that a feed that hangs, or a model that is slow, cannot hold up the short work of the server.
Run:  .venv/bin/python tools/test_pools.py      (no network; uses a throwaway data folder)

The event loop's default thread pool is what an acknowledgement, a replay and an open stream's session check run on.
It is small: (CPUs + 4) threads, six on a two-CPU pod. Here it is cut to two, every poller is given a
job that never returns, and four accounts ask a question the model never answers. Short work must still run at once."""
import asyncio, os, sys, tempfile, threading
from concurrent.futures import ThreadPoolExecutor
os.environ["DIB_DATA"] = tempfile.mkdtemp(prefix="dib-pools-")   # before any dibwatch import: config reads it once
import atexit, shutil; atexit.register(shutil.rmtree, str(os.environ["DIB_DATA"]), True)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dibwatch import app, db

fails = []
def check(what, got, want):
    if got != want: fails.append(what); print(f"FAIL {what}: got {got!r}, want {want!r}")

db.connect()   # an empty database with the runtime tables: a poller reads only when it last ran

hang, started = threading.Event(), []
def stuck(name):
    def job():
        started.append(name); hang.wait(30)   # a source that never answers (the test lets go at the end)
        return {}, [], None
    return job

class Asked:   # stands in for dibwatch/ask.py: a model that never answers
    @staticmethod
    def answer(question, history):
        started.append("ask"); hang.wait(30)
        yield {"t": "done"}
class Caller: client = None; headers = {}

async def quick(label):
    """Short work on the default pool, as an acknowledgement does it: must come back at once."""
    try: return await asyncio.wait_for(asyncio.to_thread(lambda: "ran"), 3)
    except asyncio.TimeoutError: return f"waited over 3 seconds behind {label}"

async def main():
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(2))   # a small machine, made smaller so the test does not depend on this one's CPU count
    check("set-up: short work runs on an idle server", await quick("nothing"), "ran")

    jobs = {n: p["job"] for n, p in app.POLLERS.items()}
    for n, p in app.POLLERS.items(): p["job"] = stuck(n)
    tasks = [asyncio.create_task(app.poller(p)) for p in app.POLLERS.values()]
    for _ in range(100):
        if len(started) == len(app.POLLERS): break
        await asyncio.sleep(0.05)
    check("every poller has a thread of its own: all their jobs are running at once, though none returns", sorted(started), sorted(app.POLLERS))
    check("with every feed hung, an acknowledgement's work still runs at once", await quick("the pollers"), "ran")

    del started[:]
    app.Q = Asked
    app.U.audit = lambda *a, **k: None
    answers = [await app.ask(Caller(), {"question": "What is open now?"}, {"username": f"user{i}"}) for i in range(4)]
    for _ in range(100):
        if len(started) == 4: break
        await asyncio.sleep(0.05)
    check("four questions are being answered, none finished", (started, len(answers)), (["ask"] * 4, 4))
    check("with the model hung as well, an acknowledgement's work still runs at once", await quick("the questions"), "ran")
    check("the pollers and the questions have their own threads", (app.POLL_POOL._max_workers, app.ASK_POOL._max_workers >= 2, app.POLL_POOL is not app.ASK_POOL), (len(app.POLLERS), True, True))

    hang.set()
    for t in tasks: t.cancel()
    for n, j in jobs.items(): app.POLLERS[n]["job"] = j
asyncio.run(main())

print(f"pools: {len(fails)} failed" if fails else "pools: all checks passed")
sys.stdout.flush(); os._exit(1 if fails else 0)   # the stand-in jobs' threads are let go above; do not wait on them
