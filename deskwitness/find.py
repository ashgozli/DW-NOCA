"""Finds the agents NOCA already has on this computer, so that nobody has to type addresses."""
import json
import subprocess

from deskwitness.settings import STORE, DeskSettings


class TooSlow(RuntimeError):
    """A command that did not finish. Trying it again at once would not help."""


def ask(*command: str, timeout: int = 60) -> str:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL, env=STORE.environment())
    except subprocess.TimeoutExpired:
        raise TooSlow(f"`{' '.join(command[:4])}` did not finish in {timeout} seconds.") from None
    if done.returncode:
        raise RuntimeError((done.stderr.strip() or done.stdout.strip())[-300:] or f"{command[0]} failed")
    return done.stdout


def vm_runs(name: str) -> bool:
    """Whether a Multipass VM is on. Every other Multipass command would switch it on."""
    return "Running" in ask("multipass", "info", name, "--format", "csv")


def find_desks() -> list[DeskSettings]:
    """One desk for each sandbox that is linked to a VM. Settings that are already there are kept."""
    try:
        sandboxes = json.loads(ask("noca", "sandbox", "list", "-o", "json"))["sandboxes"] or []
        vms = {v["id"]: v for v in json.loads(ask("noca", "vm", "list", "-o", "json"))["vms"] or []}
    except FileNotFoundError as error:
        raise RuntimeError("NOCA is not installed here, or not in PATH.") from error
    known = {d.sandbox: d for d in STORE.now.desks}
    found = []
    for sandbox in sandboxes:
        vm = vms.get(sandbox.get("linked_vm") or "")
        if sandbox["name"] in known:
            found.append(known[sandbox["name"]])
        elif vm and vm["os"].startswith("linux"):
            user, local = vm.get("username") or "noca", vm["kind"] == "multipass"
            found.append(DeskSettings(sandbox=sandbox["name"], vm=f"multipass:{vm['id']}" if local else f"{user}@{vm['address']}", noca_vm=vm["id"],
                                      files_dir=f"/home/{user}/Documents/tasks"))
    return found
