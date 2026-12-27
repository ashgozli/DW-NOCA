# Changed from noca-ui by jpliem (https://github.com/jpliem/noca-ui, Apache-2.0). See NOTICE.
import json

import pytest

from deskwitness.settings import Settings, Store, checked, key_in_clear, this_computer


@pytest.mark.parametrize("bad", [
    {"model_url": "file:///etc/passwd"}, {"model_url": "http://u:p@host/v1"}, {"model_url": "http://host:port/v1"},
    {"docker_host": "ssh://x"}, {"steady": "yes"}, {"desks": [{}, {}]}, {"desks": "agent"},
    {"default_mode": "anything"}, {"reasoning_effort": "max"}, {"ideas": "text"}, {"rules": 3}, {"other": "x"},
])
def test_refuses_bad_settings(bad):
    with pytest.raises(ValueError):
        checked(bad)


DESK = {"sandbox": "agent", "vm": "noca-vm", "noca_vm": "vm-1"}


@pytest.mark.parametrize("bad", [
    {"vm": "-oProxyCommand=sh"}, {"vm": "a b"}, {"vm": "multipass:--all"}, {"vm": "multipass:"}, {"noca_vm": "--help"}, {"noca_vm": ""}, {"files_dir": "/home/../etc"},
    {"files_dir": "/a b"}, {"files_dir": "relative"}, {"desktop_url": "http://host; script-src *"}, {"desktop_url": "http://host/path"},
    {"desktop_url": "http://127.0.0.1:6080"}, {"sandbox": "--help"}, {"sandbox": "../x"}, {"other": "x"}, {"vm": 3},
])
def test_refuses_a_bad_agent(bad):
    checked({"desks": [DESK]})
    with pytest.raises(ValueError):
        checked({"desks": [{**DESK, **bad}]})


def test_completes_the_model_address():
    assert checked({"model_url": "http://host:11434/"}).model_url == "http://host:11434/v1"
    assert checked({"model_url": "https://host/api/v1/"}).model_url == "https://host/api/v1"


def test_saved_settings_are_read_again(tmp_path):
    Store(tmp_path).save({"model_name": "m", "ideas": ["a", " ", "b"]}, model_key="secret")
    again = Store(tmp_path)
    assert (again.now.model_name, again.now.ideas, again.secret("model.key")) == ("m", ("a", "b"), "secret")


def test_secrets_are_private_and_never_shown(tmp_path):
    store = Store(tmp_path)
    store.save({"desks": [DESK]}, model_key="secret", vnc_passwords={"agent": "hidden"})
    assert (tmp_path / "model.key").stat().st_mode & 0o777 == 0o600
    shown = store.for_page()
    assert shown["has_key"] and shown["has_vnc_password"] == ["agent"] and "secret" not in str(shown) and "hidden" not in str(shown)


def test_a_saved_key_does_not_follow_to_another_server(tmp_path):
    store = Store(tmp_path)
    store.save({"model_url": "http://one/v1"}, model_key="secret")
    store.save({"model_url": "http://one/v2"})
    assert store.secret("model.key") == "secret"
    store.save({"model_url": "http://two/v1"})
    assert store.secret("model.key") == ""


def test_a_refused_change_saves_nothing(tmp_path):
    store = Store(tmp_path)
    with pytest.raises(ValueError):
        store.save({"model_name": "m", "desks": [{**DESK, "sandbox": "BAD NAME"}]}, model_key="k")
    assert store.now == Settings() and not store.secret("model.key")


@pytest.mark.parametrize("name", ["../model.key", "/etc/hosts", "a/b", "..", "", ".hidden", "vnc.x.pass/../../y", "a\\b", "A.key", "x" * 101, "a\x00b"])
def test_no_name_leads_out_of_the_settings_folder(tmp_path, name):
    store = Store(tmp_path / "config")
    for use in (store.file, store.secret, store.token, store.new_token, lambda n: store._write(n, "x")):
        with pytest.raises(ValueError):
            use(name)
    assert not list(tmp_path.rglob("*"))


def test_the_files_of_the_settings_are_in_their_folder(tmp_path):
    store = Store(tmp_path)
    assert store.file("vnc.desk-1.pass") == tmp_path / "vnc.desk-1.pass"
    assert store.token("tap.token") == (tmp_path / "tap.token").read_text() and not (tmp_path / "tap.token.new").exists()


def test_a_desktop_password_must_belong_to_an_agent(tmp_path):
    with pytest.raises(ValueError):
        Store(tmp_path).save({"desks": [DESK]}, vnc_passwords={"../model": "x"})


def test_agents_are_read_again_after_a_restart(tmp_path):
    Store(tmp_path).save({"desks": [DESK]})
    assert Store(tmp_path).now.desks[0].noca_vm == "vm-1"


@pytest.mark.parametrize("host", ["127.0.0.1", "127.1", "127.0.1", "2130706433", "0x7f.0.0.1", "0x7f000001", "0177.0.0.1", "017700000001", "0.0.0.0", "0", "127.255.255.254", "[::1]", "[::ffff:127.0.0.1]", "[::]"])
def test_every_way_to_write_this_computer_as_a_number_is_refused_for_the_desktop(host):
    assert this_computer(host.strip("[]"))
    with pytest.raises(ValueError, match="localhost"):
        checked({"desks": [{**DESK, "desktop_url": f"http://{host}:6080"}]})


