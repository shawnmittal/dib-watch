"""Writes docs/architecture.svg. Kept as a generator so the boxes stay on one grid."""
import sys, html   # usage: python3 docs/architecture.py docs/architecture.svg
BG, PANEL, PANEL2, LINE, FG, MUTED, ACC, ALERT, NEWS, WARN = "#0a0f16", "#101823", "#152030", "#2a3b52", "#e4ebf3", "#8a9bb0", "#4fd1c5", "#ff5a52", "#b99cff", "#f0a44b"
W, H = 1160, 640
o = []
def t(x, y, s, size=13, fill=FG, weight=400, anchor="start", extra=""):
    o.append(f'<text x="{x}" y="{y}" font-size="{size}" fill="{fill}" font-weight="{weight}" text-anchor="{anchor}" {extra}>{html.escape(s)}</text>')
def box(x, y, w, h, title, lines=(), stroke=LINE, fill=PANEL, mono=None, tcol=FG):
    o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>')
    t(x + 14, y + 23, title, 14, tcol, 600)
    if mono: t(x + w - 12, y + 23, mono, 11, MUTED, 400, "end", 'font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"')
    for i, l in enumerate(lines): t(x + 14, y + 43 + 17 * i, l, 12, MUTED)
def arrow(pts, col=ACC, label=None, lx=None, ly=None, dash=False, anchor="middle", both=False):
    d = "M" + " L".join(f"{x},{y}" for x, y in pts)
    m = {ACC: "a", ALERT: "r", NEWS: "n", WARN: "w", MUTED: "m"}[col]
    da = 'stroke-dasharray="5 4"' if dash else ""; ms = f'marker-start="url(#s{m})"' if both else ""
    o.append(f'<path d="{d}" fill="none" stroke="{col}" stroke-width="1.8" {da} marker-end="url(#h{m})" {ms}/>')
    if label:
        for i, l in enumerate(label.split("\n")): t(lx, ly + 14 * i, l, 11, col, 500, anchor)
