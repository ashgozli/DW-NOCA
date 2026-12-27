"""Help for small local models, and which agent a model call belongs to."""
import json

import pytest

from deskwitness.desks import Desks
from deskwitness.modeltap import LiveState
from deskwitness.records import Records
from deskwitness.steady import Reply, steady

TOOLS = [{"function": {"name": n}} for n in ("terminal", "terminate")]
ASK = {"messages": [{"role": "system", "content": "Work."}], "tools": TOOLS}


def reply(text="", name="", args="{}", error=None):
    made = Reply()
    made.add({"id": "x", "model": "m", "choices": [{"delta": {"content": text, "reasoning": "Hm. "}}]})
    if name:
        for part in ({"index": 0, "id": "c1", "function": {"name": name, "arguments": args[:3]}}, {"index": 0, "function": {"arguments": args[3:]}}):
            made.add({"choices": [{"delta": {"tool_calls": [part]}}]})
    if error:
        made.add({"error": error})
    return made


def run(*replies, data=ASK):
    asked, waiting, again = [], list(replies), []

    def ask(request):
        asked.append(request)
        return waiting.pop(0)
    return steady(data, ask, lambda: again.append(1)), asked, len(again)


def test_a_good_reply_is_used_as_it_is():
    (status, found), asked, again = run((200, reply(name="terminal", args='{"command": "run"}')))
    call = found.whole()["choices"][0]["message"]["tool_calls"][0]
    assert (status, again) == (200, 0) and call["id"] == "c1" and json.loads(call["function"]["arguments"]) == {"command": "run"}
    assert "shell_command" in asked[0]["messages"][0]["content"] and "propose_plan" not in asked[0]["messages"][0]["content"]
    assert ASK["messages"][0]["content"] == "Work."


@pytest.mark.parametrize("bad", [(200, reply("I am done")), (200, reply(name="terminal", args='{"command": ')), (200, reply(name="invented")),
                                 (200, reply(name="terminal", args="[1, 2]")), (500, b"broken"), (200, reply(error="cannot parse"))])
def test_a_broken_reply_is_asked_for_again(bad):
    (status, found), asked, again = run(bad, (200, reply(name="terminate")))
    assert status == 200 and found.tools and again == 1 and "no valid tool call" in asked[1]["messages"][-1]["content"]


COMPUTER = {**ASK, "tools": [*TOOLS, {"function": {"name": "computer_action", "parameters": {
    "required": ["state_id", "actions"], "properties": {"state_id": {"type": "string"}, "note": {"type": "string"}, "actions": {"type": "array"}}}}}]}


def test_a_list_written_as_text_is_read_as_a_list():
    args = {"state_id": "s", "note": "[1]", "actions": '[{"action": "click"}]'}
    (_, found), _, again = run((200, reply(name="computer_action", args=json.dumps(args))), data=COMPUTER)
    sent = json.loads(found.whole()["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"])
    assert again == 0 and sent == {"state_id": "s", "note": "[1]", "actions": [{"action": "click"}]}


@pytest.mark.parametrize(("args", "why"), [({"actions": []}, "it lacks `state_id`"), ({"state_id": "s", "actions": "[{}}]"}, "`actions` must be a JSON array")])
def test_a_call_with_a_plain_mistake_is_told_what_is_wrong(args, why):
    _, asked, again = run((200, reply(name="computer_action", args=json.dumps(args))), (200, reply(name="terminate")), data=COMPUTER)
    assert again == 1 and why in asked[1]["messages"][-1]["content"]


def test_it_gives_up_after_three_tries():
    (status, _), asked, _ = run(*[(200, reply("no"))] * 5)
    assert status == 200 and len(asked) == 3


def test_every_reply_is_on_record_also_the_ones_that_were_thrown_away():
    tries: list = []
    waiting = [(200, reply("I am done")), (200, reply(name="terminal", args='{"command": ')), (200, reply(name="terminate"))]
    status, found = steady(ASK, lambda _: waiting.pop(0), lambda: None, tries)
    assert status == 200 and [t["kept"] for t in tries] == [False, False, True]
    assert tries[0]["reply"]["text"] == "I am done" and tries[0]["reply"]["thinking"] == "Hm. " and "no valid tool call" in tries[0]["told"]
    assert tries[1]["reply"]["tools"] == [{"name": "terminal", "args": '{"command": '}] and tries[1]["problem"] and tries[2]["problem"] == ""
    json.dumps(tries, allow_nan=False)


def test_what_was_changed_in_a_reply_is_on_record():
    tries: list = []
    args = {"state_id": "s", "note": "[1]", "actions": '[{"action": "click"}]'}
    steady(COMPUTER, lambda _: (200, reply(name="computer_action", args=json.dumps(args))), lambda: None, tries)
    assert len(tries) == 1 and tries[0]["kept"] and tries[0]["changed"]


def test_a_refusal_is_passed_on():
    assert run((401, b"no key"))[0] == (401, b"no key")


def test_plain_words_are_fine_when_no_action_is_needed():
    assert run((200, reply("A summary")), data={**ASK, "tools": []})[2] == 0


def test_a_stream_says_the_same():
    lines = [json.loads(line[6:]) for line in b"".join(reply("Hi", "terminal").stream()).split(b"\n\n") if line.startswith(b"data: {")]
    assert lines[0]["choices"][0]["delta"]["tool_calls"][0]["index"] == 0 and lines[1]["choices"][0]["finish_reason"] == "tool_calls"


class PretendDesk:
    def __init__(self, name, query, status="running"):
        self.id, self.live, self.records = name, LiveState(), Records()
        self.records.apply({"type": "tasks", "tasks": [[name, query, status, 0, None]], "asks": []})

    def close(self):
        pass


def test_each_model_call_is_shown_at_the_right_agent():
    desks = Desks()
    one, two = PretendDesk("one", 'Read "a\\b"\nthen stop'), PretendDesk("two", "Read c")
    desks.all = {"one": one, "two": two}
    inside = json.dumps({"requirements": ['Read "a\\b"\nthen stop']})
    assert desks.watcher({"messages": [{"content": inside}]}) is one.live
    assert desks.watcher({"messages": [{"content": "Read c"}]}) is two.live
    assert desks.watcher({"messages": [{"content": "Something else"}]}) is desks.nobody
    desks.all["two"] = PretendDesk("two", "Read c", "stopped")
    assert desks.watcher({"messages": [{"content": "Shortened"}]}) is one.live
