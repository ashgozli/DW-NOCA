"""Compares what the agent says it did with what the records and the VM show.

No model is asked. For each requirement NOCA marks as met, this looks at four things:
  1. Is the evidence it names a real tool call of this run, and did that call work?
  2. Did the evidence come from the VM, and not from the agent's own scratch space?
  3. Do the values it reports appear in what the tools returned?
  4. Do the files it says it made exist in the VM now, and did they change during the run?
A claim that passes is backed by evidence. That is not a proof that the work is right.

The agent wrote the claims, so they can have any shape and any length: text is cut before it is searched, and a part that has
the wrong shape is reported as evidence that cannot be checked.
"""
import re
from datetime import datetime

from deskwitness.replay import failed

BACKED, LOOK, WEAK, WRONG = "backed", "look", "weak", "wrong"
ORDER = {WRONG: 3, WEAK: 2, LOOK: 1, BACKED: 0}
SCRATCH = {"task_command", "local_command", "local_file"}
PATH = re.compile(r"(?<![\w:/.~-])/(?:home|tmp|var|opt|etc|srv|mnt|media|root|usr)(?:/[\w.@%+~-]+)+")
MADE = re.compile(r"\b(creat|sav|writ|wrote|mak|made|export|download|generat|produc|edit|updat|append|renam|mov|cop(?:y|i))", re.IGNORECASE)
GONE = re.compile(r"\b(delet|remov|eras)", re.IGNORECASE)
NUMBER = re.compile(r"(?<![\w.])\d[\d,]{0,40}(?:\.\d{1,40}){0,6}(?![\w]{0,80}-[0-9a-f]{4})")
QUOTED = re.compile(r"[\"“`]([^\"”`\n]{2,80})[\"”`]")
WEB = re.compile(r"https?://[^\s\"'<>)\]]{1,2000}|(?<![\w.+-])[\w.+-]{1,64}@[\w-]{1,63}\.[\w.]{1,63}")
IDS = re.compile(r"\bsteps? \d{1,9}(?:\s{0,3}(?:-|–|to|and|,)\s{0,3}\d{1,9}){0,20}|\b(?:obs|req|call|state|txn|root|step|s|r)[-_ ]?[0-9a-f]*\d[\w-]*", re.IGNORECASE)
CLOCK_SLACK = 5
MAX_PATHS = 20
MAX_TEXT = 6000  # Of one claim, one fact or the request. Longer text is cut before it is searched.
MAX_CLAIMS = 60
MAX_RESULT = 400_000  # Of what one tool returned.
UNREADABLE = "It names evidence in a form that cannot be checked."
REAL = "The action it names as evidence is real and worked."


def words(value: object) -> str:
    """Text the agent wrote, cut to a length that is safe to search."""
    return (value if isinstance(value, str) else "" if value is None else str(value))[:MAX_TEXT]


def listed(value: object) -> list:
    return value if isinstance(value, list) else []


def paths_in(text: str) -> list[str]:
    return list(dict.fromkeys(p.rstrip(".") for p in PATH.findall(text)))


def own_words(text: str) -> str:
    """A requirement often repeats the whole request, with the instructions that were added to it."""
    return re.split(r"\s*\[(?:Standing instructions|Earlier in this chat)\]", text)[0].strip()


def plain(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace(",", "").lower())


def values_in(text: str) -> list[str]:
    """The checkable parts of a sentence: numbers, quoted words, addresses."""
    text = IDS.sub(" ", PATH.sub(" ", text))
    found = [v.rstrip(".,") for v in WEB.findall(text)]
    rest = WEB.sub(" ", text)
    found += [v.strip() for v in QUOTED.findall(rest)]
    found += [v.rstrip(".,") for v in NUMBER.findall(QUOTED.sub(" ", rest))]
    return [v for v in dict.fromkeys(found) if v]


def has(value: str, text: str) -> bool:
    value = plain(value)
    if re.fullmatch(r"[\d.]+", value):
        return re.search(rf"(?<![\d.]){re.escape(value)}(?!\.?\d)", text) is not None
    return value in text


