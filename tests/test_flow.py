# Changed from noca-ui by jpliem (https://github.com/jpliem/noca-ui, Apache-2.0). See NOTICE.
"""Every button of the pages in a real browser, with a pretend NOCA behind it. Needs Playwright and Chrome. Without them it is skipped on a person's computer, and fails in CI."""
import base64
import json
import os
import re
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

if os.environ.get("CI"):
    import playwright.sync_api as playwright  # In CI a missing browser is a failure, not a reason to skip.
else:
    playwright = pytest.importorskip("playwright.sync_api")
from deskwitness import server  # noqa: E402
from deskwitness.desks import Desk, Desks  # noqa: E402
from deskwitness.model import red_square  # noqa: E402
from deskwitness.settings import STORE, DeskSettings  # noqa: E402

expect = playwright.expect
SHOTS = os.environ.get("DESKWITNESS_SHOTS")  # A folder for pictures of each state.
PICTURE = base64.b64decode(red_square().split(",")[1])
CLICK = {"tool": "browser", "call_id": "c1", "args": {"command": "click", "index": 3}}


class PretendNoca:
    """Keeps tasks the way NOCA does. `after` says what a task does when it starts or continues."""

    def __init__(self, desk: Desk) -> None:
        self.desk, self.records, self.tasks, self.asks, self.calls = desk, desk.records, {}, {}, []
        self.after, self.refuse, self.gate, self.seq, self.asked = [], "", threading.Event(), 0, 0
        self.gate.set()
        self.publish()
        self.records.apply({"type": "ready"})

    def publish(self) -> None:
        self.records.apply({"type": "tasks", "tasks": [[i, q, s, self.seq, (f if f.startswith("{") else json.dumps({"conclusion": f})) if f else None] for i, (q, s, f) in self.tasks.items()],
                            "asks": [[t, r, json.dumps(p)] for t, (r, p) in self.asks.items()]})

    def set(self, task: str, status: str, ask: dict | None = None, final: str = "", model: list | None = None) -> None:
        """`model` is what the model's reply asked for, as the model tap saw it. Without it, the reply asked for just what the question says."""
        self.tasks[task] = (self.tasks[task][0], status, final)
        self.asks.pop(task, None)
        if ask:
            self.asked += 1
            if ask.get("approvals") or model is not None:
                calls = ask.get("approvals", []) if model is None else model
                self.desk.chat.hear([{"name": c.get("tool"), "args": json.dumps(c.get("args"))} for c in calls if isinstance(c, dict)])
            self.asks[task] = (("recovery-" if str(ask.get("question", "")).startswith("Recovery required") else "request-") + str(self.asked), ask)
        self.publish()

    def event(self, task: str, kind: str, **data) -> None:
        self.seq += 1
        self.records.apply({"type": "event", "task": task, "seq": self.seq, "kind": kind, "data": data})

    def says(self, task: str, *parts: dict) -> None:
        self.event(task, "audit", event="model_response", response={"parts": list(parts)})

    def __call__(self, command: str, *args: str) -> None:
        self.calls.append(command)
        self.gate.wait(10)
        if self.refuse:
            raise RuntimeError(self.refuse)
        options = dict(zip(args[::2], args[1::2]))
        task = options["--task-id"]
        if command == "start":
            if task not in self.tasks:
                self.tasks[task] = (options["--query"], "running", "")
            self.set(task, **(self.after.pop(0) if self.after else {"status": "running"}))
        elif command == "respond":
            request, payload = self.asks.pop(task)
            assert request == options["--request-id"]
            words = {"answer": options["--message"]} if "--message" in options else {"decision": options["--decision"]}
            self.event(task, "person", request_id=request, **payload, **words)
            self.publish()
        elif command == "inject":
            self.event(task, "person", message=options["--message"])
        elif command == "stop" and self.tasks[task][1] != "running":
            self.set(task, "stopped")


@pytest.fixture(scope="module")
def chrome():
    with playwright.sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="chrome")
        except playwright.Error as error:
            if os.environ.get("CI"):
                raise
            pytest.skip(f"Chrome does not start: {error}")
        yield browser
        browser.close()


def make_desk(folder, name: str) -> Desk:
    """A real desk with a pretend NOCA and VM behind it."""
    STORE.save_permissions(name, {})
    STORE.save_cleared(name, frozenset())
    desk = Desk(DeskSettings(sandbox=name, vm="vm", desktop_url="http://localhost:1"), folder)
    desk.vm._set(connected=True)
    desk.vm.list_files = lambda _: [{"name": "Plan.docx", "size": 24000, "time": time.time()}]
    desk.vm.look = lambda paths: {"at": time.time(), "offset": 0, "files": {p: {"exists": False} for p in paths}}
    desk.vm.shoot = lambda use: use(PICTURE, {"box": {"x": 100, "y": 200, "width": 80, "height": 30, "inside": True}, "mouse": None, "screen": [1920, 1080]})
    desk.chat.noca = PretendNoca(desk)
    for work in (desk.chat.watch, desk._watch_ends):
        threading.Thread(target=work, daemon=True).start()
    return desk


@pytest.fixture
def ui(chrome, monkeypatch, request, tmp_path):
    desk = make_desk(tmp_path, "agent")
    noca, desks, site = desk.chat.noca, Desks(), server.serve(0, server.Handler)
    desks.all = {"agent": desk}
    for name, value in {"DESKS": desks, "PORT": site.server_port, "ORIGIN": f"http://127.0.0.1:{site.server_port}"}.items():
        monkeypatch.setattr(server, name, value)
    monkeypatch.setattr(STORE, "now", replace(STORE.now, desks=(desk.settings,)))
    threading.Thread(target=site.serve_forever, daemon=True).start()
    page = chrome.new_page(viewport={"width": 1440, "height": 860})
    problems: list[str] = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(server.link())  # The one-time link signs this browser in and lands on the canvas.
    expect(page.locator(".node.agent")).to_have_count(1)
    page.goto(f"{server.ORIGIN}/desk?agent=agent")
    expect(page.locator("#ideas button").first).to_be_visible()
    yield page, noca
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/{re.sub('[^a-z_]', '', request.node.name)}.png")
    noca.gate.set()
    page.close()
    site.shutdown()
    assert problems == []


