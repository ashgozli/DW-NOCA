"use strict";
// The canvas: every agent is a node with a picture of its work window, and lines lead to the parts of its work:
// the planner, one executor for each step of the plan, and the assessor. Each step shows the desktop as its last action left it. It pans and zooms. A click opens a node.
const space = $("space"), world = $("world"), lines = $("lines");
const AGENT = {w: 480, h: 472}, PART = {w: 280, h: 128}, STEP = {w: 280, h: 288}, GAP = {x: 80, y: 16, row: 96};
const MIN = 0.15, MAX = 2, FRESH_MS = 5000, IDLE_MS = 30000, LIVE_AFTER_MS = 500;
const PROFILES = {terminal_use: "Terminal", browser_use: "Browser", computer_use: "Desktop"};
// While `auto` is set, the view follows the nodes: when a plan appears, everything is fitted again. It ends when the person moves or zooms, and "Fit" starts it again.
let view = {x: 32, y: 32, k: 1, auto: true}, agents = [], nodes = new Map(), extent = "", live = null, online = true;
try { const saved = JSON.parse(sessionStorage.getItem("view")); if (saved && [saved.x, saved.y, saved.k].every(Number.isFinite)) view = {x: saved.x, y: saved.y, k: saved.k, auto: !!saved.auto}; } catch { /* A first visit. */ }

