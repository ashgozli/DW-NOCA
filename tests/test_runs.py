"""Recordings, replays and the check of claims."""
import base64
import io
import json
import sqlite3
import subprocess
import sys
import threading
import time

import pytest

from deskwitness import archive as archives
from deskwitness import claims, desks, records, safe, vmlink
from deskwitness.archive import Archive
from deskwitness.model import red_square
from deskwitness.records import READER, Records
from deskwitness.replay import frames, replay
from deskwitness.settings import DeskSettings
from deskwitness.tree import Tree

PNG = base64.b64decode(red_square().split(",")[1])
FOLDER = "/home/me/out"


def event(seq, kind="audit", task="t", **data):
    return {"type": "event", "seq": seq, "task": task, "kind": kind, "data": data}


def tool(seq, call, name="terminal", result=None, args=None, **more):
    at = f"2026-12-24T05:00:{seq:02}+00:00"
    return [event(seq, event="tool_started", tool=name, call_id=call, arguments=args or {"command": "run", "shell_command": "x"}, timestamp=at),
            event(seq + 1, event="tool_finished", tool=name, call_id=call, result=result or {"success": True, "return_code": 0, "output": "ok"}, timestamp=at, **more)]


def done(reason="Done.", text="Save the total to /home/me/out/a.txt", evidence=("o1",), status="satisfied", query="Do it"):
    return {"id": "t", "query": query, "status": "succeeded", "whole": {"conclusion": "x", "requirements": [
        {"requirement": text, "status": status, "reason": reason, "evidence": [{"step_id": "s", "observation_id": e} for e in evidence]}]}}


def steps(*calls, facts=()):
    return [{"step": "s", "status": "completed", "facts": list(facts), "observations": [{"id": f"o{n}", "call_id": c} for n, c in enumerate(calls, 1)]}]


def verdict(*args, **more):
    found = claims.check(*args, **more)["claims"][0]
    return found["verdict"], " ".join(n["text"] for n in found["notes"])


def test_a_claim_with_real_evidence_and_matching_values_is_backed():
    assert verdict(done("The total is 1,446."), tool(1, "c", result={"success": True, "output": "sum: 1446"}), steps("c"))[0] == "backed"


@pytest.mark.parametrize(("reason", "output"), [("The total is 446.", "1446"), ("The total is 4.5", "4.56"), ("The version is 24.04.5", "24.04"), ('It says "hello"', "bye")])
def test_a_value_that_no_tool_returned_is_not_backed(reason, output):
    assert verdict(done(reason), tool(1, "c", result={"success": True, "output": output}), steps("c"))[0] == "weak"


def test_invented_evidence_does_not_match():
    kind, why = verdict(done(evidence=("obs-made-up",)), tool(1, "c"), steps("c"))
    assert kind == "wrong" and "not in the records" in why


def test_failed_actions_are_not_evidence():
    kind, why = verdict(done(), tool(1, "c", result={"success": True, "return_code": 2, "output": ""}), steps("c"))
    assert kind == "wrong" and "code 2" in why


def test_no_evidence_and_scratch_work_are_not_enough():
    assert verdict(done(evidence=()), [], steps())[0] == "weak"
    assert verdict(done(), tool(1, "c", name="task_command", result={"return_code": 0, "stdout": "x"}), steps("c"))[0] == "weak"


def test_a_picture_is_left_to_the_person():
    kind, why = verdict(done("The date is 2004."), tool(1, "c", name="computer", result={"ok": True}, artifacts=["/a.png"]), steps("c"))
    assert kind == "look" and "2004" in why


def test_repeating_the_request_proves_nothing_and_harms_nothing():
    _, why = verdict(done("Rows Jan,120 are there."), tool(1, "c"), steps("c"))
    assert "120" in why
    _, why = verdict(done("Rows Jan,120 are there.", query="Write Jan,120"), tool(1, "c"), steps("c"))
    assert "120" not in why


START = 1798088401  # 2026-12-24T05:00:01Z


