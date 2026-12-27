"use strict";
// Changed from noca-ui by jpliem (https://github.com/jpliem/noca-ui, Apache-2.0). See NOTICE.
const FIELDS = ["model_url", "model_name", "model_label", "reasoning_effort", "default_mode", "rules", "docker_host"], SWITCHES = ["steady", "record"];
let saved = {}, dirty = false;

function say(id, text, bad = false) { $(id).textContent = text; $(id).classList.toggle("bad", bad); }
const origin = url => { try { return new URL(url).origin; } catch { return url; } };

// The same rule as on the server: plain http to another computer shows the key to everyone on the way.
function inClear(url) {
  try { const u = new URL(url), host = u.hostname.replace(/^\[|\]$/g, ""); return u.protocol === "http:" && !(host === "localhost" || host.endsWith(".localhost") || /^127\./.test(host) || host === "::1" || host === "0.0.0.0"); }
  catch { return false; }
}
function drawKey() {
  $("clear-note").hidden = !(inClear($("model_url").value) && ($("model_key").value || saved.has_key && origin($("model_url").value) === origin(saved.model_url)));
  const same = origin($("model_url").value) === origin(saved.model_url);
  $("forget-key").hidden = !(saved.has_key && same);
  say("key-note", $("model_key").value ? "This key is used once you save." : !saved.has_key ? "Leave empty if the server needs no key." : same ? "A key is saved. Type a new one to replace it."
    : "The saved key belongs to the other address and will be removed. Type the key for this one.", saved.has_key && !same && !$("model_key").value);
}

function show(data) {
  saved = data; dirty = false;
  for (const id of FIELDS) $(id).value = data[id];
  for (const id of SWITCHES) $(id).checked = data[id];
  $("desks").replaceChildren(); data.desks.forEach(addDesk);
  if (!data.desks.length) say("desks-note", "None yet.");
  $("ideas").value = data.ideas.join("\n");
  $("model_key").value = "";
  say("record-note", `For the replay. Everything stays on this computer${data.recordings ? `: ${(data.recordings / 1e6).toFixed(1)} MB so far` : ""}. A picture can show anything that is on the VM's screen.`);
  $("cleared-row").hidden = !data.cleared; if (data.cleared) say("restore-note", `${data.cleared} taken off the list`);
  $("saved-problem").hidden = !data.problem; $("saved-problem").textContent = data.problem || "";
  drawKey();
}

function addDesk(desk) {
  const box = $("desk").content.cloneNode(true).firstElementChild, title = box.querySelector("h3"), name = box.querySelector("[data-key=sandbox]");
  for (const input of box.querySelectorAll("[data-key]")) input.value = desk[input.dataset.key] || "";
  title.textContent = desk.sandbox || "New agent"; name.oninput = () => { title.textContent = name.value || "New agent"; };
  box.querySelector(".password-note").textContent = (saved.has_vnc_password || []).includes(desk.sandbox) ? "A password is saved. Type a new one to replace it." : "Only needed when NOCA does not know the VM.";
  box.querySelector(".remove").onclick = () => { box.remove(); changed(); };
  $("desks").append(box);
}
const typedDesks = () => [...$("desks").children].map(box => Object.fromEntries([...box.querySelectorAll("[data-key]")].map(i => [i.dataset.key, i.value.trim()])));
function changed() { dirty = true; say("note", "Not saved yet."); }

async function work(button, note, text, action) {
  button.disabled = true; say(note, text);
  try { await action(); }
  catch (error) { say(note, error.message, true); }
  finally { button.disabled = false; }
}

const typed = () => ({model_url: $("model_url").value, model_name: $("model_name").value, reasoning_effort: $("reasoning_effort").value, model_key: $("model_key").value});

$("find").onclick = () => work($("find"), "find-note", "Asking the model server…", async () => {
  const {models} = await call("/models", typed());
  $("models").replaceChildren(...models.map(value => Object.assign(document.createElement("option"), {value})));
  if (models.length === 1 && !$("model_name").value) $("model_name").value = models[0];
  say("find-note", models.length ? `Found ${models.length}: ${models.slice(0, 6).join(", ")}${models.length > 6 ? "…" : ""}` : "The server lists no models. Type the name yourself.");
});

$("test").onclick = () => work($("test"), "test-note", "Testing… this can take a minute.", async () => {
  const {seconds, tools, images} = await call("/test", typed());
  const missing = [!tools && "it did not call a tool, which NOCA needs for every action", !images && "it did not read a picture, which NOCA needs to see the desktop"].filter(Boolean);
  say("test-note", missing.length ? `It answered in ${seconds} s, but ${missing.join(", and ")}.` : `Works: answered in ${seconds} s, used a tool and read a picture.`, missing.length > 0);
});

async function save(extra = {}) {
  const settings = {...Object.fromEntries(FIELDS.map(id => [id, $(id).value])), ...Object.fromEntries(SWITCHES.map(id => [id, $(id).checked])), ideas: $("ideas").value.split("\n"),
    desks: typedDesks().map(({password, ...desk}) => desk)};
  const vnc_passwords = Object.fromEntries(typedDesks().filter(d => d.password).map(d => [d.sandbox, d.password]));
  show(await call("/settings", {settings, ...($("model_key").value && {model_key: $("model_key").value}), vnc_passwords, ...extra}));
  say("note", "Saved.");
}
$("settings").onsubmit = e => { e.preventDefault(); work($("save"), "note", "Saving…", () => save()); };
$("forget-key").onclick = () => work($("forget-key"), "note", "Removing the key…", async () => {
  show({...saved, ...await call("/settings", {settings: {}, model_key: ""})}); say("note", "Key removed.");
});
$("restore").onclick = () => work($("restore"), "restore-note", "Putting them back…", async () => { await call("/restore", {}); $("restore").hidden = true; say("restore-note", "They are in the list again."); });
$("add-desk").onclick = () => { addDesk({files_dir: "/home/noca/Documents/tasks"}); say("desks-note", ""); changed(); };
$("find-desks").onclick = () => work($("find-desks"), "desks-note", "Asking NOCA…", async () => {
  const {desks} = await call("/find", {}), known = typedDesks().map(d => d.sandbox), fresh = desks.filter(d => !known.includes(d.sandbox));
  fresh.forEach(addDesk); if (fresh.length) changed();
  say("desks-note", fresh.length ? `Found ${fresh.length}. Save to use ${fresh.length === 1 ? "it" : "them"}.` : "Nothing new found. A sandbox must be linked to a Linux VM.");
});
$("settings").oninput = e => { changed(); if (["model_url", "model_key"].includes(e.target.id)) drawKey(); if (e.target.closest("section") === $("test").closest("section")) say("test-note", ""); };
window.onbeforeunload = e => { if (dirty) e.preventDefault(); };
const from = new URLSearchParams(location.search);
$("back").href = from.get("agent") ? linkTo("/desk", {agent: from.get("agent"), thread: from.get("thread")}) : "/";
$("signout").onclick = () => work($("signout"), "signout-note", "Signing out…", async () => { await call("/signout", {}); dirty = false; say("signout-note", "Every browser is signed out, this one too. Run `deskwitness open` to sign in again."); });
// Until the saved values are here, typing would be overwritten.
call("/settings.json").then(data => { show(data); $("all").disabled = $("save").disabled = false; say("note", ""); }).catch(error => say("note", error.message, true));
