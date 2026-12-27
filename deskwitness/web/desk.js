"use strict";
// Changed from noca-ui by jpliem (https://github.com/jpliem/noca-ui, Apache-2.0). See NOTICE.
// One agent, opened from the canvas: its work window, and beside it the numbered log of what it does, its questions, and the box to write to it.
const log = $("log");
// What NOCA's own words mean for a person.
const PROBLEMS = {service_http_404: "The item it wanted is no longer there.", browser_session_lost: "The browser was closed.", ServiceError: "This action did not work.",
  model_request_budget_exhausted: "It used all the model calls it may make for one task.", invalid_plan: "It could not make a plan that NOCA accepts.", step_budget_exhausted: "It used all the steps it may take for one task.",
  record_too_large: "A record of this step was too large to keep."};
const REASONS = {target_changed: "The page or screen changed by itself while it waited for you.",
  unresolved_action: "Its last action did not finish cleanly, so it does not know whether that worked.",
  interrupted_execution: "Its work was cut off, so it does not know whether the last action happened.",
  browser_session_lost: "The browser was closed, so it must open it again."};
// Which agent this page shows.
let agent = new URLSearchParams(location.search).get("agent") || "";
const PLACEHOLDER = "Describe a task, e.g. “Make a 5-slide PowerPoint about…”", SLOW_SECONDS = 20;
let threads = null, connected = false, down = [], online = true, starting = "", sending = false, drafts = new Map(), chosenMode = "careful", expected = "", liveSince = 0;
let thread = new URLSearchParams(location.search).get("thread") || "", stream, parts = new Map(), live = {active: false}, vm = {}, mouse, fileKey = "", screenSize = [1920, 1080];

// One line of the log: what stands in front (a number, or who), the words, and how it went.
const entry = (kind, front, body, how = "") => el("div", {className: "entry " + kind}, el("span", {className: "n", textContent: front}), body, how);
const said = (value, strict = false) => el("p", {}, shown(value, strict));

// An action with everything it sent. Its number and its outcome come later, when NOCA says that it really ran.
function drawAction(e, part) {
  const num = el("span", {className: "n", textContent: "·", title: "Not an action on the computer, or not run"}), how = el("span", {className: "how"});
  const inside = el("div", {className: "inside"}), box = el("details", {className: "entry action"}, el("summary", {}, num, el("p", {textContent: describe(e.tool, e.args, e.label)}), how), inside);
  box.addEventListener("toggle", () => inside.append("What it sent", el("pre", {}, shown(JSON.stringify(given(e.args), null, 1))),
    ...(e.call ? [el("a", {href: linkTo("/replay", {agent, task: part.data.id, call: e.call}), textContent: "See this step in the replay"})] : [])), {once: true});
  if (e.call) part.calls.set(e.call, {num, how, start: 0, kind: kindOf(e.tool)});
  return Object.assign(box, {call: e});
}
function drawOutcome(e, part) {
  if (e.call && !part.ran.has(e.call)) part.ran.add(e.call);
  const row = part.calls.get(e.call);
  if (!row) return;
  if (!row.num.classList.contains("num")) { row.num.textContent = [...part.ran].indexOf(e.call) + 1; row.num.className = "n num"; row.num.title = ""; }
  if (e.kind === "ran") { row.start = Date.parse(e.time); return; }
  row.failed = !!(e.problem || e.kind === "error");
  const took = row.start ? (Date.parse(e.time) - row.start) / 1000 : NaN;
  row.how.textContent = row.failed ? "Failed" : took >= 0 ? `${took.toFixed(1)} s` : ""; row.how.className = "how" + (row.failed ? " bad" : ""); row.how.title = visible(e.problem || "", false);
}
function drawTally(part) {
  const rows = [...part.calls].filter(([id]) => part.ran.has(id)).map(([, r]) => r), n = kind => rows.filter(r => r.kind === kind).length, bad = rows.filter(r => r.failed).length;
  part.tally.hidden = !rows.length;
  part.tally.textContent = [plural(rows.length, "step"), n("browser") && `${n("browser")} in the browser`, n("command") && plural(n("command"), "command"), n("desktop") && `${n("desktop")} on the desktop`, bad && `${bad} failed`].filter(Boolean).join(" · ");
}

