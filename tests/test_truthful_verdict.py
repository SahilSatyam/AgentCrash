"""Regressions from the adversarial review: a trace must never support a false PASS."""

import asyncio
import dataclasses
import functools
import re
import time
from typing import NamedTuple

import pytest

from agentcrash import (
    AgentCrash,
    DuplicateMutatingEffect,
    InjectedTimeout,
    WorkflowConfig,
    evaluate_trace,
    scan_pii,
    tracer,
    verify_sdk_chain,
)
from agentcrash._faultsim import apply_output_fault
from agentcrash.tracer import REDACTED, redact
from agentcrash.verifiers import FreshWriteOnly, VerifierError, tool_results


def _sdk(faults=None, **config):
    ac = AgentCrash(WorkflowConfig(project="p", fault_injection=True, **config))
    if faults:
        ac.configure_faults(faults)
    return ac


def _tools(ac, run):
    return [e for e in ac.trace(run.run_id) if e["kind"] == "tool"]


def _events(ac, run, kind):
    return [e for e in ac.trace(run.run_id) if e["kind"] == kind]


def _duplicates(ac, run):
    return evaluate_trace(ac.trace(run.run_id), [DuplicateMutatingEffect()])


def _named(name, base=Exception):
    return type(name, (base,), {})


# -- 1. unknown outcomes ---------------------------------------------------


@pytest.mark.parametrize(
    "error,status",
    [
        (asyncio.CancelledError, "unknown"),
        (KeyboardInterrupt, "unknown"),
        (TimeoutError, "unknown"),
        (ConnectionError, "unknown"),
        (ConnectionAbortedError, "unknown"),
        (BrokenPipeError, "unknown"),
        (InjectedTimeout, "unknown"),  # raised by the host's own code, not injected here
        (_named("WriteTimeout"), "unknown"),
        (_named("Slow", _named("TimeoutException")), "unknown"),
        (ConnectionRefusedError, "error"),
        (_named("ConnectTimeout"), "error"),
        (_named("ConnectionTimeout"), "error"),
        (_named("PoolTimeout", _named("TimeoutException")), "error"),
        (_named("Late", _named("ConnectTimeout", TimeoutError)), "error"),
        (ValueError, "error"),
        (OSError, "error"),
        (SystemExit, "error"),
    ],
)
def test_status_of_a_raising_tool(error, status):
    ac, raised = _sdk(), error("boom")

    @ac.tool("pay")
    def pay():
        raise raised

    with ac.run("wf") as run, pytest.raises(error) as excinfo:
        pay()
    assert excinfo.value is raised
    assert _tools(ac, run)[0]["status"] == status


def test_evidence_marks_unknown_outcomes():
    ac, calls = _sdk(), []

    @ac.tool("pay")
    def pay():
        calls.append(1)
        if len(calls) == 1:
            raise TimeoutError
        return 1

    with ac.run("wf") as run:
        with pytest.raises(TimeoutError):
            pay()
        pay()
    report = _duplicates(ac, run)
    assert report["verdict"] == "FAIL"
    assert "pay (outcome unknown) and pay" in str(report)


def _versioned_write(ac, *outcomes):
    """Call a versioned write once per outcome: raise it if it is an exception."""
    results = iter(outcomes)

    @ac.tool("kv")
    def write(expected_version):
        outcome = next(results)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    with ac.run("wf") as run:
        for _ in outcomes:
            try:
                write(1)
            except TimeoutError:
                pass
    return ac.trace(run.run_id)


def test_unknown_write_without_a_version_fails_freshness():
    ac = _sdk()

    @ac.tool("kv")
    def write(record_id):
        raise TimeoutError

    with ac.run("wf") as run, pytest.raises(TimeoutError):
        write("r")
    assert not FreshWriteOnly(["kv"]).check(ac.trace(run.run_id), {}).passed


@pytest.mark.parametrize(
    "answer", ["conflict!", [1], 7, True, TimeoutError()], ids=lambda a: type(a).__name__
)
def test_versioned_write_with_no_readable_answer_is_not_judged(answer):
    trace = _versioned_write(_sdk(), answer)
    with pytest.raises(VerifierError, match="cannot judge"):
        FreshWriteOnly(["kv"]).check(trace, {})


@pytest.mark.parametrize("answer", [None, {}, {"version_conflict": False}], ids=str)
def test_versioned_write_with_a_clean_or_empty_answer_still_passes(answer):
    assert FreshWriteOnly(["kv"]).check(_versioned_write(_sdk(), answer), {}).passed


def test_a_definite_stale_write_outranks_an_unreadable_one():
    trace = _versioned_write(_sdk(), "no idea", {"version_conflict": True})
    assert not FreshWriteOnly(["kv"]).check(trace, {}).passed


