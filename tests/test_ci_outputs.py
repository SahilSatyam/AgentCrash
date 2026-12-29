"""JUnit XML and baseline gating (FR-CI-1, FR-CI-2)."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from agentcrash import AgentCrash, WorkflowConfig
from agentcrash.cli import EXIT_CORRUPT, EXIT_OK, EXIT_USAGE, EXIT_VERDICT_FAIL, main
from agentcrash.junit import junit_xml

GOLDEN = Path(__file__).resolve().parent / "golden" / "check.junit.xml"
REPORT = {
    "api_version": "v1",
    "run_id": "run_0001",
    "verdict": "FAIL",
    "results": [
        {"id": "required_step:charge", "passed": True, "evidence": "step 'charge' present"},
        {
            "id": "duplicate_mutating_effect",
            "passed": False,
            "evidence": "duplicate effect(s): <pay> & \x00 more",
        },
    ],
    "warnings": ["note: this trace holds 2 runs"],
}


def test_junit_matches_golden():
    assert junit_xml(REPORT, "checkout") == GOLDEN.read_text(encoding="utf-8")


@pytest.fixture
def run(tmp_path):
    """``run(*args, order=...)`` checks a trace with ``order`` charges; returns the code."""

    def _run(*args: str, charges: int = 2) -> int:
        ac = AgentCrash(WorkflowConfig(project="p"))
        with ac.run("checkout") as context, context.step("charge") as step:
            for _ in range(charges):
                step.record_tool("pay", inputs={"order": "o-1"}, outputs={})
        trace = tmp_path / "t.jsonl"
        trace.write_text(
            "".join(json.dumps(event) + "\n" for event in ac.trace(context.run_id)),
            encoding="utf-8",
        )
        argv = ["check", "--trace", str(trace), "--report-out", str(tmp_path / "report.json")]
        argv += ["--invariant", "duplicate_mutating_effect"]
        argv += ["--invariant", "required_step:charge"]
        return main([*argv, *args])

    return _run


def test_check_writes_junit_that_parses(tmp_path, run):
    out = tmp_path / "out" / "results.xml"
    assert run("--junit-out", str(out)) == EXIT_VERDICT_FAIL
    suite = ET.parse(out).getroot().find("testsuite")
    assert (suite.get("tests"), suite.get("failures"), suite.get("errors")) == ("2", "1", "0")
    cases = {case.get("name"): case for case in suite.findall("testcase")}
    assert cases["duplicate_mutating_effect"].find("failure") is not None
    assert cases["required_step:charge"].find("failure") is None
    assert cases["required_step:charge"].get("classname") == "agentcrash.checkout"


@pytest.mark.parametrize(
    "extra,code,error",
    [
        (["--invariant", "no_such_invariant"], EXIT_USAGE, "E_CONFIG"),
        (["--invariant", "no_lost_update", "--state", "absent.json"], EXIT_USAGE, "E_CONFIG"),
    ],
)
def test_junit_shows_a_harness_error(tmp_path, run, extra, code, error):
    out = tmp_path / "results.xml"
    assert run("--junit-out", str(out), *extra) == code
    assert ET.parse(out).getroot().find("testsuite/testcase/error").get("type") == error


def _baseline(tmp_path, **passed: bool) -> str:
    path = tmp_path / "baseline.json"
    rows = [{"id": name.replace("__", ":"), "passed": ok} for name, ok in passed.items()]
    path.write_text(json.dumps({"results": rows, "verdict": "FAIL"}), encoding="utf-8")
    return str(path)


def test_a_known_failure_passes_the_ratchet_but_still_says_fail(tmp_path, run, capsys):
    base = _baseline(tmp_path, duplicate_mutating_effect=False, required_step__charge=True)
    assert run("--baseline", base) == EXIT_VERDICT_FAIL  # no flag: the usual exit code
    assert run("--baseline", base, "--fail-on-regression") == EXIT_OK
    assert "verdict=FAIL" in capsys.readouterr().out


@pytest.mark.parametrize(
    "passed,message",
    [
        ({"duplicate_mutating_effect": True, "required_step__charge": True}, "1 regression(s)"),
        ({"required_step__charge": True}, "1 new failure(s)"),
    ],
)
def test_a_regression_or_new_failure_exits_1(tmp_path, run, capsys, passed, message):
    assert (
        run("--baseline", _baseline(tmp_path, **passed), "--fail-on-regression")
        == EXIT_VERDICT_FAIL
    )
    assert message in capsys.readouterr().out


def test_fixes_and_dropped_invariants_are_named(tmp_path, run, capsys):
    base = _baseline(tmp_path, duplicate_mutating_effect=False, no_lost_update=True)
    assert run("--baseline", base, "--fail-on-regression", charges=1) == EXIT_OK
    out = capsys.readouterr().out
    assert "1 fixed: duplicate_mutating_effect" in out
    assert "not checked now: no_lost_update" in out
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert report["comparison"]["fixes"] == ["duplicate_mutating_effect"]


def test_baseline_may_be_the_report_path(tmp_path, run):
    assert run(charges=1) == EXIT_OK
    report = str(tmp_path / "report.json")
    assert run("--baseline", report, "--fail-on-regression") == EXIT_VERDICT_FAIL


@pytest.mark.parametrize(
    "content,code",
    [(None, EXIT_USAGE), ("{", EXIT_CORRUPT), ('{"results": [{"id": 1}]}', EXIT_CORRUPT)],
)
def test_unusable_baselines(tmp_path, run, content, code):
    path = tmp_path / "base.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    assert run("--baseline", str(path), "--fail-on-regression") == code


def test_flag_misuse_exits_2(tmp_path, run):
    assert run("--fail-on-regression") == EXIT_USAGE
    assert run("--baseline", _baseline(tmp_path), "--fuzz") == EXIT_USAGE


def test_report_without_a_baseline_keeps_its_shape(tmp_path, run):
    run(charges=1)
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert set(report) == {"api_version", "results", "run_id", "verdict", "warnings"}
