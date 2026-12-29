"""Host invariants for the ODRL conversion workflow, loaded with ``--plugin``."""

from __future__ import annotations

from typing import Any, ClassVar

from odrl_rules import DOC_ID, SOURCE, convert

from agentcrash.verifiers import Verdict, register_verifier

PUBLISH = "policy.publish"


def _published(trace: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Publish calls that committed, or may have."""
    return [
        event
        for event in trace
        if event.get("kind") == "tool"
        and event.get("tool") == PUBLISH
        and event.get("status") != "error"
    ]


class PolicyFaithful:
    """Every published policy says exactly what the source document says."""

    id = "odrl_policy_faithful"
    claims: ClassVar[dict[str, str]] = {
        "proves": "Every published policy holds exactly the rules of the source document on disk.",
        "does_not_prove": "That the source document states what its owner intended.",
    }

    def declared_tools(self) -> list[str]:
        return [PUBLISH]

    def check(self, trace: list[dict[str, Any]], state: dict[str, Any]) -> Verdict:
        expected = convert(DOC_ID, SOURCE.read_text(encoding="utf-8"))
        published = _published(trace)
        wrong = [e["seq"] for e in published if e["inputs"].get("policy") != expected]
        if wrong:
            return Verdict(self.id, False, f"published rules differ from the source at seq {wrong}")
        return Verdict(self.id, True, f"{len(published)} publication(s) match the source")


class ValidatedBeforePublish:
    """A policy is published only after the validator accepted that same policy."""

    id = "odrl_validated_before_publish"
    claims: ClassVar[dict[str, str]] = {
        "proves": "Each published policy was accepted by policy.validate earlier in the run.",
        "does_not_prove": "That the validator covers the whole ODRL information model.",
    }

    def declared_tools(self) -> list[str]:
        return [PUBLISH, "policy.validate"]

    def check(self, trace: list[dict[str, Any]], state: dict[str, Any]) -> Verdict:
        accepted: list[Any] = []
        unchecked = []
        for event in trace:
            if event.get("kind") != "tool":
                continue
            if event.get("tool") == "policy.validate" and event["outputs"].get("valid") is True:
                accepted.append(event["inputs"].get("policy"))
            elif event in _published([event]) and event["inputs"].get("policy") not in accepted:
                unchecked.append(event["seq"])
        if unchecked:
            return Verdict(self.id, False, f"published without validation at seq {unchecked}")
        return Verdict(self.id, True, f"{len(accepted)} policy(ies) validated before publishing")


register_verifier(PolicyFaithful())
register_verifier(ValidatedBeforePublish())
