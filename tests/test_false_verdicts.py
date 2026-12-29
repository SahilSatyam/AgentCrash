"""Cases that gave a wrong or silent verdict: lost calls, masked values, untested PASS."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from agentcrash import AgentCrash, InjectedTimeout, WorkflowConfig, evaluate_trace
from agentcrash._registry import Verdict, VerifierError
from agentcrash._sink import JsonlSink
from agentcrash.evaluate import trace_warnings
from agentcrash.invariants import DuplicateMutatingEffect, ExactlyOnce, ToolSucceeded

TIMEOUT = 30.0

#: Reads one call, never answers, and ends when its stdin closes.
HOLDS = """
import sys
sys.stdin.buffer.readline()
sys.stdin.buffer.read()
"""

ANSWERS = """
import json, sys
for line in iter(sys.stdin.buffer.readline, b""):
    call = json.loads(line)
    reply = {"jsonrpc": "2.0", "id": call["id"], "result": {"content": []}}
    sys.stdout.buffer.write((json.dumps(reply) + "\\n").encode())
    sys.stdout.buffer.flush()
"""

CALL = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": "create_ticket", "arguments": {"title": "printer"}},
}


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
    monkeypatch.delenv("AGENTCRASH_DISABLED", raising=False)


def _proxy(tmp_path: Path, source: str) -> subprocess.Popen:
    server = tmp_path / "server.py"
    server.write_text(source, encoding="utf-8")
    command = [sys.executable, "-m", "agentcrash", "mcp-proxy", "--trace-out", "t.jsonl"]
    return subprocess.Popen(
        [*command, "--", sys.executable, str(server)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=tmp_path,
    )


def _check(tmp_path: Path, *invariants: str) -> subprocess.CompletedProcess:
    command = [sys.executable, "-m", "agentcrash", "check", "--trace", "t.jsonl", "--verify-chain"]
    for invariant in invariants:
        command += ["--invariant", invariant]
    return subprocess.run(
        [*command, "--report-out", "report.json"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        check=False,
    )


def test_call_survives_a_killed_proxy_and_a_restart(tmp_path):
    """The client gives up, kills the proxy, starts a new one and retries."""
    first = _proxy(tmp_path, HOLDS)
    first.stdin.write((json.dumps(CALL) + "\n").encode())
    first.stdin.flush()
    trace = tmp_path / "t.jsonl"
    deadline = time.monotonic() + TIMEOUT
    while not (trace.exists() and "tool_sent" in trace.read_text(encoding="utf-8")):
        assert time.monotonic() < deadline, "the sent call was not written"
        time.sleep(0.05)
    first.kill()
    first.wait(TIMEOUT)

    alone = _check(tmp_path, "exactly_once:create_ticket,key=/inputs/title")
    assert alone.returncode == 1, alone.stdout + alone.stderr
    assert "no successful call" in alone.stdout

    second = _proxy(tmp_path, ANSWERS)
    second.communicate((json.dumps(CALL) + "\n").encode(), timeout=TIMEOUT)

    both = _check(tmp_path, "duplicate_mutating_effect")
    assert both.returncode == 1, both.stdout + both.stderr
    assert "chain: ok" in both.stdout and "outcome unknown" in both.stdout
    assert "this trace holds 2 runs" in both.stdout


def test_appending_does_not_merge_into_a_cut_off_line(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_text('{"half', encoding="utf-8")
    sink = JsonlSink(path, append=True)
    sink.write({"a": 1})
    sink.close()
    assert path.read_text(encoding="utf-8") == '{"half\n{"a":1}\n'
    JsonlSink(path).close()  # without append the file starts over
    assert path.read_text(encoding="utf-8") == ""


def _trace(calls: list[tuple[str, dict]], **config) -> list[dict]:
    ac = AgentCrash(WorkflowConfig(project="t", **config))
    with ac.run("r") as run, run.step("s") as step:
        for tool, inputs in calls:
            step.record_tool(tool, inputs=inputs, outputs={})
    return ac.trace(run.run_id)


ALICE, BOB = {"to": "alice@x.example", "id": "1"}, {"to": "bob@x.example", "id": "1"}


@pytest.mark.parametrize(
    "invariant",
    [DuplicateMutatingEffect(), ExactlyOnce("send"), ExactlyOnce("send", "/inputs/to")],
    ids=["duplicate", "by-inputs", "by-masked-key"],
)
def test_calls_that_differ_only_in_masked_values_are_not_judged(invariant):
    with pytest.raises(VerifierError, match="redacted values"):
        invariant.check(_trace([("send", ALICE), ("send", BOB)]), {})


def test_a_readable_duplicate_still_fails_beside_a_masked_one():
    calls = [("send", ALICE), ("send", BOB), ("pay", {"id": "7"}), ("pay", {"id": "7"})]
    verdict = DuplicateMutatingEffect().check(_trace(calls), {})
    assert not verdict.passed and "pay" in verdict.evidence


def test_masked_arguments_can_be_judged_by_a_readable_key():
    calls = [("send", {**ALICE, "id": "1"}), ("send", {**BOB, "id": "2"})]
    assert ExactlyOnce("send", "/inputs/id").check(_trace(calls), {}).passed


def _run(faults: dict, *, crash: bool = False) -> list[dict]:
    ac = AgentCrash(WorkflowConfig(project="t", fault_injection=True))
    ac.configure_faults(faults)

    @ac.tool("refund")
    def refund() -> dict:
        return {}

    try:
        with ac.run("r") as run:
            try:
                refund()
            except InjectedTimeout:
                if crash:
                    raise
    except InjectedTimeout:
        pass
    return ac.trace(run.run_id)


def test_warnings_name_what_the_verdict_did_not_test():
    timeout = {"kind": "timeout_after_commit"}
    assert trace_warnings(_run({"refund": timeout})) == []
    (misspelled,) = trace_warnings(_run({"refnd": timeout}))
    assert "'refnd'" in misspelled
    (nothing,) = trace_warnings(_run({}))
    assert "no fault was injected in this trace" in nothing
    (crashed,) = trace_warnings(_run({"refund": timeout}, crash=True))
    assert "ended in an error" in crashed
    assert trace_warnings([{"event_id": "x_0001", "step": 1}]) == []  # not an SDK trace


def test_check_prints_and_reports_warnings_only_when_there_are_some(tmp_path):
    for faults, expected in (({"refnd": {"kind": "timeout_after_commit"}}, True), (None, False)):
        events = _run(faults or {"refund": {"kind": "timeout_after_commit"}})
        lines = "".join(json.dumps(event) + "\n" for event in events)
        (tmp_path / "t.jsonl").write_text(lines, encoding="utf-8")

        done = _check(tmp_path, "duplicate_mutating_effect")

        report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
        assert done.returncode == 0, done.stdout + done.stderr
        assert ("warning: no fault was injected on 'refnd'" in done.stdout) is expected
        assert ("warnings" in report) is expected


class _CountsToolCalls:
    """A host invariant that reads tool events directly."""

    id = "one_tool_call"

    def check(self, trace, state):
        calls = [event for event in trace if event.get("kind") == "tool"]
        return Verdict(self.id, len(calls) == 1, f"{[call['status'] for call in calls]}")


def test_host_invariants_see_unanswered_calls():
    sent = {
        "kind": "tool_sent",
        "run_id": "r",
        "seq": 1,
        "tool": None,
        "status": "unknown",
        "inputs": {"tool": "pay", "arguments": {"id": "7"}},
    }
    report = evaluate_trace([sent], [_CountsToolCalls(), ToolSucceeded("pay")])
    first, second = report["results"]
    assert (first["passed"], first["evidence"]) == (True, "['unknown']")
    assert not second["passed"]
