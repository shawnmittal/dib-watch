/* DIB-Watch prototype dashboard. Plain JavaScript, no build step. */
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const money = (v) => v == null ? "n/a" : v < 0 ? `-${money(-v)}` : Math.abs(v) >= 1e12 ? `$${(v / 1e12).toFixed(2)}T` : Math.abs(v) >= 1e9 ? `$${(v / 1e9).toFixed(v >= 1e10 ? 1 : 2)}B` : Math.abs(v) >= 1e6 ? `$${(v / 1e6).toFixed(0)}M` : Math.abs(v) >= 1e3 ? `$${Math.round(v / 1e3)}K` : `$${Math.round(v)}`;
const pct = (v, d = 1) => v == null ? "n/a" : d === 1 && v > 0 && v < 0.0005 ? "<0.1%" : `${(100 * v).toFixed(d)}%`;
/* Every request goes through send(): it adds the session's CSRF token to anything that is not a plain read, and sends the browser to the sign-in page when the session has ended. */
const send = async (p, opt = {}) => {
  const change = opt.method && opt.method !== "GET";
  const r = await fetch(p, change ? { ...opt, headers: { ...(opt.headers || {}), "X-CSRF-Token": S.me?.csrf || "" } } : opt);
  if (r.status === 401) { location.href = "/login"; throw new Error("signed out"); }
  return r;
};
const api = (p, opt) => send(p, opt).then((r) => { if (!r.ok) throw new Error(`${p}: ${r.status}`); return r.json(); });
const can = (role) => ["viewer", "analyst", "admin"].indexOf(S.me.role) >= ["viewer", "analyst", "admin"].indexOf(role);
const LABEL = { concentration: "Concentration", workforce: "Workforce", hazard: "Hazard" };

const S = { me: null, meta: null, sector: null, rows: [], byFips: new Map(), weights: {}, alerts: [], alertFips: new Set(), redFips: new Set(), newsFips: new Set(), news: null, selected: null, panel: null, rankBy: "score", mapReady: false, scored: new Set(),
  info: {}, history: [], historyDays: 30, feeds: [] };

/* Alerts are of two sorts: an event over counties (a weather warning, a volcano notice) and a news signal about a supplier. */
const HAZ = (a) => a.kind !== "news";
const KIND = { weather: "WEATHER", volcano: "VOLCANO", ash: "ASH", earthquake: "EARTHQUAKE", tsunami: "TSUNAMI", cyclone: "CYCLONE", news: "NEWS" };
const RANK = { red: 4, orange: 3, signal: 3, yellow: 2, green: 1 };
const cap = (t) => t ? t[0].toUpperCase() + t.slice(1) : "";
const ms = (t) => { const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(t || "") ? t : (t || "") + "Z"); return isNaN(d) ? null : d.getTime(); };
const nowMs = () => ms(S.info.now) ?? Date.now();   // the server's clock when it has given one
const gap = (d) => { const h = Math.abs(d) / 36e5; return h < 1 ? `${Math.max(1, Math.round(h * 60))} minutes` : h < 48 ? `${Math.round(h)} hour${Math.round(h) === 1 ? "" : "s"}` : `${Math.round(h / 24)} days`; };
const ongoingDays = () => S.info.ongoing_days ?? S.meta?.ongoing_days ?? 1;
const daysText = (n) => n === 1 ? "a day" : `${n} days`;
const openAlerts = () => S.alerts.filter((a) => a.status === "OPEN" && !a.ongoing);   // new or changed, and a running replay's
const quietAlerts = () => S.alerts.filter((a) => a.status === "OPEN" && a.ongoing);    // ongoing conditions, not acknowledged

/* ---------- layout: the two side columns fold away; what is open is kept on this device ----------
   A wide screen and a narrow one (a tablet) keep separate states: wide starts with everything open, narrow starts with
   the map alone and opens the columns over the map as drawers. */
const NARROW = window.matchMedia("(max-width: 1200px)");
const LAYOUT_KEY = "dibwatch.layout", LAYOUT_DEFAULT = { wide: { left: true, right: true }, narrow: { left: false, right: false } };
let LAYOUT = {}; try { LAYOUT = JSON.parse(localStorage.getItem(LAYOUT_KEY)) || {}; } catch (_) { /* storage is off or unreadable: the defaults hold */ }
const layMode = () => NARROW.matches ? "narrow" : "wide";
const roomForBoth = () => !NARROW.matches || window.innerWidth >= 1000;   // two drawers side by side would leave no map in portrait
function lay() {
  const st = { ...LAYOUT_DEFAULT[layMode()], ...(LAYOUT[layMode()] || {}) };
  if (st.left && st.right && !roomForBoth()) st.left = false;
  return st;
}
function setLayout(patch) {
  const st = { ...lay(), ...patch };
  if (st.left && st.right && !roomForBoth()) { if (patch.left && !patch.right) st.right = false; else st.left = false; }
  LAYOUT[layMode()] = st;
  try { localStorage.setItem(LAYOUT_KEY, JSON.stringify(LAYOUT)); } catch (_) { /* not kept; the page still works */ }
  applyLayout();
}
function applyLayout() {
  const st = lay(), open = S.meta ? openAlerts() : [], quiet = S.meta ? quietAlerts().length : 0, red = open.some((a) => a.level === "red"), tl = $("#tabL"), tr = $("#tabR"), mo = $("#mapOnly");
  document.body.classList.toggle("lc", !st.left); document.body.classList.toggle("rc", !st.right);
  tl.innerHTML = st.left ? `<span aria-hidden="true">&lsaquo;</span>` : `Ranking <span aria-hidden="true">&rsaquo;</span>`;
  tl.setAttribute("aria-expanded", st.left); tl.setAttribute("aria-label", st.left ? "Hide the summary, ranking and weights column" : "Show the summary, ranking and weights column"); tl.title = `${st.left ? "Hide" : "Show"} the summary, ranking and weights. Key: [`;
  const badge = (open.length ? `<b class="badge${red ? " red" : ""}">${red ? "! " : ""}${open.length}</b>` : "") + (quiet ? `<span class="more">+${quiet}</span>` : "");   // the badge counts what is new or changed; ongoing conditions follow, small
  tr.innerHTML = st.right ? `<span aria-hidden="true">&rsaquo;</span>` : `<span aria-hidden="true">&lsaquo;</span> Alerts${badge}`;
  tr.classList.toggle("hot", !st.right && red);
  tr.setAttribute("aria-expanded", st.right); tr.setAttribute("aria-label", st.right ? "Hide the alerts column" : `Show the alerts column: ${open.length} new or changed${red ? ", at least one of them red" : ""}, ${quiet} ongoing`); tr.title = `${st.right ? "Hide" : "Show"} the alerts. Key: ]`;
  const none = !st.left && !st.right; mo.textContent = none ? "Show columns" : "Map only"; mo.setAttribute("aria-pressed", none);
}
function mapOnly() {   // one control for both columns: fold both away, or bring back what was open before
  const st = lay();
  if (st.left || st.right) setLayout({ left: false, right: false, before: { left: st.left, right: st.right } });
  else { const b = st.before && (st.before.left || st.before.right) ? st.before : { left: true, right: true }; setLayout({ left: !!b.left, right: !!b.right }); }
}
let lastPointer = "mouse";   // what the last press was made with; a finger cannot hover, so a tap shows what a hover would
function initLayout() {
  $("#tabL").onclick = () => setLayout({ left: !lay().left }); $("#tabR").onclick = () => setLayout({ right: !lay().right });
  $("#closeL").onclick = () => setLayout({ left: false }); $("#closeR").onclick = () => setLayout({ right: false });
  $("#mapOnly").onclick = mapOnly;
  NARROW.addEventListener("change", applyLayout); window.addEventListener("resize", applyLayout);
  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || (e.target.closest && e.target.closest("input, select, textarea"))) return;
    if (e.key === "m" || e.key === "M") mapOnly();
    else if (e.key === "[") setLayout({ left: !lay().left });
    else if (e.key === "]") setLayout({ right: !lay().right });
    else if (e.key === "Escape" && !$("#drawer").hidden) closeDrawer();
  });
  document.addEventListener("pointerdown", (e) => { lastPointer = e.pointerType || "mouse"; }, true);
  document.addEventListener("click", (e) => {
    const cl = e.target.closest(".alert .clamp"); if (cl) cl.classList.toggle("open");   // text cut short opens in full
    if (e.target.closest("#live")) return note(S.feedText || $("#live span").textContent);
    if (lastPointer === "mouse" || e.target.closest("a, button, input, select, summary, label, canvas, li[data-f]")) return;
    const t = e.target.closest("[title]"); if (t && t.title) note(t.title);
  });
  const vv = window.visualViewport;   // the on-screen keyboard shrinks this, not the page: the answer panel is sized from it
  if (vv) { const set = () => document.documentElement.style.setProperty("--vvh", `${Math.round(vv.height)}px`); vv.addEventListener("resize", set); set(); }
  applyLayout();
}

/* The All DIB view counts every Defense contract; the sector views share one scope, the five sectors added up. */
const isAll = () => S.sector === "all";
const scope = () => isAll() ? "all" : "focus";
const view = (id = S.sector) => S.meta.sectors.find((x) => x.id === id);

function total(r) {
  let sum = 0, wsum = 0;
  for (const k of Object.keys(LABEL)) if (r[k] != null) { sum += S.weights[k] * r[k]; wsum += S.weights[k]; }
  return wsum ? sum / wsum : 0;
}

