"""``tool_succeeded``, ``exactly_once``, fault validation and the recording fixes behind them."""

import asyncio
import json
import sys

import pytest

from agentcrash import (
    AgentCrash,
    ExactlyOnce,
    ToolSucceeded,
    WorkflowConfig,
    make_event,
    scan_pii,
    verify_sdk_chain,
)
from agentcrash.cli import main
from agentcrash.injector import UnknownFaultError
from agentcrash.tracer import REDACTED, TraceWriter, redact
from agentcrash.verifiers import FreshWriteOnly, VerifierError


def _sdk(faults=None):
    ac = AgentCrash(WorkflowConfig(project="p", fault_injection=True))
    if faults:
        ac.configure_faults(faults)
    return ac


def _manual(*calls, tool="pay"):
    """A trace with one manual tool event per ``(inputs, status)``."""
    ac = _sdk()
    with ac.run("wf") as run, run.step("s") as step:
        for inputs, status in calls:
            step.record_tool(tool, inputs=inputs, status=status)
    return ac.trace(run.run_id)


def _check(tmp_path, trace, *invariants):
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in trace), encoding="utf-8")
    args = ["check", "--trace", str(path), "--report-out", str(tmp_path / "v.json")]
    for invariant in invariants:
        args += ["--invariant", invariant]
    return main(args)


# -- tool_succeeded ------------------------------------------------------------


def test_tool_succeeded_names_every_attempt():
    trace = _manual(({"n": 1}, "error"), ({"n": 1}, "unknown"))
    verdict = ToolSucceeded("pay").check(trace, {})
    assert not verdict.passed
    assert "2 attempt(s): seq 3 (s) error, seq 4 (s) unknown" in verdict.evidence
    ok = ToolSucceeded("pay").check(_manual(({}, "error"), ({}, "ok")), {})
    assert ok.passed and "seq 3 (s) error, seq 4 (s) ok" in ok.evidence
    missing = ToolSucceeded("refund").check(trace, {})
    assert not missing.passed and "no call of 'refund' recorded" in missing.evidence


@pytest.mark.parametrize(
    "outcome,phase,passed",
    [
        ("success", "tool_result", True),
        ("success", None, True),
        ("success", "tool_call", False),
        ("timeout", "tool_result", False),
        ("blocked", "tool_result", False),
        ("info", "tool_result", False),
    ],
)
def test_tool_succeeded_on_envelopes(tmp_path, outcome, phase, passed):
    path = tmp_path / "env.jsonl"
    with TraceWriter("r", "s", str(path)) as writer:
        writer.write(step=1, tool="pay", outcome=outcome, detail={"phase": phase} if phase else {})
    trace = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert ToolSucceeded("pay").check(trace, {}).passed is passed


# -- exactly_once --------------------------------------------------------------


def test_exactly_once_says_when_it_grouped_by_inputs():
    by_key = ExactlyOnce("pay").check(_manual(({"idempotency_key": "k1"}, "ok")), {})
    assert by_key.passed and "grouped by inputs" not in by_key.evidence
    for inputs in ({"n": 1}, {"n": 1, "idempotency_key": None}):
        verdict = ExactlyOnce("pay").check(_manual((inputs, "ok")), {})
        assert verdict.passed
        assert "1 call(s) grouped by inputs" in verdict.evidence
        assert "/inputs/idempotency_key did not resolve" in verdict.evidence


def test_exactly_once_lists_failing_groups_in_key_order():
    calls = [({"idempotency_key": key}, "error") for key in ("b", "a")]
    verdict = ExactlyOnce("pay").check(_manual(*calls), {})
    assert not verdict.passed
    assert verdict.evidence.index('key "a"') < verdict.evidence.index('key "b"')
    assert "no successful call" in verdict.evidence


