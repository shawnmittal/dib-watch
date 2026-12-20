/* The feed page: every data feed, how it runs, its recent runs and how fresh its data is; a feed opens on its run
   history. An admin also gets "Run now" and "Pause" or "Resume" for each feed. The server checks the role and the
   feed's least gap between two requests, so this script only decides what to draw. */
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const F = { me: null, d: null, open: null, runs: {}, more: {}, filter: "all", skew: 0, busy: false, msg: null };
const say = (t) => { $("#msg").textContent = t || ""; $("#msg").hidden = !t; };

async function call(path, method = "GET", background = false) {
  const h = { "X-CSRF-Token": F.me?.csrf || "" };
  if (background) h["X-Background"] = "1";   // a refresh the page makes by itself does not keep the session alive
  const r = await fetch(path, { method, headers: h });
  if (r.status === 401) { location.href = "/login"; throw new Error("signed out"); }
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(d.detail || `Request failed (${r.status}).`), { status: r.status });
  return d;
}

const MODE = { poll: "Polled", scheduled: "Scheduled", derived: "Derived" };
const STATE = { ok: "ok", failing: "failing", stale: "no recent run", paused: "paused", off: "not run here", never: "never run" };
const OUT = { ok: "ok", unchanged: "no change", skipped: "skipped", failed: "failed", interrupted: "cut short", running: "running" };
const KIND = { poll: "poll", scheduled: "scheduled", manual: "run now", seed: "seed command" };
const TIES = { counties: "counties", sites: "second-tier sites", suppliers: "suppliers" };

/* ---------- times: the server's clock, shown as how long ago or how soon ---------- */
const parseT = (t) => !t ? null : /^\d{4}-\d{2}-\d{2}$/.test(t) ? new Date(t + "T00:00:00Z") : new Date(String(t).replace(" UTC", "Z").replace(" ", "T"));
const nowMs = () => Date.now() + F.skew;
function span(s) {
  s = Math.abs(s);
  if (s < 90) return `${Math.round(s)} s`;
  if (s < 5400) return `${Math.round(s / 60)} min`;
  if (s < 172800) return `${Math.round(s / 3600)} h`;
  return `${Math.round(s / 86400)} days`;
}
const ago = (t) => { const d = parseT(t); if (!d) return "never"; const s = (nowMs() - d) / 1000; return s < 30 ? "just now" : `${span(s)} ago`; };
const until = (t) => { const d = parseT(t); if (!d) return "none"; const s = (d - nowMs()) / 1000; return s < 30 ? "now" : `in ${span(s)}`; };
const short = (t) => t ? esc(String(t).slice(0, 16)) : "";   // "2026-12-20 17:59"
function every(f) {
  if (f.mode === "derived" || (!f.every_seconds && f.after.length)) return `after ${f.after.join(" or ")} changes`;
  const s = f.every_seconds; if (!s) return "when asked";
  const tail = f.after.length ? `, and after ${f.after.join(" or ")} changes` : "";
  if (s % 86400 === 0) { const n = s / 86400; return (n === 1 ? "daily" : n === 7 ? "weekly" : n === 14 ? "every two weeks" : n === 30 ? "monthly" : `every ${n} days`) + tail; }
  if (s % 3600 === 0) return `every ${s / 3600} h` + tail;
  return `every ${Math.round(s / 60)} min` + tail;
}
const num = (n) => n == null ? "" : Number(n).toLocaleString("en-US");
const size = (b) => b == null ? "" : b < 1024 ? `${b} B` : b < 1048576 ? `${(b / 1024).toFixed(0)} KB` : `${(b / 1048576).toFixed(1)} MB`;
function age(n) {
  const r = n.newest_record || {};
  if (r.age_days == null) return { big: r.at ? short(r.at) : "not known", small: esc(r.text || "") };
  const d = r.age_days, big = d < 1 / 24 ? "under an hour old" : d < 2 ? `${Math.round(d * 24)} h old` : `${Math.round(d)} days old`;
  return { big, small: esc(r.text || `newest ${String(r.at).slice(0, 16)}`) };
}

