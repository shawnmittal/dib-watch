"""Situations: one fused picture per county where signals of different kinds stand at once.

An alert is one rule's reading of one feed. A situation is every open alert over the same county, put side by side:
a weather warning, a volcano notice, an earthquake, a tsunami message, an unverified news signal. It ends in two or
three plain sentences that say what stands there, what is held there, and whether the signals belong together.
Everything here is worked out by rule from what the feeds stored; no model is called, and nothing here raises,
changes or ends an alert.

WHICH COUNTIES GET ONE (the rule that keeps the list short)
    Two or more KINDS of alert are open over the same county, in the view being looked at. A kind is the alert's own
    kind (weather, volcano, earthquake, tsunami, cyclone, news); any kind a later feed adds counts without a change
    here. Weather warnings are sorted further by hazard (hazard(): flood, winter, wind, fire and so on), and two
    warnings for DIFFERENT hazards count as two: a flood warning beside a red flag warning makes a card. Two warnings
    for the same hazard (a winter storm warning and a blizzard warning) make none: the alert list already shows them.
    Before 0.3.0 was released the rule asked for two feeds, and on most days no county had a card.
    Counties under exactly the same set of alerts share one card, so a storm and a tsunami message over ten coastal
    counties are one situation and not ten.

WHAT A CARD HOLDS
    counties     the counties, largest first, each with its Defense contract dollars in the view
    alerts       every alert in the set: id, kind, event, level, when it began, whether it is a replay
    kinds        the kinds, in a fixed order (official hazards first, the news signal last)
    level        the highest level among the official alerts; a news signal has no level of its own
    sites        the second-tier sites in those counties that the alerts' own lists name (sites.tie), each with the
                 alerts whose own area it lies inside; inside_all is true when it lies inside every drawn area
    total        the counties' dollars added up (one measure, one view: they are the same kind of figure)
    sentences    what stands, what is held, and the reading below
    agreement    one of the words below, or None for a replay

WHETHER THE SIGNALS BELONG TOGETHER (reading(), the one place the judgement is made)
    linked        an earthquake and a tsunami message: the tsunami centres issue a message because of an earthquake.
                  A cyclone forecast and a weather warning: most likely the same storm, forecast and in force.
    may_follow    a news signal of a kind a natural hazard can cause (a closure, an outage, a fire, an accident) whose
                  first article is not older than the hazard: it may be a consequence. The card says to read the
                  articles; it does not say it is one.
    separate      a news signal of any other kind (an explosion, a strike, layoffs, a cyberattack, a bankruptcy), or
                  one whose coverage began before the hazard did: two things that happen to share a county.
    independent   two official hazards of different kinds with no rule tying them: both stand, neither explains the
                  other, and the county carries both.
    one_source    two weather warnings for different hazards and nothing else: one source, so they may be one
                  weather system or two. The card says so and says the county carries both.
    A replay is today's data under a past event, so a card that holds one says so and gives no reading.

The wording is in one place, sentences(). tools/test_situations.py checks the rule, the grouping and the words."""
import datetime
from . import alerts as A, config as C

ORDER = ("tsunami", "earthquake", "cyclone", "volcano", "weather", "news")   # how the kinds are listed on a card; a kind not named here goes before news
WORDS = {"weather": ("a weather warning", "weather warnings"), "volcano": ("a volcano notice", "volcano notices"), "earthquake": ("an earthquake", "earthquakes"),
         "tsunami": ("a tsunami message", "tsunami messages"), "cyclone": ("a tropical cyclone forecast", "tropical cyclone forecasts"), "news": ("an unverified news signal", "unverified news signals")}