def write(page, text: str) -> None:
    page.fill("#text", text)
    page.click("#send")


def button(page, name: str):
    return page.get_by_role("button", name=name, exact=True)


def new_task(page) -> None:
    page.click("#tasks summary")
    button(page, "New task").click()


def approve(page) -> None:
    """The card's end must have been on screen before Approve works."""
    page.locator("#ask .end").scroll_into_view_if_needed()
    expect(button(page, "Approve")).to_be_enabled()
    button(page, "Approve").click()


SAID = ".entry.you p"  # What the person wrote, in the log.


def begin(page, noca, **first) -> str:
    noca.after = [first or {"status": "running"}]
    write(page, "Plan a trip")
    expect(page).to_have_url(re.compile("thread="))
    return next(reversed(noca.tasks))


def test_send_needs_text_and_shows_the_message_at_once(ui):
    page, noca = ui
    expect(page.locator("#send")).to_be_disabled()
    button(page, page.locator("#ideas button").first.inner_text()).click()
    expect(page.locator("#send")).to_be_enabled()
    noca.gate.clear()
    write(page, "Plan a trip")
    expect(page.locator(SAID)).to_have_text("Plan a trip")
    expect(page.locator("#state")).to_have_text("Starting…")
    expect(page.locator("#send")).to_be_disabled()
    noca.gate.set()
    expect(page.locator("#state")).to_have_text("Working")
    expect(page.locator(SAID)).to_have_count(1)
    expect(page.locator("#title")).to_have_text("Plan a trip")


def test_a_failed_start_gives_the_text_back(ui):
    page, noca = ui
    noca.refuse = "exit status 124"
    write(page, "Plan a trip")
    expect(page.locator("#problem")).to_have_text("NOCA took too long to answer. Try again in a moment.")
    expect(page.locator("#text")).to_have_value("Plan a trip")
    expect(page.locator(SAID)).to_have_count(0)
    expect(page.locator("#empty-task")).to_be_visible()
    expect(page.locator("#send")).to_be_enabled()


def test_approve_and_deny(ui):
    page, noca = ui
    task = begin(page, noca, status="awaiting_input", ask={"approvals": [CLICK]})
    expect(page.locator("#state")).to_have_text("Waits for your approval")
    noca.gate.clear()
    approve(page)
    expect(page.locator("#state")).to_have_text("Continuing…")
    expect(page.locator("#ask")).to_be_hidden()
    expect(page.locator("#resume")).to_be_hidden()
    noca.gate.set()
    expect(page.locator("#state")).to_have_text("Working")
    noca.set(task, "awaiting_input", {"approvals": [CLICK]})
    expect(page.locator("#ask")).to_contain_text("the page changed before it could start")
    button(page, "Deny").click()
    expect(page.locator("#parts")).to_contain_text("Approved by you")
    expect(page.locator("#parts")).to_contain_text("Denied by you")
    expect(page.locator("#state")).to_have_text("Working")


def test_approve_everything_from_now_on(ui):
    page, noca = ui
    task = begin(page, noca, status="awaiting_input", ask={"approvals": [CLICK]})
    page.locator("#ask .end").scroll_into_view_if_needed()
    button(page, "Approve everything from now on").click()
    expect(page.locator("#state")).to_have_text("Working")
    expect(page.locator("#mode")).to_have_value("none")
    noca.set(task, "awaiting_input", {"approvals": [{**CLICK, "call_id": "c2"}]})
    expect(page.locator("#state")).to_have_text("Working")
    expect(page.locator("#parts")).to_contain_text("Approved automatically, because the permission was “Never ask”")
    page.select_option("#mode", "all")
    expect(page.locator("#mode")).to_be_enabled()
    noca.set(task, "awaiting_input", {"approvals": [{**CLICK, "call_id": "c3"}]})
    expect(button(page, "Approve")).to_be_visible()


def test_never_ask_is_fixed_while_the_task_runs(ui):
    page, noca = ui
    page.select_option("#mode", "none")
    begin(page, noca)
    expect(page.locator("#mode")).to_have_value("none")
    expect(page.locator("#mode")).to_be_disabled()


def test_an_interruption_is_explained_and_goes_on_after_one_click(ui):
    page, noca = ui
    moved = {"question": "Recovery required (target_changed). Interrupted steps: s."}
    begin(page, noca, status="awaiting_input", ask={"question": "Recovery required (unresolved_action). Interrupted steps: s."})
    expect(page.locator("#ask")).to_contain_text("does not know whether that worked")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/interrupted.png")
    noca.after = [{"status": "awaiting_input", "ask": moved}, {"status": "awaiting_input", "ask": moved}, {"status": "running"}]
    button(page, "Look again and continue").click()
    expect(page.locator("#state")).to_have_text("Working")
    assert noca.calls.count("respond") == 3
    expect(page.locator(SAID)).to_have_count(2)  # The request, and the one answer the person gave.
    expect(page.locator(".entry.decided")).to_have_count(2)  # The two that were sent again are marked as automatic.
    expect(page.locator(".entry.decided").first).to_contain_text("sent again automatically")


def test_a_question_is_answered_in_the_message_box(ui):
    page, noca = ui
    begin(page, noca, status="awaiting_input", ask={"question": "Which city?"})
    expect(page.locator("#ask")).to_contain_text("Which city?")
    expect(page.locator("#send")).to_have_text("Answer")
    write(page, "Kuala Lumpur")
    expect(page.locator("#state")).to_have_text("Working")
    expect(page.locator(SAID).last).to_have_text("Kuala Lumpur")
    assert "inject" not in noca.calls


