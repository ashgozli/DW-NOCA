# Changed from noca-ui by jpliem (https://github.com/jpliem/noca-ui, Apache-2.0). See NOTICE.
"""The connection to the VM: live mouse and target box, pictures of the desktop, and the finished files.

The agent controls the VM, so what the VM sends is checked for its shape and its size before it is used.
"""
import base64
import binascii
import json
import math
import re
import shlex
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from deskwitness import safe
from deskwitness.find import vm_runs
from deskwitness.settings import STORE, DeskSettings

MAX_LINE = 64 << 20
# The VM gets no way back to this computer: no agent (-a), no X11 (-x), and no forwarding that ~/.ssh/config may set for this host.
SSH = ["ssh", "-a", "-x", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=15", "-o", "StrictHostKeyChecking=yes",
       "-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no", "-o", "ForwardX11=no"]
OFFICE = {".docx", ".doc", ".odt", ".pptx", ".ppt", ".odp", ".xlsx", ".xls", ".ods", ".csv", ".rtf"}
RETRY_SECONDS = 5
FADE_SECONDS = 2.0
MAX_FILE = 200 << 20
MAX_ANSWER = 4 << 20  # A list of files, or a look at a few of them.
MAX_MARKS = 400
MAX_SCREEN = 20000
LABEL = 200

LIST = r"""
import json, os, sys
root = sys.argv[1]; out = []
for folder, _, names in os.walk(root):
    for name in names:
        path = os.path.join(folder, name)
        if name.startswith((".", "~$")) or os.path.islink(path): continue
        info = os.stat(path); out.append({"name": os.path.relpath(path, root), "size": info.st_size, "time": info.st_mtime})
print(json.dumps(sorted(out, key=lambda f: -f["time"])[:100]))
"""
# Looks at files a claim names. It changes nothing, and reads a little text only from normal files.
LOOK = r"""
import json, os, stat, sys, time
files = {}
for path in json.loads(sys.argv[1]):
    try: info = os.stat(path)
    except (FileNotFoundError, NotADirectoryError): files[path] = {"exists": False}; continue
    except OSError: files[path] = {"exists": False, "readable": False}; continue
    found = files[path] = {"exists": True, "folder": stat.S_ISDIR(info.st_mode), "size": info.st_size, "time": info.st_mtime}
    if stat.S_ISREG(info.st_mode):
        try:
            with open(path, "rb") as file: start = file.read(2000)
            if b"\0" not in start: found["start"] = start.decode("utf-8", "replace")
        except OSError: pass
print(json.dumps({"now": time.time(), "files": files}))
"""


SPOT = {"region": ("x", "y", "width", "height"), "point": ("x", "y")}


def target_of(tool: str, args: dict) -> dict | None:
    """Where an action will land: a page element to look up, or a point or area given by the model."""
    if tool == "browser" and args.get("index") is not None:
        return {"index": args["index"], "target_id": args.get("target_id")}
    if tool != "computer_action":
        return None
    actions = args.get("actions")
    for action in actions if isinstance(actions, list) else []:  # A refused call can hold anything.
        target = action.get("target") if isinstance(action, dict) else None
        if not isinstance(target, dict):
            continue
        for shape in ("region", "point"):
            # The VM's screenshots have the desktop's own size, so capture_px equals desktop pixels.
            spot = target.get(shape)
            if isinstance(spot, dict) and all(isinstance(spot.get(k), (int, float)) for k in SPOT[shape]):
                return {shape: spot}
    return None


def amount(value: object, most: float = MAX_SCREEN) -> float:
    """A coordinate or a size from the VM. Raises ValueError for anything else."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or abs(value) > most:
        raise ValueError("not a place on a screen")
    return value


def box_of(box: object) -> dict | None:
    """The place of a page element, as the VM helper found it."""
    if box is None:
        return None
    if not isinstance(box, dict) or isinstance(box.get("index"), bool) or not isinstance(box.get("index"), int):
        raise ValueError("a box without a number")
    return {**{k: amount(box.get(k)) for k in ("x", "y", "width", "height")}, "index": box["index"], "inside": bool(box.get("inside", True)),
            "label": str(box.get("label") or "")[:LABEL]}


def screen_of(screen: object) -> list[int]:
    if not isinstance(screen, list) or len(screen) != 2 or not all(isinstance(n, int) and not isinstance(n, bool) and 0 < n <= MAX_SCREEN for n in screen):
        raise ValueError("not a screen size")
    return screen


def seen_files(found: object, paths: list[str]) -> dict:
    """The VM's answer to LOOK, with only what was asked for and only values of the right kind."""
    if not isinstance(found, dict) or not isinstance(found.get("files"), dict):
        raise ValueError("The VM's answer was not understood.")
    now = amount(found.get("now"), 1e11)
    files = {}
    for path in paths:
        given = found["files"].get(path)
        if not isinstance(given, dict):
            raise ValueError("The VM's answer was not understood.")
        file: dict = {"exists": given.get("exists") is True}
        if given.get("readable") is False:
            file["readable"] = False
        if file["exists"]:
            file.update(folder=given.get("folder") is True, size=int(amount(given.get("size"), 1e15)), time=amount(given.get("time"), 1e11))
            if isinstance(given.get("start"), str):
                file["start"] = given["start"][:2000]
        files[path] = file
    return {"now": now, "files": files}


