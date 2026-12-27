"use strict";
// One run, step by step: what the agent did, what it sent, what came back, who answered its questions, and the picture of the desktop.
const asked = new URLSearchParams(location.search), agent = asked.get("agent") || "", task = asked.get("task") || "";
const STEP_MS = 2200, LANES = Object.keys(KINDS);
let run = null, at = 0, before = false, timer = 0;

const pictureUrl = p => p && linkTo("/shot", {agent, ...(p.path ? {path: p.path} : {task, seq: String(p.shot)})});

function name(f) {
  if (f.kind === "action") return describe(f.tool, f.args, f.label);
  if (f.kind === "plan") return `Made a plan with ${plural(f.steps.length, "step")}`;
  if (f.kind === "person") return f.who && f.who !== "person" ? decided({who: f.who, answer: "message"}) : `You: ${short(visible(f.text, false), 90)}`;
  if (f.kind === "decision") return decided(f);
  if (f.kind === "model") { const thrown = f.tries.filter(t => !t.kept).length; return thrown ? `Asked the model again: ${plural(thrown, "reply", "replies")} thrown away` : "A reply of the model was changed before NOCA got it"; }
  if (f.kind === "problem") return "Problem: " + visible(f.text, false).replaceAll("_", " ");
  return "Last words";
}

const failedStep = f => !!f.problem || f.kind === "problem";
const kindIn = f => f.kind === "action" ? kindOf(f.tool) : "";
// Only what the filter shows. The number of a step stays the same.
let only = "", sought = "", step = asked.get("step") || "";
const matches = f => (!only || (only === "failed" ? failedStep(f) : kindIn(f) === only)) && (!sought || f.hay.includes(sought)) && (!step || f.step === step);
const near = way => { for (let n = at + way; n >= 0 && n < run.frames.length; n += way) if (matches(run.frames[n])) return n; return -1; };

function filter() {
  const count = run.frames.filter(matches).length, all = !only && !sought && !step;
  $("list").querySelectorAll("li").forEach((li, n) => { li.hidden = !matches(run.frames[n]); });
  $("track").querySelectorAll("i").forEach(i => i.classList.toggle("gone", !matches(run.frames[i.dataset.n])));
  $("kinds").querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", b.dataset.kind === (step ? "step" : only)));
  $("found").hidden = all; $("found").textContent = count ? `${count} of ${run.frames.length} shown${step ? ", from one step of the plan" : ""}` : "Nothing matches.";
  if (count && !matches(run.frames[at])) go(run.frames.findIndex(matches)); else draw();
}

// When each action ran, with one lane for each kind of work. The space between them is the model thinking, or waiting for a person.
function drawTrack() {
  const timed = run.frames.map((f, n) => ({f, n, start: Date.parse(f.time)})).filter(x => x.f.kind === "action" && x.start), begin = Date.parse(run.start), all = run.seconds;
  if (!timed.length || !begin || !all) { $("track").hidden = true; return; }
  const lanes = LANES.map((k, n) => { const lane = el("div", {className: "lane"}, el("small", {textContent: KINDS[k]})); lane.style.top = n * 16 + "px"; return lane; });
  for (const {f, n, start} of timed) {
    const i = el("i", {className: failedStep(f) ? "failed" : "", title: name(f), onclick: () => { stop(); go(n); }});
    i.dataset.n = n; i.style.left = `${Math.min(99, (start - begin) / all / 10)}%`; i.style.width = `${(f.seconds || 0) / all * 100}%`;
    lanes[LANES.indexOf(kindIn(f))].append(i);
  }
  $("track").append(...lanes);
  const acting = timed.reduce((sum, x) => sum + (x.f.seconds || 0), 0);
  $("spent").textContent = `${Math.round(acting)} s of ${Math.round(all)} s were spent on actions. The rest is the model thinking, or waiting for you. A hollow bar is an action that failed.`;
}

function go(n, keep = false) {
  if (!run?.frames.length) return;
  at = Math.max(0, Math.min(run.frames.length - 1, n));
  if (!keep) before = false;
  draw();
}

