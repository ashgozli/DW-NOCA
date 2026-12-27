"""The `deskwitness` command. The program people see is called DW-NOCA."""
import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit

from deskwitness import safe
from deskwitness.find import TooSlow, ask, find_desks, vm_runs
from deskwitness.settings import CONFIG, STORE, DeskSettings

ALIASES = ("noca/planning", "noca/general")
PROVIDER = "deskwitness"
ROUTER = Path.home() / ".noca/router.yaml"
KEEP = CONFIG / "router.before.yaml"  # NOCA's own routes, put back by `deskwitness down`.
STARTED = CONFIG / "started.json"  # What `up` started, so that `down` stops nothing else.
COLIMA = Path.home() / ".colima/default/docker.sock"
FREE_PERCENT = 25


def plain(text: str) -> str:
    """Text for the terminal. Some of it comes from the VM, and a control character in it could move the cursor or rewrite earlier lines."""
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "?", text)


def say(text: str) -> None:
    print(plain(text), flush=True)


def answers(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=3):
            return True
    except urllib.error.HTTPError:
        return True
    except OSError:
        return False


def ours(origin: str) -> bool:
    """Does the real page answer on its port? It proves it with a secret that only this person's files hold, so that a sign-in code is never sent to another program."""
    from deskwitness.server import DOOR
    question = secrets.token_urlsafe(16)
    try:
        with urllib.request.urlopen(f"{origin}/hello?q={question}", timeout=3) as reply:
            answer = json.loads(reply.read(4096)).get("proof")
    except (OSError, ValueError, AttributeError):
        return False
    return isinstance(answer, str) and DOOR.proven(question, answer, urlsplit(origin).port or 80)


def sign_in_link() -> str:
    from deskwitness import server
    if not ours(server.ORIGIN):
        raise RuntimeError(f"DW-NOCA does not run on {server.ORIGIN}, or another program uses its port. Start it with: deskwitness up")
    return server.link()


def show(link: str) -> bool:
    """Open the sign-in link in the browser without putting it on a command line, where other accounts on this computer could read it.

    On a Mac the link goes to the system over a pipe. Elsewhere every way to open a browser takes the link as an argument of a command,
    so there it is printed for the person to open. True if a browser was opened.
    """
    if sys.platform == "darwin" and re.fullmatch(r"[A-Za-z0-9:/?=._-]+", link):
        try:
            if not subprocess.run(["osascript"], input=f'open location "{link}"', capture_output=True, text=True, timeout=30).returncode:
                return True
        except (OSError, subprocess.TimeoutExpired):
            pass
    say(f"Open this link in your browser. It works once, for two minutes:\n{link}")
    return False


def started() -> list[str]:
    try:
        return json.loads(STARTED.read_text())
    except (OSError, ValueError):
        return []


def note(what: str) -> None:
    safe.keep(STARTED, json.dumps([*[s for s in started() if s != what], what]).encode())


def router_env() -> dict[str, str]:
    from deskwitness.server import TAP_TOKEN_FILE
    return {**STORE.environment(), "DESKWITNESS_TAP_KEY": STORE.token(TAP_TOKEN_FILE)}


def router_runs() -> bool:
    done = subprocess.run(["noca", "router", "status", "-o", "json"], capture_output=True, text=True, stdin=subprocess.DEVNULL, env=STORE.environment())
    try:
        return done.returncode == 0 and bool(json.loads(done.stdout).get("healthy"))
    except ValueError:
        return False


def start_gateway() -> None:
    """NOCA answers nothing about its sandboxes without its gateway, and that needs Docker."""
    if STORE.now.docker_host == f"unix://{COLIMA}" and subprocess.run(["colima", "status"], capture_output=True, env=STORE.environment()).returncode:
        say("Starting Colima")
        ask("colima", "start", "--activate=false", timeout=300)
        note("colima")
    try:
        ask("noca", "sandbox", "list")
    except RuntimeError:
        say("Starting NOCA's gateway")
        ask("noca", "gateway", "start", timeout=300)
        note("gateway")


def setup() -> None:
    """Fill in the settings from what is on this computer."""
    changes: dict = {}
    if not STORE.now.docker_host and not os.environ.get("DOCKER_HOST") and COLIMA.parent.exists() and shutil.which("colima", path=STORE.environment()["PATH"]):
        changes["docker_host"] = f"unix://{COLIMA}"
        STORE.save(changes)
    start_gateway()
    desks = find_desks()
    if not desks:
        raise RuntimeError("NOCA has no sandbox that is linked to a Linux VM. Make one first: https://github.com/NVIDIA/NOCA")
    changes["desks"] = [asdict(d) for d in desks]
    if not STORE.now.model_name:
        routes = [line.split(":", 1)[1].strip() for line in ROUTER.read_text().splitlines() if line.strip().startswith("model:")] if ROUTER.exists() else []
        if routes and answers("http://127.0.0.1:11434/api/version"):
            changes |= {"model_url": "http://127.0.0.1:11434/v1", "model_name": routes[0], "steady": True, "reasoning_effort": "none"}
    STORE.save(changes)
    say(f"Agents: {', '.join(d.sandbox for d in desks)}")
    say(f"Model:  {STORE.now.model_name or 'choose one in Settings'} at {STORE.now.model_url}")
    say("Next:   deskwitness up")


