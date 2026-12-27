"""Our own copy of each run: NOCA's records, a picture of the desktop after every action, and who decided what.

One folder per run, so that a run can be replayed while NOCA is off, and deleted for real:
    <data>/<sandbox>/<task>/  task.json  events.jsonl  decisions.jsonl  steps.json  shots.json  shots/12.png  seen/<name>.png  check.json
"""
import json
import os
import re
import shutil
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

from deskwitness import safe

PNG = b"\x89PNG\r\n\x1a\n"
MAX_PICTURE = 40 << 20
MAX_RUN = 256 << 20  # One run. A run that passes it keeps going, but is no longer recorded.
MAX_ALL = 4 << 30  # All runs of one agent.
TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
OWN_FILES = {"deleted.json", "position.json", "deleted.json.new", "position.json.new"}  # The archive's own files. A run cannot have one of these names.
SEEN = re.compile(r"[A-Za-z0-9_-]{1,128}\.png")
FULL_RUN = "This run passed the size limit for one recording, so the rest of it is not recorded."
FULL_ALL = "The recordings of this agent passed their size limit, so nothing more is recorded. Delete old recordings to go on."
FULL_DISK = "The recording could not be written (is the disk full?), so this run is not recorded any further."


write = safe.keep  # Readable only by this person, and never half written.


def read(path: Path, other: object) -> object:
    try:
        found = safe.loads(path.read_text())
    except (OSError, ValueError):
        return other
    return found if isinstance(found, type(other)) or other is None else other


def conclusion(final: object) -> tuple[str | None, dict | None]:
    """The agent's last words and its whole final answer, from the text NOCA saved. The agent wrote it, so it can have any shape."""
    if not final:
        return None, None
    try:
        whole = safe.loads(final) if isinstance(final, str) else final
    except ValueError:
        return str(final), None
    if not isinstance(whole, dict):
        return (None if whole is None else str(whole)), None
    said = whole.get("conclusion")
    return (said if isinstance(said, str) or said is None else safe.dumps(said)), whole


