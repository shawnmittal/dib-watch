/* DIB-Watch prototype dashboard. Plain JavaScript, no build step. */
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const money = (v) => v == null ? "n/a" : Math.abs(v) >= 1e12 ? `$${(v / 1e12).toFixed(2)}T` : Math.abs(v) >= 1e9 ? `$${(v / 1e9).toFixed(v >= 1e10 ? 1 : 2)}B` : Math.abs(v) >= 1e6 ? `$${(v / 1e6).toFixed(0)}M` : Math.abs(v) >= 1e3 ? `$${Math.round(v / 1e3)}K` : `$${Math.round(v)}`;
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

const S = { me: null, meta: null, sector: null, rows: [], byFips: new Map(), weights: {}, alerts: [], alertFips: new Set(), newsFips: new Set(), news: null, selected: null, rankBy: "score", mapReady: false, scored: new Set() };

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
  renderWeights(); initSearch(); initAsk();
  initMap().catch((e) => { $("#mapwrap").insertAdjacentHTML("beforeend", `<div class="empty" style="margin:24px;position:relative">Map failed to load: ${esc(e.message)}</div>`); });
  const link = new URLSearchParams(location.hash.slice(1));   // deep link: #sector=ships&county=28059
  const has = (id) => S.meta.sectors.some((s) => s.id === id);
  await setSector(has(link.get("sector")) ? link.get("sector") : has(S.me.prefs.sector) ? S.me.prefs.sector : S.meta.sectors[0].id, false);
  await loadAlerts();
  if (/^\d{5}$/.test(link.get("county") || "")) openCounty(link.get("county"), true);
  const es = new EventSource("/api/stream");
  es.onmessage = (e) => { const m = JSON.parse(e.data); if (m.replay) showReplay(m.replay); loadAlerts(m.new || [], true); };   // a replay started by anyone shows for everyone
  es.onerror = () => { api("/api/me", QUIET).catch(() => {}); };   // the server ends the stream when the session does; this sends the browser to sign in
}

