"""``agentcrash bundle`` and ``verify`` (FR-EVD-1, 2, 3, 5)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

from agentcrash import AgentCrash, InjectedTimeout, WorkflowConfig
from agentcrash.bundle import (
    DECLARED_ONLY_STATEMENT,
    SCOPE_STATEMENT,
    BundleMismatch,
    read_archive,
    write_archive,
)
from agentcrash.cli import EXIT_CORRUPT, EXIT_OK, EXIT_USAGE, EXIT_VERDICT_FAIL, main

ROOT = Path(__file__).resolve().parents[1]
INVARIANTS = ("duplicate_mutating_effect", "required_step:charge", "exactly_once:pay")


def _write_run(folder: Path, note: str = "", declared: list[str] | None = None) -> Path:
    ac = AgentCrash(
        WorkflowConfig(project="shop", fault_injection=True, seed=3, declared_tools=declared)
    )
    ac.configure_faults({"pay": {"kind": "timeout_after_commit"}})

    @ac.tool("pay")
    def pay(order: str, memo: str = "") -> str:
        return "paid"

    with ac.run("checkout") as run, run.step("charge"), pytest.raises(InjectedTimeout):
        pay("o-1", memo=note)
    trace = folder / "trace.jsonl"
    trace.write_text(
        "".join(json.dumps(event) + "\n" for event in ac.trace(run.run_id)),
        encoding="utf-8",
        newline="\n",
    )
    return trace


def _check(folder: Path, trace: Path, *invariants: str, extra: tuple[str, ...] = ()) -> Path:
    report = folder / "report.json"
    argv = ["check", "--trace", str(trace), "--report-out", str(report), *extra]
    for invariant in invariants or INVARIANTS:
        argv += ["--invariant", invariant]
    main(argv)
    return report


def _bundle(folder: Path, trace: Path, report: Path, *extra: str) -> tuple[int, Path]:
    out = folder / "evidence.zip"
    argv = ["bundle", "--trace", str(trace), "--report", str(report), "--out", str(out)]
    return main([*argv, *extra]), out


@pytest.fixture
def made(tmp_path) -> Path:
    trace = _write_run(tmp_path)
    code, out = _bundle(tmp_path, trace, _check(tmp_path, trace))
    assert code == EXIT_OK
    return out


def _forge(path: Path, name: str, data: bytes) -> None:
    """Rewrite one member and its manifest digest, as a deliberate forger would."""
    members = read_archive(path.read_bytes())
    members[name] = data
    manifest = json.loads(members["manifest.json"])
    manifest["members"][name] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
    members["manifest.json"] = json.dumps(manifest).encode()
    path.write_bytes(write_archive(members))


def test_bundle_reads_without_the_source_tree(tmp_path, made):
    empty = tmp_path / "elsewhere"
    empty.mkdir()
    (empty / "evidence.zip").write_bytes(made.read_bytes())
    run = subprocess.run(
        [sys.executable, "-m", "agentcrash", "verify", "evidence.zip"],
        check=False,
        cwd=empty,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == EXIT_OK, run.stderr
    for text in (
        "verified: digests, hash chain and re-run verdicts match",
        "project shop, workflow checkout, recorded by sdk, seed 3",
        "pay: timeout_after_commit, fired 1 time(s)",
        "[PASS] exactly_once:pay",
        "Verdict: PASS",
        "Proven on this trace",
        "Not proven",
        DECLARED_ONLY_STATEMENT,
        SCOPE_STATEMENT,
    ):
        assert text in run.stdout, text


def test_bundle_members_and_summary(made):
    members = read_archive(made.read_bytes())
    assert set(members) == {"manifest.json", "trace.jsonl", "report.json", "summary.txt"}
    summary = members["summary.txt"].decode()
    assert SCOPE_STATEMENT in summary and DECLARED_ONLY_STATEMENT in summary
    manifest = json.loads(members["manifest.json"])
    assert manifest["schema_version"] == "bundle/v1"
    assert manifest["runs"][0]["faults"] == {"pay": {"kind": "timeout_after_commit"}}
    assert manifest["runs"][0]["seed"] == 3 and manifest["versions"]["agentcrash-core"]


def test_the_same_inputs_give_the_same_bytes(tmp_path):
    trace = _write_run(tmp_path)
    report = _check(tmp_path, trace)
    _, out = _bundle(tmp_path, trace, report)
    first = out.read_bytes()
    _, out = _bundle(tmp_path, trace, report)
    assert out.read_bytes() == first


def _flipped(data: bytes, offset: int, bit: int) -> bytes:
    changed = bytearray(data)
    changed[offset] ^= bit
    return bytes(changed)


@pytest.mark.parametrize("bit", [0x01, 0x80])
def test_every_single_byte_change_is_refused(made, bit):
    """``read_archive`` is the first thing ``verify`` does; every byte goes through it."""
    original = made.read_bytes()
    survivors = []
    for offset in range(len(original)):
        try:
            read_archive(_flipped(original, offset, bit))
        except BundleMismatch:
            continue
        survivors.append(offset)
    assert survivors == []


def test_verify_exits_3_on_a_changed_byte(tmp_path, made, capsys):
    original = made.read_bytes()
    target = tmp_path / "tampered.zip"
    for offset in range(0, len(original), max(1, len(original) // 40)):
        target.write_bytes(_flipped(original, offset, 0x01))
        assert main(["verify", str(target)]) == EXIT_CORRUPT, offset
    capsys.readouterr()


@pytest.mark.parametrize(
    "name,old,new",
    [
        ("trace.jsonl", b'"order": "o-1"', b'"order": "o-2"'),
        ("trace.jsonl", b'{"', b'{ "'),
        ("summary.txt", b"Verdict: PASS", b"Verdict: FAIL"),
    ],
)
def test_an_edited_member_fails_on_its_digest(made, capsys, name, old, new):
    members = read_archive(made.read_bytes())
    assert old in members[name]
    members[name] = members[name].replace(old, new, 1)
    made.write_bytes(write_archive(members))
    assert main(["verify", str(made)]) == EXIT_CORRUPT
    assert f"member {name!r} does not match its digest" in capsys.readouterr().err


def test_a_rewritten_trace_breaks_the_chain(made, capsys):
    trace = read_archive(made.read_bytes())["trace.jsonl"]
    _forge(made, "trace.jsonl", trace.replace(b'"order": "o-1"', b'"order": "o-2"'))
    assert main(["verify", str(made)]) == EXIT_CORRUPT
    assert "chain broken" in capsys.readouterr().err


def test_a_rewritten_verdict_is_caught_by_the_rerun(made, capsys):
    report = json.loads(read_archive(made.read_bytes())["report.json"])
    report["results"][2]["passed"] = False
    report["verdict"] = "FAIL"
    _forge(made, "report.json", json.dumps(report).encode())
    assert main(["verify", str(made)]) == EXIT_CORRUPT
    assert "exactly_once:pay (stored FAIL, re-run PASS)" in capsys.readouterr().err


def test_an_unexpected_member_is_rejected(made, capsys):
    members = read_archive(made.read_bytes())
    members["../evil.txt"] = b"x"
    made.write_bytes(write_archive(members))
    assert main(["verify", str(made)]) == EXIT_CORRUPT
    assert "unexpected or repeated member" in capsys.readouterr().err
    assert not (made.parent.parent / "evil.txt").exists()


@pytest.mark.parametrize("content", [b"", b"not a zip"])
def test_a_file_that_is_not_a_bundle(tmp_path, content):
    path = tmp_path / "x.zip"
    path.write_bytes(content)
    assert main(["verify", str(path)]) == EXIT_CORRUPT


def test_a_missing_bundle_exits_2(tmp_path):
    assert main(["verify", str(tmp_path / "absent.zip")]) == EXIT_USAGE


def test_declared_tools_that_never_ran_are_listed_with_their_source(tmp_path, capsys):
    trace = _write_run(tmp_path, declared=["pay", "crm.update"])
    report = _check(tmp_path, trace, *INVARIANTS, "tool_succeeded:ledger.post")
    rules = tmp_path / "rules.yaml"
    rules.write_text(
        "schema_version: rules/v1\n"
        "faults:\n  mail.send: {kind: rate_limit}\n"
        "tools:\n  - {name: kb.read, mutating: false}\n"
        "declared_tools: [audit.log]\n",
        encoding="utf-8",
    )
    code, out = _bundle(tmp_path, trace, report, "--rules", str(rules))
    assert code == EXIT_OK
    capsys.readouterr()
    assert main(["verify", str(out), "--format", "json"]) == EXIT_OK
    found = json.loads(capsys.readouterr().out)
    assert {item["tool"]: item["declared_by"] for item in found["unexercised"]} == {
        "crm.update": ["the run's declared tool list"],
        "ledger.post": ["invariant tool_succeeded:ledger.post"],
        "mail.send": ["rules file fault"],
        "kb.read": ["rules file tool rule"],
        "audit.log": ["rules file declared_tools"],
    }
    assert found["verdict"] == "FAIL"  # tool_succeeded:ledger.post never ran


def test_a_failing_verdict_still_verifies(tmp_path, capsys):
    trace = _write_run(tmp_path)
    code, out = _bundle(tmp_path, trace, _check(tmp_path, trace, "tool_succeeded:refund"))
    assert code == EXIT_OK
    assert main(["verify", str(out)]) == EXIT_OK
    assert "[FAIL] tool_succeeded:refund" in capsys.readouterr().out


def test_a_report_for_another_trace_is_refused(tmp_path, capsys):
    report = _check(tmp_path, _write_run(tmp_path))
    other = tmp_path / "other"
    other.mkdir()
    code, out = _bundle(tmp_path, _write_run(other), report)
    assert code == EXIT_CORRUPT and not out.exists()
    assert "about another trace" in capsys.readouterr().err


def test_a_fuzz_report_is_refused(tmp_path, capsys):
    trace = _write_run(tmp_path)
    # A simulated concurrent_update loses the rival write, so the fuzz run fails.
    report = _check(tmp_path, trace, "no_lost_update", extra=("--fuzz",))
    assert json.loads(report.read_text(encoding="utf-8"))["fuzz"] is True
    code, out = _bundle(tmp_path, trace, report)
    assert code == EXIT_USAGE and not out.exists()
    assert "simulated" in capsys.readouterr().err


def test_raw_pii_is_refused_unless_allowed(tmp_path, capsys):
    trace = _write_run(tmp_path)
    report = _check(tmp_path, trace)
    policy = tmp_path / "policy.yaml"
    policy.write_text("owner: jane@corp.example\n", encoding="utf-8")
    code, out = _bundle(tmp_path, trace, report, "--policy", str(policy))
    assert code == EXIT_VERDICT_FAIL and not out.exists()
    err = capsys.readouterr().err
    assert "E_PII_LEAK" in err and "jane@corp.example" not in err
    assert _bundle(tmp_path, trace, report, "--policy", str(policy), "--allow-pii")[0] == EXIT_OK


def test_state_is_needed_again_for_the_rerun(tmp_path, capsys):
    trace = _write_run(tmp_path)
    state = tmp_path / "state.json"
    state.write_text('{"record_versions": []}', encoding="utf-8")
    report = _check(tmp_path, trace, "no_lost_update", extra=("--state", str(state)))
    code, out = _bundle(tmp_path, trace, report, "--state", str(state))
    assert code == EXIT_OK and "state.json" in read_archive(out.read_bytes())


PLUGIN = """
from agentcrash.verifiers import Verdict, register_verifier