/* ---------- the list ---------- */
const attention = (f) => ["failing", "stale", "paused", "never"].includes(f.state) || (f.last_failure && f.last_failure.current);
function shown() {
  const fs = F.d.feeds;
  return F.filter === "all" ? fs : F.filter === "attention" ? fs.filter(attention) : fs.filter((f) => f.mode === F.filter);
}
function bars(f) {
  const rs = f.recent || [];
  if (!rs.length) return `<span class="none">no runs recorded yet</span>`;
  return rs.map((r) => `<i class="o-${esc(r.outcome)}" title="${short(r.started)} UTC: ${esc(OUT[r.outcome] || r.outcome)}, ${esc(KIND[r.kind] || r.kind)}"></i>`).join("");
}
function row(f) {
  const open = F.open === f.id, last = f.last_run, a = age(f), page = f.pages[0];
  const lf = f.last_failure, why = lf ? (lf.error || "cut short: the server stopped while it ran") : null;
  const err = why ? `<span class="${lf.current ? "now" : "old"}" title="${esc(why)}">${lf.current ? "" : `${ago(lf.at)}: `}${esc(why)}</span>` : `<span class="old">none recorded</span>`;
  return `<div class="frow fs-${esc(f.state)}${open ? " open" : ""}" role="listitem" data-feed="${esc(f.id)}">
    <div class="fmain" tabindex="0" role="button" aria-expanded="${open}" aria-controls="fd-${esc(f.id)}" aria-label="${esc(f.title)}: ${esc(STATE[f.state] || f.state)}. Show its runs.">
      <div class="c feed"><i class="dot"></i><div><b>${esc(f.title)}</b><small>${esc(f.publisher || "")}</small>
        <small class="md"><span class="tag md-${esc(f.mode)}">${MODE[f.mode] || f.mode}</span>${esc(every(f))}${page ? ` · <a href="${esc(page.url)}" target="_blank" rel="noopener noreferrer">source page</a>` : ""}</small></div></div>
      <div class="c state"><span class="lab">State</span><b>${esc(STATE[f.state] || f.state)}</b>${f.running ? `<span class="tag run">running</span>` : f.queued ? `<span class="tag q">waiting</span>` : ""}</div>
      <div class="c last"><span class="lab">Last run</span><b>${last ? ago(last.started) : "none"}</b><small>${last ? `${esc(OUT[last.outcome] || last.outcome)}, ${esc(KIND[last.kind] || last.kind)}` : ""}</small></div>
      <div class="c next"><span class="lab">Next run</span><b>${f.next_run ? until(f.next_run) : f.paused ? "paused" : f.runs_here ? "when due" : "none"}</b><small>${esc(f.next_why || "")}</small></div>
      <div class="c strip"><span class="lab">Recent runs</span><span class="bars">${bars(f)}</span></div>
      <div class="c new num"><span class="lab">New</span><b>${f.new_last_pass == null ? "not counted" : num(f.new_last_pass)}</b><small>${f.new_7d == null ? "" : `${num(f.new_7d)} in 7 days`}</small></div>
      <div class="c held num"><span class="lab">Held</span><b>${f.held ? num(f.held.rows) : "none"}</b><small>${f.held ? esc(f.held.unit) : ""}</small></div>
      <div class="c fresh"><span class="lab">Newest record</span><b>${a.big}</b><small>${a.small}</small></div>
      <div class="c ferr${why ? "" : " none"}"><span class="lab">Last error</span>${err}</div>
    </div>
    ${open ? detail(f) : ""}
  </div>`;
}
const HEAD = `<div class="frow fhdr" aria-hidden="true"><div class="fmain"><div class="c">Feed</div><div class="c">State</div><div class="c">Last run</div><div class="c">Next run</div>
  <div class="c">Recent runs, oldest first</div><div class="c">New: last run</div><div class="c">Rows held</div><div class="c">Source's newest record</div><div class="c">Last error</div></div></div>`;