function drawEntry(e, part) {
  // Words that the program sent by itself are not the person's: the record of that decision, right before, says who sent them.
  if (e.kind === "you") return e.who && e.who !== "person" ? null : entry("you", "You", said(e.text));
  if (e.kind === "note") return entry("note", "", said(e.text));
  if (e.kind === "decided") return e.answer === "message" && !e.problem && e.who === "person" ? null : entry("decided", "", el("p", {textContent: decided(e)}));
  if (e.kind === "asked_again") return entry("note", "", el("p", {textContent: `The model's reply could not be used${e.text ? ` (${visible(e.text, false)})` : ""}, so it was asked again${e.times > 1 ? ` ${e.times} times` : ""}. The replay shows what was thrown away.`}));
  if (e.kind === "thinking" && e.text.length > 240) {
    const box = el("details", {className: "entry thinking"}, el("summary", {}, el("span", {className: "n"}), el("p", {}, shown(e.text.slice(0, 200).trimEnd() + "… ", false), el("span", {className: "more", textContent: "Show all"}))), el("div", {className: "inside"}, said(e.text)));
    box.addEventListener("toggle", () => { box.querySelector(".more").textContent = box.open ? "Show less" : "Show all"; });
    return box;
  }
  if (e.kind === "thinking" || e.kind === "says") return entry(e.kind, "", said(e.text));
  if (e.kind === "error") return Object.assign(entry("note", "", el("p", {textContent: PROBLEMS[e.text] || "Problem: " + visible(e.text, false).replaceAll("_", " ")})), {title: visible(`${e.name}: ${e.text}`, false)});
  if (e.kind === "action") return drawAction(e, part);
  const more = el("details", {className: "result"}, el("summary", {textContent: e.shots.length ? "What the agent saw" : "Result"}));
  more.addEventListener("toggle", () => {
    for (const path of e.shots) more.append(el("img", {alt: "Screenshot given to the agent", src: linkTo("/shot", {agent, path})}));
    more.append(el("pre", {}, shown(e.text, false)));
  }, {once: true});
  return more;
}

function onPart(data) {
  let part = parts.get(data.id);
  if (!part) {
    part = {steps: el("div"), end: el("div"), tally: el("p", {className: "tally", hidden: true}), stopped: el("p", {className: "stopped-note", hidden: true}), said: "", calls: new Map(), ran: new Set()};
    $("parts").append(el("article", {}, entry("you", "You", said(data.query)), part.steps, part.tally, part.stopped, part.end));
    parts.set(data.id, part);
  }
  const ended = part.data?.ended;
  part.data = data;
  for (const e of data.entries) {
    // One record that cannot be drawn is shown as plain text. The others, and the buttons, are not affected.
    try {
      if (e.call && e.kind !== "action") drawOutcome(e, part);
      if (e.kind === "ran") continue;
      // One failure can be recorded twice.
      const same = ["you", "note", "error"].includes(e.kind) ? e.kind + (e.who || "") + e.text : "";
      const row = !same || same !== part.said ? drawEntry(e, part) : null;
      if (row) part.steps.append(row);
      part.said = same;
    } catch (error) {
      console.error(error);
      part.steps.append(el("div", {className: "entry plain"}, el("span", {className: "n"}), el("div", {}, el("p", {textContent: "A record that could not be drawn. This is what it holds:"}), el("pre", {}, shown(JSON.stringify(e, null, 1), false)))));
    }
  }
  drawTally(part);
  part.stopped.hidden = !data.recording_stopped; part.stopped.textContent = data.recording_stopped || "";
  if (data.ended && !ended) {
    const good = data.status === "succeeded";
    part.end.replaceChildren(el("div", {className: "final" + (good ? "" : " bad")}, mark(STATE_OF[data.status] || "stopped", good ? "Finished" : STATUS[data.status]),
      el("p", {}, shown(PROBLEMS[data.final] || data.final || (data.status === "stopped" ? "You stopped this task. Files it already made are kept." : "It ended without an answer."), false))));
    part.end.firstChild.append(el("a", {className: "check", href: linkTo("/replay", {agent, task: data.id})}));
    if (!good) part.end.firstChild.append(el("button", {type: "button", className: "again", textContent: "Try again", onclick: () => send(data.query)}));
  }
  if (data.ended) {
    const link = part.end.querySelector(".check"), found = data.check && verdict(data.check);
    link.textContent = (found ? found.text + ". " : "") + "See the replay"; link.className = "check " + (found?.kind || "");
  }
  starting = ""; $("empty-task").hidden = true;
  if (data.entries.length && !live.active) $("now").replaceChildren();
  draw();
}

