"""Starting and stopping must leave NOCA as it was."""
import http.client
import json
import os
import signal
import stat
import subprocess
import sys
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from deskwitness import cli, door, find, server, vmlink
from deskwitness.settings import DeskSettings

OLD = "routes:\n  model: old\n"


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """A pretend NOCA router and VM. `mac.ran` lists the commands."""
    router, ran = tmp_path / "router.yaml", []
    router.write_text(OLD)
    for name, value in {"CONFIG": tmp_path, "ROUTER": router, "KEEP": tmp_path / "before.yaml", "STARTED": tmp_path / "started.json"}.items():
        monkeypatch.setattr(cli, name, value)

    def run(command, **options):
        ran.append((command, options.get("env") or {}))
        if command[1:3] == ["provider", "create"] or command[1:4] == ["router", "provider", "create"]:
            router.write_text("provider: deskwitness\n")
        return SimpleNamespace(returncode=0, stdout="{}", stderr="")
    monkeypatch.setattr(cli.subprocess, "run", run)
    says = {}  # What a command answers: text, or an error to raise.

    def ask(*command, **_):
        ran.append((list(command), {}))
        line = " ".join(command)
        found = next((v for k, v in says.items() if line.startswith(k)), "")
        if isinstance(found, list):
            found = found.pop(0) if len(found) > 1 else found[0]
        if isinstance(found, Exception):
            raise found
        return found
    monkeypatch.setattr(cli, "ask", ask)
    monkeypatch.setattr(find, "ask", ask)
    monkeypatch.setattr(cli.time, "sleep", lambda _: None)
    monkeypatch.setattr(cli.STORE, "now", replace(cli.STORE.now, desks=(DeskSettings(sandbox="agent", vm="multipass:one", noca_vm="one", desktop_url=""),)))
    monkeypatch.setattr(cli, "enough_memory", lambda: True)
    monkeypatch.setattr(cli, "answers", lambda url: "11434" in url)
    monkeypatch.setattr(cli, "ours", lambda _: False)
    monkeypatch.setattr(server, "run", lambda ready: ready())
    return SimpleNamespace(router=router, ran=ran, says=says, folder=tmp_path, commands=lambda: [" ".join(c) for c, _ in ran])


def test_down_gives_noca_its_own_routes_back(mac):
    cli.connect_router("http://127.0.0.1:8766")
    assert "deskwitness" in mac.router.read_text() and cli.KEEP.read_text() == OLD and cli.KEEP.stat().st_mode & 0o077 == 0
    cli.connect_router("http://127.0.0.1:8766")  # A second start must not save our own routes as the old ones.
    assert cli.KEEP.read_text() == OLD
    cli.down()
    assert mac.router.read_text() == OLD and not cli.KEEP.exists()


def test_the_key_is_never_part_of_a_command(mac):
    cli.connect_router("http://127.0.0.1:8766")
    key = cli.STORE.token(server.TAP_TOKEN_FILE)
    assert key not in " ".join(mac.commands()) and any(env.get("DESKWITNESS_TAP_KEY") == key for _, env in mac.ran)


def test_down_stops_only_what_up_started(mac):
    cli.down()
    assert not any("stop" in c for c in mac.commands())
    for what in ("colima", "vm one"):
        cli.note(what)
    assert json.loads(cli.STARTED.read_text()) == ["colima", "vm one"] and cli.STARTED.stat().st_mode & 0o077 == 0
    cli.down()
    assert [c for c in mac.commands() if "stop" in c] == ["multipass stop one", "colima stop"]


def test_down_waits_for_the_page_to_stop(mac, monkeypatch):
    monkeypatch.setattr(cli, "ours", lambda _: True)
    with pytest.raises(RuntimeError, match="still runs"):
        cli.down()


def test_up_does_not_take_another_program_on_its_port_for_the_page(mac, monkeypatch):
    monkeypatch.setattr(cli, "answers", lambda _: True)
    with pytest.raises(RuntimeError, match="Another program uses"):
        cli.up(False, False)
    monkeypatch.setattr(cli, "ours", lambda _: True)
    with pytest.raises(RuntimeError, match="already runs"):
        cli.up(False, False)
    assert mac.commands() == []  # Nothing was started or changed.


def test_each_start_makes_a_new_key_for_the_model_tap(mac):
    mac.says["multipass info"] = "one,Running"
    before = cli.STORE.token(server.TAP_TOKEN_FILE)
    cli.up(False, False)
    after = cli.STORE.token(server.TAP_TOKEN_FILE)
    assert after != before and any(env.get("DESKWITNESS_TAP_KEY") == after for _, env in mac.ran)
    assert not any(env.get("DESKWITNESS_TAP_KEY") == before for _, env in mac.ran)