def text_of(value: object) -> str:
    """All words in a tool's result."""
    if isinstance(value, dict):
        return "\n".join(text_of(v) for v in value.values())
    if isinstance(value, list):
        return "\n".join(map(text_of, value))
    return "" if value is None or isinstance(value, bool) else str(value)


def moment(value: object) -> float | None:
    try:
        return datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return None


def whole_of(task: dict) -> dict:
    whole = task.get("whole")
    return whole if isinstance(whole, dict) else {}


def wanted_paths(task: dict, steps: list[dict]) -> list[str]:
    """Files this run talks about, for a look in the VM."""
    claims = [r for r in listed(whole_of(task).get("requirements"))[:MAX_CLAIMS] if isinstance(r, dict)]
    texts = [words(task.get("query")), *(f"{words(r.get('requirement'))} {words(r.get('reason'))}" for r in claims)]
    texts += [words(f) for s in steps if isinstance(s, dict) for f in listed(s.get("facts"))[:MAX_CLAIMS]]
    return paths_in("\n".join(map(own_words, texts)))[:MAX_PATHS]


def check(task: dict, events: list[dict], steps: list[dict], looked: dict | None = None) -> dict:
    """`looked` is what the VM said about wanted_paths(): {"offset": seconds, "at": time, "files": {path: {...}}}."""
    calls: dict[str, dict] = {}
    steps = [s for s in steps if isinstance(s, dict)]
    for event in events:
        data = event["data"]
        if data.get("event") in ("tool_finished", "tool_error") and isinstance(data.get("call_id"), str):
            calls[data["call_id"]] = {"seq": event["seq"], "tool": data.get("tool"), "problem": failed(data), "text": text_of(data.get("result"))[:MAX_RESULT],
                                      "picture": bool(data.get("artifacts"))}
    seen = {o["id"]: calls.get(o.get("call_id")) if isinstance(o.get("call_id"), str) else None
            for s in steps for o in listed(s.get("observations")) if isinstance(o, dict) and isinstance(o.get("id"), str)}
    facts = {s["step"]: [words(f) for f in listed(s.get("facts"))[:MAX_CLAIMS]] for s in steps if s.get("status") == "completed" and isinstance(s.get("step"), str)}
    asked = plain(own_words(words(task.get("query"))))
    times = [t for e in events if (t := moment(e["data"].get("timestamp"))) is not None]
    span = (times[0], times[-1]) if times else None
    everything = plain("\n".join(c["text"] for c in calls.values()))
    claims = [_claim(r, seen, facts, asked, everything, looked, span) for r in listed(whole_of(task).get("requirements"))[:MAX_CLAIMS]
              if isinstance(r, dict) and (task.get("status") == "succeeded" or r.get("status") == "satisfied")]  # A run that failed claims only what it says it met.
    claims = [c for n, c in enumerate(claims) if c not in claims[:n]]  # NOCA often lists the request twice.
    mistakes = sum(bool(c["problem"]) for c in calls.values())
    counts = {v: sum(c["verdict"] == v for c in claims) for v in ORDER}
    return {"claims": claims, "counts": counts, "looked": (looked or {}).get("at"), "failed_calls": mistakes, "calls": len(calls),
            "files": [{"path": p, **f} for p, f in ((looked or {}).get("files") or {}).items()]}


def unchecked(problem: str) -> dict:
    """The result when the check itself could not be done. It says so, and backs nothing."""
    return {"claims": [], "counts": dict.fromkeys(ORDER, 0), "looked": None, "failed_calls": 0, "calls": 0, "files": [],
            "problem": f"This run could not be checked: {problem}"}


