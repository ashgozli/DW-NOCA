# Changed from noca-ui by jpliem (https://github.com/jpliem/noca-ui, Apache-2.0). See NOTICE.
"""Live copy of NOCA's task records, read straight from the sandbox's task database.

One long-running, read-only process in the sandbox sends each new record as a JSON line. Asking the
`noca` command instead takes seconds per question.

The agent works in that sandbox, so nothing that arrives here is trusted: a record of the wrong shape
is logged and skipped, and the reading goes on.
"""
import hashlib
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from deskwitness import safe
from deskwitness.archive import TASK, Archive, conclusion
from deskwitness.settings import STORE
from deskwitness.tree import Tree

RETRY_SECONDS = 5
RESULT_CHARS = 1500
MAX_LINE = 16 << 20  # The reader cuts larger records itself, so a longer line is not from our reader.
BEAT_SECONDS = 40  # The reader sends a line at least every 10 seconds. Without one, it is stuck.
ARTIFACT = re.compile(r"/app/\.noca_runs/workspace/[A-Za-z0-9][A-Za-z0-9_.-]*/artifacts/[A-Za-z0-9_-]+\.png")
PART_KINDS = {"thinking": "thinking", "text": "says", "tool-call": "action"}
ORDER_HINT = "When you call propose_plan, write each step's fields in this exact order: id, description, profile."
ENDED = {"succeeded", "failed", "stopped"}
NAME = re.compile(r"[0-9a-f]{16}")  # How the reader names a sandbox.
OURS = {"decision", "model"}  # Records that only this program writes: who answered a question, and what the model tap saw. The sandbox cannot add one.
LISTING_CHARS, PART_CHARS = 400_000, 4000  # How much of a page listing is read for names, and how much of one element.
ELEMENT = re.compile(r"\s*(?:\|[^|]*\|)?\[(\d+)\]<")

READER = r"""
import hashlib, json, sqlite3, sys, time
seq, known, old, beat, seen, step, ready = int(sys.argv[1]), sys.argv[2], None, 0, None, 0, False
BIG, MOST = 4000000, 12000000
def send(**line):  # A line that is longer than the other side accepts is never sent: it would end the reading there, and again after each restart.
    text = json.dumps(line)
    if len(text) > MOST: return False
    print(text, flush=True); return True
while True:  # The database is made by the first task, so a new sandbox has none.
    try:
        db = sqlite3.connect("file:/app/.noca_runs/tasks.sqlite3?mode=ro", uri=True)
        db.execute("select 1 from requests"); break
    except sqlite3.OperationalError: send(type="beat"); time.sleep(1)
while True:  # A sandbox that was made again starts counting from one, so its first record says which one this is.
    first = db.execute("select task_id, payload, (select payload from events where kind = 'progress' order by seq limit 1) from events order by seq limit 1").fetchone()
    if first and first[2]: break
    send(type="beat"); time.sleep(1)
name = hashlib.sha256(json.dumps(first).encode()).hexdigest()[:16]
if name != known: seq = 0
send(type="hello", name=name, seq=seq)
def small(result):  # What a step claims, and which tool calls it saw. The calls themselves are in the events.
    r = json.loads(result); o = r.get("output") if isinstance(r.get("output"), dict) else {}
    return {"status": r.get("status"), **{k: o.get(k) for k in ("conclusion", "facts", "evidence")},
            "observations": [{k: x.get(k) for k in ("id", "tool", "call_id", "artifacts")} for x in r.get("observations") or [] if isinstance(x, dict)]}
def one(seq, task, kind, payload):  # Only records that are objects are passed on.
    large = lambda: send(type="event", seq=seq, task=task, kind="audit", data={"event": "record_too_large", "error": "record_too_large", "bytes": len(payload)})
    if len(payload) > BIG: return large()
    data = json.loads(payload)
    if not isinstance(data, dict): return
    if kind == "progress" or kind == "audit" and data.get("event") != "model_request":
        send(type="event", seq=seq, task=task, kind=kind, data=data) or large()
    if kind == "response_recorded" or kind == "request_queued" and data.get("kind") == "replan":
        row = db.execute("select payload, response from requests where task_id = ? and id = ?", (task, data.get("request_id"))).fetchone()
        asked, said = (json.loads(row[0]), json.loads(row[1] or "{}")) if row else (None, None)
        if isinstance(asked, dict) and isinstance(said, dict): send(type="event", seq=seq, task=task, kind="person", data={**asked, **said, "request_id": data.get("request_id")})
while True:
    if time.time() - beat > 10: beat = time.time(); send(type="beat")
    now = db.execute("pragma data_version").fetchone()
    if now == seen: time.sleep(0.3); continue
    rows = db.execute("select seq, task_id, kind, payload from events where seq > ? order by seq limit 200", (seq,)).fetchall()
    for seq, task, kind, payload in rows:
        try: one(seq, task, kind, payload)
        except Exception: pass  # One record that cannot be read must not stop the others.
    if len(rows) == 200: continue
    for step, task, sid, result in db.execute("select rowid, task_id, id, result from steps where rowid > ? order by rowid", (step,)).fetchall():
        try: send(type="step", task=task, step=sid, row=step, data=small(result))
        except Exception: pass
    tasks = [(i, q, s, n, f if not f or len(f) < BIG else json.dumps({"conclusion": "(The final answer was too large to show.)"}))
             for i, q, s, n, f in db.execute("select id, query, status, used_requests, final from tasks order by rowid").fetchall()]
    asks = [a for a in db.execute("select task_id, id, payload from requests where status = 'pending' and kind = 'input'").fetchall() if len(a[2]) < BIG]
    if (tasks, asks) != old:
        old = (tasks, asks)
        if not send(type="tasks", tasks=tasks, asks=asks):  # Too much for one line, so the long texts are left out.
            send(type="tasks", asks=[a for a in asks if len(a[2]) < 100000], tasks=[(i, str(q)[:2000], s, n, f if not f or len(f) < 2000 else json.dumps(
                {"conclusion": "(The final answer was too large to show.)"})) for i, q, s, n, f in tasks])
    if not ready: ready = True; send(type="ready")
    seen = now  # Read before the rows, so a later change is never missed.
"""


