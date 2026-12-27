# Changed from noca-ui by jpliem (https://github.com/jpliem/noca-ui, Apache-2.0). See NOTICE.
"""Settings of DW-NOCA: one JSON file, and one file per secret. Everything here can change while it runs."""
import ipaddress
import json
import os
import re
import secrets
import socket
import sys
import threading
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from urllib.parse import urlsplit

CONFIG = Path(os.environ.get("DESKWITNESS_CONFIG") or Path.home() / ".config/deskwitness")
FILE = re.compile(r"[a-z0-9][a-z0-9.-]{0,99}")  # The name of a file in the settings folder. No slash, so it names nothing outside.
MODES = ("careful", "all", "none")
DATA = Path(os.environ.get("DESKWITNESS_DATA") or Path.home() / ".local/share/deskwitness")
EFFORTS = ("", "none", "low", "medium", "high", "omit")  # "" keeps what NOCA sends; "none" turns thinking off; "omit" is for models that refuse the option.
MAX_RULES, MAX_IDEAS, MAX_SECRET, MAX_DESKS = 4000, 8, 4096, 12
RULES = """Do not sign in, buy, send or delete anything unless the request asks for it. If a captcha or robot check appears, do not try to solve it: stop and report it."""
IDEAS = ("Find today's weather in Tokyo and save a 5-day forecast in an Excel file",
         "Make a 5-slide PowerPoint that explains what a server rack is",
         "Write a one-page Word document: checklist before a site visit")


@dataclass(frozen=True)
class DeskSettings:
    """One NOCA sandbox and the VM it works on."""
    sandbox: str = "agent"
    vm: str = "noca-vm"  # An ssh destination, or "multipass:" and the name of a Multipass VM on this computer.
    noca_vm: str = ""  # NOCA's own name for the VM. With it, the desktop address and password need no setting.
    desktop_url: str = ""  # Empty: Deskwitness opens NOCA's tunnel to the desktop by itself.
    files_dir: str = "/home/noca/Documents/tasks"


@dataclass(frozen=True)
class Settings:
    model_url: str = "http://127.0.0.1:11434/v1"
    model_name: str = ""
    model_label: str = ""
    reasoning_effort: str = ""
    default_mode: str = "careful"
    rules: str = RULES
    ideas: tuple[str, ...] = IDEAS
    steady: bool = False  # Help a small local model: reminders about NOCA's tools, and another try after a broken reply.
    record: bool = True  # Keep a picture of the desktop after each action, for the replay.
    docker_host: str = ""  # For NOCA on another Docker than the default, such as Colima.
    desks: tuple[DeskSettings, ...] = ()

    @property
    def label(self) -> str:
        return self.model_label or self.model_name or "the agent"


HOST = re.compile(r"[A-Za-z0-9_]([A-Za-z0-9_-]*[A-Za-z0-9_])?(\.[A-Za-z0-9_]([A-Za-z0-9_-]*[A-Za-z0-9_])?)*|\[[0-9A-Fa-f:.]+\]")


def web_address(value: str, what: str, bare: bool = False) -> str:
    """An address in the one plain form: no name or password in it, and a host written with letters, digits, dots and hyphens only.

    Every other spelling is refused, because a browser reads many of them as another host than the one that is checked here
    (a dot at the end, %-codes, digits of another script), and the address also goes into a header of every answer.
    """
    parts = urlsplit(value.strip())
    host = parts.netloc.rpartition(":")[0] if re.search(r":\d*$", parts.netloc) else parts.netloc
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc or parts.query or parts.fragment \
            or not value.isascii() or re.search(r"[\s;,'\"*%\\]", value.strip()) or not HOST.fullmatch(host):
        raise ValueError(f"{what} must look like http://host:port")
    parts.port  # Raises ValueError when it is not a port number.
    path = parts.path.rstrip("/")
    if bare and path:
        raise ValueError(f"{what} must not have a path")
    return f"{parts.scheme}://{parts.netloc}{path}"