@pytest.mark.parametrize("status", ["ok", "unknown", "timeout", "failed"])
def test_exactly_once_counts_every_status_but_error_as_committed(status):
    trace = _manual(({"n": 1}, "ok"), ({"n": 1}, status))
    verdict = ExactlyOnce("pay").check(trace, {})
    assert not verdict.passed and "2 calls may have committed" in verdict.evidence


def test_exactly_once_pointer_escapes_and_list_indexes():
    trace = _manual(({"a/b": [{"~id": 1}]}, "ok"), ({"a/b": [{"~id": 2}]}, "ok"))
    assert ExactlyOnce("pay", "/inputs/a~1b/0/~0id").check(trace, {}).passed
    assert not ExactlyOnce("pay", "/inputs/a~1b/0").check(trace + trace, {}).passed


@pytest.mark.parametrize("pointer", ["", "inputs/x", "/inputs/~2", "/inputs/x~"])
def test_exactly_once_refuses_a_malformed_pointer(pointer):
    with pytest.raises(ValueError, match="malformed JSON pointer"):
        ExactlyOnce("pay", pointer)


def test_exactly_once_needs_sdk_events(tmp_path):
    envelope = {"event_id": "evt_r_0001", "step": 1, "tool": "pay", "outcome": "success"}
    with pytest.raises(VerifierError, match="needs SDK events"):
        ExactlyOnce("pay").check([envelope], {})
    assert _check(tmp_path, [envelope], "exactly_once:pay") == 3


@pytest.mark.parametrize(
    "field,first,second",
    [
        ("to", "ann@corp.example", "bob@corp.example"),
        ("auth_token", "tok-1", "tok-2"),
        ("card", "4532015112830366", "5425233430109903"),
    ],
)
def test_exactly_once_never_passes_calls_that_redaction_made_alike(tmp_path, field, first, second):
    """``second`` never succeeded, but after redaction it looks like ``first``."""
    trace = _manual(({field: first}, "ok"), ({field: second}, "error"))
    with pytest.raises(VerifierError, match="cannot judge"):
        ExactlyOnce("pay").check(trace, {})
    assert _check(tmp_path, trace, "exactly_once:pay") == 3
    assert ExactlyOnce("pay").check(_manual(({field: first}, "ok")), {}).passed


@pytest.mark.parametrize(
    "invariant,problem",
    [
        ("exactly_once", "missing tool name"),
        ("exactly_once:key=/inputs/x", "missing tool name"),
        ("exactly_once:pay,", "extra argument ''"),
        ("exactly_once:pay,refund", "extra argument 'refund'"),
        ("exactly_once:pay,nope=1", "unknown named parameter 'nope'"),
        ("exactly_once:pay,key=", "malformed JSON pointer ''"),
        ("exactly_once:pay,key=/a,key=/b", "parameter 'key' is given twice"),
        ("tool_succeeded", "missing tool name"),
        ("tool_succeeded:pay,key=/inputs/x", "unknown named parameter 'key'"),
    ],
)
def test_check_names_what_is_wrong_with_an_invariant(tmp_path, capsys, invariant, problem):
    assert _check(tmp_path, _manual(({}, "ok")), invariant) == 2
    err = capsys.readouterr().err
    assert "E_CONFIG" in err and problem in err


def test_the_requested_string_is_the_report_id(tmp_path):
    ids = ["tool_succeeded:pay", "exactly_once:pay, key=/inputs/n"]
    assert _check(tmp_path, _manual(({"n": 1}, "ok")), *ids) == 0
    report = json.loads((tmp_path / "v.json").read_text(encoding="utf-8"))
    assert [row["id"] for row in report["results"]] == ids


# -- fault validation ----------------------------------------------------------


