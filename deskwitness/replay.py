"""Turns the records of one run into frames that can be stepped through: what it did, why, what came back, and the picture.

The step numbers are made here, on the server, so that the page, a recording and a later reviewer all mean the same step by the same number.
"""
from datetime import datetime

from deskwitness.records import ARTIFACT, Reading, elements_of, failed, parsed, pretty
from deskwitness.records import words as text_of
from deskwitness.vmlink import target_of

RESULT_CHARS = 6000
OWN = {"task_command", "local_command", "local_file", "step_details", "terminate", "propose_plan", "assess"}  # Nothing on the desktop changes.


def seconds(start: str | None, end: str | None) -> float | None:
    try:
        return round((datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds(), 1)
    except (TypeError, ValueError):
        return None


def said(reply: object) -> str:
    """One reply of the model as text: its thinking, its words, and the tool calls it wanted."""
    if not isinstance(reply, dict):
        return text_of(reply)
    tools = reply.get("tools") if isinstance(reply.get("tools"), list) else []
    parts = [f"Thinking: {text_of(reply.get('thinking'))}" if reply.get("thinking") else "", text_of(reply.get("text")),
             *(f"Tool call: {text_of(t.get('name'))} {text_of(t.get('args'))}" for t in tools if isinstance(t, dict))]
    return "\n\n".join(p for p in parts if p) or "(nothing)"


def frames(events: list[dict], shots: dict[str, dict]) -> list[dict]:
    found: list[dict] = []
    words: list[dict] = []
    plan: dict[str, str] = {}
    page: dict[int, str] = {}
    opened: dict[str, dict] = {}
    reading = Reading()
    picture: dict | None = None  # The newest picture of the desktop.

    def add(kind: str, event: dict, **more: object) -> dict:
        frame = {"kind": kind, "seq": event["seq"], "time": event["data"].get("timestamp"), "words": list(words), "before": picture, **more}
        words.clear()
        found.append(frame)
        return frame

    def action(event: dict, args: dict) -> dict:
        data = event["data"]
        step = data.get("step_id") if isinstance(data.get("step_id"), str) else None
        index = args.get("index")
        return add("action", event, tool=text_of(data.get("tool")) or "unknown", args=args, step=step, about=plan.get(step, ""), call=text_of(data.get("call_id")),
                   label=page.get(index, "") if isinstance(index, int) else "", text="", problem="", seconds=None, after=None, box=None, done=False)

    for event in events:
        data, name = event["data"], event["data"].get("event")
        seq, own = event["seq"], shots.get(str(event["seq"]))
        entries = reading.entries(event)
        if event["kind"] == "progress":
            given = data.get("plan")
            steps = [s for s in given.get("steps") or [] if isinstance(s, dict) and isinstance(s.get("id"), str)] if isinstance(given, dict) and isinstance(given.get("steps"), list) else []
            plan.update({s["id"]: text_of(s.get("description")) for s in steps})
            if steps and data.get("reason") == "plan_activated":
                add("plan", event, steps=[{"id": s["id"], "text": text_of(s.get("description"))} for s in steps])
        elif event["kind"] == "person":
            for entry in entries:
                add("person", event, text=entry["text"], who=entry.get("who", "person"))
        elif event["kind"] == "decision":
            for entry in entries:
                add("decision", event, **{k: entry[k] for k in ("who", "answer", "mode", "problem")}, request=text_of(data.get("request_id")),
                    fingerprint=text_of(data.get("fingerprint")), text=text_of(data.get("text")))
        elif event["kind"] == "model":
            tries = [t for t in data.get("tries") or [] if isinstance(t, dict)] if isinstance(data.get("tries"), list) else []
            if any(not t.get("kept") for t in tries) or data.get("changed"):
                add("model", event, tries=[{"kept": bool(t.get("kept")), "problem": text_of(t.get("problem")), "reply": said(t.get("reply"))[:RESULT_CHARS]} for t in tries],
                    added=text_of(data.get("added"))[:RESULT_CHARS], changed=[text_of(c) for c in data.get("changed") or []] if isinstance(data.get("changed"), list) else [],
                    sent=data.get("sent") if isinstance(data.get("sent"), dict) else {})
        elif name == "model_response":
            for entry in entries:
                if entry["kind"] in ("thinking", "says"):
                    words.append({"kind": entry["kind"], "text": entry["text"]})
        elif name == "tool_started":
            args = parsed(data.get("arguments"))
            frame = action(event, args)
            target = target_of(frame["tool"], args) or {}
            spot = target.get("region") or ({**target["point"], "width": 0, "height": 0} if "point" in target else None)
            frame["box"] = {k: spot[k] for k in ("x", "y", "width", "height") if k in spot} if spot else None
            opened[frame["call"]] = frame
        elif name in ("tool_finished", "tool_error", "tool_validation_error"):
            frame = opened.pop(text_of(data.get("call_id")), None) or action(event, {})
            frame.update(done=True, end=seq, problem=failed(data), text=pretty(data.get("result"))[:RESULT_CHARS] if "result" in data else "",
                         seconds=seconds(frame["time"], data.get("timestamp")))
            if data.get("tool") == "browser":
                page = elements_of(data.get("result")) or page
            given = data.get("artifacts")
            artifact = next((a for a in given if isinstance(a, str) and ARTIFACT.fullmatch(a)), None) if isinstance(given, list) else None
            if own is not None:
                picture = {"shot": seq}
                frame["box"] = frame["box"] or own.get("box")
            elif artifact:
                picture = {"path": artifact}
            if own is not None or artifact:
                frame["after"] = picture
            elif frame["tool"] in OWN:
                frame["after"] = frame["before"]
        elif event["kind"] == "audit" and data.get("error"):
            add("problem", event, name=text_of(name), text=text_of(data["error"]))
        if own is not None and name != "tool_finished":
            picture = {"shot": seq}
            if found:
                found[-1]["after"] = picture
    if words:
        found.append({"kind": "words", "seq": events[-1]["seq"], "time": None, "words": list(words), "before": picture, "after": picture})
    number = 0
    for frame in found:  # Only what the agent did gets a number.
        if frame["kind"] == "action":
            number += 1
            frame["number"] = number
    return found


def replay(task: dict, events: list[dict], shots: dict[str, dict], decisions: list[dict] | None = None, stopped: str = "") -> dict:
    made = frames(events, shots)
    times = [t for e in events if isinstance(t := e["data"].get("timestamp"), str)]
    return {"id": task["id"], "query": text_of(task.get("query")), "status": text_of(task.get("status")), "final": task.get("final") if isinstance(task.get("final"), str) else None,
            "calls": task.get("calls") if isinstance(task.get("calls"), int) else None,
            "seconds": seconds(times[0], times[-1]) if times else None, "frames": made, "start": times[0] if times else None,
            "problems": sum(bool(f.get("problem")) for f in made), "decisions": decisions or [], "recording_stopped": stopped}
