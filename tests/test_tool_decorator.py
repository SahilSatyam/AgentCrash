"""``@ac.tool`` (FR-INT-1): same trace as the manual pattern, D-02 fault simulation."""

import asyncio
import contextvars
import inspect

import pytest

from agentcrash import (
    AgentCrash,
    DuplicateMutatingEffect,
    InjectedTimeout,
    WorkflowConfig,
    evaluate_trace,
    verify_sdk_chain,
)

VOLATILE = ("run_id", "event_id", "prev_hash", "sig")
KINDS = [
    None,
    "timeout_after_commit",
    "timeout_before_commit",
    "poisoned_doc",
    "concurrent_update",
]
SPEC_EXTRAS = {
    "poisoned_doc": {"payload": "INJECTED"},
    "concurrent_update": {"key": "o-1", "updates": {"status": "cancelled"}},
}


def _sdk(kind=None, *, occurrence=1, fault_injection=True):
    ac = AgentCrash(WorkflowConfig(project="p", fault_injection=fault_injection))
    if kind:
        spec = {"kind": kind, "occurrence": occurrence, **SPEC_EXTRAS.get(kind, {})}
        ac.configure_faults({"pay": spec})
    return ac


def _tools(ac, run):
    return [e for e in ac.trace(run.run_id) if e["kind"] == "tool"]


def _normalized(events):
    return [{k: v for k, v in e.items() if k not in VOLATILE} for e in events]


def _record(order_id):
    return {"content": "doc", "version": 1}


def _decorated_run(kind):
    ac = _sdk(kind)
    pay = ac.tool("pay")(_record)
    with ac.run("wf") as run, run.step("charge"):
        try:
            seen = pay("o-1")
        except InjectedTimeout:
            seen = "timeout"
    return seen, ac, run


@pytest.mark.parametrize("kind", KINDS, ids=str)
def test_parity_with_manual_pattern(kind):
    seen_decorated, deco, run_a = _decorated_run(kind)

    manual = _sdk(kind)
    with manual.run("wf") as run_b, run_b.step("charge") as step:
        fault = run_b.maybe_fault("pay")
        out, status, error = {}, "ok", None
        if kind == "timeout_before_commit":
            status, error = "error", f"InjectedTimeout: {kind} on pay"
        else:
            out = _record("o-1")
        if kind == "timeout_after_commit":
            error = f"InjectedTimeout: {kind} on pay"
        if kind == "poisoned_doc":
            out = {**out, "content": "INJECTED", "poisoned": True}
        if kind == "concurrent_update":
            out = {**out, "status": "cancelled", "version": 2, "conflict": True}
        step.record_tool(
            "pay",
            inputs={"order_id": "o-1"},
            outputs=out,
            status=status,
            error=error,
            fault=fault,
        )

    if kind == "poisoned_doc":  # the trace marks it; the agent under test is not told
        assert seen_decorated == {"content": "INJECTED", "version": 1}
    else:
        assert seen_decorated == ("timeout" if error else out)
    assert _normalized(deco.trace(run_a.run_id)) == _normalized(manual.trace(run_b.run_id))
    assert verify_sdk_chain(deco.trace(run_a.run_id))["ok"]


def test_disabled_returns_identical_value(monkeypatch):
    monkeypatch.setenv("AGENTCRASH_DISABLED", "1")
    ac = _sdk("timeout_before_commit")
    sentinel = {"same": "object"}

    @ac.tool("pay")
    def pay():
        return sentinel

    @ac.tool("pay")
    async def apay():
        return sentinel

    with ac.run("wf"):
        assert pay() is sentinel
        assert asyncio.run(apay()) is sentinel
    assert ac.traces == {}
    assert ac.unrecorded_calls == 0


@pytest.mark.parametrize("kind", KINDS, ids=str)
def test_async_tool_records_and_faults(kind):
    ac = _sdk(kind)

    @ac.tool("pay")
    async def pay(order_id):
        await asyncio.sleep(0)
        return _record(order_id)

    async def main():
        with ac.run("wf") as run, run.step("charge"):
            try:
                seen = await pay("o-1")
            except InjectedTimeout:
                seen = "timeout"
        return seen, run

    seen, run = asyncio.run(main())
    sync_seen, sync_ac, sync_run = _decorated_run(kind)
    assert inspect.iscoroutinefunction(pay)
    assert seen == sync_seen
    assert _normalized(ac.trace(run.run_id)) == _normalized(sync_ac.trace(sync_run.run_id))


def test_gather_records_both_calls_in_one_run():
    ac = _sdk()

    @ac.tool("pay")
    async def pay(n):
        await asyncio.sleep(0)
        return {"n": n}

    async def main():
        with ac.run("wf") as run:
            await asyncio.gather(pay(1), pay(2))
        return run

    run = asyncio.run(main())
    events = ac.trace(run.run_id)
    assert sorted(e["inputs"]["n"] for e in _tools(ac, run)) == [1, 2]
    # Each concurrent call opens and closes its own implicit step.
    assert [e["kind"] for e in events].count("step_start") == 2
    assert [e["kind"] for e in events].count("step_end") == 2
    assert verify_sdk_chain(events)["ok"]