const last = () => [...parts.values()].at(-1)?.data;
// The one place that decides what can be done now. Every button follows from this.
function flow() {
  const task = last(), off = (line, more) => ({line, tone: "off", send: "Send", hint: "", ...more});
  if (!online) return off("Connection lost. Reconnecting…");
  if (threads && !connected) return off(down.length ? `Not connected: ${down.join(" and ")} stopped, and is being started again.` : "NOCA is not connected. Trying again…");
  if (!threads) return off("Connecting…", {tone: ""});
  if (starting) return off("Starting…", {tone: "busy", now: "Starting…"});
  const other = threads.find(t => !t.ended && t.id !== thread);
  if (!task || task.ended) return {line: task ? STATUS[task.status] : "", tone: task?.status === "succeeded" ? "good" : "", send: "Send", canSend: !other, other, again: !other, clear: !!task,
    hint: "", placeholder: task ? "Ask for a change or a next step…" : PLACEHOLDER};
  if (task.working === "stopping") return off("Stopping after this step…", {tone: "busy", now: "Stopping…"});
  if (task.working) return off(task.working === "correcting" ? "Passing on your message…" : "Continuing…", {tone: "busy", stop: true, now: "Continuing…"});
  if (task.ask?.approvals?.length) return {line: "Waits for your approval", tone: "wait", stop: true, ask: true, canSend: true, send: "Do this instead", hint: "", placeholder: "Or write what it should do instead…"};
  if (task.ask) return {line: "Waits for your answer", tone: "wait", stop: true, ask: true, canSend: true, send: "Answer", hint: "", placeholder: task.reason ? "Or tell it what happened and what to do…" : "Write your answer…"};
  if (task.quiet) return {line: "Nothing has happened for 5 minutes", tone: "wait", stop: true, resume: true, canSend: true, send: "Correct it", hint: "", placeholder: "Tell the agent what to change…"};
  if (task.status === "running") return {line: "Working", tone: "busy", stop: true, canSend: true, send: "Correct it", hint: "", now: "Doing this step…", placeholder: "Tell the agent what to change…"};
  if (task.status === "planning" || task.status === "pausing") return off(STATUS[task.status] + "…", {tone: "busy", stop: true, now: STATUS[task.status] + "…", hint: "You can write to it in a moment."});
  return {line: task.status === "interrupted" ? "Its work was cut off" : "Paused", tone: "wait", stop: true, resume: true, canSend: true, send: "Correct and continue", hint: "", placeholder: "Continue, or tell the agent what to change…"};
}

function draw() {
  const task = last(), now = flow(), active = task && !task.ended;
  const title = threads?.find(t => t.id === thread)?.title || starting || "New task";
  $("title").textContent = title; $("title").title = title;
  $("state").textContent = now.line; $("state").className = now.tone || "";
  document.title = (now.tone === "wait" ? "Needs you · " : now.tone === "busy" ? "Working · " : "") + NAME;
  $("stop").hidden = !now.stop; $("resume").hidden = !now.resume;
  $("clear").hidden = !now.clear; $("clear-all").hidden = !online || !connected || (threads || []).filter(t => t.ended).length < 2;
  $("stop").disabled = $("resume").disabled = $("clear").disabled = $("clear-all").disabled = sending;
  $("send").textContent = now.send; $("send").disabled = !now.canSend || sending || !$("text").value.trim();
  $("text").placeholder = now.placeholder || "";
  $("mode").value = active ? task.mode : chosenMode; $("mode").disabled = !!starting || !!(active && (task.fixed || now.tone === "off"));
  $("mode").title = active && task.fixed ? "This task started with “Never ask”. Stop it to choose another permission." : "";
  $("hint").textContent = now.hint;
  $("other").hidden = !now.other;
  if (now.other) $("other").querySelector("span").textContent = `“${short(now.other.title, 60)}” ${now.other.asks ? "waits for you" : "has not ended"}. This agent does one task at a time.`;
  document.querySelectorAll(".again").forEach(b => { b.hidden = !now.again || b.closest("article") !== $("parts").lastElementChild; b.disabled = sending; });
  $("to-settings").href = linkTo("/settings", {agent, thread});
  drawAsk(now.ask ? task : null); drawNow(now);
  $("ask").querySelectorAll("button").forEach(b => { b.disabled = sending || b.unseen === true; });
  const key = thread + (task ? task.id + task.ended + task.calls : "");
  if (key !== fileKey) { fileKey = key; loadFiles(thread); }
}