/* ---------- map ---------- */
async function initMap() {
  $("#legend").innerHTML = `<div>Risk index</div><div class="ramp"></div><div class="ends"><span>0</span><span>50</span><span>100</span></div>
    <div class="key"><span class="ring"></span>ring size: spend in this view</div><div class="key"><span class="al"></span>active weather warning</div><div class="key"><span class="nw"></span>news signal, unverified</div>`;
  await MapView.init($("#map"), {
    hover(p, x, y) {
      const tip = $("#tip"); if (!p) { tip.hidden = true; return; }
      const r = S.byFips.get(p.fips), al = (S.alertFips.has(p.fips) ? `<br><span style="color:#ff8a84">Active weather warning</span>` : "") + (S.newsFips.has(p.fips) ? `<br><span style="color:#c9b1ff">News signal, unverified</span>` : "");
      tip.innerHTML = `<b>${esc(p.name)}, ${p.state}</b>` + (r ? `${money(r.amount)} · ${pct(r.share)} of ${isAll() ? "all Defense contracts" : "sector"}<br>Risk index ${total(r).toFixed(0)}` : isAll() ? "No Defense contracts on record" : "No spend in this sector") + al;
      const w = $("#mapwrap").clientWidth; tip.style.left = Math.min(x + 14, w - 250) + "px"; tip.style.top = y + 14 + "px"; tip.hidden = false;
    },
    click(p) { openCounty(p.fips); },
  });
  S.mapReady = true; paintMap(); paintAlerts();
}
function paintMap() {
  if (!S.mapReady) return;
  const max = S.rows.length ? S.rows[0].amount : 1;
  MapView.setData(new Map(S.rows.map((r) => [r.fips, total(r)])),
    S.rows.slice(0, 40).filter((r) => r.lon != null).map((r) => ({ lon: r.lon, lat: r.lat, state: r.state, r: 3 + 25 * Math.sqrt(r.amount / max) })));
}
function paintAlerts() {
  const fips = (kind) => new Set(S.alerts.filter((a) => a.status === "OPEN" && a.kind === kind).flatMap((a) => a.counties.map((c) => c.fips)));
  S.alertFips = fips("weather"); S.newsFips = fips("news");
  if (S.mapReady) MapView.setAlerts(S.alertFips, S.newsFips);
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
  const open = S.alerts.filter((a) => a.status === "OPEN" && a.kind === "weather"), nw = S.alerts.filter((a) => a.status === "OPEN" && a.kind === "news").length;
  const atRisk = new Map(); open.forEach((a) => a.counties.forEach((c) => atRisk.set(c.fips, c.total)));
  const sum = [...atRisk.values()].reduce((a, b) => a + (b || 0), 0);
  $("#kpis").innerHTML = `
    ${isAll() ? `<div class="kpi"><b class="num">${money(s.total)}</b><span>all DoD prime contract obligations, ${esc(m.window)}</span></div>
    <div class="kpi"><b class="num">${s.tracked.toLocaleString()}</b><span>counties hold ${money(m.spend_floor)} or more, of ${s.counties.toLocaleString()} with Defense work</span></div>`
    : `<div class="kpi"><b class="num">${money(m.monitored_total)}</b><span>monitored DoD obligations, ${esc(m.window)}</span></div>
    <div class="kpi"><b class="num">${money(s.total)}</b><span>in this sector, ${s.counties} counties</span></div>`}
    <div class="kpi"><b class="num">${high}</b><span>counties at risk index 70 or more</span></div>
    <div class="kpi ${open.length ? "hot" : ""}"><b class="num">${open.length ? money(sum) : "none"}</b><span>${open.length ? `under ${open.length} active weather warning${open.length > 1 ? "s" : ""}` : "active weather warnings"}</span></div>
    ${nw ? `<div class="kpi nw wide"><b class="num">${nw}</b><span>open news signal${nw > 1 ? "s" : ""}, unverified</span></div>` : ""}`;
}
function renderRank() {
  $("#byScore").classList.toggle("on", S.rankBy === "score"); $("#byShare").classList.toggle("on", S.rankBy === "share");
  const rows = [...S.rows].sort((a, b) => S.rankBy === "score" ? total(b) - total(a) : b.share - a.share).slice(0, 14);
  $("#rankTitle").textContent = S.rankBy === "score" ? "Highest risk index" : isAll() ? "Largest share of all Defense contracts" : "Largest share of sector";
  $("#rank").innerHTML = rows.map((r, i) => `<li tabindex="0" data-f="${r.fips}" class="${r.fips === S.selected ? "sel" : ""}"><span class="n num">${i + 1}</span>
    <span class="nm">${esc(r.name)}, ${r.state}${S.alertFips.has(r.fips) ? "<i title='Active weather warning'>!</i>" : ""}${S.newsFips.has(r.fips) ? "<i class='nw' title='News signal, unverified'>N</i>" : ""}</span><span class="sh num">${pct(r.share)}</span><span class="sc num">${total(r).toFixed(0)}</span></li>`).join("");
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

/* ---------- alerts ---------- */
const QUIET = { headers: { "X-Background": "1" } };   // a fetch the page makes by itself: it must not count as the person being active
async function loadAlerts(fresh = [], quiet = false) {
  const asked = scope(), d = await api(`/api/alerts?scope=${asked}`, quiet ? QUIET : undefined);
  if (asked !== scope()) return;   // the view changed while this was loading; the newer request will paint
  S.alerts = d.alerts.sort((a, b) => (b.is_replay - a.is_replay) || (b.dollars_at_risk - a.dollars_at_risk)); S.meta.poll = d.poll; S.news = d.news;
  const live = $("#live"), p = d.poll;
  live.className = "live " + (p.error ? "err" : p.last ? "ok" : "");
  live.querySelector("span").textContent = p.error ? `Weather feed error: ${p.error.slice(0, 60)}` : p.last ? `Live · polled ${p.last.slice(11)} · ${p.warnings} county warnings nationwide` : "waiting for first poll";
  const replaying = S.alerts.some((a) => a.is_replay);
  $("#replayClear").hidden = !replaying;
  if (!replaying) $("#replayBar").hidden = true;
  paintAlerts(); renderAlerts(); renderKpis(); renderRank();
  const all = fresh.map((id) => S.alerts.find((x) => x.alert_id === id)).filter(Boolean), got = all.filter((a) => a.kind === "weather");
  all.filter((a) => a.kind === "news").forEach(toast);
  if (got.length > 2) {
    const fips = new Map(); got.forEach((a) => a.counties.forEach((c) => fips.set(c.fips, c.total || 0)));
    toast({ is_replay: got[0].is_replay, event: `${got.length} new warnings`, dollars_at_risk: [...fips.values()].reduce((x, y) => x + y, 0), county_count: fips.size });
  } else got.forEach(toast);
  if (all.length && all[0].is_replay && S.mapReady) MapView.fitTo([...new Set(all.flatMap((a) => a.counties.map((c) => c.fips)))]);
}
const link = (url, text) => /^https?:\/\//i.test(url || "") ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${text}</a>` : text;
const utc = (t) => { const d = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(t || "") ? t : (t || "") + "Z"); return isNaN(d) ? esc((t || "").slice(0, 16).replace("T", " ")) : d.toISOString().slice(0, 16).replace("T", " ") + " UTC"; };   // weather times arrive in local time with an offset
const ackPart = (a) => a.status === "OPEN" ? (can("analyst") ? `<button data-ack="${esc(a.alert_id)}">Acknowledge</button>` : "")
  : `<span class="cos">Acknowledged${a.acked_by ? ` by ${esc(a.acked_by)}` : ""}${a.acked_at ? ` · ${utc(a.acked_at)}` : ""}</span>`;
