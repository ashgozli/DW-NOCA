# Changed from noca-ui by jpliem (https://github.com/jpliem/noca-ui, Apache-2.0). See NOTICE.
"""The web server of DW-NOCA: give NOCA agents tasks, watch their desktops, replay their runs and check what they claim.

It also runs the model tap that NOCA's model calls pass through, so NOCA needs it running. See modeltap.py.
"""
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from deskwitness import model, safe, vmlink
from deskwitness.chat import plain, thread_of
from deskwitness.desks import Desk, Desks
from deskwitness.door import SESSION_SECONDS, Door
from deskwitness.find import find_desks
from deskwitness.modeltap import Target, tap_handler
from deskwitness.records import ARTIFACT, ENDED
from deskwitness.settings import MODES, STORE, checked, origin

PORT = int(os.environ.get("DESKWITNESS_PORT", "8765"))
TAP_PORT = int(os.environ.get("DESKWITNESS_TAP_PORT", "8766"))
TICK = 0.1
PING_SECONDS = 10
MAX_BODY = 64 << 10
MAX_TEXT = 8000
COOKIE = "deskwitness"
# The session in the Cookie header. Only this exact form counts, so another cookie for this host, whatever it looks like, changes nothing.
SESSION = re.compile(rf"(?:^|;)[ \t]*{COOKIE}=([A-Za-z0-9_-]{{16,128}})[ \t]*(?=;|$)")
KEY_HEADER = "X-DW-Key"  # Carries the page key. See door.py.
KEYED = ("/desktop", "/settings.json")  # Answers that hold a secret need the page key, like everything that changes something.
NO_KEY = "This browser has no key for the page, or an old one. Run `deskwitness open` in a terminal: it opens the page and signs this browser in again."
TAP_TOKEN_FILE = "tap.token"
REQUEST_SECONDS = 30  # For a browser to send its request, and to take each part of an answer.
MAX_OPEN, MAX_OPEN_TAP = 96, 32  # Connections at one time. A page keeps one open for its live view.
WEB = Path(__file__).parent / "web"
ORIGIN = f"http://127.0.0.1:{PORT}"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
PAGES = {"/": ("canvas.html", "text/html"), "/canvas.js": ("canvas.js", "text/javascript"), "/desk": ("desk.html", "text/html"), "/desk.js": ("desk.js", "text/javascript"),
         "/style.css": ("style.css", "text/css"), "/words.js": ("words.js", "text/javascript"),
         "/replay": ("replay.html", "text/html"), "/replay.js": ("replay.js", "text/javascript"),
         "/settings": ("settings.html", "text/html"), "/settings.js": ("settings.js", "text/javascript")}
SHOWN = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
         ".webp": "image/webp", ".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8"}
DESKS = Desks()


# The sandboxed agent may reach this computer's ports, so the page needs a secret it does not have. See door.py.
DOOR = Door(STORE.folder)


def policy(signed_in: bool = True) -> str:
    """What the page may load. The addresses of the desktops are only named to a browser that is signed in."""
    desktops = " ".join(sorted({d.desktop_url for d in DESKS.all.values() if d.desktop_url})) if signed_in else ""
    return (f"default-src 'self'; img-src 'self' data:; frame-src 'self' {desktops}; object-src 'none'; "
            "base-uri 'none'; form-action 'self'; frame-ancestors 'self'")