function draw() {
  const f = run.frames[at];
  $("list").querySelectorAll("button").forEach((b, n) => { if (n === at) { b.setAttribute("aria-current", "step"); b.scrollIntoView({block: "nearest"}); } else b.removeAttribute("aria-current"); });
  $("track").querySelectorAll("i").forEach(i => i.classList.toggle("here", Number(i.dataset.n) === at));
  history.replaceState(null, "", linkTo("/replay", {agent, task, step, call: f.call || ""}));
  $("seek").value = at; $("count").textContent = `${at + 1} of ${run.frames.length}`;
  $("prev").disabled = near(-1) < 0; $("next").disabled = near(1) < 0;
  const both = f.kind === "action" && f.before && f.after && pictureUrl(f.before) !== pictureUrl(f.after);
  $("side").disabled = !both; $("side").textContent = before ? "Show after" : "Show before"; $("side").setAttribute("aria-pressed", before);
  const picture = before && both ? f.before : f.after || f.before, url = pictureUrl(picture);
  $("shot").hidden = !url; $("none").hidden = !!url;
  $("none").textContent = `No picture of this moment. Runs from before ${NAME} only have the pictures the agent took itself.`;
  if (url && $("shot").getAttribute("src") !== url) $("shot").src = url;
  $("shot").alt = url ? `Desktop ${before && both ? "before" : "after"}: ${name(f)}` : "";
  const box = f.box, target = $("target");
  target.toggleAttribute("hidden", !box || !url || !(before || !f.after));
  if (box) {
    const pad = box.width ? 4 : 26, place = {x: box.x - pad, y: box.y - pad, width: (box.width || 0) + 2 * pad, height: (box.height || 0) + 2 * pad, rx: box.width ? 4 : 26};
    for (const r of target.children) for (const [k, v] of Object.entries(place)) r.setAttribute(k, v);
  }
  // A frame that cannot be drawn is shown as plain text, and the other frames still open.
  try { detail(f, !f.after && f.kind === "action" && url); }
  catch (error) { console.error(error); $("detail").replaceChildren(el("h2", {textContent: "This step could not be drawn"}), el("p", {className: "dim", textContent: "This is what its record holds:"}), el("pre", {}, shown(JSON.stringify({...f, hay: undefined}, null, 1), false))); }
}

const pre = (value, strict = true) => el("pre", {}, shown(value, strict));
function detail(f, old) {
  const rows = [el("h2", {textContent: (f.number ? `${f.number}. ` : "") + name(f)})], small = [clock(f.time), f.seconds != null ? `${f.seconds} s` : "", f.about && `Step of the plan: ${visible(f.about, false)}`].filter(Boolean).join(" · ");
  if (small) rows.push(el("small", {textContent: small}));
  if (old) rows.push(el("small", {textContent: "There is no picture after this action. This is the last one before it."}));
  if (f.problem && f.kind === "action") rows.push(el("p", {className: "bad", textContent: `It did not work: ${visible(f.problem, false)}`}));
  else if (f.kind === "action" && !f.done) rows.push(el("p", {className: "bad", textContent: "The records do not say how this ended."}));
  for (const w of f.words || []) rows.push(el("p", {className: "words " + w.kind}, shown(w.text, false)));
  if (f.kind === "plan") rows.push(el("ol", {}, ...f.steps.map(s => el("li", {}, shown(s.text, false)))));
  if (f.kind === "person") rows.push(el("p", {className: "words"}, shown(f.text, false)));
  if (f.kind === "decision") {
    rows.push(el("p", {className: "words", textContent: f.who === "person" ? "A person pressed the button on this computer." : "No person answered this. The program answered it by the rule above."}));
    if (f.text) rows.push(el("h3", {textContent: "The words that were sent"}), pre(f.text, false));
    rows.push(el("h3", {textContent: "Which question"}), pre(`request ${f.request}\nfingerprint ${f.fingerprint}`, false), el("p", {className: "dim", textContent: "The fingerprint is the SHA-256 of the request's id and everything it would do. The same answer cannot be used for another question."}));
  }
  if (f.kind === "model") {
    rows.push(el("p", {className: "dim", textContent: `NOCA sent ${f.sent.bytes ?? "?"} bytes in ${f.sent.messages ?? "?"} messages. Its SHA-256 is ${f.sent.sha256 || "unknown"}; the request itself is in NOCA's own records.`}));
    f.tries.forEach((t, n) => rows.push(el("div", {className: "tried"}, el("h3", {textContent: `Reply ${n + 1}: ${t.kept ? "passed on to NOCA" : "thrown away"}${t.problem ? ` (${visible(t.problem, false)})` : ""}`}), pre(t.reply, false))));
    if (f.changed.length) rows.push(el("h3", {textContent: "What was changed in the reply that was passed on"}), el("ul", {}, ...f.changed.map(c => el("li", {}, shown(c, false)))));
    if (f.added) rows.push(el("h3", {textContent: `What ${NAME} added to NOCA's request`}), pre(f.added, false));
  }
  if (f.kind === "action") {
    const all = given(f.args), args = Object.keys(all).every(k => ["command", "shell_command", "timeout", "encoding"].includes(k)) && typeof all.shell_command === "string" && all.shell_command || JSON.stringify(all, null, 1);
    rows.push(el("h3", {textContent: "What it sent"}), pre(args));
    if (f.text) rows.push(el("h3", {textContent: "What came back"}), pre(plainResult(f.text), false));
  }
  $("detail").replaceChildren(...rows);
}
// A command's output says more than the record around it.
function plainResult(value) {
  try { const r = JSON.parse(value), out = r.output ?? r.stdout ?? (typeof r.result === "string" ? r.result : null); if (typeof out === "string") return [out, r.stderr || r.error].filter(x => typeof x === "string" && x).join("\n") || "(no output)"; } catch { /* Cut off, or not JSON. */ }
  return value;
}