// Every text inside a value, to look for characters that hide.
const texts = v => typeof v === "string" ? [v] : v && typeof v === "object" ? [...Object.keys(v), ...Object.values(v).flatMap(texts)] : [];
// The name of a button comes from the page the agent is on, and a page can write anything. So on this card a name is never part of the sentence
// that says what will happen. It stands apart, as what the page calls the item, and only when two readings agree: the list of the page that
// the agent read, and the item itself, read in the VM by its number.
let cardNames = [];
const plainName = value => text(value).replace(/\s+/g, " ").trim().toLowerCase();
function agree(a, b) {
  const x = plainName(a), y = plainName(b);
  return !!x && !!y && (x === y || Math.min(x.length, y.length) >= 12 && (x.startsWith(y) || y.startsWith(x)));
}
function drawCardNames() {
  for (const {line, index, listed} of cardNames) {
    const seen = vm.box && vm.box.index === index ? vm.box.label : "";
    line.hidden = !agree(listed, seen);
    line.textContent = line.hidden ? "" : `The page calls it “${short(visible(seen, false).replace(/\s+/g, " "), 80)}”. A page chooses its own names, so also look at the mark in the work window.`;
  }
}
// What the agent wants to do, in full. Every argument is listed with its whole value: nothing is folded away, and nothing scrolls on its own inside the card.
function drawCalls(what, task, calls) {
  what.append(el("h2", {textContent: calls.length > 1 ? `Allow these ${calls.length} actions?` : "Allow this?"}));
  if (task.differs) what.append(el("p", {className: "warn", textContent: "This is not what the model asked for in its last reply, as that reply passed through this computer. The question comes from the agent's sandbox, so something there may have changed it. Compare it with the log before you approve, or stop the task."}));
  calls.forEach((c, i) => {
    // The newest action also knows the name of a button, but only use it when it is the very action NOCA asks about.
    const newest = [...parts.get(task.id).steps.querySelectorAll(".action")].at(-1)?.call, all = given(c.args);
    const same = newest?.tool === c.tool && Object.entries(given(newest.args)).every(([k, v]) => JSON.stringify(v) === JSON.stringify(all[k]));
    const list = el("dl", {}, el("dt", {textContent: "Tool"}), el("dd", {}, el("pre", {}, shown(c.tool))));
    for (const [k, v] of Object.entries(all)) list.append(el("dt", {}, shown(k)), el("dd", {}, el("pre", {}, shown(typeof v === "string" ? v : JSON.stringify(v, null, 1)))));
    const empty = Object.entries(c.args && typeof c.args === "object" ? c.args : {}).filter(([, v]) => v == null).map(([k]) => k);
    if (empty.length) list.append(el("dt", {textContent: "Sent without a value"}), el("dd", {}, el("pre", {}, shown(empty.join(", ")))));
    const part = el("div", {className: "call"}, el("p", {textContent: (calls.length > 1 ? `${i + 1}. ` : "") + describe(c.tool, c.args)}));
    if (c.tool === "browser" && Number.isInteger(all.index) && same && newest.label) {
      const line = el("p", {className: "named", hidden: true});
      cardNames.push({line, index: all.index, listed: newest.label}); part.append(line);
    }
    if (texts(all).some(hides)) part.append(el("p", {className: "warn", textContent: "This holds characters that are invisible, or that change the direction text is read in. Each of them is shown as its code in a white box."}));
    part.append(list); what.append(part);
  });
  drawCardNames();
  if (task.again) what.append(el("small", {textContent: "You approved this, but the page changed before it could start, so NOCA asks again."}));
}