class Imitation(BaseHTTPRequestHandler):
    """Another program on the page's port. It answers everything, and it would like to get a sign-in code."""
    got: list = []

    def do_GET(self):
        self.got.append(self.path)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"proof": "0" * 64}).encode())

    def log_message(self, *_):
        pass


@pytest.fixture
def port(tmp_path, monkeypatch):
    """Runs a server on a free port, and makes that port the page's."""
    monkeypatch.setattr(server, "DOOR", door.Door(tmp_path / "config"))
    running = []

    def start(handler):
        site = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        running.append(site)
        monkeypatch.setattr(server, "PORT", site.server_port)
        monkeypatch.setattr(server, "ORIGIN", f"http://127.0.0.1:{site.server_port}")
        return server.ORIGIN
    yield start
    for site in running:
        site.shutdown()


def test_a_sign_in_link_is_only_made_for_the_real_page(port, capsys, monkeypatch):
    origin = port(Imitation)
    server.DOOR.announce()
    assert cli.answers(origin) and not cli.ours(origin)
    monkeypatch.setattr(cli.sys, "argv", ["deskwitness", "link"])
    with pytest.raises(SystemExit, match="does not run"):
        cli.main()
    assert capsys.readouterr().out == "" and not (server.DOOR.folder / door.CODES).exists()  # No code was made, so none could be sent anywhere.
    assert Imitation.got and not any("key=" in path for path in Imitation.got)


def test_the_link_command_prints_a_link_that_works_once(port, capsys, monkeypatch):
    origin = port(server.Handler)
    server.DOOR.announce()
    assert cli.ours(origin)
    monkeypatch.setattr(cli.sys, "argv", ["deskwitness", "link"])
    cli.main()
    link = capsys.readouterr().out.strip()
    assert link.startswith(origin + "/?key=")

    def status() -> int:
        connection = http.client.HTTPConnection(origin.split("//")[1], timeout=5)
        connection.request("GET", link.removeprefix(origin))
        return connection.getresponse().status
    assert [status(), status()] == [303, 401]


def test_open_gives_the_link_to_the_browser_and_never_puts_it_on_a_command_line(port, capsys, monkeypatch):
    port(server.Handler)
    server.DOOR.announce()
    ran = []

    def run(command, **options):
        ran.append((command, options.get("input")))
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(cli.subprocess, "run", run)
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    monkeypatch.setattr(cli.sys, "argv", ["deskwitness", "open"])
    cli.main()
    (command, given), = ran
    assert command == ["osascript"] and given.startswith(f'open location "{server.ORIGIN}/?key=') and given.endswith('"')  # Other accounts can read a command, not what is written to it.
    assert "key=" not in capsys.readouterr().out


@pytest.mark.parametrize(("system", "code"), [("linux", 0), ("darwin", 1)])
def test_open_prints_the_link_where_it_cannot_open_it_safely(port, capsys, monkeypatch, system, code):
    port(server.Handler)
    server.DOOR.announce()
    ran = []
    monkeypatch.setattr(cli.subprocess, "run", lambda command, **_: ran.append(command) or SimpleNamespace(returncode=code, stdout="", stderr=""))
    monkeypatch.setattr(cli.sys, "platform", system)
    monkeypatch.setattr(cli.sys, "argv", ["deskwitness", "open"])
    cli.main()
    out = capsys.readouterr().out
    assert "Open this link in your browser" in out and f"{server.ORIGIN}/?key=" in out and "Opened in your browser" not in out
    assert not any("key=" in " ".join(command) for command in ran)


def test_prove_says_what_the_real_page_answers(port, capsys, monkeypatch):
    origin = port(server.Handler)
    server.DOOR.announce()
    question = "q" * 24
    monkeypatch.setattr(cli.sys, "argv", ["deskwitness", "prove", question])
    cli.main()
    expected = capsys.readouterr().out.strip()
    connection = http.client.HTTPConnection(origin.split("//")[1], timeout=5)
    connection.request("GET", f"/hello?q={question}")
    assert len(expected) == 64 and json.loads(connection.getresponse().read())["proof"] == expected
    monkeypatch.setattr(cli.sys, "argv", ["deskwitness", "prove", "short; rm -rf"])
    with pytest.raises(SystemExit, match="16 to 200"):
        cli.main()


def test_text_from_the_vm_cannot_steer_the_terminal(capsys):
    cli.say("fine\x1b[2J\x1b]0;title\x07 \x9b1A and a tab\tstays")
    assert capsys.readouterr().out == "fine?[2J?]0;title? ?1A and a tab\tstays\n"