def openshell(sandbox: str, *command: str) -> list[str]:
    """Command that runs something in NOCA's sandbox, with the OpenShell that NOCA installed."""
    found = sorted(Path.home().glob(".noca/openshell/v*/*/openshell"), key=lambda p: p.stat().st_mtime)
    if not found:
        raise RuntimeError("NOCA's OpenShell was not found. Run `noca gateway start` first.")
    return [str(found[-1]), "sandbox", "exec", "--no-tty", "-n", sandbox, "--", *command]


def pretty(value: object) -> str:
    if isinstance(value, str):
        try:
            value = safe.loads(value)
        except ValueError:
            return value
    return safe.dumps(value, indent=1, ensure_ascii=False)


def words(value: object) -> str:
    """Text for the page, whatever was sent."""
    return value if isinstance(value, str) else "" if value is None else pretty(value)


def parsed(args: object) -> dict:
    """Tool arguments arrive as a dict or as JSON text."""
    if isinstance(args, str):
        try:
            args = safe.loads(args)
        except ValueError:
            return {}
    return {k: v for k, v in args.items() if v is not None} if isinstance(args, dict) else {}


def elements_of(result: object) -> dict[int, str]:
    """Numbered page elements and their text, from the result of reading a page.

    The listing also holds the page's own text, so a page can write a line that looks like an element. A number that appears twice therefore gets
    no name: one of the two is not the element. The listing is read line by line and only up to a limit, so no text in it can make this slow.
    """
    state = result.get("result") if isinstance(result, dict) else None
    text = state.get("interactive_elements") if isinstance(state, dict) else None
    found: dict[int, str] = {}
    twice: set[int] = set()
    number: int | None = None
    part: list[str] = []
    size = 0

    def keep() -> None:
        match = re.match(r"(.*?)/?>(.*)", "\n".join(part)[:PART_CHARS], re.DOTALL) if number is not None else None
        if not match:
            return
        named = re.search(r"(?:aria-label|placeholder|title)=([^=]*?)(?= [\w-]+=|$)", match[1].strip())
        said = " ".join(re.sub(r"<!--.*?--!?>", "", match[2], flags=re.DOTALL).split())
        if number in found:
            twice.add(number)
        found[number] = (said or (named[1].strip() if named else ""))[:80]

    for line in (text if isinstance(text, str) else "")[:LISTING_CHARS].split("\n"):
        start = ELEMENT.match(line)
        if start:
            keep()
            number, part, size = (int(start[1]) if len(start[1]) <= 9 else None), [line[start.end():]], len(line)
        elif size < PART_CHARS:
            part.append(line)
            size += len(line) + 1
    keep()
    return {n: "" if n in twice else name for n, name in found.items()}