@pytest.mark.parametrize("address", ["http://localhost:6080", "http://desk.localhost:6080", "https://desk.example.org", "http://192.168.1.20:6080", "http://10.0.0.5:6080"])
def test_other_desktop_addresses_are_accepted(address):
    assert checked({"desks": [{**DESK, "desktop_url": address}]}).desks[0].desktop_url == address


def test_a_desktop_password_does_not_follow_to_another_desktop(tmp_path):
    store = Store(tmp_path)
    store.save({"desks": [{**DESK, "desktop_url": "http://localhost:6080"}]}, vnc_passwords={"agent": "hidden"})
    store.save({"desks": [{**DESK, "desktop_url": "http://localhost:6080", "files_dir": "/home/me/files"}]})
    assert store.secret("vnc.agent.pass") == "hidden"  # Another setting of the same agent keeps it.
    for other in ("https://localhost:6080", "http://localhost:6081", "http://other.example:6080", ""):
        store.save({"desks": [{**DESK, "desktop_url": "http://localhost:6080"}]}, vnc_passwords={"agent": "hidden"})
        store.save({"desks": [{**DESK, "desktop_url": other}]})
        assert store.secret("vnc.agent.pass") == "", other  # Another scheme, port or host: the password is gone.
    store.save({"desks": [{**DESK, "desktop_url": "http://new.example:6080"}]}, vnc_passwords={"agent": "new"})
    assert store.secret("vnc.agent.pass") == "new"  # A password given with the new address is kept.


def test_a_settings_file_from_another_version_still_opens(tmp_path):
    Store(tmp_path).save({"model_name": "m", "desks": [DESK]})
    path = tmp_path / "settings.json"
    saved = json.loads(path.read_text())
    path.write_text(json.dumps({**saved, "theme": "light", "new_in_a_later_version": [1], "desks": [{**saved["desks"][0], "colour": "red"}]}))
    again = Store(tmp_path)
    assert again.now.model_name == "m" and again.now.desks[0].noca_vm == "vm-1" and again.problem == ""
    with pytest.raises(ValueError):
        again.save({"theme": "light"})  # What the page sends is still checked strictly.


@pytest.mark.parametrize("text", ["not json", "[1, 2]", '{"model_url": "file:///etc/passwd"}', '{"desks": [{"sandbox": "--help"}]}'])
def test_a_settings_file_that_cannot_be_used_says_so_and_changes_nothing(tmp_path, text):
    (tmp_path / "settings.json").write_text(text)
    store = Store(tmp_path)
    assert store.now == Settings() and "could not be used" in store.problem and store.for_page()["problem"]
    store.save({"model_name": "m"})
    assert store.problem == ""


@pytest.mark.parametrize(("address", "clear"), [("http://192.168.1.20:11434/v1", True), ("http://models.example/v1", True), ("https://models.example/v1", False),
                                               ("http://127.0.0.1:11434/v1", False), ("http://localhost:11434/v1", False), ("http://[::1]:11434/v1", False), ("http://127.1:11434/v1", False)])
def test_a_key_that_would_cross_the_network_unprotected_is_pointed_out(tmp_path, address, clear):
    assert key_in_clear(address) is clear
    store = Store(tmp_path)
    store.save({"model_url": address}, model_key="secret")
    assert store.for_page()["key_in_clear"] is clear
    store.save({}, model_key="")
    assert store.for_page()["key_in_clear"] is False  # Without a key there is nothing to read.


def test_a_new_secret_replaces_the_old_one(tmp_path):
    store = Store(tmp_path)
    first = store.token("tap.token")
    assert store.token("tap.token") == first and store.new_token("tap.token") != first and (tmp_path / "tap.token").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("address", ["http://:pw@host:1/v1", "http://user@host/v1", "http://@host/v1", "http://127.0.0.1.:11434/v1", "http://host./v1", "http://127.0.0.%31:80/v1",
                                     "http://*.example.com/v1", "http://１２７.0.0.1:1/v1", "http://ho\u200bst/v1", "http://-host/v1", "http://a..b/v1", "http://host\\@other/v1"])
def test_an_address_has_one_plain_form_and_no_name_or_password_in_it(address):
    with pytest.raises(ValueError, match="must look like"):
        checked({"model_url": address})
    with pytest.raises(ValueError):
        checked({"desks": [{**DESK, "desktop_url": address.removesuffix("/v1")}]})


def test_a_desktop_password_does_not_follow_to_another_vm(tmp_path):
    store, desk = Store(tmp_path), {**DESK, "desktop_url": "http://localhost:6080"}
    store.save({"desks": [desk]}, vnc_passwords={"agent": "hidden"})
    store.save({"desks": [{**desk, "noca_vm": "vm-2"}]})  # The same address now leads to the desktop of another VM.
    assert store.secret("vnc.agent.pass") == ""


def test_a_key_is_not_used_while_nobody_knows_which_server_it_was_for(tmp_path):
    Store(tmp_path).save({"model_url": "http://one/v1"}, model_key="secret")
    (tmp_path / "settings.json").write_text("not json")  # The address is the built-in one now, and the key was saved for another.
    store = Store(tmp_path)
    assert store.problem and store.model() == (Settings(), "") and store.secret("model.key") == "secret"
    store.save({"model_url": "http://two/v1"})
    assert store.secret("model.key") == "" and store.model()[1] == ""  # Saving without a key does not bring the old one back.
    store.save({"model_url": "http://two/v1"}, model_key="new")
    assert store.model() == (store.now, "new")
