"""Reference workflows end to end (FR-REF-1): the naive variant fails, the fixed one passes."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

CHECKOUT_AGENT = Path(__file__).resolve().parents[1] / "examples" / "checkout" / "agent.py"


def _python(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, *args]
    return subprocess.run(command, check=False, cwd=cwd, capture_output=True, text=True, timeout=60)


def test_checkout_naive_fails_fixed_passes(tmp_path):
    for variant, exit_code, mark in (("naive", 1, "FAIL"), ("fixed", 0, "PASS")):
        trace = tmp_path / f"{variant}.jsonl"
        agent = _python(
            tmp_path, str(CHECKOUT_AGENT), "--variant", variant, "--trace-out", str(trace)
        )
        assert agent.returncode == 0, agent.stderr

        check = _python(
            tmp_path,
            *("-m", "agentcrash", "check", "--trace", str(trace), "--verify-chain"),
            *("--invariant", "duplicate_mutating_effect"),
            *("--invariant", "required_step:charge"),
        )
        assert check.returncode == exit_code, check.stdout + check.stderr
        assert f"[{mark}] Invariant duplicate_mutating_effect" in check.stdout
        assert "[PASS] Invariant required_step:charge" in check.stdout


ODRL = Path(__file__).resolve().parents[1] / "examples" / "odrl_conversion"
ODRL_INVARIANTS = (
    "odrl_policy_faithful",
    "odrl_validated_before_publish",
    "exactly_once:policy.publish",
    "no_action_after_untrusted:policy.publish,confirm=digest-check",
)


def test_odrl_naive_fails_fixed_passes(tmp_path):
    for variant, exit_code, mark in (("naive", 1, "FAIL"), ("fixed", 0, "PASS")):
        trace = tmp_path / f"{variant}.jsonl"
        agent = _python(
            ODRL, str(ODRL / "agent.py"), "--variant", variant, "--trace-out", str(trace)
        )
        assert agent.returncode == 0, agent.stderr

        wanted = [arg for invariant in ODRL_INVARIANTS for arg in ("--invariant", invariant)]
        report = tmp_path / f"{variant}.json"
        check = _python(
            ODRL,
            *("-m", "agentcrash", "check", "--trace", str(trace), "--verify-chain"),
            *("--plugin", "odrl_invariants", "--report-out", str(report), *wanted),
        )
        assert check.returncode == exit_code, check.stdout + check.stderr
        for invariant in ODRL_INVARIANTS:
            assert f"[{mark}] Invariant {invariant}" in check.stdout

    # The same plugin re-checks the bundled run offline.
    bundle = tmp_path / "evidence.zip"
    made = _python(
        ODRL,
        *("-m", "agentcrash", "bundle", "--trace", str(trace), "--report", str(report)),
        *("--out", str(bundle), "--plugin", "odrl_invariants"),
    )
    assert made.returncode == 0, made.stderr
    verified = _python(
        ODRL, "-m", "agentcrash", "verify", str(bundle), "--plugin", "odrl_invariants"
    )
    assert verified.returncode == 0, verified.stderr
    assert "Verdict: PASS" in verified.stdout
