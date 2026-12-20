"""One polite HTTP client for every public data service. Standard library only.

Several of the services cut off clients that send bursts (USAspending answers 403 for a while), so every call can be
paced per host, and failures of the kind that pass are retried."""
import json, threading, time, urllib.error, urllib.parse, urllib.request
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

def fetch(url, body=None, headers=None, tries=5, timeout=120, min_interval=0, max_bytes=200_000_000):
    """The response body as bytes. body, if given, is sent as JSON. Raises RuntimeError with the status and the start of the reply."""
    h = {"User-Agent": UA, "Accept": "application/geo+json, application/json, */*"}
    if body is not None: h["Content-Type"] = "application/json"
    h.update(headers or {})
    data = json.dumps(body).encode() if body is not None else None
    for i in range(tries):
        _wait(url, min_interval)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, h), timeout=timeout) as f:
                raw = f.read(max_bytes + 1)
            if len(raw) > max_bytes: raise RuntimeError(f"{url.split('?')[0]} -> larger than {max_bytes // 1_000_000} MB; not read")
            return raw
        except urllib.error.HTTPError as e:
            if e.code in (403, 429, 500, 502, 503, 504) and i < tries - 1: time.sleep(4 * (i + 1)); continue
            raise RuntimeError(f"{url.split('?')[0]} -> HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:200]}")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if i < tries - 1: time.sleep(2 * (i + 1)); continue
            raise RuntimeError(f"{url.split('?')[0]} -> {e}")

def get_json(url, body=None, **kw):
    return json.loads(fetch(url, body, **kw))

def get_text(url, **kw):
    return fetch(url, **kw).decode("utf-8", "replace")
