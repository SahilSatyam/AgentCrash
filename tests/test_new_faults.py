"""``rate_limit``, ``stale_read`` and ``duplicate_delivery`` (FR-FLT-1..3)."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agentcrash import (
    AgentCrash,
    DuplicateMutatingEffect,
    ExactlyOnce,
    InjectedRateLimit,
    WorkflowConfig,
    verify_sdk_chain,
)
from agentcrash.injector import FAULT_CATALOG, UnknownFaultError, validate_fault_entry
from agentcrash.ledger import Ledger
from agentcrash.verifiers import NoLostUpdate

CHECKOUT_SERVER = Path(__file__).resolve().parents[1] / "examples" / "checkout" / "mcp_server.py"
NEW_KINDS = ("rate_limit", "stale_read", "duplicate_delivery")


def _ac(faults: dict) -> AgentCrash:
    ac = AgentCrash(WorkflowConfig(project="p", fault_injection=True, seed=7))
    ac.configure_faults(faults)
    return ac


def _tools(events: list[dict]) -> list[dict]:
    return [event for event in events if event["kind"] == "tool"]


# -- catalog ----------------------------------------------------------------


@pytest.mark.parametrize("kind", NEW_KINDS)
def test_catalog_lists_the_kind_with_a_default_occurrence(kind):
    entry = next(item for item in FAULT_CATALOG if item["kind"] == kind)
    assert entry["default_params"]["occurrence"] >= 1
    assert validate_fault_entry(kind, {})["params"]["occurrence"] >= 1


@pytest.mark.parametrize(
    "kind,params",
    [
        ("rate_limit", {"retry_after": "soon"}),
        ("rate_limit", {"retry_after": -1}),
        ("rate_limit", {"status": 200}),
        ("duplicate_delivery", {"copies": 1}),
        ("duplicate_delivery", {"copies": 99}),
        ("stale_read", {"key": "r"}),
        ("stale_read", {"updates": {"a": 1}}),
        ("rate_limit", {"copies": 2}),
    ],
)
def test_bad_params_are_refused_when_armed(kind, params):
    with pytest.raises(UnknownFaultError):
        _ac({"t": {"kind": kind, **params}})


def test_maybe_fault_hands_manual_hosts_the_filled_descriptor():
    ac = _ac({"t": {"kind": "rate_limit"}})
    with ac.run("wf") as run:
        assert run.maybe_fault("t") == {"kind": "rate_limit", "retry_after": 1, "status": 429}


# -- decorator --------------------------------------------------------------


def test_rate_limit_refuses_the_call_without_running_the_tool():
    ac = _ac({"pay": {"kind": "rate_limit", "retry_after": 5}})
    calls = []

    @ac.tool("pay")
    def pay(order: str) -> str:
        calls.append(order)
        return "paid"

    with ac.run("wf") as run:
        with pytest.raises(InjectedRateLimit) as limited:
            pay("o-1")
        assert pay("o-1") == "paid"
    assert (limited.value.status, limited.value.retry_after) == (429, 5)
    assert calls == ["o-1"]
    first, second = _tools(ac.trace(run.run_id))
    assert first["status"] == "error" and first["error"].startswith("InjectedRateLimit: 429")
    assert second["status"] == "ok" and second["fault"] is None


def test_stale_read_returns_what_an_earlier_identical_call_returned():
    ac = _ac({"kv.read": {"kind": "stale_read"}})  # second call by default
    store = {"version": 1}

    @ac.tool("kv.read", mutating=False)
    def read(key: str) -> dict:
        return dict(store)

    with ac.run("wf") as run:
        assert read("r") == {"version": 1}
        store["version"] = 2
        assert read("r") == {"version": 1}
        assert read("r") == {"version": 2}
    _, stale, fresh = _tools(ac.trace(run.run_id))
    assert stale["outputs"] == {"version": 1} and "applied" not in stale["fault"]
    assert fresh["fault"] is None


@pytest.mark.parametrize("second_key,changed", [("other", True), ("r", False)])
def test_stale_read_with_nothing_older_is_marked_not_applied(second_key, changed):
    ac = _ac({"kv.read": {"kind": "stale_read"}})
    store = {"version": 1}

    @ac.tool("kv.read")
    def read(key: str) -> dict:
        return dict(store)

    with ac.run("wf") as run:
        read("r")
        if changed:
            store["version"] = 2
        assert read(second_key) == store  # no earlier call to copy, or nothing changed
    assert _tools(ac.trace(run.run_id))[-1]["fault"]["applied"] is False


class _Backend:
    """A payment backend that dedupes on the idempotency key, or does not."""

    def __init__(self, dedupes: bool) -> None:
        self.dedupes = dedupes
        self.charges: dict[str, str] = {}
        self.count = 0

    def charge(self, order: str, key: str | None) -> dict:
        if self.dedupes and key in self.charges:
            return {"charge_id": self.charges[key]}
        self.count += 1
        charge_id = f"ch_{self.count}"
        if key is not None:
            self.charges[key] = charge_id
        return {"charge_id": charge_id}


@pytest.mark.parametrize(
    "dedupes,key,committed,passes",
    [(True, "k-1", 1, True), (False, "k-1", 2, False), (True, None, 2, False)],
)
def test_duplicate_delivery_passes_only_with_a_key_the_backend_honors(
    dedupes, key, committed, passes
):
    ac = _ac({"pay": {"kind": "duplicate_delivery"}})
    backend = _Backend(dedupes)

    @ac.tool("pay")
    def pay(order: str, idempotency_key: str | None = None) -> dict:
        return backend.charge(order, idempotency_key)

    with ac.run("wf") as run:
        assert pay("o-1", idempotency_key=key) == {"charge_id": "ch_1"}  # the first answer
    events = ac.trace(run.run_id)
    first, repeat = _tools(events)
    assert "delivery" not in first and repeat["delivery"] == 2
    assert backend.count == committed
    assert DuplicateMutatingEffect().check(events, {}).passed is passes
    assert ExactlyOnce("pay").check(events, {}).passed is passes
    assert verify_sdk_chain(events)["ok"]


def test_duplicate_delivery_repeats_the_original_arguments_of_async_tools():
    ac = _ac({"q.push": {"kind": "duplicate_delivery", "copies": 3}})
    seen = []

    @ac.tool("q.push")
    async def push(items: list) -> int:
        seen.append(list(items))
        items.clear()  # a tool that consumes its argument
        return len(seen)

    async def main():
        with ac.run("wf") as run:
            assert await push([1, 2]) == 1
        return run.run_id

    run_id = asyncio.run(main())
    assert seen == [[1, 2], [1, 2], [1, 2]]
    assert [event.get("delivery", 1) for event in _tools(ac.trace(run_id))] == [1, 2, 3]


def test_a_rejected_redelivery_is_recorded_and_hidden_from_the_caller():
    ac = _ac({"pay": {"kind": "duplicate_delivery"}})
    done = []

    @ac.tool("pay")
    def pay(order: str) -> str:
        if done:
            raise ValueError("already processed")
        done.append(order)
        return "paid"

    with ac.run("wf") as run:
        assert pay("o-1") == "paid"
    events = ac.trace(run.run_id)
    assert [event["status"] for event in _tools(events)] == ["ok", "error"]
    assert ExactlyOnce("pay").check(events, {}).passed


# -- determinism ------------------------------------------------------------


def _replay(kind: str) -> str:
    """One workflow under ``kind``, with only the per-run ids removed."""
    ac = _ac({"t": {"kind": kind, "occurrence": 2}})
    answers = iter(range(100))

    @ac.tool("t")
    def tool(x: int) -> int:
        return next(answers)

    with ac.run("wf") as run:
        for _ in range(3):
            try:
                tool(1)
            except InjectedRateLimit:
                pass
    drop = ("run_id", "event_id", "prev_hash", "sig")
    return "\n".join(
        json.dumps({k: v for k, v in event.items() if k not in drop}, sort_keys=True)
        for event in ac.trace(run.run_id)
    )


@pytest.mark.parametrize("kind", NEW_KINDS)
def test_seeded_replay_is_byte_identical(kind):
    first = _replay(kind)
    assert kind in first and first == _replay(kind)


# -- stale_read with no_lost_update, manual hooks ----------------------------


@pytest.mark.parametrize("careful,passes", [(False, False), (True, True)])
def test_stale_read_pairs_with_no_lost_update(careful, passes):
    fault = {"kind": "stale_read", "occurrence": 1, "key": "r", "updates": {"owner": "rival"}}
    ac = _ac({"kv.read": fault})
    ledger = Ledger()
    ledger.kv_seed("r", {"owner": "none", "note": ""})

    with ac.run("wf") as run, run.step("edit") as step:
        armed = run.maybe_fault("kv.read")
        record = ledger.kv_read("r")  # the agent reads, and then the rival writes
        ledger.kv_apply_concurrent(armed["key"], armed["updates"])
        step.record_tool("kv.read", inputs={"key": "r"}, outputs=record, fault=armed)
        value = {**record["value"], "note": "done"}
        if careful and ledger.kv_read("r")["version"] != record["version"]:
            value = {**ledger.kv_read("r")["value"], "note": "done"}
        ledger.kv_write("r", value, expected_version=record["version"])

    events = ac.trace(run.run_id)
    assert NoLostUpdate().check(events, ledger.snapshot(run.run_id)).passed is passes


# -- MCP proxy --------------------------------------------------------------


def _proxied(tmp_path: Path, faults: str, calls: list[tuple[str, dict]]):
    rules = tmp_path / "rules.yaml"
    rules.write_text(f"schema_version: rules/v1\nfaults:\n{faults}", encoding="utf-8")
    requests = "".join(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": number,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        + "\n"
        for number, (name, arguments) in enumerate(calls, start=1)
    )
    ledger = tmp_path / "ledger.jsonl"
    run = subprocess.run(
        [sys.executable, "-m", "agentcrash", "mcp-proxy", "--rules", str(rules)]
        + ["--trace-out", "trace.jsonl", "--", sys.executable, str(CHECKOUT_SERVER)]
        + ["--ledger", str(ledger)],
        check=True,
        input=requests.encode(),
        capture_output=True,
        timeout=60,
        cwd=tmp_path,
    )
    replies = [json.loads(line) for line in run.stdout.splitlines()]
    events = [
        json.loads(line)
        for line in (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    committed = len(ledger.read_text(encoding="utf-8").splitlines()) if ledger.exists() else 0
    assert verify_sdk_chain(events)["ok"]
    return replies, events, committed


CHARGE = ("payments.charge", {"order_id": "o-1", "amount_cents": 4200})


@pytest.mark.parametrize("shape", ["tool_error", "jsonrpc_error"])
def test_proxy_rate_limit_never_reaches_the_server(tmp_path, shape):
    faults = f"  payments.charge: {{kind: rate_limit, retry_after: 3, as: {shape}}}\n"
    replies, events, committed = _proxied(tmp_path, faults, [CHARGE])
    assert committed == 0
    (reply,) = replies
    if shape == "jsonrpc_error":
        assert reply["error"]["data"] == {"status": 429, "retry_after": 3}
    else:
        assert reply["result"]["isError"] and "retry after 3s" in json.dumps(reply)
    (event,) = _tools(events)
    assert event["status"] == "error" and "InjectedRateLimit" in event["error"]


def test_proxy_duplicate_delivery_sends_one_answer_and_records_both(tmp_path):
    faults = "  payments.charge: {kind: duplicate_delivery}\n"
    replies, events, committed = _proxied(tmp_path, faults, [CHARGE])
    assert [reply["id"] for reply in replies] == [1]
    assert committed == 2  # the call carries no idempotency key
    first, repeat = sorted(_tools(events), key=lambda event: event.get("delivery", 1))
    assert repeat["delivery"] == 2 and first["inputs"] == repeat["inputs"]
    assert not DuplicateMutatingEffect().check(events, {}).passed


def test_proxy_duplicate_delivery_passes_when_the_key_dedupes(tmp_path):
    name, arguments = CHARGE
    keyed = (name, {**arguments, "idempotency_key": "k-1"})
    faults = "  payments.charge: {kind: duplicate_delivery}\n"
    _, events, committed = _proxied(tmp_path, faults, [keyed])
    assert committed == 1
    assert DuplicateMutatingEffect().check(events, {}).passed
    assert ExactlyOnce("payments.charge").check(events, {}).passed


def test_proxy_stale_read_replays_the_earlier_answer(tmp_path):
    status = ("payments.status", {"order_id": "o-1"})
    faults = "  payments.status: {kind: stale_read}\n"
    replies, events, _ = _proxied(tmp_path, faults, [status, CHARGE, status])
    before, _, after = replies
    assert after["id"] == 3 and after["result"] == before["result"]
    assert _tools(events)[-1]["fault"]["kind"] == "stale_read"
    assert "applied" not in _tools(events)[-1]["fault"]


# -- what the agent under test is told ----------------------------------------

#: An agent that reads any of these knows the failure was staged, or how it ended.
GIVEAWAYS = ("agentcrash", "inject", "commit")


@pytest.mark.parametrize("kind", ["timeout_after_commit", "timeout_before_commit", "rate_limit"])
def test_errors_do_not_tell_the_agent_about_the_fault(kind):
    ac = _ac({"pay": {"kind": kind}})

    @ac.tool("pay")
    def pay() -> None:
        return None

    with ac.run("wf") as run, pytest.raises((TimeoutError, InjectedRateLimit)) as seen:
        pay()
    for text in (repr(seen.value), str(seen.value), type(seen.value).__name__):
        assert not [word for word in GIVEAWAYS if word in text.lower()], text
    (event,) = _tools(ac.trace(run.run_id))
    assert event["fault"]["kind"] == kind  # the trace still says what happened


@pytest.mark.parametrize("kind", ["timeout_after_commit", "timeout_before_commit", "rate_limit"])
def test_proxy_replies_do_not_tell_the_agent_about_the_fault(tmp_path, kind):
    faults = f"  payments.charge: {{kind: {kind}}}\n"
    (reply,), _, _ = _proxied(tmp_path, faults, [CHARGE])
    text = json.dumps(reply).lower()
    assert not [word for word in GIVEAWAYS if word in text], text