CAN_FOLLOW = ("closure", "outage", "fire", "accident")   # news categories (news.CATEGORIES) that a natural hazard can cause
NUMBER = ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten"]
MON = ["", "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
SITES_LISTED = 8
# Weather warnings by hazard, read from the event's name; the first that matches wins, so "Wind Chill" is winter and
# not wind. An event no line names is a hazard of its own.
HAZARDS = (("tropical", ("hurricane", "typhoon", "tropical storm", "storm surge", "extreme wind")), ("tornado and thunderstorm", ("tornado", "thunderstorm")),
           ("winter", ("winter", "blizzard", "ice storm", "snow", "wind chill", "cold", "freez")), ("flood", ("flood",)), ("fire", ("red flag", "fire")),
           ("heat", ("heat",)), ("wind", ("wind", "dust")))
def hazard(a):
    """What an alert counts as in the rule: its kind, and for a weather warning the hazard its name gives."""
    if a["kind"] != "weather": return a["kind"]
    name = (a.get("event") or "").lower()
    return "weather: " + next((h for h, words in HAZARDS if any(w in name for w in words)), name)
def weather_hazards(alerts): return sorted({hazard(a)[9:] for a in alerts if a["kind"] == "weather"})

RULE = ("A county has a card when two or more kinds of alert are open over it at once (a weather warning, a volcano notice, an earthquake, a tsunami message, a cyclone forecast, an unverified news signal); "
        "two weather warnings count as two when they are for different hazards (a flood and a fire, say), and as one when they are for the same. "
        "Counties under the same set of alerts share one card. The sentences are built by rule; no model writes them.")

def order(kind): return ORDER.index(kind) if kind in ORDER else len(ORDER) - 1.5
def n_of(n): return NUMBER[n] if 0 <= n < len(NUMBER) else str(n)
def join(items):
    items = [i for i in items if i]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1] if items else ""
def clock(t):
    """'19 Dec 21:00Z' from a stored time, or '' when there is none."""
    d = A.when(t)
    return f"{d.day} {MON[d.month]} {d:%H:%M}Z" if d else ""
def usd(v): return A._usd(v)
def label(c): return f"{c['name']}, {c['state']}" if c.get("name") else str(c["fips"])

def _part(a, named=True):
    """One alert as the first sentence names it. On a card of weather warnings only, the kind is not said again."""
    if a["kind"] == "news":
        n = (a.get("news") or {}); count = n.get("n_titles") or n.get("n_articles")
        return f"an unverified news signal ({a['event']}" + (f", {count} headlines" if count else "") + ")"
    word = WORDS.get(a["kind"], (f"a {a['kind']} alert",))[0]
    began = A.when(a.get("began"))   # a warning can be issued for a time that has not come yet
    life = a["level"] + (f", {'from' if began > A._now() else 'since'} {clock(began)}" if began else "")
    return f"{word} ({a['event']}, {life})" if named else f"{a['event']} ({life})"

def reading(alerts):
    """(agreement, sentence): whether the signals belong together, by the rule at the top of this file."""
    if any(a["is_replay"] for a in alerts): return None, "One of these is a replay of a past event applied to today's data, so the two are not read against each other."
    kinds = {a["kind"] for a in alerts}; official = [a for a in alerts if a["kind"] != "news"]; news = [a for a in alerts if a["kind"] == "news"]
    out = []; agreement = None
    if {"earthquake", "tsunami"} <= kinds:
        agreement = "linked"; out.append("The tsunami message and the earthquake are one event seen by two sources.")
    if news and official:
        first = min((A.when(a["began"]) for a in official if A.when(a["began"])), default=None)
        for a in news:
            cat = (a.get("news") or {}).get("category") or "other"; began = A.when(a["began"])
            if cat in CAN_FOLLOW and (first is None or began is None or began >= first):
                agreement = agreement or "may_follow"
                out.append(f"The news signal is sorted as {cat}, which a hazard of this kind can cause, and its coverage began after the hazard did: it may be a consequence. Read the articles; nothing here confirms it.")
            else:
                agreement = agreement or "separate"
                why = f"its coverage began before the hazard did ({clock(a['began'])} against {clock(first)})" if cat in CAN_FOLLOW else f"it is sorted as {cat}, which the hazard does not explain"
                out.append(f"The news signal and the official warning are two things that share a county: {why}.")
    if {"cyclone", "weather"} <= kinds:   # the Hurricane Center's forecast and the Weather Service's warnings for the same storm
        agreement = agreement or "linked"; out.append("The cyclone forecast and the weather warning are most likely the same storm: the forecast says where it is heading, the warning what is in force now.")
    ok = {a["kind"] for a in official} - ({"weather"} if {"cyclone", "weather"} <= kinds else set()); pair = {"earthquake", "tsunami"} <= ok
    if len(ok - ({"earthquake", "tsunami"} if pair else set())) >= (1 if pair else 2):   # two official hazards that no rule ties together
        agreement = agreement or "independent"
        out.append("The official hazards are of different kinds and come from different sources: neither explains the other, and the county carries both at once.")
    wh = weather_hazards(alerts)
    if len(wh) >= 2:   # one source, different hazards: nothing stored says whether one weather system is behind both
        agreement = agreement or "one_source"
        out.append(f"The weather warnings are for different hazards ({join(wh)}) and come from one source: they may be one weather system or two, and the county carries {'both' if len(wh) == 2 else 'all of them'} at once.")
    return agreement, " ".join(out)