function drawClaims() {
  const c = run.check, box = $("claims");
  if (!run.ended) return box.replaceChildren(el("h2", {textContent: "What it claims"}), el("p", {className: "dim", textContent: "This run has not ended. Its claims can be checked when it has."}));
  const rows = [el("h2", {textContent: "What it claims"})];
  if (run.final) rows.push(el("p", {className: "said"}, shown(run.final, false)));
  if (c?.problem) { rows.push(el("p", {className: "sum", textContent: c.problem}), el("p", {className: "dim", textContent: "Nothing it claims counts as backed by evidence."})); return box.replaceChildren(...rows); }
  if (!c || !c.claims.length) {
    rows.push(el("p", {className: "dim", textContent: run.status === "succeeded" ? "It did not list anything that can be checked." : "It did not finish, so there is no claim to check."}));
    return box.replaceChildren(...rows);
  }
  const sum = verdict(c.counts);
  rows.splice(1, 0, el("p", {className: "sum " + sum.kind, textContent: sum.text + "."}));
  if (c.failed_calls) rows.push(el("p", {className: "dim", textContent: `${c.failed_calls} of ${c.calls} actions failed on the way.`}));
  for (const q of c.claims) rows.push(el("article", {className: "claim " + q.verdict}, mark(VERDICT_STATE[q.verdict], VERDICTS[q.verdict]), el("p", {}, shown(q.text, false)),
    el("ul", {}, ...q.notes.map(n => {
      const where = n.seq == null ? -1 : run.frames.findIndex(f => f.end === n.seq);
      return el("li", {className: n.verdict}, shown(n.text + " ", false), ...(where < 0 ? [] : [el("button", {type: "button", className: "jump", textContent: `Step ${run.frames[where].number}`, onclick: () => { stop(); go(where); }})]));
    }))));
  const files = c.files.filter(f => f.exists);
  if (files.length) rows.push(el("h3", {textContent: "Files in the VM"}), ...files.map(f => el("details", {}, el("summary", {textContent: `${visible(f.path)} (${f.folder ? "folder" : f.size + " bytes"})`}),
    pre(f.folder ? "A folder." : f.start ?? "Not a text file.", false))));
  const again = el("button", {type: "button", textContent: c.looked ? "Look at the files again" : "Look at the files in the VM", onclick: async () => {
    again.disabled = true; again.textContent = "Looking…";
    try { run.check = (await call("/check", {agent, task})).check; drawClaims(); } catch (error) { again.textContent = "Look again"; again.disabled = false; problem.textContent = error.message; }
  }}), problem = el("p", {className: "bad", role: "alert"});
  rows.push(el("p", {className: "dim", textContent: c.looked ? `Files were looked at on ${new Date(c.looked * 1000).toLocaleString([], {dateStyle: "medium", timeStyle: "short"})}.` : "The files in the VM have not been looked at yet."}), again, problem,
    el("p", {className: "dim", textContent: "No model is asked. “Backed” means the evidence is real, it worked, and the values match. It does not prove that the work is right."}));
  box.replaceChildren(...rows);
}