class Always:
    id = "always_true"

    def check(self, trace, state):
        return Verdict(self.id, True, "ok\\n[PASS] a forged line")

register_verifier(Always())
"""


def test_plugin_invariants_need_the_plugin_named_again(tmp_path, monkeypatch):
    (tmp_path / "bundle_plugin.py").write_text(PLUGIN, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    trace = _write_run(tmp_path)

    def cli(*args: str) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, "-m", "agentcrash", *args]
        return subprocess.run(
            command, check=False, cwd=tmp_path, capture_output=True, text=True, timeout=60
        )

    plugin = ("--plugin", "bundle_plugin")
    assert (
        cli(
            "check",
            "--trace",
            str(trace),
            "--invariant",
            "always_true",
            "--report-out",
            "r.json",
            *plugin,
        ).returncode
        == 0
    )
    made = cli("bundle", "--trace", str(trace), "--report", "r.json", "--out", "e.zip", *plugin)
    assert made.returncode == EXIT_OK, made.stderr
    refused = cli("verify", "e.zip")
    assert refused.returncode == EXIT_USAGE and "--plugin bundle_plugin" in refused.stderr
    verified = cli("verify", "e.zip", *plugin)
    assert verified.returncode == EXIT_OK, verified.stderr
    assert "always_true: no claims block supplied" in verified.stdout
    # A plugin's evidence cannot add a line to the summary.
    assert not any(line.startswith("[PASS] a forged") for line in verified.stdout.splitlines())


def test_readme_states_both_fixed_sentences():
    readme = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split())
    assert SCOPE_STATEMENT in readme and DECLARED_ONLY_STATEMENT in readme
