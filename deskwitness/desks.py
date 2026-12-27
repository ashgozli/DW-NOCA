# Changed from noca-ui by jpliem (https://github.com/jpliem/noca-ui, Apache-2.0). See NOTICE.
"""One desk is one agent: its NOCA records, its VM, its tasks, its live reply and its recordings.

Each desk runs a few workers. A worker that stops for any reason is started again, and the page shows the agent as not connected meanwhile.
"""
import atexit
import base64
import json
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote

from deskwitness import claims, safe, vmlink
from deskwitness.archive import MAX_PICTURE, PNG, Archive
from deskwitness.chat import Chat, request_of, thread_of
from deskwitness.modeltap import LiveState
from deskwitness.records import ENDED, Records, openshell
from deskwitness.replay import OWN, replay
from deskwitness.settings import DATA, STORE, DeskSettings

QUIET_SECONDS = 300
TUNNEL_PORTS = range(8770, 8870)
RETRY_SECONDS = 5
VNC_PASSWORD_CHARS = 8
SETTLE_SECONDS = 0.35  # A click needs a moment before the screen shows what it did.
GLANCE_SECONDS = 4  # A preview on the canvas is at most this old while its agent works.
GLANCE_WAIT = 3


class Director:
    """Decides when the target box appears on the desktop and when it goes away."""

    def __init__(self, records: Records, vm: vmlink.VmLink) -> None:
        self.records, self.vm = records, vm
        self.marks_on = False
        self._call, self._tool, self._page = 0, 0, 0

    def step(self, live: dict) -> None:
        asked = next((t for t in map(self._asked, self.records.tasks) if t), None)
        tool = self.records.last_tool.get("seq", 0)
        if live["active"] and live["call"] != self._call:
            self._call = live["call"]
            self.vm.aim(None)  # The model is thinking again, so the last action is over.
        elif not live["active"] and live["call"] == self._call and live["tools"]:
            self._call = -live["call"]
            self.vm.aim(next((t for t in map(self._written, live["tools"]) if t), None))
        elif asked:
            self.vm.aim(asked)
        elif tool != self._tool:
            self.vm.aim(None)
        self._tool = tool
        page = self.records.page
        if self.marks_on and page["seq"] != self._page:
            self._page = page["seq"]
            self.vm.ask_marks(list(page["elements"]))

    def show_marks(self, on: bool) -> None:
        self.marks_on, self._page = on, 0
        if not on:
            self.vm.ask_marks([])

    @staticmethod
    def _asked(task: dict) -> dict | None:
        calls = (task["ask"] or {}).get("approvals") or []
        return next((t for t in (vmlink.target_of(c["tool"], c["args"]) for c in calls) if t), None)  # records.clean_ask gave them this shape.

    @staticmethod
    def _written(tool: dict) -> dict | None:
        try:
            args = safe.loads(tool["args"])
            return vmlink.target_of(tool["name"], args) if isinstance(args, dict) else None
        except (ValueError, AttributeError, TypeError, KeyError):
            return None  # Not a complete action.


class Tunnel:
    """NOCA's own tunnel to the VM's desktop, kept open while we run."""

    def __init__(self, vm: str) -> None:
        self.vm, self.port, self.closed = vm, free_port(), False
        self._process: subprocess.Popen | None = None
        self._password: str | None = None

    @property
    def url(self) -> str:
        return f"http://localhost:{self.port}"

    def follow(self) -> None:
        while not self.closed:
            with subprocess.Popen(["noca", "vm", "tunnel", self.vm, "--local-port", str(self.port)], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=STORE.environment()) as self._process:
                pass
            time.sleep(RETRY_SECONDS)

    def password(self) -> str:
        """NOCA keeps the desktop password, so there is no second copy of it here."""
        if self._password is None:
            _, out, _ = safe.run(["noca", "vm", "credentials", self.vm], 64 << 10, 30, STORE.environment())
            found = re.search(r"(?m)^VNC_PASSWORD\s+(\S+)", out.decode(errors="replace"))
            if not found:
                return ""
            self._password = found[1]
        return self._password

    def close(self) -> None:
        self.closed = True
        if self._process:
            self._process.terminate()


_taken: set[int] = set()


def free_port() -> int:
    for port in TUNNEL_PORTS:
        with socket.socket() as probe:
            if port not in _taken and probe.connect_ex(("127.0.0.1", port)):
                _taken.add(port)
                return port
    raise RuntimeError("No free port for the desktop.")


