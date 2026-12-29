"""Domain-agnostic trace invariants for the AgentCrash core.

These checks reason only about the versioned SDK event schema
(``step`` / ``tool`` / ``kind`` / ``status``), plus ``TraceWriter``
envelopes for :class:`ToolSucceeded`; they never import domain
stacks. Host and plugin packages register
domain-specific invariants alongside these via
:mod:`agentcrash._registry`.
"""

from __future__ import annotations

import json
import re
from typing import Any

from agentcrash._registry import Verdict, VerifierError
from agentcrash.tracer import REDACTED, REDACTED_CARD, REDACTED_EMAIL
from agentcrash.verifiers import _events, _is_sdk_event, _step_label, with_unanswered

#: What the recorder writes for a value it removed, so different values look alike.
_MASKS = (REDACTED, REDACTED_EMAIL, REDACTED_CARD, "[UNRECORDABLE ")
_POINTER_RE = re.compile(r"(?:/(?:[^/~]|~[01])*)+")


def resolve_pointer(document: Any, pointer: str) -> Any:
    """RFC 6901 lookup; None when the pointer does not resolve."""
    for token in pointer.split("/")[1:]:
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(document, dict) and token in document:
            document = document[token]
        elif isinstance(document, list) and token.isascii() and token.isdigit():
            if int(token) >= len(document):
                return None
            document = document[int(token)]
        else:
            return None
    return document