def failed(data: dict) -> str:
    """Why a finished tool call did not work, or ""."""
    result = data.get("result")
    if data.get("event") in ("tool_error", "tool_validation_error"):
        return words(data.get("error")) or "It did not work."
    if not isinstance(result, dict):
        return ""
    if result.get("success") is False or result.get("ok") is False:
        return (words(result.get("error")) or "The tool reported a failure.")[:300]
    code = result.get("return_code")
    return f"The command ended with code {code}." if isinstance(code, int) and code else ""


def clean_ask(payload: object, request: str) -> dict:
    """A question as NOCA saved it, in a shape the rest can rely on. Nothing is dropped: what does not fit is kept as it came, under `raw`."""
    if not isinstance(payload, dict):
        payload = {"question": words(payload)}
    calls, approvals = payload.get("approvals"), []
    for call in calls if isinstance(calls, list) else [calls] if calls else []:
        if not isinstance(call, dict):
            approvals.append({"tool": "unknown", "call_id": "", "args": {"raw": call}})
            continue
        args = call.get("args")
        if isinstance(args, str):
            try:
                read = safe.loads(args)
            except ValueError:
                read = None
            args = read if isinstance(read, dict) else {"raw": args}
        elif not isinstance(args, dict):
            args = {} if args is None else {"raw": args}
        approvals.append({**call, "tool": words(call.get("tool")) or "unknown", "call_id": words(call.get("call_id")), "args": args})
    return {**payload, "question": words(payload.get("question")), "approvals": approvals, "request_id": request}


def fingerprint(ask: dict) -> str:
    """One exact question: its id and everything it would do. An answer belongs to this, and to nothing else."""
    body = {"request_id": ask["request_id"], "question": ask.get("question") or "", "approvals": ask.get("approvals") or []}
    # Half a character pair, which JSON allows and UTF-8 does not, must not stop the questions of every task from being read.
    return hashlib.sha256(safe.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(errors="backslashreplace")).hexdigest()


def entries_of(kind: str, data: dict, who: dict | None = None) -> list[dict]:
    """What a person wants to read from one raw record."""
    name = data.get("event")
    base = {"time": data.get("timestamp") if isinstance(data.get("timestamp"), str) else None, "phase": data.get("phase") if isinstance(data.get("phase"), str) else None}
    if kind == "person":
        said, request = data.get("answer") or data.get("message"), data.get("request_id")
        by = (who or {}).get(request, "person") if isinstance(request, str) else "person"
        if said:
            return [{**base, "kind": "you", "who": by, "text": words(said).split("\n" + ORDER_HINT)[0]}]
        # A run from before decisions were recorded has only this to show that something was denied.
        return [{**base, "kind": "note", "text": "You denied this."}] if data.get("decision") == "deny" and request not in (who or {}) else []
    if kind == "decision":
        return [{**base, "kind": "decided", **{k: words(data.get(k)) for k in ("who", "answer", "mode", "problem")}}]
    if kind == "model":
        tries = data.get("tries") if isinstance(data.get("tries"), list) else []
        thrown = [t for t in tries if isinstance(t, dict) and not t.get("kept")]
        return [{**base, "kind": "asked_again", "times": len(thrown), "text": words(thrown[-1].get("problem"))}] if thrown else []
    if kind != "audit":
        return []
    if name == "model_response":
        response, out = data.get("response"), []
        parts = response.get("parts") if isinstance(response, dict) else None
        for part in parts if isinstance(parts, list) else []:
            if not isinstance(part, dict) or not isinstance(part.get("part_kind"), str):
                continue
            part_kind = PART_KINDS.get(part["part_kind"])
            if part_kind == "action":
                out.append({**base, "kind": "action", "tool": words(part.get("tool_name")) or "unknown", "args": parsed(part.get("args")), "call": words(part.get("tool_call_id")) or None})
            elif part_kind and part.get("content"):
                out.append({**base, "kind": part_kind, "text": words(part["content"])})
        return out
    if name == "tool_started":
        return [{**base, "kind": "ran", "call": words(data.get("call_id")) or None}]
    if name == "tool_finished":
        given = data.get("artifacts")
        shots = [a for a in given if isinstance(a, str) and ARTIFACT.fullmatch(a)] if isinstance(given, list) else []
        return [{**base, "kind": "result", "tool": words(data.get("tool")), "call": words(data.get("call_id")) or None, "problem": failed(data), "shots": shots,
                 "text": pretty(data.get("result"))[:RESULT_CHARS]}]
    if data.get("error"):
        return [{**base, "kind": "error", "name": words(name), "call": words(data.get("call_id")) or None, "text": words(data["error"])}]
    return []