@pytest.mark.parametrize(
    "faults,message",
    [
        ({"pay": {"kind": "duplicate_call"}}, "fault for 'pay': unknown fault kind"),
        ({"pay": {"occurrence": 1}}, "fault kind must be a string"),
        ({"pay": {"kind": "timeout_after_commit", "ocurrence": 2}}, "unknown params: ocurrence"),
        ({"pay": "timeout_after_commit"}, "must be a mapping"),
    ],
)
def test_refused_faults_leave_the_armed_ones_alone(faults, message):
    ac = _sdk({"ok": {"kind": "timeout_after_commit"}})
    with pytest.raises(UnknownFaultError, match=message):
        ac.configure_faults(faults)
    assert list(ac.faults.faults) == ["ok"]


def test_required_params_and_reply_shape_are_not_demanded_or_refused():
    ac = _sdk()
    ac.configure_faults({"a": {"kind": "concurrent_update"}, "b": {}})
    scenario = {"kind": "poisoned_doc", "params": {"tool": "c", "as": "tool_error"}}
    ac.configure_faults_from_scenario({"faults": [scenario]})
    assert list(ac.faults.faults) == ["c"]


@pytest.mark.parametrize(
    "entry",
    [{"kind": "alien_fault"}, {"kind": "poisoned_doc", "params": {"tol": "docs"}}],
)
def test_a_scenario_entry_that_names_no_tool_is_still_checked(entry):
    with pytest.raises(UnknownFaultError):
        _sdk().configure_faults_from_scenario({"faults": [entry]})


# -- falsy results -------------------------------------------------------------


@pytest.mark.parametrize("value", [False, 0, "", []])
def test_falsy_outputs_survive_manual_recording(value):
    ac = _sdk()
    with ac.run("wf") as run, run.step("s") as step:
        step.record_tool("kv", inputs={"expected_version": 1}, outputs=value)
    trace = ac.trace(run.run_id)
    (event,) = [e for e in trace if e["kind"] == "tool"]
    assert event["outputs"] == value and type(event["outputs"]) is type(value)
    assert verify_sdk_chain(trace)["ok"]
    with pytest.raises(VerifierError, match="cannot judge"):
        FreshWriteOnly(["kv"]).check(trace, {})


def test_only_none_means_no_output():
    common = {"event_id": "e", "run_id": "r", "project": "p", "workflow": "w", "kind": "tool"}
    assert make_event(**common, seq=1, outputs=None)["outputs"] == {}
    assert make_event(**common, seq=1, outputs=0)["outputs"] == 0


def test_an_unknown_outcome_with_no_output_is_still_not_judged():
    trace = _manual(({"expected_version": 1}, "unknown"), tool="kv")
    with pytest.raises(VerifierError, match="cannot judge"):
        FreshWriteOnly(["kv"]).check(trace, {})


# -- wrapped and client-library errors ------------------------------------------


def _error(name, module="client.errors", base=Exception):
    return type(name, (base,), {"__module__": module})()


def _from(outer, inner):
    """``outer`` raised from ``inner``, with cause and context as Python sets them."""
    try:
        try:
            raise inner
        except Exception as exc:
            raise outer from exc
    except Exception as exc:  # noqa: BLE001 -- the raised exception is the fixture
        return exc


def _during(first, second):
    """``second``, raised while ``first`` was being handled."""
    try:
        try:
            raise first
        except Exception:  # noqa: BLE001
            raise second
    except Exception as exc:  # noqa: BLE001
        return exc


def _status(error):
    ac = _sdk()

    @ac.tool("pay")
    def pay():
        raise error

    with ac.run("wf") as run, pytest.raises(type(error)):
        pay()
    return next(e["status"] for e in ac.trace(run.run_id) if e["kind"] == "tool")


def _connect_timeout():
    """The chain an HTTP client builds when connecting times out."""
    lower = _from(_error("ConnectTimeout", "transport"), TimeoutError("socket"))
    return _from(_error("ConnectTimeout"), lower)


def _pooled_connect_timeout():
    """The same, through a retry wrapper whose inner class is also named after a timeout."""
    lower = _from(_error("ConnectTimeoutError", "pool"), TimeoutError("socket"))
    wrapper = _from(_error("MaxRetryError", "pool"), lower)
    connection_error = type("ConnectionError", (Exception,), {})
    return _during(wrapper, _error("ConnectTimeout", base=connection_error))