let prefTimer;
function savePrefs() {   // each account keeps its own weights and last view
  clearTimeout(prefTimer);
  prefTimer = setTimeout(() => api("/api/prefs", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ weights: S.weights, sector: S.sector }) }).catch(() => {}), 700);
}
function initUser() {
  const u = S.me;
  $("#user").innerHTML = `<span title="Signed in as ${esc(u.username)}">${esc(u.name || u.username)} <small>${esc(u.role)}</small></span>
    ${can("admin") ? `<a href="/admin">Accounts</a>` : ""}<a href="/login#password">Password</a><button id="signOut" class="link">Sign out</button>`;
  $("#signOut").onclick = async () => { await send("/api/logout", { method: "POST" }).catch(() => {}); location.href = "/login"; };
  if (!can("analyst")) document.querySelector(".replay").hidden = true;   // viewers read; analysts and admins act
}
async function init() {
  S.me = await api("/api/me");
  if (S.me.must_change) { location.href = "/login"; return; }
  initUser();
  S.meta = await api("/api/meta");
  S.weights = { ...S.meta.weights, ...(S.me.prefs.weights || {}) };
  $("#sectors").innerHTML = S.meta.sectors.map((s) => `<button data-id="${s.id}" title="${esc(s.label)}${s.naics.length ? ` (NAICS ${s.naics.join(", ")})` : ""}">${esc(s.short)}</button>`).join("");
  $("#sectors").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) setSector(b.dataset.id); });
  $("#replaySel").innerHTML = S.meta.replays.map((r) => `<option value="${r.id}">${esc(r.label)} (${r.valid.slice(0, 10)})${r.kind === "news" ? " · news" : ""}</option>`).join("");
  if (!S.meta.replays.length) $("#replayBtn").disabled = true;   // no replay files on this install
  $("#replayBtn").onclick = async () => {   // a news replay waits on the model for a few seconds
    const b = $("#replayBtn"); b.disabled = true; b.textContent = "Loading replay";
    try {
      const r = await send(`/api/replay/${$("#replaySel").value}`, { method: "POST" }), d = await r.json();
      if (r.ok) showReplay(d); else toast({ event: "Replay failed", note: d.detail || `error ${r.status}` });
    } catch (e) { toast({ event: "Replay failed", note: e.message }); }
    b.disabled = false; b.textContent = "Replay real event";
  };
  $("#replayClear").onclick = () => api("/api/replay", { method: "DELETE" }).then(() => showReplay(null));
  $("#byScore").onclick = () => { S.rankBy = "score"; renderRank(); };
  $("#byShare").onclick = () => { S.rankBy = "share"; renderRank(); };
  $("#resetW").onclick = () => { S.weights = { ...S.meta.weights }; renderWeights(); rescore(); savePrefs(); };
  renderWeights(); initSearch(); initAsk(); initLayout();
  initMap().catch((e) => { $("#mapwrap").insertAdjacentHTML("beforeend", `<div class="empty" style="margin:24px;position:relative">Map failed to load: ${esc(e.message)}</div>`); });
  const link = new URLSearchParams(location.hash.slice(1));   // deep link: #sector=ships&county=28059
  const has = (id) => S.meta.sectors.some((s) => s.id === id);
  await setSector(has(link.get("sector")) ? link.get("sector") : has(S.me.prefs.sector) ? S.me.prefs.sector : S.meta.sectors[0].id, false);
  await loadAlerts();
  if (/^\d{5}$/.test(link.get("county") || "")) openCounty(link.get("county"), true);
  const es = new EventSource("/api/stream");
  es.onmessage = (e) => { const m = JSON.parse(e.data); if (m.replay) showReplay(m.replay); loadAlerts([...(m.new || []), ...(m.changed || [])], true); };   // a replay started by anyone shows for everyone
  es.onerror = () => { api("/api/me", QUIET).catch(() => {}); };   // the server ends the stream when the session does; this sends the browser to sign in
}

/* ---------- map ---------- */
async function initMap() {
  $("#legend").innerHTML = `<div>Risk index</div><div class="ramp"></div><div class="ends"><span>0</span><span>50</span><span>100</span></div>
    <div class="key"><span class="ring"></span>ring size: spend in this view</div>
    <div class="key"><span class="al red"></span>red alert, new or changed</div><div class="key"><span class="al orange"></span>orange alert, new or changed</div>
    <div class="key"><span class="al quiet"></span>ongoing condition</div><div class="key"><span class="al area"></span>area drawn by the source</div>
    <div class="key"><span class="vo"></span>volcano, epicentre or storm behind an alert</div><div class="key"><span class="st"></span>second-tier site near an alert</div><div class="key"><span class="nw"></span>news signal, unverified</div>`;
  await MapView.init($("#map"), {
    hover(p, x, y, site) {
      const tip = $("#tip"); if (!p && !site) { tip.hidden = true; return; }
      if (site) tip.innerHTML = `<b>${esc(site.name)}, ${esc(site.state)}</b>Second-tier site: ${money(site.value)} in subawards${site.figures?.subrecipients ? ` to ${site.figures.subrecipients} supplier${site.figures.subrecipients === 1 ? "" : "s"}` : ""}<br>${esc(cap(site.basis || ""))}${site.alert ? `<br><span style="color:#ffd08a">${esc(site.alert)}</span>` : ""}`;
      else {
        const r = S.byFips.get(p.fips), lv = S.redFips.has(p.fips) ? "red" : "orange";
        const al = (S.alertFips.has(p.fips) ? `<br><span style="color:${lv === "red" ? "#ff8a84" : "#ffd08a"}">${S.quietFips?.has(p.fips) ? "Ongoing condition" : `Active alert, ${lv}`}</span>` : "") + (S.newsFips.has(p.fips) ? `<br><span style="color:#c9b1ff">News signal, unverified</span>` : "");
        tip.innerHTML = `<b>${esc(p.name)}, ${p.state}</b>` + (r ? `${money(r.amount)} · ${pct(r.share)} of ${isAll() ? "all Defense contracts" : "sector"}<br>Risk index ${total(r).toFixed(0)}` : isAll() ? "No Defense contracts on record" : "No spend in this sector") + al;
      }
      const w = $("#mapwrap").clientWidth; tip.style.left = Math.max(4, Math.min(x + 14, w - 270)) + "px"; tip.style.top = y + 14 + "px"; tip.hidden = false;
    },
    click(p) { openCounty(p.fips); },
    siteClick(site) { openCounty(site.fips); },
  });
  S.mapReady = true; paintMap(); paintAlerts();
}
function paintMap() {
  if (!S.mapReady) return;
  const max = S.rows.length ? S.rows[0].amount : 1;
  MapView.setData(new Map(S.rows.map((r) => [r.fips, total(r)])),
    S.rows.slice(0, 40).filter((r) => r.lon != null).map((r) => ({ lon: r.lon, lat: r.lat, state: r.state, r: 3 + 25 * Math.sqrt(r.amount / max) })));
}
const ringsOf = (g) => !g ? [] : g.type === "Polygon" ? [g.coordinates[0]] : g.type === "MultiPolygon" ? g.coordinates.map((p) => p[0]) : g.type === "FeatureCollection" ? g.features.flatMap((f) => ringsOf(f.geometry)) : g.type === "Feature" ? ringsOf(g.geometry) : g.type === "GeometryCollection" ? g.geometries.flatMap(ringsOf) : [];
function paintAlerts() {
  // counties by how they are drawn: red filled and pulsing, orange a steady line, ongoing conditions (and acknowledged alerts) dotted
  const set = (f) => new Set(S.alerts.filter(f).flatMap((a) => a.counties.map((c) => c.fips)));
  const top = (a) => HAZ(a) && a.status === "OPEN" && !a.ongoing;
  const red = set((a) => top(a) && a.level === "red"), orange = set((a) => top(a) && a.level !== "red"), quiet = set((a) => HAZ(a) && a.ongoing), news = set((a) => !HAZ(a) && a.status === "OPEN");
  for (const f of red) { orange.delete(f); quiet.delete(f); } for (const f of orange) quiet.delete(f);
  S.redFips = red; S.quietFips = quiet; S.alertFips = new Set([...red, ...orange, ...quiet]); S.newsFips = news;
  if (!S.mapReady) return;
  MapView.setAlerts({ red, orange, quiet, news });
  MapView.setAreas(S.alerts.filter((a) => top(a) && a.geometry).map((a) => ({ rings: ringsOf(a.geometry), level: a.level })));
  const storms = S.alerts.filter((a) => a.kind === "cyclone" && a.status === "OPEN");   // the forecast track is asked for only while a storm's forecast holds an alert open
  if (!storms.length) MapView.setTracks([]);
  else api("/api/cyclones", QUIET).then((g) => MapView.setTracks((g.features || []).filter((f) => f.properties.layer === "track").map((f) => ({ line: f.geometry.coordinates, level: (storms.find((a) => a.detail?.storm_id === f.properties.storm_id) || storms[0]).level })))).catch(() => {});
  MapView.setPoints(S.alerts.filter((a) => HAZ(a) && a.status === "OPEN" && a.lon != null && a.detail?.origin_name && a.kind !== "tsunami")   /* a tsunami's origin is an earthquake that can be an ocean away: its counties are shaded, its origin is not marked */.map((a) => ({ lon: a.lon, lat: a.lat, level: a.level, name: a.detail.origin_name })));
  const seen = new Set();   // a site under two alerts is drawn once
  MapView.setSites(S.alerts.filter(top).flatMap((a) => (a.near || []).map((st) => ({ ...st, alert: a.event }))).filter((st) => !seen.has(st.site_id) && seen.add(st.site_id)));
}

