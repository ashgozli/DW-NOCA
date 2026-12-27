"use strict";
// What every page needs: plain words for what the agent does, the marks for each state, and small helpers.
const $ = id => document.getElementById(id), SVG = "http://www.w3.org/2000/svg", NAME = "DW-NOCA";
const STATUS = {running: "Working", awaiting_input: "Needs you", succeeded: "Done", failed: "Failed", stopped: "Stopped", paused: "Paused", planning: "Making a plan", pausing: "Finishing a step", interrupted: "Cut off"};
const LOOKS = {computer: "Look at the screen", accessibility: "Read the window", wait: "Wait a moment", propose_plan: "Make a plan",
  terminate: "Finish this step", assess: "Check the work", transfer_artifact: "Move a file", transfer_status: "Check the file transfer",
  step_details: "Look back at an earlier step"};
const BROWSE = {init: "Open the browser", back: "Go back", refresh: "Reload the page", content: "Read the page", state: "Look at the page",
  scroll: "Scroll the page", new_tab: "Open a new tab", switch_tab: "Switch tab", close_tab: "Close a tab", cleanup: "Close the browser",
  downloads: "Check downloads", clipboard_read: "Read the clipboard", paste: "Paste"};
const el = (tag, props = {}, ...kids) => { const n = Object.assign(document.createElement(tag), props); n.append(...kids); return n; };
const svg = (tag, attrs = {}, ...kids) => { const n = document.createElementNS(SVG, tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); n.append(...kids); return n; };
const text = value => typeof value === "string" ? value : value == null ? "" : typeof value === "object" ? JSON.stringify(value) : String(value);
const short = (value, n = 70) => { const t = text(value); return t.length > n ? t.slice(0, n - 1) + "…" : t; };
const named = (label, index) => label ? `“${short(label)}”` : `item ${text(index)}`;

// Characters that cannot be seen, or that change the direction text is read in. A command could hide part of itself with them,
// so they are never drawn as they are: each one is shown as its code, such as \u202e.
const HIDDEN = /[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u00ad\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u2028-\u202e\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff9-\ufffb]|[\u{1d173}-\u{1d17a}]|[\u{e0000}-\u{e0fff}]/gu;
// In what the agent sends, a space that is not the normal one is shown too.
const ODD_SPACE = /[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]/gu;
const code = c => { const n = c.codePointAt(0).toString(16); return n.length > 4 ? `\\u{${n}}` : "\\u" + n.padStart(4, "0"); };
// As plain text, for a title or a short line.
const visible = (value, strict = true) => { const t = text(value).replace(HIDDEN, code); return strict ? t.replace(ODD_SPACE, code) : t; };
// As page content, with each code marked so that it cannot be taken for text the agent wrote.
function shown(value, strict = true) {
  const out = document.createDocumentFragment(), all = new RegExp(strict ? `${HIDDEN.source}|${ODD_SPACE.source}` : HIDDEN.source, "gu"), t = text(value);
  let from = 0;
  for (const found of t.matchAll(all)) {
    const point = found[0].codePointAt(0).toString(16).toUpperCase().padStart(4, "0");
    out.append(t.slice(from, found.index), el("mark", {className: "code", textContent: code(found[0]), title: `A character that is invisible or changes the reading direction (U+${point}), shown as its code`}));
    from = found.index + found[0].length;
  }
  out.append(t.slice(from));
  return out;
}
const hides = value => new RegExp(`${HIDDEN.source}|${ODD_SPACE.source}`, "u").test(text(value));

