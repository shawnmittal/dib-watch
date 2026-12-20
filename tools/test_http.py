"""Offline check of the one HTTP client (dibwatch/http.py): what it will open, on the first request and on a redirect.
Run:  .venv/bin/python tools/test_http.py      (no network: two small servers on 127.0.0.1, and made-up names)

The client refuses 127.0.0.1, so the servers here are reached the way a public host would be: the test answers the
name lookups itself ("feed.test" is given a public address) and hands a connection to that address over to the local
server. Nothing else in the client is replaced: the check of every resolved address, the connection to the checked
address, and the redirect rules are the real ones."""
import http.server as webserver, os, socket, sys, tempfile, threading, time, urllib.error, urllib.request
os.environ["DIB_DATA"] = tempfile.mkdtemp(prefix="dib-http-")
import atexit, shutil; atexit.register(shutil.rmtree, str(os.environ["DIB_DATA"]), True)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dibwatch import http

fails = []
def check(what, got, want):
    if got != want: fails.append(what); print(f"FAIL {what}: got {got!r}, want {want!r}")

# ---- which addresses are public ----
PRIVATE = ("127.0.0.1", "127.8.9.1", "10.0.0.5", "172.16.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "0.0.0.0", "224.0.0.1", "255.255.255.255", "192.0.2.10", "198.18.0.1",
           "::1", "::", "fe80::1", "fe80::1%eth0", "fc00::1", "fd12:3456::1", "ff02::1", "::ffff:127.0.0.1", "::ffff:10.1.2.3", "::ffff:169.254.169.254", "64:ff9b::7f00:1", "64:ff9b::a00:1",
           "2002:7f00:1::", "2001:db8::1", "not an address", "")
PUBLIC = ("8.8.8.8", "93.184.216.34", "2001:4860:4860::8888", "::ffff:8.8.8.8", "64:ff9b::808:808")
check("loopback, private, link-local, shared, multicast, reserved and documentation addresses are not public, as IPv4, IPv6 or IPv4 inside IPv6", [a for a in PRIVATE if http.public(a)], [])
check("ordinary addresses are public", [a for a in PUBLIC if not http.public(a)], [])

# ---- the redirect rules, on the handler itself ----
def redirect(frm, to, hosts=None):
    req = urllib.request.Request(frm); req.hosts = hosts
    try: new = http._Redirects().redirect_request(req, None, 302, "Found", {}, to)
    except urllib.error.HTTPError as e: return "refused: " + e.msg.split(" refused")[0]
    return (new.full_url, new.hosts)
T = "https://www.tsunami.gov/events/a.xml"
check("the reviewer's case: a redirect from an https feed to http://127.0.0.1 is not followed", redirect(T, "http://127.0.0.1:8000/v1/models"), "refused: redirect from https to http")
check("https to http on the same host is not followed", redirect(T, "http://www.tsunami.gov/events/a.xml"), "refused: redirect from https to http")
check("no hosts named: a redirect stays on the host that was asked", [redirect(T, "https://www.tsunami.gov/events/b.xml"), redirect(T, "https://evil.example/b.xml"), redirect(T, "https://169.254.169.254/latest/meta-data/")],
      [("https://www.tsunami.gov/events/b.xml", None), "refused: redirect to another host", "refused: redirect to another host"])
H = ("www.tsunami.gov", "tsunami.gov")
check("hosts named: a redirect stays on them, exactly", [redirect(T, "https://tsunami.gov/b.xml", H), redirect(T, "https://www.tsunami.gov.evil.example/b.xml", H), redirect(T, "https://www.tsunami.gov@evil.example/b", H),
                                                       redirect(T, "https://www.tsunami.gov:8443/b", H), redirect(T, "https://cdn.example/b", H), redirect(T, "https://cdn.example/b", H + ("cdn.example",))],
      [("https://tsunami.gov/b.xml", H), "refused: redirect to a host that is not one of www.tsunami.gov, tsunami.gov"] + ["refused: redirect to a host that is not one of www.tsunami.gov, tsunami.gov"] * 3
      + [("https://cdn.example/b", H + ("cdn.example",))])
