"""The parts of one run, for the canvas: NOCA's planner, the steps of its plan, and its assessor.

NOCA runs these inside one agent. Each step is carried out by an executor of its own, so the steps are the agent's sub-agents.
"""
ENDED = {"succeeded", "failed", "stopped"}
MAX_STEPS = 40
MAX_SEEN = 16
TEXT = 200


class Tree:
    def __init__(self) -> None:
        self.steps: dict[str, dict] = {}
        self.planned = self.assessing = self.assessed = False
        self.plans = 0
        self.acting = ""  # The step whose executor ran last.
        self.seen: dict[str, list[int]] = {}  # For each step, the numbers of its last finished actions. A picture is kept under the same number.

    def event(self, kind: str, data: dict, seq: int = 0) -> None:
        """Take in one record of the run. `seq` is the record's number in the run."""
        reason, phase, step = data.get("reason"), data.get("phase"), data.get("step_id")
        if kind == "progress":
            plan = data.get("plan")
            if reason == "plan_activated" and isinstance(plan, dict) and isinstance(plan.get("steps"), list):
                self.planned, self.assessing, self.plans = True, False, self.plans + 1
                old, self.steps = self.steps, {}
                for step in plan["steps"][:MAX_STEPS]:
                    if isinstance(step, dict) and isinstance(step.get("id"), str):
                        after = step.get("dependencies")
                        self.steps[step["id"]] = {**old.get(step["id"], {"state": "", "actions": 0, "failed": 0}), "id": step["id"],
                                                  "text": str(step.get("description") or "")[:TEXT], "profile": str(step.get("profile") or ""),
                                                  "after": [a for a in after if isinstance(a, str)] if isinstance(after, list) else []}
            elif reason == "steps_started":
                for name in data.get("started_steps") or []:
                    if name in self.steps:
                        self.steps[name]["state"], self.acting = "acting", name
            elif reason in ("initial_plan", "replanning", "replan"):
                self.planned = False
            elif reason == "completion_assessed":
                self.assessing, self.assessed = False, True
        elif kind == "audit":
            if phase == "assessment":
                self.assessing = True
            elif phase == "planner":
                self.assessing = False
            if isinstance(step, str) and step in self.steps:
                if data.get("event") == "tool_started":
                    self.steps[step]["actions"] += 1
                    self.acting = step
                elif data.get("event") in ("tool_error", "tool_validation_error"):
                    self.steps[step]["failed"] += 1
                if seq and data.get("event") in ("tool_finished", "tool_error"):
                    self.seen[step] = [*self.seen.get(step, []), seq][-MAX_SEEN:]

    def result(self, step: object, status: object) -> None:
        """What NOCA saved as the result of one step."""
        if step in self.steps and status in ("completed", "failed", "awaiting_input", "interrupted"):
            self.steps[step]["state"] = {"completed": "done", "awaiting_input": "asks"}.get(status, status)

    def view(self, status: str, asks: bool, pictures: frozenset[int] | set[int] = frozenset()) -> dict:
        """The nodes as the canvas draws them. `state` is one of: waiting, acting, asks, done, failed, stopped.

        `pictures` are the numbers under which a picture of the desktop is kept. Each step gets the newest one taken after one of its own actions as `shot`.
        """
        ended = status in ENDED
        steps = []
        for step in self.steps.values():
            state = step["state"] or "waiting"
            if state == "acting" and asks and step["id"] == self.acting:
                state = "asks"
            elif state == "asks" and not asks:
                state = "acting" if not ended else "stopped"
            if ended and state in ("acting", "waiting", "asks", "interrupted"):
                state = "stopped" if state != "waiting" or status != "succeeded" else "waiting"
            steps.append({**step, "state": state, "shot": next((n for n in reversed(self.seen.get(step["id"], [])) if n in pictures), None)})
        planning = status == "planning" or not self.planned and not ended
        planner = "acting" if planning and not asks else "done" if self.planned else "stopped" if ended else "waiting"
        if ended:
            assessor = "done" if self.assessed and status == "succeeded" else "failed" if self.assessed else "stopped" if self.assessing else "waiting"
        else:
            assessor = "acting" if self.assessing else "done" if self.assessed else "waiting"
        if asks and not any(s["state"] == "asks" for s in steps):
            # The question is not about a step: the planner asks, or NOCA wants the person to look after an interruption.
            planner = "asks" if not steps else planner
        return {"planner": planner, "plans": self.plans, "steps": steps, "assessor": assessor}