/* ---------- left panel ---------- */
async function setSector(id, remember = true) {
  const was = S.sector ? scope() : null;
  S.sector = id; if (remember) savePrefs();
  for (const b of $("#sectors").children) b.classList.toggle("on", b.dataset.id === id);
  S.rows = await api(`/api/sector/${id}`);
  S.byFips = new Map(S.rows.map((r) => [r.fips, r]));
  const v = view();
  $("#wNote").textContent = `The index is a weighted mix of three sub-scores, each 0 to 100. Concentration reaches 100 when a county holds ${pct(v.full_at, 0)} of ${isAll() ? "all Defense contract spend" : "the sector's national spend"}. Weather warnings and news signals are shown separately and do not change it.`;
  if (was && was !== scope()) await loadAlerts();   // the right-hand panel counts dollars in the view's scope
  rescore();
  if (S.selected) openCounty(S.selected);
}
function rescore() { renderRank(); renderKpis(); paintMap(); }
function renderKpis() {
  const m = S.meta, s = view();
  const high = S.rows.filter((r) => total(r) >= 70).length;
  const open = S.alerts.filter((a) => a.status === "OPEN" && HAZ(a)), nw = S.alerts.filter((a) => a.status === "OPEN" && a.kind === "news").length;
  const atRisk = new Map(); open.forEach((a) => a.counties.forEach((c) => atRisk.set(c.fips, c.total)));
  const sum = [...atRisk.values()].reduce((a, b) => a + (b || 0), 0);
  $("#kpis").innerHTML = `
    ${isAll() ? `<div class="kpi"><b class="num">${money(s.total)}</b><span>all DoD prime contract obligations, ${esc(m.window)}</span></div>
    <div class="kpi"><b class="num">${s.tracked.toLocaleString()}</b><span>counties hold ${money(m.spend_floor)} or more, of ${s.counties.toLocaleString()} with Defense work</span></div>`
    : `<div class="kpi"><b class="num">${money(m.monitored_total)}</b><span>monitored DoD obligations, ${esc(m.window)}</span></div>
    <div class="kpi"><b class="num">${money(s.total)}</b><span>in this sector, ${s.counties} counties</span></div>`}
    <div class="kpi"><b class="num">${high}</b><span>counties at risk index 70 or more</span></div>
    <div class="kpi ${open.length ? "hot" : ""}"><b class="num">${open.length ? money(sum) : "none"}</b><span>${open.length ? `under ${open.length} open warning${open.length > 1 ? "s" : ""}` : "open warnings"}</span></div>
    ${nw ? `<div class="kpi nw wide"><b class="num">${nw}</b><span>open news signal${nw > 1 ? "s" : ""}, unverified</span></div>` : ""}`;
}
/* The left column opens on what is active: the counties under an alert that is new, changed or red, one line each,
   highest level first. The ranking by risk index is the baseline and is folded below while that list has anything in
   it; the button brings it back, and the choice holds until the page is loaded again. */
function renderActive() {
  const by = new Map();
  for (const a of S.alerts) {
    if (a.ongoing || a.status !== "OPEN") continue;
    for (const c of a.counties) {
      const r = by.get(c.fips) || { fips: c.fips, name: c.name, state: c.state, total: 0, level: 0, kinds: new Set(), isNew: false };
      r.total = Math.max(r.total, c.total || 0); r.level = Math.max(r.level, HAZ(a) ? RANK[a.level] || 0 : 0); r.kinds.add(a.kind); r.isNew = r.isNew || !!a.new_for_you; by.set(c.fips, r);
    }
  }
  const rows = [...by.values()].sort((x, y) => (y.kinds.size > 1) - (x.kinds.size > 1) || y.level - x.level || y.total - x.total), shown = rows.slice(0, 10);
  $("#activeSec").hidden = !rows.length;
  $("#activeNote").textContent = rows.length > shown.length ? `${shown.length} of ${rows.length}` : "";
  $("#active").innerHTML = shown.map((r) => `<li tabindex="0" data-f="${esc(r.fips)}" class="${r.fips === S.selected ? "sel" : ""}"><span class="dot lv${r.level}${r.isNew ? " isnew" : ""}" title="${r.level === 4 ? "Red" : r.level === 3 ? "Orange" : "News signal only"}${r.isNew ? ", changed since you last looked" : ""}"></span>
    <span class="nm">${esc(r.name)}, ${esc(r.state)}</span><span class="kd">${[...r.kinds].map((k) => esc(KIND[k] || String(k).toUpperCase())).join(" + ")}</span><span class="sc num">${money(r.total)}</span></li>`).join("");
  $("#active").onclick = (e) => { const li = e.target.closest("li"); if (li) openCounty(li.dataset.f, true); };
  $("#active").onkeydown = (e) => { if (e.key === "Enter") e.target.click(); };
  const folded = S.rankOpen == null ? rows.length > 0 : !S.rankOpen;
  $("#rank").hidden = folded; $("#rankFold").textContent = folded ? "show" : "hide"; $("#rankFold").hidden = !rows.length;
  $("#rankFold").onclick = () => { S.rankOpen = folded; renderActive(); };
}
function renderRank() {
  renderActive();
  $("#byScore").classList.toggle("on", S.rankBy === "score"); $("#byShare").classList.toggle("on", S.rankBy === "share");
  const rows = [...S.rows].sort((a, b) => S.rankBy === "score" ? total(b) - total(a) : b.share - a.share).slice(0, 14);
  $("#rankTitle").textContent = S.rankBy === "score" ? "Highest risk index" : isAll() ? "Largest share of all Defense contracts" : "Largest share of sector";
  $("#rank").innerHTML = rows.map((r, i) => `<li tabindex="0" data-f="${r.fips}" class="${r.fips === S.selected ? "sel" : ""}"><span class="n num">${i + 1}</span>
    <span class="nm">${esc(r.name)}, ${r.state}${S.alertFips.has(r.fips) ? (S.redFips.has(r.fips) ? "<i title='Red alert'>!</i>" : S.quietFips?.has(r.fips) ? "<i class='og' title='Ongoing condition'>!</i>" : "<i class='lv-orange' title='Orange alert'>!</i>") : ""}${S.newsFips.has(r.fips) ? "<i class='nw' title='News signal, unverified'>N</i>" : ""}</span><span class="sh num">${pct(r.share)}</span><span class="sc num">${total(r).toFixed(0)}</span></li>`).join("");
  $("#rank").onclick = (e) => { const li = e.target.closest("li"); if (li) openCounty(li.dataset.f, true); };
  $("#rank").onkeydown = (e) => { if (e.key === "Enter") e.target.click(); };
}
function renderWeights() {
  $("#weights").innerHTML = Object.keys(LABEL).map((k) => `<div class="wrow"><label for="w_${k}">${LABEL[k]}</label>
    <input id="w_${k}" type="range" min="0" max="100" value="${Math.round(S.weights[k] * 100)}"><span class="num" id="wv_${k}"></span></div>`).join("");
  const show = () => { const t = Object.values(S.weights).reduce((a, b) => a + b, 0) || 1; for (const k of Object.keys(LABEL)) $(`#wv_${k}`).textContent = `${Math.round(100 * S.weights[k] / t)}%`; };
  for (const k of Object.keys(LABEL)) {
    $(`#w_${k}`).oninput = (e) => { S.weights[k] = e.target.value / 100; show(); rescore(); };
    $(`#w_${k}`).onchange = () => { savePrefs(); if (S.selected) openCounty(S.selected); };   // save, and refresh the open county once, when the slider is let go
  }
  show();
}

/* ---------- alerts ----------
   The list is by change, not by condition. "New or changed" holds what opened, came back or changed level in the last
   day, or since this account last marked the list as seen; everything else that is still open is an ongoing condition
   and sits in a folded list. The server works both out (alerts.mark); the page only draws them. */
const QUIET = { headers: { "X-Background": "1" } };   // a fetch the page makes by itself: it must not count as the person being active
async function loadAlerts(fresh = [], quiet = false) {
  const asked = scope(), opt = quiet ? QUIET : undefined;
  const [d, h] = await Promise.all([api(`/api/alerts?scope=${asked}`, opt), api(`/api/alerts/history?scope=${asked}`, opt).catch(() => ({ changes: [], days: 30 }))]);
  if (asked !== scope()) return;   // the view changed while this was loading; the newer request will paint
  S.alerts = d.alerts; S.situations = d.situations || []; S.meta.poll = d.poll; S.news = d.news; S.feeds = d.feed_status || []; S.feedProblems = d.feed_problems || [];
  S.info = { seen_at: d.seen_at, now: d.now, ongoing_days: d.ongoing_days, counts: d.counts || {} }; S.history = h.changes || []; S.historyDays = h.days || 30;
  renderFeeds();
  const replaying = S.alerts.some((a) => a.is_replay);
  $("#replayClear").hidden = !replaying;
  if (!replaying) $("#replayBar").hidden = true;
  paintAlerts(); renderAlerts(); renderKpis(); renderRank(); applyLayout();
  const all = [...new Set(fresh)].map((id) => S.alerts.find((x) => x.alert_id === id)).filter(Boolean), got = all.filter(HAZ);
  all.filter((a) => a.kind === "news").forEach(toast);
  if (got.length > 2) {
    const fips = new Map(); got.forEach((a) => a.counties.forEach((c) => fips.set(c.fips, c.total || 0)));
    toast({ is_replay: got[0].is_replay, event: `${got.length} new or changed warnings`, dollars_at_risk: [...fips.values()].reduce((x, y) => x + y, 0), county_count: fips.size });
  } else got.forEach(toast);
  if (all.length && all[0].is_replay && S.mapReady) MapView.fitTo([...new Set(all.flatMap((a) => a.counties.map((c) => c.fips)))]);
}
const link = (url, text) => /^https?:\/\//i.test(url || "") ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${text}</a>` : text;
const utc = (t) => { const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(t || "") ? t : (t || "") + "Z"); return isNaN(d) ? esc((t || "").slice(0, 16).replace("T", " ")) : d.toISOString().slice(0, 16).replace("T", " ") + " UTC"; };   // some times arrive in local time with an offset
const ackPart = (a) => a.status === "OPEN" ? (can("analyst") ? `<button data-ack="${esc(a.alert_id)}">Acknowledge</button>` : "")
  : `<span class="cos seen">Acknowledged${a.acked_by ? ` by ${esc(a.acked_by)}` : ""}${a.acked_at ? ` · ${utc(a.acked_at)}` : ""}</span>`;
const briefBtn = (a) => `<a href="/api/brief/${encodeURIComponent(a.alert_id)}?scope=${scope()}" data-brief="${esc(a.alert_id)}" role="button">Brief</a>`;

