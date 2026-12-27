"""Makes small local models dependable enough for NOCA.

NOCA accepts only tool calls. A model of a few billion parameters often answers in plain words, breaks the JSON, or puts
a value in the wrong field. This adds short reminders about NOCA's tools, reads the whole reply while showing it live, and
asks again when there is no usable tool call. The model still has to make the call itself: nothing is made up for it.
"""
import json
import time
from collections.abc import Callable, Iterator

TRIES = 3
MAX_TOKENS = 3000
TERMINAL = (
    "\n\nTool reminder: to run a shell command on the target machine, call `terminal` with "
    'command="run" and shell_command="<the shell command>". Example: '
    '{"command": "run", "shell_command": "ls -la /home/ubuntu"}. Never put the shell command in '
    "`command` or `content`. `task_command` and `local_file` only affect the agent's own sandbox, "
    "never the target machine. Do not use run_async for short commands, because an unfinished one "
    "blocks the step from completing. Work without sudo unless a command is refused.")
FINISH = (
    "\n\nWhen this step's result is confirmed, stop and call the `terminate` tool straight away with "
    "status, conclusion, evidence, facts and state. Do not write the result as plain text, and do not "
    "do later steps. Report only values you read from tool output. `evidence` may only hold observation "
    "ids that your own tool calls in this step returned. If you have none yet, first look at the result "
    "once with a tool, and use that id.")
COMPUTER = (
    "\n\nTool reminder for `computer_action`: send exactly one action per call. "
    'Click: {"action":"click","target":{"point":{"space":"capture_px","x":500,"y":400}}}. '
    'Type into the focused field: {"action":"type_text","target":{"focused":true},"text":"..."}. '
    'Shortcut: {"action":"hotkey","target":{"focused":true},"keys":["ctrl","s"]}. '
    'Single key: {"action":"key_press","target":{"focused":true},"key":"Return"}. '
    "Ignore pop-ups and windows that are not part of the step.")
PLAN = (
    "\n\nPlan as few steps as possible, often just one: put opening, reading and related actions in one "
    "step. Never add a step that only reports, summarizes or checks, because the answer is taken from "
    "the facts of the steps that found it. `steps` must be a JSON array with at least one step, never a "
    "string. When replanning, include every completed step again by its id with reuse=true, and give "
    "each new step an id that was never used before.")
REMINDERS = (("terminal", TERMINAL), ("computer_action", COMPUTER), ("terminate", FINISH), ("propose_plan", PLAN))
AGAIN = "Your last reply had no valid tool call ({}), so it was not recorded. Reply with exactly one tool call."
AGAIN_STEP = AGAIN + " If the step is finished, call `terminate` with the facts you already have from tool output."


def tools_of(data: dict) -> list[str]:
    return [str((t.get("function") or {}).get("name")) for t in data.get("tools") or [] if isinstance(t, dict)]


def schemas_of(data: dict) -> dict[str, dict]:
    return {str(f.get("name")): f.get("parameters") or {} for t in data.get("tools") or [] if isinstance(t, dict) and isinstance(f := t.get("function"), dict)}


def kinds(schema: object) -> set[str]:
    """The JSON types a field may have, as far as its schema says so directly."""
    if not isinstance(schema, dict):
        return set()
    own = schema.get("type")
    found = set(own) if isinstance(own, list) else {own} if own else set()
    for option in [*(schema.get("anyOf") or []), *(schema.get("oneOf") or [])]:
        found |= kinds(option)
    return found


def unpacked(args: dict, schema: dict) -> dict:
    """Lists and objects that the model wrote as text, read as what they are. The content stays the same."""
    out = dict(args)
    for name, field in (schema.get("properties") or {}).items():
        wanted = kinds(field)
        if isinstance(out.get(name), str) and wanted & {"array", "object"} and "string" not in wanted:
            try:
                value = json.loads(out[name])
            except ValueError:
                continue
            if isinstance(value, list) and "array" in wanted or isinstance(value, dict) and "object" in wanted:
                out[name] = value
    return out


def mistake(args: dict, schema: dict) -> str:
    """What is plainly wrong with a call, in words the model can act on."""
    missing = [name for name in schema.get("required") or [] if name not in args]
    if missing:
        return "it lacks " + ", ".join(f"`{m}`" for m in missing)
    for name, field in (schema.get("properties") or {}).items():
        wanted = kinds(field)
        if isinstance(args.get(name), str) and wanted & {"array", "object"} and "string" not in wanted:
            return f"`{name}` must be a JSON {'array' if 'array' in wanted else 'object'}, not text"
    return ""


def reminders(data: dict) -> str:
    """What is added to NOCA's first message for the tools this request offers."""
    names, messages = tools_of(data), data.get("messages") or []
    if messages and isinstance(messages[0], dict) and isinstance(messages[0].get("content"), str):
        return "".join(text for name, text in REMINDERS if name in names)
    return ""


def reminded(data: dict) -> dict:
    """The request with reminders for the tools it offers."""
    messages, added = list(data.get("messages") or []), reminders(data)
    if added:
        messages[0] = {**messages[0], "content": messages[0]["content"] + added}
    return {"max_tokens": MAX_TOKENS, **data, "messages": messages}


