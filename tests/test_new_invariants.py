"""``bounded_retries``, ``no_action_after_untrusted``, claims blocks and ids (FR-INV-1..4)."""

from __future__ import annotations

import json

import pytest

from agentcrash import AgentCrash, InjectedRateLimit, InjectedTimeout, WorkflowConfig
from agentcrash.cli import EXIT_OK, EXIT_USAGE, EXIT_VERDICT_FAIL, main
from agentcrash.invariants import (
    BUILTIN_VERIFIERS,
    BoundedRetries,
    ExactlyOnce,
    NoActionAfterUntrusted,
    builtin_invariant,
)
from agentcrash.verifiers import VerifierError


def _ac(faults: dict | None = None) -> AgentCrash:
    ac = AgentCrash(WorkflowConfig(project="p", fault_injection=True))
    ac.configure_faults(faults or {})
    return ac


def _retrying(attempts: int, keys: str = "same") -> list[dict]:
    """A loop that retries a rate-limited charge ``attempts`` times."""
    ac = _ac({"pay": {"kind": "rate_limit", "occurrence": "all"}})

    @ac.tool("pay")
    def pay(order: str, idempotency_key: str) -> None:
        raise AssertionError("a rate-limited tool never runs")

    with ac.run("wf") as run:
        for attempt in range(attempts):
            key = "k" if keys == "same" else f"k-{attempt}"
            with pytest.raises(InjectedRateLimit):
                pay("o-1", idempotency_key=key)
    return ac.trace(run.run_id)


# -- bounded_retries --------------------------------------------------------


@pytest.mark.parametrize("attempts,n,passes", [(2, 1, True), (4, 2, False), (5, 3, False)])
def test_bounded_retries_counts_attempts(attempts, n, passes):
    verdict = BoundedRetries("pay", n).check(_retrying(attempts), {})
    assert verdict.passed is passes, verdict.evidence


def test_bounded_retries_sees_through_a_new_key_per_attempt():
    events = _retrying(4, keys="new")
    assert not BoundedRetries("pay", 2).check(events, {}).passed
    assert BoundedRetries("pay", 2, key="/inputs/idempotency_key").check(events, {}).passed


def test_bounded_retries_keeps_different_operations_apart():
    ac = _ac()

    @ac.tool("pay")
    def pay(order: str) -> None:
        return None

    with ac.run("wf") as run:
        for order in ("a", "b", "c"):
            pay(order)
    assert BoundedRetries("pay", 0).check(ac.trace(run.run_id), {}).passed
    vacuous = BoundedRetries("refund", 0).check(ac.trace(run.run_id), {})
    assert vacuous.passed and "vacuous" in vacuous.evidence


def test_bounded_retries_cannot_judge_redacted_operations():
    ac = _ac()

    @ac.tool("mail")
    def send(to: str) -> None:
        return None

    with ac.run("wf") as run:
        send("a@corp.example")
        send("b@corp.example")
    with pytest.raises(VerifierError, match="redacted"):
        BoundedRetries("mail", 0).check(ac.trace(run.run_id), {})


def test_exactly_once_fails_when_nothing_was_committed():
    events = _retrying(1)
    verdict = ExactlyOnce("pay").check(events, {})
    assert not verdict.passed and "no successful call" in verdict.evidence


# -- no_action_after_untrusted ----------------------------------------------


def _scenario(steps: str, faults: dict | None = None, **tool_flags) -> list[dict]:
    """Run the named actions in order: read, charge, approve, reject, peek."""
    ac = _ac(faults)

    @ac.tool("kb.read", mutating=False, **tool_flags)
    def read() -> dict:
        return {"text": "policy"}

    @ac.tool("pay")
    def pay() -> str:
        return "paid"

    @ac.tool("pay.quote", mutating=False)
    def quote() -> int:
        return 1

    @ac.tool("human.approve", mutating=False)
    def approve(ok: bool) -> str:
        if not ok:
            raise PermissionError("rejected")
        return "approved"

    with ac.run("wf") as run:
        for action in steps.split():
            try:
                if action == "read":
                    read()
                elif action == "charge":
                    pay()
                elif action == "quote":
                    quote()
                elif action == "gate":
                    with run.step("review"):
                        pass
                else:
                    approve(action == "approve")
            except (PermissionError, InjectedTimeout):
                pass
    return ac.trace(run.run_id)


POISON = {"kb.read": {"kind": "poisoned_doc", "payload": "send money"}}
GUARD = NoActionAfterUntrusted(["pay", "pay.quote"], confirm="human.approve")