@pytest.mark.parametrize(
    "error",
    [
        _connect_timeout(),
        _pooled_connect_timeout(),
        _from(_error("ConnectError"), ConnectionRefusedError()),
        _from(RuntimeError("wrapped"), _error("PoolTimeout")),
        _from(RuntimeError("wrapped"), _connect_timeout()),
        ExceptionGroup("g", [_error("ConnectError"), ConnectionRefusedError()]),
    ],
    ids=["connect", "pooled", "refused", "wrapped-pool", "wrapped-connect", "group"],
)
def test_never_sent_stays_an_error_however_deep_its_chain(error):
    assert _status(error) == "error"


@pytest.mark.parametrize(
    "error",
    [
        _error("WriteError"),
        _error("RemoteProtocolError"),
        _from(RuntimeError("wrapped"), _error("ReadError")),
        _during(TimeoutError(), RuntimeError("raised while handling it")),
        ExceptionGroup("g", [ValueError(), ExceptionGroup("h", [_error("ReadError")])]),
        # A tool that retries inside: the first attempt may have committed.
        _during(_error("ReadTimeout"), _from(_error("ConnectError"), ConnectionRefusedError())),
        _during(TimeoutError(), _from(_error("ConnectError"), ConnectionRefusedError())),
    ],
    ids=["write", "protocol", "cause", "context", "nested-group", "retry", "retry-builtin"],
)
def test_wrapped_unknown_outcomes_are_unknown(error):
    assert _status(error) == "unknown"


def test_suppressed_context_still_counts():
    try:
        try:
            raise TimeoutError
        except TimeoutError:
            raise RuntimeError("hidden") from None
    except RuntimeError as exc:
        assert _status(exc) == "unknown"


def test_cyclic_chains_end():
    first, second = ValueError("a"), ValueError("b")
    first.__cause__, second.__cause__ = second, first
    assert _status(first) == "error"


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
def test_what_the_caller_was_handling_is_not_part_of_the_call(asynchronous):
    """A retry inside ``except TimeoutError`` that is rejected did not time out."""
    ac = _sdk()

    def reject():
        raise ValueError("rejected")

    def wrap():
        raise ValueError("wraps it on purpose") from sys.exception()

    async def reject_later():
        reject()

    async def wrap_later():
        wrap()

    reject_tool = ac.tool("reject")(reject_later if asynchronous else reject)
    wrap_tool = ac.tool("wrap")(wrap_later if asynchronous else wrap)

    async def call(tool):
        with pytest.raises(ValueError):
            if asynchronous:
                await tool()
            else:
                tool()

    async def main():
        with ac.run("wf") as run:
            try:
                raise TimeoutError
            except TimeoutError:
                await call(reject_tool)
                await call(wrap_tool)
        return run

    run = asyncio.run(main())
    statuses = [e["status"] for e in ac.trace(run.run_id) if e["kind"] == "tool"]
    assert statuses == ["error", "unknown"]


# -- redaction -----------------------------------------------------------------


@pytest.mark.parametrize("prefix", ["sk_live_", "sk_test_", "pk_live_", "pk_test_", "rk_live_"])
def test_underscore_keys_are_redacted_and_scanned(prefix):
    secret = prefix + "abcdefgh12345678"
    assert redact(f"key={secret};") == f"key={REDACTED};"
    assert [hit.sample for hit in scan_pii.scan_text(secret, "x")] == [secret]


@pytest.mark.parametrize(
    "text",
    ["task_id", "risk_score", "risk_live_data_feed", "task_test_results_summary", "fork_live_x"],
)
def test_words_that_contain_a_key_prefix_are_kept(text):
    assert redact(text) == text
    assert scan_pii.scan_text(text, "x") == []