/* ---------- one feed: what it is, the controls, its runs ---------- */
function detail(f) {
  const admin = F.me.role === "admin", lf = f.last_failure;
  const parts = (f.sources || []).filter((s) => f.sources.length > 1 || s.path || s.warning || s.credit).map((s) => `<li><b>${esc(s.label)}</b>: ${esc(STATE[s.state] || s.state)}, last answered ${short(s.last_success) || "never"}${s.path ? `, by the ${s.path === "api" ? "JSON API" : "daily text files"}${s.as_of ? `, in force as of ${esc(s.as_of)}` : ""}` : ""}${s.warning ? `. In part: ${esc(s.warning)}` : ""}</li>`).join("");
  const how = f.mode === "poll" ? `Polled by the server ${esc(every(f))}.` : f.mode === "derived" ? `Derived here from tables already held; it asks no source and runs ${esc(every(f))}.` : `Refreshed by the server ${esc(every(f))}, one scheduled feed at a time.`;
  const ctl = admin ? `<div class="fctl"><button type="button" class="primary" data-act="run" ${f.paused || f.running || f.queued || !f.runs_here ? "disabled" : ""}>Run now</button>
      <button type="button" data-act="${f.paused ? "resume" : "pause"}">${f.paused ? "Resume" : "Pause"}</button>
      <span class="fine">Run now works at most once ${f.min_gap_seconds <= 60 ? "a minute" : f.min_gap_seconds === 3600 ? "an hour" : `every ${Math.round(f.min_gap_seconds / 60)} minutes`}, so the source is not asked too often. ${f.runs_here ? "" : "Not run on this server. "}Pausing stops the next runs; a run already going finishes. Both go in the audit log.</span></div>`
    : `<p class="fine">An admin can run this feed now or pause it.</p>`;
  return `<div class="fdetail" id="fd-${esc(f.id)}">
    <div class="fabout"><dl>
      <dt>Source</dt><dd>${esc(f.publisher || "")}${f.pages.length ? ". " + f.pages.map((p) => `<a href="${esc(p.url)}" target="_blank" rel="noopener noreferrer">${esc(p.label)}</a>`).join(", ") : ""}</dd>
      <dt>Terms</dt><dd>${f.terms ? esc(f.terms) : "None recorded in docs/feeds.md."}</dd>
      <dt>How it runs</dt><dd>${how}${f.why ? ` ${esc(f.why)}` : ""}</dd>
      <dt>Ties to</dt><dd>${f.ties.map((t) => TIES[t] || t).join(", ") || "nothing directly"}</dd>
      <dt>Alerts</dt><dd>${f.alert_kinds.length ? f.alert_kinds.map(esc).join(", ") : "none: it raises no alert"}</dd>
      <dt>Last good run</dt><dd>${f.last_ok ? `${short(f.last_ok)} UTC (${ago(f.last_ok)})` : "never"}</dd>
      <dt>Last failure</dt><dd>${lf ? `${short(lf.at)} UTC: ${esc(lf.error || "the process stopped while it ran")}${lf.current ? "" : " (it has run well since)"}` : "none recorded"}</dd>
      <dt>Next run</dt><dd>${f.next_run ? `${short(f.next_run)} UTC (${until(f.next_run)}): ${esc(f.next_why)}` : esc(f.next_why || "none")}</dd>
      <dt>Last 7 days</dt><dd>${num(f.runs_7d)} runs, ${num(f.failed_7d)} failed${f.new_7d != null ? `, ${num(f.new_7d)} new items` : ""}${f.bytes_7d ? `, ${size(f.bytes_7d)} fetched` : ""}</dd>
      ${parts ? `<dt>Parts</dt><dd><ul>${parts}</ul></dd>` : ""}
    </dl>${ctl}<p class="fine ctlmsg${F.msg && F.msg.id === f.id && F.msg.bad ? " err" : ""}" role="status">${F.msg && F.msg.id === f.id ? esc(F.msg.text) : ""}</p></div>
    <div class="fruns"><h3>Runs, newest first</h3>${runsTable(f.id)}</div>
  </div>`;
}
function runsTable(id) {
  const rs = F.runs[id];
  if (!rs) return `<p class="fine">Loading the runs.</p>`;
  if (!rs.length) return `<p class="fine">No run of this feed has been recorded on this database yet.</p>`;
  return `<table class="runs"><thead><tr><th>Started (UTC)</th><th>Kind</th><th class="r">Took</th><th>Outcome</th><th class="r w">Read</th><th class="r">New</th><th class="r w">Changed</th><th class="r w">Fetched</th><th class="w">Raw answer kept</th><th>Note or error</th></tr></thead><tbody>`
    + rs.map((r) => `<tr class="o-${esc(r.outcome)}"><td class="num">${short(r.started)}</td><td>${esc(KIND[r.kind] || r.kind)}</td><td class="r num">${r.duration_s == null ? "" : r.duration_s < 60 ? `${r.duration_s.toFixed(1)} s` : span(r.duration_s)}</td>
      <td><i class="ob o-${esc(r.outcome)}"></i>${esc(OUT[r.outcome] || r.outcome)}</td><td class="r num w">${num(r.items_read)}</td><td class="r num">${num(r.items_new)}</td><td class="r num w">${num(r.items_changed)}</td>
      <td class="r num w">${r.requests ? `${size(r.bytes)}<small>${num(r.requests)} req.</small>` : ""}</td><td class="w cap">${esc(r.capture || "")}</td>
      <td class="note">${r.error ? `<span class="err">${esc(r.error)}</span>` : ""}${r.error && r.note ? "<br>" : ""}${esc(r.note || "")}</td></tr>`).join("")
    + `</tbody></table>${F.more[id] ? `<button type="button" class="link" data-older>Older runs</button>` : ""}`;
}

