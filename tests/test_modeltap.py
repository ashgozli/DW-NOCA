# Changed from noca-ui by jpliem (https://github.com/jpliem/noca-ui, Apache-2.0). See NOTICE.
import hashlib
import http.client
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from deskwitness.modeltap import LiveState, Target, adjusted, tap_handler


def to(server, name="", effort=""):
    return lambda: Target(f"http://127.0.0.1:{server[1]}/v1", name, "real", effort)


def soon(check, seconds=5):
    """The tap ends a call just after it has answered, so what it leaves behind is waited for."""
    end = time.monotonic() + seconds
    while not check() and time.monotonic() < end:
        time.sleep(0.01)
    return check()


def serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def chunk(**delta):
    return b"data: " + json.dumps({"choices": [{"delta": delta}]}).encode() + b"\n\n"


FIRST = chunk(reasoning_content="Look at ")
REST = chunk(reasoning_content="prices.") + chunk(tool_calls=[{"index": 0, "function": {"name": "browser", "arguments": '{"a"'}}]) \
    + chunk(tool_calls=[{"index": 0, "function": {"arguments": ":1}"}}]) + b"data: [DONE]\n\n"


@pytest.fixture
def tap():
    release, seen, state = threading.Event(), {}, LiveState()

    class Upstream(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.update(auth=self.headers["Authorization"], body=self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(FIRST)
            self.wfile.flush()
            release.wait(5)
            self.wfile.write(REST)

        def log_message(self, *_):
            pass

    upstream = serve(Upstream)
    server = serve(tap_handler(lambda _: state, to(upstream.server_address, "chosen"), "k"))
    yield server, state, release, seen
    server.shutdown()
    upstream.shutdown()


def post(server, path="/v1/chat/completions", key="k"):
    connection = http.client.HTTPConnection(*server.server_address, timeout=5)
    connection.request("POST", path, b'{"x":1}', {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    return connection.getresponse()


def test_shows_thinking_before_the_reply_is_complete_and_forwards_the_reply_unchanged(tap):
    server, state, release, seen = tap
    reply = post(server)
    first = reply.readline()
    version, live = 0, {}
    while not live.get("thinking"):
        version, live = state.wait(version, 5)
    assert live["active"] and live["thinking"] == "Look at "
    release.set()
    assert first + reply.read() == FIRST + REST
    while live["active"]:
        version, live = state.wait(version, 5)
    assert live["thinking"] == "Look at prices."
    assert live["tools"] == [{"name": "browser", "args": '{"a":1}'}]
    assert seen["auth"] == "Bearer real" and json.loads(seen["body"]) == {"x": 1, "model": "chosen"}


def test_reports_502_when_the_model_server_is_unreachable():
    state = LiveState()
    server = serve(tap_handler(lambda _: state, to(("127.0.0.1", 1)), "k"))
    assert post(server).status == 502
    assert soon(lambda: not state.wait(-1, 0)[1]["active"])
    server.shutdown()


def test_rejects_other_paths(tap):
    assert post(tap[0], "/v1/models").status == 404


def test_older_call_cannot_overwrite_the_newer_one():
    state = LiveState()
    old, new = state.begin(), state.begin()
    state.add(old, {"content": "old"})
    state.add(new, {"content": "new"})
    assert state.wait(0, 1)[1]["text"] == "new"


def test_the_real_key_is_only_used_for_callers_that_know_the_taps_key(tap):
    assert post(tap[0], key="guess").status == 401
    assert tap[3] == {}


def test_changes_only_what_the_settings_say():
    body = {"model": "noca/general", "reasoning_effort": "low", "messages": []}
    assert adjusted(body, Target("u", "", "k")) == body
    assert adjusted(body, Target("u", "m", "k", "high")) == {"model": "m", "reasoning_effort": "high", "messages": []}
    assert "reasoning_effort" not in adjusted(body, Target("u", "m", "k", "omit"))


def test_every_call_is_recorded_with_what_noca_sent_and_what_came_back(tap):
    server, state, release, _ = tap
    notes = []
    recording = serve(tap_handler(lambda _: state, to(("127.0.0.1", 1)), "k", lambda live, record: notes.append((live, record))))
    assert post(recording).status == 502  # The model server is not reachable: that call is on record too.
    assert soon(lambda: notes)
    live, record = notes[0]
    assert live is state and record["status"] == 502 and record["sent"] == {"bytes": 7, "sha256": hashlib.sha256(b'{"x":1}').hexdigest(), "messages": 0, "model": "", "last": {"role": "", "text": ""}}
    recording.shutdown()


def test_a_reply_that_was_passed_on_is_recorded_as_kept():
    release, state, notes = threading.Event(), LiveState(), []

    class Upstream(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(FIRST + REST)

        def log_message(self, *_):
            pass

    upstream = serve(Upstream)
    server = serve(tap_handler(lambda _: state, to(upstream.server_address, "chosen"), "k", lambda live, record: (notes.append(record), release.set())))
    assert post(server).read() == FIRST + REST
    assert release.wait(5)
    record = notes[0]
    assert record["status"] == 200 and record["to"]["model"] == "chosen" and len(record["tries"]) == 1 and record["tries"][0]["kept"]
    assert record["tries"][0]["reply"]["thinking"] == "Look at prices." and record["tries"][0]["reply"]["tools"] == [{"name": "browser", "args": '{"a":1}'}]
    json.dumps(record, allow_nan=False)
    server.shutdown()
    upstream.shutdown()


def test_a_record_that_cannot_be_kept_does_not_break_the_model_call(tap):
    server, state, release, _ = tap

    def broken(*_):
        raise OSError("disk full")
    release.set()
    recording = serve(tap_handler(lambda _: state, lambda: Target(f"http://127.0.0.1:{server.server_address[1]}/v1", "", "k"), "k2", broken))
    assert post(recording, key="k2").read() == FIRST + REST
    recording.shutdown()