/* The life of an alert on its card: what it is to this account, when it was first seen here, when it last changed. */
const CHANGE_TAG = { reopened: "BACK", raised: "RAISED", lowered: "LOWERED" }, CHANGE_WORD = { opened: "opened", reopened: "back after ending", raised: "level raised", lowered: "level lowered", closed: "closed", acknowledged: "acknowledged" };
function lifeTag(a) {
  if (a.is_replay) return '<span class="tag">REPLAY</span>';
  if (a.new_for_you) return `<span class="tag new" title="Changed since you last marked this list as seen">${CHANGE_TAG[a.last_change?.change] || "NEW"}</span>`;
  return a.ongoing ? `<span class="tag og" title="Unchanged for ${daysText(ongoingDays())} or more, or acknowledged">ONGOING</span>` : '<span class="tag live">LIVE</span>';
}
function lifeLine(a) {
  if (a.is_replay || !a.first_seen) return "";
  const lc = a.last_change, moved = lc && lc.change !== "opened" ? ` · <b>${esc(CHANGE_WORD[lc.change] || lc.change)}${lc.from_level ? ` from ${esc(lc.from_level)} to ${esc(lc.level)}` : ""}</b> ${utc(lc.changed_at)}` : "";
  return `<div class="cos life">${a.found_running ? `Already running when this system first saw it, ${utc(a.first_seen)}` : `First seen here ${utc(a.first_seen)}`}${moved}</div>`;
}
function inEffect(a) {   // "since 2026-12-20 21:00 UTC (3 hours ago) until ..." in the source's own times; a start can lie ahead
  const now = nowMs(), st = ms(a.effective), en = ms(a.expires);
  const head = st == null ? "start not given" : st > now ? `from <b>${utc(a.effective)}</b> (starts in ${gap(st - now)})` : `since <b>${utc(a.effective)}</b> (${gap(now - st)} ago)`;
  return head + (en == null ? ", no end time given" : ` until <b>${utc(a.expires)}</b>${en < now ? " (that time has passed; the source still lists it)" : ""}`);
}
function siteLine(a) {   // the second-tier sites an alert is tied to, inside the source's own area first
  const n = a.near || []; if (!n.length) return "";
  const head = a.near_inside ? `<b>${a.near_inside}</b> second-tier site${a.near_inside > 1 ? "s" : ""} inside ${a.kind === "cyclone" ? "the forecast cone" : a.kind === "earthquake" ? "the area of strong shaking" : "the warned area"}` : a.geometry ? "Second-tier sites near the warned area" : "Second-tier sites in these counties";
  return `<div class="cos near" title="${esc(a.near_note || "")}">${head}: ${n.slice(0, 3).map((st) => `<a data-f="${esc(st.fips)}">${esc(st.name)}, ${esc(st.state)}</a> ${money(st.value)}${st.km != null && !st.inside ? ` (${st.km} km)` : ""}`).join(" · ")}${a.near_total > 3 ? ` · and ${a.near_total - 3} more` : ""}</div>`;
}
function hazardCard(a, opt = {}) {   // opt.quiet: an ongoing condition, shorter. opt.compact: inside the county panel, no buttons
  const d = a.detail || {}, cos = a.counties;
  return `<div class="alert lv-${esc(a.level)} ${a.is_replay ? "is-replay" : ""} ${a.status === "ACK" ? "ack" : ""} ${opt.quiet ? "quiet" : ""} ${a.new_for_you ? "isnew" : ""}">
    <div class="tags">${lifeTag(a)}<span class="tag kind">${esc(KIND[a.kind] || String(a.kind).toUpperCase())}</span><span class="tag lv ${esc(a.level)}">${esc(String(a.level).toUpperCase())}</span>${d.footprint === "polygon" ? `<span class="tag wd" title="The source drew an area for this event. It is drawn on the map as a dashed outline and is smaller than the counties listed.">AREA DRAWN</span>` : ""}</div>
    <div class="top"><b>${esc(a.event)}</b><span class="risk num">${money(a.dollars_at_risk)}</span></div>
    ${opt.quiet || !a.headline ? "" : `<div class="cos clamp" title="${esc(a.headline)}">${esc(a.headline)}</div>`}
    <div class="cos">${cos.slice(0, 4).map((c) => `<a data-f="${c.fips}">${esc(c.name)}, ${c.state}</a> ${money(c.total)}`).join(" · ")}${cos.length > 4 ? ` · and ${cos.length - 4} more` : ""}</div>
    <div class="cos win">${a.county_count} ${isAll() ? "" : "monitored "}${a.county_count > 1 ? "counties" : "county"}${isAll() && !a.supplier_count ? "" : ` · ${a.supplier_count} known suppliers`} · ${a.is_replay ? `until ${utc(a.expires)}` : `in effect ${inEffect(a)}`}</div>
    ${!opt.quiet && d.counties_note ? `<div class="cos why clamp" title="${esc(d.counties_note)}">${esc(d.counties_note)}${d.level_note ? ` ${esc(d.level_note)}` : ""}</div>` : ""}
    ${opt.quiet ? "" : siteLine(a)}${lifeLine(a)}
    ${opt.compact ? "" : `<div class="act">${ackPart(a)}${briefBtn(a)}</div>`}</div>`;
}
function newsWhy(a) {
  const n = a.news;
  if (n.basis === "county") return `${n.n_titles} incident headlines were located in this county within ${n.hours} hours; the usual number is ${Math.round(n.usual)}. Dollars are the county's ${isAll() ? "Defense contract spend of every kind" : "monitored spend"}.`;
  return a.counties.length ? `The headline names a tracked supplier. Dollars are ${esc(n.supplier)}'s own obligations in the counties shown.`
    : `The headline names a tracked supplier but no tracked site. ${esc(n.supplier)} has work in ${n.sites} ${n.sites > 1 ? "counties" : "county"} (${money(n.sites_total)}).`;
}
function newsCard(a, opt = {}) {
  const n = a.news, arts = n.articles || [], more = arts.slice(1);
  return `<div class="alert news ${a.is_replay ? "is-replay" : ""} ${a.status === "ACK" ? "ack" : ""} ${opt.quiet ? "quiet" : ""} ${a.new_for_you ? "isnew" : ""}">
    <div class="tags">${lifeTag(a)}<span class="tag nw">NEWS</span><span class="tag wd">UNVERIFIED</span></div>
    <div class="top"><b>${esc(a.event)}</b><span class="risk num">${a.counties.length ? money(a.dollars_at_risk) : ""}</span></div>
    <div class="hl">${link(arts[0]?.url, esc(arts[0]?.title || a.headline))} <span class="cos">${esc(arts[0]?.source || "")}</span></div>
    ${more.length && !opt.quiet ? `<details><summary>${more.length} more headline${more.length > 1 ? "s" : ""}</summary>${more.map((x) => `<div class="hl sm">${link(x.url, esc(x.title))} <span class="cos">${esc(x.source)}</span></div>`).join("")}</details>` : ""}
    ${a.counties.length ? `<div class="cos">${a.counties.slice(0, 4).map((c) => `<a data-f="${c.fips}">${esc(c.name)}, ${c.state}</a> ${money(c.total)}`).join(" · ")}${a.counties.length > 4 ? ` · and ${a.counties.length - 4} more` : ""}</div>` : ""}
    <div class="cos">${n.n_articles} article${n.n_articles > 1 ? "s" : ""}, ${n.n_titles} distinct headline${n.n_titles > 1 ? "s" : ""} · first ${utc(n.first)} · ${a.is_replay ? `last ${utc(n.last)}` : `clears ${utc(a.expires)}`}</div>
    ${opt.quiet ? "" : `<div class="cos why">Not verified. ${newsWhy(a)}</div>`}${lifeLine(a)}
    ${opt.compact ? "" : `<div class="act">${ackPart(a)}${briefBtn(a)}</div>`}</div>`;
}
const card = (a, opt) => a.kind === "news" ? newsCard(a, opt) : hazardCard(a, opt);
/* A situation: the counties where two or more kinds of alert (or weather warnings for two hazards) stand at once, with the server's own sentences (built by rule, no model). */
const SITS_OPEN = 3;   // situation cards shown before the rest are folded away; the server sends them most pressing first
const AGREE = { linked: "ONE EVENT", may_follow: "MAY BE LINKED", separate: "SEPARATE", independent: "INDEPENDENT", one_source: "ONE SOURCE" };
function situationCard(s) {
  const cos = s.counties, title = cos.length === 1 ? `${cos[0].name}, ${cos[0].state}` : `${cos.length} counties`;
  return `<div class="alert sit lv-${esc(s.level || "none")} ${s.is_replay ? "is-replay" : ""} ${s.new_for_you ? "isnew" : ""}">
    <div class="tags">${s.is_replay ? '<span class="tag">REPLAY</span>' : s.new_for_you ? '<span class="tag new">NEW</span>' : ""}${s.kinds.map((k) => `<span class="tag ${k === "news" ? "nw" : "kind"}">${esc(KIND[k] || String(k).toUpperCase())}</span>`).join("")}${s.level ? `<span class="tag lv ${esc(s.level)}">${esc(s.level.toUpperCase())}</span>` : ""}${s.agreement ? `<span class="tag wd" title="${esc(s.reading)}">${esc(AGREE[s.agreement] || s.agreement)}</span>` : ""}</div>
    <div class="top"><b>${esc(title)}</b><span class="risk num">${money(s.total)}</span></div>
    ${s.sentences.map((t) => `<div class="cos say">${esc(t)}</div>`).join("")}
    <div class="cos">${cos.slice(0, 4).map((c) => `<a data-f="${esc(c.fips)}">${esc(c.name)}, ${esc(c.state)}</a> ${money(c.total)}`).join(" · ")}${cos.length > 4 ? ` · and ${cos.length - 4} more` : ""}</div>
    <div class="act"><a href="/api/brief/${encodeURIComponent(s.id)}?scope=${scope()}" data-brief="${esc(s.id)}" role="button">Brief</a></div></div>`;
}
function renderAlerts() {
  const n = ongoingDays(), nd = S.news || {}, where = isAll() ? "counties with Defense work" : "monitored counties";
  const order = (x, y) => (y.is_replay - x.is_replay) || ((y.new_for_you ? 1 : 0) - (x.new_for_you ? 1 : 0)) || ((RANK[y.level] || 0) - (RANK[x.level] || 0)) || ((y.dollars_at_risk || 0) - (x.dollars_at_risk || 0));
  const fresh = S.alerts.filter((a) => !a.ongoing).sort(order), ongoing = S.alerts.filter((a) => a.ongoing).sort(order), nNew = fresh.filter((a) => a.new_for_you).length;
  const acked = S.alerts.filter((a) => a.status === "ACK").length, keep = { about: $("#alertSummary details")?.open, og: $("#ongoing")?.open, ms: $("#moreSits")?.open, ch: $("#changes")?.open };
  $("#alertTitle").textContent = isAll() ? "Alerts over counties with Defense work" : "Alerts over monitored counties";
  $("#alertSummary").innerHTML = `<b>${fresh.length}</b> new or changed, <b>${ongoing.length}</b> ongoing. ${nNew ? `<b>${nNew}</b> changed since you last marked this list as seen` : "Nothing has changed since you last marked this list as seen"}${S.info.seen_at ? ` (${utc(S.info.seen_at)})` : ` (never; the last ${daysText(n)} counts as new)`}.
    <button id="seenBtn" class="link" type="button"${nNew ? "" : " disabled"}>Mark all as seen</button>
    <details class="about"${keep.about ? " open" : ""}><summary>About this list</summary>An alert is listed by what changed, not by the condition holding. It is under "new or changed" while its last change (opened, back after ending, level raised or lowered) is under ${daysText(n)} old, or newer than the time you last marked the list as seen. After that it is an ongoing condition and stays in the quiet list until it changes again. An acknowledged alert is quiet too, until its level is raised.
    A warning counts only where a county holds ${money(S.meta.spend_floor)} or more of ${isAll() ? "Defense contracts of any kind" : "monitored spend"}. Dollars are contract obligations for work performed in the county, not an estimate of damage. Red is the source's "Extreme", orange its "Severe".</details>`;
  const lv = (l) => l ? `<span class="tag lv ${esc(l)}">${esc(String(l).toUpperCase())}</span>` : "";
  const changes = S.history.map((h) => `<li><span class="num">${utc(h.changed_at)}</span><span><span class="tag ch ${esc(h.change)}">${esc(String(h.change).toUpperCase())}</span>${h.from_level ? `${lv(h.from_level)}<span aria-hidden="true">&rarr; </span>` : ""}${lv(h.level)}${esc(h.event || h.alert_id)}${h.status === "ENDED" && h.change !== "closed" ? " <em>(since closed)</em>" : ""}${h.found_running ? ` <em>(already running when first seen, ${utc(h.recorded_at)})</em>` : ""}</span></li>`).join("");
  const sits = S.situations || [];
  $("#alerts").innerHTML = (sits.length ? `<div class="sechead sub"><h2>What stands together</h2><span class="fine" title="${esc(sits[0].rule)}">counties under two or more kinds of alert, or two weather hazards</span></div>${sits.slice(0, SITS_OPEN).map(situationCard).join("")}${sits.length > SITS_OPEN ? `<details id="moreSits"${keep.ms ? " open" : ""}><summary>More counties with signals together <b class="badge">${sits.length - SITS_OPEN}</b></summary>${sits.slice(SITS_OPEN).map(situationCard).join("")}</details>` : ""}` : "")
    + `<div class="sechead sub"><h2>New or changed</h2><span class="fine">last ${daysText(n)}, or since you last looked</span></div>`
    + (fresh.map((a) => card(a)).join("") || `<div class="empty">Nothing new or changed over ${where}.${!S.alerts.length && can("analyst") ? " Use <b>Replay real event</b> to run a past storm through the same pipeline." : ""}</div>`)
    + `<details id="ongoing"${keep.og ? " open" : ""}><summary>Ongoing conditions <b class="badge">${ongoing.length}</b></summary>
        <p class="fine">Open alerts unchanged for ${daysText(n)} or more${acked ? `, and the ${acked} acknowledged` : ""}. Each comes back to the list above when its level changes.</p>
        ${ongoing.map((a) => card(a, { quiet: true })).join("") || `<div class="empty">No ongoing condition over ${where}.</div>`}</details>`
    + `<details id="changes"${keep.ch ? " open" : ""}><summary>Changes in the last ${S.historyDays} days <b class="badge">${S.history.length}</b></summary>
        <p class="fine">Every change to a live alert, newest first; closed alerts stay here. Changes from before this system began recording are not listed.</p>
        ${changes ? `<ul id="changeList">${changes}</ul>` : `<div class="empty">No change recorded in this period.</div>`}</details>`;
  const feed = nd.error ? esc(nd.error) : nd.behind ? `Catching up: ${nd.behind} files still to read.`
    : nd.last ? `Read to ${nd.last.slice(11)} · ${nd.read_24h.toLocaleString()} articles in the last 24 hours${nd.waiting ? ` · ${nd.waiting} headlines waiting for the model` : ""}.` : "Waiting for the first file.";
  $("#newsSummary").innerHTML = `<b>News signals</b> are headlines that name a tracked supplier, or pile up in one monitored county, sorted by a language model. Nobody has verified them. A signal clears ${nd.ttl_hours || 36} hours after its last article.${isAll() ? " News watches the suppliers and counties of the five sectors only." : ""} ${feed}
    News data: <a href="https://www.gdeltproject.org/" target="_blank" rel="noopener noreferrer">the GDELT Project</a>.`;
  $("#right").onclick = (e) => {
    const sb = e.target.closest("#seenBtn");
    if (sb) { sb.disabled = true; api("/api/alerts/seen", { method: "POST" }).then(() => loadAlerts()).catch((err) => { sb.disabled = false; toast({ event: "Could not mark the list as seen", note: err.message }); }); return; }
    const br = e.target.closest("a[data-brief]"); if (br) { e.preventDefault(); return openBrief(br.dataset.brief); }
    const f = e.target.closest("a[data-f]"); if (f) return openCounty(f.dataset.f, true);
    const b = e.target.closest("button[data-ack]");
    if (b) { b.disabled = true; api(`/api/alerts/${encodeURIComponent(b.dataset.ack)}/ack`, { method: "POST" }).then(() => loadAlerts()).catch((err) => { b.disabled = false; toast({ event: "Could not acknowledge", note: err.message }); }); }
  };
}