function apply(glide = false) {
  world.classList.toggle("glide", glide);
  world.style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.k})`;
  try { sessionStorage.setItem("view", JSON.stringify(view)); } catch { /* Private browsing. */ }
  drawNeeds();
}
function zoom(to, cx = space.clientWidth / 2, cy = space.clientHeight / 2, glide = true) {
  const k = Math.max(MIN, Math.min(MAX, to));
  view = {x: cx - (cx - view.x) * k / view.k, y: cy - (cy - view.y) * k / view.k, k, auto: false};
  apply(glide);
}
function fit(glide = true) {
  const all = [...nodes.values()];
  if (!all.length) return;
  const right = Math.max(...all.map(n => n.x + n.w)), bottom = Math.max(...all.map(n => n.y + n.h));
  const k = Math.max(MIN, Math.min(1, (space.clientWidth - 96) / right, (space.clientHeight - 112) / bottom));
  view = {k, x: Math.max(48, (space.clientWidth - right * k) / 2), y: Math.max(32, (space.clientHeight - bottom * k) / 2), auto: true};
  apply(glide);
}

// What an agent is doing, as one of the states every page uses.
function stateOf(a) {
  const t = a.task;
  if (!a.connected) return ["off", a.down.length ? "Starting a part again" : "Not connected"];
  if (!t) return ["waiting", "Free"];
  if (!t.ended && t.asks) return ["asks", "Needs you"];
  if (!t.ended && t.quiet) return ["asks", "Nothing has happened for 5 minutes"];
  if (t.ended) return [STATE_OF[t.status] || "stopped", STATUS[t.status] || t.status];
  return ["acting", t.status === "awaiting_input" ? "Continuing" : STATUS[t.status] || t.status];
}

function node(key, x, y, size, make) {
  let n = nodes.get(key);
  if (!n) {
    n = make();
    n.root.append(n.cover);
    world.append(n.root);
    nodes.set(key, n);
  }
  Object.assign(n, {x, y, w: size.w, h: size.h, used: true});
  Object.assign(n.root.style, {left: x + "px", top: y + "px", width: size.w + "px", height: size.h + "px"});
  return n;
}
const cover = () => el("a", {className: "cover"});

function makeAgent(id) {
  const name = el("h2", {textContent: id}), head = el("div", {className: "in head"}, name), img = el("img", {alt: "", hidden: true, draggable: false}), none = el("p", {className: "none"});
  const tag = el("span", {className: "tag", hidden: true}), screen = el("div", {className: "screen"}, img, none, tag), task = el("p"), doing = el("p", {className: "doing"});
  const n = {root: el("div", {className: "node agent"}, head, screen, el("div", {className: "in"}, task, doing)), cover: cover(), head, img, none, tag, screen, task, doing, shown: 0, src: ""};
  img.onload = () => { img.hidden = false; none.hidden = true; tag.hidden = false; };
  img.onerror = () => { img.hidden = true; none.hidden = false; tag.hidden = true; n.src = ""; };
  // The live desktop only for the node under the pointer or the keyboard: many live desktops at once would slow everything down.
  n.root.addEventListener("pointerenter", () => wantLive(n));
  n.root.addEventListener("pointerleave", () => endLive(n));
  n.cover.addEventListener("focus", () => wantLive(n));
  n.cover.addEventListener("blur", () => endLive(n));
  return n;
}
function makePart() {
  const kind = el("span", {className: "kind"}), head = el("div", {className: "head"}, kind), words = el("p"), doing = el("p", {className: "doing"});
  return {root: el("div", {className: "node part"}, el("div", {className: "in"}, head, words, doing)), cover: cover(), kind, head, words, doing};
}
// A step also shows the desktop as its own last action left it.
function makeStep() {
  const n = makePart(), img = el("img", {alt: "", hidden: true, draggable: false}), none = el("p", {className: "none", textContent: "No picture of this step yet."});
  img.onload = () => { img.hidden = false; none.hidden = true; };
  img.onerror = () => { img.hidden = true; none.hidden = false; n.src = ""; };
  n.root.prepend(el("div", {className: "screen"}, img, none));
  return Object.assign(n, {img, none, src: ""});
}
function showScreen(n, a, seq) {
  const src = seq ? linkTo("/shot", {agent: a.id, task: a.task.id, seq: String(seq)}) : "";
  if (src === n.src) return;
  n.src = src;
  if (src) n.img.src = src; else { n.img.removeAttribute("src"); n.img.hidden = true; n.none.hidden = false; }
}

function showAgent(n, a) {
  const [state, said] = stateOf(a), t = a.task;
  n.agent = a; n.state = state;
  n.root.className = "node agent " + state;
  n.head.querySelector(".state")?.remove(); n.head.append(mark(state, said));
  n.task.textContent = t ? (t.ended ? `Last task: ${t.title}` : t.title) : "No task yet. Open it to give it one.";
  const first = a.ask?.first;
  n.doing.textContent = !t || t.ended ? (a.recording_stopped || "") : t.asks ? (first ? `It wants to: ${describe(first.tool, first.args)}${a.ask.calls > 1 ? `, and ${a.ask.calls - 1} more` : ""}` : visible(a.ask?.question || "It has a question", false))
    : a.thinking ? "Thinking…" : a.doing ? describe(a.doing.tool, a.doing.args, a.doing.label) : "";
  n.cover.href = linkTo("/desk", {agent: a.id, thread: t && !t.ended ? t.thread : ""});
  n.cover.setAttribute("aria-label", `Open ${a.id}. ${said}. ${t ? t.title : "No task yet."}`);
  if (!a.vm && !a.shot) { n.img.hidden = true; n.tag.hidden = true; n.none.hidden = false; n.none.textContent = "No picture of the work window yet. The VM is not connected."; }
}
function showPart(n, kind, state, words, doing, href, label) {
  n.state = state; n.root.className = "node part " + state;
  n.kind.textContent = kind; n.head.querySelector(".state")?.remove(); n.head.append(mark(state));
  n.words.textContent = words; n.doing.textContent = doing;
  n.cover.href = href; n.cover.setAttribute("aria-label", `${label}. ${STATES[state]}.`);
}

function drawAll() {
  for (const n of nodes.values()) n.used = false;
  const paths = [];
  const join = (a, b) => paths.push([a.x + a.w, a.y + a.h / 2, b.x, b.y + b.h / 2, b.state === "acting" || b.state === "asks"]);
  let top = 0;
  for (const a of agents) {
    const tree = a.tree, steps = tree?.steps || [], column = new Map();
    // A step stands one column after the steps it waits for.
    const depth = (s, seen = new Set()) => { if (!column.has(s.id)) { seen.add(s.id); column.set(s.id, 1 + Math.max(-1, ...s.after.filter(d => !seen.has(d)).map(d => steps.find(x => x.id === d)).filter(Boolean).map(d => depth(d, seen)))); } return column.get(s.id); };
    steps.forEach(s => depth(s));
    const columns = []; for (const s of steps) (columns[column.get(s.id)] ||= []).push(s);
    const tallest = Math.max(1, ...columns.map(c => c.length)), height = Math.max(AGENT.h, tallest * (STEP.h + GAP.y) - GAP.y), middle = top + height / 2;
    const box = node("agent " + a.id, 0, middle - AGENT.h / 2, AGENT, () => makeAgent(a.id));
    showAgent(box, a);
    if (tree && a.task) {
      const replay = linkTo("/replay", {agent: a.id, task: a.task.id}), x0 = AGENT.w + GAP.x, step = PART.w + GAP.x;
      const planner = node(`planner ${a.id}`, x0, middle - PART.h / 2, PART, makePart);
      showPart(planner, "Planner", tree.planner, tree.planner === "acting" ? "Makes the plan for this task" : tree.planner === "asks" ? "Has a question before it plans" : steps.length ? `Made a plan with ${plural(steps.length, "step")}` : "No plan yet",
        tree.plans > 1 ? `Changed the plan ${plural(tree.plans - 1, "time")}` : "", replay, `Planner of ${a.id}`);
      join(box, planner);
      const made = new Map();
      columns.forEach((list, c) => list.forEach((s, r) => {
        const n = node(`step ${a.id} ${s.id}`, x0 + (c + 1) * step, middle - (list.length * (STEP.h + GAP.y) - GAP.y) / 2 + r * (STEP.h + GAP.y), STEP, makeStep);
        showPart(n, `Step ${steps.indexOf(s) + 1}${s.profile ? " · " + (PROFILES[s.profile] || s.profile.replaceAll("_", " ")) : ""}`, s.state, visible(s.text, false) || s.id,
          s.actions ? `${plural(s.actions, "action")}${s.failed ? `, ${s.failed} failed` : ""}` : "", linkTo("/replay", {agent: a.id, task: a.task.id, step: s.id}), `Step ${steps.indexOf(s) + 1} of ${a.id}: ${s.text}`);
        showScreen(n, a, s.shot);
        made.set(s.id, n);
      }));
      for (const s of steps) { const before = s.after.map(d => made.get(d)).filter(Boolean); (before.length ? before : [planner]).forEach(b => join(b, made.get(s.id))); }
      const assessor = node(`assessor ${a.id}`, x0 + (columns.length + 1) * step, middle - PART.h / 2, PART, makePart), check = a.check && verdict(a.check);
      showPart(assessor, "Assessor", tree.assessor, tree.assessor === "acting" ? "Checks whether the request was met" : tree.assessor === "done" ? "Found that the request was met" : tree.assessor === "failed" ? "Found that the request was not met" : "Checks the result when the steps are done",
        check ? `${NAME}'s own check: ${check.text}` : "", replay, `Assessor of ${a.id}`);
      const ends = steps.filter(s => !steps.some(x => x.after.includes(s.id))).map(s => made.get(s.id));
      (ends.length ? ends : [planner]).forEach(e => join(e, assessor));
    }
    top += height + GAP.row;
  }
  for (const [key, n] of nodes) if (!n.used) { n.root.remove(); nodes.delete(key); }
  lines.replaceChildren(...paths.map(([x1, y1, x2, y2, on]) => svg("path", {d: `M${x1} ${y1} C${x1 + GAP.x / 2} ${y1} ${x2 - GAP.x / 2} ${y2} ${x2} ${y2}`, ...(on && {class: "on"})})));
  $("empty").hidden = agents.length > 0 || !online; $("hint").hidden = !agents.length;
  const all = [...nodes.values()], now = all.length ? `${Math.max(...all.map(n => n.x + n.w))} ${Math.max(...all.map(n => n.y + n.h))}` : "";
  if (view.auto && now && now !== extent) fit(!!extent); else drawNeeds();
  extent = now;
  pictures();
}

