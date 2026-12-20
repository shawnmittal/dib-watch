"""One polite HTTP client for every public data service. Standard library only.

Several of the services cut off clients that send bursts (USAspending answers 403 for a while), so every call can be paced per host, and failures of the kind that pass are retried.

What this client will open. The rules hold for the first request and for every redirect after it:

  1. Only http and https addresses. An address handed over by a feed (a link inside a response) cannot name a local
     file or another scheme.
  2. Only public addresses. The host name is resolved here, every address it resolves to must be a public one, and
     the connection is then made to one of those checked addresses and no other (so a name cannot answer with a public
     address for the check and a private one for the connection). Loopback, private ranges, link-local (the cloud
     metadata address 169.254.169.254 among them), carrier-grade NAT, multicast and reserved ranges are all refused,
     as plain IPv4, as IPv6, and as IPv4 wrapped in IPv6. A name that does not resolve is not fetched.
  3. A redirect never goes from https to http.
  4. A redirect stays on the host that was asked. A caller that names its hosts (hosts=) is held to them instead: the
     first address must be https on one of them, exactly (on_host), and a redirect must stay on them or go to one of
     the source's known redirect targets, which the caller lists beside them (redirect_hosts=). A feed that fetches a
     link taken out of a response always names its hosts. No source was redirected when this was checked (docs/feeds.md,
     "What is fetched"), so no call lists a redirect target; a source that starts to redirect fails with a message naming where it was sent, and the fix is one host added to that call.
  5. A response larger than max_bytes is not read (MAX_BYTES unless the call says otherwise; a feed with a larger
     file says so itself).

A refusal under these rules is never retried.

Behind an egress proxy (http_proxy / https_proxy in the environment) the connection is to the proxy, which does its own
name lookup, so rule 2 cannot pin the address: the name is still checked here when this machine can resolve it, and
the proxy's own rules are the last word. Nothing in the deployment files sets a proxy.

The model server of the question bar is not reached through this client: it is the operator's own machine and is
usually on a private address (dibwatch/ask.py)."""
import contextlib, functools, http.client, re, ipaddress, json, socket, threading, time, urllib.error, urllib.parse, urllib.request
from .config import UA

_last, _lock = {}, threading.Lock()

def _wait(url, min_interval):
    """Leave at least min_interval seconds between two requests to the same host, across threads."""
    if not min_interval: return
    host = urllib.parse.urlsplit(url).netloc
    with _lock:
        due = _last.get(host, 0) + min_interval
        pause = due - time.time()
        _last[host] = max(due, time.time())
    if pause > 0: time.sleep(pause)

# ---------- what one feed run fetched: bytes and requests, for its row in feed_runs (dibwatch/runs.py) ----------
# A meter belongs to the thread that opened it. A step that hands requests to helper threads wraps the function it
# hands over in carry(), so those requests are counted too.
_meter = threading.local()

class Meter:
    def __init__(self): self.bytes = 0; self.requests = 0; self._lock = threading.Lock()
    def add(self, n):
        with self._lock: self.bytes += n; self.requests += 1

@contextlib.contextmanager
def metered():
    """Count the bodies read by fetch() on this thread (and on threads given carry()) until the block ends."""
    m, before = Meter(), getattr(_meter, "m", None)
    _meter.m = m
    try: yield m
    finally: _meter.m = before

def carry(fn):
    """fn, made to count its requests on the meter of the thread that calls carry(). Unchanged when no meter is open."""
    m = getattr(_meter, "m", None)
    if m is None: return fn
    @functools.wraps(fn)
    def counted(*a, **k):
        before = getattr(_meter, "m", None); _meter.m = m
        try: return fn(*a, **k)
        finally: _meter.m = before
    return counted

SCHEMES = ("http", "https")
MAX_BYTES = 25_000_000   # the largest response read unless a call says otherwise; a call for a larger file gives its own limit

class Refused(urllib.error.URLError):
    """An address this client will not open (rules 1 to 4 above). Never retried."""

class NotFollowed(urllib.error.HTTPError):
    """A redirect this client will not follow. The message says why; never retried."""

def allowed(url):
    """True for an http or https address with a host. Everything else (file:, ftp:, data:, a bare path) is refused."""
    try: p = urllib.parse.urlsplit(str(url))
    except ValueError: return False
    return p.scheme.lower() in SCHEMES and bool(p.hostname)