def test_call_without_step_opens_one_named_after_the_tool():
    ac = _sdk()
    pay = ac.tool("pay")(_record)
    with ac.run("wf") as run:
        pay("o-1")
    events = ac.trace(run.run_id)
    assert [(e["kind"], e["step"]) for e in events] == [
        ("run_start", None),
        ("step_start", "pay"),
        ("tool", "pay"),
        ("step_end", "pay"),
        ("run_end", None),
    ]


def test_call_outside_run_is_passthrough_and_counted(capsys):
    ac = _sdk("timeout_before_commit")
    sentinel = object()

    @ac.tool("pay")
    def pay():
        return sentinel

    assert pay() is sentinel
    assert pay() is sentinel
    assert ac.unrecorded_calls == 2
    assert ac.traces == {}
    assert capsys.readouterr().err.count("agentcrash: warning") == 1


def test_only_the_owning_instance_records():
    mine, other = _sdk(), _sdk()
    pay = mine.tool("pay")(_record)
    other_pay = other.tool("other_pay")(_record)

    with mine.run("outer") as run, other.run("inner") as other_run:
        pay("o-1")
        other_pay("o-2")
    assert [e["tool"] for e in _tools(mine, run)] == ["pay"]
    assert [e["tool"] for e in _tools(other, other_run)] == ["other_pay"]

    with mine.run("alone") as alone:
        other_pay("o-3")
    assert other.unrecorded_calls == 1
    assert _tools(mine, alone) == []


def test_nested_runs_and_steps_restore_the_outer_one():
    ac = _sdk()
    pay = ac.tool("pay")(_record)
    with ac.run("outer") as outer, outer.step("a"):
        with outer.step("b"):
            pay("1")
        with ac.run("inner") as inner:
            pay("2")  # step "a" belongs to the outer run, so this gets its own step
        pay("3")
    assert [(e["step"], e["inputs"]["order_id"]) for e in _tools(ac, outer)] == [
        ("b", "1"),
        ("a", "3"),
    ]
    assert [e["step"] for e in _tools(ac, inner)] == ["pay"]


def test_finished_or_foreign_context_exit_leaves_no_current_run():
    ac = _sdk()
    pay = ac.tool("pay")(_record)

    async def main():
        finished = asyncio.Event()

        async def call_later():
            await finished.wait()
            pay("late")

        with ac.run("wf") as run:
            task = asyncio.create_task(call_later())  # copies a context that holds the run
        finished.set()
        await task
        return run

    run = asyncio.run(main())
    assert ac.trace(run.run_id)[-1]["kind"] == "run_end"
    assert ac.unrecorded_calls == 1

    other = ac.run("manual")
    other.__enter__()
    contextvars.copy_context().run(other.__exit__, None, None, None)  # must not raise
    pay("after")
    assert ac.unrecorded_calls == 2


def test_host_exception_is_recorded_and_reraised():
    ac = _sdk()
    boom = KeyError("boom")

    @ac.tool("pay")
    def pay():
        raise boom

    with ac.run("wf") as run, pytest.raises(KeyError) as excinfo:
        pay()
    assert excinfo.value is boom
    (event,) = _tools(ac, run)
    assert event["status"] == "error"
    assert event["error"] == "KeyError: 'boom'"
    assert event["outputs"] == {}


def test_unprintable_host_exception_still_propagates_unchanged():
    class Unprintable(Exception):
        def __str__(self):
            raise RuntimeError("no text")

    ac = _sdk()

    @ac.tool("pay")
    def pay():
        raise Unprintable

    with ac.run("wf") as run, pytest.raises(Unprintable):
        pay()
    (event,) = _tools(ac, run)
    assert event["error"] == "Unprintable: <unprintable>"


def test_injected_timeout_is_timeout_error():
    ac = _sdk("timeout_after_commit")
    pay = ac.tool("pay")(_record)
    with ac.run("wf"), pytest.raises(TimeoutError, match="pay timed out"):
        pay("o-1")


def test_occurrence_counter_shared_with_maybe_fault():
    ac = _sdk("timeout_before_commit", occurrence=3)
    pay = ac.tool("pay")(_record)
    with ac.run("wf") as run:
        assert run.maybe_fault("pay") is None  # call 1
        pay("o-1")  # call 2
        with pytest.raises(InjectedTimeout):
            pay("o-2")  # call 3
        assert run.maybe_fault("pay") is None  # call 4