def enough_memory() -> bool:
    """NOCA, its VM and a local model together need a lot of memory."""
    if sys.platform != "darwin":
        return True
    found = subprocess.run(["memory_pressure"], capture_output=True, text=True).stdout.rpartition("free percentage:")[2].strip().rstrip("%")
    return not found.isdigit() or int(found) >= FREE_PERCENT


def connect_router(tap: str) -> None:
    """Send NOCA's model calls through DW-NOCA. The old routes are kept for `down`."""
    if ROUTER.exists() and PROVIDER not in ROUTER.read_text():
        safe.keep(KEEP, ROUTER.read_bytes())
    env = router_env()

    def router(*args: str, check: bool = True) -> bool:
        done = subprocess.run(["noca", "router", *args], capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env)
        if check and done.returncode:
            raise RuntimeError(f"noca router {args[0]}: {(done.stderr or done.stdout).strip()[-300:]}")
        return not done.returncode
    router("stop", check=False)
    options = ("--type", "local", "--base-url", tap, "--api-key-env", "DESKWITNESS_TAP_KEY")
    if not router("provider", "create", "--name", PROVIDER, *options, check=False):
        router("provider", "update", PROVIDER, *options)
    for alias in ALIASES:
        router("route", "remove", alias, check=False)
        router("route", "add", "--alias", alias, "--provider", PROVIDER, "--model", STORE.now.model_name or "chosen-in-deskwitness", "--timeout", "600")
    router("start")


def restore_router() -> bool:
    if not KEEP.exists():
        return False
    subprocess.run(["noca", "router", "stop"], capture_output=True, env=STORE.environment())
    KEEP.replace(ROUTER)
    return True


# NOCA's desktop can start before Linux has made the person's runtime folder. That folder then covers the desktop's
# accessibility socket, NOCA's computer service never gets ready, and `noca vm services start` waits for ever.
BUSY, LOCK = "another service operation is in progress", "/tmp/noca-service-lifecycle.lock"
DESKTOP = f"""systemctl cat noca-vnc >/dev/null 2>&1 || exit 0
socket="/run/user/$(id -u)/at-spi/bus_1"
seen() {{ for _ in $(seq "$1"); do [ -S "$socket" ] && return 0; sleep 1; done; return 1; }}
seen 15 && exit 0
fuser -k {LOCK} >/dev/null 2>&1  # An earlier start that waits for the broken desktop.
sudo -n systemctl restart noca-vnc noca-novnc && seen 30 && echo restarted && exit 0
echo "The VM's desktop does not start correctly." >&2; exit 1"""


def start_vm(sandbox: str, name: str) -> bool:
    """Switch the VM on and make sure its desktop is complete. True if the desktop had to be started again."""
    if not vm_runs(name):
        say(f"Starting the VM of {sandbox}")
        note(f"vm {name}")
        ask("multipass", "start", name, timeout=300)
    say("Checking the VM's desktop")
    again = "restarted" in ask("multipass", "exec", name, "--", "sh", "-c", DESKTOP, timeout=90)
    if again:
        say("The desktop had started too early, so it was started again")
    return again


def start_services(desk: DeskSettings, again: bool) -> None:
    say("Starting the agent's tools in the VM (up to 2 minutes)")
    vm = desk.noca_vm
    for left in reversed(range(30)):
        try:
            ask("noca", "vm", "services", "restart" if again else "start", vm, timeout=120)
            return
        except TooSlow:
            raise RuntimeError(f"The agent's tools in the VM did not get ready in 2 minutes. {not_ready(vm)}") from None
        except RuntimeError as error:
            if not left:
                raise
            if BUSY in str(error) and left < 24 and not again and desk.vm.startswith("multipass:"):
                say("An earlier start is still stuck in the VM, so it is ended first")
                ask("multipass", "exec", desk.vm.removeprefix("multipass:"), "--", "sh", "-c", f"fuser -k {LOCK} || true")
                again = True
            time.sleep(2)  # ssh is not there yet, or NOCA is busy.


def not_ready(vm: str) -> str:
    """Which of NOCA's services is the problem, in its own words."""
    try:
        services = json.loads(ask("noca", "vm", "services", "status", vm, "-o", "json", timeout=20)).get("services") or []
    except (RuntimeError, ValueError, AttributeError):
        return "NOCA could not say why."
    return "Not ready: " + (", ".join(f"{s.get('name')} ({s.get('diagnostic') or 'no reason given'})" for s in services if not s.get("ready")) or "nothing any more") + "."