o.append(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-label="DIB-Watch architecture: a seed job and one poller per feed write public data into one DuckDB file; a FastAPI app serves it to a signed-in browser dashboard, with accounts and sessions held in a separate SQLite file; a language model sorts news headlines and answers questions through read-only tools." font-family="Segoe UI, Helvetica Neue, Arial, system-ui, sans-serif">')
o.append("<defs>" + "".join(f'<marker id="h{k}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="{c}"/></marker><marker id="s{k}" viewBox="0 0 10 10" refX="1" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M10,0 L0,5 L10,10 z" fill="{c}"/></marker>' for k, c in (("a", ACC), ("r", ALERT), ("n", NEWS), ("w", WARN), ("m", MUTED))) + "</defs>")
o.append(f'<rect width="{W}" height="{H}" rx="12" fill="{BG}"/>')
C1, C2, C3, C4 = 24, 330, 640, 910          # column left edges
W1, W2, W3, W4 = 236, 232, 200, 226
for x, w, s in ((C1, W1, "PUBLIC DATA"), (C2, W2, "PYTHON (FASTAPI APP + SEED JOB)"), (C3, W3, "DATA FILES"), (C4, W4, "BROWSER")):
    t(x, 34, s, 11, MUTED, 600, extra='letter-spacing="1.2"')
# column 1: sources
box(C1, 52, W1, 120, "Seeded once", ["USAspending: contracts, subawards", "Data Commons: workforce, income", "OpenFEMA: disaster declarations", "us-atlas, Census: shapes, towns"])
box(C1, 204, W1, 68, "Live feeds", ["Weather Service: warnings, 5 min", "USGS, NOAA: quakes, storms, ash"], stroke=ALERT)
box(C1, 296, W1, 68, "GDELT Project", ["news headlines, every 15 minutes"], stroke=NEWS)
box(C1, 512, W1, 68, "Data Commons MCP server", ["any other statistic about a place"])
# column 2: modules
box(C2, 86, W2, 60, "Seed job, then scheduled refresh", ["one record for every run"], mono="runs.py")
box(C2, 204, W2, 68, "Feed pollers", ["one module per feed:", "event to counties to an alert"], mono="feeds/", stroke=ALERT)
box(C2, 296, W2, 68, "News poller", ["two rules pick out headlines"], mono="news.py", stroke=NEWS)
box(C2, 404, W2, 68, "Language model", ["any OpenAI-compatible endpoint"], stroke=WARN, fill=PANEL2, tcol="#ffd08a")
box(C2, 512, W2, 68, "Question bar", ["eleven read-only tools"], mono="ask.py")
# column 3: database
box(C3, 52, W3, 404, "DuckDB", [], mono="data/dib.duckdb")
for i, (head, sub, col) in enumerate((("Spend and risk scores", "per county: five sectors, All DIB", ACC), ("Suppliers and second tier", "by county; towns placed as sites", ACC),
                                      ("Workforce and hazards", "latest values and history", ACC), ("Alerts and their history", "by change, with counties, sites", ALERT), ("News signals", "headlines, marked unverified", NEWS))):
    y = 92 + 70 * i
    o.append(f'<rect x="{C3 + 12}" y="{y}" width="{W3 - 24}" height="58" rx="6" fill="{PANEL2}" stroke="{col}" stroke-opacity="0.55"/>')
    t(C3 + 24, y + 24, head, 12.5, FG, 600); t(C3 + 24, y + 42, sub, 11, MUTED)
box(C3, 464, W3, 54, "Accounts and sessions", [], stroke=ACC)
t(C3 + 14, 505, "data/users.sqlite", 11, MUTED, extra='font-family="ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"')
# column 4: browser
box(C4, 52, W4, 528, "Dashboard", [], mono="web/")
for i, (head, sub) in enumerate((("Map and ranking", "risk index, alert areas, sites"), ("County panel", "suppliers, second tier, workforce"), ("Alerts by change", "new or changed, ongoing, a brief"), ("Replay", "past storms and one news event"), ("Sign-in and accounts", "viewer, analyst and admin roles"))):
    y = 92 + 70 * i
    o.append(f'<rect x="{C4 + 12}" y="{y}" width="{W4 - 24}" height="58" rx="6" fill="{PANEL2}" stroke="{LINE}"/>')
    t(C4 + 24, y + 24, head, 12.5, FG, 600); t(C4 + 24, y + 42, sub, 11, MUTED)
o.append(f'<rect x="{C4 + 12}" y="512" width="{W4 - 24}" height="56" rx="6" fill="{PANEL2}" stroke="{ACC}" stroke-opacity="0.7"/>')
t(C4 + 24, 536, "Question bar", 12.5, FG, 600); t(C4 + 24, 554, "plain-English questions", 11, MUTED)
# arrows: sources -> modules
arrow([(C1 + W1, 116), (C2 - 4, 116)], ACC)
arrow([(C1 + W1, 238), (C2 - 4, 238)], ALERT)
arrow([(C1 + W1, 330), (C2 - 4, 330)], NEWS)
arrow([(C1 + W1, 546), (C2 - 4, 546)], MUTED, both=True)
# modules -> database
arrow([(C2 + W2, 116), (C3 - 4, 116)], ACC, "refreshes", (C2 + W2 + C3) / 2, 108)
arrow([(C2 + W2, 238), (C3 - 4, 238)], ALERT, "live alerts", (C2 + W2 + C3) / 2, 230)
arrow([(C2 + W2, 330), (C3 - 4, 330)], NEWS, "signals", (C2 + W2 + C3) / 2, 322)
# model links
arrow([(C2 + 70, 366), (C2 + 70, 400)], WARN, "sorts disruption\nfrom ordinary news", C2 + 82, 380, anchor="start", both=True)
arrow([(C2 + 70, 508), (C2 + 70, 476)], WARN, "picks tools,\nwrites the answer", C2 + 82, 488, anchor="start", both=True)
# question bar -> database (guarded read) and browser
arrow([(C2 + W2, 530), (C3 - 22, 530), (C3 - 22, 443), (C3 - 4, 443)], ACC, "read-only,\nguarded SQL", C3 - 30, 486, dash=True, anchor="end")
arrow([(C3 + W3 + 4, 491), (C4 - 4, 491)], ACC, "sign-in", (C3 + W3 + C4) / 2, 483, both=True)
arrow([(C4 - 2, 562), (C2 + W2 + 4, 562)], ACC, "question in, streamed answer out", (C2 + W2 + C4) / 2, 580, both=True)
# database -> browser
arrow([(C3 + W3, 200), (C4 - 4, 200)], ACC, "JSON API", (C3 + W3 + C4) / 2, 192)
arrow([(C3 + W3, 300), (C4 - 4, 300)], ACC, "live stream", (C3 + W3 + C4) / 2, 292)
t(W / 2, 618, "Everything is joined on the 5-digit county FIPS code. Accounts, acknowledgements and last looks sit in their own file, which no model-written query can reach.", 11.5, MUTED, 400, "middle")
o.append("</svg>")
open(sys.argv[1], "w").write("\n".join(o) + "\n")
