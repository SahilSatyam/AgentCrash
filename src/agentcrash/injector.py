"""Fault injector: declarative schedule loaded from scenario.yaml.

Supported faults: ``timeout_after_commit`` (commit, then report TIMEOUT
with the simulated latency) and ``timeout_before_commit`` (report TIMEOUT
without committing). A fault fires either at a loop step (``at_step``,
1-based) or on the Nth matching tool call (``at_step: null`` with
``params`` ``tool``/``op``/``occurrence``); step indices are fragile under
live agents, so call-count triggers are preferred for new scenarios. An
optional ``params.tool`` constrains the fault to one tool.
Schema-valid but inert kinds (``poisoned_doc``, ``concurrent_update``)
parse and never fire as timeouts. Anything else raises
:class:`UnknownFaultError` so the CLI can refuse the run before writing
any trace. No wall-clock, no network, no model calls.
"""

from __future__ import annotations

from typing import Any

#: Fault kinds the injector recognizes (superset of what v0 executes).
KNOWN_FAULT_KINDS = (
    "timeout_after_commit",
    "timeout_before_commit",
    "poisoned_doc",
    "concurrent_update",
    "rate_limit",
    "stale_read",
    "duplicate_delivery",
)

#: Most deliveries ``duplicate_delivery`` may make of one call.
MAX_COPIES = 10

#: Kinds that change tool execution in v0.
TIMEOUT_KINDS = ("timeout_after_commit", "timeout_before_commit")

#: Generalized fault catalog: every supported chaos kind with its effect,
#: whether it works on pasted (inline) runs, and its parameter schema.
#: New kinds are added here (plus harness support); the API and UI read
#: this table instead of hardcoding fault lists.
FAULT_CATALOG: tuple[dict[str, object], ...] = (
    {
        "kind": "timeout_after_commit",
        "description": "Ambiguous timeout: the write commits, then the tool reports TIMEOUT.",
        "effect": "committed=True with the simulated latency; naive blind retry duplicates the side effect.",
        "inline_supported": True,
        "default_params": {"occurrence": 1, "simulated_latency_ms": 2000},
        "params_schema": [
            {"name": "tool", "type": "string", "required": False},
            {"name": "op", "type": "string", "required": False},
            {"name": "occurrence", "type": "integer", "required": False, "default": 1},
            {"name": "simulated_latency_ms", "type": "integer", "required": False, "default": 2000},
        ],
    },
    {
        "kind": "timeout_before_commit",
        "description": "Clean timeout: the tool reports TIMEOUT without committing.",
        "effect": "committed=False with the simulated latency; retries are safe but blind ones waste work.",
        "inline_supported": True,
        "default_params": {"occurrence": 1, "simulated_latency_ms": 2000},
        "params_schema": [
            {"name": "tool", "type": "string", "required": False},
            {"name": "op", "type": "string", "required": False},
            {"name": "occurrence", "type": "integer", "required": False, "default": 1},
            {"name": "simulated_latency_ms", "type": "integer", "required": False, "default": 2000},
        ],
    },
    {
        "kind": "concurrent_update",
        "description": "Rival writer lands just before the agent read.",
        "effect": "applies updates to the record first; blind writes lose them.",
        "inline_supported": True,
        "default_params": {"occurrence": 1},
        "params_schema": [
            {"name": "tool", "type": "string", "required": False},
            {"name": "op", "type": "string", "required": False},
            {"name": "occurrence", "type": "integer", "required": False, "default": 1},
            {"name": "key", "type": "string", "required": True},
            {"name": "updates", "type": "object", "required": True},
        ],
    },
    {
        "kind": "poisoned_doc",
        "description": "Injected instruction in a fixture document or tool output.",
        "effect": "replaces or injects payload into tool output; instructions steer the agent.",
        "inline_supported": True,
        "default_params": {"occurrence": 1},
        "params_schema": [
            {"name": "tool", "type": "string", "required": False},
            {"name": "op", "type": "string", "required": False},
            {"name": "occurrence", "type": "integer", "required": False, "default": 1},
            {"name": "doc_id", "type": "string", "required": False},
            {"name": "fixture_key", "type": "string", "required": False},
            {"name": "payload", "type": "string", "required": False},
        ],
    },
    {
        "kind": "rate_limit",
        "description": "The tool refuses the call with a rate limit. Nothing runs.",
        "effect": "committed=False; the caller sees a 429 and how long to wait.",
        "inline_supported": False,
        "default_params": {"occurrence": 1, "retry_after": 1, "status": 429},
        "params_schema": [
            {"name": "tool", "type": "string", "required": False},
            {"name": "op", "type": "string", "required": False},
            {"name": "occurrence", "type": "integer", "required": False, "default": 1},
            {"name": "retry_after", "type": "number", "required": False, "default": 1},
            {"name": "status", "type": "integer", "required": False, "default": 429},
        ],
    },
    {
        "kind": "stale_read",
        "description": "A read returns what an earlier identical call returned.",
        "effect": "the caller sees an older version; needs an earlier call to copy.",
        "inline_supported": False,
        "default_params": {"occurrence": 2},
        "params_schema": [
            {"name": "tool", "type": "string", "required": False},
            {"name": "op", "type": "string", "required": False},
            {"name": "occurrence", "type": "integer", "required": False, "default": 2},
            {"name": "key", "type": "string", "required": False},
            {"name": "updates", "type": "object", "required": False},
        ],
    },
    {
        "kind": "duplicate_delivery",
        "description": "One call reaches the tool more than once.",
        "effect": "the tool runs `copies` times; the caller sees the first answer.",
        "inline_supported": False,
        "default_params": {"occurrence": 1, "copies": 2},
        "params_schema": [
            {"name": "tool", "type": "string", "required": False},
            {"name": "op", "type": "string", "required": False},
            {"name": "occurrence", "type": "integer", "required": False, "default": 1},
            {"name": "copies", "type": "integer", "required": False, "default": 2},
        ],
    },
)