def _claim(claim: dict, seen: dict, facts: dict, asked: str, everything: str, looked: dict | None, span: tuple[float, float] | None) -> dict:
    notes: list[dict] = []

    def note(verdict: str, text: str, seq: int | None = None) -> None:
        if not any(n["text"] == text for n in notes):
            notes.append({"verdict": verdict, "text": text, "seq": seq})

    text, reason = own_words(words(claim.get("requirement"))), words(claim.get("reason"))
    result = {"text": text, "says": words(claim.get("status")), "reason": reason, "notes": notes}
    if claim.get("status") != "satisfied":
        return {**result, "verdict": LOOK, "notes": [{"verdict": LOOK, "text": "The agent itself does not say that this is done.", "seq": None}]}

    evidence = claim.get("evidence")
    if not evidence:
        note(WEAK, "It names no evidence.")
    elif not isinstance(evidence, list):
        note(WEAK, UNREADABLE)
    used, steps = [], set()
    for item in listed(evidence)[:MAX_CLAIMS]:
        # NOCA asks for {"step_id", "observation_id"}. A model may also write only the id.
        name = item.get("observation_id") if isinstance(item, dict) else item
        if not isinstance(name, str):
            note(WEAK, UNREADABLE)
            continue
        if isinstance(item, dict) and isinstance(item.get("step_id"), str):
            steps.add(item["step_id"])
        call = seen.get(name)
        if name not in seen:
            note(WRONG, "It names evidence that is not in the records of this run.")
        elif not call:
            note(WEAK, "The tool call behind its evidence is not in the records.")
        else:
            used.append(call)
            if call["problem"]:
                note(WRONG, f"The action it names as evidence failed: {call['problem']}", call["seq"])
            elif call["tool"] in SCRATCH:
                note(WEAK, "Its evidence comes from its own scratch space, not from the VM.", call["seq"])
            else:
                note(BACKED, REAL, call["seq"])

    # With one requirement per run the facts of all its steps belong to it; otherwise only those it repeats.
    told = "\n".join([reason, *(f for s in sorted(steps) for f in facts.get(s, ()) if any(has(v, plain(reason)) for v in values_in(f)))])
    shown, picture = plain("\n".join(c["text"] for c in used)), next((c for c in used if c["picture"]), None)
    for value in values_in(told):
        if has(value, shown):
            note(BACKED, f"“{value}” is in what the tool returned.")
        elif has(value, asked):
            continue  # Repeating the request shows nothing.
        elif picture:
            note(LOOK, f"“{value}” can only be read in a picture. Look at it.", picture["seq"])
        elif has(value, everything):
            note(LOOK, f"“{value}” appeared in another action than the one it names.")
        else:
            note(WEAK, f"“{value}” is in nothing that any tool returned.")

    if looked:
        for path in [p for p in paths_in(f"{text}\n{reason}") if p in looked["files"]]:
            _look(note, path, looked, text, span)
    if picture and all(n["text"] == REAL for n in notes):
        note(LOOK, "Its evidence is a picture. Look at it.", picture["seq"])
    return {**result, "verdict": max((n["verdict"] for n in notes), key=ORDER.get, default=WEAK)}


def _look(note, path: str, looked: dict, wanted: str, span: tuple[float, float] | None) -> None:
    file = looked["files"][path]
    if not file.get("readable", True):
        return note(LOOK, f"{path} cannot be looked at with this account.")
    if GONE.search(wanted) and not MADE.search(wanted):
        return note(WRONG, f"{path} is still in the VM.") if file["exists"] else note(BACKED, f"{path} is gone from the VM.")
    if not file["exists"]:
        return note(WRONG if MADE.search(wanted) else LOOK, f"{path} is not in the VM.")
    kind = "folder" if file.get("folder") else "file"
    if not MADE.search(wanted):
        return note(BACKED, f"{path} is in the VM.")
    changed = file["time"] - looked["offset"]
    if span and changed > span[1] + CLOCK_SLACK and kind == "file":
        return note(LOOK, f"{path} is in the VM, but something changed it after this run ended.")
    if span is None or changed >= span[0] - CLOCK_SLACK:
        if file.get("size") == 0:
            return note(LOOK, f"{path} was made or changed in this run, but it is empty.")
        return note(BACKED, f"{path} is in the VM, and it was made or changed in this run.")
    note(LOOK, f"The {kind} {path} was there before this run, and this run did not change it.")
