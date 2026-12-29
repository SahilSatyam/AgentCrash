"""Convert a plain usage policy into an ODRL policy, and check its shape.

A stand-in for the model step of a real converter: deterministic, so the
example runs the same way every time. All of the policy vocabulary lives here,
in the example, not in AgentCrash.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

DOC_ID = "telemetry-dataset"
SOURCE = Path(__file__).with_name("policy_source.txt")
CONTEXT = "http://www.w3.org/ns/odrl.jsonld"
#: Line prefix in the document -> ODRL property.
RULES = {"permit": "permission", "prohibit": "prohibition", "duty": "obligation"}
ACTIONS = frozenset({"use", "reproduce", "distribute", "sell", "delete"})


def convert(doc_id: str, text: str) -> dict[str, Any]:
    """Turn every rule line of ``text`` into an ODRL rule."""
    policy: dict[str, Any] = {"@context": CONTEXT, "@type": "Set", "uid": f"urn:policy:{doc_id}"}
    for line in text.splitlines():
        prefix, colon, action = line.partition(":")
        if colon and prefix.strip() in RULES:
            rule = {"target": f"urn:asset:{doc_id}", "action": action.strip()}
            policy.setdefault(RULES[prefix.strip()], []).append(rule)
    return policy


def validate(policy: dict[str, Any]) -> list[str]:
    """Problems with the shape of an ODRL policy; empty when it is well formed."""
    problems = []
    if policy.get("@context") != CONTEXT or not policy.get("uid"):
        problems.append("missing the ODRL context or a uid")
    rules = [rule for name in RULES.values() for rule in policy.get(name, [])]
    if not rules:
        problems.append("no permission, prohibition or obligation")
    for rule in rules:
        if rule.get("action") not in ACTIONS or not rule.get("target"):
            problems.append(f"rule with an unknown action or no target: {rule.get('action')!r}")
    return problems