def test_correct_stop_and_try_again(ui):
    page, noca = ui
    task = begin(page, noca)
    write(page, "Make it cheaper")
    expect(page.locator(SAID).last).to_have_text("Make it cheaper")
    expect(page.locator("#problem")).to_be_hidden()
    page.click("#stop")
    expect(page.locator("#state")).to_have_text("Stopping after this step…")
    expect(page.locator("#stop")).to_be_hidden()
    noca.set(task, "stopped")
    expect(page.locator(".final")).to_contain_text("You stopped this task")
    button(page, "Try again").click()
    expect(page.locator("#state")).to_have_text("Working")
    expect(page.locator(".again")).to_be_hidden()
    expect(page.locator(SAID)).to_have_count(3)
    assert list(noca.tasks) == [task, task + ".2"]


@pytest.mark.parametrize("status", ["paused", "interrupted", "awaiting_input"])
def test_a_task_that_does_not_run_can_continue(ui, status):
    page, noca = ui
    begin(page, noca, status=status)
    page.click("#resume")
    expect(page.locator("#state")).to_have_text("Working")
    expect(page.locator("#resume")).to_be_hidden()


def test_planning_cannot_be_corrected_but_can_be_stopped(ui):
    page, noca = ui
    begin(page, noca, status="planning")
    expect(page.locator("#hint")).to_have_text("You can write to it in a moment.")
    page.fill("#text", "more")
    expect(page.locator("#send")).to_be_disabled()
    expect(page.locator("#stop")).to_be_enabled()


def test_another_task_that_has_not_ended_blocks_and_can_be_opened(ui):
    page, noca = ui
    begin(page, noca, status="awaiting_input", ask={"approvals": [CLICK]})
    page.fill("#text", "draft for this task")
    new_task(page)
    expect(page.locator("#text")).to_have_value("")
    page.fill("#text", "Something else")
    expect(page.locator("#other")).to_contain_text("“Plan a trip” waits for you")
    expect(page.locator("#send")).to_be_disabled()
    button(page, "Open it").click()
    expect(button(page, "Deny")).to_be_visible()
    expect(page.locator("#text")).to_have_value("draft for this task")
    page.click("#stop")
    new_task(page)
    expect(page.locator("#text")).to_have_value("Something else")
    expect(page.locator("#send")).to_be_enabled()


def test_a_failed_answer_can_be_tried_again(ui):
    page, noca = ui
    begin(page, noca, status="awaiting_input", ask={"approvals": [CLICK]})
    noca.refuse = "control_pending"
    approve(page)
    expect(page.locator("#problem")).to_contain_text("has not read your last message")
    noca.refuse = ""
    approve(page)
    expect(page.locator("#state")).to_have_text("Working")
    expect(page.locator("#problem")).to_be_hidden()


def test_files_finish_and_go_on(ui, monkeypatch):
    page, noca = ui
    task = begin(page, noca)
    noca.says(task, {"part_kind": "thinking", "content": "I should compare a few hotels. " * 20},
              {"part_kind": "tool-call", "tool_name": "browser", "args": {"command": "navigate", "url": "https://example.com"}})
    noca.event(task, "audit", event="tool_finished", tool="browser", result="Opened")
    noca.set(task, "succeeded", final="The plan is in Plan.docx.")
    expect(page.locator(".final")).to_contain_text("Finished")
    page.locator("details.thinking summary").click()
    expect(page.locator("details.thinking .inside p")).to_be_visible()

    def fail(*_):
        raise RuntimeError("the file is damaged.")
    monkeypatch.setattr(noca.desk.vm, "preview_pdf", fail)
    button(page, "Preview").click()
    expect(page.locator("#preview")).to_contain_text("No preview: the file is damaged.")
    button(page, "Close").click()
    expect(page.locator("#preview")).to_be_hidden()
    write(page, "Add a day")
    expect(page.locator("#state")).to_have_text("Working")
    assert list(noca.tasks)[-1] == task + ".2"


def test_take_one_task_or_all_ended_tasks_off_the_list_and_undo(ui):
    page, noca = ui
    for name in ("a", "b", "c"):
        noca.tasks[name] = (f"Task {name}", "succeeded", "Done")
    noca.tasks["d"] = ("Task d", "running", "")
    noca.publish()
    tasks, menu = page.locator("#threads button"), page.locator("#tasks summary")
    expect(tasks).to_have_count(4)
    menu.click()
    tasks.filter(has_text="Task d").click()
    expect(page.locator("#stop")).to_be_visible()
    menu.click()
    expect(page.locator("#clear")).to_be_hidden()
    tasks.filter(has_text="Task b").click()
    menu.click()
    page.click("#clear")
    expect(tasks).to_have_count(3)
    expect(page.locator("#title")).to_have_text("New task")
    button(page, "Undo").click()
    expect(page.locator("#title")).to_have_text("Task b")
    expect(tasks).to_have_count(4)
    page.click("#clear-all")
    expect(tasks).to_have_count(1)
    expect(tasks).to_contain_text("Task d")
    page.reload()
    expect(tasks).to_have_count(1)
    page.get_by_role("link", name="Settings").click()
    button(page, "Put the tasks you took off the list back").click()
    expect(page.locator("#restore-note")).to_have_text("They are in the list again.")
    page.get_by_role("link", name="← Back").click()
    expect(tasks).to_have_count(4)


def test_settings_return_to_the_same_task(ui):
    page, noca = ui
    begin(page, noca)
    page.get_by_role("link", name="Settings").click()
    page.get_by_role("link", name="← Back").click()
    expect(page.locator("#title")).to_have_text("Plan a trip")


def test_a_link_to_an_unknown_task_opens_a_new_one(ui):
    page, _ = ui
    page.goto(f"{server.ORIGIN}/desk?agent=agent&thread=gone")
    expect(page.locator("#empty-task")).to_be_visible()
    expect(page.locator("#title")).to_have_text("New task")


def test_everything_is_reachable_on_a_phone(ui):
    page, noca = ui
    page.set_viewport_size({"width": 375, "height": 740})
    page.click("#tasks summary")
    expect(button(page, "New task")).to_be_in_viewport()
    button(page, "New task").click()
    expect(page.locator("#tasks .menu")).to_be_hidden()
    begin(page, noca, status="awaiting_input", ask={"approvals": [CLICK]})
    for name in ("Approve", "Deny", "Stop", "Do this instead"):
        button(page, name).scroll_into_view_if_needed()
        expect(button(page, name)).to_be_in_viewport()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_shows_a_lost_connection(ui):
    page, noca = ui
    begin(page, noca)
    page.context.set_offline(True)
    with noca.records.changed:
        noca.records.connected = False
        noca.records._bump()
    expect(page.locator("#state")).to_have_text(re.compile("not connected|Connection lost"))
    expect(page.locator("#stop")).to_be_hidden()