// A node that waits for the person must be found at any zoom: when it is small or off the screen, a label of fixed size points to it.
function drawNeeds() {
  const w = space.clientWidth, h = space.clientHeight, rows = [];
  for (const n of nodes.values()) {
    if (!n.agent || n.state !== "asks") continue;
    const x = view.x + (n.x + n.w / 2) * view.k, y = view.y + n.y * view.k, bottom = view.y + (n.y + n.h) * view.k;
    const off = x < 0 || x > w || bottom < 0 || y > h;
    if (!off && view.k >= 0.6) continue;
    const a = el("a", {className: "need", href: n.cover.href, textContent: `${n.agent.id} needs you`});
    a.style.left = Math.max(96, Math.min(w - 96, x)) + "px"; a.style.top = Math.max(24, Math.min(h - 24, off ? y : y - 8)) + "px";
    rows.push(a);
  }
  $("needs").replaceChildren(...rows);
}

// The picture in each agent's node: the desktop as it is now while the VM is connected, else the last picture that was recorded.
function pictures() {
  if (document.hidden) return;
  for (const n of nodes.values()) {
    const a = n.agent;
    if (!a) continue;
    if (a.vm) {
      const due = a.task && !a.task.ended ? FRESH_MS : IDLE_MS;
      if (Date.now() - n.shown < due) continue;
      n.shown = Date.now(); n.img.src = linkTo("/glance", {agent: a.id, n: String(n.shown)});
      n.tag.textContent = `Picture from ${clock(n.shown)}`;
    } else if (a.shot) {
      const src = linkTo("/shot", {agent: a.id, task: a.shot.task, seq: String(a.shot.seq)});
      if (src !== n.src) { n.src = src; n.img.src = src; n.tag.textContent = "The last recorded picture"; }
    }
  }
}
setInterval(pictures, 1000);