def on_host(url, hosts):
    """True when the address is https on one of these hosts, exactly (no user name in it, no other port). For a link
    taken from a response before it is fetched: the source's own hosts and nothing else."""
    try: p = urllib.parse.urlsplit(str(url)); port = p.port
    except ValueError: return False
    return p.scheme.lower() == "https" and (p.hostname or "").lower() in hosts and p.username is None and port in (None, 443)

# ---------- rule 2: public addresses only, checked where the connection is made ----------
NAT64 = ipaddress.ip_network("64:ff9b::/96")   # an IPv4 address carried in IPv6 by a translating gateway

def reply_text(raw, n=200):
    """The start of a refused request's reply, as one line fit to show a person. A web server's error page is HTML:
    of that only the title is kept ("Service Unavailable"), or its words with the markup taken out when it has no
    title, so no raw page ever reaches the feed table. Anything else (a JSON error, plain text) is kept as it came, on one line."""
    text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw or "")
    if re.search(r"<\s*(!doctype|html|head|body|title)\b", text[:2000], re.I):
        t = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
        text = t.group(1) if t and t.group(1).strip() else re.sub(r"<(script|style)\b.*?</\1>|<[^>]*>?", " ", text, flags=re.I | re.S)
        text = re.sub(r"&nbsp;|&#160;", " ", text)
    return " ".join(text.split())[:n]

def tidy_error(text):
    """A stored error line with any web page in it cut down to its title: 'api.weather.gov -> HTTP 503: Service Unavailable'."""
    text = str(text or ""); i = text.find("<")
    return text if i < 0 or not re.search(r"<\s*(!doctype|html|head|body|title)\b", text[i:i + 400], re.I) else (text[:i] + reply_text(text[i:])).strip().rstrip(":").strip()

def public(address):
    """True for an address on the public internet. An IPv4 address wrapped in IPv6 is judged as the IPv4 address."""
    try: a = ipaddress.ip_address(str(address).split("%")[0])   # a link-local IPv6 address can carry "%interface"
    except ValueError: return False
    if a.version == 6:
        inner = a.ipv4_mapped or a.sixtofour or (ipaddress.ip_address(int(a) & 0xFFFFFFFF) if a in NAT64 else None)
        if inner is not None: a = inner
    return a.is_global and not a.is_multicast

def addresses(host, port=None):
    """The addresses a host name resolves to, as socket.getaddrinfo gives them, when every one is public. Raises Refused
    when any is not, and OSError (from the lookup) when the name does not resolve: either way nothing is opened."""
    found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    private = sorted({i[4][0] for i in found if not public(i[4][0])})
    if private or not found: raise Refused(f"{host} is not a public address ({', '.join(private[:3]) or 'no address'}); not fetched")
    return found

def _connect(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, **_):
    """In place of socket.create_connection for this client's connections: resolve, check, and connect to a checked
    address by number, so the name is never looked up a second time."""
    host, port = address
    error = None
    for info in addresses(host, port):
        try: return socket.create_connection(info[4][:2], timeout, source_address)   # by number: no second lookup of the name
        except OSError as e: error = e
    raise error

class _Checked:
    """A connection that goes only to a checked public address. via_proxy: the connection is to the egress proxy the
    environment names, which is the operator's own and may be anywhere; the target was checked by name before (_vet)."""
    def __init__(self, *a, via_proxy=False, **k):
        super().__init__(*a, **k)
        if not via_proxy: self._create_connection = _connect
class _Plain(_Checked, http.client.HTTPConnection): pass
class _Tls(_Checked, http.client.HTTPSConnection): pass

def _vet(req):
    """True when this request goes through a proxy. Then the target is checked by name as far as this machine can: an
    address in the name itself, or a name that resolves here, must be public; a name only the proxy can resolve is the proxy's to judge."""
    if not (req.has_proxy() or getattr(req, "_tunnel_host", None)): return False
    host = urllib.parse.urlsplit(req.full_url).hostname or ""
    try: addresses(host)
    except Refused: raise
    except OSError: pass
    return True

class _Http(urllib.request.HTTPHandler):
    def http_open(self, req): return self.do_open(functools.partial(_Plain, via_proxy=_vet(req)), req)
class _Https(urllib.request.HTTPSHandler):
    def https_open(self, req): return self.do_open(functools.partial(_Tls, via_proxy=_vet(req)), req, context=self._context)