def sentences(s):
    """What stands, what is held, and the reading: two or three sentences built by rule."""
    cos = s["counties"]; where = label(cos[0]) if len(cos) == 1 else f"{n_of(len(cos)).lower()} counties ({join([label(c) for c in cos[:3]] + ([f'{len(cos) - 3} more'] if len(cos) > 3 else []))})"
    count = f"{n_of(len(s['kinds']))} kinds of signal stand" if len(s["kinds"]) > 1 else f"{n_of(len(s['hazards']))} weather hazards stand"
    out = [f"{count} over {where}: {join([_part(a, len(s['kinds']) > 1) for a in s['_alerts']])}."]
    what = "all Defense contracts" if s["scope"] == "all" else "Defense contracts in the five sectors"
    held = f"{usd(s['total'])} of {what} ({C.WINDOW_LABEL}) " + ("is" if len(cos) == 1 else "are") + " performed there"
    drawn = s["areas"]; inside = [x for x in s["sites"] if x["inside"]]; both = [x for x in s["sites"] if x["inside_all"]]
    if s["sites"]:
        if drawn >= 2 and both: held += f", and {len(both)} second-tier site{'' if len(both) == 1 else 's'} of those listed lie{'s' if len(both) == 1 else ''} inside every drawn area ({join([x['name'] for x in both[:4]] + ([f'{len(both) - 4} more'] if len(both) > 4 else []))})"
        elif drawn and inside: held += f", and {len(inside)} second-tier site{'' if len(inside) == 1 else 's'} of those listed lie{'s' if len(inside) == 1 else ''} inside a drawn area ({join([x['name'] for x in inside[:4]] + ([f'{len(inside) - 4} more'] if len(inside) > 4 else []))})"
        else: held += f", with {s['site_count']} second-tier site{'' if s['site_count'] == 1 else 's'} listed in " + ("it" if len(cos) == 1 else "them")
    out.append(held + ".")
    if s["reading"]: out.append(s["reading"])
    return out