def test_manual_unknown_status_is_judged():
    ac = _sdk()
    with ac.run("wf") as run, run.step("s") as step:
        step.record_tool("pay", inputs={"n": 1}, status="unknown")
        step.record_tool("pay", inputs={"n": 1}, status="unknown")
    assert _duplicates(ac, run)["verdict"] == "FAIL"
    assert [c["unreadable"] for c in tool_results(ac.trace(run.run_id))] == [True, True]


# -- 2. object results -----------------------------------------------------


@dataclasses.dataclass
class Inner:
    version_conflict: bool


class Pair(NamedTuple):
    first: Inner
    rest: tuple


class Model:
    """Shaped like a pydantic model, without the dependency."""

    def __init__(self, **fields):
        self.fields = fields

    def model_dump(self):
        return dict(self.fields)


def test_objects_are_recorded_as_dicts_and_returned_unchanged():
    ac = _sdk()
    original = Model(pair=Pair(Inner(True), (Model(api_key="AK"),)))

    @ac.tool("read")
    def read(payload):
        return original

    with ac.run("wf") as run:
        assert read(Inner(False)) is original
    (event,) = _tools(ac, run)
    assert event["inputs"] == {"payload": {"version_conflict": False}}
    assert event["outputs"] == {
        "pair": {"first": {"version_conflict": True}, "rest": [{"api_key": REDACTED}]}
    }
    assert verify_sdk_chain(ac.trace(run.run_id))["ok"]


def test_manual_and_workflow_results_are_converted_and_redacted():
    ac = _sdk()

    @ac.workflow("wf")
    def flow():
        return Model(password="PW-LEAK", note="ann@corp.example")

    flow()
    with ac.run("manual") as run, run.step("s") as step:
        step.record_tool("t", outputs=Model(password="PW-LEAK"))
    assert _tools(ac, run)[0]["outputs"] == {"password": REDACTED}
    assert "PW-LEAK" not in str(ac.traces) and "ann@corp" not in str(ac.traces)


def test_cyclic_values_never_reach_the_host_as_errors():
    ac, cycle = _sdk(), []
    cycle.append(cycle)

    @ac.workflow("wf")
    def flow():
        return cycle

    assert flow() is cycle
    with ac.run("manual") as run, run.step("s") as step:
        step.record_tool("t", outputs={"n": 1})
    assert _tools(ac, run)[0]["outputs"] == {"n": 1}


# -- 4. redaction ----------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    ["password", "DB_PASSWD", "token", "accessToken", "set_cookie", "Set-Cookie", "Authorization"],
)
def test_secret_key_suffixes_are_masked(key):
    assert redact({key: "s"}) == {key: REDACTED}


def test_keys_that_only_contain_a_suffix_word_are_kept():
    clean = {"max_tokens": 5, "tokens_used": 7, "cookie_count": 1, "idempotency_key": "i"}
    assert redact(clean) == clean


def test_pii_in_keys_is_scrubbed_without_losing_entries():
    keys = ["redacted@example.com#2", "a@x.example", "b@x.example", "redacted@example.com"]
    keys += ["c@x.example", "4532015112830366", "sk-abcdefgh12345"]
    out = redact({key: index for index, key in enumerate(keys)})
    assert sorted(out.values()) == list(range(len(keys)))
    assert not re.search(r"x\.example|4532|sk-", str(list(out)))
    assert scan_pii.scan_text(str(list(out)), "keys") == []
    assert redact(out) == out


@pytest.mark.parametrize("how", ["run", "step", "tool"])
def test_errors_are_redacted_on_every_event(how):
    ac = _sdk()
    with pytest.raises(ValueError), ac.run("wf") as run:
        if how == "step":
            with run.step("s"):
                raise ValueError("no user ann@corp.example")
        if how == "tool":
            with run.step("s") as step:
                step.record_tool("t", error=ValueError("ann@corp.example"))
        raise ValueError("no user ann@corp.example")
    assert "ann@corp" not in str(ac.trace(run.run_id))
    assert verify_sdk_chain(ac.trace(run.run_id))["ok"]


# -- 5. email pattern ------------------------------------------------------


def test_scanner_and_redactor_share_one_bounded_email_pattern():
    assert scan_pii.EMAIL_RE.pattern == tracer._EMAIL_RE.pattern
    started = time.perf_counter()
    scan_pii.scan_text("a" * 100_000 + "@", "local")
    scan_pii.scan_text("a@" + "b" * 100_000, "domain")
    assert time.perf_counter() - started < 2.0
    longest = "a" * 64 + "@" + "b" * 63 + ".example"
    assert redact(longest) == "redacted@example.com"


# -- 6. awaitables from sync callables -------------------------------------


def _deferred(ac, coroutine_function):
    def wrapper(*args):
        return coroutine_function(*args)

    return ac.tool("pay")(wrapper)