def test_up_gives_noca_its_routes_back_when_the_page_stops(mac, monkeypatch, capsys):
    mac.says["multipass info"] = "one,Running"

    def stopped(ready):
        ready()
        assert "deskwitness" in mac.router.read_text()  # While the page runs, NOCA's model calls go through it.
        raise KeyboardInterrupt
    monkeypatch.setattr(server, "run", stopped)
    with pytest.raises(KeyboardInterrupt):
        cli.up(False, False)
    assert mac.router.read_text() == OLD and not cli.KEEP.exists() and "model routes are back" in capsys.readouterr().out


SSH = """import os, sys, time
from pathlib import Path
from deskwitness import door
args = sys.argv[1:]
with open(os.environ["PRETEND_LOG"], "a") as log:
    log.write(" ".join(args) + "\\n")
if "-N" in args:
    time.sleep(600)
elif " prove " in args[-1]:
    print(door.Door(Path(os.environ["PRETEND_CONFIG"])).expected(args[-1].rsplit(" ", 1)[1], int(os.environ["DESKWITNESS_PORT"])))
elif args[-1].endswith(" link"):
    print(os.environ["PRETEND_LINK"])
"""


@pytest.fixture
def connect(tmp_path):
    """Runs scripts/connect.sh with a pretend ssh, browser opener and system name. Returns what it printed, what was opened and what ssh was asked."""
    tools, running = tmp_path / "tools", []
    tools.mkdir()
    (tools / "ssh.py").write_text(SSH)
    for name, text in {"ssh": f'exec "{sys.executable}" "{tools}/ssh.py" "$@"', "osascript": 'echo "$# $*" >> "$PRETEND_OPENED"; cat >> "$PRETEND_OPENED"',
                       "uname": 'echo "$PRETEND_SYSTEM"', "sleep": 'exec /bin/sleep 0.05'}.items():
        (tools / name).write_text(f"#!/bin/sh\n{text}\n")
        (tools / name).chmod(stat.S_IRWXU)

    def run(link: str, system: str = "Darwin", until: str = "") -> SimpleNamespace:
        """Ends when the script has said `until`, or without it when it has opened a link."""
        opened, log, out = tmp_path / "opened", tmp_path / "log", tmp_path / f"out{len(running)}"
        env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "DESKWITNESS_PORT": str(server.PORT), "PRETEND_LINK": link, "PRETEND_SYSTEM": system,
               "PRETEND_LOG": str(log), "PRETEND_OPENED": str(opened), "PRETEND_CONFIG": str(server.DOOR.folder), "PYTHONPATH": str(Path(cli.__file__).parents[1])}
        with out.open("w") as file:
            running.append(subprocess.Popen(["bash", str(Path(cli.__file__).parents[1] / "scripts" / "connect.sh"), "person@server"], env=env,
                                            stdout=file, stderr=subprocess.STDOUT, start_new_session=True))
        end = time.time() + 30
        while time.time() < end and not (until in out.read_text() if until else opened.exists() and opened.read_text().endswith("\n")):
            time.sleep(0.05)
        return SimpleNamespace(said=out.read_text(), opened=opened.read_text() if opened.exists() else "", asked=log.read_text() if log.exists() else "")
    yield run
    for process in running:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def test_connect_opens_the_link_of_the_real_page_and_never_shows_it_to_other_accounts(port, connect):
    port(server.Handler)
    server.DOOR.announce()
    link = server.link()
    done = connect(link)
    assert done.opened == f'0 \nopen location "{link}"\n'  # Given over a pipe, with nothing on the command line.
    assert "key=" not in done.said and "key=" not in done.asked
    printed = connect(server.link(), system="Linux", until="works once")
    assert "Open this link in your browser" in printed.said and f"{server.ORIGIN}/?key=" in printed.said and printed.opened == done.opened


def test_connect_asks_for_no_link_while_another_program_answers_on_the_port(port, connect):
    port(Imitation)
    server.DOOR.announce()
    done = connect(server.link(), until="does not answer through the connection")
    assert "does not answer through the connection" in done.said and done.opened == ""
    assert done.asked.count(" prove ") >= 2 and " link" not in done.asked  # It kept checking, and the one-time link was never asked for.
    assert not any("key=" in path for path in Imitation.got)


@pytest.mark.parametrize("link", ["http://evil.example/?key=" + "a" * 43, "http://127.0.0.1:1/?key=" + "a" * 43, 'http://127.0.0.1:{port}/?key=aaaaaaaaaaaaaaaaaaaaaaaa" & do shell script "id',
                                  "http://127.0.0.1:{port}/?key=" + "a" * 43 + "\nhttp://evil.example/"])