def shape(line: object) -> str:
    """The kind of a line from the reader. Raises ValueError for a line the rest could not rely on."""
    if not isinstance(line, dict) or not isinstance(line.get("type"), str):
        raise ValueError("a line without a type")
    kind = line["type"]
    if kind in ("event", "step") and not (isinstance(line.get("task"), str) and TASK.fullmatch(line["task"]) and isinstance(line.get("data"), dict)):
        raise ValueError(f"a {kind} that is not an object of a known task")
    if kind == "event" and not (isinstance(line.get("seq"), int) and isinstance(line.get("kind"), str)):
        raise ValueError("an event without a number or a kind")
    if kind == "step" and not (isinstance(line.get("row"), int) and isinstance(line.get("step"), (str, int, type(None)))):
        raise ValueError("a step without a number or with a name that is no name")
    if kind == "tasks" and not (isinstance(line.get("tasks"), list) and isinstance(line.get("asks"), list)):
        raise ValueError("a task list that is not a list")
    if kind == "hello" and not (isinstance(line.get("name"), str) and NAME.fullmatch(line["name"])):
        raise ValueError("a greeting without a name of the form the reader makes")  # The name becomes an argument of the next reader.
    return kind


class Reading:
    """Turns the records of a run into what a person reads. It remembers the page the model read last, and who answered what."""

    def __init__(self) -> None:
        self.page: dict = {"seq": 0, "elements": {}}
        self.who: dict[str, str] = {}

    def entries(self, line: dict) -> list[dict]:
        data = line["data"]
        if data.get("event") == "tool_finished" and data.get("tool") == "browser":
            elements = elements_of(data.get("result"))
            if elements:
                self.page = {"seq": line["seq"], "elements": elements}
        if line["kind"] == "decision" and isinstance(data.get("request_id"), str):
            self.who[data["request_id"]] = words(data.get("who"))
        return [{**e, "seq": line["seq"], "label": self._label(e)} for e in entries_of(line["kind"], data, self.who)]

    def _label(self, entry: dict) -> str:
        index = (entry.get("args") or {}).get("index")
        return self.page["elements"].get(index, "") if isinstance(index, int) else ""


