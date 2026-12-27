# Changed from noca-ui by jpliem (https://github.com/jpliem/noca-ui, Apache-2.0). See NOTICE.
"""The model address NOCA uses. It passes each call to the model chosen in Settings, and shows the reply while it is written.

NOCA records a reply only once it is complete, and changing its model needs a restart. Its router therefore sends
every call here. The caller must know the tap's own key, because this process adds the real one.

Each call is also written to the run's recording: how large NOCA's request was and its SHA-256 (the request itself is in NOCA's
own records), what was added to it, and every reply, also the ones that were thrown away and asked for again.
"""
import hashlib
import hmac
import json
import sys
import threading
import time
from collections.abc import Callable
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler
from typing import NamedTuple

from deskwitness import model
from deskwitness.steady import MAX_TOKENS, Reply, reminders, steady

UPSTREAM_TIMEOUT = 600
MAX_BODY = 64 << 20
REQUEST_SECONDS = 60  # For NOCA to send its request, and to take each part of the reply.
NOTE_CHARS = 20000
LIVE_CHARS, LIVE_TOOLS = 400_000, 64  # How much of one reply is kept for the live view. The model server decides what it sends, so there is a limit.
MAX_REPLY_LINE = 64 << 20  # One line of a model's reply.
IDLE = {"call": 0, "active": False, "thinking": "", "text": "", "tools": []}


class Target(NamedTuple):
    url: str
    name: str
    key: str
    effort: str = ""
    steady: bool = False


class LiveState:
    """The newest model reply. Every change publishes a new snapshot."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._version, self._snapshot, self._calls = 0, IDLE, 0

    def begin(self) -> int:
        with self._changed:
            self._calls += 1
            self._publish({**IDLE, "call": self._calls, "active": True, "started": time.time()})
            return self._calls

    def add(self, call: int, delta: dict) -> None:
        with self._changed:
            now = self._snapshot
            if now["call"] != call:
                return  # A newer call is on screen.
            tools = list(now["tools"])
            calls = delta.get("tool_calls")
            for part in calls if isinstance(calls, list) else []:
                index, function = (part.get("index", 0), part.get("function")) if isinstance(part, dict) else (None, None)
                function = function if isinstance(function, dict) else {}
                if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < LIVE_TOOLS:
                    continue  # Not a place in the list of calls. A huge number here would otherwise use up the memory.
                tools += [{"name": "", "args": ""}] * (index + 1 - len(tools))
                tools[index] = {"name": (tools[index]["name"] + str(function.get("name") or ""))[:200],
                                "args": (tools[index]["args"] + str(function.get("arguments") or ""))[:LIVE_CHARS]}
            # Servers use either name for the thinking.
            thinking = delta.get("reasoning_content") or delta.get("reasoning") or ""
            self._publish({**now, "tools": tools, "text": (now["text"] + str(delta.get("content") or ""))[:LIVE_CHARS],
                           "thinking": (now["thinking"] + str(thinking))[:LIVE_CHARS]})

    def end(self, call: int) -> None:
        with self._changed:
            if self._snapshot["call"] == call:
                self._publish({**self._snapshot, "active": False})

    def wait(self, seen: int, timeout: float) -> tuple[int, dict]:
        with self._changed:
            self._changed.wait_for(lambda: self._version != seen, timeout)
            return self._version, self._snapshot

    def _publish(self, snapshot: dict) -> None:
        self._snapshot, self._version = snapshot, self._version + 1
        self._changed.notify_all()


def adjusted(data: dict, target: Target) -> dict:
    """NOCA's request, for the chosen model."""
    if target.name:
        data = {**data, "model": target.name}
    if target.effort == "omit":
        data = {k: v for k, v in data.items() if k != "reasoning_effort"}
    elif target.effort:
        data = {**data, "reasoning_effort": target.effort}
    return data


def sent_of(body: bytes, data: dict) -> dict:
    """NOCA's request, short enough to keep. Its SHA-256 says which of NOCA's own records it is."""
    messages = data.get("messages") if isinstance(data.get("messages"), list) else []
    last = messages[-1] if messages and isinstance(messages[-1], dict) else {}
    text = last.get("content") if isinstance(last.get("content"), str) else ""
    return {"bytes": len(body), "sha256": hashlib.sha256(body).hexdigest(), "messages": len(messages), "model": str(data.get("model") or "")[:200],
            "last": {"role": str(last.get("role") or "")[:40], "text": text[:2000]}}