def test_cancelled_deferred_call_is_unknown():
    ac = _sdk()

    async def slow():
        await asyncio.sleep(5)

    pay = _deferred(ac, slow)

    async def main():
        with ac.run("wf") as run, pytest.raises(TimeoutError):
            await asyncio.wait_for(pay(), 0.05)
        return run

    run = asyncio.run(main())
    assert _tools(ac, run)[0]["status"] == "unknown"
    assert [e["status"] for e in _events(ac, run, "step_end")] == ["error"]


def test_deferred_call_is_recorded_only_once_awaited():
    ac = _sdk()

    async def real():
        return {"ok": True}

    pay = _deferred(ac, real)

    async def main():
        with ac.run("wf") as run:
            coroutine = pay()
            assert _tools(ac, run) == [] and _events(ac, run, "step_end") == []
            assert await coroutine == {"ok": True}
        return run

    run = asyncio.run(main())
    assert [e["kind"] for e in ac.trace(run.run_id)] == [
        "run_start",
        "step_start",
        "tool",
        "step_end",
        "run_end",
    ]


def test_object_with_async_call_is_an_async_tool():
    ac = _sdk({"pay": {"kind": "timeout_before_commit"}})
    called = []

    class Pay:
        async def __call__(self, order_id):
            called.append(order_id)
            return {"ok": True}

    pay = ac.tool("pay")(Pay())

    async def main():
        with ac.run("wf") as run:
            coroutine = pay("o-1")  # the injected timeout waits for the await
            with pytest.raises(InjectedTimeout):
                await coroutine
        return run

    run = asyncio.run(main())
    assert called == [] and _tools(ac, run)[0]["inputs"] == {"order_id": "o-1"}


# -- 7. faults that cannot apply -------------------------------------------


@pytest.mark.parametrize("version", ["etag-9f", "2", 2.5, None, True])
def test_non_integer_version_is_left_alone(version):
    fault = {"kind": "concurrent_update", "updates": {"status": "rival"}}
    seen = apply_output_fault(fault, {"version": version})
    assert seen == {"version": version, "status": "rival", "conflict": True}


@pytest.mark.parametrize(
    "kind,result",
    [("concurrent_update", [1]), ("concurrent_update", None), ("concurrent_update", "text")],
)
def test_fault_with_nowhere_to_apply_says_so(kind, result):
    ac = _sdk({"pay": {"kind": kind}})

    @ac.tool("pay")
    def pay():
        return result

    with ac.run("wf") as run:
        assert pay() == result
    assert _tools(ac, run)[0]["fault"] == {"kind": kind, "applied": False}
    assert "applied" not in _events(ac, run, "fault")[0]["fault"]


def test_output_fault_on_a_raising_tool_says_so():
    ac = _sdk({"pay": {"kind": "poisoned_doc"}})

    @ac.tool("pay")
    def pay():
        raise ValueError("down")

    with ac.run("wf") as run, pytest.raises(ValueError):
        pay()
    assert _tools(ac, run)[0]["fault"]["applied"] is False


# -- 8. partial ------------------------------------------------------------


def test_partial_bound_arguments_are_inputs():
    ac = _sdk()

    class Api:
        def refund(self, order_id, cents=1, note=None):
            return {"ok": True}

    base = functools.partial(Api.refund, Api(), note="n")
    refund = ac.tool("refund")(functools.partial(base, "o-1"))
    broken = ac.tool("broken")(functools.partial(Api.refund, Api(), "o-2"))
    with ac.run("wf") as run:
        refund(cents=5)
        with pytest.raises(TypeError):
            broken(1, 2, 3)
    first, second = _tools(ac, run)
    assert first["inputs"] == {"order_id": "o-1", "cents": 5, "note": "n"}
    assert second["inputs"] == {"args": ["o-2", 1, 2, 3], "kwargs": {}}


# -- 9. nested tools -------------------------------------------------------


def _nested(ac):
    @ac.tool("inner")
    def inner():
        return 1

    @ac.tool("outer")
    def outer():
        return inner()

    return outer


def test_nested_tools_each_open_a_step():
    ac = _sdk()
    outer = _nested(ac)
    with ac.run("wf") as run:
        outer()
    assert [(e["kind"], e["step"]) for e in ac.trace(run.run_id)][1:-1] == [
        ("step_start", "outer"),
        ("step_start", "inner"),
        ("tool", "inner"),
        ("step_end", "inner"),
        ("tool", "outer"),
        ("step_end", "outer"),
    ]


def test_explicit_step_holds_both_nested_tools():
    ac = _sdk()
    outer = _nested(ac)
    with ac.run("wf") as run, run.step("s"):
        outer()
    assert [e["step"] for e in _tools(ac, run)] == ["s", "s"]
    assert len(_events(ac, run, "step_start")) == 1