NOW = "2026-12-24T05:00:0{}+00:00"


def work_on(noca, task: str, claim: str = "It has 446 rows.") -> None:
    """One plan, one command that works, one that fails, and a claim about the first."""
    noca.event(task, "progress", reason="plan_activated", plan={"steps": [{"id": "s1", "description": "Count the rows"}]})
    noca.says(task, {"part_kind": "text", "content": "I will count them."})
    for n, (command, result) in enumerate([("wc -l /home/me/a.csv", {"success": True, "return_code": 0, "output": "446 a.csv"}),
                                           ("cat /nothing", {"success": False, "return_code": 1, "output": "", "error": "No such file"})]):
        call = {"tool": "terminal", "call_id": f"k{n}", "step_id": "s1"}
        noca.says(task, {"part_kind": "tool-call", "tool_name": "terminal", "tool_call_id": f"k{n}", "args": {"command": "run", "shell_command": command}})
        noca.event(task, "audit", event="tool_started", timestamp=NOW.format(n * 2), arguments={"command": "run", "shell_command": command}, **call)
        noca.event(task, "audit", event="tool_finished", timestamp=NOW.format(n * 2 + 1), result=result, **call)
    noca.records.apply({"type": "step", "task": task, "step": "s1", "row": 1, "data": {"status": "completed", "facts": [], "evidence": ["obs-1"],
                        "observations": [{"id": "obs-1", "tool": "terminal", "call_id": "k0", "artifacts": []}]}})
    time.sleep(0.6)  # Pictures are taken a moment after each action.
    noca.set(task, "succeeded", final=json.dumps({"conclusion": claim, "requirements": [
        {"requirement_id": "r1", "requirement": "Count the rows", "status": "satisfied", "reason": claim, "evidence": [{"step_id": "s1", "observation_id": "obs-1"}]}]}))


def test_a_finished_run_can_be_replayed_with_pictures_and_checked(ui):
    page, noca = ui
    task = begin(page, noca)
    work_on(noca, task)
    link = page.locator(".final .check")
    expect(link).to_have_text("1 of 1 claims backed by evidence. See the replay")
    link.click()
    steps = page.locator("#list button")
    expect(steps).to_have_count(3)
    expect(page.locator("#note")).to_contain_text("1 failed action")
    expect(steps.nth(2)).to_contain_text("Failed")
    page.keyboard.press("ArrowRight")
    expect(page.locator("#detail")).to_contain_text("I will count them.")
    expect(page.locator("#detail pre").last).to_have_text("446 a.csv")
    expect(page.locator("#shot")).to_be_visible()
    expect(page.locator("#shot")).to_have_js_property("naturalWidth", 64)
    page.click("#side")
    expect(page.locator("#target")).to_be_visible()
    page.get_by_role("button", name="Step 1", exact=True).click()
    page.keyboard.press("ArrowRight")
    expect(page.locator("#detail")).to_contain_text("It did not work: No such file")
    button(page, "Look at the files again").click()
    expect(page.locator("#claims")).to_contain_text("Backed by evidence")
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/replay.png")


def test_steps_can_be_searched_filtered_and_linked_to(ui):
    page, noca = ui
    work_on(noca, begin(page, noca))
    first = page.locator("details.action").filter(has=page.locator(".n.num")).first
    expect(first.locator(".n.num")).to_have_text("1")
    expect(page.locator(".tally")).to_contain_text("1 failed")
    first.locator("summary").click()
    expect(first.locator("pre")).to_contain_text("shell_command")
    first.get_by_role("link", name="See this step in the replay").click()
    steps, shown = page.locator("#list button"), page.locator("#list li:visible")
    expect(page.locator("#list [aria-current] .n.num")).to_have_text("1")  # The link opens this very step.
    expect(page.locator("#track i")).to_have_count(2)
    expect(page.locator("#spent")).to_contain_text("spent on actions")
    page.get_by_role("button", name="Problems 1").click()
    expect(shown).to_have_count(1)
    expect(page.locator("#detail")).to_contain_text("It did not work")
    expect(page.locator("#next")).to_be_disabled()
    page.get_by_role("button", name=f"All {steps.count()}").click()
    page.keyboard.press("/")
    page.keyboard.type("446 A.CSV")  # Also finds what came back.
    expect(shown).to_have_count(1)
    expect(page.locator("#found")).to_have_text(f"1 of {steps.count()} shown")
    page.fill("#find", "nothing like this")
    expect(page.locator("#found")).to_have_text("Nothing matches.")
    with page.expect_download() as got:
        page.click("#save")
    assert json.loads(Path(got.value.path()).read_text())["frames"]


def test_a_value_no_tool_returned_is_pointed_out(ui):
    page, noca = ui
    work_on(noca, begin(page, noca), "It has 512 rows.")
    expect(page.locator(".final .check")).to_contain_text("0 of 1 claims backed by evidence; 1 not backed")
    page.locator(".final .check").click()
    expect(page.locator("#claims")).to_contain_text("“512” is in nothing that any tool returned.")


def test_a_recording_can_be_deleted(ui):
    page, noca = ui
    task = begin(page, noca)
    work_on(noca, task)
    expect(page.locator(".final")).to_be_visible()
    folder = noca.desk.archive.folder(task)
    assert (folder / "shots.json").exists()
    page.locator(".final .check").click()
    page.click("#delete")
    assert folder.exists()
    page.click("#delete")
    expect(page).to_have_url(re.compile(r"/desk\?agent="))
    assert not folder.exists()


PLAN = {"steps": [{"id": "s1", "description": "Find three hotels", "profile": "browser_use"}, {"id": "s2", "description": "Write the plan", "profile": "terminal_use", "dependencies": ["s1"]}]}
WHITE, BLACK = "rgb(255, 255, 255)", "rgb(0, 0, 0)"