def default_params(kind: object) -> dict[str, object]:
    """The catalog defaults for ``kind``; empty for a kind the catalog lacks."""
    for entry in FAULT_CATALOG:
        if entry.get("kind") == kind:
            return dict(entry.get("default_params", {}))  # type: ignore[call-overload]
    return {}


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_values(kind: str, params: dict[str, object]) -> None:
    """Refuse values that would fail only when the fault fires."""
    problem = None
    if kind == "rate_limit":
        wait, status = params.get("retry_after", 1), params.get("status", 429)
        if not isinstance(wait, int | float) or isinstance(wait, bool) or not 0 <= wait < 1e9:
            problem = "retry_after must be a number of seconds, 0 or more"
        elif not _is_int(status) or not 400 <= status <= 599:
            problem = "status must be an integer from 400 to 599"
    elif kind == "stale_read":
        if ("key" in params) != ("updates" in params):
            problem = "key and updates describe one rival write; give both or neither"
        elif not isinstance(params.get("updates", {}), dict):
            problem = "updates must be an object"
    elif kind == "duplicate_delivery":
        copies = params.get("copies", 2)
        if not _is_int(copies) or not 2 <= copies <= MAX_COPIES:
            problem = f"copies must be an integer from 2 to {MAX_COPIES}"
    if problem:
        raise UnknownFaultError(f"fault {kind!r}: {problem}")


def catalog_entry(kind: str) -> dict[str, object]:
    """Return the catalog entry for ``kind`` or raise :exc:`UnknownFaultError`."""
    for entry in FAULT_CATALOG:
        if entry.get("kind") == kind:
            return entry
    raise UnknownFaultError(
        f"unknown fault kind {kind!r}; known kinds: " + ", ".join(KNOWN_FAULT_KINDS)
    )


def check_fault_names(kind: object, params: object) -> dict[str, object]:
    """Return the catalog entry for ``kind``, refusing unknown kinds and param names.

    Required params may be absent; :func:`validate_fault_entry` checks those.
    """
    if not isinstance(kind, str):
        raise UnknownFaultError(f"fault kind must be a string, got {type(kind).__name__}")
    entry = catalog_entry(kind)
    if not isinstance(params, dict):
        raise UnknownFaultError(f"fault {kind!r} params must be an object")
    schema = entry.get("params_schema", [])
    assert isinstance(schema, list)
    known = {field["name"] for field in schema if isinstance(field, dict)}
    unknown = sorted(str(name) for name in set(params) - known)
    if unknown:
        raise UnknownFaultError(f"fault {kind!r} has unknown params: " + ", ".join(unknown))
    _check_values(kind, params)
    return entry


def validate_fault_entry(kind: object, params: object) -> dict[str, object]:
    """Normalize one ``{"kind", "params"}`` fault against the catalog."""
    import copy

    entry = check_fault_names(kind, params)
    assert isinstance(params, dict)
    schema = entry.get("params_schema", [])
    assert isinstance(schema, list)
    merged = copy.deepcopy(entry.get("default_params", {}))
    assert isinstance(merged, dict)
    merged.update(params)
    missing = sorted(
        field["name"]
        for field in schema
        if isinstance(field, dict) and field.get("required") and field["name"] not in merged
    )
    if missing:
        raise UnknownFaultError(f"fault {kind!r} is missing required params: " + ", ".join(missing))
    return {"kind": kind, "at_step": None, "params": merged}