let watching = null;
function drawAsk(task) {
  // The key is the exact content of the question. If the content changes under the same request, the card is drawn again.
  const box = $("ask"), ask = task?.ask, key = ask ? (ask.fingerprint || ask.request_id) + (task.differs ? " differs" : "") : "";
  if (box.dataset.key === key) return;
  box.dataset.key = key; box.hidden = !key; box.replaceChildren(); box.onscroll = null; watching?.disconnect(); watching = null; cardNames = [];
  if (!key) return;
  const answer = body => act("/answer", {task: task.id, request: ask.request_id, shown: ask.fingerprint, ...body});
  const button = (textContent, onclick, className = "") => el("button", {type: "button", textContent, onclick, className});
  const calls = Array.isArray(ask.approvals) ? ask.approvals : [], what = el("div", {className: "what"}), row = el("div", {className: "answer"});
  try {
    if (calls.length) drawCalls(what, task, calls);
    else if (task.reason) what.append(el("h2", {textContent: "Check before it goes on"}), el("p", {textContent: REASONS[task.reason] || "Its work was interrupted."}),
      el("small", {textContent: "Look at the work window. If nothing is wrong there, let it continue. It looks again before it acts."}), el("dl", {}, el("dt", {textContent: "NOCA's own message"}), el("dd", {}, el("pre", {}, shown(ask.question, false)))));
    else what.append(el("h2", {textContent: "The agent asks"}), el("p", {}, shown(ask.question || "It needs your input.", false)),
      el("small", {textContent: "Your answer goes to the agent as plain text and stays readable in this task's recording. Do not type a password or a key here."}));
  } catch (error) {
    // Whatever the question holds, the person can still read all of it and answer.
    console.error(error);
    what.replaceChildren(el("h2", {textContent: "The agent asks for something that could not be drawn"}), el("p", {textContent: "This is everything it sent, as plain text. Read it before you answer."}), el("pre", {}, shown(JSON.stringify(ask, null, 1))));
  }
  const end = el("div", {className: "end"});
  what.append(end); box.append(what);
  if (calls.length) {
    const approve = button("Approve", () => answer({decision: "approve"})), always = button("Approve everything from now on", () => act("/mode", {task: task.id, mode: "none"}), "plain"), more = el("small", {role: "status"});
    row.append(approve, button("Deny", () => answer({decision: "deny"})), always, more);
    box.append(row);
    // Approve stays off until the end of the card was on screen.
    const update = seen => {
      approve.unseen = always.unseen = !seen; approve.disabled = always.disabled = sending || !seen;
      more.textContent = seen ? "" : `Scroll to the end to approve. ${plural(Math.max(1, Math.round((box.scrollHeight - box.scrollTop - box.clientHeight) / 20)), "more line")}.`;
    };
    update(false);
    box.onscroll = () => { if (approve.unseen) update(false); };
    watching = new IntersectionObserver(found => { if (found.some(f => f.isIntersecting)) { watching.disconnect(); update(true); } }, {root: box, rootMargin: `0px 0px -${row.offsetHeight}px 0px`});
    watching.observe(end);
  } else if (task.reason) { row.append(button("Look again and continue", () => answer({look: true}))); box.append(row); }
  box.scrollTop = 0;
}

function complain(text) { $("problem").textContent = text || ""; $("problem").hidden = !text; }
async function act(path, body) {
  if (sending) return;
  sending = true; complain(); draw();
  const from = thread;
  try { return await call(path, {agent, ...body}); }
  catch (error) { if (thread === from) complain(error instanceof TypeError ? `${NAME} does not answer. Try again in a moment.` : error.message); }
  finally { sending = false; draw(); }
}