@pytest.mark.parametrize(("file", "wanted", "kind"), [
    ({"exists": True, "size": 5, "time": START + 1}, "Save it to", "backed"),
    ({"exists": True, "size": 0, "time": START + 1}, "Save it to", "look"),
    ({"exists": True, "size": 5, "time": START - 500}, "Save it to", "look"),
    ({"exists": True, "size": 5, "time": START + 500}, "Save it to", "look"),
    ({"exists": False}, "Save it to", "wrong"),
    ({"exists": False}, "Delete", "backed"),
    ({"exists": True, "size": 5, "time": START}, "Delete", "wrong"),
])
def test_looks_at_the_files_a_claim_names(file, wanted, kind):
    looked = {"at": 0, "offset": 100, "files": {f"{FOLDER}/a.txt": {**file, **({"time": file["time"] + 100} if "time" in file else {})}}}
    assert verdict(done(text=f"{wanted} {FOLDER}/a.txt"), tool(1, "c"), steps("c"), looked)[0] == kind


def test_added_instructions_are_not_part_of_a_claim():
    task = done(text="Do it [Standing instructions] Save in /home/me/other")
    assert claims.check(task, tool(1, "c"), steps("c"))["claims"][0]["text"] == "Do it"
    assert claims.wanted_paths(task, []) == []


def test_finds_paths_but_not_addresses():
    assert claims.paths_in("See /home/me/a b.txt, https://x.org/home/me/c and /home/me/d.csv.") == ["/home/me/a", "/home/me/d.csv"]


def test_a_failed_run_claims_only_what_it_says_it_met():
    task = {**done(status="unknown"), "status": "failed"}
    assert claims.check(task, [], [])["claims"] == []


def test_frames_hold_the_reason_the_result_and_the_pictures():
    said = event(3, event="model_response", response={"parts": [{"part_kind": "thinking", "content": "Hm."}]})
    made = frames([event(1, "progress", reason="plan_activated", plan={"steps": [{"id": "s", "description": "Look"}]}), said,
                   *tool(4, "c", name="computer_action", args={"actions": [{"action": "click", "target": {"point": {"x": 3, "y": 4}}}]}),
                   event(8, event="tool_validation_error", tool="terminal", call_id="z", error="ValidationError")],
                  {"1": {}, "5": {}})
    assert [f["kind"] for f in made] == ["plan", "action", "action"]
    click = made[1]
    assert click["words"][0]["text"] == "Hm." and click["box"] == {"x": 3, "y": 4, "width": 0, "height": 0}
    assert click["before"] == {"shot": 1} and click["after"] == {"shot": 5}
    assert made[2]["problem"] == "ValidationError"


# The archive


@pytest.fixture
def kept(tmp_path):
    archive = Archive(tmp_path / "agent")
    records = Records(archive=archive)
    for line in [{"type": "hello", "name": ONE, "seq": 0}, event(1, "created", mode="sequential"), *tool(2, "c"),
                 {"type": "tasks", "tasks": [["t", "Do it", "succeeded", 2, json.dumps({"conclusion": "Done"})]], "asks": []}]:
        records.apply(line)
    return archive, tmp_path / "agent"


def test_runs_can_be_read_again_without_noca(kept):
    again = Records(archive=Archive(kept[1]))
    assert again.task("t")["final"] == "Done" and again._seq == 3 and again._name == ONE and not again.connected
    assert [e["kind"] for e in again.entries_for("t")] == ["ran", "result"]


def test_runs_stay_when_the_sandbox_was_made_again(kept):
    again = Records(archive=Archive(kept[1]))
    again.apply({"type": "hello", "name": TWO, "seq": 0})
    again.apply({"type": "tasks", "tasks": [["u", "New", "running", 0, None]], "asks": []})
    assert again._seq == 0 and [t["id"] for t in again.tasks] == ["t", "u"]