def target() -> Target:
    now, key = STORE.model()
    return Target(now.model_url, now.model_name, key, now.reasoning_effort, now.steady)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    timeout = REQUEST_SECONDS  # A caller that sends nothing does not hold a thread for ever.

    def do_GET(self) -> None:
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if not self.local():
            return self.fail(403, "Open this page at " + ORIGIN)
        if url.path == "/hello":
            # Lets the `deskwitness` command check that this is the real server before it sends a sign-in code. It gives nothing else away.
            return self.json({"proof": DOOR.prove(query.get("q", "")[:200], PORT)})
        if url.path == "/" and "key" in query:
            return self.sign_in(query["key"])
        if not self.signed_in():
            return self.fail(401, "You are not signed in, or the page was started again. Run `deskwitness open` in a terminal: it opens this page and signs you in.")
        self.guard(lambda: self.get(url.path, query))

    def do_POST(self) -> None:
        if not self.local() or self.headers.get("Origin") != ORIGIN or not self.signed_in():
            return self.fail(403, "Not allowed.")
        if not self.keyed():
            return self.fail(403, NO_KEY)
        self.guard(self.post)

    def get(self, path: str, query: dict) -> None:
        thread, task = query.get("thread", ""), query.get("task", "")
        if path in PAGES:
            name, kind = PAGES[path]
            return self.reply(200, (WEB / name).read_bytes(), kind + "; charset=utf-8")
        if path in KEYED and not self.keyed():
            return self.fail(403, NO_KEY)
        if path == "/config":
            now = STORE.now
            return self.json({"agents": list(DESKS.all), "label": now.label, "mode": now.default_mode, "ideas": now.ideas})
        if path == "/settings.json":
            return self.json({**STORE.for_page(), "recordings": sum(d.archive.size() for d in DESKS.all.values())})
        if path == "/canvas.stream":
            return self.canvas()
        desk = DESKS.get(query.get("agent", ""))
        if path == "/glance":
            picture = desk.glance()
            return self.reply(200, picture, "image/png") if picture else self.fail(404, "No picture yet.")
        if path == "/desktop":
            return self.json({"url": desk.view_url()})
        if path == "/stream" and (not thread or NAME.fullmatch(thread)):
            return self.stream(desk, thread)
        if path == "/shot" and ARTIFACT.fullmatch(query.get("path", "")):
            return self.reply(200, desk.seen(query["path"]), "image/png")
        if path == "/shot" and NAME.fullmatch(task) and re.fullmatch(r"\d{1,12}", query.get("seq", "")):
            return self.reply(200, desk.archive.shot(task, int(query["seq"])), "image/png")
        if path == "/replay.json" and NAME.fullmatch(task):
            return self.json(desk.replay(task))
        if path == "/files" and NAME.fullmatch(thread):
            return self.json(desk.vm.list_files(thread))
        if path == "/file" and NAME.fullmatch(thread) and query.get("name"):
            return self.file(desk, thread, query["name"], "preview" in query)
        self.fail(404, "Not found.")

    def post(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 < length <= MAX_BODY:
            return self.fail(413, "Message too long.")
        body = safe.loads(self.rfile.read(length))
        if not isinstance(body, dict):
            return self.fail(400, "Unknown request.")
        if self.path == "/signout":
            DOOR.close_all()
            return self.reply(200, b"{}", "application/json", {"Clear-Site-Data": '"storage"'})  # The page key goes too.
        if self.path == "/settings":
            return self.save_settings(body)
        if self.path in ("/models", "/test"):
            return self.try_model(body)
        if self.path == "/find":
            return self.json({"desks": [asdict(d) for d in find_desks()]})
        if self.path == "/restore" and body.get("threads") is None:
            for desk in DESKS.all.values():
                desk.chat.restore(None)
            return self.json({})
        desk, task = DESKS.get(str(body.get("agent") or "")), str(body.get("task") or "")
        if self.path == "/marks":
            desk.director.show_marks(body.get("on") is True)
            return self.json({})
        if self.path in ("/clear", "/restore"):
            names = body.get("threads")
            if not isinstance(names, list) or not names or not all(isinstance(n, str) and NAME.fullmatch(n) for n in names):
                return self.fail(400, "Unknown task.")
            (desk.chat.clear if self.path == "/clear" else desk.chat.restore)(set(names))
            return self.json({})
        if self.path == "/send":
            text, thread = str(body.get("text") or "").strip(), body.get("thread")
            if not text or len(text) > MAX_TEXT or body.get("mode") not in MODES or thread and not NAME.fullmatch(str(thread)):
                return self.fail(400, f"Write a message of up to {MAX_TEXT} characters.")
            return self.json({"thread": thread_of(desk.chat.send(text, thread, body["mode"]))})
        if not NAME.fullmatch(task):
            return self.fail(400, "Unknown task.")
        if self.path == "/check":
            return self.json({"check": desk.look(task)})
        if self.path == "/delete":
            desk.delete(task)
            return self.json({})
        if self.path == "/stop":
            desk.chat.stop(task)
            return self.json({})
        if self.path == "/mode":
            if body.get("mode") not in MODES:
                return self.fail(400, "Unknown permission.")
            desk.chat.set_mode(task, body["mode"])
            return self.json({})
        if self.path == "/resume":
            desk.chat.resume(task)
            return self.json({})
        if self.path == "/answer":
            message, shown = body.get("message"), body.get("shown")
            if message is not None and (not isinstance(message, str) or not message.strip()) or shown is not None and not isinstance(shown, str):
                return self.fail(400, "Approve, deny, or write an answer.")
            # A decision together with words is refused in Chat.answer: NOCA takes only one of them, and nothing a person wrote is dropped unseen.
            desk.chat.answer(task, str(body.get("request")), body.get("decision"), message and message.strip(), look=body.get("look") is True, shown=shown)
            return self.json({})
        self.fail(404, "Not found.")

    def save_settings(self, body: dict) -> None:
        STORE.save(body.get("settings") or {}, body.get("model_key"), body.get("vnc_passwords"))
        DESKS.update()
        self.json(STORE.for_page())

    def try_model(self, body: dict) -> None:
        """Uses what is typed on the page, so that it can be tried before it is saved."""
        wanted = checked({k: body.get(k) or "" for k in ("model_url", "model_name", "reasoning_effort")})
        # The saved key is only used for the server it was saved for.
        now, kept = STORE.model()
        saved = kept if origin(wanted.model_url) == origin(now.model_url) else ""
        key = str(body.get("model_key") or "") or saved
        if self.path == "/models":
            return self.json({"models": model.names(wanted.model_url, key)})
        self.json(model.test(wanted.model_url, wanted.model_name, key, wanted.reasoning_effort))

    def stream(self, desk: Desk, thread: str) -> None:
        """Server-sent events: everything the page shows, sent when it changes."""
        self.start_events()
        records, vm = desk.records, desk.vm
        sent = {"records": -1, "live": -1, "vm": -1}
        counts: dict[str, int] = {}
        ping = time.time()
        while not desk.closed:
            version = records.version
            if version != sent["records"]:
                sent["records"] = version
                parts = desk.parts(thread)
                self.event("threads", {"threads": desk.threads(), "connected": desk.connected, "down": desk.down})
                for part in parts:
                    entries = records.entries_for(part["id"])  # Only added to, so the count says what is new.
                    count = len(entries)
                    fresh = entries[counts.get(part["id"], 0):count]
                    counts = {**counts, part["id"]: count}
                    self.event("part", {**part, "entries": fresh, "ended": part["status"] in ENDED, "recording_stopped": desk.archive.stopped(part["id"])})
            live_version, live = desk.live.wait(sent["live"], 0)
            if live_version != sent["live"]:
                sent["live"] = live_version
                self.event("live", live)
            if vm.version != sent["vm"]:
                sent["vm"] = vm.version
                self.event("vm", vm.state)
            if time.time() - ping > PING_SECONDS:
                if not self.signed_in():
                    return  # Signed out, or the sign-in ran out: nothing more is sent.
                ping = time.time()
                self.event("ping", {})
            time.sleep(TICK)

    def start_events(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def canvas(self) -> None:
        """Every agent with the parts of its plan, for the canvas."""
        self.start_events()
        sent, ping = None, time.time()
        while True:
            now = [d.summary() for d in DESKS.all.values()]
            if now != sent:
                sent = now
                self.event("agents", now)
            if time.time() - ping > PING_SECONDS:
                if not self.signed_in():
                    return
                ping = time.time()
                self.event("ping", {})
            time.sleep(TICK * 3)

    def event(self, kind: str, data: object) -> None:
        self.wfile.write(f"event: {kind}\ndata: {safe.dumps(data)}\n\n".encode())
        self.wfile.flush()

    def file(self, desk: Desk, thread: str, name: str, preview: bool) -> None:
        suffix = Path(name).suffix.lower()
        if preview and suffix in vmlink.OFFICE:
            return self.reply(200, desk.vm.preview_pdf(thread, name), "application/pdf")
        body = desk.vm.read_file(thread, name)
        if preview and suffix in SHOWN:
            return self.reply(200, body, SHOWN[suffix])
        # Anything else is only offered as a download: the model made it, so it must not run in this page.
        self.reply(200, body, "application/octet-stream",
                   {"Content-Disposition": "attachment; filename*=UTF-8''" + quote(Path(name).name)})

    def guard(self, action) -> None:
        try:
            action()
        except (BrokenPipeError, ConnectionResetError):
            pass  # The browser tab was closed or reloaded.
        except subprocess.TimeoutExpired:
            self.fail(504, "That took too long. Check the connection and try again.")
        except (ValueError, TypeError) as error:
            self.fail(400, str(error))
        except FileNotFoundError:
            self.fail(404, "That is not there any more.")
        except (RuntimeError, KeyError, OSError) as error:
            print(f"{self.path.split('?')[0]}: {error!r}", file=sys.stderr, flush=True)
            self.fail(502, plain(error))
        except Exception as error:  # noqa: BLE001 - whatever a record held, the page gets an answer it can show, and the server goes on.
            print(f"{self.path.split('?')[0]}: {error!r}", file=sys.stderr, flush=True)
            self.fail(500, "DW-NOCA could not do that, because a record has a form it did not expect. The other runs are not affected.")

    def local(self) -> bool:
        # Other websites must not be able to read this page through a rebound DNS name.
        return self.headers.get("Host") == f"127.0.0.1:{PORT}"

    def session(self) -> str:
        """The live session this browser sent, or ""."""
        return next((found for found in SESSION.findall(self.headers.get("Cookie") or "")[:8] if DOOR.knows(found)), "")

    def signed_in(self) -> bool:
        return bool(self.session())

    def keyed(self) -> bool:
        """Signed in, and sent by the page's own script: only that can read the page key."""
        return DOOR.allows(self.session(), self.headers.get(KEY_HEADER) or "")

    def sign_in(self, code: str) -> None:
        session = DOOR.enter(code)
        if not session:
            return self.fail(401, "This link was already used, or it is older than two minutes. Run `deskwitness open` in a terminal for a new one.")
        # The cookie is not the code: scripts cannot read it, other sites cannot send it, and it ends with the session.
        # The page key travels after the #, which a browser never sends to a server. The page takes it from there and keeps it for this address only.
        # Whatever another program left in the browser under this address while DW-NOCA was off is removed first.
        self.reply(303, b"", "text/plain", {"Location": f"/#k={DOOR.key(session)}", "Clear-Site-Data": '"cache", "storage"',
                                            "Set-Cookie": f"{COOKIE}={session}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_SECONDS}"})

    def json(self, data: object) -> None:
        self.reply(200, safe.dumps(data).encode(), "application/json")

    def fail(self, code: int, message: str) -> None:
        self.reply(code, json.dumps({"error": message}).encode(), "application/json")

    def reply(self, code: int, body: bytes, kind: str, extra: dict | None = None) -> None:
        try:
            self.send_response(code)
            headers = {"Content-Type": kind, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                       "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                       "Content-Security-Policy": policy(self.signed_in()), **(extra or {})}
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # The browser tab was closed or reloaded.

    def log_message(self, *_: object) -> None:
        pass


class Limited(ThreadingHTTPServer):
    """Takes a limited number of connections at one time. One more is closed at once, so that a flood of them cannot use up this computer's threads."""
    daemon_threads = True

    def __init__(self, address: tuple[str, int], handler: type[BaseHTTPRequestHandler], most: int) -> None:
        super().__init__(address, handler)
        self._free = threading.BoundedSemaphore(most)

    def process_request(self, request: object, client_address: object) -> None:
        if not self._free.acquire(blocking=False):
            return self.shutdown_request(request)
        super().process_request(request, client_address)

    def process_request_thread(self, request: object, client_address: object) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._free.release()


def serve(port: int, handler: type[BaseHTTPRequestHandler], most: int = MAX_OPEN) -> ThreadingHTTPServer:
    return Limited(("127.0.0.1", port), handler, most)


def run(ready: Callable[[], None] | None = None) -> None:
    """Serve until stopped. `ready` is called when the page and the model tap answer."""
    tap = serve(TAP_PORT, tap_handler(DESKS.watcher, target, STORE.token(TAP_TOKEN_FILE), DESKS.noted), MAX_OPEN_TAP)
    site = serve(PORT, Handler)
    DOOR.announce()
    threading.Thread(target=tap.serve_forever, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # So that the tunnels are closed too.
    if ready:
        ready()
    DESKS.update()
    print(f"DW-NOCA: {ORIGIN}", flush=True)
    try:
        site.serve_forever()
    except KeyboardInterrupt:
        pass


def link() -> str:
    """A link that signs one browser in. It works once, for two minutes."""
    return f"{ORIGIN}/?key={DOOR.new_code()}"