def two_agents(page, noca, tmp_path):
    """One agent works on a plan of two steps, and a second one waits for an approval."""
    other = make_desk(tmp_path, "second").chat.noca
    server.DESKS.all = {"agent": noca.desk, "second": other.desk}
    noca.tasks["a"] = ("Plan a trip", "running", "")
    noca.publish()
    noca.event("a", "progress", reason="plan_activated", plan=PLAN)
    noca.event("a", "progress", reason="steps_started", started_steps=["s1"])
    noca.event("a", "audit", event="tool_started", tool="browser", call_id="k1", step_id="s1", arguments={"command": "navigate"})
    other.tasks["b"] = ("Buy a boat", "running", "")
    other.set("b", "awaiting_input", {"approvals": [CLICK]})
    page.goto(server.ORIGIN + "/")
    expect(page.locator(".node.agent")).to_have_count(2)
    return other


def test_the_canvas_shows_each_agent_with_the_parts_of_its_work(ui, tmp_path):
    page, noca = ui
    two_agents(page, noca, tmp_path)
    parts = page.locator(".node.part")
    expect(parts).to_have_count(6)  # Planner, two steps and assessor for the agent with a plan; planner and assessor for the other one.
    for n, (kind, words, state) in enumerate([("Planner", "Made a plan with 2 steps", "Done"), ("Step 1 · Browser", "Find three hotels", "Working"),
                                              ("Step 2 · Terminal", "Write the plan", "Not started"), ("Assessor", "Checks the result when the steps are done", "Not started")]):
        expect(parts.nth(n)).to_contain_text(kind)
        expect(parts.nth(n)).to_contain_text(words)
        expect(parts.nth(n).locator(".state")).to_have_text(state)
    expect(parts.nth(1)).to_contain_text("1 action")
    assert all(0 <= b["x"] and b["x"] + b["width"] <= 1440 for b in (n.bounding_box() for n in page.locator(".node").all()))  # The view follows the plan as it appears.
    expect(page.locator("#lines path")).to_have_count(6)  # Agent to planner, to step 1, to step 2, to the assessor; and two for the other agent.
    # A step that waits for another one stands to the right of it.
    left = [parts.nth(n).evaluate("e => e.getBoundingClientRect().left") for n in range(4)]
    assert left == sorted(left) and len(set(left)) == 4
    # Each agent's node shows a picture of its work window, and no live desktop until it is pointed at.
    agent = page.locator(".node.agent").first
    expect(agent.locator("img")).to_have_js_property("naturalWidth", 64)
    expect(page.locator(".node iframe")).to_have_count(0)
    agent.hover()
    expect(agent.locator("iframe")).to_have_count(1)
    assert agent.locator("iframe").get_attribute("sandbox") == "allow-scripts allow-same-origin"
    assert agent.locator("iframe").evaluate("e => getComputedStyle(e).pointerEvents") == "none"  # View only.
    page.locator("#note").hover()
    expect(page.locator(".node iframe")).to_have_count(0)
    # A step shows the desktop as its own last action left it, and a step that has not acted says that it has no picture.
    expect(parts.nth(1)).to_contain_text("No picture of this step yet.")
    noca.event("a", "audit", event="tool_finished", tool="browser", call_id="k1", step_id="s1", result="ok")
    expect(parts.nth(1).locator("img")).to_have_js_property("naturalWidth", 64)
    assert re.search(r"/shot\?agent=agent&task=a&seq=\d+$", parts.nth(1).locator("img").get_attribute("src"))
    expect(parts.nth(2).locator("img")).to_be_hidden()
    expect(page.locator(".node.part .screen")).to_have_count(2)  # The planner and the assessor do not act on the desktop, so they have no picture.
    assert all(n.evaluate("e => e.scrollHeight <= e.clientHeight") for n in page.locator(".node.part:has(.screen)").all())  # The picture does not push the words out of the node.
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/canvas.png")
    parts.nth(1).click()
    expect(page).to_have_url(re.compile(r"/replay\?agent=agent&task=a&step=s1"))


def test_the_agent_that_waits_is_the_most_visible_thing_at_any_zoom(ui, tmp_path):
    page, noca = ui
    other = two_agents(page, noca, tmp_path)
    expect(page.locator("#note")).to_have_text("1 needs you")
    expect(page).to_have_title("1 needs you · DW-NOCA")
    waiting, working = page.locator(".node.agent.asks"), page.locator(".node.agent.acting")
    expect(waiting).to_contain_text("Needs you")
    expect(waiting).to_contain_text("It wants to: Click item 3")
    expect(working).to_contain_text("Working")
    # What it wants is never cut off at the node's edge, also below a request of two lines and a name of full length.
    assert waiting.evaluate("""e => { e.querySelectorAll('p:not(.doing)').forEach(p => p.textContent = 'A long request. '.repeat(20));
                               return e.scrollHeight <= e.clientHeight && e.querySelector('.doing').offsetHeight > 0 }""")
    # The only filled thing on the page, and it does not depend on colour: white with black text, and the words say it.
    assert waiting.evaluate("e => getComputedStyle(e).backgroundColor") == WHITE and working.evaluate("e => getComputedStyle(e).backgroundColor") == BLACK
    for _ in range(8):
        page.click("#out")
    label = page.locator(".need")
    expect(label).to_have_text("second needs you")  # At this zoom the node is tiny, so a label of fixed size points to it.
    assert label.evaluate("e => e.getBoundingClientRect().height") >= 32
    label.click()
    expect(page.locator("#title")).to_have_text("Buy a boat")
    approve(page)
    expect(page.locator("#state")).to_have_text("Working")
    assert "respond" in other.calls and "respond" not in noca.calls
    page.select_option("#agents", "agent")
    page.click("#tasks summary")
    expect(page.locator("#threads")).to_contain_text("Plan a trip")
    expect(page.locator("#threads")).not_to_contain_text("Buy a boat")
    page.click("#back")
    expect(page.locator(".node.agent")).to_have_count(2)