def test_recordings_are_private_and_really_deleted(kept):
    archive, root = kept
    archive.add_shot("t", 3, PNG, {})
    files = [p for p in root.rglob("*") if p.is_file()]
    assert len(files) >= 5 and all(p.stat().st_mode & 0o077 == 0 for p in files)
    archive.delete("t")
    archive.add_shot("t", 4, PNG, {})  # A late picture must not bring it back.
    assert not (root / "t").exists()


@pytest.mark.parametrize("name", ["..", "../x", "a/b", "", ".hidden"])
def test_a_run_name_cannot_leave_the_folder(kept, name):
    for use in (kept[0].delete, kept[0].events, kept[0].shots):
        with pytest.raises(ValueError):
            use(name)
    assert kept[0].seen("t", "../../position.json") is None


def test_only_pictures_are_kept(kept):
    kept[0].add_shot("t", 5, b"<svg onload=alert(1)>", {})
    kept[0].add_seen("t", "a.png", b"<html>")
    assert kept[0].shots("t") == {} and kept[0].seen("t", "a.png") is None


# Records of a form nobody expected. The agent works in the sandbox and can write almost anything there.

ONE, TWO = "1" * 16, "2" * 16  # Names of two sandboxes, as the reader makes them.
ODD = [{"type": "event", "seq": 5, "task": "t", "kind": "progress", "data": [1, 2]}, {"type": "event", "seq": 5, "task": "t", "kind": "progress", "data": "text"},
       {"type": "event", "seq": "5", "task": "t", "kind": "audit", "data": {}}, {"type": "event", "seq": 5, "task": "../x", "kind": "audit", "data": {}},
       {"type": "step", "task": "t", "step": "s", "row": None, "data": {}}, {"type": "tasks", "tasks": "all", "asks": []}, {"type": "hello"}, {"no": "type"}, [1], "text", None, 7,
       {"type": "hello", "name": "-c", "seq": 0}, {"type": "hello", "name": "\x00", "seq": 0}, {"type": "hello", "name": "a" * 3_000_000, "seq": 0},  # It becomes an argument of the next reader.
       {"type": "step", "task": "t", "step": {"a": 1}, "row": 3, "data": {}}, {"type": "event", "seq": 6, "task": "t", "kind": "decision", "data": {"who": "person", "answer": "approve"}},
       {"type": "event", "seq": 6, "task": "t", "kind": "model", "data": {"tries": []}}]  # Who answered and what the model tap saw are this program's own records.
TRICKY = [event(5, "progress", reason="plan_activated", plan=[1, 2]), event(6, "progress", reason="plan_activated", plan={"steps": [None, {"id": 7}, {"id": "s", "dependencies": "all"}]}),
          event(7, event="model_response", response="none"), event(8, event="model_response", response={"parts": [None, {"part_kind": 5}, {"part_kind": "tool-call", "tool_name": None, "args": "{"}]}),
          event(9, event="tool_finished", tool=["x"], call_id={"a": 1}, result=float("nan"), artifacts="one"), event(10, event="tool_started", arguments=[1], timestamp=5),
          event(11, "person", answer={"not": "text"}, request_id=[1]), event(12, "decision", who=5, answer=None), event(13, "model", tries="many"),
          {"type": "tasks", "tasks": [["t", {"q": 1}, 5, "many", "{"], ["u"], None], "asks": [["t", "r", "{"], ["t", "r", json.dumps({"approvals": "all"})], None]}]


@pytest.mark.parametrize("line", ODD)
def test_a_line_of_the_wrong_shape_changes_nothing_and_is_not_kept(kept, line):
    again = Records(archive=Archive(kept[1]))
    before = (again.version, sorted(p.stat().st_size for p in kept[1].rglob("*") if p.is_file()))
    with pytest.raises(ValueError):
        again.apply(line)
    assert before == (again.version, sorted(p.stat().st_size for p in kept[1].rglob("*") if p.is_file()))