def this_computer(host: str) -> bool:
    """True for every way to write this computer as a number: 127.0.0.1, 127.1, 2130706433, 0x7f.0.0.1, 0.0.0.0, ::1 and the like.

    A browser reads them all as the same host, and cookies do not look at the port. The name localhost is another host to the browser.
    """
    try:
        address = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        try:
            address = ipaddress.ip_address(socket.inet_aton(host))  # Also reads short, decimal, octal and hexadecimal forms, as browsers do.
        except (OSError, ValueError):
            return False
    address = getattr(address, "ipv4_mapped", None) or address
    return address.is_loopback or address.is_unspecified or address in ipaddress.ip_network("0.0.0.0/8")


def local(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return host == "localhost" or host.endswith(".localhost") or this_computer(host)


def key_in_clear(url: str) -> bool:
    """A key sent to this address can be read on the way: it is plain http, and it leaves this computer."""
    return urlsplit(url).scheme == "http" and not local(url)


def checked_desk(values: object) -> DeskSettings:
    known = {f.name for f in fields(DeskSettings)}
    if not isinstance(values, dict) or set(values) - known or not all(isinstance(v, str) for v in values.values()):
        raise ValueError("An agent's settings are not complete.")
    d = replace(DeskSettings(), **{k: v.strip() for k, v in values.items()})
    if d.desktop_url:
        d = replace(d, desktop_url=web_address(d.desktop_url, "Desktop address", bare=True))
        # Cookies do not look at the port, so a desktop on this host name would be sent the key to this page.
        if this_computer(urlsplit(d.desktop_url).hostname or ""):
            raise ValueError("Write localhost instead of a number such as 127.0.0.1 in the desktop address, so that the VM never receives this page's cookie.")
    _refuse((
        (re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", d.sandbox), "The sandbox name has lowercase letters, digits and hyphens."),
        (re.fullmatch(r"(multipass:)?[A-Za-z0-9_][A-Za-z0-9_.@-]*", d.vm), "The VM must be an ssh destination such as noca@192.168.1.50, or multipass:name."),
        (re.fullmatch(r"([A-Za-z0-9_][A-Za-z0-9_.-]*)?", d.noca_vm), "NOCA's name for the VM has letters, digits, dots and hyphens."),
        (re.fullmatch(r"(/[A-Za-z0-9_][A-Za-z0-9_.-]*)+", d.files_dir), "The folder must be a full path without spaces."),
        (d.desktop_url or d.noca_vm, "Give the desktop address, or NOCA's name for the VM."),
    ))
    return d


def _refuse(rules: tuple) -> None:
    for good, problem in rules:
        if not good:
            raise ValueError(problem)


def checked(values: dict) -> Settings:
    """Settings from untrusted values. Raises ValueError with a message for the person."""
    known = {f.name for f in fields(Settings)}
    if unknown := set(values) - known:
        raise ValueError(f"Unknown setting: {', '.join(sorted(unknown))}")
    ideas, desks = values.get("ideas", IDEAS), values.get("desks", ())
    switches = {k: v for k, v in values.items() if k in ("steady", "record")}
    texts = {k: v for k, v in values.items() if k not in ("ideas", "desks", *switches)}
    if not all(isinstance(v, str) for v in texts.values()) or not all(isinstance(v, bool) for v in switches.values()) \
            or not isinstance(desks, (list, tuple)) or not isinstance(ideas, (list, tuple)) or not all(isinstance(i, str) for i in ideas):
        raise ValueError("A setting has the wrong type.")
    s = replace(Settings(), **{k: v.strip() for k, v in texts.items()}, **switches, desks=tuple(map(checked_desk, desks)),
                ideas=tuple(i.strip() for i in ideas if i.strip())[:MAX_IDEAS])
    url = web_address(s.model_url, "Model address")
    s = replace(s, model_url=url if urlsplit(url).path else url + "/v1")
    _refuse((
        (len(s.model_name) <= 200 and len(s.model_label) <= 60, "The model name is too long."),
        (s.reasoning_effort in EFFORTS, "Unknown thinking level."),
        (s.default_mode in MODES, "Unknown permission."),
        (len(s.rules) <= MAX_RULES, f"Standing instructions can have up to {MAX_RULES} characters."),
        (all(len(i) <= 300 for i in s.ideas), "An example request is too long."),
        (re.fullmatch(r"(unix:///[^\s]+|tcp://[A-Za-z0-9.:-]+)?", s.docker_host), "The Docker address must look like unix:///path/docker.sock."),
        (len(s.desks) <= MAX_DESKS, f"There can be up to {MAX_DESKS} agents."),
        (len({d.sandbox for d in s.desks}) == len(s.desks), "Two agents have the same sandbox."),
    ))
    return s


def known_only(values: object) -> dict:
    """Saved settings without the names this version does not know, so that a file from another version still opens."""
    if not isinstance(values, dict):
        raise ValueError("The settings file does not hold settings.")
    names, desk_names = {f.name for f in fields(Settings)}, {f.name for f in fields(DeskSettings)}
    kept = {k: v for k, v in values.items() if k in names}
    if isinstance(kept.get("desks"), list):
        kept["desks"] = [{k: v for k, v in d.items() if k in desk_names} if isinstance(d, dict) else d for d in kept["desks"]]
    return kept


def origin(url: str) -> tuple:
    parts = urlsplit(url)
    return parts.scheme, parts.hostname, parts.port


class Store:
    """The current settings, and the secrets.

    The model key is only written by the page and never sent back to it. A desktop password is different: the browser itself
    signs in to the VM's desktop, so the password is sent to the page inside the desktop's address (after the #, which stays in the browser).
    """

    def __init__(self, folder: Path = CONFIG) -> None:
        self.folder, self._lock = folder, threading.Lock()
        self.problem = ""  # Why the saved settings could not be used.
        path = folder / "settings.json"
        self.now = Settings()
        if path.exists():
            try:
                self.now = checked(known_only(json.loads(path.read_text())))
            except (ValueError, OSError) as error:
                self.problem = f"The saved settings in {path} could not be used ({error}). Open Settings and save them again."
                print(self.problem, file=sys.stderr, flush=True)

    def save(self, values: dict, model_key: str | None = None, vnc_passwords: dict[str, str] | None = None) -> Settings:
        """None keeps a secret; an empty text removes it."""
        vnc_passwords = vnc_passwords or {}
        with self._lock:
            new = checked({**asdict(self.now), **values})
            if not isinstance(vnc_passwords, dict) or set(vnc_passwords) - {d.sandbox for d in new.desks}:
                raise ValueError("A desktop password belongs to no agent.")
            for secret in (model_key, *vnc_passwords.values()):
                if secret is not None and (not isinstance(secret, str) or len(secret) > MAX_SECRET or re.search(r"[\x00-\x1f]", secret)):
                    raise ValueError("A key or password must be one line of text.")
            if model_key is None and (origin(new.model_url) != origin(self.now.model_url) or self.problem):
                model_key = ""  # A saved key must never go to another server. After settings that could not be read, nobody knows which server it was for.
            if model_key is not None:
                self._write("model.key", model_key.strip())
            # A saved desktop password must never go to another desktop: it is dropped when the address or NOCA's name for the VM changes.
            before, after = ({d.sandbox: (origin(d.desktop_url), d.noca_vm) for d in s.desks} for s in (self.now, new))
            for sandbox in before.keys() | after.keys():
                if before.get(sandbox) != after.get(sandbox) and sandbox not in vnc_passwords and self.file(f"vnc.{sandbox}.pass").exists():
                    self._write(f"vnc.{sandbox}.pass", "")
            for sandbox, password in vnc_passwords.items():
                self._write(f"vnc.{sandbox}.pass", password.strip())
            self._write("settings.json", json.dumps(asdict(new), indent=2) + "\n")
            self.now, self.problem = new, ""
            return new

    def file(self, name: str) -> Path:
        """The file of this name in the settings folder. A name that could lead out of the folder is refused."""
        folder = os.path.abspath(self.folder)
        path = os.path.normpath(os.path.join(folder, name))
        if not FILE.fullmatch(name) or ".." in name:
            raise ValueError("That is not the name of a settings file.")
        if not path.startswith(folder + os.sep):
            raise ValueError("That is not the name of a settings file.")
        return Path(path)

    def secret(self, name: str) -> str:
        path = self.file(name)
        return path.read_text().strip() if path.exists() else ""

    def model_key(self) -> str:
        """The saved model key. While the saved settings cannot be read, the model address is not the one the key was saved for, so no key is given."""
        return "" if self.problem else self.secret("model.key")

    def model(self) -> tuple[Settings, str]:
        """The settings and the model key that belong together, also at the moment they are saved."""
        with self._lock:
            return self.now, self.model_key()

    def environment(self) -> dict[str, str]:
        """For NOCA's commands. A Docker chosen in the shell comes first."""
        extra = {"DOCKER_HOST": self.now.docker_host} if self.now.docker_host and not os.environ.get("DOCKER_HOST") else {}
        # Started from an app or a service, PATH often lacks the folders NOCA and Multipass are in.
        path = os.pathsep.join([os.environ.get("PATH", os.defpath), str(Path.home() / ".local/bin"), "/opt/homebrew/bin", "/usr/local/bin"])
        return {**os.environ, "PATH": path, **extra}

    def token(self, name: str) -> str:
        """A random secret, made on first use."""
        if not self.secret(name):
            self._write(name, secrets.token_urlsafe(32))
        return self.secret(name)

    def new_token(self, name: str) -> str:
        """Replace a secret by a new one."""
        self._write(name, secrets.token_urlsafe(32))
        return self.secret(name)

    def permissions(self, sandbox: str) -> dict[str, str]:
        """The permission of each task, kept so that a restart does not ask about everything again."""
        try:
            saved = json.loads(self.file(f"permissions.{sandbox}.json").read_text())
        except (OSError, ValueError):
            return {}
        return {str(k): str(v) for k, v in saved.items()} if isinstance(saved, dict) else {}

    def save_permissions(self, sandbox: str, permissions: dict[str, str]) -> None:
        self._write(f"permissions.{sandbox}.json", json.dumps(permissions))

    def cleared(self, sandbox: str) -> frozenset[str]:
        """Chats that are no longer in the list. NOCA keeps its own records of them."""
        try:
            saved = json.loads(self.file(f"cleared.{sandbox}.json").read_text())
        except (OSError, ValueError):
            return frozenset()
        return frozenset(map(str, saved)) if isinstance(saved, list) else frozenset()

    def save_cleared(self, sandbox: str, threads: frozenset[str]) -> None:
        self._write(f"cleared.{sandbox}.json", json.dumps(sorted(threads)))

    def for_page(self) -> dict:
        return {**asdict(self.now), "has_key": bool(self.secret("model.key")),
                "has_vnc_password": [d.sandbox for d in self.now.desks if self.secret(f"vnc.{d.sandbox}.pass")],
                "cleared": sum(len(self.cleared(d.sandbox)) for d in self.now.desks), "problem": self.problem,
                "key_in_clear": key_in_clear(self.now.model_url) and bool(self.secret("model.key"))}

    def _write(self, name: str, text: str) -> None:
        path, new = self.file(name), self.file(name + ".new")
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        new.unlink(missing_ok=True)
        with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            file.write(text)
        new.replace(path)


STORE = Store()