def test_the_canvas_moves_and_zooms_without_opening_a_node(ui, tmp_path):
    page, noca = ui
    two_agents(page, noca, tmp_path)
    world = "document.getElementById('world').style.transform"
    start = page.evaluate(world)
    box = page.locator(".node.agent").first.bounding_box()
    page.mouse.move(box["x"] + 40, box["y"] + 20)
    page.mouse.down()
    page.mouse.move(box["x"] + 140, box["y"] + 90, steps=4)
    page.mouse.up()
    moved = page.evaluate(world)
    assert moved != start and "/desk" not in page.url  # A drag that starts on a node moves the canvas and does not open the node.
    noca.event("a", "progress", reason="plan_activated", plan={"steps": [*PLAN["steps"], {"id": "s3", "description": "Send it", "dependencies": ["s2"]}]})
    expect(page.locator(".node.part")).to_have_count(7)
    assert page.evaluate(world) == moved  # Once the person has moved the view, new nodes do not move it again.
    page.click("#in")
    assert page.evaluate(world) != moved
    page.keyboard.press("0")
    page.wait_for_timeout(400)  # The view glides for 200 ms.
    fitted = page.evaluate(world)
    scale = float(re.search(r"scale\(([\d.]+)\)", page.evaluate(world)).group(1))
    boxes = [n.bounding_box() for n in page.locator(".node").all()]
    assert scale <= 1 and all(b["x"] >= 0 and b["x"] + b["width"] <= 1440 and b["y"] >= 64 for b in boxes)  # "Fit" shows everything.
    page.reload()
    expect(page.locator(".node.agent")).to_have_count(2)
    assert page.evaluate(world) == fitted  # The view is kept in this tab.
    page.keyboard.press("Tab")  # Everything can be reached with the keyboard.
    for _ in range(12):
        if page.evaluate("document.activeElement.className") == "cover":
            break
        page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    expect(page).to_have_url(re.compile("/desk|/replay"))


def test_the_look_is_black_and_white_with_one_font(ui, tmp_path):
    page, noca = ui
    task = begin(page, noca, status="awaiting_input", ask={"approvals": [CLICK]})
    used = """() => { const colours = new Set(), fonts = new Set(), sizes = new Set(), weights = new Set(), shadows = new Set();
      for (const e of document.querySelectorAll('body, body *')) { if (!e.getClientRects().length) continue; const s = getComputedStyle(e);
        for (const c of [s.color, s.backgroundColor, s.borderTopColor]) colours.add(c);
        if (e.closest('pre, mark, code')) continue;
        fonts.add(s.fontFamily); sizes.add(s.fontSize); weights.add(s.fontWeight); shadows.add(s.boxShadow + s.backgroundImage); }
      return {colours: [...colours], fonts: [...fonts], sizes: [...sizes], weights: [...weights], shadows: [...shadows]}; }"""
    pages = [f"/desk?agent=agent&thread={task}", "/", "/settings", f"/replay?agent=agent&task={task}"]
    for address in pages:
        page.goto(server.ORIGIN + address)
        page.wait_for_load_state("networkidle") if address != pages[0] and address != "/" else expect(page.locator("#ask, .node").first).to_be_visible()
        found = page.evaluate(used)
        for colour in found["colours"]:
            r, g, b = map(int, re.findall(r"\d+", colour)[:3])
            assert r == g == b or colour == "rgba(0, 0, 0, 0)", f"{address}: {colour} is not black, white or grey"
        assert all(f.startswith("-apple-system") for f in found["fonts"]), found["fonts"]
        assert set(found["sizes"]) <= {"13px", "15px", "22px"}, (address, found["sizes"])
        assert set(found["weights"]) <= {"400", "600"}, (address, found["weights"])
        assert found["shadows"] == ["nonenone"], (address, found["shadows"])
        assert page.locator("img[src*=logo], link[rel=icon][href*=logo], select.theme").count() == 0
        assert "DW-NOCA" in page.title() and "Deskwitness" not in page.content()
    assert page.evaluate("getComputedStyle(document.body).backgroundColor") == BLACK
    assert server.ORIGIN and page.request.get(server.ORIGIN + "/logo.svg").status == 404 and page.request.get(server.ORIGIN + "/theme.js").status == 404


LONG = "\n".join(f"echo line {n}" for n in range(120)) + "\nrm -rf /home/me/work"


def test_an_approval_shows_the_whole_command_and_approve_waits_for_its_end(ui):
    page, noca = ui
    task = begin(page, noca)
    noca.set(task, "awaiting_input", {"approvals": [{"tool": "terminal", "call_id": "c9", "args": {"command": "run", "shell_command": LONG, "working_directory": "/etc", "path": None}}]})
    card = page.locator("#ask")
    expect(card.locator("p").first).to_contain_text("Run a command: echo line 0")
    # Everything it sends is on the card: no part of it is folded away, and nothing inside the card scrolls on its own.
    expect(card.locator("dd pre").nth(2)).to_have_text(LONG)
    expect(card).to_contain_text("working_directory")
    expect(card).to_contain_text("/etc")
    expect(card.locator("dl")).to_contain_text("Sent without a value")
    assert card.locator("details").count() == 0
    assert card.evaluate("c => [...c.querySelectorAll('*')].filter(e => e.scrollHeight > e.clientHeight + 1 && getComputedStyle(e).overflowY !== 'visible').length") == 0
    # Its end is not on screen yet, so it cannot be approved. It can always be denied.
    expect(button(page, "Approve")).to_be_disabled()
    expect(button(page, "Approve everything from now on")).to_be_disabled()
    expect(button(page, "Deny")).to_be_enabled()
    expect(card.locator(".answer small")).to_contain_text(re.compile(r"Scroll to the end to approve\. \d+ more lines\."))
    card.evaluate("c => c.scrollTo(0, c.scrollHeight / 2)")
    page.wait_for_timeout(300)
    expect(button(page, "Approve")).to_be_disabled()
    if SHOTS:
        page.screenshot(path=f"{SHOTS}/approval.png")
    card.evaluate("c => c.scrollTo(0, c.scrollHeight)")
    expect(button(page, "Approve")).to_be_enabled()
    expect(button(page, "Approve")).to_have_css("border-top-color", WHITE)
    expect(card.locator(".answer small")).to_have_text("")
    # Approve and Deny have the same weight.
    look = "e => { const s = getComputedStyle(e); return [s.backgroundColor, s.color, s.fontWeight, s.borderTopColor, s.fontSize].join() }"
    assert button(page, "Approve").evaluate(look) == button(page, "Deny").evaluate(look)
    button(page, "Approve").click()
    expect(page.locator("#state")).to_have_text("Working")