# ---------- rules 1, 3 and 4 on a redirect (rule 2 is applied when the redirect's own connection is made) ----------
def redirect_problem(old, new, hosts=None):
    """Why a redirect from old to new is not followed, or None when it is. hosts: the caller's hosts and its listed
    redirect targets; None when the caller named none, and then the redirect must stay on the host it came from."""
    if not allowed(new): return "to an address that is not http or https"
    if urllib.parse.urlsplit(str(old)).scheme.lower() == "https" and urllib.parse.urlsplit(str(new)).scheme.lower() != "https": return "from https to http"
    if hosts is not None:
        if not on_host(new, hosts): return f"to a host that is not one of {', '.join(hosts)}"
    elif (urllib.parse.urlsplit(str(new)).hostname or "").lower() != (urllib.parse.urlsplit(str(old)).hostname or "").lower(): return "to another host"
    return None

class _Redirects(urllib.request.HTTPRedirectHandler):
    """The standard library follows a redirect to ftp:, to plain http and to any host; here it follows the rules above."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        hosts = getattr(req, "hosts", None)
        why = redirect_problem(req.full_url, newurl, hosts)
        if why: raise NotFollowed(req.full_url, code, f"redirect {why} refused: {str(newurl).split('?')[0][:120]}", headers, fp)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            new.hosts = hosts; new.trail = getattr(req, "trail", [])   # the next hop is held to the same hosts
            new.trail.append(str(newurl))
        return new
_opener = urllib.request.build_opener(_Http, _Https, _Redirects)

def fetch(url, body=None, headers=None, tries=5, timeout=120, min_interval=0, max_bytes=MAX_BYTES, hosts=None, redirect_hosts=(), seen=None):
    """The response body as bytes. body, if given, is sent as JSON. Raises RuntimeError with the status and the start of the reply.
    An address the rules at the top of this file refuse is never opened, and that refusal is not retried.

    hosts: the hosts this call may talk to (rule 4); redirect_hosts: further hosts a redirect from them may go to.
    seen: a dict to fill with what answered: "url" (the address after redirects), "redirects" (each address it was
    sent on to, in order) and "type" (the Content-Type)."""
    short = str(url).split("?")[0][:120]
    if not allowed(url): raise RuntimeError(f"{short} -> not an http or https address; not fetched")
    if hosts is not None:
        hosts = tuple(h.lower() for h in hosts)
        if not on_host(url, hosts): raise RuntimeError(f"{short} -> not https on {', '.join(hosts)}; not fetched")
        hosts += tuple(h.lower() for h in redirect_hosts)
    h = {"User-Agent": UA, "Accept": "application/json, application/geo+json, */*"}
    if body is not None: h["Content-Type"] = "application/json"
    h.update(headers or {})
    data = json.dumps(body).encode() if body is not None else None
    for i in range(tries):
        _wait(url, min_interval)
        req = urllib.request.Request(url, data, h); req.hosts, req.trail = hosts, []
        try:
            with _opener.open(req, timeout=timeout) as f:
                raw = f.read(max_bytes + 1)
                m = getattr(_meter, "m", None)
                if m is not None: m.add(len(raw))
                if seen is not None: seen.update(url=f.geturl(), redirects=list(req.trail), type=f.headers.get("Content-Type", ""))
            if len(raw) > max_bytes: raise RuntimeError(f"{short} -> larger than {max_bytes / 1_000_000:g} MB; not read")
            return raw
        except NotFollowed as e: raise RuntimeError(f"{short} -> HTTP {e.code}: {e.msg}")
        except urllib.error.HTTPError as e:
            if e.code in (403, 429, 500, 502, 503, 504) and i < tries - 1: time.sleep(4 * (i + 1)); continue
            raise RuntimeError(f"{short} -> HTTP {e.code}: {reply_text(e.read(2_000_000))}")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            no = e if isinstance(e, Refused) else getattr(e, "reason", None)
            if isinstance(no, Refused): raise RuntimeError(f"{short} -> {no.reason}")
            if i < tries - 1: time.sleep(2 * (i + 1)); continue
            raise RuntimeError(f"{short} -> {e}")

def get_json(url, body=None, **kw):
    return json.loads(fetch(url, body, **kw))

def get_text(url, **kw):
    return fetch(url, **kw).decode("utf-8", "replace")