check("other schemes are not followed", [redirect(T, u) for u in ("ftp://www.tsunami.gov/x", "file:///etc/passwd", "gopher://www.tsunami.gov/")], ["refused: redirect to an address that is not http or https"] * 3)

# ---- two local servers: A stands for a public feed host, B for something inside the network that must never be asked ----
hits = {"A": [], "B": []}
def server(tag):
    class Handler(webserver.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            hits[tag].append(self.path)
            if self.path.startswith("/to?"):
                self.send_response(302); self.send_header("Location", self.path[4:]); self.send_header("Content-Length", "0"); self.end_headers(); return
            body = b"x" * 3000 if self.path == "/big" else f"{tag} answered {self.path}".encode()
            self.send_response(200); self.send_header("Content-Type", "text/plain"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    s = webserver.ThreadingHTTPServer(("127.0.0.1", 0), Handler); threading.Thread(target=s.serve_forever, daemon=True).start()
    return s.server_address[1]
A, B = server("A"), server("B")

FAKE = {"feed.test": ["93.184.216.34"], "other.test": ["93.184.216.35"], "inside.test": ["10.1.2.3"], "mixed.test": ["93.184.216.34", "127.0.0.1"], "rebind.test": ["93.184.216.34"]}
lookups, dialled = [], []
real_lookup, real_dial = socket.getaddrinfo, socket.create_connection
def lookup(host, port, *a, **k):
    if host in FAKE:
        lookups.append(host)
        ips = FAKE[host]
        if host == "rebind.test": FAKE[host] = ["127.0.0.1"]   # the second answer is a private address: a name that changes between the check and the connection
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]
    if str(host).endswith(".test"): raise socket.gaierror(-2, "Name or service not known")
    return real_lookup(host, port, *a, **k)
def dial(address, *a, **k):
    dialled.append(address[0])
    if address[0].startswith("93.184.216."): address = ("127.0.0.1", address[1])   # the made-up public addresses are the local servers
    return real_dial(address, *a, **k)
socket.getaddrinfo, socket.create_connection = lookup, dial

def get(url, **kw):
    for k in hits: del hits[k][:]
    del dialled[:], lookups[:]
    t = time.time(); kw.setdefault("tries", 3)
    try: out = http.fetch(url, timeout=10, **kw).decode()
    except RuntimeError as e: out = "error: " + str(e).split(" -> ", 1)[-1]
    return out, list(hits["A"]), list(hits["B"]), time.time() - t < 1.5   # a refusal is not retried: retries wait two seconds and more

check("set-up: a public name is fetched", get(f"http://feed.test:{A}/hello"), ("A answered /hello", ["/hello"], [], True))
check("set-up: the connection went to the address that was checked, after one lookup", (dialled, lookups), (["93.184.216.34"], ["feed.test"]))

# the first request
for url in (f"http://127.0.0.1:{B}/secret", f"http://localhost:{B}/secret", f"http://[::1]:{B}/secret", f"http://2130706433:{B}/secret", f"http://0x7f.1:{B}/secret", f"http://[::ffff:127.0.0.1]:{B}/secret",
            f"http://inside.test:{B}/secret", f"http://mixed.test:{B}/secret", "http://169.254.169.254/latest/meta-data/", "http://10.0.0.1/", "http://192.168.0.1:8000/v1/models"):
    out, a, b, quick = get(url)
    check(f"a first request to a private address is refused without a connection, and not retried: {url.split('/')[2]}", (out.startswith("error: ") and "is not a public address" in out, a, b, dialled, quick), (True, [], [], [], True))
out, a, b, quick = get("http://nowhere.test/x", tries=1)
check("a name that does not resolve is not fetched", (out.startswith("error: "), dialled), (True, []))

# redirects, end to end
seen = {}
check("a redirect on the same host is followed, and what answered is reported", (get(f"http://feed.test:{A}/to?/there", seen=seen), seen),
      (("A answered /there", ["/to?/there", "/there"], [], True), {"url": f"http://feed.test:{A}/there", "redirects": [f"http://feed.test:{A}/there"], "type": "text/plain"}))
for to in (f"http://127.0.0.1:{B}/secret", f"http://localhost:{B}/secret", f"http://inside.test:{B}/secret", f"http://[::ffff:127.0.0.1]:{B}/secret", f"http://169.254.169.254/latest/meta-data/",
           f"http://other.test:{B}/secret", f"ftp://feed.test/x", "file:///etc/passwd"):
    out, a, b, quick = get(f"http://feed.test:{A}/to?{to}")
    check(f"a redirect from a public host is not followed, and not retried: {to[:40]}", (out.startswith("error: HTTP 302") and "A answered" not in out, a, b, quick), (True, [f"/to?{to}"], [], True))

# with the same-host rule out of the way (as for a caller whose listed hosts include the target), the address check alone must still stop a private target
real_problem = http.redirect_problem
http.redirect_problem = lambda old, new, hosts=None: None
for to in (f"http://127.0.0.1:{B}/secret", f"http://localhost:{B}/secret", f"http://inside.test:{B}/secret", f"http://mixed.test:{B}/secret", f"http://[::ffff:127.0.0.1]:{B}/secret"):
    out, a, b, quick = get(f"http://feed.test:{A}/to?{to}")
    check(f"a redirect to a private address is stopped where the connection is made: {to[:40]}", ("is not a public address" in out, a, b, quick), (True, [f"/to?{to}"], [], True))
check("  ... and one to another public host is then followed", get(f"http://feed.test:{A}/to?http://other.test:{B}/fine")[:3], ("B answered /fine", [f"/to?http://other.test:{B}/fine"], ["/fine"]))
http.redirect_problem = real_problem

# a name that answers with a public address first and a private one after: one lookup per connection, and the connection goes to the checked address
out, a, b, quick = get(f"http://rebind.test:{A}/hello")
check("a name that changes its answer between the check and the connection: the checked address is the one connected to", (out, lookups, dialled), ("A answered /hello", ["rebind.test"], ["93.184.216.34"]))
check("  ... and once it answers with the private address it is refused", get(f"http://rebind.test:{A}/hello")[0].startswith("error: ") , True)

# hosts named by the caller: the first address is held to them before anything is opened
out, a, b, quick = get(f"http://feed.test:{A}/hello", hosts=("feed.test",))
check("hosts named: an address that is not https on one of them is not opened", (out, a, dialled), ("error: not https on feed.test; not fetched", [], []))
check("hosts named: another host is not opened", get("https://evil.example/x", hosts=("www.tsunami.gov",))[0], "error: not https on www.tsunami.gov; not fetched")

# sizes
check("the default limit is 25 MB, not 200", http.MAX_BYTES, 25_000_000)
check("a response over the call's limit is not returned", [get(f"http://feed.test:{A}/big", max_bytes=n)[0][:18] for n in (2999, 3000)], ["error: larger than", "x" * 18])

# behind an egress proxy the connection is to the proxy, so the target is judged by name before anything is sent
def proxied(url):
    req = urllib.request.Request(url); req.set_proxy("proxy.test:3128", url.split(":")[0])
    try: return http._vet(req)
    except http.Refused: return "refused"
check("through a proxy: a private target is refused by name or number, a public one passes, and a name only the proxy can resolve is left to the proxy",
      [proxied(u) for u in ("http://127.0.0.1:8000/v1/models", "https://169.254.169.254/latest/", "https://inside.test/x", "http://mixed.test/x", "https://feed.test/x", "http://feed.test/x", "https://nowhere.test/x")],
      ["refused"] * 4 + [True, True, True])
check("no proxy: the check is left to the connection itself", http._vet(urllib.request.Request("https://feed.test/x")), False)

socket.getaddrinfo, socket.create_connection = real_lookup, real_dial

# ---- the callers that send a key, or fetch from a bucket, name their hosts, so a redirect is held to them ----
from dibwatch import ask, news   # noqa: E402
import inspect
def named(fn, hosts): return f"hosts={hosts}" in inspect.getsource(fn)
check("each of them passes its hosts to the client", [named(ask.mcp_call, "MCP_HOSTS"), named(news.fetch, "(urllib.parse.urlsplit(C.NEWS_URL).hostname,)")], [True] * 2)
check("and the hosts are the sources' own", ask.MCP_HOSTS, ("api.datacommons.org",))

print(f"http: {len(fails)} failed" if fails else "http: all checks passed")
sys.exit(1 if fails else 0)