// One line for an action. What the agent wrote can have any form, so this never fails: at worst it names the tool.
function describe(tool, args, label = "") {
  try { return visible(words(text(tool), args && typeof args === "object" && !Array.isArray(args) ? args : {}, text(label))); }
  catch { return visible(text(tool) || "An action"); }
}
function words(tool, a, label) {
  if (tool === "browser") {
    if (a.command === "navigate") return `Go to ${short(a.url, 90)}`;
    if (a.command === "click") return `Click ${named(label, a.index)}`;
    if (a.command === "input") return `Type “${short(a.text)}” in ${named(label, a.index)}`;
    if (a.command === "copy_text") return `Copy the text of ${named(label, a.index)}`;
    if (a.command === "select_dropdown") return `Choose “${short(a.text || a.option_index)}” in ${named(label, a.index)}`;
    return BROWSE[a.command] || `Browser: ${short(a.command)}`;
  }
  if (tool === "computer_action") return (Array.isArray(a.actions) ? a.actions : []).filter(x => x && typeof x === "object").map(x => {
    const p = x.target?.point, r = x.target?.region, where = p ? ` at ${text(p.x)}, ${text(p.y)}` : r ? ` in the area at ${text(r.x)}, ${text(r.y)}` : "";
    const what = x.text ? `Type “${short(x.text)}”` : x.keys ? `Press ${[x.keys].flat().map(text).join(" + ")}` : x.key ? `Press ${text(x.key)}` : (text(x.action) || "act").replaceAll("_", " ");
    return what[0].toUpperCase() + what.slice(1) + where;
  }).join(", then ") || "Use the mouse or keyboard";
  if (tool === "terminal") return a.command === "write_file" ? `Write ${short(a.path)}` : a.command === "read_file" ? `Read ${short(a.path)}` : a.shell_command ? `Run a command: ${short(a.shell_command)}` : `Terminal: ${short(a.command)}`;
  // The agent's own sandbox is another computer than the VM, so say where this happens.
  if (tool === "task_command" || tool === "local_command") return `Run a command in its own sandbox${typeof a.command === "string" ? ": " + short(a.command) : ""}`;
  if (tool === "local_file") return `${a.command === "write" ? "Write" : a.command === "read" ? "Read" : "Work on"} a file in its own sandbox${typeof a.path === "string" ? ": " + short(a.path) : ""}`;
  return LOOKS[tool] || tool.replaceAll("_", " ") || "An action";
}

// The four kinds of work, for filters.
const KINDS = {browser: "Browser", command: "Commands", desktop: "Desktop", other: "Other"};
const kindOf = tool => tool === "browser" ? "browser" : tool === "terminal" ? "command" : ["computer", "computer_action", "accessibility"].includes(tool) ? "desktop" : "other";
const plural = (n, one, many = one + "s") => `${n} ${n === 1 ? one : many}`;

// A state is always a word and a shape, never a colour alone.
const STATES = {waiting: "Not started", acting: "Working", asks: "Needs you", done: "Done", failed: "Failed", stopped: "Stopped", off: "Not connected"};
const SHAPES = {
  waiting: () => svg("circle", {cx: 6, cy: 6, r: 4.5, fill: "none"}),
  acting: () => svg("circle", {cx: 6, cy: 6, r: 5}),
  asks: () => svg("rect", {x: 1, y: 1, width: 10, height: 10}),
  done: () => svg("path", {d: "M1.5 6.5 L4.8 9.8 L10.5 2.6", fill: "none"}),
  failed: () => svg("path", {d: "M2 2 L10 10 M10 2 L2 10", fill: "none"}),
  stopped: () => svg("rect", {x: 1.5, y: 1.5, width: 9, height: 9, fill: "none"}),
  off: () => svg("circle", {cx: 6, cy: 6, r: 4.5, fill: "none", "stroke-dasharray": "2 2.4"}),
};
function mark(state, words = STATES[state]) {
  const shape = svg("svg", {viewBox: "0 0 12 12", "aria-hidden": "true"}, (SHAPES[state] || SHAPES.waiting)());
  return el("span", {className: "state " + state}, shape, words || "");
}
const STATE_OF = {succeeded: "done", failed: "failed", stopped: "stopped"};