class Desk:
    def __init__(self, settings: DeskSettings, data: Path = DATA) -> None:
        self.settings, self.id = settings, settings.sandbox
        self.archive = Archive(data / settings.sandbox)
        self.records = Records(lambda: settings.sandbox, self.archive)
        self.vm = vmlink.VmLink(lambda: settings)
        self.chat = Chat(self.records, self.vm, settings.sandbox)
        self.live = LiveState()
        self.director = Director(self.records, self.vm)
        self.tunnel = Tunnel(settings.noca_vm) if settings.noca_vm and not settings.desktop_url else None
        self.closed = False
        self.records.on_event = self.record
        self._statuses = {t["id"]: t["status"] for t in self.records.tasks}
        self._looking = threading.Lock()
        self._checks: dict[str, dict | None] = {}
        self._down: dict[str, str] = {}  # Workers that stopped, and why. Each is started again.
        self._glancing = threading.Lock()
        self._glance: tuple[float, bytes] = (0, b"")

    def begin(self) -> None:
        works = [(self.records.follow, "the reading of NOCA's records"), (self.vm.follow, "the connection to the VM"), (self.chat.watch, "the answering of questions"),
                 (self._direct, "the target on the desktop"), (self._watch_ends, "the check of finished runs"), *([(self.tunnel.follow, "the tunnel to the desktop")] if self.tunnel else [])]
        for work, name in works:
            threading.Thread(target=self.keep, args=(work, name), daemon=True, name=f"{self.id} {name}").start()

    def keep(self, work, name: str, pause: float = RETRY_SECONDS) -> None:
        """Run a worker for as long as this desk is open. If it stops, say so on the page and start it again."""
        while not self.closed:
            try:
                work()
                problem = "it ended"
            except Exception as error:  # noqa: BLE001 - whatever stopped it, it is started again.
                problem = repr(error)
            if self.closed:
                return
            print(f"{self.id}: {name} stopped ({problem}); starting it again", file=sys.stderr, flush=True)
            self._down = {**self._down, name: problem}
            self.records.poke()
            time.sleep(pause)
            self._down = {k: v for k, v in self._down.items() if k != name}
            self.records.poke()

    @property
    def connected(self) -> bool:
        """NOCA's records are being read, and every worker of this desk runs."""
        return self.records.connected and not self._down

    @property
    def down(self) -> list[str]:
        return sorted(self._down)

    def close(self) -> None:
        self.closed = self.chat.closed = True
        for part in (self.records, self.vm, *([self.tunnel] if self.tunnel else [])):
            part.close()
        self.records.poke()

    def _direct(self) -> None:
        version = -1
        while not self.closed:
            version, live = self.live.wait(version, 0.2)
            self.director.step(live)

    @property
    def desktop_url(self) -> str:
        return self.tunnel.url if self.tunnel else self.settings.desktop_url

    def view_url(self) -> str:
        password = STORE.secret(f"vnc.{self.id}.pass") or (self.tunnel.password() if self.tunnel else "")
        return f"{self.desktop_url}/vnc.html?autoconnect=1&reconnect=1&resize=scale&view_only=1#password={quote(password[:VNC_PASSWORD_CHARS], safe='')}"

    # What happened

    def threads(self) -> list[dict]:
        threads: dict[str, dict] = {}
        for task in self.records.tasks:
            thread = thread_of(task["id"])
            title = threads[thread]["title"] if thread in threads else request_of(task["query"])[:90]
            threads = {**threads, thread: {"id": thread, "title": title, "status": task["status"], "task": task["id"],
                                           "ended": task["status"] in ENDED, "asks": bool(task["ask"])}}
        return [t for t in reversed(threads.values()) if t["id"] not in self.chat.cleared or not t["ended"]]

    def parts(self, thread: str) -> list[dict]:
        return [{**t, **self.chat.view(t), "query": request_of(t["query"]), "quiet": self.quiet(t), "check": (self.checked(t["id"]) or {}).get("counts")} for t in self.records.tasks if thread_of(t["id"]) == thread]

    def quiet(self, task: dict) -> bool:
        """A task that should be working but shows no sign of it, for example because its run was cut off."""
        return (task["status"] in ("running", "planning", "pausing") and not self.live.wait(-1, 0)[1]["active"]
                and time.time() - self.records.heard.get(task["id"], time.time()) > QUIET_SECONDS)

    def summary(self) -> dict:
        """One agent on the canvas: its task, the parts of its plan, and the newest picture of its desktop."""
        task = next((t for t in reversed(self.records.tasks) if t["status"] not in ENDED), None) or (self.records.tasks or (None,))[-1]
        live = self.live.wait(-1, 0)[1]
        found = {"id": self.id, "connected": self.connected, "down": self.down, "vm": self.vm.state["connected"], "desktop": self.desktop_url, "thinking": live["active"],
                 "runs": len(self.records.tasks), "task": None, "doing": None, "ask": None, "tree": None, "shot": None, "check": None, "recording_stopped": ""}
        if not task:
            return found
        name, ask = task["id"], task["ask"]
        doing = next((e for e in reversed(self.records.entries_for(name)) if e["kind"] == "action"), None)
        calls = (ask or {}).get("approvals") or []
        pictures = self.archive.numbers(name)
        shot = max(pictures, default=None)
        return {**found, "task": {"id": name, "thread": thread_of(name), "title": request_of(task["query"])[:140], "status": task["status"],
                                  "asks": bool(ask), "ended": task["status"] in ENDED, "quiet": self.quiet(task), **{k: v for k, v in self.chat.view(task).items() if k in ("reason", "working")}},
                "doing": doing and {"tool": doing["tool"], "args": doing["args"], "label": doing["label"]},
                "ask": ask and {"question": (ask.get("question") or "")[:300], "calls": len(calls), "first": calls[0] if calls else None, "asked_at": ask.get("asked_at")},
                "tree": self.records.tree(name).view(task["status"], bool(ask), pictures), "shot": shot is not None and {"task": name, "seq": shot},
                "check": (self.checked(name) or {}).get("counts") if task["status"] in ENDED else None, "recording_stopped": self.archive.stopped(name)}

    def glance(self) -> bytes:
        """A picture of the desktop as it is now, for a preview. At most one is taken every few seconds, however many pages ask."""
        with self._glancing:
            at, png = self._glance
            if time.time() - at < GLANCE_SECONDS or not self.vm.state["connected"]:
                return png
            done = threading.Event()

            def use(found: bytes, _: dict) -> None:
                if found.startswith(PNG) and len(found) <= MAX_PICTURE:
                    self._glance = (time.time(), found)
                done.set()
            self.vm.shoot(use)
            done.wait(GLANCE_WAIT)
            if not done.is_set():
                self._glance = (time.time(), png)  # Not asked again at once: the VM is busy.
            return self._glance[1]

    # Recording

    def record(self, task: str, seq: int, data: dict) -> None:
        """A picture before the first action, and one after each action that can change the desktop."""
        first = data.get("reason") == "plan_activated"
        if STORE.now.record and (first or data.get("event") in ("tool_finished", "tool_error") and data.get("tool") not in OWN):
            wait = 0 if first else SETTLE_SECONDS
            timer = threading.Timer(wait, self.vm.shoot, [lambda png, about: self.archive.add_shot(task, seq, png, about)])
            timer.daemon = True
            timer.start()

    def seen(self, path: str) -> bytes:
        """A picture NOCA gave the model. It is kept here after the first look."""
        task, _, name = path.removeprefix("/app/.noca_runs/workspace/").partition("/artifacts/")
        image = self.archive.seen(task, name)
        if image is None:
            # The agent works in that sandbox, so the answer is limited in size and must be a real picture.
            code, out, _ = safe.run(openshell(self.id, "base64", "-w0", path), MAX_PICTURE * 4 // 3 + 1024, 60, STORE.environment())
            try:
                image = base64.b64decode(out, validate=True)
            except ValueError:
                image = b""
            if code or not image.startswith(PNG):
                raise RuntimeError("the screenshot is gone")
            self.archive.add_seen(task, name, image)
        return image

    def replay(self, task: str) -> dict:
        found = self.records.task(task)
        if not found:
            raise ValueError("Unknown run.")
        saved = self.archive.task(task) or {}
        made = replay({**found, "query": request_of(found["query"])}, self.archive.events(task), self.archive.shots(task), self.archive.decisions(task), self.archive.stopped(task))
        return {**made, "ended": found["status"] in ENDED, "check": self.checked(task), "request": saved.get("query") if isinstance(saved.get("query"), str) else found["query"]}

    # Checking

    def checked(self, task: str) -> dict | None:
        if task not in self._checks:
            saved = self.archive.task(task)
            if not saved or saved.get("status") not in ENDED:
                return None
            try:
                self._checks[task] = claims.check(saved, self.archive.events(task), self.archive.steps(task), self.looked(task)) if saved.get("whole") else None
            except Exception as error:  # noqa: BLE001 - the agent wrote what is checked here. The run must still open, and must say that it was not checked.
                print(f"check: {task}: {error!r}", file=sys.stderr, flush=True)
                self._checks[task] = claims.unchecked("its records have a form that was not expected.")
        return self._checks[task]

    def looked(self, task: str) -> dict | None:
        """What was saved of the last look into the VM, if it still has the right form."""
        saved = self.archive.check(task)
        try:
            return {"at": float(saved["at"]), "offset": float(saved["offset"]), "files": vmlink.seen_files({"now": 0, "files": saved["files"]}, list(saved["files"]))["files"]} if saved else None
        except (KeyError, TypeError, ValueError):
            return None

    def look(self, task: str) -> dict | None:
        """Look in the VM at the files this run talks about, and check its claims again."""
        saved = self.archive.task(task)
        if not saved or not saved.get("whole"):
            raise ValueError("This run made no claims.")
        with self._looking:
            paths = claims.wanted_paths(saved, self.archive.steps(task))
            looked = self.vm.look(paths) if paths else {"at": time.time(), "offset": 0, "files": {}}  # Checked for its form in VmLink.look, before it is saved.
            self.archive.save_check(task, looked)
            self._checks.pop(task, None)
        self.records.poke()
        return self.checked(task)

    def _watch_ends(self) -> None:
        """Look at the files as soon as a run ends, before anything else can change them."""
        version = -1
        while not self.closed:
            with self.records.changed:
                self.records.changed.wait_for(lambda: self.records.version != version or self.closed)
                version, tasks, ready = self.records.version, self.records.tasks, self.records.ready
            for task in tasks:
                before = self._statuses.get(task["id"])
                self._statuses[task["id"]] = task["status"]
                if ready and before and before not in ENDED and task["status"] in ENDED and self.vm.state["connected"]:
                    try:
                        self.look(task["id"])
                    except Exception as error:  # noqa: BLE001 - a run that cannot be looked at must not end the looking at the next ones.
                        print(f"check: {error!r}", file=sys.stderr, flush=True)

    def delete(self, task: str) -> None:
        """Delete our recording of one run. NOCA has its own records."""
        found = self.records.task(task)
        if found and found["status"] not in ENDED:
            raise RuntimeError("This run has not ended. Stop it first.")
        self.archive.delete(task)
        self._checks.pop(task, None)
        self.records.forget(task)


def squeezed(text: str) -> str:
    return re.sub(r"\\+[nrt]?|[^A-Za-z0-9\\]+", "", text)


class Desks:
    """All agents. Changing the settings opens and closes them."""

    def __init__(self) -> None:
        self.all: dict[str, Desk] = {}
        self.nobody = LiveState()
        self._lock = threading.Lock()
        atexit.register(self.close)

    def update(self) -> None:
        safe.folder(DATA)
        DATA.chmod(0o700)
        with self._lock:
            wanted = {d.sandbox: d for d in STORE.now.desks}
            for name, desk in list(self.all.items()):
                if wanted.get(name) != desk.settings:
                    desk.close()
                    self.all = {k: v for k, v in self.all.items() if k != name}
            for name, settings in wanted.items():
                if name not in self.all:
                    desk = Desk(settings)
                    self.all = {**self.all, name: desk}
                    desk.begin()
            self.all = {name: self.all[name] for name in wanted}

    def get(self, name: str) -> Desk:
        desk = self.all.get(name) if name else next(iter(self.all.values()), None)
        if not desk:
            raise ValueError("Unknown agent." if name else "No agent is set up yet. Open Settings.")
        return desk

    def watcher(self, request: dict) -> LiveState:
        """Whose model call this is. NOCA does not say, but the call carries the request the agent works on."""
        busy = [(d, t) for d in self.all.values() for t in d.records.tasks if t["status"] not in ENDED]
        if len(self.all) == 1:
            return next(iter(self.all.values())).live
        if len({d.id for d, _ in busy}) > 1:
            text = squeezed(json.dumps(request.get("messages")))
            busy = [(d, t) for d, t in busy if squeezed(request_of(t["query"]))[:120] in text]
        return busy[0][0].live if len({d.id for d, _ in busy}) == 1 else self.nobody

    def noted(self, live: LiveState, record: dict) -> None:
        """Keep the record of one model call with the run it belongs to."""
        desk = next((d for d in self.all.values() if d.live is live), None)
        if not desk:
            return
        tries = record.get("tries") if isinstance(record.get("tries"), list) else []
        kept = next((t for t in reversed(tries) if isinstance(t, dict) and t.get("kept")), None) or {}
        desk.chat.hear((kept.get("reply") or {}).get("tools") if isinstance(kept.get("reply"), dict) else None)
        task = next((t for t in reversed(desk.records.tasks) if t["status"] not in ENDED), None)
        if task:
            desk.records.own(task["id"], "model", record)
        else:
            desk.records.poke()

    def close(self) -> None:
        for desk in self.all.values():
            desk.close()