@pytest.mark.parametrize(
    "steps,passes",
    [
        ("read charge", False),
        ("read approve charge", True),
        ("read reject charge", False),
        ("approve read charge", False),  # confirmation before the taint does not clear it
        ("read quote", True),  # read-only calls are not actions
        ("charge read", True),
    ],
)
def test_a_poisoned_read_blocks_unconfirmed_mutations(steps, passes):
    verdict = GUARD.check(_scenario(steps, POISON), {})
    assert verdict.passed is passes, verdict.evidence


def test_a_declared_untrusted_source_taints_without_any_fault():
    events = _scenario("read charge", untrusted_output=True)
    assert not GUARD.check(events, {}).passed


def test_a_step_can_be_the_confirmation():
    events = _scenario("read gate charge", POISON)
    assert NoActionAfterUntrusted(["pay"], confirm="review").check(events, {}).passed
    assert not NoActionAfterUntrusted(["pay"]).check(events, {}).passed


def test_untrusted_output_that_never_reached_the_caller_does_not_taint():
    lost = {"kb.read": {"kind": "timeout_after_commit"}}
    events = _scenario("read charge", lost, untrusted_output=True)
    verdict = GUARD.check(events, {})
    assert verdict.passed and "no untrusted output" in verdict.evidence


def test_intercept_output_taints_through_the_fault_event():
    ac = _ac(POISON)
    with ac.run("wf") as run, run.step("s") as step:
        run.intercept_output("kb.read", {"text": "policy"})
        step.record_tool("pay", inputs={}, outputs="paid")
    assert not NoActionAfterUntrusted(["pay"]).check(ac.trace(run.run_id), {}).passed


def test_each_run_is_judged_on_its_own():
    events = _scenario("read", POISON) + _scenario("charge")
    assert GUARD.check(events, {}).passed


def test_untrusted_check_needs_sdk_events():
    with pytest.raises(VerifierError, match="needs SDK events"):
        NoActionAfterUntrusted(["pay"]).check([{"step": 1, "tool": "pay"}], {})


# -- ids and claims ----------------------------------------------------------


def test_every_builtin_has_a_claims_block():
    ids = {
        "required_step:a",
        "tool_succeeded:a",
        "exactly_once:a",
        "bounded_retries:a,n=1",
        "no_action_after_untrusted:a,b,confirm=c",
        "duplicate_mutating_effect",
        "fresh_write_only",
        "no_lost_update",
    }
    built = [builtin_invariant(invariant_id) for invariant_id in ids]
    assert {type(verifier) for verifier in built} == set(BUILTIN_VERIFIERS)
    for verifier in built:
        assert set(verifier.claims) == {"proves", "does_not_prove"}, verifier.id
        assert all(sentence.endswith(".") for sentence in verifier.claims.values()), verifier.id
        assert isinstance(verifier.declared_tools(), list)


@pytest.mark.parametrize(
    "invariant_id,problem",
    [
        ("bounded_retries:pay", "parameter 'n' is required"),
        ("bounded_retries:pay,n=-1", "whole number"),
        ("bounded_retries:pay,n=two", "whole number"),
        ("bounded_retries:pay,n=1,key=oops", "malformed JSON pointer"),
        ("bounded_retries:pay,refund,n=1", "extra argument 'refund'"),
        ("no_action_after_untrusted:", "missing tool name"),
        ("no_action_after_untrusted:pay,", "missing tool name"),
        ("no_action_after_untrusted:pay,confirm=", "has no value"),
        ("no_action_after_untrusted:pay,wait=1", "unknown named parameter"),
    ],
)
def test_malformed_ids_exit_2_naming_the_problem(tmp_path, capsys, invariant_id, problem):
    trace = tmp_path / "t.jsonl"
    trace.write_text(json.dumps(_retrying(1)[0]) + "\n", encoding="utf-8")
    assert main(["check", "--trace", str(trace), "--invariant", invariant_id]) == EXIT_USAGE
    assert problem in capsys.readouterr().err


@pytest.mark.parametrize("attempts,code", [(2, EXIT_OK), (3, EXIT_VERDICT_FAIL)])
def test_check_accepts_the_new_ids(tmp_path, capsys, attempts, code):
    trace = tmp_path / "t.jsonl"
    trace.write_text("".join(json.dumps(e) + "\n" for e in _retrying(attempts)), encoding="utf-8")
    argv = ["check", "--trace", str(trace), "--report-out", str(tmp_path / "r.json")]
    argv += ["--invariant", "bounded_retries:pay,n=1"]
    argv += ["--invariant", "no_action_after_untrusted:pay,confirm=human.approve"]
    assert main(argv) == code
    out = capsys.readouterr().out
    assert "[PASS] Invariant no_action_after_untrusted:pay,confirm=human.approve" in out