function onThreads(data) {
  ({threads, connected} = data); down = data.down || [];
  $("threads").replaceChildren(...threads.map(t => {
    const state = !connected && !t.ended ? mark("off") : t.asks ? mark("asks") : t.ended ? mark(STATE_OF[t.status] || "stopped", STATUS[t.status] || t.status) : mark("acting", STATUS[t.status] || t.status);
    const b = el("button", {type: "button", title: t.title, onclick: () => { $("tasks").open = false; openTask(t.id); }}, t.title, state);
    if (t.id === thread) b.setAttribute("aria-current", "true");
    return el("li", {}, b);
  }));
  if (connected && thread && thread !== expected && !threads.some(t => t.id === thread)) return openTask("");  // A link to a task that does not exist here.
  draw();
}
// The desktop's address can change while the VM is away, so it is asked for again each time the VM is back.
let desktop = "";
function drawDesktop() {
  $("nodesk").hidden = !!vm.connected; $("desktop").hidden = !vm.connected;
  if (!vm.connected) { desktop = ""; return; }
  if (desktop) return;
  desktop = "asked";
  call(linkTo("/desktop", {agent})).then(d => { desktop = elsewhere(d.url); if (!desktop) throw new Error("The desktop's address cannot be shown here."); $("desktop").src = desktop; }).catch(error => { $("caption").textContent = error.message; setTimeout(() => { desktop = ""; drawDesktop(); }, 5000); });
}
function drawLink() { drawDesktop(); $("link").textContent = vm.connected ? "Live, view only" : "The VM is not connected"; $("link").className = vm.connected ? "" : "off"; }

function onLive(data) {
  if (data.active && (!live.active || live.call !== data.call)) liveSince = Date.now();
  live = data; drawNow(flow());
}
// What happens at this moment: the model's words while it writes them, or the step that runs.
function drawNow(now) {
  const rows = [], row = (words, kind) => rows.push(entry(kind, kind === "action" ? "·" : "", el("p", {}, shown(words, false))));
  if (now.now && live.active && last() && !last().working && !last().ask) {
    const empty = !data_of(live), slow = Math.round((Date.now() - liveSince) / 1000);
    if (live.thinking) row(live.thinking, "thinking");
    else if (empty) row(slow > SLOW_SECONDS ? `Waiting for the model for ${slow} s. It may be busy with other work.` : "Thinking…", "thinking pulse");
    if (live.text) row(live.text, "says");
    for (const t of live.tools) {
      let args; try { args = JSON.parse(t.args); } catch { args = null; }
      row(args ? describe(t.name, args) : `Preparing: ${LOOKS[t.name] || visible(t.name)}…`, "action");
    }
  } else if (now.now) row(now.now, "thinking pulse");
  $("now").replaceChildren(...rows); $("now").hidden = !rows.length;
}
const data_of = l => l.thinking || l.text || l.tools?.length;
setInterval(() => { if (live.active && !data_of(live)) drawNow(flow()); }, 5000);

function onVm(state) {
  const box = state.box, target = $("target"), pointer = $("pointer");
  vm = state; drawLink(); drawCardNames();
  if (String(state.screen) !== String(screenSize)) {
    screenSize = state.screen;
    $("overlay").setAttribute("viewBox", `0 0 ${screenSize.join(" ")}`); $("stage").style.aspectRatio = screenSize.join(" / ");
  }
  const moved = state.mouse && (!mouse || mouse.x !== state.mouse.x || mouse.y !== state.mouse.y);
  mouse = state.mouse;
  target.hidden = !box?.inside;
  let caption = "";
  if (box?.inside) {
    const pad = box.width ? 4 : 26, x = box.x - pad, y = box.y - pad, w = box.width + 2 * pad, h = box.height + 2 * pad;
    for (const r of target.querySelectorAll(":scope > rect")) for (const [k, v] of Object.entries({x, y, width: w, height: h, rx: box.width ? 4 : 26})) r.setAttribute(k, v);
    const tag = $("tag"), label = tag.querySelector("text"), words = box.label ? short(visible(box.label, false).replace(/\s+/g, " "), 44) : box.width ? "Selected area" : "Here";
    label.textContent = words; label.setAttribute("x", 10); label.setAttribute("y", 27);
    const width = label.getComputedTextLength() + 20, ty = y > 46 ? y - 42 : Math.min(y + h + 6, screenSize[1] - 40);
    tag.querySelector("rect").setAttribute("width", width); tag.querySelector("rect").setAttribute("height", 36);
    tag.setAttribute("transform", `translate(${Math.max(2, Math.min(x, screenSize[0] - 2 - width))} ${ty})`);
    point(box.x + box.width / 2, box.y + box.height / 2); caption = `Target: ${words}`;
  } else {
    if (box) caption = "The target is outside the visible part of the page.";
    if (moved || pointer.hidden && mouse) point(mouse.x, mouse.y);
  }
  $("caption").textContent = caption;
  $("all").replaceChildren(...($("marks").checked ? state.marks : []).map(m => svg("rect", Object.fromEntries(["x", "y", "width", "height"].map(k => [k, m[k]])))));
}
function point(x, y) { $("pointer").hidden = false; $("pointer").style.transform = `translate(${x}px, ${y}px)`; }
// SVG elements have no hidden property, so give these two one.
for (const id of ["target", "pointer"]) Object.defineProperty($(id), "hidden", {get() { return this.hasAttribute("hidden"); }, set(v) { this.toggleAttribute("hidden", v); }});