// The page key is the second half of the sign-in. The link that signs this browser in ends with it, after the #, where no server sees it.
// A cookie is shared by every port of this computer, and the VM's desktop is served from one of them. This key is kept for this address
// and port only, and only this script sends it, so a cookie that leaked to another port opens nothing by itself.
const KEY_NAME = "dw-noca-key", STORES = ["localStorage", "sessionStorage"];
let pageKey = "";
{
  const found = /^#k=([0-9a-f]{64})$/.exec(location.hash);
  if (found) {
    pageKey = found[1];
    for (const store of STORES) try { window[store].setItem(KEY_NAME, pageKey); } catch { /* Not allowed in this browser: the key then lasts until this tab leaves the page. */ }
    history.replaceState(null, "", location.pathname + location.search);
  }
}
// Read again for every call: another tab may have signed in since, and its key belongs to the cookie that is sent now.
function keyNow() {
  for (const store of STORES) try { const kept = window[store].getItem(KEY_NAME); if (kept) return kept; } catch { /* See above. */ }
  return pageKey;
}
// The desktop is another site than this page. An address at this page's own origin is never framed: a frame from here could reach into the page.
function elsewhere(address) {
  try { const url = new URL(address); return /^https?:$/.test(url.protocol) && url.origin !== location.origin ? address : ""; } catch { return ""; }
}

async function call(path, body) {
  const headers = {"X-DW-Key": keyNow(), ...(body ? {"Content-Type": "application/json"} : {})};
  const reply = await fetch(path, body ? {method: "POST", headers, body: JSON.stringify(body)} : {headers});
  let data;
  try { data = await reply.json(); } catch { throw new Error(`${NAME} sent an answer that could not be read.`); }
  if (!reply.ok) throw new Error(data.error);
  return data;
}

const VERDICTS = {backed: "Backed by evidence", look: "Look yourself", weak: "Not backed", wrong: "Does not match"};
const VERDICT_STATE = {backed: "done", look: "waiting", weak: "stopped", wrong: "failed"};
// One line for the result of a claim check.
function verdict(counts) {
  const total = Object.values(counts).reduce((a, b) => a + b, 0), part = (n, said) => n ? `${n} ${said}` : "";
  if (!total) return {text: "It claims nothing that can be checked", kind: "look"};
  const rest = [part(counts.wrong, counts.wrong === 1 ? "does not match" : "do not match"), part(counts.weak, "not backed"), part(counts.look, "to look at yourself")].filter(Boolean);
  return {text: `${counts.backed} of ${total} claims backed by evidence${rest.length ? "; " + rest.join(", ") : ""}`, kind: counts.wrong ? "wrong" : counts.weak ? "weak" : counts.look ? "look" : "backed"};
}
// Who answered a question of the agent, in words.
const MODES = {careful: "Ask before clicks, typing and commands", all: "Ask before every step", none: "Never ask"};
function decided(d) {
  if (d.problem) return `An answer could not be sent: ${d.problem}`;
  const what = d.answer === "approve" ? "Approved" : d.answer === "deny" ? "Denied" : "Answered";
  // Under "careful" only steps that look at something are answered without the person.
  if (d.who === "setting" && d.mode === "careful") return `${what} automatically, because this step only looks and the permission was “${MODES.careful}”`;
  if (d.who === "setting") return `${what} automatically, because the permission was “${MODES[d.mode] || d.mode}”`;
  if (d.who === "again") return "“Look again and continue” was sent again automatically, because only the page had moved";
  return `${what} by you`;
}
// The values that were really given, without the empty ones NOCA fills in.
const given = args => Object.fromEntries(Object.entries(args && typeof args === "object" ? args : {}).filter(([, v]) => v != null));
const linkTo = (page, values) => page + "?" + new URLSearchParams(Object.entries(values).filter(([, v]) => v));
const clock = t => t ? new Date(t).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit"}) : "";