def test_odd_values_inside_a_record_do_not_stop_the_reading_now_or_after_a_restart(kept):
    again = Records(archive=Archive(kept[1]))
    for line in TRICKY:
        again.apply(line, ours=line.get("kind") in records.OURS)  # Who answered and what the model tap saw are this program's own records.
    again.apply(event(20, event="model_response", response={"parts": [{"part_kind": "text", "content": "Still here."}]}))
    for found in (again, Records(archive=Archive(kept[1]))):  # The second one reads everything back from the disk.
        assert found.entries_for("t")[-1]["text"] == "Still here."
        safe.dumps([found.entries_for("t"), found.tasks, found.tree("t").view("running", False)])  # Everything can be sent to the page.
        assert replay(found.task("t"), kept[0].events("t"), {}, [], "")["frames"]


class Reader:
    """What the reader in the sandbox writes, as a process."""

    def __init__(self, *lines: bytes) -> None:
        self.stdout, self.killed = io.BytesIO(b"".join(lines)), False

    def poll(self):
        return 0

    def kill(self) -> None:
        self.killed = True


def test_one_bad_line_does_not_end_the_reading(kept):
    again = Records(archive=Archive(kept[1]))
    good = json.dumps(event(30, event="model_response", response={"parts": [{"part_kind": "text", "content": "After the bad ones."}]})).encode() + b"\n"
    again.read_from(Reader(b"not json\n", *(json.dumps(line).encode() + b"\n" for line in ODD), b'{"type": "beat"}\n', b'{"a": NaN, "type": "event"}\n', good))
    assert again.entries_for("t")[-1]["text"] == "After the bad ones." and again.skipped == len(ODD) + 2 and again.connected


def test_a_line_that_is_too_long_ends_this_reader_and_not_the_program(kept, monkeypatch):
    monkeypatch.setattr(records, "MAX_LINE", 1000)
    again, reader = Records(archive=Archive(kept[1])), Reader(b"x" * 5000 + b"\n")
    with pytest.raises(RuntimeError, match="too long"):
        again.read_from(reader)
    assert reader.killed


def test_reading_starts_again_after_any_failure(monkeypatch):
    found, tries = Records(), []

    def read() -> None:
        tries.append(1)
        if len(tries) == 3:
            found.closed = True
        raise TypeError("something nobody expected")
    monkeypatch.setattr(found, "_read", read)
    monkeypatch.setattr(records, "RETRY_SECONDS", 0)
    found.follow()
    assert len(tries) == 3 and not found.connected


def test_a_reader_that_is_silent_is_started_again(monkeypatch):
    monkeypatch.setattr(records, "BEAT_SECONDS", 0.2)
    silent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], stdout=subprocess.PIPE)
    started = time.time()
    Records().read_from(silent)
    assert time.time() - started < 5 and silent.wait(5) != 0


@pytest.fixture
def sandbox_records(tmp_path):
    """NOCA's own database in the sandbox, with the tables the reader uses."""
    path = tmp_path / "tasks.sqlite3"
    db = sqlite3.connect(path)
    db.executescript("""create table events (seq integer primary key, task_id text, kind text, payload text);
        create table requests (id text, task_id text, kind text, status text, payload text, response text);
        create table steps (id text, task_id text, result text);
        create table tasks (id text, query text, status text, used_requests integer, final text);""")
    rows = [("t", "progress", json.dumps({"reason": "plan_activated", "plan": {"steps": []}})), ("t", "progress", json.dumps([1, 2])), ("t", "audit", "not json"), ("t", "audit", json.dumps("text")),
            ("t", "audit", json.dumps({"event": "tool_finished", "result": "x" * 4_100_000})), ("t", "response_recorded", json.dumps({"request_id": "r1"})),
            ("t", "audit", json.dumps({"event": "tool_started", "tool": "terminal"})),
            # Short enough as it is kept in the sandbox, and too long for one line once every letter is written as a code.
            ("t", "audit", json.dumps({"event": "tool_finished", "result": "é" * 2_100_000}, ensure_ascii=False))]
    db.executemany("insert into events (task_id, kind, payload) values (?, ?, ?)", rows)
    db.execute("insert into requests values ('r1', 't', 'input', 'answered', ?, ?)", (json.dumps({"question": "Which?"}), json.dumps({"answer": "red"})))
    db.execute("insert into steps values ('s', 't', 'not json')")
    db.execute("insert into steps values ('s2', 't', ?)", (json.dumps({"status": "completed", "observations": [None, {"id": "o"}]}),))
    db.execute("insert into tasks values ('t', 'Do it', 'running', 1, null)")
    db.commit()
    return path