async function loadFiles(id) {
  if (!id) return showFiles([]);
  try { const files = await call(linkTo("/files", {agent, thread: id})); if (id === thread) showFiles(files); }
  catch { if (id === thread) $("cards").textContent = "Cannot read the files: the VM is not connected."; }
}
function showFiles(files) {
  $("cards").replaceChildren(...files.map(f => {
    const url = linkTo("/file", {agent, thread, name: f.name});
    const size = f.size < 1e6 ? Math.ceil(f.size / 1e3) + " KB" : (f.size / 1e6).toFixed(1) + " MB", row = el("div", {className: "file"}, el("b", {textContent: visible(f.name)}),
      el("small", {textContent: `${size} · ${new Date(f.time * 1000).toLocaleString([], {dateStyle: "medium", timeStyle: "short"})}`}));
    if (/\.(docx?|pptx?|xlsx?|od[tps]|csv|rtf|pdf|png|jpe?g|gif|webp|txt|md)$/i.test(f.name)) row.append(el("button", {type: "button", textContent: "Preview", onclick: () => preview(f.name, url)}));
    row.append(el("a", {href: url, download: f.name.split("/").at(-1), textContent: "Download"}));
    return row;
  }));
  if (!files.length) $("cards").textContent = "Files that the agent makes in this task appear here.";
}
async function preview(name, url) {
  const box = $("preview"), note = box.querySelector("p"), frame = box.querySelector("iframe");
  box.querySelector("h2").textContent = visible(name); box.querySelector("a").href = url; box.dataset.url = url;
  note.textContent = "Preparing the preview…"; note.hidden = false; frame.hidden = true; box.showModal();
  let problem = "";
  try { const reply = await fetch(url + "&preview=1"); if (!reply.ok) problem = (await reply.json()).error; }
  catch { problem = `${NAME} does not answer.`; }
  if (!box.open || box.dataset.url !== url) return;
  if (problem) { note.textContent = `No preview: ${problem} You can still download the file.`; return; }
  frame.src = url + "&preview=1"; frame.hidden = false; note.hidden = true;
}
$("preview").querySelector("button").onclick = () => $("preview").close();
$("preview").onclose = () => { $("preview").querySelector("iframe").src = "about:blank"; };

function openTask(id) {
  if (thread !== id || !stream) { drafts.set(thread, $("text").value); $("text").value = drafts.get(id) || ""; }
  thread = id; parts = new Map(); fileKey = ""; starting = "";
  stream?.close();
  $("parts").replaceChildren(); $("empty-task").hidden = !!id; complain(); following = true;
  history.replaceState(null, "", linkTo("/desk", {agent, thread: id}));
  for (const b of $("threads").querySelectorAll("[aria-current]")) b.removeAttribute("aria-current");
  draw();
  stream = new EventSource(linkTo("/stream", {agent, thread: id}));
  // After a dropped connection the server sends the whole task again.
  stream.onopen = () => { if (!online) { parts = new Map(); $("parts").replaceChildren(); } online = true; draw(); };
  stream.onerror = () => { online = false; draw(); };
  // Whatever a record holds, the page keeps working: a part that cannot be drawn is reported, and the next one is still read.
  for (const [kind, use] of Object.entries({threads: onThreads, part: onPart, live: onLive, vm: onVm})) stream.addEventListener(kind, e => {
    try { use(JSON.parse(e.data)); } catch (error) { console.error(error); complain(`A part of this page could not be drawn (${kind}). The buttons still work.`); try { draw(); } catch { /* Shown above. */ } }
  });
}