function wantLive(n) {
  clearTimeout(n.leaving); clearTimeout(n.entering);
  n.entering = setTimeout(async () => {
    if (!n.agent?.vm || n.frame || moving) return;
    if (live && live !== n) dropLive(live);
    live = n;
    try {
      const {url} = await call(linkTo("/desktop", {agent: n.agent.id}));
      if (live !== n || !elsewhere(url)) return;
      // View only: the frame takes no clicks, and the link that covers the node opens it instead.
      n.frame = el("iframe", {title: `Live desktop of ${n.agent.id}, view only`, tabIndex: -1, src: url});
      n.frame.setAttribute("sandbox", "allow-scripts allow-same-origin"); n.frame.setAttribute("aria-hidden", "true");
      n.screen.insertBefore(n.frame, n.tag); n.tag.textContent = "Live"; n.tag.hidden = false;
    } catch { live = null; }
  }, LIVE_AFTER_MS);
}
function endLive(n) { clearTimeout(n.entering); n.leaving = setTimeout(() => dropLive(n), 600); }
function dropLive(n) { n.frame?.remove(); n.frame = null; n.shown = 0; if (live === n) live = null; }

// Moving and zooming.
let moving = false, drag = null, pinch = null;
const points = new Map();
space.addEventListener("pointerdown", e => {
  if (e.button || e.target.closest(".need")) return;
  points.set(e.pointerId, e);
  if (points.size === 2) { const [a, b] = [...points.values()]; pinch = {d: Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY), k: view.k}; drag = null; return; }
  drag = {x: e.clientX, y: e.clientY, vx: view.x, vy: view.y, id: e.pointerId};
});
space.addEventListener("pointermove", e => {
  if (points.has(e.pointerId)) points.set(e.pointerId, e);
  if (pinch && points.size === 2) {
    const [a, b] = [...points.values()], box = space.getBoundingClientRect();
    zoom(pinch.k * Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY) / pinch.d, (a.clientX + b.clientX) / 2 - box.left, (a.clientY + b.clientY) / 2 - box.top, false);
    return;
  }
  if (!drag || e.pointerId !== drag.id) return;
  const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
  if (!moving && Math.hypot(dx, dy) < 5) return;
  if (!moving) { moving = true; space.classList.add("moving"); space.setPointerCapture(e.pointerId); }
  view = {...view, x: drag.vx + dx, y: drag.vy + dy, auto: false}; apply();
});
const release = e => { points.delete(e.pointerId); if (points.size < 2) pinch = null; if (drag?.id === e.pointerId) drag = null; space.classList.remove("moving"); setTimeout(() => { moving = false; }); };
space.addEventListener("pointerup", release); space.addEventListener("pointercancel", release);
// A drag that ends on a node must not open it.
space.addEventListener("click", e => { if (moving) { e.preventDefault(); e.stopPropagation(); } }, true);
space.addEventListener("dragstart", e => e.preventDefault());
space.addEventListener("wheel", e => {
  e.preventDefault();
  const box = space.getBoundingClientRect();
  if (e.ctrlKey || e.metaKey) zoom(view.k * Math.exp(-e.deltaY * 0.01), e.clientX - box.left, e.clientY - box.top, false);
  else { view = {...view, x: view.x - e.deltaX, y: view.y - e.deltaY, auto: false}; apply(); }
}, {passive: false});
$("in").onclick = () => zoom(view.k * 1.25); $("out").onclick = () => zoom(view.k / 1.25); $("fit").onclick = () => fit();
document.addEventListener("keydown", e => {
  if (e.metaKey || e.ctrlKey || e.altKey || e.target.matches("input, textarea, select")) return;
  const step = {ArrowLeft: [64, 0], ArrowRight: [-64, 0], ArrowUp: [0, 64], ArrowDown: [0, -64]}[e.key];
  if (step) { e.preventDefault(); view = {...view, x: view.x + step[0], y: view.y + step[1], auto: false}; apply(true); }
  else if (e.key === "+" || e.key === "=") zoom(view.k * 1.25); else if (e.key === "-") zoom(view.k / 1.25); else if (e.key === "0") fit();
});
// A node that gets the keyboard focus is brought into view.
world.addEventListener("focusin", e => {
  const n = [...nodes.values()].find(x => x.cover === e.target);
  if (!n) return;
  const left = view.x + n.x * view.k, topEdge = view.y + n.y * view.k, w = n.w * view.k, h = n.h * view.k;
  if (left < 0 || topEdge < 0 || left + w > space.clientWidth || topEdge + h > space.clientHeight) { view = {...view, x: (space.clientWidth - w) / 2 - n.x * view.k, y: (space.clientHeight - h) / 2 - n.y * view.k, auto: false}; apply(true); }
});
window.addEventListener("resize", () => { if (view.auto) fit(false); else drawNeeds(); });
document.addEventListener("visibilitychange", pictures);

const stream = new EventSource("/canvas.stream");
stream.addEventListener("agents", e => {
  agents = JSON.parse(e.data); online = true;
  const waiting = agents.filter(a => a.task && !a.task.ended && (a.task.asks || a.task.quiet)).length, busy = agents.filter(a => a.task && !a.task.ended).length;
  try { drawAll(); } catch (error) { console.error(error); }
  $("note").textContent = !agents.length ? "" : waiting ? `${waiting} ${waiting === 1 ? "needs" : "need"} you` : busy ? `${busy} working` : "Nothing is running";
  $("note").className = waiting ? "wait" : "";
  document.title = (waiting ? `${waiting} ${waiting === 1 ? "needs" : "need"} you · ` : "") + NAME;
});
stream.onerror = () => { online = false; $("note").textContent = "Connection lost. Reconnecting…"; $("note").className = "wait"; };
apply();