def up(force: bool, open_page: bool) -> None:
    """Start everything NOCA needs, then the page. After a failure nothing is left half started."""
    from deskwitness import server
    if ours(server.ORIGIN):
        raise RuntimeError("DW-NOCA already runs. Open its page with: deskwitness open\nIf NOCA is off, stop that page first (Ctrl-C in its window), then run: deskwitness up")
    if answers(server.ORIGIN):
        raise RuntimeError(f"Another program uses {server.ORIGIN}. Stop it, or choose another port with DESKWITNESS_PORT.")
    if not force and not enough_memory():
        raise RuntimeError("Less than a quarter of the memory is free, so NOCA would stall. Close large programs or models first, or use --force.")
    done = False

    def ready() -> None:
        nonlocal done
        say("Connecting the model")
        if router_runs() and not KEEP.exists():
            note("router was on")
        connect_router(f"http://127.0.0.1:{server.TAP_PORT}")
        note("router")
        for desk in STORE.now.desks:
            again = desk.vm.startswith("multipass:") and start_vm(desk.sandbox, desk.vm.removeprefix("multipass:"))
            if desk.noca_vm:
                start_services(desk, again)
        done = True
        if open_page:
            show(server.link())
        say("Ready. Keep this window open. Stop with Ctrl-C, then `deskwitness down` frees the memory.")
    try:
        if not STORE.now.desks:
            setup()
        if "127.0.0.1:11434" in STORE.now.model_url and not answers("http://127.0.0.1:11434/api/version"):
            if sys.platform != "darwin" or subprocess.run(["open", "-gja", "Ollama"], capture_output=True).returncode:
                raise RuntimeError("Ollama does not run. Start it, then try again.")
            say("Starting Ollama")
        start_gateway()
        # A new key for the model tap at each start. NOCA's router gets it through its environment, and nobody has to see it.
        STORE.new_token(server.TAP_TOKEN_FILE)
        try:
            server.run(ready)
        finally:
            # The page has stopped, and with it the address NOCA's model calls were sent to. Its own routes go back at once,
            # so that no other program on that port can answer as the model.
            if done and restore_router():
                say("NOCA's own model routes are back")
    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired, KeyboardInterrupt) as error:
        if done:
            raise
        say(f"\nDW-NOCA did not start. {'You stopped it.' if isinstance(error, KeyboardInterrupt) else error}")
        say("Stopping what was already started, so that nothing is left running.")
        stop_all()
        sys.exit("To try again: deskwitness up")


def down() -> None:
    """Stop what `up` started, and give NOCA its own model routes back."""
    from deskwitness import server
    if ours(server.ORIGIN):
        raise RuntimeError("The page still runs. Stop it with Ctrl-C first.")
    stop_all()


def stop_all() -> None:
    had, left = started(), []
    if restore_router():
        say("NOCA's own model routes are back")
    if "router was on" in had:
        ask("noca", "router", "start")
    for item in reversed(had):
        try:
            if item.startswith("vm "):
                say("Stopping a VM")
                ask("multipass", "stop", item[3:], timeout=180)
            elif item == "gateway":
                ask("noca", "gateway", "stop", timeout=120)
            elif item == "colima":
                ask("colima", "stop", timeout=180)
        except (RuntimeError, OSError) as error:
            say(f"{item}: {error}")
            if item.startswith("vm "):  # Seen in a real run: Ubuntu's own updates held the VM on for eight minutes.
                say("A VM that is installing its own updates does not switch off until they are done. Wait a few minutes before you try again.")
            left.append(item)
    if left:
        safe.keep(STARTED, json.dumps(left[::-1]).encode())
        raise RuntimeError("Some parts still run. Try again with: deskwitness down")
    STARTED.unlink(missing_ok=True)
    say("Stopped")


def main() -> None:
    options = argparse.ArgumentParser(prog="deskwitness", description="DW-NOCA: watch, replay and check what NVIDIA NOCA agents do. Not made or endorsed by NVIDIA.")
    todo = options.add_subparsers(dest="do", metavar="command")
    todo.add_parser("setup", help="find your NOCA agents and local model, and save the settings")
    start = todo.add_parser("up", help="start NOCA and the page")
    start.add_argument("--force", action="store_true", help="start even when little memory is free")
    start.add_argument("--no-open", action="store_true", help="do not open the browser")
    todo.add_parser("down", help="stop what `up` started")
    todo.add_parser("serve", help="only the page, for a NOCA that already runs or to look at old runs (the default)")
    todo.add_parser("open", help="sign this computer's browser in and open the page")
    todo.add_parser("link", help="print a link that signs one browser in: it works once, for two minutes")
    prove = todo.add_parser("prove", help="for scripts/connect.sh: print what the running page must answer to a question, so that a connection to it can be checked")
    prove.add_argument("question")
    chosen = options.parse_args()
    from deskwitness import server
    try:
        if chosen.do == "open":
            return say("Opened in your browser.") if show(sign_in_link()) else None
        if chosen.do == "link":
            return say(sign_in_link())
        if chosen.do == "prove":
            if not re.fullmatch(r"[A-Za-z0-9_-]{16,200}", chosen.question):
                raise ValueError("The question must be 16 to 200 letters, digits, hyphens or underscores.")
            return say(server.DOOR.expected(chosen.question, server.PORT))
        if chosen.do == "setup":
            return setup()
        if chosen.do == "up":
            return up(chosen.force, not chosen.no_open)
        if chosen.do == "down":
            return down()
        server.run()
    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        sys.exit(plain(str(error)))


if __name__ == "__main__":
    main()
