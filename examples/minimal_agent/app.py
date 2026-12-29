"""Minimal counter agent: stdlib + agentcrash only, by construction."""

from __future__ import annotations

from typing import Any

from agentcrash import AgentCrash, WorkflowConfig

ac = AgentCrash(WorkflowConfig(project="counter-agent", environment="test", fault_injection=True))
# The first increment of each run commits, then the caller sees a timeout.
ac.configure_faults({"counter.increment": {"kind": "timeout_after_commit", "occurrence": 1}})


class _Counter:
    def __init__(self, state: dict[str, int]) -> None:
        self.state = state

    @ac.tool("counter.increment")
    def increment(self, op: int) -> int:
        self.state["n"] = self.state.get("n", 0) + 1
        return self.state["n"]


def count_twice(state: dict[str, int] | None = None) -> dict[str, Any]:
    """Host-owned toy workflow: add two to ``n``, surviving an ambiguous timeout."""
    state = dict(state or {})
    start = state.get("n", 0)
    counter = _Counter(state)
    with ac.run(name="count-twice") as run:
        for op in (1, 2):
            try:
                counter.increment(op)
            except TimeoutError:
                # Read before retrying: a blind retry would count this op twice.
                if state.get("n", 0) < start + op:
                    counter.increment(op)
    return {"state": state, "run_id": run.run_id}