def test_connect_opens_nothing_but_a_sign_in_link_to_this_computers_own_port(port, connect, link):
    port(server.Handler)
    server.DOOR.announce()
    done = connect(link.replace("{port}", str(server.PORT)), until="did not answer with a sign-in link")
    assert "did not answer with a sign-in link" in done.said and done.opened == ""


def test_no_command_prints_a_key(capsys, monkeypatch):
    monkeypatch.setattr(cli.sys, "argv", ["deskwitness", "tap-key"])
    with pytest.raises(SystemExit):
        cli.main()
    assert cli.STORE.token(server.TAP_TOKEN_FILE) not in "".join(capsys.readouterr())


def test_up_starts_a_vm_that_is_off(mac):
    mac.says["multipass info"] = "one,Stopped"
    cli.up(False, False)
    lines = mac.commands()
    assert "multipass start one" in lines and "noca vm services start one" in lines
    assert lines.index("multipass start one") < lines.index("noca vm services start one")
    assert "vm one" in cli.started()


def test_a_broken_desktop_is_started_again_and_so_are_its_tools(mac, capsys):
    mac.says |= {"multipass info": "one,Running", "multipass exec": "restarted\n"}
    cli.up(False, False)
    assert "noca vm services restart one" in mac.commands() and "started too early" in capsys.readouterr().out
    assert "vm one" not in cli.started()  # It was on before, so `down` leaves it on.


def test_a_stuck_earlier_start_is_ended(mac):
    mac.says |= {"multipass info": "one,Running", "noca vm services start": RuntimeError(cli.BUSY)}
    cli.up(False, False)
    assert any("fuser -k" in c and cli.LOCK in c for c in mac.commands()) and "noca vm services restart one" in mac.commands()


def test_a_failed_start_says_why_and_leaves_nothing_running(mac, capsys):
    status = {"services": [{"name": "computer", "ready": False, "diagnostic": "HTTP 503"}, {"name": "browser", "ready": True}]}
    mac.says |= {"multipass info": "one,Stopped", "noca vm services start": find.TooSlow("slow"), "noca vm services status": json.dumps(status)}
    with pytest.raises(SystemExit, match="deskwitness up"):
        cli.up(False, False)
    said = capsys.readouterr().out
    assert "did not start" in said and "computer (HTTP 503)" in said and "browser" not in said
    assert "multipass stop one" in mac.commands() and mac.router.read_text() == OLD and not cli.STARTED.exists()
    assert mac.commands().count("noca vm services start one") == 1  # Two minutes are enough.


def test_what_could_not_be_stopped_is_remembered(mac):
    cli.note("vm one")
    mac.says["multipass stop"] = [RuntimeError("busy"), ""]
    with pytest.raises(RuntimeError, match="still run"):
        cli.down()
    assert cli.started() == ["vm one"]
    cli.down()
    assert not cli.STARTED.exists()


def test_looking_at_a_vm_that_is_off_does_not_switch_it_on(mac, monkeypatch):
    mac.says["multipass info"] = "one,Stopped"
    link = vmlink.VmLink(lambda: cli.STORE.now.desks[0])
    monkeypatch.setattr(vmlink.time, "sleep", lambda _: link.close())
    link.follow()
    with pytest.raises(RuntimeError, match="VM is off"):
        link.run("true")
    assert mac.commands() and all(c.startswith("multipass info") for c in mac.commands())


def test_the_vm_gets_no_way_back_to_this_computer_over_ssh():
    flags = vmlink.SSH
    options = {flags[n + 1] for n, flag in enumerate(flags) if flag == "-o"}
    assert "-a" in flags and "-x" in flags and "-A" not in flags and "-X" not in flags and "-Y" not in flags
    assert {"ClearAllForwardings=yes", "ForwardAgent=no", "ForwardX11=no", "BatchMode=yes", "StrictHostKeyChecking=yes"} <= options
    link = vmlink.VmLink(lambda: DeskSettings(sandbox="agent", vm="me@vm.example", noca_vm="", desktop_url="http://localhost:6080"))
    command = link.command("true")
    assert command[:len(flags)] == flags and command.count("me@vm.example") == 1  # Every connection to a VM over ssh starts with them.


def test_a_vm_that_does_not_switch_off_stays_on_the_list_and_down_says_why(mac, capsys):
    for what in ("colima", "vm one"):
        cli.note(what)
    mac.says["multipass stop"] = find.TooSlow("`multipass stop one` did not finish in 180 seconds.")
    with pytest.raises(RuntimeError, match="Try again with: deskwitness down"):
        cli.down()
    assert "installing its own updates" in capsys.readouterr().out and json.loads(cli.STARTED.read_text()) == ["vm one"]
    mac.says.clear()
    cli.down()  # Later it works, and nothing is left.
    assert not cli.STARTED.exists()