function stop() { clearInterval(timer); timer = 0; $("play").textContent = "Play"; }
$("play").onclick = () => {
  if (timer) return stop();
  if (near(1) < 0) go(run.frames.findIndex(matches));
  $("play").textContent = "Pause";
  timer = setInterval(() => { const n = near(1); if (n < 0) stop(); else go(n); }, STEP_MS);
};
const move = way => { stop(); const n = run ? near(way) : -1; if (n >= 0) go(n); };
$("prev").onclick = () => move(-1);
$("next").onclick = () => move(1);
$("find").oninput = () => { stop(); sought = $("find").value.trim().toLowerCase(); if (run?.frames.length) filter(); };
$("seek").oninput = () => { stop(); go(Number($("seek").value)); };
$("side").onclick = () => { stop(); before = !before; draw(); };
document.addEventListener("keydown", e => {
  if (e.target.matches("input, textarea, select") || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === "ArrowRight") move(1); else if (e.key === "ArrowLeft") move(-1); else if (e.key === "/") { e.preventDefault(); $("find").focus(); }
});
$("shot").onload = () => { const i = $("shot"); $("overlay").setAttribute("viewBox", `0 0 ${i.naturalWidth} ${i.naturalHeight}`); $("stage").style.aspectRatio = `${i.naturalWidth} / ${i.naturalHeight}`; };
$("shot").onerror = () => { if ($("shot").hidden) return; $("shot").hidden = true; $("none").hidden = false; $("none").textContent = "This picture is not here any more."; };
let sure = 0;
$("delete").onclick = async () => {
  if (Date.now() - sure > 5000) { sure = Date.now(); $("delete").textContent = "Delete for good?"; setTimeout(() => { $("delete").textContent = "Delete recording"; }, 5000); return; }
  try { await call("/delete", {agent, task}); location.href = linkTo("/desk", {agent}); } catch (error) { $("note").textContent = error.message; }
};
$("back").href = linkTo("/desk", {agent, thread: task.replace(/\.\d+$/, "")});

call(linkTo("/replay.json", {agent, task})).then(data => {
  run = data;
  // The numbers of the steps come from the server, so that every view and every later reviewer means the same step.
  for (const f of run.frames) {
    try { f.hay = [name(f), f.about, f.problem, f.text, JSON.stringify(f.args || ""), ...(f.words || []).map(w => w.text), ...(f.steps || []).map(s => s.text)].join("\n").toLowerCase(); }
    catch { f.hay = ""; }
  }
  $("save").href = linkTo("/replay.json", {agent, task}); $("save").download = `dw-noca-${task}.json`;
  const amounts = [["", "All", run.frames.length], ...Object.entries(KINDS).map(([k, words]) => [k, words, run.frames.filter(f => kindIn(f) === k).length]), ["failed", "Problems", run.frames.filter(failedStep).length]];
  $("kinds").append(...amounts.filter(([k, , n]) => !k || n).map(([k, words, n]) => {
    const b = el("button", {type: "button", textContent: `${words} ${n}`, onclick: () => { stop(); only = k; step = ""; filter(); }});
    b.dataset.kind = k; b.setAttribute("aria-pressed", !k); return b;
  }));
  if (step) { const b = el("button", {type: "button", textContent: "One step of the plan", onclick: () => { stop(); step = ""; b.remove(); filter(); }}); b.dataset.kind = "step"; $("kinds").append(b); }
  drawTrack();
  $("title").textContent = $("title").title = visible(run.query, false); document.title = `${short(run.query, 50)} · Replay · ${NAME}`;
  $("note").textContent = [STATUS[run.status] || run.status, run.seconds != null && `${Math.round(run.seconds)} s`, run.problems && `${run.problems} failed ${run.problems === 1 ? "action" : "actions"}`, run.recording_stopped].filter(Boolean).join(" · ");
  $("list").append(...run.frames.map((f, n) => {
    let words; try { words = name(f); } catch { words = "A step that could not be drawn"; }
    return el("li", {}, el("button", {type: "button", className: (failedStep(f) ? "failed " : "") + (f.kind === "action" ? "" : "quiet-row"), onclick: () => { stop(); go(n); }},
      el("span", {className: "n" + (f.number ? " num" : ""), textContent: f.number || "·"}), el("span", {textContent: words}), el("small", {textContent: f.problem ? "Failed" : clock(f.time)})));
  }));
  $("seek").max = Math.max(0, run.frames.length - 1);
  if (run.request) { $("asked").hidden = false; $("asked").querySelector("pre").append(shown(run.request, false)); }
  drawClaims();
  const wanted = asked.get("call"), first = wanted ? run.frames.findIndex(f => f.call === wanted) : step ? run.frames.findIndex(matches) : 0;
  if (run.frames.length) { go(Math.max(0, first)); if (step) filter(); } else { $("none").hidden = false; $("shot").hidden = true; $("none").textContent = "Nothing was recorded for this run."; $("play").disabled = true; }
}).catch(error => { $("title").textContent = "This run cannot be shown"; $("note").textContent = error.message; });