/* ---------- feed status: every outside source with its last success and last failure, in the header and in the left column ---------- */
const FEED_STATE = { ok: "answering", failing: "FAILING", stale: "no recent answer", off: "not polled on this server", paused: "paused by an admin", seeded: "read by the seed job", absent: "not loaded" };
const shortTime = (t) => t ? esc(String(t).slice(5, 16)) : "never";   // "12-20 00:29" from "2026-12-20 00:29 UTC"
function renderFeeds() {
  const fs = S.feeds, live = $("#live"), polled = fs.filter((f) => f.every_seconds), bad = fs.filter((f) => f.state === "failing"), stale = fs.filter((f) => f.state === "stale"), on = polled.some((f) => f.polling);
  const okN = polled.filter((f) => f.state === "ok").length, part = polled.filter((f) => f.warning && f.state === "ok"), wx = fs.find((f) => f.id === "nws");
  live.className = "live " + (bad.length ? "err" : stale.length || part.length ? "warn" : on ? "ok" : "");
  live.title = "Feed status: tap or click for each feed's last success and last failure. The same table is in the left column.";
  live.querySelector("span").textContent = bad.length ? `Feed failing: ${bad.map((f) => `${f.label}, last answered ${String(f.last_success || "never").slice(5)}`).join("; ")}`
    : stale.length ? `No recent answer from ${stale.map((f) => f.label).join(", ")}` : !on ? "Feeds not polling"
    : `Live · ${okN} of ${polled.length} feeds answering${part.length ? `, ${part.length} in part` : ""}${wx?.last_success ? ` · weather polled ${wx.last_success.slice(11, 16)}, ${wx.counts?.warnings ?? 0} county warnings nationwide` : ""}`;
  S.feedText = fs.map((f) => `${f.label}: ${FEED_STATE[f.state] || f.state}. Last success ${f.last_success || "never"}. Last failure ${f.last_failure ? `${f.last_failure}: ${f.error || "no reason recorded"}` : "none recorded"}.${f.warning ? ` In part: ${f.warning}` : ""}`).join("\n");
  const every = (sec) => !sec ? "" : sec >= 86400 ? " Polled daily." : sec >= 3600 ? ` Polled every ${Math.round(sec / 3600)} h.` : ` Polled every ${Math.max(1, Math.round(sec / 60))} min.`;
  // One line per feed; a second line only where there is something to say: not answering, a part failure, the last failure's reason.
  $("#feeds").innerHTML = `<tr><th>Feed</th><th class="r">Last success</th><th class="r">Last failure</th></tr>` + fs.map((f) => {
    const more = [!["ok", "seeded"].includes(f.state) ? `<b>${esc(FEED_STATE[f.state] || f.state)}</b>` : "", f.state === "seeded" ? "read by the seed job, not polled" : "", f.warning ? `in part: ${esc(f.warning)}` : "", f.last_failure && f.error ? `last failure: ${esc(f.error)}` : ""].filter(Boolean);
    const cls = `fs-${esc(f.state)}${f.warning && f.state === "ok" ? " fs-part" : ""}`;
    return `<tr class="${cls}" title="${esc(f.note || "")}${every(f.every_seconds)}"><td><i class="dot"></i><a class="fl" href="/feeds">${esc(f.label)}</a></td><td class="r num">${shortTime(f.last_success)}</td><td class="r num">${f.last_failure ? shortTime(f.last_failure) : "none"}</td></tr>`
      + (more.length ? `<tr class="sub ${cls}"><td colspan="3"><small>${more.join(" · ")}</small></td></tr>` : "");
  }).join("");
  // Feeds the run record says are in trouble (runs.problems): failed several runs in a row, or a scheduled feed well past its interval. A strip of its own, not an alert.
  const seenBad = new Set([...bad, ...stale].map((f) => f.id));
  const trouble = (S.feedProblems || []).filter((p) => !seenBad.has(p.id)).map((p) => `<div class="empty warnbox feedprob"><b>Data feed: ${esc(p.title)}.</b> ${esc(p.why[0].toUpperCase() + p.why.slice(1))}${p.error ? `; last error: ${esc(p.error)}` : ""}. Last good run ${esc(p.last_ok || "never")}. <a href="/feeds#feed=${encodeURIComponent(p.id)}">Its runs</a></div>`);
  $("#feedNote").innerHTML = trouble.join("") + [...bad, ...stale].map((f) => `<div class="empty warnbox"><b>${esc(f.label)} ${f.state === "failing" ? "is failing" : "has not answered lately"}.</b> Last success ${esc(f.last_success || "never")}${f.last_failure ? `; last failure ${esc(f.last_failure)}: ${esc(f.error || "no reason recorded")}` : ""}. Its alerts are as of the last success; nothing is ended on a failed poll.</div>`).join("");
}

