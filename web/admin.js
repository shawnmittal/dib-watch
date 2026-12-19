/* Accounts page, for admins. The API refuses everyone else, so this script only has to draw what it is given. */
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
let me = null, roles = [];
const say = (t) => { $("#msg").textContent = t || ""; $("#msg").hidden = !t; };
async function call(p, method = "GET", body) {
  const r = await fetch(p, { method, headers: { "Content-Type": "application/json", "X-CSRF-Token": me?.csrf || "" }, body: body === undefined ? undefined : JSON.stringify(body) });
  if (r.status === 401) { location.href = "/login"; throw new Error("signed out"); }
  const d = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(d.detail || `Request failed (${r.status}).`);
  return d;
}
function once(d) {   // a one-time password is shown here and nowhere else
  $("#once").hidden = false;
  $("#once").innerHTML = `One-time password for <b>${esc(d.username)}</b>: <code>${esc(d.one_time_password)}</code><br><span class="fine">It is not shown again. It has to be changed at the first sign-in.</span> <button class="link" id="onceHide">hide</button>`;
  $("#onceHide").onclick = () => { $("#once").hidden = true; $("#once").textContent = ""; };
}
async function load() {
  const d = await call("/api/users"); roles = d.roles;
  $("#newRole").innerHTML = roles.map((r) => `<option>${r}</option>`).join("");
  $("#users").innerHTML = `<tr><th>Username</th><th>Name</th><th>Role</th><th>Status</th><th>Last sign-in (UTC)</th><th></th></tr>` + d.users.map((u) => `<tr data-id="${u.id}" data-name="${esc(u.username)}">
    <td>${esc(u.username)}${u.username === me.username ? " <small>(you)</small>" : ""}</td><td>${esc(u.name)}</td>
    <td><select data-act="role" aria-label="Role of ${esc(u.username)}">${roles.map((r) => `<option ${r === u.role ? "selected" : ""}>${r}</option>`).join("")}</select></td>
    <td>${u.disabled ? "disabled" : u.must_change ? "one-time password not yet changed" : "active"}</td><td class="num">${esc(u.last_login || "never")}</td>
    <td class="acts">${u.username === me.username ? `<a href="/login#password">Change password</a>`   // your own account: the server refuses a reset, disable or delete of yourself
      : `<button data-act="reset">Reset password</button><button data-act="${u.disabled ? "enable" : "disable"}">${u.disabled ? "Enable" : "Disable"}</button><button data-act="delete">Delete</button>`}</td></tr>`).join("");
  const a = await call("/api/audit?limit=200");
  $("#audit").innerHTML = `<tr><th>Time (UTC)</th><th>Account</th><th>Action</th><th>Detail</th><th>Address</th></tr>` + a.entries.map((e) =>
    `<tr><td class="num">${esc(e.at)}</td><td>${esc(e.username)}</td><td>${esc(e.action.replace(/_/g, " "))}</td><td>${esc(e.detail)}</td><td class="num">${esc(e.ip)}</td></tr>`).join("");
}
async function act(e) {
  const el = e.target.closest("[data-act]"); if (!el || (el.tagName === "SELECT" && e.type !== "change") || (el.tagName === "BUTTON" && e.type !== "click")) return;
  const tr = el.closest("tr"), id = tr.dataset.id, name = tr.dataset.name, what = el.dataset.act; say("");
  try {
    if (what === "role") await call(`/api/users/${id}`, "PATCH", { role: el.value });
    else if (what === "disable" || what === "enable") await call(`/api/users/${id}`, "PATCH", { disabled: what === "disable" });
    else if (what === "reset") { if (confirm(`Give ${name} a new one-time password? They are signed out everywhere.`)) once(await call(`/api/users/${id}/reset`, "POST")); }
    else if (what === "delete") { if (confirm(`Delete the account ${name}? Disabling keeps it for the record; deleting does not.`)) await call(`/api/users/${id}`, "DELETE"); }
  } catch (err) { say(err.message); }
  load().catch((err) => say(err.message));
}
$("#users").addEventListener("click", act); $("#users").addEventListener("change", act);
$("#reload").onclick = () => load().catch((err) => say(err.message));
$("#add").addEventListener("submit", async (e) => {
  e.preventDefault(); say("");
  try { once(await call("/api/users", "POST", { username: $("#newUser").value, name: $("#newName").value, role: $("#newRole").value })); e.target.reset(); await load(); }
  catch (err) { say(err.message); }
});
(async () => {
  const r = await fetch("/api/me");
  if (!r.ok) { location.href = "/login"; return; }
  me = await r.json();
  if (me.must_change) { location.href = "/login"; return; }
  if (me.role !== "admin") { location.href = "/"; return; }
  $("#who").textContent = `${me.name || me.username} · admin`;
  load().catch((err) => say(err.message));
})();