class VmLink:
    def __init__(self, settings: Callable[[], DeskSettings] = DeskSettings) -> None:
        self.settings = settings
        self.closed = False
        self._shots: dict[int, Callable[[bytes, dict], None]] = {}
        self._shot = 0
        self.changed = threading.Condition()
        self.version = 0
        self.state = {"connected": False, "mouse": None, "box": None, "marks": [], "screen": [1920, 1080]}
        self._process: subprocess.Popen | None = None
        self._writing = threading.Lock()
        self._target: dict | None = None
        self._clear: threading.Timer | None = None

    def aim(self, target: dict | None) -> None:
        """Show where the next action lands; None removes it after a moment so it can be seen."""
        with self.changed:
            if self._clear:
                self._clear.cancel()
                self._clear = None
            if target is None:
                if self._target is not None:
                    self._clear = threading.Timer(FADE_SECONDS, self._drop)
                    self._clear.daemon = True
                    self._clear.start()
                return
            if target == self._target:
                return
            self._target = target
        if "index" in target:
            self._send({"op": "track", **target})
        else:
            self._send({"op": "track"})
            spot = target.get("region") or {**target["point"], "width": 0, "height": 0}
            self._set(box={**spot, "inside": True, "label": ""})

    def ask_marks(self, indexes: list[int]) -> None:
        self._send({"op": "marks", "indexes": indexes})

    def shoot(self, use: Callable[[bytes, dict], None]) -> None:
        """Ask for a picture of the desktop. `use` gets it, with the box and pointer as they are now."""
        with self.changed:
            if not self.state["connected"]:
                return
            self._shot += 1
            number = self._shot
            about = {k: self.state[k] for k in ("box", "mouse", "screen")}
            self._shots = {**{k: v for k, v in self._shots.items() if k > number - 20}, number: lambda png: use(png, about)}
        self._send({"op": "shot", "id": number})

    def _drop(self) -> None:
        with self.changed:
            self._target = None
        self._send({"op": "track"})
        self._set(box=None, marks=[])

    def _send(self, command: dict) -> None:
        process = self._process
        if not process:
            return
        try:
            with self._writing:
                process.stdin.write(json.dumps(command).encode() + b"\n")
                process.stdin.flush()
        except (BrokenPipeError, ValueError):
            pass  # follow() is already reconnecting.

    def close(self) -> None:
        self.closed = True
        if self._process:
            self._process.kill()

    def _set(self, **change: object) -> None:
        with self.changed:
            if all(self.state.get(k) == v for k, v in change.items()):
                return
            self.state = {**self.state, **change}
            self.version += 1
            self.changed.notify_all()

    def apply(self, line: dict) -> None:
        """Take in one line from the helper in the VM. Raises ValueError for a line of the wrong shape."""
        kind = line.get("type") if isinstance(line, dict) else None
        if kind == "mouse":
            self._set(connected=True, mouse={"x": amount(line.get("x")), "y": amount(line.get("y"))}, screen=screen_of(line.get("screen")))
        elif kind == "shot":
            use = self._shots.pop(line.get("id"), None) if isinstance(line.get("id"), int) else None
            if use and isinstance(line.get("png"), str):  # Only pictures we asked for.
                try:
                    use(base64.b64decode(line["png"], validate=True))
                except (binascii.Error, OSError) as error:
                    print(f"picture: {error!r}", file=sys.stderr, flush=True)
        elif kind == "marks":
            marks = line.get("marks")
            self._set(marks=[box_of(m) for m in marks[:MAX_MARKS] if m is not None] if isinstance(marks, list) else [])
        elif kind == "box" and self._target and "index" in self._target:
            box = box_of(line.get("box"))
            # Keep the last place when the page has already moved on after a click.
            if box and box["index"] == self._target["index"]:
                self._set(box=box)

    def follow(self) -> None:
        source = (Path(__file__).parent / "vm_helper.py").read_text()
        while not self.closed:
            if not self.awake():
                time.sleep(RETRY_SECONDS)
                continue
            # -I, here and below: the agent can write files in the VM, and Python must not load one of them in place of its own modules.
            with subprocess.Popen(self.command("exec python3 -I -u -c " + shlex.quote(source)), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, env=STORE.environment()) as process:
                self._process = process
                if self._target and "index" in self._target:
                    self._send({"op": "track", **self._target})
                while line := process.stdout.readline(MAX_LINE):
                    if not line.endswith(b"\n"):
                        process.kill()  # The agent controls the VM, so it must not be able to fill this computer's memory.
                        break
                    try:
                        self.apply(safe.loads(line))
                    except Exception as error:  # noqa: BLE001 - one line that cannot be used must not end the connection.
                        print(f"vm: {error!r}", file=sys.stderr, flush=True)
                self._process = None
            self._set(connected=False)
            time.sleep(RETRY_SECONDS)

    def awake(self) -> bool:
        """Looking at a VM must not switch it on, and `multipass exec` would."""
        vm = self.settings().vm
        try:
            return self.state["connected"] or not vm.startswith("multipass:") or vm_runs(vm.removeprefix("multipass:"))
        except (RuntimeError, OSError):
            return False

    def command(self, script: str) -> list[str]:
        """Runs a shell script in the VM."""
        vm = self.settings().vm
        if vm.startswith("multipass:"):
            return ["multipass", "exec", vm.removeprefix("multipass:"), "--", "sh", "-c", script]
        return [*SSH, "--", vm, script]

    def run(self, script: str, timeout: int = 60, limit: int = MAX_ANSWER) -> bytes:
        """Run a script in the VM. It is stopped when it sends more than `limit` bytes."""
        if not self.awake():
            raise RuntimeError("The VM is off. Start it with: deskwitness up")
        code, out, err = safe.run(self.command(script), limit, timeout, STORE.environment())
        if code:
            raise RuntimeError(err.decode(errors="replace").strip()[-300:] or "the VM command failed")
        return out

    def folder(self, thread: str) -> str:
        return f"{self.settings().files_dir}/{thread}"

    def list_files(self, thread: str) -> list[dict]:
        found = safe.loads(self.run(f"python3 -I -c {shlex.quote(LIST)} {shlex.quote(self.folder(thread))}"))
        if not isinstance(found, list):
            raise ValueError("The VM's answer was not understood.")
        return [{"name": f["name"][:500], "size": int(amount(f.get("size"), 1e15)), "time": amount(f.get("time"), 1e11)}
                for f in found[:100] if isinstance(f, dict) and isinstance(f.get("name"), str)]

    def look(self, paths: list[str]) -> dict:
        """Whether these files exist, and when they changed. `offset` is how far the VM's clock is ahead."""
        before = time.time()
        found = seen_files(safe.loads(self.run(f"python3 -I -c {shlex.quote(LOOK)} {shlex.quote(json.dumps(paths))}")), paths)
        return {"at": time.time(), "offset": found["now"] - (before + time.time()) / 2, "files": found["files"]}

    def file_path(self, thread: str, name: str) -> str:
        if name.startswith("/") or re.search(r"(^|/)\.\.?(/|$)|[\x00-\x1f]", name):
            raise ValueError("bad file name")
        return f"{self.folder(thread)}/{name}"

    def read_file(self, thread: str, name: str) -> bytes:
        path = shlex.quote(self.file_path(thread, name))
        # The file was made by the model, so a link must not lead out of the task folder.
        inside = f'case "$(realpath -e -- {path})" in {shlex.quote(self.folder(thread) + "/")}*) ;; *) echo "not in the task folder" >&2; exit 1;; esac'
        return self.run(f"{inside}; test $(stat -c %s -- {path}) -le {MAX_FILE} && cat -- {path}", timeout=300, limit=MAX_FILE)

    def preview_pdf(self, thread: str, name: str) -> bytes:
        """Word, PowerPoint and Excel files as PDF, converted in the VM and kept until the file changes."""
        path = shlex.quote(self.file_path(thread, name))
        return self.run(f"""set -e; src="$(realpath -e -- {path})"
case "$src" in {shlex.quote(self.folder(thread) + "/")}*) ;; *) echo "not in the task folder" >&2; exit 1;; esac
key="$(sha256sum < "$src" | cut -c1-64)"; out="$HOME/.cache/noca-previews/$key"
if [ ! -s "$out.pdf" ]; then
  mkdir -p "$out"
  timeout 100 soffice -env:UserInstallation=file://$HOME/.cache/noca-preview-profile --headless --convert-to pdf --outdir "$out" "$src" >/dev/null 2>&1 || true
  mv "$out"/*.pdf "$out.pdf" 2>/dev/null || {{ echo "could not make a preview" >&2; exit 1; }}
  rmdir "$out"
fi
cat "$out.pdf" """, timeout=120, limit=MAX_FILE)