function showReplay(r) {
  const bar = $("#replayBar");
  if (!r) { bar.hidden = true; return; }
  bar.hidden = false; const at = r.valid.slice(0, 16).replace("T", " ");
  bar.textContent = (r.by ? `Started by ${r.by}. ` : "") + (r.kind === "news" ? `REPLAY: real headlines published up to ${at} UTC, ${r.label}, sorted and matched the same way as live news, against today's spending. Source: ${r.source}.`
    : `REPLAY: real warnings in effect on ${at} UTC during ${r.label}, applied to today's spending. Source: ${r.source}.`);
}
function note(text) {   // a plain message: what a hover would have shown, or the full feed status
  const t = document.createElement("div"); t.className = "toast note"; t.textContent = text; t.onclick = () => t.remove();
  for (const old of document.querySelectorAll("#toasts .note")) old.remove();
  $("#toasts").appendChild(t); setTimeout(() => t.remove(), 7000);
}
function toast(a) {
  const t = document.createElement("div"); t.className = "toast" + (a.kind === "news" ? " nw" : ""); t.onclick = () => t.remove();
  t.innerHTML = a.note ? `<b>${esc(a.event)}</b><br>${esc(a.note)}`
    : a.kind === "news" ? `<b>${a.is_replay ? "REPLAY · " : ""}NEWS, not verified · ${esc(a.event)}</b><br>${esc(a.headline || "")}`
    : `<b>${a.is_replay ? "REPLAY · " : ""}${esc(a.event)}</b><br>${money(a.dollars_at_risk)} of ${isAll() ? "Defense contract" : "monitored"} spend in ${a.county_count} ${a.county_count > 1 ? "counties" : "county"}`;
  $("#toasts").appendChild(t); setTimeout(() => t.remove(), 9000);
  while ($("#toasts").children.length > 4) $("#toasts").firstChild.remove();
}

/* ---------- the brief of an alert, shown in the panel ----------
   GET /api/brief/{id} answers plain text with a few marks: # headings, - bullets, **bold**, bare web addresses and a
   --- rule. briefHtml() escapes every character first and then adds only its own tags, so nothing in the text can
   become markup; only http and https addresses become links. */