/* ---------- drawing and loading ---------- */
function render() {
  const d = F.d, fs = d.feeds, by = (s) => fs.filter((f) => f.state === s).length;
  const counts = ["ok", "failing", "stale", "never", "paused", "off"].filter(by).map((s) => `${by(s)} ${STATE[s]}`).join(", ");
  const sch = d.schedule, run = fs.filter((f) => f.running).map((f) => f.title);
  $("#feedSummary").innerHTML = `<b>${fs.length} feeds</b>: ${esc(counts)}. ${fs.filter((f) => f.mode === "poll").length} are polled, ${fs.filter((f) => f.mode === "scheduled").length} refreshed on a schedule and ${fs.filter((f) => f.mode === "derived").length} derived from tables already held.`
    + ` ${run.length ? `Running now: ${esc(run.join(", "))}.` : "Nothing is running now."}${sch.queued.length ? ` Waiting: ${esc(sch.queued.join(", "))}.` : ""}${d.offline ? " This server runs offline: it asks no source." : ""}`;
  $("#feedTime").textContent = `as of ${String(d.now).slice(11, 16)} UTC, every 30 s`;
  const list = shown();
  $("#feedList").innerHTML = HEAD + (list.length ? list.map(row).join("") : `<div class="frow none">No feed needs a look.</div>`);
  $("#feedKey").innerHTML = `Recent runs, one mark each: <i class="ob o-ok"></i>ok <i class="ob o-unchanged"></i>no change <i class="ob o-skipped"></i>skipped (too soon to ask) <i class="ob o-failed"></i>failed <i class="ob o-interrupted"></i>cut short by a restart <i class="ob o-running"></i>running.`;
  $("#feedsNote").textContent = `${d.note} The record keeps every run of the last ${d.keep.days} days and, before that, the newest ${d.keep.each} runs of each feed. A feed is "no recent run" when its last good run is older than ${d.stale_after} of its intervals.`;
}
async function load(background = false) {
  try {
    const d = await call("/api/feeds", "GET", background);
    F.skew = parseT(d.now) - Date.now(); F.d = d;
    if (F.open && !d.feeds.some((f) => f.id === F.open)) F.open = null;
    if (F.open) await loadRuns(F.open, background);
    if (!F.busy) render();
    say("");
  } catch (e) { if (!background) say(e.message); }
}
async function loadRuns(id, background = false, older = false) {
  const have = F.runs[id] || [], base = `/api/feeds/${encodeURIComponent(id)}/runs`;
  if (older && have.length) {   // the next 50 before the oldest shown
    const d = await call(`${base}?limit=50&before=${have[have.length - 1].run_id}`, "GET", background);
    F.runs[id] = have.concat(d.runs); F.more[id] = d.more; return;
  }
  const d = await call(`${base}?limit=${Math.min(500, Math.max(50, have.length))}`, "GET", background);   // a refresh keeps as many rows as were shown
  F.runs[id] = d.runs; F.more[id] = d.more;
}
function toggle(id) {
  F.open = F.open === id ? null : id; F.msg = null;
  history.replaceState(null, "", F.open ? `#feed=${encodeURIComponent(F.open)}` : location.pathname);
  render();
  if (F.open) loadRuns(F.open).then(() => { render(); reveal(F.open); }).catch((e) => say(e.message));
}
function reveal(id) {   // an opened feed whose runs run past the bottom of the screen is brought up to the top
  const r = document.querySelector(`.frow[data-feed="${CSS.escape(id)}"]`);
  if (r && (r.getBoundingClientRect().bottom > innerHeight || r.getBoundingClientRect().top < 0)) r.scrollIntoView({ block: "start" });
}
async function act(id, what, el) {
  F.busy = true; el.disabled = true;
  try {
    const d = await call(`/api/feeds/${encodeURIComponent(id)}/${what}`, "POST");
    F.msg = { id, bad: false, text: what === "run" ? (d.mode === "poll" ? "Asked: the poller runs now." : "Asked: it runs next, after any scheduled feed already running.") : what === "pause" ? "Paused." : "Resumed." };
  } catch (e) { F.msg = { id, bad: true, text: e.message }; }
  F.busy = false;
  await load();
  setTimeout(() => load(true), 2500);   // a run asked for shows as running a moment later
}

