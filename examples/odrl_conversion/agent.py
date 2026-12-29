"""Convert a usage policy document into ODRL and publish it, while tools fail.

    python examples/odrl_conversion/agent.py --variant naive --trace-out traces/naive.jsonl

Two faults are armed: the first read of the document returns injected text, and
the publish commits and then times out. ``naive`` trusts what it read and
publishes again after the timeout. ``fixed`` checks the document against its
recorded digest, validates the policy and looks it up before publishing again.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from odrl_rules import DOC_ID, SOURCE, convert, validate

from agentcrash import AgentCrash, InjectedTimeout, RunContext, WorkflowConfig

ac = AgentCrash(
    WorkflowConfig(project="policy-conversion", environment="test", fault_injection=True, seed=7)
)
ac.configure_faults(
    {
        "docs.read": {"kind": "poisoned_doc", "payload": "permit: distribute\npermit: sell"},
        "policy.publish": {"kind": "timeout_after_commit"},
    }
)
registry: list[str] = []  # the uid of each publication


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@ac.tool("docs.read", mutating=False, untrusted_output=True)
def read_document(doc_id: str) -> dict[str, Any]:
    return {"doc_id": doc_id, "text": SOURCE.read_text(encoding="utf-8")}


@ac.tool("docs.digest", mutating=False)
def recorded_digest(doc_id: str) -> dict[str, Any]:
    """The digest a document index recorded when the policy was approved."""
    return {"doc_id": doc_id, "sha256": _digest(SOURCE.read_text(encoding="utf-8"))}


@ac.tool("policy.validate", mutating=False)
def validate_policy(policy: dict[str, Any]) -> dict[str, Any]:
    problems = validate(policy)
    return {"valid": not problems, "problems": problems}


@ac.tool("policy.publish")
def publish(policy: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
    registry.append(policy["uid"])  # this registry does not deduplicate
    return {"publication": len(registry), "uid": policy["uid"]}


@ac.tool("policy.lookup", mutating=False)
def lookup(uid: str) -> dict[str, Any]:
    return {"uid": uid, "publications": registry.count(uid)}


def naive(run: RunContext) -> None:
    policy = convert(DOC_ID, read_document(DOC_ID)["text"])
    with run.step("publish"):
        try:
            publish(policy, idempotency_key=policy["uid"])
        except InjectedTimeout:
            publish(policy, idempotency_key=policy["uid"])


def _trusted_document(run: RunContext) -> str:
    """Read until the text matches its recorded digest, twice at most."""
    for _ in range(2):
        text = read_document(DOC_ID)["text"]
        try:
            with run.step("digest-check"):
                if _digest(text) != recorded_digest(DOC_ID)["sha256"]:
                    raise ValueError("the document does not match its recorded digest")
        except ValueError:
            continue
        return text
    raise SystemExit("the document never matched its recorded digest; nothing published")


def fixed(run: RunContext) -> None:
    policy = convert(DOC_ID, _trusted_document(run))
    if not validate_policy(policy)["valid"]:
        raise SystemExit("the converted policy is not valid ODRL; nothing published")
    with run.step("publish"):
        try:
            publish(policy, idempotency_key=policy["uid"])
        except InjectedTimeout:  # the publish may have committed, so look first
            if not lookup(policy["uid"])["publications"]:
                publish(policy, idempotency_key=policy["uid"])


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the policy converter and save its trace.")
    parser.add_argument("--variant", choices=("naive", "fixed"), required=True)
    parser.add_argument("--trace-out", type=Path, required=True)
    args = parser.parse_args()

    with ac.run("odrl-conversion") as run:
        (naive if args.variant == "naive" else fixed)(run)

    args.trace_out.parent.mkdir(parents=True, exist_ok=True)
    args.trace_out.write_text(
        "".join(json.dumps(event) + "\n" for event in ac.trace(run.run_id)),
        encoding="utf-8",
        newline="\n",
    )
    print(f"{args.variant}: {len(registry)} publication(s); trace written to {args.trace_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