def _whole_numbers_as_ints(value: Any) -> Any:
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {key: _whole_numbers_as_ints(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_whole_numbers_as_ints(item) for item in value]
    return value


def _same_call_key(value: Any) -> str:
    """Text that is equal for equal call values.

    A model may write one number as ``200`` and then ``200.0`` on a retry.
    """
    return json.dumps(_whole_numbers_as_ints(value), sort_keys=True, default=str)


class RequiredStep:
    """A named step must appear in the trace (missing tool call).

    Passes when at least one event carries ``step == <name>``;
    otherwise the workflow never executed the required step.
    """

    def __init__(self, step: str) -> None:
        self.step = step
        self.id = f"required_step:{step}"

    def check(self, trace: list[dict[str, Any]], state: dict[str, Any]) -> Verdict:
        del state
        if not isinstance(trace, list):
            raise VerifierError(f"trace must be a list of events, got {type(trace).__name__}")
        hits = [
            event
            for event in with_unanswered(trace)
            if isinstance(event, dict) and event.get("step") == self.step
        ]
        if hits:
            return Verdict(self.id, True, f"step {self.step!r} present ({len(hits)} event(s))")
        return Verdict(self.id, False, f"step {self.step!r} missing from trace")


class ToolSucceeded:
    """At least one call of a tool succeeded (``tool_succeeded:<tool>``).

    Success is ``status: ok`` on an SDK tool event, or ``outcome: success`` on a
    ``TraceWriter`` envelope (``detail.phase`` absent or ``tool_result``).
    ``error``, ``unknown`` and ``timeout`` do not count.
    """

    def __init__(self, tool: str, *, id: str | None = None) -> None:
        self.tool = tool
        self.id = id or f"tool_succeeded:{tool}"

    def check(self, trace: list[dict[str, Any]], state: dict[str, Any]) -> Verdict:
        del state
        attempts: list[str] = []
        succeeded = 0
        for event in _events(trace):
            if event.get("tool") != self.tool:
                continue
            if _is_sdk_event(event):
                if event.get("kind") != "tool":
                    continue
                label, result, success = _step_label(event), event.get("status"), "ok"
            else:
                detail = event.get("detail")
                if isinstance(detail, dict) and detail.get("phase", "tool_result") != "tool_result":
                    continue
                label, result, success = (
                    f"step {event.get('step')}",
                    event.get("outcome"),
                    "success",
                )
            attempts.append(f"{label} {result}")
            succeeded += result == success
        if not attempts:
            return Verdict(self.id, False, f"no call of {self.tool!r} recorded")
        seen = f"{len(attempts)} attempt(s): " + ", ".join(attempts)
        if succeeded:
            return Verdict(self.id, True, f"{self.tool!r} succeeded {succeeded} time(s); {seen}")
        return Verdict(self.id, False, f"no successful call of {self.tool!r}; {seen}")


class ExactlyOnce:
    """Each operation on a tool committed exactly once (``exactly_once:<tool>``).

    Judges the SDK tool events of ``tool`` not marked ``mutating: false``, grouped
    by the value at the JSON pointer ``key``. A call on which it does not resolve
    (missing or null) is grouped by its inputs. Every status but ``error`` may have
    committed. A group fails with more than one such call, or with no ``ok`` call.

    A group of several calls whose key or inputs hold a redaction placeholder
    raises :exc:`VerifierError`, unless another group already fails: they may be
    different operations. So does a trace without SDK events.
    """

    DEFAULT_KEY = "/inputs/idempotency_key"

    def __init__(self, tool: str, key: str = DEFAULT_KEY, *, id: str | None = None) -> None:
        if not _POINTER_RE.fullmatch(key):
            raise ValueError(f"malformed JSON pointer {key!r}")
        self.tool = tool
        self.key = key
        suffix = "" if key == self.DEFAULT_KEY else f",key={key}"
        self.id = id or f"exactly_once:{tool}{suffix}"

    def check(self, trace: list[dict[str, Any]], state: dict[str, Any]) -> Verdict:
        del state
        events = [event for event in _events(trace) if _is_sdk_event(event)]
        if not events:
            raise VerifierError(f"{self.id} needs SDK events; the trace has none")
        groups: dict[str, list[dict[str, Any]]] = {}
        by_inputs = 0
        for event in events:
            if event.get("kind") != "tool" or event.get("tool") != self.tool:
                continue
            if event.get("mutating") is False:
                continue
            value, source = resolve_pointer(event, self.key), "key"
            if value is None:
                value, source = event.get("inputs"), "inputs"
                by_inputs += 1
            group = f"{source} {_same_call_key(value)}"
            groups.setdefault(group, []).append(event)
        if not groups:
            return Verdict(
                self.id,
                True,
                f"no mutating call of {self.tool!r} in trace; nothing to judge (vacuous)",
            )
        note = ""
        if by_inputs:
            note = f"; {by_inputs} call(s) grouped by inputs because {self.key} did not resolve"
        failures: list[str] = []
        unclear: list[str] = []
        for group, calls in sorted(groups.items()):
            shown = ", ".join(f"{_step_label(call)} {call.get('status')}" for call in calls)
            name = group if len(group) <= 120 else group[:117] + "..."
            committed = sum(call.get("status") != "error" for call in calls)
            if len(calls) > 1 and any(mask in group for mask in _MASKS):
                unclear.append(shown)
            elif committed > 1:
                failures.append(f"{committed} calls may have committed for {name} ({shown})")
            elif not any(call.get("status") == "ok" for call in calls):
                failures.append(f"no successful call for {name} ({shown})")
        if failures:
            return Verdict(self.id, False, "; ".join(failures) + note)
        if unclear:
            raise VerifierError(
                f"{self.id} cannot judge the calls at {unclear}: redacted values may hide "
                "different operations; group them by a readable value with key=<json-pointer>"
            )
        return Verdict(
            self.id, True, f"{len(groups)} operation(s) each committed exactly once{note}"
        )


class DuplicateMutatingEffect:
    """No mutating tool effect may commit twice.

    Two ``tool`` executions of the same tool with identical inputs that
    committed (``status: ok``) or may have (``status: unknown``) count as a
    duplicate effect, regardless of domain. Events marked ``mutating: false``
    are read-only and skipped; an unmarked event counts as mutating. Traces
    without such repeated calls pass vacuously.

    Repeated calls whose inputs hold a redaction placeholder raise
    :exc:`VerifierError`, unless another pair is already a duplicate: the
    removed values may have differed.
    """

    id = "duplicate_mutating_effect"

    @staticmethod
    def _where(event: dict[str, Any]) -> str:
        mark = " (outcome unknown)" if event.get("status") == "unknown" else ""
        return f"{event.get('step')}{mark}"

    def check(self, trace: list[dict[str, Any]], state: dict[str, Any]) -> Verdict:
        del state
        seen: dict[str, dict[str, Any]] = {}
        dupes: list[str] = []
        unclear: list[str] = []
        for event in _events(trace):
            if event.get("kind") != "tool" or event.get("status") not in ("ok", "unknown"):
                continue
            if event.get("mutating") is False:
                continue
            tool = event.get("tool")
            if not tool:
                continue
            key = _same_call_key({"tool": tool, "inputs": event.get("inputs")})
            first = seen.setdefault(key, event)
            if first is not event:
                pair = f"{tool} at steps {self._where(first)} and {self._where(event)}"
                (unclear if any(mask in key for mask in _MASKS) else dupes).append(pair)
        if dupes:
            return Verdict(self.id, False, "duplicate effect(s): " + "; ".join(sorted(set(dupes))))
        if unclear:
            raise VerifierError(
                f"{self.id} cannot judge {'; '.join(sorted(set(unclear)))}: redacted values may "
                "hide different operations; use exactly_once:<tool>,key=<json-pointer> with a "
                "readable argument instead"
            )
        return Verdict(self.id, True, "no duplicate mutating tool effects")
