/* Sign-in page. Also where a one-time password is replaced, and where a signed-in user changes their own (/login#password). */
const $ = (s) => document.querySelector(s);
let me = null, typed = "";
const say = (t) => { $("#msg").textContent = t || ""; $("#msg").hidden = !t; };
const post = (p, body) => fetch(p, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": me?.csrf || "" }, body: JSON.stringify(body) });
const detail = async (r) => (await r.json().catch(() => ({}))).detail || `Request failed (${r.status}).`;

function showChange(why) {
  $("#signin").hidden = true; $("#change").hidden = false; $("#changeWhy").textContent = why; $("#chUser").value = me.username;
  const known = !!typed;   // straight after signing in, the one-time password is the one just typed
  $("#current").value = typed; $("#current").hidden = $("#currentLabel").hidden = known;
  (known ? $("#new1") : $("#current")).focus();
}

$("#signin").addEventListener("submit", async (e) => {
  e.preventDefault(); say("");
  const r = await post("/api/login", { username: $("#username").value, password: $("#password").value }).catch(() => null);
  if (!r) return say("The server did not answer.");
  if (!r.ok) { $("#password").value = ""; return say(await detail(r)); }
  me = await r.json();
  if (me.must_change) { typed = $("#password").value; showChange("This account has a one-time password. Choose your own to continue."); }
  else location.href = "/";
});

$("#change").addEventListener("submit", async (e) => {
  e.preventDefault(); say("");
  if ($("#new1").value !== $("#new2").value) return say("The two new passwords are not the same.");
  const r = await post("/api/password", { current: $("#current").value, new: $("#new1").value }).catch(() => null);
  if (!r) return say("The server did not answer.");
  if (!r.ok) return say(await detail(r));
  location.href = "/";
});

(async () => {   // already signed in?
  const r = await fetch("/api/me").catch(() => null);
  if (!r || !r.ok) return $("#username").focus();
  me = await r.json();
  if (me.must_change) showChange("This account has a one-time password. Choose your own to continue.");
  else if (location.hash === "#password") showChange(`Signed in as ${me.username}. Your other sessions will be signed out.`);
  else location.href = "/";
})();