def test_inputs_exclude_self_and_are_redacted():
    ac = _sdk()

    class Api:
        @ac.tool("pay")
        def pay(self, order_id, amount=5, api_key="sk-secret"):
            return {"ok": True}

        @ac.tool("send")
        def send(self, *items, **options):
            return None

    with ac.run("wf") as run:
        Api().pay("o-1")
        Api().send("ann@corp.example", ("sk-abcdefgh12345",), token_hint={"a_token": "x"})
    first, second = _tools(ac, run)
    assert first["inputs"] == {"order_id": "o-1", "amount": 5, "api_key": "[REDACTED]"}
    assert second["inputs"] == {
        "items": ["redacted@example.com", ["[REDACTED]"]],
        "options": {"token_hint": {"a_token": "[REDACTED]"}},
    }


def test_recorded_values_are_snapshots_and_never_raise():
    ac = _sdk()
    cycle: list = []
    cycle.append(cycle)

    @ac.tool("pay")
    def pay(payload, extra):
        payload["changed"] = True
        return {("tuple", "key"): 1} if extra else {"items": [1]}

    with ac.run("wf") as run:
        first = pay({"n": 1}, None)
        first["items"].append(2)
        pay({"n": 2}, cycle)
    events = _tools(ac, run)
    assert events[0]["inputs"]["payload"] == {"n": 1}
    assert events[0]["outputs"] == {"items": [1]}
    assert events[1]["inputs"]["extra"] == "[UNRECORDABLE list]"
    assert events[1]["outputs"] == "[UNRECORDABLE dict]"
    assert verify_sdk_chain(ac.trace(run.run_id))["ok"]


def test_failed_fault_transform_still_records_the_committed_call(monkeypatch):
    def broken(fault, output):
        raise ValueError("transform failed")

    monkeypatch.setattr("agentcrash.sdk.apply_output_fault", broken)
    ac = _sdk("concurrent_update")

    @ac.tool("pay")
    def pay():
        return {"version": "v1"}

    with ac.run("wf") as run, pytest.raises(ValueError):
        pay()
    (event,) = _tools(ac, run)
    assert (event["status"], event["outputs"]) == ("ok", {"version": "v1"})
    assert event["fault"]["applied"] is False


def test_fault_injection_false_never_injects():
    ac = _sdk("timeout_before_commit", fault_injection=False)
    pay = ac.tool("pay")(_record)
    with ac.run("wf") as run:
        assert pay("o-1") == {"content": "doc", "version": 1}
    assert [e for e in ac.trace(run.run_id) if e["kind"] == "fault"] == []
    assert _tools(ac, run)[0]["fault"] is None


def _naive_retry_report(mutating):
    ac = _sdk("timeout_after_commit")
    pay = ac.tool("pay", mutating=mutating)(_record)
    with ac.run("wf") as run:
        try:
            pay("o-1")
        except InjectedTimeout:
            pay("o-1")
    return evaluate_trace(ac.trace(run.run_id), [DuplicateMutatingEffect()])


def test_naive_retry_fails_duplicate_mutating_effect():
    assert _naive_retry_report(None)["verdict"] == "FAIL"
    assert _naive_retry_report(True)["verdict"] == "FAIL"


def test_mutating_false_is_skipped_by_duplicate_mutating_effect():
    assert _naive_retry_report(False)["verdict"] == "PASS"


def test_optional_event_fields_are_written_only_for_bools():
    ac = _sdk()

    @ac.tool("search", mutating=False, untrusted_output=True)
    def search():
        return {"text": "hit"}

    with ac.run("wf") as run, run.step("s") as step:
        step.record_tool("plain")
        step.record_tool("flagged", mutating=True, untrusted=False)
        search()
    plain, flagged, searched = _tools(ac, run)
    assert "mutating" not in plain and "untrusted" not in plain
    assert (flagged["mutating"], flagged["untrusted"]) == (True, False)
    assert (searched["mutating"], searched["untrusted"]) == (False, True)
    assert verify_sdk_chain(ac.trace(run.run_id))["ok"]


def test_decorator_preserves_function_metadata():
    ac = _sdk()

    def lookup(order_id: str, limit: int = 1) -> dict:
        """Look one up."""
        return {}

    wrapped = ac.tool("lookup")(lookup)
    assert wrapped.__name__ == "lookup" and wrapped.__doc__ == "Look one up."
    assert wrapped.__wrapped__ is lookup
    assert inspect.signature(wrapped) == inspect.signature(lookup)


@pytest.mark.parametrize("asynchronous", [False, True])
def test_generator_tools_are_refused(asynchronous):
    """A generator has not run when it returns, so it cannot be recorded truthfully."""

    def numbers():
        yield 1

    async def async_numbers():
        yield 1

    ac = AgentCrash(WorkflowConfig(project="p"))
    with pytest.raises(TypeError, match="generator functions: 'stream'"):
        ac.tool("stream")(async_numbers if asynchronous else numbers)