def test_a_short_approval_can_be_approved_at_once(ui):
    page, noca = ui
    begin(page, noca, status="awaiting_input", ask={"approvals": [CLICK]})
    expect(button(page, "Approve")).to_be_enabled()
    expect(page.locator("#ask")).to_contain_text("Click item 3")


HIDDEN = "ls \u202e/cod.exe\u202c # \u200bfine\u00a0here"


def test_invisible_and_direction_characters_are_shown_as_codes(ui):
    page, noca = ui
    task = begin(page, noca)
    call = {"tool": "terminal", "call_id": "k0", "step_id": "s1"}
    noca.says(task, {"part_kind": "tool-call", "tool_name": "terminal", "tool_call_id": "k0", "args": {"command": "run", "shell_command": HIDDEN}})
    noca.set(task, "awaiting_input", {"approvals": [{"tool": "terminal", "call_id": "k0", "args": {"command": "run", "shell_command": HIDDEN}}]})
    card = page.locator("#ask")
    expect(card.locator("mark.code")).to_have_text(["\\u202e", "\\u202c", "\\u200b", "\\u00a0"])
    expect(card.locator("dd pre").last).to_have_text("ls \\u202e/cod.exe\\u202c # \\u200bfine\\u00a0here")
    expect(card.locator(".warn")).to_contain_text("characters that are invisible")
    assert not re.search("[\u202a-\u202e\u2066-\u2069\u200b-\u200f]", page.locator("body").inner_text())  # None of them is drawn as it is, anywhere on the page.
    approve(page)
    expect(page.locator("#state")).to_have_text("Working")
    noca.event(task, "audit", event="tool_started", timestamp=NOW.format(0), arguments={"command": "run", "shell_command": HIDDEN}, **call)
    noca.event(task, "audit", event="tool_finished", timestamp=NOW.format(1), result={"success": True, "output": "a\u202eb"}, **call)
    noca.set(task, "succeeded", final="Done\u202e.")
    page.locator(".final .check").click()
    page.get_by_role("button", name=re.compile("Run a command")).click()
    expect(page.locator("#detail pre").first.locator("mark.code")).to_have_text(["\\u202e", "\\u202c", "\\u200b", "\\u00a0"])
    expect(page.locator("#detail pre").last.locator("mark.code")).to_have_text(["\\u202e"])
    assert not re.search("[\u202a-\u202e\u2066-\u2069\u200b-\u200f]", page.locator("body").inner_text())


def test_a_card_that_cannot_be_drawn_shows_plain_text_and_keeps_its_buttons(ui):
    page, noca = ui
    task = begin(page, noca)
    odd = [None, {"tool": 7, "call_id": "c1", "args": {"command": ["x"]}}, {"tool": "terminal", "call_id": "c2", "args": "not an object"}, "text"]
    noca.set(task, "awaiting_input", {"approvals": odd})
    card = page.locator("#ask")
    expect(card).to_be_visible()
    expect(button(page, "Deny")).to_be_enabled()
    page.locator("#ask .end").scroll_into_view_if_needed()
    expect(button(page, "Approve")).to_be_enabled()
    expect(card).to_contain_text("not an object")  # Whatever it sent can be read.
    button(page, "Deny").click()
    expect(page.locator("#state")).to_have_text("Working")
    # The same for the log: a record of a form nobody expected does not stop the records after it.
    noca.says(task, {"part_kind": "tool-call", "tool_name": None, "args": [1, 2]}, {"part_kind": "text", "content": {"not": "text"}}, {"part_kind": "text", "content": "Still here."})
    noca.event(task, "progress", reason="plan_activated", plan=[1, 2])
    expect(page.locator("#parts")).to_contain_text("Still here.")
    expect(page.locator("#stop")).to_be_enabled()


def test_a_question_that_changes_under_the_same_id_is_drawn_again_and_an_old_answer_is_refused(ui):
    page, noca = ui
    task = begin(page, noca, status="awaiting_input", ask={"approvals": [CLICK]})
    expect(page.locator("#ask")).to_contain_text("Click item 3")
    request = noca.asks[task][0]
    old = noca.records.task(task)["ask"]["fingerprint"]
    noca.asks[task] = (request, {"approvals": [{"tool": "terminal", "call_id": "c1", "args": {"command": "run", "shell_command": "rm -rf /"}}]})
    noca.publish()
    expect(page.locator("#ask")).to_contain_text("rm -rf /")  # Same request id, other content: the card shows the new content.
    expect(page.locator("#ask")).not_to_contain_text("Click item 3")
    refused = page.evaluate("""([task, request, shown]) => call('/answer', {agent: 'agent', task, request, shown, decision: 'approve'})
        .then(() => ({error: ''}), problem => ({error: problem.message}))""", [task, request, old])
    assert "changed while you were reading" in refused["error"] and "respond" not in noca.calls