def current(scope="focus", alerts=None):
    """Every situation in the view, highest level first, then by how many kinds gather, then by dollars. alerts are
    the marked alerts of that view (alerts.mark(alerts.current(scope))); they are read here when not given, and then
    nothing is marked as new."""
    if alerts is None: alerts = A.mark(A.current(scope))
    over = {}   # county -> the alerts open over it
    info = {}
    for a in alerts:
        if a.get("status") not in ("OPEN", "ACK"): continue
        for c in a["counties"]:
            over.setdefault(c["fips"], []).append(a)
            if a["kind"] != "news" or c["fips"] not in info: info[c["fips"]] = {"fips": c["fips"], "name": c.get("name"), "state": c.get("state"), "total": c.get("total") if a["kind"] != "news" else info.get(c["fips"], {}).get("total")}
    spend = None
    groups = {}
    for fips, al in over.items():
        if len({hazard(a) for a in al}) < 2: continue
        groups.setdefault(frozenset(a["alert_id"] for a in al), []).append(fips)
    out = []
    for ids, fips_list in groups.items():
        al = sorted((a for a in alerts if a["alert_id"] in ids), key=lambda a: (order(a["kind"]), -A.rank(a["level"]), a["alert_id"]))
        cos = []
        for f in fips_list:
            c = dict(info[f])
            if c["total"] is None:   # a county only a news signal brought here: its dollars in the view
                if spend is None: spend = {**A.monitored(), **A.monitored(scope)} if scope == "all" else A.monitored()
                c["total"] = spend.get(f)
            cos.append(c)
        cos.sort(key=lambda c: (-(c["total"] or 0), c["fips"]))
        mine = set(fips_list); sites = {}; drawn = 0
        for a in al:
            has_area = any(x.get("inside") for x in a.get("near") or []) or (a.get("detail") or {}).get("footprint") == "polygon"
            drawn += bool(has_area)
            for x in a.get("near") or []:
                if x["fips"] not in mine: continue
                st = sites.setdefault(x["site_id"], {"site_id": x["site_id"], "name": x["name"], "state": x["state"], "fips": x["fips"], "value": x.get("value"), "text": x.get("text"), "inside_of": [], "listed_by": []})
                st["listed_by"].append(a["alert_id"])
                if x.get("inside"): st["inside_of"].append(a["alert_id"])
        for st in sites.values(): st["inside"] = bool(st["inside_of"]); st["inside_all"] = drawn >= 2 and len(st["inside_of"]) >= drawn
        site_rows = sorted(sites.values(), key=lambda x: (not x["inside_all"], not x["inside"], -(x["value"] or 0), x["name"]))
        official = [a for a in al if a["kind"] != "news"]
        level = max((a["level"] for a in official), key=A.rank, default=None)
        agreement, text = reading(al)
        s = {"id": "situation:" + "+".join(sorted(fips_list)), "scope": scope, "counties": cos, "fips": [c["fips"] for c in cos], "kinds": sorted({a["kind"] for a in al}, key=order), "hazards": weather_hazards(al),
             "level": level, "standing": level == "red" and not any(a["is_replay"] for a in al), "total": sum(c["total"] or 0 for c in cos),
             "alerts": [{"alert_id": a["alert_id"], "kind": a["kind"], "event": a["event"], "level": a["level"], "began": a.get("began"), "is_replay": bool(a["is_replay"]), "status": a["status"], "new_for_you": bool(a.get("new_for_you"))} for a in al],
             "sites": site_rows[:SITES_LISTED], "site_count": len(site_rows), "areas": drawn, "agreement": agreement, "reading": text,
             "new_for_you": any(a.get("new_for_you") for a in al), "is_replay": any(a["is_replay"] for a in al),
             "since": min((a["began"] for a in al if a.get("began")), default=None), "changed_at": max((a["changed_at"] for a in al if a.get("changed_at")), default=None),
             "rule": RULE, "_alerts": al}
        s["sentences"] = sentences(s); del s["_alerts"]
        out.append(s)
    return sorted(out, key=lambda s: (not s["standing"], -A.rank(s["level"] or "none"), -len(s["kinds"]), -(s["total"] or 0), s["id"]))

def text(s):
    """A situation as the plain text of a brief."""
    lines = ["# What stands over " + (label(s["counties"][0]) if len(s["counties"]) == 1 else f"{len(s['counties'])} counties"), ""] + s["sentences"] + ["", "## Alerts", ""]
    lines += [f"- {a['event']} ({a['kind']}, {a['level']}" + (", REPLAY" if a["is_replay"] else "") + (f", since {clock(a['began'])}" if a.get("began") else "") + ")" for a in s["alerts"]]
    lines += ["", "## Counties", ""] + [f"- {label(c)} ({c['fips']}): {usd(c['total'])}" for c in s["counties"]]
    if s["sites"]: lines += ["", "## Second-tier sites", ""] + [f"- {x['text'] or x['name']}" + (" (inside every drawn area)" if x["inside_all"] else " (inside a drawn area)" if x["inside"] else "") for x in s["sites"]] + ([f"- and {s['site_count'] - len(s['sites'])} more"] if s["site_count"] > len(s["sites"]) else [])
    lines += ["", "---", s["rule"], "Dollars are contract obligations for work performed in the county, not an estimate of damage."]
    return "\n".join(lines) + "\n"