class Records:
    """Thread-safe store. `version` grows with every change; readers wait on `changed`."""

    def __init__(self, sandbox: Callable[[], str] = lambda: "agent", archive: Archive | None = None) -> None:
        self.sandbox, self.archive = sandbox, archive
        self.on_event: Callable[[str, int, dict], None] = lambda *_: None  # Only for what happens while we watch.
        self.changed = threading.Condition()
        self.ready = False  # The records from before we started have been read.
        self.version = 0
        self.connected = False
        self.tasks: tuple[dict, ...] = ()
        self.last_tool: dict = {}
        self.heard: dict[str, float] = {}  # When each task last did something.
        self.skipped = 0  # Lines that could not be used.
        self._lists: dict[str, list[dict]] = {}  # What each run did, in the order it happened. Only added to.
        self._trees: dict[str, Tree] = {}
        self._reading = Reading()
        self._unread: set[str] = set()  # Runs in our archive whose events were not read yet.
        self._loading = threading.RLock()
        self._asked: dict[str, float] = {}  # When each question was first seen.
        self._seq = 0
        self._name = ""
        self.closed = False
        self._gone: dict[str, dict] = {}  # Runs that are only in our own archive.
        self._process: subprocess.Popen | None = None
        if archive:
            self._load(archive)

    @property
    def page(self) -> dict:
        """The page the model read last."""
        return self._reading.page

    def _load(self, archive: Archive) -> None:
        """Runs from earlier, so that they can be looked at while NOCA is off. Their events are read when a run is opened."""
        self._name, self._seq = archive.position()
        for task in archive.runs():
            self._gone[task["id"]] = {**task, "query": words(task.get("query")), "status": words(task.get("status")), "final": task.get("final") if isinstance(task.get("final"), str) else None}
            self._unread.add(task["id"])
        self.tasks = tuple(self._gone.values())

    def _ensure(self, task: str) -> None:
        """Read a run's events from the archive, the first time something needs them."""
        if task not in self._unread:
            return
        with self._loading:
            if task not in self._unread:
                return
            reading, tree, found = Reading(), Tree(), []
            for line in self.archive.events(task):
                try:
                    found += reading.entries(line)
                    tree.event(line["kind"], line["data"], line["seq"])
                except Exception as error:  # noqa: BLE001 - one record that cannot be read must not hide the others.
                    print(f"records: skipped a saved record of {task}: {error!r}", file=sys.stderr, flush=True)
            for step in self.archive.steps(task):
                tree.result(step.get("step"), step.get("status"))
            with self.changed:
                self._lists[task] = found + self._lists.get(task, [])
                self._trees[task] = tree
                now = self.task(task)
                if now and now["status"] not in ENDED:
                    self._reading = reading  # The run goes on, so the reading goes on where it was.
                self._unread.discard(task)

    def entries_for(self, task: str) -> list[dict]:
        self._ensure(task)
        return self._lists.get(task, [])

    def tree(self, task: str) -> Tree:
        self._ensure(task)
        return self._trees.get(task) or Tree()

    def apply(self, line: dict, ours: bool = False) -> None:
        """Take in one line. Raises ValueError for a line of the wrong shape; nothing has changed then."""
        kind = shape(line)
        if kind == "event" and line["kind"] in OURS and not ours:
            raise ValueError(f"a {line['kind']} record that did not come from this program")
        if kind in ("event", "step"):
            self._ensure(line["task"])
        if self.archive:
            self.archive.keep(line)
        with self.changed:
            self.connected = self.connected or not ours
            if kind == "hello":
                if line["name"] != self._name:
                    self._name, self._seq = line["name"], 0
            elif kind == "ready":
                self.ready = True
            elif kind == "tasks":
                self._set_tasks(line)
            elif kind == "event":
                self._event(line)
            elif kind == "step":
                self._trees.setdefault(line["task"], Tree()).result(line.get("step"), line["data"].get("status"))
            self._bump()
        if kind == "event" and self.ready and not ours:
            self.on_event(line["task"], line["seq"], line["data"])

    def _set_tasks(self, line: dict) -> None:
        asks: dict[str, dict] = {}
        for item in line["asks"]:
            try:
                task, request, payload = item
                ask = clean_ask(safe.loads(payload) if isinstance(payload, str) else payload, words(request))
                asks[task] = {**ask, "fingerprint": fingerprint(ask), "asked_at": self._asked.setdefault(ask["request_id"], time.time())}
            except (ValueError, TypeError, RecursionError):
                self.skipped += 1
        self._asked = {k: v for k, v in self._asked.items() if k in {a["request_id"] for a in asks.values()}}
        now = []
        for item in line["tasks"]:
            try:
                name, query, status, calls, final = item
            except (ValueError, TypeError):
                self.skipped += 1
                continue
            if isinstance(name, str) and TASK.fullmatch(name):
                now.append({"id": name, "query": words(query), "status": words(status), "calls": calls if isinstance(calls, int) else 0,
                            "ask": asks.get(name), "final": conclusion(final)[0]})
        here = {t["id"] for t in now}
        self.tasks = tuple({**t, "status": t["status"] if t["status"] in ENDED else "stopped", "ask": None}
                           for i, t in self._gone.items() if i not in here) + tuple(now)

    def _event(self, line: dict) -> None:
        task, self._seq = line["task"], line["seq"]
        self.heard = {**self.heard, task: time.time()}
        data = line["data"]
        self._lists.setdefault(task, []).extend(self._reading.entries(line))
        self._trees.setdefault(task, Tree()).event(line["kind"], data, line["seq"])
        if data.get("event") in ("tool_finished", "tool_error"):
            self.last_tool = {"seq": line["seq"], "tool": data.get("tool"), "at": time.time()}

    def own(self, task: str, kind: str, data: dict) -> None:
        """A record of our own, such as who answered a question. It is kept with the run, in the place where it happened."""
        self.apply({"type": "event", "task": task, "seq": self._seq, "kind": kind, "data": {"timestamp": datetime.now(UTC).isoformat(), **data}}, ours=True)

    def decided(self, task: str, record: dict) -> None:
        """Write down who answered a question, before the answer is sent. Raises OSError when that is not possible."""
        record = {"timestamp": datetime.now(UTC).isoformat(), **record}
        if self.archive:
            self.archive.decide(task, record)
        self.own(task, "decision", record)

    def task(self, task_id: str) -> dict | None:
        return next((t for t in self.tasks if t["id"] == task_id), None)

    def poke(self) -> None:
        """Show a change that is not in NOCA's own records."""
        with self.changed:
            self._bump()

    def _bump(self) -> None:
        self.version += 1
        self.changed.notify_all()

    def follow(self) -> None:
        """Run until closed, reconnecting if the sandbox restarts or the reader stops."""
        while not self.closed:
            try:
                self._read()
            except Exception as error:  # noqa: BLE001 - whatever went wrong, connect again.
                print(f"records: {error!r}", file=sys.stderr, flush=True)
            with self.changed:
                self.connected = False
                self._bump()
            time.sleep(RETRY_SECONDS)

    def _read(self) -> None:
        sandbox = self.sandbox()
        self.ready = False
        # -I: the agent can write files in the sandbox, and Python must not load one of them in place of its own modules.
        with subprocess.Popen(openshell(sandbox, "python3", "-I", "-u", "-c", READER, str(self._seq), self._name or "-"),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=STORE.environment()) as process:
            self._process = process
            self.read_from(process)

    def read_from(self, process: subprocess.Popen) -> None:
        """Read lines until the reader ends. One line that cannot be used never ends the reading."""
        heard = [time.time()]

        def stuck() -> None:
            while process.poll() is None and not self.closed:
                if time.time() - heard[0] > BEAT_SECONDS:
                    print("records: the reader in the sandbox is silent, so it is started again", file=sys.stderr, flush=True)
                    return process.kill()
                time.sleep(1)
        threading.Thread(target=stuck, daemon=True).start()
        while line := process.stdout.readline(MAX_LINE):
            heard[0] = time.time()
            if self.closed:
                return process.kill()
            if not line.endswith(b"\n"):
                process.kill()  # The agent works in the sandbox, so it must not be able to fill this computer's memory.
                raise RuntimeError("the sandbox sent a line that is too long")
            try:
                found = safe.loads(line)
                if isinstance(found, dict) and found.get("type") == "beat":
                    continue
                self.apply(found)
            except Exception as error:  # noqa: BLE001 - log it and keep reading.
                self.skipped += 1
                print(f"records: skipped a line: {error!r}", file=sys.stderr, flush=True)

    def close(self) -> None:
        self.closed = True
        if self._process:
            self._process.kill()

    def forget(self, task_id: str) -> None:
        """After its recording was deleted. NOCA's own record, if there is one, stays in the list."""
        with self.changed:
            self._gone.pop(task_id, None)
            self._unread.discard(task_id)
            self._lists.pop(task_id, None)
            self._trees.pop(task_id, None)
            if not self.connected:
                self.tasks = tuple(t for t in self.tasks if t["id"] != task_id)
            self._bump()