// Follow new content until the reader scrolls up.
let following = true, lastTop = 0;
log.onscroll = () => {
  if (log.scrollHeight - log.scrollTop - log.clientHeight < 60) following = true; else if (log.scrollTop < lastTop) following = false;
  lastTop = log.scrollTop;
};
const growth = new ResizeObserver(() => { if (following && thread) log.scrollTop = log.scrollHeight; });
[$("parts"), $("now"), log].forEach(x => growth.observe(x));

async function send(words) {
  const from = thread, fresh = !last() || last().ended, mode = chosenMode;
  if (!words || !flow().canSend || sending) return;
  let first;
  if (fresh) {
    // Starting takes a few seconds, so show the request at once.
    starting = words; $("empty-task").hidden = true;
    first = el("article", {}, entry("you", "You", said(words))); $("parts").append(first);
  }
  $("text").value = ""; following = true;
  const request = act("/send", {text: words, thread: from || null, mode}), clear = () => first?.remove();
  if (first && from) { const seen = new MutationObserver(() => { if ($("parts").lastElementChild !== first) { clear(); seen.disconnect(); } }); seen.observe($("parts"), {childList: true}); }
  const done = await request;
  if (thread !== from) { if (!done) drafts.set(from, words); return; }
  if (!done) { clear(); starting = ""; $("empty-task").hidden = !!from || parts.size > 0; if (!$("text").value) $("text").value = words; return draw(); }
  expected = done.thread;
  if (done.thread !== from) { drafts.delete(from); openTask(done.thread); starting = parts.size ? "" : words; draw(); }
}
$("compose").onsubmit = e => { e.preventDefault(); send($("text").value.trim()); };
$("text").oninput = () => { complain(); draw(); };
$("text").onkeydown = e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send($("text").value.trim()); } };
$("stop").onclick = () => act("/stop", {task: last().id});
$("resume").onclick = () => act("/resume", {task: last().id});
$("mode").onchange = () => { const task = last(), mode = $("mode").value; if (task && !task.ended) act("/mode", {task: task.id, mode}); else chosenMode = mode; };
let undo = [];
async function clearTasks(ids, words) {
  if (!await act("/clear", {threads: ids})) return;
  undo = ids; $("cleared").querySelector("span").textContent = words; $("cleared").hidden = false;
  ids.forEach(id => drafts.delete(id));
  if (ids.includes(thread)) { $("text").value = ""; openTask(""); }
}
$("clear").onclick = () => clearTasks([thread], "Taken off the list.");
$("clear-all").onclick = () => { const ids = threads.filter(t => t.ended).map(t => t.id); clearTasks(ids, `${ids.length} tasks taken off the list.`); };
$("cleared").querySelector("button").onclick = async () => {
  if (!await act("/restore", {threads: undo})) return;
  $("cleared").hidden = true;
  if (undo.length === 1 && !thread) { expected = undo[0]; openTask(undo[0]); }
};
$("other").querySelector("button").onclick = () => openTask(flow().other.id);
$("new").onclick = () => { $("tasks").open = false; openTask(""); $("text").focus(); };
document.addEventListener("keydown", e => { if (e.key === "Escape") $("tasks").open = false; });
document.addEventListener("click", e => { if (!$("tasks").contains(e.target)) $("tasks").open = false; });
$("marks").onchange = () => { call("/marks", {agent, on: $("marks").checked}).catch(error => { $("caption").textContent = error.message; }); if (!$("marks").checked) $("all").replaceChildren(); };
// A new frame, because setting the same address again does not reload it.
$("redraw").onclick = () => $("desktop").replaceWith($("desktop").cloneNode());
call("/config").then(c => {
  if (!c.agents.length) { location.href = "/settings"; return; }
  if (!c.agents.includes(agent)) agent = c.agents[0];
  $("agents").replaceChildren(...c.agents.map(value => el("option", {value, textContent: value})));
  $("agents").value = agent; $("agents").hidden = c.agents.length < 2;
  $("model").textContent = c.agents.length < 2 ? `${agent} · ${c.label}` : c.label; chosenMode = c.mode; openTask(thread);
  $("ideas").append(...c.ideas.map(i => el("button", {type: "button", textContent: i, onclick: () => { $("text").value = i; $("text").focus(); draw(); }})));
}).catch(error => { complain(error.message); });
$("agents").onchange = () => { location.href = linkTo("/desk", {agent: $("agents").value}); };