class Archive:
    def __init__(self, root: Path, max_run: int = MAX_RUN, max_all: int = MAX_ALL) -> None:
        self.root, self._lock = root, threading.RLock()
        self.max_run, self.max_all = max_run, max_all
        self._name, self._seq = "", 0
        self._tasks: dict[str, list] = {}
        self._sizes: dict[str, int] = {}
        self._all: int | None = None
        self._stopped: dict[str, str] = {}  # Why a run is no longer recorded.
        self._deleted: set[str] = set(read(root / "deleted.json", []))

    def folder(self, task: str) -> Path:
        if not isinstance(task, str) or not TASK.fullmatch(task) or task in OWN_FILES:
            raise ValueError("Unknown run.")
        return self.root / task

    def position(self) -> tuple[str, int]:
        """Which sandbox was read last, and how far."""
        saved = read(self.root / "position.json", {})
        try:
            self._name, self._seq = str(saved.get("name", "")), int(saved.get("seq", 0))
        except (TypeError, ValueError, AttributeError):
            self._name, self._seq = "", 0
        if not re.fullmatch(r"[0-9a-f]{16}", self._name):  # The name becomes an argument of the reader's command.
            self._name, self._seq = "", 0
        return self._name, self._seq

    def runs(self) -> Iterator[dict]:
        """Every kept run, oldest first. Their events are read when a run is opened."""
        found = [t for p in self.root.glob("*/task.json") if isinstance(t := read(p, None), dict) and isinstance(t.get("id"), str) and TASK.fullmatch(t["id"])]
        for task in sorted(found, key=lambda t: t.get("order") if isinstance(t.get("order"), int) else 0):
            yield {k: task.get(k) for k in ("id", "query", "status", "calls", "final")} | {"ask": None}

    def events(self, task: str) -> list[dict]:
        found = []
        try:
            with open(self.folder(task) / "events.jsonl", encoding="utf-8") as file:
                for line in file:
                    try:
                        event = safe.loads(line)
                    except ValueError:
                        continue  # Cut off, for example by a full disk.
                    if isinstance(event, dict) and isinstance(event.get("data"), dict) and isinstance(event.get("seq"), int) and isinstance(event.get("kind"), str):
                        found.append(event)
        except OSError:
            pass
        return found

    # Size. A run or an archive that is full stops recording, and says so on the page.

    def stopped(self, task: str) -> str:
        """Why this run is no longer recorded, or ""."""
        return self._stopped.get(task, "")

    def _fits(self, task: str, more: int) -> bool:
        if task in self._stopped:
            return False
        if task not in self._sizes:
            self._sizes[task] = sum(p.stat().st_size for p in self.folder(task).rglob("*") if p.is_file())
        if self._all is None:
            self._all = self.size()
        if self._sizes[task] + more > self.max_run or self._all + more > self.max_all:
            self._stopped[task] = FULL_RUN if self._sizes[task] + more > self.max_run else FULL_ALL
            print(f"archive: {task}: {self._stopped[task]}", file=sys.stderr, flush=True)
            return False
        self._sizes[task] += more
        self._all += more
        return True

    def keep(self, line: dict) -> None:
        """Save one line from the reader. A problem here must not stop the live view."""
        try:
            with self._lock:
                self._keep(line)
        except OSError as error:
            task = line.get("task")
            if isinstance(task, str):
                self._stopped.setdefault(task, FULL_DISK)
            print(f"archive: {error!r}", file=sys.stderr, flush=True)
        except Exception as error:  # noqa: BLE001 - whatever the sandbox sent, the live view goes on.
            print(f"archive: {error!r}", file=sys.stderr, flush=True)

    def _keep(self, line: dict) -> None:
        kind = line["type"]
        if kind == "hello" and line["name"] != self._name:
            self._name, self._seq = str(line["name"]), 0
            self._deleted.clear()  # Another sandbox, so the same names are other runs.
            self._save_deleted()
            self._position()
        elif kind == "event":
            if line["task"] in self._deleted:
                return
            folder = self.folder(line["task"])
            text = safe.dumps(line) + "\n"
            if self._fits(line["task"], len(text.encode())):
                safe.folder(folder)
                with os.fdopen(os.open(folder / "events.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as file:
                    file.write(text)
            self._seq = line["seq"]
        elif kind == "step":
            if line["task"] in self._deleted or not isinstance(line.get("data"), dict):
                return
            path = self.folder(line["task"]) / "steps.json"
            text = safe.dumps({**read(path, {}), str(int(line["row"])): {"step": line["step"], **line["data"]}}).encode()
            if self._fits(line["task"], 0):
                write(path, text)
        elif kind == "tasks":
            try:
                for order, task in enumerate(line["tasks"]):
                    try:  # One row that cannot be kept must not stop the rows after it.
                        if self._tasks.get(task[0]) != task and task[0] not in self._deleted:
                            name, query, status, calls, final = task
                            said, whole = conclusion(final)
                            write(self.folder(name) / "task.json", safe.dumps({"id": name, "query": str(query), "status": str(status), "calls": calls, "order": order,
                                                                              "final": said, "whole": whole}).encode())
                            self._tasks[name] = task
                    except (TypeError, ValueError, IndexError, KeyError) as error:
                        print(f"archive: a task that cannot be kept: {error!r}", file=sys.stderr, flush=True)
            finally:
                self._position()

    def _position(self) -> None:
        write(self.root / "position.json", json.dumps({"name": self._name, "seq": self._seq}).encode())

    def task(self, task: str) -> dict | None:
        return read(self.folder(task) / "task.json", None)

    def steps(self, task: str) -> list[dict]:
        saved = read(self.folder(task) / "steps.json", {})
        return [saved[k] for k in sorted((k for k in saved if k.isdigit()), key=int) if isinstance(saved[k], dict)]

    # Who decided. This file only grows, and only this program writes it.

    def decide(self, task: str, record: dict) -> None:
        with self._lock:
            folder = self.folder(task)
            if task in self._deleted:
                return
            safe.folder(folder)
            with os.fdopen(os.open(folder / "decisions.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as file:
                file.write(safe.dumps(record) + "\n")

    def decisions(self, task: str) -> list[dict]:
        try:
            lines = (self.folder(task) / "decisions.jsonl").read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        found = []
        for line in lines:
            try:
                found.append(safe.loads(line))
            except ValueError:
                continue
        return [d for d in found if isinstance(d, dict)]

    # Pictures. They come from the VM, which the agent controls, so only real PNG files under our own names are kept.

    def add_shot(self, task: str, seq: int, png: bytes, about: dict) -> None:
        if not png.startswith(PNG) or len(png) > MAX_PICTURE:
            return
        with self._lock:
            folder = self.folder(task)
            if not (folder / "events.jsonl").exists() or not self._fits(task, len(png)):
                return  # Deleted in the meantime, or full.
            write(folder / "shots" / f"{int(seq)}.png", png)
            write(folder / "shots.json", safe.dumps({**self.shots(task), str(int(seq)): about}).encode())

    def shots(self, task: str) -> dict[str, dict]:
        return {k: v for k, v in read(self.folder(task) / "shots.json", {}).items() if isinstance(v, dict)}

    def shot(self, task: str, seq: int) -> bytes:
        return (self.folder(task) / "shots" / f"{int(seq)}.png").read_bytes()

    def numbers(self, task: str) -> set[int]:
        """The numbers under which this run has a picture."""
        return {int(k) for k in self.shots(task) if k.isdigit()}

    def last_shot(self, task: str) -> int | None:
        """The newest picture of this run, if it has one."""
        return max(self.numbers(task), default=None)

    def seen(self, task: str, name: str) -> bytes | None:
        """A picture NOCA gave the model, if we have it."""
        path = self.folder(task) / "seen" / name
        return path.read_bytes() if SEEN.fullmatch(name) and path.exists() else None

    def add_seen(self, task: str, name: str, png: bytes) -> None:
        with self._lock:
            if SEEN.fullmatch(name) and png.startswith(PNG) and len(png) <= MAX_PICTURE and (self.folder(task) / "events.jsonl").exists() and self._fits(task, len(png)):
                write(self.folder(task) / "seen" / name, png)

    def check(self, task: str) -> dict | None:
        return read(self.folder(task) / "check.json", None)

    def save_check(self, task: str, check: dict) -> None:
        if (self.folder(task) / "events.jsonl").exists():
            write(self.folder(task) / "check.json", safe.dumps(check).encode())

    def size(self) -> int:
        return sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file())

    def delete(self, task: str) -> None:
        """Remove a recording, and remember it: NOCA still lists the task, and that must not bring the recording back."""
        with self._lock:
            folder = self.folder(task)
            if folder.is_dir() and not folder.is_symlink():
                shutil.rmtree(folder)
            self._tasks.pop(task, None)
            self._all = None
            self._sizes.pop(task, None)
            self._stopped.pop(task, None)
            self._deleted.add(task)
            self._save_deleted()

    def _save_deleted(self) -> None:
        if self.root.exists() or self._deleted:
            write(self.root / "deleted.json", json.dumps(sorted(self._deleted)).encode())
