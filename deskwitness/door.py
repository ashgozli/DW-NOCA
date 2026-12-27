"""Who may open the page.

The sandboxed agent can reach this computer's ports, so the page needs a secret the agent does not have. There is no long-lived key:
  - `deskwitness link` writes a one-time code into a file only this person can read. The link carries the code. It works once, for two minutes.
  - The server trades the code for a random session. The browser keeps only the session, in a cookie that scripts cannot read.
  - A cookie belongs to a host and not to a port, and the VM's desktop is also served from a port of this computer. So the page gets a second
    secret, the page key, which the browser keeps for this address and port only and sends only when the page's own script asks it to.
    Everything that changes something needs both.
  - Sessions live in the server's memory. They end after some hours, when the server stops, or when the person signs all browsers out.
The server also proves to the `deskwitness` command that it is the real one, so that a code is never sent to another program on the same port.
"""
import fcntl
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

CODE_SECONDS = 120
SESSION_SECONDS = 12 * 3600
MAX_CODES, MAX_SESSIONS = 8, 32
CODES, PROOF = "signin.codes", "server.proof"
OLD_KEY = "page.token"  # Earlier versions kept one page key for good. It opens nothing now, and it is removed at the next start.


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def signed(proof: str, question: str, port: int) -> str:
    return hmac.new(proof.encode(), f"{int(port)}\n{question}".encode(), "sha256").hexdigest()


class Door:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._sessions: dict[str, float] = {}  # Digest of each session, and when it ends.
        self._lock = threading.Lock()
        self._proof = ""
        self._secret = secrets.token_bytes(32)  # Makes the page keys. It lives as long as the sessions do: in this process only.

    @contextmanager
    def _codes(self) -> Iterator[list[dict]]:
        """The waiting codes. The command writes them and the server uses them, so the file is locked while one of them works on it."""
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        with os.fdopen(os.open(self.folder / CODES, os.O_RDWR | os.O_CREAT, 0o600), "r+") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            try:
                saved = json.loads(file.read() or "[]")
            except ValueError:
                saved = []
            codes = [c for c in saved if isinstance(c, dict) and isinstance(c.get("hash"), str) and isinstance(c.get("until"), (int, float)) and c["until"] > time.time()] \
                if isinstance(saved, list) else []
            yield codes
            file.seek(0)
            file.truncate()
            file.write(json.dumps(codes[-MAX_CODES:]))

    def new_code(self) -> str:
        """A code that signs one browser in, once, within two minutes. Only its digest is written down."""
        code = secrets.token_urlsafe(32)
        with self._codes() as codes:
            codes.append({"hash": digest(code), "until": time.time() + CODE_SECONDS})
        return code

    def enter(self, code: str) -> str | None:
        """Trade a code for a session. The code is used up, whoever sent it."""
        wanted = digest(code)
        with self._codes() as codes:
            found = [c for c in codes if hmac.compare_digest(c["hash"], wanted)]
            codes[:] = [c for c in codes if c not in found]
        return self.open() if found else None

    def open(self) -> str:
        """A new session. Its name goes into the browser's cookie and is not kept here: only its digest is."""
        session = secrets.token_urlsafe(32)
        with self._lock:
            now = time.time()
            live = sorted(((until, name) for name, until in self._sessions.items() if until > now))[-(MAX_SESSIONS - 1):]
            self._sessions = {name: until for until, name in live} | {digest(session): now + SESSION_SECONDS}
        return session

    def knows(self, session: str) -> bool:
        with self._lock:
            return self._sessions.get(digest(session), 0) > time.time()

    def key(self, session: str) -> str:
        """The page key that belongs to a session. It is worked out again each time, so nothing more is kept."""
        return hmac.new(self._secret, session.encode(), "sha256").hexdigest()

    def allows(self, session: str, key: str) -> bool:
        """A live session together with its own page key."""
        return self.knows(session) and hmac.compare_digest(self.key(session).encode(), key.encode())

    def close_all(self) -> None:
        """Sign every browser out, and drop the codes that were not used."""
        with self._lock:
            self._sessions = {}
        with self._codes() as codes:
            codes.clear()

    # The server proves who it is to the command.

    def announce(self) -> None:
        """Called by the server when it starts."""
        self._proof = secrets.token_urlsafe(32)
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        (self.folder / OLD_KEY).unlink(missing_ok=True)
        path = self.folder / PROOF
        path.unlink(missing_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
            file.write(self._proof)

    def prove(self, question: str, port: int) -> str:
        """The answer names the port too, so that an answer for one port proves nothing about a program on another."""
        return signed(self._proof, question, port) if self._proof else ""

    def proven(self, question: str, answer: str, port: int) -> bool:
        """Called by the command: did the program on the port answer with the secret that only the real server has?"""
        return bool(answer) and hmac.compare_digest(self.expected(question, port).encode(), answer.encode())

    def expected(self, question: str, port: int) -> str:
        """What the real server answers to this question on this port, or "" when no server has started here."""
        try:
            proof = (self.folder / PROOF).read_text()
        except OSError:
            return ""
        return signed(proof, question, port) if proof else ""