function newsWhy(a) {
  const n = a.news;
  if (n.basis === "county") return `${n.n_titles} incident headlines were located in this county within ${n.hours} hours; the usual number is ${Math.round(n.usual)}. Dollars are the county's ${isAll() ? "Defense contract spend of every kind" : "monitored spend"}.`;
  return a.counties.length ? `The headline names a tracked supplier. Dollars are ${esc(n.supplier)}'s own obligations in the counties shown.`
    : `The headline names a tracked supplier but no tracked site. ${esc(n.supplier)} has work in ${n.sites} ${n.sites > 1 ? "counties" : "county"} (${money(n.sites_total)}).`;
}
function newsCard(a) {
  const n = a.news, arts = n.articles || [], more = arts.slice(1);
  return `<div class="alert news ${a.is_replay ? "is-replay" : ""} ${a.status === "ACK" ? "ack" : ""}">
    <div class="top"><b>${a.is_replay ? '<span class="tag">REPLAY</span>' : ""}<span class="tag nw">NEWS</span>${esc(a.event)}</b><span class="risk num">${a.counties.length ? money(a.dollars_at_risk) : ""}</span></div>
    <div class="hl">${link(arts[0]?.url, esc(arts[0]?.title || a.headline))} <span class="cos">${esc(arts[0]?.source || "")}</span></div>
    ${more.length ? `<details><summary>${more.length} more headline${more.length > 1 ? "s" : ""}</summary>${more.map((x) => `<div class="hl sm">${link(x.url, esc(x.title))} <span class="cos">${esc(x.source)}</span></div>`).join("")}</details>` : ""}
    ${a.counties.length ? `<div class="cos">${a.counties.slice(0, 4).map((c) => `<a data-f="${c.fips}">${esc(c.name)}, ${c.state}</a> ${money(c.total)}`).join(" · ")}${a.counties.length > 4 ? ` · and ${a.counties.length - 4} more` : ""}</div>` : ""}
    <div class="cos">${n.n_articles} article${n.n_articles > 1 ? "s" : ""}, ${n.n_titles} distinct headline${n.n_titles > 1 ? "s" : ""} · first ${utc(n.first)} · ${a.is_replay ? `last ${utc(n.last)}` : `clears ${utc(a.expires)}`}</div>
    <div class="cos why">Not verified. ${newsWhy(a)}</div>
    <div class="act">${ackPart(a)}
      <a href="/api/brief/${encodeURIComponent(a.alert_id)}?scope=${scope()}" target="_blank" rel="noopener">Brief</a></div></div>`;
}
function renderAlerts() {
  const wx = S.alerts.filter((a) => a.kind === "weather"), nw = S.alerts.filter((a) => a.kind === "news"), nd = S.news || {};
  const open = wx.filter((a) => a.status === "OPEN").length;
  $("#wxTitle").textContent = isAll() ? "Weather warnings over counties with Defense work" : "Weather warnings over monitored counties";
  $("#alertSummary").textContent = `Counted only where a county holds ${money(S.meta.spend_floor)} or more of ${isAll() ? "Defense contracts of any kind" : "monitored spend"}. ${open} open, ${wx.length - open} acknowledged.`;
  $("#alerts").innerHTML = wx.length ? wx.map((a) => `<div class="alert ${a.is_replay ? "is-replay" : ""} ${a.status === "ACK" ? "ack" : ""}">
      <div class="top"><b>${a.is_replay ? '<span class="tag">REPLAY</span>' : '<span class="tag live">LIVE</span>'}${esc(a.event)}</b><span class="risk num">${money(a.dollars_at_risk)}</span></div>
      <div class="cos">${a.counties.slice(0, 4).map((c) => `<a data-f="${c.fips}">${esc(c.name)}, ${c.state}</a> ${money(c.total)}`).join(" · ")}${a.counties.length > 4 ? ` · and ${a.counties.length - 4} more` : ""}</div>
      <div class="cos">${a.county_count} ${isAll() ? "" : "monitored "}${a.county_count > 1 ? "counties" : "county"}${isAll() && !a.supplier_count ? "" : ` · ${a.supplier_count} known suppliers`} · until ${utc(a.expires)}</div>
      <div class="act">${ackPart(a)}
        <a href="/api/brief/${encodeURIComponent(a.alert_id)}?scope=${scope()}" target="_blank" rel="noopener">Brief</a></div></div>`).join("")
    : `<div class="empty">No active warnings over ${isAll() ? "counties with Defense work" : "monitored counties"}.${can("analyst") ? " Use <b>Replay real event</b> to run a past storm through the same pipeline." : ""}</div>`;
  const feed = nd.error ? esc(nd.error) : nd.behind ? `Catching up: ${nd.behind} files still to read.`
    : nd.last ? `Read to ${nd.last.slice(11)} · ${nd.read_24h.toLocaleString()} articles in the last 24 hours${nd.waiting ? ` · ${nd.waiting} headlines waiting for the model` : ""}.` : "Waiting for the first file.";
  $("#newsSummary").innerHTML = `Headlines that name a tracked supplier, or pile up in one monitored county, sorted by a language model.${isAll() ? " News watches the suppliers and counties of the five sectors only." : ""} ${feed}
    News data: <a href="https://www.gdeltproject.org/" target="_blank" rel="noopener noreferrer">the GDELT Project</a>.`;
  $("#news").innerHTML = nw.length ? nw.map(newsCard).join("")
    : `<div class="empty">No open news signals. A signal clears ${nd.ttl_hours || 36} hours after its last article.${can("analyst") ? " To see one, pick the replay marked news." : ""}</div>`;
  $("#right").onclick = (e) => {
    const f = e.target.closest("a[data-f]"); if (f) return openCounty(f.dataset.f, true);
    const b = e.target.closest("button[data-ack]"); if (b) api(`/api/alerts/${encodeURIComponent(b.dataset.ack)}/ack`, { method: "POST" }).catch((err) => toast({ event: "Could not acknowledge", note: err.message }));
  };
}
function showReplay(r) {
  const bar = $("#replayBar");
  if (!r) { bar.hidden = true; return; }
  bar.hidden = false; const at = r.valid.slice(0, 16).replace("T", " ");
  bar.textContent = (r.by ? `Started by ${r.by}. ` : "") + (r.kind === "news" ? `REPLAY: real headlines published up to ${at} UTC, ${r.label}, sorted and matched the same way as live news, against today's spending. Source: ${r.source}.`
    : `REPLAY: real warnings in effect on ${at} UTC during ${r.label}, applied to today's spending. Source: ${r.source}.`);
}
function toast(a) {
  const t = document.createElement("div"); t.className = "toast" + (a.kind === "news" ? " nw" : "");
  t.innerHTML = a.note ? `<b>${esc(a.event)}</b><br>${esc(a.note)}`
    : a.kind === "news" ? `<b>${a.is_replay ? "REPLAY · " : ""}NEWS, not verified · ${esc(a.event)}</b><br>${esc(a.headline || "")}`
    : `<b>${a.is_replay ? "REPLAY · " : ""}${esc(a.event)}</b><br>${money(a.dollars_at_risk)} of monitored spend in ${a.county_count} ${a.county_count > 1 ? "counties" : "county"}`;
  $("#toasts").appendChild(t); setTimeout(() => t.remove(), 9000);
  while ($("#toasts").children.length > 4) $("#toasts").firstChild.remove();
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
  S.selected = fips;
  if (S.mapReady) MapView.setSelected(fips);
  const dr = $("#drawer"); dr.hidden = false;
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
    ${d.alerts.map((a) => a.kind === "news"
      ? `<div class="alert news"><div class="top"><b>${a.is_replay ? '<span class="tag">REPLAY</span>' : ""}<span class="tag nw">NEWS</span>${esc(a.event)}</b></div><div class="hl">${link(a.news.articles[0]?.url, esc(a.headline || ""))}</div><div class="cos why">Not verified. ${newsWhy(a)}</div></div>`
      : `<div class="alert ${a.is_replay ? "is-replay" : ""}"><div class="top"><b>${a.is_replay ? '<span class="tag">REPLAY</span>' : '<span class="tag live">LIVE</span>'}${esc(a.event)}</b></div><div class="cos">${esc(a.headline || "")}</div></div>`).join("")}
    ${d.notes.map((n) => `<div class="empty">${esc(n)}</div>`).join("")}
    ${sec ? `<section><div class="sechead"><h2>${esc(lab(d.sector))}</h2></div>
      <div class="big"><div class="kpi"><b class="num">${money(sec.amount)}</b><span>obligated, ${esc(S.meta.window)}</span></div>
      <div class="kpi"><b class="num">${pct(sec.share)}</b><span>${allv ? "of all Defense contract spend" : "of national sector spend"}</span></div>
      <div class="kpi"><b class="num">${tot.toFixed(0)}</b><span>risk index</span></div></div></section>
    <section><div class="sechead"><h2>How the index is built</h2></div><div class="subs">${subs.map(([k, v, txt]) => `<div class="sub"><div class="row"><span>${LABEL[k]}</span>
      <div class="track"><div class="fill" style="width:${v ?? 0}%"></div></div><span class="num">${v == null ? "n/a" : v.toFixed(0)}</span></div><p>${esc(txt)}</p></div>`).join("")}</div></section>` : `<div class="empty">No Defense contract spending on record for this county.</div>`}
    ${d.suppliers.length ? `<section><div class="sechead"><h2>${allv ? "Largest Defense contractors in this county" : "Suppliers in this county and sector"}</h2></div><table><tr><th>Recipient</th><th class="r">Obligated</th><th class="r">Of county</th></tr>
      ${d.suppliers.slice(0, 8).map((s) => `<tr><td>${esc(s.recipient)}</td><td class="r num">${money(s.amount)}</td><td class="r num">${s.share_of_county != null && s.share_of_county < 0.005 ? "&lt;1%" : pct(s.share_of_county, 0)}</td></tr>`).join("")}</table>
      <p class="fine">Source: USAspending.gov, prime contracts ${allv ? "of every industry " : ""}by place of performance. Lower-tier suppliers are not shown.</p></section>` : ""}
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
}
function closeDrawer() {
  S.selected = null; if (S.mapReady) MapView.setSelected(null); $("#drawer").hidden = true; renderRank();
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
        foot.textContent = `${ev.secs.toFixed(1)} s · ${ev.steps} lookup${ev.steps === 1 ? "" : "s"}` + (ev.sources.length ? ` · Sources: ${ev.sources.map((s) => s.split(" | ")[0]).join(", ")}` : "");
        if (text) { history.push({ q: question, a: text }); while (history.length > 3) history.shift(); }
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
