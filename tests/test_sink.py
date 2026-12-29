"""The JSONL trace sink: file order is ``seq`` order, and a partial file still verifies."""

import dataclasses
import datetime
import json
import subprocess
import sys
import threading

from agentcrash import AgentCrash, WorkflowConfig, verify_sdk_chain
from agentcrash._sink import JsonlSink
from agentcrash.verifiers import run_verifiers, tool_results

CRASHING_HOST = """
import os, sys
from agentcrash import AgentCrash, WorkflowConfig
from agentcrash._sink import JsonlSink

ac = AgentCrash(WorkflowConfig(project="p"))
ac.sink = JsonlSink(sys.argv[1])
with ac.run("wf") as run, run.step("s") as step:
    step.record_tool("t", inputs={"n": 1}, outputs={"ok": True})
    os._exit(3)  # no run_end, no close, no interpreter shutdown
"""


def _lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _sdk(path):
    ac = AgentCrash(WorkflowConfig(project="p"))
    ac.sink = JsonlSink(path)
    return ac


def test_sink_is_an_instance_attribute_off_by_default():
    assert AgentCrash(WorkflowConfig()).sink is None
    assert "sink" not in {f.name for f in dataclasses.fields(WorkflowConfig)}


def test_each_event_is_one_canonical_line_on_disk_at_once(tmp_path):
    path = tmp_path / "t.jsonl"
    ac = _sdk(path)
    with ac.run("wf") as run:
        for seen, event in enumerate(_lines(path), start=1):
            assert event["seq"] == seen == 1
        with run.step("s") as step:
            step.record_tool("t", inputs={"b": 2, "a": 1})
            assert [e["kind"] for e in _lines(path)] == ["run_start", "step_start", "tool"]
    ac.sink.close()

    assert _lines(path) == ac.trace(run.run_id)
    for line in path.read_text(encoding="utf-8").splitlines():
        assert line == json.dumps(json.loads(line), sort_keys=True, separators=(",", ":"))


def test_partial_file_from_a_crashed_host_verifies(tmp_path):
    path = tmp_path / "crash.jsonl"
    command = [sys.executable, "-c", CRASHING_HOST, str(path)]
    done = subprocess.run(command, check=False, timeout=120)
    assert done.returncode == 3
    events = _lines(path)
    assert [e["kind"] for e in events] == ["run_start", "step_start", "tool"]
    assert verify_sdk_chain(events)["ok"]


def test_file_order_is_seq_order_under_threads(tmp_path):
    path = tmp_path / "t.jsonl"
    ac = _sdk(path)
    with ac.run("wf") as run:

        def work(n):
            with run.step(f"s{n}") as step:
                for i in range(25):
                    step.record_tool("t", inputs={"i": i})

        threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    ac.sink.close()
    events = _lines(path)
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert verify_sdk_chain(events)["ok"]


def test_non_json_values_are_written_as_text_and_still_verify(tmp_path):
    path = tmp_path / "t.jsonl"
    ac = _sdk(path)
    with ac.run("wf") as run, run.step("s") as step:
        step.record_tool("t", outputs={"when": datetime.date(2026, 1, 1), "pair": (1, 2)})
    ac.sink.close()
    events = _lines(path)
    assert events[2]["outputs"] == {"when": "2026-01-01", "pair": [1, 2]}
    assert verify_sdk_chain(events)["ok"]
    assert verify_sdk_chain(ac.trace(run.run_id))["ok"]


def test_sink_errors_never_reach_the_host(tmp_path, capsys):
    class Broken:
        def write(self, event):
            raise OSError("disk full")

    closed = JsonlSink(tmp_path / "closed.jsonl")
    closed.close()
    for sink in (Broken(), closed):
        ac = AgentCrash(WorkflowConfig(project="p"))
        ac.sink = sink
        with ac.run("wf") as run, run.step("s") as step:
            step.record_tool("t")
        assert len(ac.trace(run.run_id)) == 5
        assert verify_sdk_chain(ac.trace(run.run_id))["ok"]
        assert capsys.readouterr().err.count("trace sink") == 1


def test_close_is_idempotent_and_disabled_sdk_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTCRASH_DISABLED", "1")
    path = tmp_path / "t.jsonl"
    ac = _sdk(path)
    with ac.run("wf") as run, run.step("s") as step:
        step.record_tool("t")
    ac.sink.close()
    ac.sink.close()
    assert path.read_text(encoding="utf-8") == ""


def test_raw_tool_values_do_not_break_the_verifiers(tmp_path):
    """Regression: ``tool_results`` raised ``AttributeError`` on non-dict inputs/outputs."""
    path = tmp_path / "t.jsonl"
    ac = _sdk(path)
    text = ac.tool("key_value_store")(lambda key: "done")
    rows = ac.tool("rows")(lambda: [1, 2])
    count = ac.tool("count")(lambda: 7)
    with ac.run("wf") as run, run.step("s") as step:
        text("a"), rows(), count()
        step.record_tool("raw", inputs=["op"], outputs="ok")
    ac.sink.close()

    events = _lines(path)
    assert [(c["tool"], c["op"], c["expected_version"]) for c in tool_results(events)] == [
        ("key_value_store", None, None),
        ("rows", None, None),
        ("count", None, None),
        ("raw", None, None),
    ]
    report = run_verifiers(events, {}, ["fresh_write_only"])
    assert report["verdict"] == "FAIL", "a write with no version proof is still judged"
