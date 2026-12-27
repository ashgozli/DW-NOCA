# Changed from noca-ui by jpliem (https://github.com/jpliem/noca-ui, Apache-2.0). See NOTICE.
"""The page's server, with a small model server behind it."""
import http.client
import json
import re
import socket
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from deskwitness import desks, door, modeltap, server
from deskwitness.settings import Store


class ModelServer(BaseHTTPRequestHandler):
    keys: list = []
    text_only = False

    def do_GET(self):
        self.keys.append(self.headers["Authorization"])
        self.answer({"data": [{"id": "b"}, {"id": "a"}]})

    def do_POST(self):
        self.keys.append(self.headers["Authorization"])
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.text_only and b"image_url" in body:
            return self.answer({"error": "no images"}, 400)
        self.answer({"choices": [{"message": {"tool_calls": [{"function": {"name": "ping", "arguments": '{"color": "Red"}'}}]}}]})

    def answer(self, data, code=200):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def log_message(self, *_):
        pass


def run(handler):
    running = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=running.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return running


@pytest.fixture
def page(monkeypatch, tmp_path):
    model, site = run(type("M", (ModelServer,), {"keys": []})), run(server.Handler)
    origin = f"http://127.0.0.1:{site.server_port}"
    monkeypatch.setattr(server, "PORT", site.server_port)
    monkeypatch.setattr(server, "ORIGIN", origin)
    store = Store(tmp_path / "config")
    monkeypatch.setattr(server, "STORE", store)
    monkeypatch.setattr(desks, "STORE", store)
    monkeypatch.setattr(server, "DESKS", desks.Desks())
    monkeypatch.setattr(server, "DOOR", door.Door(tmp_path / "config"))
    session = server.DOOR.open()

    def ask(method, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", site.server_port, timeout=5)
        connection.request(method, path, json.dumps(body) if body is not None else None,
                           {"Cookie": f"{server.COOKIE}={session}", "Origin": origin, server.KEY_HEADER: server.DOOR.key(session), **headers})
        reply = connection.getresponse()
        return reply, reply.read()
    yield ask, f"http://127.0.0.1:{model.server_port}/v1", model.RequestHandlerClass
    site.shutdown()
    model.shutdown()


@pytest.mark.parametrize("headers", [{"Cookie": ""}, {"Origin": "http://evil.example"}, {"Host": "evil.example"}, {server.KEY_HEADER: ""}, {server.KEY_HEADER: "0" * 64}])
def test_settings_need_this_page_and_a_sign_in(page, headers):
    assert page[0]("POST", "/settings", {"settings": {"model_name": "x"}}, **headers)[0].status == 403
    assert server.STORE.now.model_name == ""


def test_saves_settings_and_never_returns_the_key(page):
    ask, url, _ = page
    reply, body = ask("POST", "/settings", {"settings": {"model_url": url, "model_name": "a"}, "model_key": "secret"})
    assert reply.status == 200 and json.loads(body)["has_key"] and b"secret" not in body
    assert b"secret" not in ask("GET", "/settings.json")[1]
    assert server.target() == (url, "a", "secret", "", False)


def test_explains_a_bad_setting(page):
    reply, body = page[0]("POST", "/settings", {"settings": {"desks": [{"sandbox": "A B"}]}})
    assert reply.status == 400 and "sandbox" in json.loads(body)["error"]


def test_lists_and_tests_models_without_sending_the_key_elsewhere(page):
    ask, url, model = page
    ask("POST", "/settings", {"settings": {"model_url": "http://127.0.0.1:1/v1"}, "model_key": "secret"})
    assert json.loads(ask("POST", "/models", {"model_url": url})[1]) == {"models": ["a", "b"]}
    result = json.loads(ask("POST", "/test", {"model_url": url, "model_name": "a", "model_key": "new"})[1])
    assert result["tools"] and result["images"]
    assert model.keys == [None, "Bearer new"]


def test_notices_a_model_that_cannot_see(page):
    ask, url, model = page
    model.text_only = True
    result = json.loads(ask("POST", "/test", {"model_url": url, "model_name": "a"})[1])
    assert result["tools"] and not result["images"]


def test_the_page_may_show_only_the_chosen_desktops(page, monkeypatch):
    monkeypatch.setattr(server.Desk, "begin", lambda _: None)
    chosen = [{"sandbox": "one", "vm": "vm", "desktop_url": "http://localhost:7000"}]
    assert page[0]("POST", "/settings", {"settings": {"desks": chosen}})[0].status == 200
    assert "frame-src 'self' http://localhost:7000;" in page[0]("GET", "/settings")[0].headers["Content-Security-Policy"]
    for reply in (page[0]("GET", "/settings", Cookie="")[0], page[0]("GET", "/hello?q=x", Cookie="")[0]):
        assert "localhost:7000" not in reply.headers["Content-Security-Policy"]  # A caller that is not signed in does not learn where the desktops are.


@pytest.mark.parametrize(("method", "path"), [("GET", "/shot?task=..%2Fx&seq=1"), ("GET", "/replay.json?task=../../x"), ("GET", "/shot?task=t&seq=../1"),
                                             ("GET", "/shot?path=/etc/passwd"), ("GET", "/file?thread=../x&name=a"), ("POST", "/delete"), ("POST", "/check")])
def test_refuses_names_that_leave_the_recordings(page, monkeypatch, method, path):
    monkeypatch.setattr(server.Desk, "begin", lambda _: None)
    page[0]("POST", "/settings", {"settings": {"desks": [{"sandbox": "one", "vm": "vm", "noca_vm": "vm-1"}]}})
    assert page[0](method, path, {"task": "../../x"} if method == "POST" else None)[0].status in (400, 404)


def test_every_page_needs_a_sign_in(page):
    for path in ("/", "/desk", "/replay", "/settings", "/settings.json", "/config", "/canvas.stream", "/stream", "/glance", "/replay.json?task=t", "/shot?task=t&seq=1", "/desktop", "/words.js", "/style.css"):
        assert page[0]("GET", path, Cookie="")[0].status == 401
        assert page[0]("GET", path, Cookie=f"{server.COOKIE}=guess")[0].status == 401
        assert page[0]("GET", path, Host="evil.example")[0].status == 403
    for path in ("/logo.svg", "/theme.js", "/wall", "/app.js"):
        assert page[0]("GET", path)[0].status in (400, 404)  # Gone with the old look.


def cookie_of(reply):
    return SimpleCookie(reply.headers["Set-Cookie"])[server.COOKIE]


def test_a_link_signs_in_once_and_the_cookie_is_not_the_code(page, tmp_path):
    ask = page[0]
    code = server.link().split("?key=")[1]
    saved = (tmp_path / "config" / door.CODES)
    assert code not in saved.read_text() and saved.stat().st_mode & 0o777 == 0o600  # Only its digest is on the disk.
    reply, _ = ask("GET", f"/?key={code}", Cookie="")
    cookie = cookie_of(reply)
    key = reply.headers["Location"].removeprefix("/#k=")
    assert reply.status == 303 and re.fullmatch("/#k=[0-9a-f]{64}", reply.headers["Location"]) and cookie.value != code and len(cookie.value) >= 40
    assert reply.headers["Clear-Site-Data"] == '"cache", "storage"'  # What another program left in the browser under this address goes first.
    assert key not in (cookie.value, code) and server.DOOR.allows(cookie.value, key) and not server.DOOR.allows(cookie.value, cookie.value)
    assert cookie["httponly"] and cookie["samesite"] == "Strict" and cookie["path"] == "/" and int(cookie["max-age"]) == door.SESSION_SECONDS <= 12 * 3600
    assert ask("GET", "/config", Cookie=f"{server.COOKIE}={cookie.value}")[0].status == 200
    assert ask("GET", f"/?key={code}", Cookie="")[0].status == 401  # Used up.
    assert ask("GET", "/config", Cookie=f"{server.COOKIE}={code}")[0].status == 401  # The code is not a session.
    assert not any(cookie.value in p.read_text() for p in (tmp_path / "config").iterdir() if p.is_file())  # The session is nowhere on the disk.


def test_a_link_ends_after_two_minutes_and_a_session_after_some_hours(page, monkeypatch):
    ask, now = page[0], time.time()
    code = server.link().split("?key=")[1]
    fresh = cookie_of(ask("GET", "/?key=" + server.link().split("?key=")[1], Cookie="")[0]).value
    monkeypatch.setattr(door.time, "time", lambda: now + door.CODE_SECONDS + 1)
    assert ask("GET", f"/?key={code}", Cookie="")[0].status == 401
    assert ask("GET", "/config", Cookie=f"{server.COOKIE}={fresh}")[0].status == 200
    monkeypatch.setattr(door.time, "time", lambda: now + door.SESSION_SECONDS + 1)
    assert ask("GET", "/config", Cookie=f"{server.COOKIE}={fresh}")[0].status == 401


def test_sessions_end_when_the_person_signs_out_or_the_page_starts_again(page, tmp_path):
    ask = page[0]
    code = server.link().split("?key=")[1]
    assert ask("GET", "/config")[0].status == 200
    assert ask("POST", "/signout", {})[0].status == 200
    assert ask("GET", "/config")[0].status == 401 and ask("GET", f"/?key={code}", Cookie="")[0].status == 401  # Waiting links end too.
    again = door.Door(tmp_path / "config")  # The page was started again: nothing it knew before lets anybody in.
    assert not again._sessions


def test_signing_out_clears_what_the_browser_kept_and_ends_the_streams(page, monkeypatch):
    ask = page[0]
    monkeypatch.setattr(server, "PING_SECONDS", 0.2)
    connection = http.client.HTTPConnection("127.0.0.1", server.PORT, timeout=10)
    session = server.DOOR.enter(server.link().split("?key=")[1])
    connection.request("GET", "/canvas.stream", headers={"Cookie": f"{server.COOKIE}={session}"})
    stream = connection.getresponse()
    assert stream.status == 200
    reply, _ = ask("POST", "/signout", {})
    assert reply.status == 200 and reply.headers["Clear-Site-Data"] == '"storage"'
    started = time.time()
    while stream.read(4096):  # A stream that was open before stops too, instead of going on until the tab is closed.
        assert time.time() - started < 8
    assert not server.DOOR.knows(session)


def test_a_session_is_found_among_other_cookies_and_odd_ones_break_nothing(page):
    ask = page[0]
    session = server.DOOR.enter(server.link().split("?key=")[1])
    good = f"{server.COOKIE}={session}"
    for cookie in (good, f"other=1; {good}", f"{server.COOKIE}=stale-cookie-of-another-port-0000; {good}", f'bad"quote=x; a=b=c; {good}; trailing', f"x={'y' * 5000}; {good}"):
        assert ask("GET", "/config", Cookie=cookie)[0].status == 200, cookie
    for cookie in ("", "=", ";;;", f"{server.COOKIE}=", f"{server.COOKIE}={session}x", f"not{server.COOKIE}={session}", f"{server.COOKIE}=" + "a" * 20_000, "\x01\xff"):
        assert ask("GET", "/config", Cookie=cookie)[0].status == 401, cookie[:40]
    assert ask("GET", "/config", Cookie="; ".join(f"{server.COOKIE}={'a' * 30}{n}" for n in range(20)) + f"; {good}")[0].status == 401  # Only a few are looked at.


def test_the_command_can_tell_the_real_page_from_another_program_on_its_port(page, tmp_path):
    ask = page[0]
    server.DOOR.announce()
    proof = (tmp_path / "config" / door.PROOF)
    assert proof.stat().st_mode & 0o777 == 0o600
    answer = json.loads(ask("GET", "/hello?q=abc", Cookie="")[1])["proof"]  # Needs no sign-in, and gives nothing else away.
    assert server.DOOR.proven("abc", answer, server.PORT) and not server.DOOR.proven("abd", answer, server.PORT) and proof.read_text() not in answer
    assert not server.DOOR.proven("abc", answer, server.PORT + 1)  # An answer is for one port: it proves nothing about a program on another.
    assert not door.Door(tmp_path / "other").proven("abc", answer, server.PORT) and not server.DOOR.proven("abc", "", server.PORT)
    assert door.Door(tmp_path / "other").expected("abc", server.PORT) == "" and server.DOOR.expected("abc", server.PORT) == answer


def test_an_answer_is_a_decision_or_words(page, monkeypatch):
    monkeypatch.setattr(server.Desk, "begin", lambda _: None)
    page[0]("POST", "/settings", {"settings": {"desks": [{"sandbox": "one", "vm": "vm", "noca_vm": "vm-1"}]}})
    for body in ({"decision": "approve", "message": "but only once"}, {"decision": "approve", "look": True}, {}, {"decision": "maybe"}, {"message": 5}):
        reply, text = page[0]("POST", "/answer", {"agent": "one", "task": "t", "request": "r", **body})
        assert reply.status == 400, text


def test_a_caller_that_sends_nothing_does_not_hold_a_thread(page, monkeypatch):
    assert 0 < server.Handler.timeout <= 60 and 0 < modeltap.REQUEST_SECONDS <= 120
    handler = modeltap.tap_handler(lambda _: None, lambda: None, "key")
    assert handler.timeout == modeltap.REQUEST_SECONDS
    monkeypatch.setattr(server.Handler, "timeout", 0.3)
    site = server.serve(0, server.Handler)
    threading.Thread(target=site.serve_forever, daemon=True).start()
    silent = socket.create_connection(("127.0.0.1", site.server_port))
    silent.settimeout(3)
    assert silent.recv(10) == b""  # The server gave up on it.
    site.shutdown()


def test_only_so_many_connections_are_open_at_one_time(monkeypatch):
    site = server.serve(0, server.Handler, most=3)
    monkeypatch.setattr(server, "PORT", site.server_port)
    monkeypatch.setattr(server, "ORIGIN", f"http://127.0.0.1:{site.server_port}")
    threading.Thread(target=site.serve_forever, daemon=True).start()
    held = [socket.create_connection(("127.0.0.1", site.server_port)) for _ in range(3)]
    time.sleep(0.2)
    extra = socket.create_connection(("127.0.0.1", site.server_port))
    extra.settimeout(3)
    assert extra.recv(10) == b""  # One more is closed at once.
    for connection in held:
        connection.close()
    time.sleep(0.3)
    reply = http.client.HTTPConnection("127.0.0.1", site.server_port, timeout=3)
    reply.request("GET", "/hello?q=x")
    assert reply.getresponse().status == 200  # And there is room again when the others have gone.
    site.shutdown()
    assert server.MAX_OPEN <= 128 and server.MAX_OPEN_TAP <= 64


def test_numbers_that_are_not_numbers_reach_the_page_as_valid_json(page, monkeypatch):
    monkeypatch.setattr(server.STORE, "for_page", lambda: {"a": float("nan"), "b": float("inf")})
    reply, body = page[0]("GET", "/settings.json")
    assert reply.status == 200 and json.loads(body, parse_constant=lambda name: pytest.fail(name))["a"] == "NaN"


def test_an_error_nobody_expected_is_an_answer_and_not_a_dropped_connection(page, monkeypatch):
    for error, status in ((KeyError("a form nobody expected"), 502), (AttributeError("a form nobody expected"), 500), (ZeroDivisionError(), 500)):
        def broken(error=error):
            raise error
        monkeypatch.setattr(server.STORE, "for_page", broken)
        reply, body = page[0]("GET", "/settings.json")
        assert reply.status == status and json.loads(body)["error"]
    assert page[0]("GET", "/config")[0].status == 200  # And the server goes on.


def test_a_file_the_model_made_is_only_shown_when_it_is_harmless(page, monkeypatch):
    monkeypatch.setattr(server.Desk, "begin", lambda _: None)
    page[0]("POST", "/settings", {"settings": {"desks": [{"sandbox": "one", "vm": "vm", "noca_vm": "vm-1"}]}})
    monkeypatch.setattr(server.DESKS.get("one").vm, "read_file", lambda *_: b"<script>alert(1)</script>")
    for name in ("a.html", "a.svg", "a"):
        reply, _ = page[0]("GET", f"/file?thread=t&name={name}&preview=1")
        assert reply.headers["Content-Type"] == "application/octet-stream" and reply.headers["Content-Disposition"].startswith("attachment")


def test_the_page_key_of_earlier_versions_opens_nothing_and_is_removed_at_the_start(tmp_path):
    (tmp_path / "page.token").write_text("old-key")
    made = door.Door(tmp_path)
    assert made.enter("old-key") is None and not made.knows("old-key")
    made.announce()
    assert not (tmp_path / "page.token").exists() and (tmp_path / "server.proof").stat().st_mode & 0o777 == 0o600