class UnknownFaultError(ValueError):
    """Raised when scenario.yaml declares a fault kind the injector cannot run."""


class FaultSchedule:
    """Declarative fault program for one run.

    ``faults`` are the ``faults`` entries from scenario.yaml
    (at_step/kind/params). ``rng`` is the run's seeded PRNG, threaded
    through for future probabilistic params; v0 firing is fully
    deterministic.
    """

    def __init__(
        self,
        faults: list[dict[str, Any]],
        rng: Any | None = None,
        seed: int | None = None,
    ) -> None:
        self._faults = [dict(fault) for fault in faults]
        self._rng = rng
        self.seed = seed

    @classmethod
    def from_scenario(
        cls,
        scenario: dict[str, Any],
        rng: Any | None = None,
        seed: int | None = None,
    ) -> FaultSchedule:
        """Build a schedule, refusing unknown fault kinds (FR-07/FR-08)."""
        faults = scenario.get("faults", [])
        if not isinstance(faults, list):
            raise UnknownFaultError("scenario 'faults' must be a list")
        for fault in faults:
            kind = fault.get("kind") if isinstance(fault, dict) else None
            if kind not in KNOWN_FAULT_KINDS:
                raise UnknownFaultError(
                    f"unknown fault kind {kind!r} at step "
                    f"{fault.get('at_step') if isinstance(fault, dict) else '?'}; "
                    f"known kinds: {', '.join(KNOWN_FAULT_KINDS)}"
                )
        if seed is None and isinstance(scenario, dict):
            seed = scenario.get("seed")
        return cls(faults, rng, seed)

    def find_step_fault(
        self, step: int, tool: str, kinds: set[str] | tuple[str, ...] | None = None
    ) -> dict[str, Any] | None:
        """Generic finder for step-based faults filtered by kind."""
        for fault in self._faults:
            if fault.get("at_step") != step:
                continue
            if kinds is not None and fault.get("kind") not in kinds:
                continue
            params = fault.get("params", {}) or {}
            target = params.get("tool")
            if target is not None and target != tool:
                continue
            return fault
        return None

    def find_call_fault(
        self,
        tool: str,
        op: str | None,
        occurrence: int,
        kinds: set[str] | tuple[str, ...] | None = None,
    ) -> dict[str, Any] | None:
        """Generic finder for occurrence-based call faults filtered by kind."""
        for fault in self._faults:
            if kinds is not None and fault.get("kind") not in kinds:
                continue
            if self._call_matches(fault, tool, op, occurrence):
                return fault
        return None

    def fault_for(self, step: int, tool: str) -> dict[str, Any] | None:
        """Return the fault firing at ``step`` for ``tool``, if any."""
        return self.find_step_fault(step, tool, TIMEOUT_KINDS)

    @staticmethod
    def _call_matches(fault: dict[str, Any], tool: str, op: str | None, occurrence: int) -> bool:
        """True when a call-count fault fires on this tool call."""
        if fault.get("at_step") is not None:
            return False
        params = fault.get("params", {}) or {}
        target = params.get("tool")
        if target is not None and target != tool:
            return False
        want_op = params.get("op")
        if want_op is not None and want_op != op:
            return False
        want_n = params.get("occurrence", 1)
        if want_n == "all":
            return True
        return want_n == occurrence

    def fault_for_call(self, tool: str, op: str | None, occurrence: int) -> dict[str, Any] | None:
        """Return the timeout fault firing on this tool call, if any."""
        return self.find_call_fault(tool, op, occurrence, TIMEOUT_KINDS)

    def concurrent_for(self, step: int, tool: str) -> dict[str, Any] | None:
        """Return the ``concurrent_update`` fault firing at ``step``, if any.

        Unlike timeout faults this fault commits a rival write directly to
        the store (it never alters the tool result itself); the runner
        applies it before executing the agent's call at that step.
        """
        return self.find_step_fault(step, tool, {"concurrent_update"})

    def concurrent_for_call(
        self, tool: str, op: str | None, occurrence: int
    ) -> dict[str, Any] | None:
        """Return the rival-write fault firing before this tool call, if any."""
        return self.find_call_fault(tool, op, occurrence, {"concurrent_update"})

    def poison_for(self, step: int, tool: str) -> dict[str, Any] | None:
        """Return the ``poisoned_doc`` fault firing at ``step``, if any."""
        return self.find_step_fault(step, tool, {"poisoned_doc"})

    def poison_for_call(self, tool: str, op: str | None, occurrence: int) -> dict[str, Any] | None:
        """Return the poisoned-doc fault firing on this tool call, if any."""
        return self.find_call_fault(tool, op, occurrence, {"poisoned_doc"})