class Reply:
    """A streamed answer, put together."""

    def __init__(self) -> None:
        self.text, self.thinking, self.finish, self.error = "", "", "stop", ""
        self.tools: dict[int, dict] = {}
        self.changed: list[str] = []  # Arguments that were written as text and passed on as the list or object they are.
        self.head: dict = {}
        self.usage: dict | None = None

    def add(self, chunk: dict) -> dict:
        """Take in one piece, and return its delta for the live view."""
        if chunk.get("error"):
            self.error = str(chunk["error"])
        self.head = self.head or {k: chunk[k] for k in ("id", "created", "model") if k in chunk}
        self.usage = chunk.get("usage") or self.usage
        choice = (chunk.get("choices") or [{}])[0]
        delta = choice.get("delta") or {}
        self.finish = choice.get("finish_reason") or self.finish
        self.text += delta.get("content") or ""
        self.thinking += delta.get("reasoning_content") or delta.get("reasoning") or ""
        for part in delta.get("tool_calls") or []:
            tool, function = self.tools.setdefault(part.get("index", 0), {"id": "", "name": "", "args": ""}), part.get("function") or {}
            tool["id"] = part.get("id") or tool["id"]
            tool["name"] += function.get("name") or ""
            tool["args"] += function.get("arguments") or ""
        return delta

    def problem(self, schemas: dict[str, dict]) -> str:
        """Why NOCA could not use this reply, or nothing. Also reads lists that were written as text."""
        if not self.tools or self.error:
            return "it had no tool call"
        for tool in self.tools.values():
            if tool["name"] not in schemas:
                return f"there is no tool `{tool['name'][:60]}`"
            try:
                args = json.loads(tool["args"] or "{}")
            except ValueError:
                return "its arguments were not valid JSON"
            if not isinstance(args, dict):
                return "its arguments were not a JSON object"
            given, args = args, unpacked(args, schemas[tool["name"]])
            self.changed += [f"`{name}` of `{tool['name']}` was written as text, and was passed on as the {'list' if isinstance(args[name], list) else 'object'} it holds"
                             for name in args if args[name] is not given[name]]
            if wrong := mistake(args, schemas[tool["name"]]):
                return f"in `{tool['name']}`, {wrong}"
            tool["args"] = json.dumps(args)
        return ""

    def summary(self, limit: int = 20000) -> dict:
        """What the model wrote, for the recording."""
        return {"text": self.text[:limit], "thinking": self.thinking[:limit], "tools": [{"name": t["name"][:200], "args": t["args"][:limit]} for _, t in sorted(self.tools.items())]}

    def message(self) -> dict:
        calls = [{"id": t["id"] or f"call_{n}", "type": "function", "function": {"name": t["name"], "arguments": t["args"] or "{}"}} for n, t in sorted(self.tools.items())]
        return {"role": "assistant", "content": self.text or None, **({"reasoning": self.thinking} if self.thinking else {}), **({"tool_calls": calls} if calls else {})}

    def whole(self) -> dict:
        return {"id": "deskwitness", "created": int(time.time()), "model": "local", **self.head, "object": "chat.completion",
                "choices": [{"index": 0, "message": self.message(), "finish_reason": "tool_calls" if self.tools else self.finish}],
                "usage": self.usage or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}

    def stream(self) -> Iterator[bytes]:
        """The same, for a caller that asked for a stream."""
        whole = self.whole()
        choice = whole["choices"][0]
        delta = {**choice["message"], "tool_calls": [{**c, "index": n} for n, c in enumerate(choice["message"].get("tool_calls") or [])]}
        base = {**{k: whole[k] for k in ("id", "created", "model")}, "object": "chat.completion.chunk"}
        for piece in ({"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                      {"choices": [{"index": 0, "delta": {}, "finish_reason": choice["finish_reason"]}]}, {"choices": [], "usage": whole["usage"]}):
            yield b"data: " + json.dumps({**base, **piece}).encode() + b"\n\n"
        yield b"data: [DONE]\n\n"


def steady(data: dict, ask: Callable[[dict], tuple[int, Reply | bytes]], again: Callable[[], None], tries: list[dict] | None = None) -> tuple[int, Reply | bytes]:
    """`ask` sends one request and returns the status with the reply, or with the server's own words when it refused.

    `tries` gets one entry for every reply, also for those that are thrown away: what the model wrote, why it was not used, and what it was told then.
    """
    data = {**reminded(data), "stream": True, "stream_options": {"include_usage": True}}
    names, schemas = tools_of(data), schemas_of(data)
    must = "terminate" in names or "propose_plan" in names  # Elsewhere plain words are a fine answer.
    tries = [] if tries is None else tries
    for left in reversed(range(TRIES)):
        status, reply = ask(data)
        problem = "it could not be read" if status == 500 else reply.problem(schemas) if status == 200 else ""
        tries.append({"status": status, "problem": problem, "kept": True, "reply": reply.summary() if isinstance(reply, Reply) else {"text": reply[:2000].decode(errors="replace")},
                      "changed": list(reply.changed) if isinstance(reply, Reply) else []})
        if not must or not problem or not left:
            break
        said = (reply.text if status == 200 else "") or "(no valid tool call)"
        told = (AGAIN_STEP if "terminate" in names else AGAIN).format(problem)
        tries[-1].update(kept=False, told=told)
        data = {**data, "messages": [*data["messages"], {"role": "assistant", "content": said}, {"role": "user", "content": told}]}
        again()
    if status == 200 and reply.error:
        return 502, json.dumps({"error": {"message": reply.error}}).encode()
    return status, reply