def tap_handler(watcher: Callable[[dict], LiveState], target: Callable[[], Target], token: str,
                noted: Callable[[LiveState, dict], None] = lambda *_: None) -> type[BaseHTTPRequestHandler]:
    """`watcher` says which agent's page shows this call. `noted` gets a record of each call, for that agent's recording."""
    def note(state: LiveState, record: dict) -> None:
        try:
            noted(state, record)
        except Exception as error:  # noqa: BLE001 - the recording must not break the model call.
            print(f"model record: {error!r}", file=sys.stderr, flush=True)

    class Tap(BaseHTTPRequestHandler):
        timeout = REQUEST_SECONDS  # A caller that sends nothing does not hold a thread for ever.

        def do_POST(self) -> None:
            if not hmac.compare_digest((self.headers.get("Authorization") or "").encode(), f"Bearer {token}".encode()):
                return self.send_error(401)
            length = int(self.headers.get("Content-Length") or 0)
            if self.path != "/v1/chat/completions" or not 0 < length <= MAX_BODY:
                return self.send_error(404)
            to = target()
            try:
                raw = self.rfile.read(length)
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise ValueError("not an object")
                state = watcher(data)
                record = {"sent": sent_of(raw, data), "to": {"model": to.name, "effort": to.effort, "steady": to.steady}}
                data = adjusted(data, to)
            except (ValueError, TypeError, AttributeError):
                return self.send_error(400)
            if to.steady:
                return self._steady(state, to, data, record)
            body = json.dumps(data).encode()
            call, connection, started = state.begin(), None, False
            record["status"] = 502
            try:
                connection, reply = model.request(to.url, "/chat/completions", to.key, body, self.headers.get("Accept") or "*/*", UPSTREAM_TIMEOUT)
                started = True
                record["status"] = reply.status
                self.send_response(reply.status)
                self.send_header("Content-Type", reply.headers.get("Content-Type", "application/json"))
                self.end_headers()
                while line := reply.readline(MAX_REPLY_LINE):
                    self.wfile.write(line)
                    self.wfile.flush()
                    self._show(state, call, line)
            except (OSError, HTTPException) as error:
                if started and isinstance(error, (BrokenPipeError, ConnectionResetError)):
                    return  # NOCA gave up on the call; closing the connection stops the model too.
                print(f"model server: {error!r}", file=sys.stderr, flush=True)
                if not started:
                    self.send_error(502, "The model server is not reachable")
            finally:
                if connection:
                    connection.close()
                state.end(call)
                shown = state.wait(-1, 0)[1]
                reply_text = {k: shown[k][:NOTE_CHARS] for k in ("text", "thinking")} | {"tools": shown["tools"][:20]} if shown["call"] == call else {}
                note(state, {**record, "tries": [{"status": record["status"], "problem": "", "kept": True, "reply": reply_text, "changed": []}]})

        def _steady(self, state: LiveState, to: Target, data: dict, record: dict) -> None:
            """The whole reply is read before NOCA gets any of it, so a broken one can be asked for again."""
            calls = [state.begin()]
            tries: list[dict] = []
            record = {**record, "added": reminders(data), "max_tokens": None if "max_tokens" in data else MAX_TOKENS, "tries": tries}

            def ask(request: dict) -> tuple[int, Reply | bytes]:
                connection, reply = model.request(to.url, "/chat/completions", to.key, json.dumps(request).encode(), "text/event-stream", UPSTREAM_TIMEOUT)
                try:
                    if reply.status != 200:
                        return reply.status, reply.read(1 << 20)
                    found = Reply()
                    while line := reply.readline(MAX_REPLY_LINE):
                        if line.startswith(b"data: {"):
                            state.add(calls[-1], found.add(json.loads(line[6:])))
                    return 200, found
                finally:
                    connection.close()

            def again() -> None:
                print("model: no valid tool call, asking again", file=sys.stderr, flush=True)
                calls.append(state.begin())

            status = 502
            try:
                status, reply = steady(data, ask, again, tries)
            except (OSError, HTTPException, ValueError) as error:
                print(f"model server: {error!r}", file=sys.stderr, flush=True)
                return self.send_error(502, "The model server is not reachable")
            finally:
                state.end(calls[-1])
                note(state, {**record, "status": status, "changed": [c for t in tries for c in t["changed"]]})
            stream = isinstance(reply, Reply) and data.get("stream") is True
            body = reply if isinstance(reply, bytes) else b"".join(reply.stream()) if stream else json.dumps(reply.whole()).encode()
            try:
                self.send_response(status)
                self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass  # NOCA gave up on the call.

        @staticmethod
        def _show(state: LiveState, call: int, line: bytes) -> None:
            if not line.startswith(b"data: {"):
                return
            try:
                choices = json.loads(line[6:]).get("choices") or []
            except (ValueError, AttributeError):
                return  # Display only: NOCA already received the original bytes.
            for choice in choices if isinstance(choices, list) else []:
                delta = choice.get("delta") if isinstance(choice, dict) else None
                state.add(call, delta if isinstance(delta, dict) else {})

        def log_message(self, *_: object) -> None:
            pass

    return Tap