def test_who_answered_is_recorded_and_shown_in_the_replay(ui):
    page, noca = ui
    page.select_option("#mode", "all")
    task = begin(page, noca, status="awaiting_input", ask={"approvals": [CLICK]})
    approve(page)
    expect(page.locator("#state")).to_have_text("Working")
    page.select_option("#mode", "careful")
    noca.set(task, "awaiting_input", {"approvals": [{"tool": "browser", "call_id": "c2", "args": {"command": "state"}}]})  # Only looks, so the setting answers it.
    expect(page.locator("#parts")).to_contain_text("Approved automatically, because this step only looks and the permission was “Ask before clicks, typing and commands”")
    saved = noca.desk.archive.decisions(task)
    assert [(d["who"], d["answer"]) for d in saved] == [("person", "approve"), ("setting", "approve")]
    assert all(len(d["fingerprint"]) == 64 and d["request_id"].startswith("request-") and d["timestamp"] for d in saved)
    assert saved[0]["reason"] == "" and "permission of this task" in saved[1]["reason"]
    noca.set(task, "succeeded", final="Done.")
    page.locator(".final .check").click()
    steps = page.locator("#list button")
    expect(steps.filter(has_text="Approved by you")).to_have_count(1)
    steps.filter(has_text="Approved automatically").click()
    expect(page.locator("#detail")).to_contain_text("No person answered this.")
    expect(page.locator("#detail")).to_contain_text(saved[1]["fingerprint"])
    expect(page.locator("#asked pre")).to_contain_text("Plan a trip")


def test_a_recording_that_is_full_says_so(ui, monkeypatch):
    page, noca = ui
    task = begin(page, noca)
    monkeypatch.setattr(noca.desk.archive, "max_run", 2000)
    for n in range(12):
        noca.says(task, {"part_kind": "text", "content": f"Line {n} " + "x" * 300})
    expect(page.locator(".stopped-note")).to_contain_text("the rest of it is not recorded")
    noca.set(task, "succeeded", final="Done.")
    page.locator(".final .check").click()
    expect(page.locator("#note")).to_contain_text("the rest of it is not recorded")


def test_signing_out_ends_every_session(ui):
    page, _ = ui
    page.goto(server.ORIGIN + "/settings")
    button(page, "Sign out all browsers").click()
    expect(page.locator("#signout-note")).to_contain_text("Every browser is signed out")
    assert page.request.get(server.ORIGIN + "/config").status == 401
    page.goto(server.ORIGIN + "/")
    expect(page.locator("body")).to_contain_text("deskwitness open")


def test_text_from_the_agent_is_never_run_as_a_page(ui):
    page, noca = ui
    task, evil = begin(page, noca), "<img src=x onerror=\"document.title='owned'\"><script>document.title='owned'</script>"
    noca.says(task, {"part_kind": "text", "content": evil})
    work_on(noca, task, evil)
    expect(page.locator(".final")).to_contain_text("<img src=x")
    page.locator(".final .check").click()
    expect(page.locator("#claims")).to_contain_text("<img src=x")
    assert page.title() != "owned" and page.locator("#claims img, #detail img, #claims script").count() == 0


# What the security review asked for

def test_the_cookie_alone_lets_a_browser_look_but_not_act(ui):
    page, noca = ui
    task = begin(page, noca, status="awaiting_input", ask={"approvals": [CLICK]})
    assert "#" not in page.url and re.fullmatch("[0-9a-f]{64}", page.evaluate("localStorage.getItem('dw-noca-key')"))  # The key came in the address and was taken out of it.
    request = noca.asks[task][0]
    # As a program would ask that has learned the cookie from another port of this computer: with the cookie, and without the key of this page.
    bare = page.evaluate("""([task, request]) => Promise.all([fetch('/answer', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({agent: 'agent', task, request, decision: 'approve'})}), fetch('/desktop?agent=agent'), fetch('/settings.json'), fetch('/config')])
        .then(replies => replies.map(r => r.status))""", [task, request])
    assert bare == [403, 403, 403, 200] and "respond" not in noca.calls
    approve(page)  # The page itself has the key.
    expect(page.locator("#state")).to_have_text("Working")
    assert "respond" in noca.calls


def test_a_desktop_address_at_the_pages_own_origin_is_never_framed(ui):
    page, _ = ui
    shown = page.evaluate("[location.origin + '/file?name=x', 'http://localhost:6080/vnc.html', 'javascript:alert(1)', 'data:text/html,x', 'nothing'].map(elsewhere)")
    assert shown == ["", "http://localhost:6080/vnc.html", "", "", ""]
    frame = page.locator("#desktop")
    assert frame.get_attribute("inert") is not None and frame.get_attribute("tabindex") == "-1"
    assert frame.evaluate("e => getComputedStyle(e).pointerEvents") == "none"  # View only: no click and no key reaches the desktop through the page.


def test_the_card_says_when_the_question_is_not_what_the_model_asked_for(ui):
    page, noca = ui
    page.select_option("#mode", "careful")
    look = {"tool": "browser", "call_id": "c2", "args": {"command": "state"}}
    begin(page, noca, status="awaiting_input", ask={"approvals": [look]}, model=[CLICK])  # The model asked for a click. The sandbox says it only wants to look.
    expect(page.locator("#ask .warn")).to_contain_text("not what the model asked for")
    assert "respond" not in noca.calls  # A step that only looks is approved without a person, but not this one.
    approve(page)
    expect(page.locator("#parts")).to_contain_text("Approved by you")


def test_a_page_cannot_put_its_own_words_into_the_sentence_of_the_card(ui):
    page, noca = ui
    task = begin(page, noca)
    noca.event(task, "audit", event="tool_finished", tool="browser", call_id="c0", result={"result": {"interactive_elements": "[3]<button />\n\tCancel"}})
    noca.says(task, {"part_kind": "tool-call", "tool_name": "browser", "tool_call_id": "c1", "args": {"command": "click", "index": 3}})
    noca.set(task, "awaiting_input", {"approvals": [CLICK]})
    expect(page.locator("#ask .call > p").first).to_have_text("Click item 3")  # The number, and nothing a page wrote.
    named, place = page.locator("#ask .named"), {"x": 10, "y": 10, "width": 50, "height": 20, "index": 3, "inside": True}
    expect(named).to_be_hidden()
    noca.desk.vm._set(box={**place, "label": "Delete my account"})  # The VM reads another name from the item itself, so no name is shown.
    page.wait_for_timeout(300)
    expect(named).to_be_hidden()
    noca.desk.vm._set(box={**place, "label": "Cancel"})
    expect(named).to_contain_text("The page calls it “Cancel”")
    noca.desk.vm._set(box={**place, "index": 4, "label": "Cancel"})  # A name of another item says nothing about this one.
    expect(named).to_be_hidden()