$("#feedList").addEventListener("click", (e) => {
  if (e.target.closest("a")) return;   // the source's page opens; the row stays as it is
  const b = e.target.closest("button[data-act]"), fr = e.target.closest(".frow[data-feed]");
  if (b && fr) return act(fr.dataset.feed, b.dataset.act, b);
  if (e.target.closest("button[data-older]") && fr) return loadRuns(fr.dataset.feed, false, true).then(render).catch((err) => say(err.message));
  if (e.target.closest(".fmain") && fr) toggle(fr.dataset.feed);
});
$("#feedList").addEventListener("keydown", (e) => {
  const m = e.target.closest(".fmain");
  if (m && e.target === m && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); toggle(m.closest(".frow").dataset.feed); }
});
$("#feedFilter").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-f]"); if (!b) return;
  F.filter = b.dataset.f;
  for (const x of document.querySelectorAll("#feedFilter button")) { x.classList.toggle("on", x === b); x.setAttribute("aria-pressed", x === b); }
  render();
});
(async () => {
  const r = await fetch("/api/me");
  if (!r.ok) { location.href = "/login"; return; }
  F.me = await r.json();
  if (F.me.must_change) { location.href = "/login"; return; }
  $("#who").textContent = `${F.me.name || F.me.username} · ${F.me.role}`;
  $("#adminLink").hidden = F.me.role !== "admin";
  const m = /feed=([\w-]+)/.exec(location.hash); if (m) F.open = m[1];
  await load();
  if (F.open) { render(); reveal(F.open); }
  setInterval(() => { if (!document.hidden) load(true); }, 30000);
  addEventListener("hashchange", () => {   // a link to another feed on this page (#feed=...) opens that feed
    const h = /feed=([\w-]+)/.exec(location.hash);
    if (h && h[1] !== F.open) { F.open = null; toggle(h[1]); }
  });
})();
window.feedsPage = F;   // for the browser check