function briefHtml(src, skipTitle = false) {
  const inline = (t) => esc(t).replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>").replace(/\bhttps?:\/\/(?:(?!&quot;|&lt;|&gt;)[^\s<>"'`])+/gi, (u) => {
    const tail = (u.match(/[.,;:!?)\]]+$/) || [""])[0], url = tail ? u.slice(0, -tail.length) : u;   // the full stop or bracket after an address is not part of it
    return `<a href="${url}" target="_blank" rel="noopener noreferrer">${url}</a>${tail}`;
  });
  const out = []; let list = null, para = null, first = true;
  const flush = () => { if (list) out.push(`<ul>${list.map((i) => `<li>${i}</li>`).join("")}</ul>`); if (para) out.push(`<p>${para.join(" ")}</p>`); list = para = null; };
  for (const raw of String(src).split(/\r?\n/)) {
    const line = raw.trim(); let m;
    if (!line) flush();
    else if ((m = line.match(/^(#{1,4})\s+(.*)$/))) { flush(); if (!(skipTitle && first && m[1].length === 1)) out.push(`<h${m[1].length + 1}>${inline(m[2])}</h${m[1].length + 1}>`); first = false; }
    else if (/^(-{3,}|\*{3,}|_{3,})$/.test(line)) { flush(); out.push("<hr>"); }
    else if ((m = line.match(/^[-*]\s+(.*)$/))) { if (para) flush(); (list = list || []).push(inline(m[1])); }
    else { if (list) flush(); (para = para || []).push(inline(line)); }
  }
  flush(); return out.join("");
}
async function copyText(text) {   // the clipboard interface needs a secure page; the old way still works over plain http on a local network
  try { await navigator.clipboard.writeText(text); return true; } catch (_) { /* fall through */ }
  const t = document.createElement("textarea"); t.value = text; t.setAttribute("readonly", ""); t.style.cssText = "position:fixed;left:-999px;top:0"; document.body.appendChild(t); t.select(); t.setSelectionRange(0, text.length);
  let ok = false; try { ok = document.execCommand("copy"); } catch (_) { /* not copied */ } t.remove(); return ok;
}
async function openBrief(id) {
  const a = S.alerts.find((x) => x.alert_id === id), href = `/api/brief/${encodeURIComponent(id)}?scope=${scope()}`;
  S.selected = null; S.panel = { t: "brief", id }; if (S.mapReady) MapView.setSelected(null);
  const dr = $("#drawer"); dr.hidden = false; dr.scrollTop = 0; $("#tip").hidden = true; renderRank();
  dr.innerHTML = `<header><div><h1>${esc(a ? a.event : "Alert brief")}</h1></div><button class="close">Close</button></header><div class="empty">Loading the brief.</div>`;
  dr.querySelector(".close").onclick = closeDrawer;
  let text;
  try { const r = await send(href); if (!r.ok) throw new Error(`the server answered ${r.status}`); text = await r.text(); }
  catch (e) { if (S.panel?.id === id && e.message !== "signed out") dr.querySelector(".empty").textContent = `Could not load the brief: ${e.message}`; return; }
  if (S.panel?.id !== id || S.panel.t !== "brief") return;
  const title = a ? a.event : (text.match(/^#\s+(.*)$/m) || [])[1] || "Alert brief";
  dr.innerHTML = `<header><div><h1>${esc(title)}</h1><small>Alert brief${a ? ` · ${a.is_replay ? "replay · " : ""}${esc(a.kind)}${HAZ(a) ? ` · ${esc(a.level)}` : " · unverified"}` : ""}</small></div>
    <span class="hbtns"><button type="button" id="briefCopy">Copy</button><a href="${esc(href)}" target="_blank" rel="noopener noreferrer">Open as text</a><button class="close">Close</button></span></header>
    <section class="brief">${briefHtml(text, true)}</section>`;
  dr.querySelector(".close").onclick = closeDrawer;
  $("#briefCopy").onclick = async (e) => { const ok = await copyText(text); e.target.textContent = ok ? "Copied" : "Copy failed"; setTimeout(() => { if (e.target.isConnected) e.target.textContent = "Copy"; }, 2000); };
}

/* ---------- county drawer ---------- */
function spark(points, color = "#4fd1c5") {
  if (!points || points.length < 2) return "";
  const v = points.map((p) => p[1]), lo = Math.min(...v), hi = Math.max(...v), W = 220, H = 44, span = hi - lo || 1;
  const xy = points.map((p, i) => `${(i / (points.length - 1) * (W - 6) + 3).toFixed(1)},${(H - 4 - (p[1] - lo) / span * (H - 8)).toFixed(1)}`);
  const last = xy[xy.length - 1].split(",");
  return `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Trend from ${esc(points[0][0])} to ${esc(points[points.length - 1][0])}">
    <polyline points="${xy.join(" ")}" fill="none" stroke="${color}" stroke-width="2" vector-effect="non-scaling-stroke"/><circle cx="${last[0]}" cy="${last[1]}" r="3" fill="${color}"/></svg>`;
}
const srcLink = (s, date) => s ? `<span class="src">${link(s.source_url || s.url, esc(s.source))}${date ? `, ${esc(date)}` : ""}</span>` : "";

async function openCounty(fips, fly = false) {
  S.selected = fips; S.panel = { t: "county", id: fips };
  if (S.mapReady) MapView.setSelected(fips);
  const dr = $("#drawer"); dr.hidden = false; $("#tip").hidden = true;
  dr.innerHTML = `<header><div><h1>Loading</h1></div><button class="close">Close</button></header>`;
  dr.querySelector(".close").onclick = closeDrawer;
  renderRank();
  let d;
  try { d = await api(`/api/county/${fips}?sector=${S.sector}`); } catch (e) { dr.innerHTML = `<header><div><h1>Could not load county</h1><small>${esc(e.message)}</small></div><button class="close">Close</button></header>`; dr.querySelector(".close").onclick = closeDrawer; return; }
  if (S.selected !== fips) return;
  const c = d.county, sec = d.spend.find((s) => s.sector === d.sector), lab = (id) => view(id)?.label || id, allv = d.sector === "all";
  if (sec && d.sector !== S.sector) d.notes.unshift(`No ${view().short} spend in this county. Showing ${lab(d.sector).toLowerCase()} instead.`);
  if (fly && S.mapReady) MapView.focus(fips);
  const st = d.stats, un = d.series.UnemploymentRate_Person, lf = d.series.Count_Person_InLaborForce;
  const top = d.suppliers[0];
  const subs = sec ? [
    ["concentration", sec.concentration, (allv ? `${pct(sec.share)} of all Defense contract spend nationwide, rank ${sec.rank}.` : `${pct(sec.share)} of national spend in the sector, rank ${sec.rank}.`) + (top && top.share_of_county != null ? ` Largest supplier holds ${pct(top.share_of_county, 0)} of the county's total.` : "")],
    ["workforce", sec.workforce, sec.workforce == null ? "No workforce data for this county." : `Manufacturing workers are ${pct(sec.mfg_share)} of the labor force. ${sec.lf_change == null ? "" : `Labor force changed ${sec.lf_change >= 0 ? "+" : ""}${pct(sec.lf_change)} in 12 months. `}Context only, not validated.`],
    ["hazard", sec.hazard, `${sec.n_disasters} federal disaster declarations since FY2016, COVID-19 left out.`]] : [];
  const tot = sec ? total(sec) : null;
  dr.innerHTML = `
    <header><div><h1>${esc(c.name)}, ${c.state}</h1><small>County FIPS ${c.fips}${st.Count_Person ? ` · population ${Math.round(st.Count_Person.value).toLocaleString()} (${esc(st.Count_Person.date)})` : ""}</small></div><button class="close">Close</button></header>
    ${d.alerts.map((a) => card(a, { compact: true })).join("")}
    ${(d.volcanoes || []).length ? `<section><div class="sechead"><h2>Volcano notices tied to this county</h2></div><table><tr><th>Volcano</th><th>Level</th><th class="r">From county centre</th></tr>
      ${d.volcanoes.map((v) => `<tr><td>${link(v.url, esc(v.volcano))}<small>${esc(v.kind === "ash" ? "ash advisory" : "alert level")} · ${esc(v.source)} · ${utc(v.sent)}</small></td><td><span class="tag lv ${esc(v.level)}">${esc(String(v.level).toUpperCase())}</span><small>${esc(v.raw_level || "")}</small></td><td class="r num">${v.km == null ? "n/a" : `${Math.round(v.km)} km`}<small>${esc(v.basis || "")}</small></td></tr>`).join("")}</table>
      <p class="fine">Orange and red raise an alert; yellow is shown here only. Sources: USGS Volcano Hazards Program; Washington Volcanic Ash Advisory Center (NOAA).</p></section>` : ""}
    ${(d.notices || []).length ? `<section><div class="sechead"><h2>Earthquakes and tsunami messages tied to this county</h2></div><table><tr><th>Event</th><th>Level</th><th class="r">How it is tied</th></tr>
      ${d.notices.map((v) => `<tr><td>${link(v.url, esc(v.title || v.kind))}<small>${esc(v.kind)} · ${esc(v.source)} · ${utc(v.time)}</small></td><td><span class="tag lv ${esc(v.level)}">${esc(String(v.level).toUpperCase())}</span><small>${esc(v.raw_level || "")}</small></td><td class="r num">${esc(v.how == null ? "" : String(v.how))}<small>${esc(v.basis || "")}</small></td></tr>`).join("")}</table>
      <p class="fine">Yellow and higher raise an alert; anything lower is shown here only. A tsunami message is tied to the whole county though only its shore is warned. Sources: USGS Earthquake Hazards Program; the National and Pacific Tsunami Warning Centers (NOAA).</p></section>` : ""}
    ${d.notes.map((n) => `<div class="empty">${esc(n)}</div>`).join("")}
    ${sec ? `<section><div class="sechead"><h2>${esc(lab(d.sector))}</h2></div>
      <div class="big"><div class="kpi"><b class="num">${money(sec.amount)}</b><span>obligated, ${esc(S.meta.window)}</span></div>
      <div class="kpi"><b class="num">${pct(sec.share)}</b><span>${allv ? "of all Defense contract spend" : "of national sector spend"}</span></div>
      <div class="kpi"><b class="num">${tot.toFixed(0)}</b><span>risk index</span></div></div></section>
    <section><div class="sechead"><h2>How the index is built</h2></div><div class="subs">${subs.map(([k, v, txt]) => `<div class="sub"><div class="row"><span>${LABEL[k]}</span>
      <div class="track"><div class="fill" style="width:${v ?? 0}%"></div></div><span class="num">${v == null ? "n/a" : v.toFixed(0)}</span></div><p>${esc(txt)}</p></div>`).join("")}</div></section>` : `<div class="empty">No Defense contract spending on record for this county.</div>`}
    ${d.suppliers.length ? `<section><div class="sechead"><h2>${allv ? "Largest Defense contractors in this county" : "Suppliers in this county and sector"}</h2></div><table><tr><th>Recipient</th><th class="r">Obligated</th><th class="r">Of county</th></tr>
      ${d.suppliers.slice(0, 8).map((s) => `<tr><td>${esc(s.recipient)}</td><td class="r num">${money(s.amount)}</td><td class="r num">${s.share_of_county != null && s.share_of_county < 0.005 ? "&lt;1%" : pct(s.share_of_county, 0)}</td></tr>`).join("")}</table>
      <p class="fine">Source: USAspending.gov, prime contracts ${allv ? "of every industry " : ""}by place of performance.${d.second_tier ? " The second tier is listed below, from subaward reports." : " Lower-tier suppliers are not shown."}</p></section>` : ""}
    ${secondTier(d.second_tier)}
    ${d.awards.length ? `<section><div class="sechead"><h2>Largest contracts active in the window</h2></div><table><tr><th>Award</th><th class="r">Lifetime value</th></tr>
      ${d.awards.map((a) => `<tr><td>${a.internal_id ? `<a href="https://www.usaspending.gov/award/${encodeURIComponent(a.internal_id)}" target="_blank" rel="noopener">${esc(a.award_id)}</a>` : esc(a.award_id)} ${esc(a.recipient)}<small>${esc((a.description || "").slice(0, 110))} · ends ${esc(a.end_date || "n/a")}</small></td><td class="r num">${money(a.amount)}</td></tr>`).join("")}</table></section>` : ""}
    <section><div class="sechead"><h2>Workforce context from Data Commons</h2></div><div class="sparks">
      <div class="spark"><span>Unemployment rate</span><br><b class="num">${st.UnemploymentRate_Person ? st.UnemploymentRate_Person.value.toFixed(1) + "%" : "n/a"}</b>${un ? spark(un.points) : ""}${srcLink(st.UnemploymentRate_Person, st.UnemploymentRate_Person?.date)}</div>
      <div class="spark"><span>Labor force</span><br><b class="num">${st.Count_Person_InLaborForce ? Math.round(st.Count_Person_InLaborForce.value).toLocaleString() : "n/a"}</b>${lf ? spark(lf.points) : ""}${srcLink(st.Count_Person_InLaborForce, st.Count_Person_InLaborForce?.date)}</div>
      <div class="spark"><span>Manufacturing workers</span><br><b class="num">${st.Count_Worker_NAICSManufacturing ? Math.round(st.Count_Worker_NAICSManufacturing.value).toLocaleString() : "n/a"}</b><br>${srcLink(st.Count_Worker_NAICSManufacturing, st.Count_Worker_NAICSManufacturing?.date)}</div>
      <div class="spark"><span>Median household income</span><br><b class="num">${st.Median_Income_Household ? "$" + Math.round(st.Median_Income_Household.value).toLocaleString() : "n/a"}</b><br>${srcLink(st.Median_Income_Household, st.Median_Income_Household?.date)}</div></div>
      ${un ? `<p class="fine">Trend lines run from ${esc(un.points[0][0])} to ${esc(un.points[un.points.length - 1][0])}.</p>` : ""}</section>
    ${d.spend.length > 1 ? `<section><div class="sechead"><h2>Defense spend in this county</h2></div><table><tr><th>View</th><th class="r">Obligated</th><th class="r">Share</th><th class="r">Rank</th></tr>
      ${d.spend.map((s) => `<tr><td><a data-v="${s.sector}" tabindex="0">${esc(lab(s.sector))}</a></td><td class="r num">${money(s.amount)}</td><td class="r num">${pct(s.share)}</td><td class="r num">${s.rank}</td></tr>`).join("")}</table>
      <p class="fine">Share and rank are within each view.${d.spend.some((s) => s.sector === "all") ? " The all-contracts row already contains the sector rows." : ""}</p></section>` : ""}
    <section><div class="sechead"><h2>Federal disaster declarations since FY2016</h2></div>${d.hazards.length ? `<table><tr><th>Declared</th><th>Type</th><th>Title</th></tr>
      ${d.hazards.slice(0, 8).map((h) => `<tr><td class="num">${esc(h.declared)}</td><td>${esc(h.incident_type)}</td><td>${esc(h.title)}</td></tr>`).join("")}</table>
      ${d.hazards.length > 8 ? `<p class="fine">${d.hazards.length - 8} earlier declarations not shown.</p>` : ""}` : `<div class="empty">None on record.</div>`}
      <p class="fine">Source: FEMA, OpenFEMA Disaster Declarations Summaries. This product uses the FEMA OpenFEMA API, but is not endorsed by FEMA.</p></section>`;
  dr.querySelector(".close").onclick = closeDrawer;
  dr.querySelectorAll("a[data-v]").forEach((a) => { a.onclick = () => { if (a.dataset.v !== S.sector) setSector(a.dataset.v); }; });
  dr.querySelectorAll("a[data-brief]").forEach((a) => { a.onclick = (e) => { e.preventDefault(); openBrief(a.dataset.brief); }; });
}
function secondTier(t) {   // the county's second tier: what prime contractors report paying to subcontractors
  if (!t) return "";   // the subawards feed is not loaded on this server
  const sec = t.view !== "all", head = `Second tier${sec ? `, under ${esc(view(t.view)?.short || t.view)} prime awards` : ""}`;
  if (!t.held || !t.total) return `<section><div class="sechead"><h2>${head}</h2></div><div class="empty">No subaward of $1M or more names this county${sec ? " in this sector" : ""}.</div></section>`;
  return `<section><div class="sechead"><h2>${head}</h2></div>
    <div class="big"><div class="kpi"><b class="num">${money(t.total)}</b><span>in subawards, net${t.period ? `, ${esc(t.period)}` : ""}</span></div>
      <div class="kpi"><b class="num">${(t.subrecipients ?? 0).toLocaleString()}</b><span>second-tier suppliers</span></div>
      <div class="kpi"><b class="num">${t.towns_total ?? (t.towns || []).length}</b><span>towns named</span></div></div>
    <p class="fine"><b>Part of prime obligations, never added to them.</b> ${esc(t.caveat || "")}</p>
    ${(t.top || []).length ? `<table><tr><th>Second-tier supplier</th><th class="r">Subawards</th></tr>${t.top.map((x) => `<tr><td>${esc(x.recipient)}<small>${x.primes ? `under ${esc(x.primes)}` : ""}${x.towns?.length ? ` · ${esc(x.towns.join(", "))}` : ""}</small></td><td class="r num">${money(x.amount)}</td></tr>`).join("")}</table>` : ""}
    ${(t.towns || []).length ? `<p class="fine">Towns: ${t.towns.slice(0, 8).map((x) => `${esc(x.name)} ${money(x.amount)}${x.confidence === "county" ? " (not placed on the map)" : ""}`).join(" · ")}${t.towns_total > 8 ? ` · and ${t.towns_total - 8} more` : ""}.</p>` : ""}
    <p class="fine">${esc(t.note || "")} Source: USAspending.gov subaward reports.</p></section>`;
}
function closeDrawer() {
  S.selected = null; S.panel = null; if (S.mapReady) MapView.setSelected(null); $("#drawer").hidden = true; renderRank();
}

/* ---------- search ---------- */
function initSearch() {
  const inp = $("#search"), box = $("#results"); let timer;
  inp.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(run, 180); });
  inp.addEventListener("keydown", (e) => { if (e.key === "Escape") { box.hidden = true; inp.blur(); } });
  document.addEventListener("click", (e) => { if (!e.target.closest(".search")) box.hidden = true; });
  async function run() {
    const term = inp.value.trim();
    if (term.length < 2) { box.hidden = true; return; }
    const d = await api(`/api/search?q=${encodeURIComponent(term)}&view=${S.sector}`);
    const part = (title, rows, fn) => rows.length ? `<h3>${title}</h3>` + rows.map(fn).join("") : "";
    box.innerHTML = part("Counties", d.counties, (r) => `<button data-f="${r.fips}" data-s="${r.sector}">${esc(r.name)}, ${r.state}<small>${money(r.total)} ${isAll() ? "of Defense contracts" : "monitored"}</small></button>`)
      + part("Suppliers", d.suppliers, (r) => `<button data-f="${r.fips}" data-s="${r.sector}">${esc(r.recipient)}<small>${esc(r.name)}, ${r.state} · ${money(r.amount)}</small></button>`)
      + part("Contracts", d.awards, (r) => `<button data-f="${r.fips}" data-s="${r.sector}">${esc(r.award_id)} · ${esc(r.recipient)}<small>${esc((r.description || "").slice(0, 80))} · ${esc(r.name)}, ${r.state}</small></button>`)
      || `<h3>No matches</h3>`;
    box.hidden = false;
  }
  box.addEventListener("click", async (e) => {
    const b = e.target.closest("button"); if (!b) return;
    box.hidden = true;
    if (b.dataset.s && b.dataset.s !== S.sector) await setSector(b.dataset.s);
    openCounty(b.dataset.f, true);
  });
}

/* ---------- question bar ---------- */
const HINTS = ["Which shipbuilding counties are under a weather warning right now?",
  "Where does Huntington Ingalls do its work, and is any of it under a warning?",
  "Which munitions county is the biggest single point of failure, and who is the supplier?",
  "Compare unemployment and household income in York County PA and Macomb County MI",
  "Are there any news signals about suppliers right now?",
  "Which counties hold the most Defense contract work of any kind, and is any of it under a weather warning?"];
const LINKS = new Set();   // web addresses that came back from this session's lookups; see md()
function md(src, streaming) {
  if (streaming) src = src.replace(/\[[^\]]*(\]\([^)]*)?$/, "");   // hold back a link that is still arriving
  const inline = (t) => esc(t)
    .replace(/\[([^\]]+)\]\(county:(?:\d{5}\s*(?:→|-&gt;)\s*)?(\d{5})\)/g, '<a class="co" data-f="$2" tabindex="0">$1</a>')   // the model sometimes corrects a code in place: 06111→06073
    .replace(/\[([^\]]+)\]\((https:\/\/[^\s)]+)\)/g, (m, label, url) => LINKS.has(url.replace(/&amp;/g, "&")) ? `<a href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>` : label)   // only addresses a lookup returned become links
    .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>").replace(/`([^`]+)`/g, "$1");
  const out = []; let list = null, table = null;
  const flush = () => {
    if (list) out.push(`<${list.tag}>${list.items.map((i) => `<li>${i}</li>`).join("")}</${list.tag}>`);
    if (table) out.push(`<table>${table.map((cells, i) => `<tr>${cells.map((c) => i ? `<td class="${/^[\s$\d.,%+\-]+[BMK]?$/.test(c) ? "r num" : ""}">${inline(c)}</td>` : `<th>${inline(c)}</th>`).join("")}</tr>`).join("")}</table>`);
    list = table = null;
  };
  for (const raw of src.split("\n")) {
    const line = raw.trim(); let m;
    if (!line) { flush(); continue; }
    if (line.startsWith("|")) {
      if (list) flush();
      const cells = line.replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      if (!cells.every((c) => /^:?-{2,}:?$/.test(c))) (table = table || []).push(cells);
    } else if ((m = line.match(/^([-*•]|\d+[.)])\s+(.*)$/))) {
      const tag = /^\d/.test(m[1]) ? "ol" : "ul";
      if (table || (list && list.tag !== tag)) flush();
      (list = list || { tag, items: [] }).items.push(inline(m[2]));
    } else { flush(); out.push(`<p>${(m = line.match(/^#+\s+(.*)$/)) ? `<b>${inline(m[1])}</b>` : inline(line)}</p>`); }
  }
  flush(); return out.join("");
}
function initAsk() {
  const form = $("#askForm"), inp = $("#askInput"), btn = $("#askBtn"), hints = $("#askHints"), panel = $("#askPanel"), log = $("#askLog");
  const history = []; let busy = false;
  hints.innerHTML = `<small>Try one of these</small>` + HINTS.map((h) => `<button type="button">${esc(h)}</button>`).join("");
  api("/api/ask/status").then((st) => {
    $("#askModel").textContent = `Answered by ${st.model}, using this dashboard's data and Data Commons.`;
    if (!st.ok) { inp.disabled = btn.disabled = true; inp.placeholder = `Question bar offline: the model is not reachable`; inp.title = st.detail || ""; }
  }).catch(() => {});
  inp.addEventListener("focus", () => { if (log.children.length) panel.hidden = false; else if (!inp.value) hints.hidden = false; });
  $("#askHide").onclick = () => { panel.hidden = true; };
  inp.addEventListener("input", () => { hints.hidden = !!inp.value || log.children.length > 0; });
  inp.addEventListener("keydown", (e) => { if (e.key === "Escape") { hints.hidden = true; inp.blur(); } });
  document.addEventListener("click", (e) => { if (!e.target.closest("#ask")) hints.hidden = true; });
  hints.addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) { inp.value = b.textContent; hints.hidden = true; run(); } });
  form.addEventListener("submit", (e) => { e.preventDefault(); run(); });
  $("#askClose").onclick = () => { if (busy) return; history.length = 0; log.innerHTML = ""; panel.hidden = true; };
  log.addEventListener("click", (e) => { const a = e.target.closest("a.co"); if (a) openCounty(a.dataset.f, true); });
  log.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.matches("a.co")) e.target.click(); });

  async function run() {
    const question = inp.value.trim();
    if (busy || question.length < 3) return;
    busy = true; btn.disabled = true; btn.textContent = "Working"; hints.hidden = true; panel.hidden = false; inp.value = "";
    const ex = document.createElement("div"); ex.className = "ex";
    ex.innerHTML = `<div class="q">${esc(question)}</div><ol class="steps"></ol><div class="a"><span class="wait">Thinking</span></div><div class="foot"></div>`;
    log.appendChild(ex); panel.scrollTop = panel.scrollHeight;
    const steps = ex.querySelector(".steps"), ans = ex.querySelector(".a"), foot = ex.querySelector(".foot");
    let text = "", failed = null;
    const onEvent = (ev) => {
      if (ev.t === "step") steps.insertAdjacentHTML("beforeend", `<li data-i="${ev.i}">${esc(ev.label)}${ev.sql ? `<details><summary>show query</summary><pre>${esc(ev.sql)}</pre></details>` : ""}</li>`);
      else if (ev.t === "step_done") { (ev.links || []).forEach((u) => LINKS.add(u)); const li = steps.querySelector(`li[data-i="${ev.i}"]`); if (li) { li.className = ev.failed ? "bad" : "ok"; (li.querySelector("details") || li).insertAdjacentHTML(li.querySelector("details") ? "beforebegin" : "beforeend", ` <span class="num">${ev.secs.toFixed(1)} s</span>`); } }
      else if (ev.t === "text") { text += ev.d; ans.innerHTML = md(text, true); }
      else if (ev.t === "reset") { text = ""; ans.innerHTML = `<span class="wait">Reading the results</span>`; }
      else if (ev.t === "error") failed = ev.msg;
      else if (ev.t === "done") {
        ans.innerHTML = md(text) || `<p class="err">The model returned no answer. Try rephrasing the question.</p>`;
        if (ev.ended === "no_text") ans.classList.add("err");   // the server's plain statement that the model gave no text, with the lookups listed: shown as it is, marked as not an answer
        foot.textContent = `${Number(ev.secs || 0).toFixed(1)} s · ${ev.steps} lookup${ev.steps === 1 ? "" : "s"}` + (ev.ended === "second_try" ? " · answered on a second try" : ev.ended === "no_text" ? " · no answer from the model" : "")
          + ((ev.sources || []).length ? ` · Sources: ${ev.sources.map((s) => s.split(" | ")[0]).join(", ")}` : "");
        if (text && ev.ended !== "no_text") { history.push({ q: question, a: text }); while (history.length > 3) history.shift(); }   // a statement of no answer is not carried into the next question
      }
      panel.scrollTop = panel.scrollHeight;
    };
    try {
      const r = await send("/api/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question, history }) });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `request failed (${r.status})`);
      const reader = r.body.getReader(), dec = new TextDecoder(); let buf = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let nl; while ((nl = buf.indexOf("\n")) >= 0) { const line = buf.slice(0, nl); buf = buf.slice(nl + 1); if (line.trim()) onEvent(JSON.parse(line)); }
      }
    } catch (e) { failed = `The question could not be answered: ${e.message}`; }
    if (failed) ans.innerHTML = `<p class="err">${esc(failed)}</p>`;
    else if (!foot.textContent) ans.innerHTML = (md(text) || "") + `<p class="err">The answer stopped early.</p>`;
    busy = false; btn.disabled = false; btn.textContent = "Ask"; panel.scrollTop = panel.scrollHeight;
  }
}

init().catch((e) => { document.body.insertAdjacentHTML("beforeend", `<div class="toast" style="position:fixed;left:16px;bottom:16px">Dashboard failed to start: ${esc(e.message)}</div>`); });