def test_the_reader_in_the_sandbox_passes_on_only_objects_and_keeps_beating(sandbox_records):
    script = READER.replace("/app/.noca_runs/tasks.sqlite3", str(sandbox_records)).replace("time.time() - beat > 10", "time.time() - beat > 0.3")
    assert script.count(str(sandbox_records)) == 1 and "> 0.3" in script
    reader = subprocess.Popen([sys.executable, "-I", "-u", "-c", script, "0", "-"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)  # As it is started in the sandbox.
    lines: list[dict] = []
    threading.Thread(target=lambda: lines.extend(json.loads(line) for line in reader.stdout), daemon=True).start()
    time.sleep(1.6)
    reader.kill()
    assert reader.stderr.read() == b""  # Nothing in it failed.
    kinds = [(line["type"], line.get("kind"), (line.get("data") or {}).get("event") or (line.get("data") or {}).get("reason")) for line in lines if line["type"] in ("event", "step")]
    assert kinds == [("event", "progress", "plan_activated"), ("event", "audit", "record_too_large"), ("event", "person", None), ("event", "audit", "tool_started"),
                     ("event", "audit", "record_too_large"), ("step", None, None)]
    assert max(len(json.dumps(line)) for line in lines) < records.MAX_LINE  # No line is longer than this side accepts, so the reading never ends on one.
    person = next(line for line in lines if line.get("kind") == "person")
    assert person["data"] == {"question": "Which?", "answer": "red", "request_id": "r1"}
    assert all(isinstance(line.get("data", {}), dict) for line in lines)
    assert [line["type"] for line in lines].count("beat") >= 3 and lines[-1]["type"] == "beat"  # Beats still come after the records were read.
    found = Records()
    for line in lines:
        if line["type"] != "beat":
            found.apply(line)  # And everything it sends has the shape the page's side expects.
    assert found.ready and found.task("t")["status"] == "running"


# Limits

def test_a_recording_stops_at_its_size_limit_and_says_so(tmp_path):
    archive = Archive(tmp_path / "agent", max_run=3000)
    found = Records(archive=archive)
    found.apply({"type": "hello", "name": ONE, "seq": 0})
    for n in range(1, 30):
        found.apply(event(n, event="model_response", response={"parts": [{"part_kind": "text", "content": "x" * 400}]}))
    assert archive.stopped("t") == archives.FULL_RUN and len(archive.events("t")) < 10
    size = archive.size()
    archive.add_shot("t", 40, PNG, {})
    assert archive.size() == size and archive.shots("t") == {}  # Pictures are not kept either.
    assert len(found.entries_for("t")) == 29  # The page still shows the run while it happens.
    assert replay({"id": "t", "query": "q", "status": "running"}, archive.events("t"), {}, [], archive.stopped("t"))["recording_stopped"] == archives.FULL_RUN


def test_all_recordings_of_an_agent_have_a_limit_together(tmp_path):
    archive = Archive(tmp_path / "agent", max_all=3000)
    found = Records(archive=archive)
    found.apply({"type": "hello", "name": ONE, "seq": 0})
    for n in range(1, 12):
        found.apply(event(n, event="model_response", task="a", response={"parts": [{"part_kind": "text", "content": "x" * 400}]}))
    found.apply(event(20, event="model_response", task="b", response={"parts": [{"part_kind": "text", "content": "x" * 400}]}))
    assert archive.stopped("a") == archives.FULL_ALL and archive.stopped("b") == archives.FULL_ALL and archive.events("b") == []


def test_a_picture_that_is_too_large_is_not_kept(kept, monkeypatch):
    monkeypatch.setattr(archives, "MAX_PICTURE", 50)
    kept[0].add_shot("t", 5, PNG + b"x" * 100, {})
    assert kept[0].shots("t") == {}


def test_a_deleted_recording_does_not_come_back_when_noca_sends_the_run_again(kept):
    archive, root = kept
    archive.delete("t")
    again = Archive(root)  # After a restart, too.
    found = Records(archive=again)
    for line in tool(2, "c"):
        found.apply(line)
    assert not (root / "t").exists() and again.events("t") == []
    found.apply({"type": "hello", "name": TWO, "seq": 0})  # A sandbox that was made again may use the name for a new run.
    found.apply(tool(2, "c")[0])
    assert (root / "t").exists()


def test_a_disk_that_cannot_be_written_stops_the_recording_and_not_the_page(kept, monkeypatch):
    found = Records(archive=kept[0])

    def full(*_):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(archives, "write", full)
    monkeypatch.setattr(archives.os, "open", full)
    found.apply(event(9, event="model_response", response={"parts": [{"part_kind": "text", "content": "Still shown."}]}))
    assert found.entries_for("t")[-1]["text"] == "Still shown." and kept[0].stopped("t") == archives.FULL_DISK
    with pytest.raises(OSError):
        found.decided("t", {"who": "person"})  # A decision that cannot be written down is not sent.


def test_text_that_would_make_a_search_slow_is_checked_quickly():
    worst = ["1" * 50_000, "http://" + "a." * 20_000, "/home/" + "a/" * 20_000, '"' * 30_000, "obs-" * 20_000, "1,1," * 20_000 + "x"]
    started = time.time()
    for text in worst:
        found = claims.check(done(text, text=text), tool(1, "c", result={"success": True, "output": text}), steps("c"))
        assert len(json.dumps(found)) < 400_000
    assert time.time() - started < 2


# Values of a form nobody expected

@pytest.mark.parametrize("evidence", [["o1"], "o1", [None, 5, {"observation_id": ["o1"]}], {"step_id": "s"}, [{"step_id": "s", "observation_id": "o1"}, "o2"], 7])
def test_evidence_of_any_form_is_read_or_noted_as_missing(evidence):
    task = done()
    task["whole"]["requirements"][0]["evidence"] = evidence
    found = claims.check(task, tool(1, "c"), steps("c"))["claims"][0]
    assert found["verdict"] in ("backed", "weak", "wrong")
    assert found["verdict"] != "backed" or evidence in (["o1"], "o1")  # Only evidence that names a real record backs anything.


@pytest.mark.parametrize("whole", [{"requirements": "all"}, {"requirements": [None, 5, "x", {"requirement": 5, "status": ["satisfied"], "reason": None, "evidence": None}]}, {"conclusion": {"a": 1}}, [], "text"])
def test_a_final_answer_of_any_form_can_be_checked(whole):
    task = {"id": "t", "query": "Do it", "status": "succeeded", "whole": whole}
    events = [*tool(1, "c"), event(3, event="tool_finished", tool=None, call_id=None, result=None), event(4, "progress", plan="x")]
    found = claims.check(task, events, [None, {"step": 5, "observations": "many"}, {"observations": [None, {"id": None, "call_id": ["c"]}]}])
    safe.dumps(found)


def test_numbers_that_are_not_numbers_reach_the_page_as_text():
    text = safe.dumps({"a": float("nan"), "b": [float("inf"), -float("inf")], "c": 1.5})
    assert json.loads(text) == {"a": "NaN", "b": ["Infinity", "-Infinity"], "c": 1.5}
    assert safe.loads('{"a": NaN, "b": 1e999, "c": -Infinity}') == {"a": "NaN", "b": "1e999", "c": "-Infinity"}  # Kept as the text that was sent.
    assert "NaN" not in text.replace('"NaN"', "") and "Infinity" not in text.replace('Infinity"', "")  # Only as text.


ANSWERS = ['{"now": NaN, "files": {}}', '{"now": 1e999, "files": {}}', '{"now": 5}', '{"now": 5, "files": []}', '{"now": 5, "files": {"/a": {"exists": "yes"}}}',
           '{"now": 5, "files": {"/a": {"exists": true, "size": "big", "time": 5}}}', '{"now": 5, "files": {"/other": {"exists": false}}}',
           '{"now": 5, "files": {"/a": {"exists": true, "size": 1, "time": 1, "start": 5}}}', "[]", "not json", ""]


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setattr(desks.STORE, "save_permissions", lambda *_: None)
    found = desks.Desk(DeskSettings(sandbox="agent", vm="vm", desktop_url="http://localhost:1"), tmp_path)
    for line in [{"type": "hello", "name": ONE, "seq": 0}, *tool(1, "c"),
                 {"type": "tasks", "tasks": [["t", "Save it to /home/me/out/a.txt", "succeeded", 2, json.dumps(done(text="Save it to /home/me/out/a.txt")["whole"])]], "asks": []}]:
        found.records.apply(line)
    return found


@pytest.mark.parametrize("answer", ANSWERS)
def test_an_answer_of_the_vm_is_checked_before_it_is_saved(desk, monkeypatch, answer):
    monkeypatch.setattr(desk.vm, "run", lambda *_, **__: answer.encode())
    with pytest.raises((ValueError, TypeError, KeyError)):
        desk.look("t")
    assert desk.archive.check("t") is None  # Nothing was saved, so the run still opens after a restart.
    assert "problem" not in desk.checked("t")


def test_a_saved_answer_of_the_wrong_form_is_ignored(desk):
    desk.archive.save_check("t", {"at": "then", "offset": None, "files": {"/home/me/out/a.txt": {"exists": "yes"}}})
    assert desk.looked("t") is None and desk.checked("t")["claims"]


def test_a_run_that_cannot_be_checked_still_opens_and_says_so(desk, monkeypatch):
    def broken(*_):
        raise KeyError("a form nobody expected")
    monkeypatch.setattr(claims, "check", broken)
    found = desk.checked("t")
    assert found["claims"] == [] and "could not be checked" in found["problem"] and not any(found["counts"].values())
    assert desk.replay("t")["check"]["problem"]


def test_a_part_that_stops_is_started_again_and_the_page_says_so(desk, monkeypatch):
    tries, seen = [], []

    def work() -> None:
        tries.append(1)
        seen.append((desk.connected, desk.down))
        if len(tries) == 3:
            desk.closed = True
            return
        raise TypeError("a record nobody expected")
    desk.records.connected = True
    monkeypatch.setattr(desks.time, "sleep", lambda _: seen.append((desk.connected, desk.down)))
    desk.keep(work, "the reading of NOCA's records", 0)
    assert len(tries) == 3
    assert seen[:3] == [(True, []), (False, ["the reading of NOCA's records"]), (True, [])]  # Down while it waits, up again when it runs.


def test_the_helper_lines_of_the_vm_are_checked(tmp_path):
    link = vmlink.VmLink()
    start = json.loads(safe.dumps(link.state))
    for line in [{"type": "marks", "marks": [None, {"x": "1", "index": 1}]}, {"type": "marks", "marks": [{"x": 1, "y": 2, "width": float("inf"), "height": 4, "index": 1}]}, {"type": "marks", "marks": [{"x": 1, "y": 2, "width": 3, "height": 4}]}, {"type": "marks", "marks": [[1, 2, 3, 4]]},
                 {"type": "mouse", "x": 1, "y": 2, "screen": [0, 0]}, {"type": "mouse", "x": 1, "y": 2, "screen": "wide"}, {"type": "mouse", "x": 1, "y": 2, "screen": [10 ** 9, 5]},
                 {"type": "mouse", "x": "left", "y": 2, "screen": [1280, 800]}, {"type": "mouse", "x": float("nan"), "y": 2, "screen": [1280, 800]}, {"type": "mouse", "x": True, "y": 2, "screen": [1280, 800]}]:
        with pytest.raises((ValueError, TypeError)):
            link.apply(line)
        assert json.loads(safe.dumps(link.state)) == start  # A line of the wrong shape changes nothing.
    for line in [{"type": "marks", "marks": "all"}, {"type": "shot", "id": "5", "png": 5}, {"type": "box", "box": "here"}, {"type": "new"}, 7, None, "text"]:
        link.apply(line)  # These are ignored.
    link.apply({"type": "mouse", "x": 5, "y": 6, "screen": [1280, 800]})
    link.apply({"type": "marks", "marks": [{"x": 1, "y": 2, "width": 3, "height": 4, "index": 1}] * 1000})
    assert link.state["screen"] == [1280, 800] and link.state["mouse"] == {"x": 5, "y": 6} and len(link.state["marks"]) == vmlink.MAX_MARKS


# The replay

def both(seq, call):
    """A tool call that names its step of the plan, as NOCA's records do."""
    return [{**line, "data": {**line["data"], "step_id": "s"}} for line in tool(seq, call)]


def test_step_numbers_come_from_the_server_and_decisions_and_model_calls_are_frames():
    made = frames([event(1, "progress", reason="plan_activated", plan={"steps": [{"id": "s", "description": "Look"}]}),
                   event(2, event="model_response", response={"parts": [{"part_kind": "tool-call", "tool_name": "terminal", "tool_call_id": "c", "args": {"command": "run"}}]}),
                   event(2, "decision", who="setting", answer="approve", mode="none", request_id="request-1", fingerprint="f" * 64, text=""),
                   *both(3, "c"),
                   event(5, "model", sent={"bytes": 10, "messages": 2, "sha256": "a" * 64}, added="", changed=["x"], tries=[{"kept": False, "problem": "no tool call", "reply": "Hi"}, {"kept": True, "reply": "ok"}]),
                   event(6, event="model_response", response={"parts": [{"part_kind": "tool-call", "tool_name": "terminal", "tool_call_id": "d", "args": {"command": "run"}}]}),
                   *both(7, "d")], {})
    assert [(f["kind"], f.get("number")) for f in made] == [("plan", None), ("decision", None), ("action", 1), ("model", None), ("action", 2)]
    assert made[1]["who"] == "setting" and made[1]["fingerprint"] == "f" * 64 and made[2]["step"] == "s"
    assert [t["kept"] for t in made[3]["tries"]] == [False, True] and made[3]["tries"][0]["reply"] == "Hi"


@pytest.mark.parametrize("name", ["../../etc/passwd", "/app/.noca_runs/artifacts/../x.png", "/app/.noca_runs/artifacts/t/../../x.png", "/app/.noca_runs/artifacts/../t/a.png"])
def test_a_picture_path_cannot_name_another_folder(name):
    assert not records.ARTIFACT.fullmatch(name)


def test_each_step_gets_the_newest_picture_taken_after_one_of_its_own_actions():
    tree = Tree()
    tree.event("progress", {"reason": "plan_activated", "plan": {"steps": [{"id": "s1", "description": "Look"}, {"id": "s2", "description": "Write", "dependencies": ["s1"]}]}}, 1)
    tree.event("audit", {"event": "tool_started", "step_id": "s1"}, 2)
    tree.event("audit", {"event": "tool_finished", "step_id": "s1"}, 3)
    tree.event("audit", {"event": "tool_error", "step_id": "s1"}, 5)
    tree.event("audit", {"event": "tool_finished", "step_id": "s2"}, 7)
    tree.event("audit", {"event": "tool_finished", "step_id": "elsewhere"}, 8)
    shot = lambda pictures: [s["shot"] for s in tree.view("running", False, pictures)["steps"]]  # noqa: E731
    assert shot(set()) == [None, None]  # Nothing is recorded, so no step has a picture.
    assert shot({1, 3, 7}) == [3, 7]
    assert shot({3, 5}) == [5, None]  # Also the picture after an action that failed, and never another step's picture.
    for n in range(100, 140):
        tree.event("audit", {"event": "tool_finished", "step_id": "s1"}, n)
    assert len(tree.seen["s1"]) == 16 and shot({139}) == [139, None]  # A long step does not grow without end.
