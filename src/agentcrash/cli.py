"""AgentCrash core command-line entry point.

``check`` verifies registry invariants against an SDK-schema JSONL trace;
``bundle`` packs a checked run into one archive and ``verify`` re-checks it offline;
``serve`` runs the loopback control plane (Lab + ``/v1`` API);
``mcp-proxy`` records a stdio MCP server's tool calls and injects faults;
``intercept`` runs a Python child with its HTTP calls recorded.

Host-owned commands (``run`` / ``diagnose`` / ``replay``) live in the
host's own CLI and reuse the shared helpers below (exit codes, :class:`ConfigError`,
``resolve_scenario`` / ``resolve_policy`` / ``load_yaml`` /
``validate_run_inputs``). Core never imports host or domain stacks.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

from agentcrash import __version__
from agentcrash.evaluate import compare_reports, trace_warnings
from agentcrash.injector import FaultSchedule, UnknownFaultError
from agentcrash.verifiers import (
    TraceCorruptError,
    UnknownVerifierError,
    VerifierError,
    load_state_snapshot,
    load_trace_events,
    run_verifiers,
)

EXIT_OK = 0
EXIT_VERDICT_FAIL = 1
EXIT_USAGE = 2
EXIT_CORRUPT = 3
EXIT_POLICY_REJECTED = 4
EXIT_RUNABORTED = 5


class ConfigError(ValueError):
    """Bad flags, missing files, or invalid scenario/policy (E_CONFIG/E_SCHEMA)."""


def resolve_scenario(ref: str) -> Path:
    """Resolve a scenario id or path to its scenario.yaml file."""
    direct = Path(ref)
    if direct.is_file():
        return direct
    candidates = [
        Path("scenarios") / ref / "scenario.yaml",
        Path("scenarios") / f"{ref}.yaml",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise ConfigError(
        f"unknown --scenario {ref!r}: tried {direct}, " + ", ".join(str(c) for c in candidates)
    )


def resolve_policy(ref: str | None, scenario_path: Path, scenario: dict[str, Any]) -> Path:
    """Resolve the policy override, the scenario default, or fail."""
    raw = ref or str(scenario.get("policy", ""))
    if not raw:
        raise ConfigError("no policy: pass --policy or set scenario 'policy'")
    direct = Path(raw)
    if direct.is_file():
        return direct
    sibling = scenario_path.parent / raw
    if sibling.is_file():
        return sibling
    raise ConfigError(f"policy file not found: {raw!r}")


def load_yaml(path: Path) -> tuple[dict[str, Any], str]:
    """Parse a YAML mapping file; return (data, raw text)."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"malformed YAML in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a YAML mapping")
    return data, text


def validate_run_inputs(scenario: dict[str, Any], policy: dict[str, Any]) -> tuple[int, int]:
    """Light structural validation; returns (seed, max_steps)."""
    for key in ("scenario", "task", "tools", "policy"):
        if key not in scenario:
            raise ConfigError(f"scenario is missing required key {key!r}")
    if not isinstance(scenario["tools"], list) or not scenario["tools"]:
        raise ConfigError("scenario 'tools' must be a non-empty list")
    if policy.get("schema_version") != "policy/v1":
        raise ConfigError(
            f"policy schema_version must be 'policy/v1' (got {policy.get('schema_version')!r})"
        )
    try:
        FaultSchedule.from_scenario(scenario)
    except UnknownFaultError as exc:
        raise ConfigError(str(exc)) from exc
    seed = scenario.get("seed", 42)
    max_steps = scenario.get("max_steps", 12)
    if type(seed) is not int or type(max_steps) is not int:
        raise ConfigError("scenario 'seed' and 'max_steps' must be integers")
    return seed, max_steps


def register_builtin_invariants(requested: list[str]) -> None:
    """Register the core invariants so ``check`` works without plugins.

    ``duplicate_mutating_effect``, ``no_lost_update``, ``fresh_write_only`` and the
    parametric ids ``required_step:<name>``, ``tool_succeeded:<tool>``,
    ``exactly_once:<tool>[,key=<json-pointer>]``,
    ``bounded_retries:<tool>,n=<N>[,key=<json-pointer>]``,
    ``no_action_after_untrusted:<tool>[,<tool>...][,confirm=<name>]`` and
    ``fresh_write_only:<tool>[,<tool>...]``. Plugins imported afterwards may
    override any built-in id.

    Raises :exc:`ConfigError` for a built-in id with malformed arguments.
    """
    from agentcrash.invariants import builtin_invariant
    from agentcrash.verifiers import register_verifier

    for invariant_id in ("duplicate_mutating_effect", "fresh_write_only", "no_lost_update"):
        register_verifier(builtin_invariant(invariant_id))
    for invariant_id in requested:
        try:
            verifier = builtin_invariant(invariant_id)
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
        if verifier is not None:
            register_verifier(verifier)


def verify_trace_chain(
    trace_path: Path,
    events: list[dict[str, Any]],
    signing_key: str | bytes | None = None,
) -> dict[str, Any]:
    """Verify the hash chain of an SDK trace or a ``TraceWriter`` file.

    An SDK trace may hold several runs (``mcp-proxy`` appends one per start);
    each run's chain is verified on its own.
    """
    if all("seq" in event and "kind" in event for event in events):
        from agentcrash.sdk import verify_sdk_chain

        runs: dict[str, list[dict[str, Any]]] = {}
        for event in events:
            runs.setdefault(repr(event.get("run_id")), []).append(event)
        for run_events in runs.values():
            chain = verify_sdk_chain(run_events, signing_key=signing_key)
            if not chain["ok"]:
                return chain
        return {"ok": True, "first_bad": None, "reason": None, "events": len(events)}
    from agentcrash.tracer import verify_chain

    return verify_chain(str(trace_path), signing_key=signing_key)


def _load_baseline(path: str) -> dict[str, Any]:
    """Read an earlier report; :exc:`TraceCorruptError` if it is not one."""
    try:
        report = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError) as exc:
        raise TraceCorruptError(f"cannot read baseline {path}: {exc}") from exc
    rows = report.get("results") if isinstance(report, dict) else None
    if not isinstance(rows, list) or not all(
        isinstance(row, dict)
        and isinstance(row.get("id"), str)
        and isinstance(row.get("passed"), bool)
        for row in rows
    ):
        raise TraceCorruptError(f"baseline {path} is not a check report")
    return report


def _import_plugin(name: str) -> None:
    """Import a ``--plugin``, also looking in the working directory, as ``python -m`` does.

    Appended, so an installed package always wins over a local file of its name.
    """
    here = str(Path.cwd())
    if here not in sys.path and "" not in sys.path:
        sys.path.append(here)
    __import__(name)


def cmd_check(argv: list[str]) -> int:
    """Execute ``agentcrash check`` (exit 0 PASS, 1 VERDICT_FAIL, 3 corrupt).

    Verifies registry invariants against an SDK-schema JSONL trace.
    Invariant ids come from ``--invariant`` (repeatable, at least one);
    hosts pass their own ids explicitly instead of via scenario files.
    """
    parser = argparse.ArgumentParser(prog="agentcrash check")
    parser.add_argument("--trace", required=True)
    parser.add_argument("--invariant", action="append", default=[])
    parser.add_argument(
        "--plugin",
        action="append",
        default=[],
        help="dotted module to import before judging (registers host "
        "invariants, e.g. my_agent.invariants); repeatable",
    )
    parser.add_argument("--state", default=None)
    parser.add_argument("--report-out", default=None)
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument(
        "--verify-chain",
        action="store_true",
        help="verify the trace's hash chain (SDK run or TraceWriter file) "
        "before judging; a broken chain exits 3",
    )
    parser.add_argument(
        "--signing-key",
        default=None,
        help="HMAC-SHA256 key to verify signed trace chains",
    )
    parser.add_argument(
        "--fuzz",
        action="store_true",
        help="fuzz fault schedules against the trace to discover invariant violations",
    )
    parser.add_argument(
        "--max-cases",
        type=int,
        default=20,
        help="maximum number of fault schedule combinations to fuzz (default: 20)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="random seed for schedule fuzzing (default: 42)",
    )
    parser.add_argument(
        "--scan-pii",
        action="store_true",
        help="scan the raw trace + state files for leaked emails/card-like "
        "runs (redaction placeholders exempt); exit non-zero on any hit",
    )
    parser.add_argument(
        "--junit-out", default=None, help="also write a JUnit XML report to this path"
    )
    parser.add_argument(
        "--baseline", default=None, help="an earlier JSON report to compare the verdicts with"
    )
    parser.add_argument(
        "--fail-on-regression",
        action="store_true",
        help="with --baseline, exit 1 only for invariants that passed there or are new",
    )
    args = parser.parse_args(argv)
    as_json = args.format == "json"
    workflow = "check"

    def write_junit(text: str) -> None:
        target = Path(args.junit_out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")

    def fail(code: str, hint: str, exit_code: int) -> int:
        if args.junit_out:
            from agentcrash.junit import junit_error_xml

            write_junit(junit_error_xml(code, hint))
        if as_json:
            print(
                json.dumps(
                    {"api_version": "v1", "code": code, "exit": exit_code, "hint": hint},
                    sort_keys=True,
                )
            )
        else:
            print(f"agentcrash check: {code}: {hint}", file=sys.stderr)
        return exit_code

    def emit(text: str) -> None:
        print(text, file=sys.stderr if as_json else sys.stdout)

    if not args.invariant:
        return fail(
            "E_CONFIG",
            "no invariants: pass at least one --invariant <id>",
            EXIT_USAGE,
        )
    if args.fail_on_regression and not args.baseline:
        return fail("E_CONFIG", "--fail-on-regression needs --baseline", EXIT_USAGE)
    if args.fuzz and args.baseline:
        return fail(
            "E_CONFIG",
            "--baseline compares recorded verdicts; it cannot be combined with --fuzz",
            EXIT_USAGE,
        )
    try:
        register_builtin_invariants(args.invariant)
    except ConfigError as exc:
        return fail("E_CONFIG", str(exc), EXIT_USAGE)
    for plugin in args.plugin:
        try:
            _import_plugin(plugin)
        except ImportError as exc:
            return fail("E_CONFIG", f"cannot import --plugin {plugin!r}: {exc}", EXIT_USAGE)
    baseline: dict[str, Any] | None = None
    if args.baseline:  # read first: --report-out may name the same file
        if not Path(args.baseline).is_file():
            return fail("E_CONFIG", f"baseline file not found: {args.baseline!r}", EXIT_USAGE)
        try:
            baseline = _load_baseline(args.baseline)
        except TraceCorruptError as exc:
            return fail("E_TRACE_CORRUPT", str(exc), EXIT_CORRUPT)
    trace_path = Path(args.trace)
    if not trace_path.is_file():
        return fail("E_CONFIG", f"trace file not found: {args.trace!r}", EXIT_USAGE)
    try:
        events = load_trace_events(str(trace_path))
    except TraceCorruptError as exc:
        emit(f"trace {trace_path} is corrupt: {exc}")
        return fail("E_TRACE_CORRUPT", str(exc), EXIT_CORRUPT)

    if args.verify_chain or args.signing_key:
        chain = verify_trace_chain(trace_path, events, signing_key=args.signing_key)
        if not chain["ok"]:
            emit(f"trace {trace_path} chain broken at {chain['first_bad']}: {chain['reason']}")
            return fail(
                "E_TRACE_CORRUPT",
                f"chain broken at {chain['first_bad']}: {chain['reason']}",
                EXIT_CORRUPT,
            )
        emit(f"chain: ok ({trace_path})")

    state: dict[str, Any] = {}
    state_ref = args.state
    if state_ref:
        if not Path(state_ref).is_file():
            return fail("E_CONFIG", f"state file not found: {state_ref!r}", EXIT_USAGE)
        try:
            state = load_state_snapshot(state_ref)
        except TraceCorruptError as exc:
            emit(f"state {state_ref} is corrupt: {exc}")
            return fail("E_TRACE_CORRUPT", str(exc), EXIT_CORRUPT)

    try:
        outcome = run_verifiers(events, state, args.invariant)
    except UnknownVerifierError as exc:
        return fail("E_CONFIG", str(exc), EXIT_USAGE)
    except VerifierError as exc:
        emit(f"trace {trace_path} cannot be judged: {exc}")
        return fail("E_TRACE_CORRUPT", str(exc), EXIT_CORRUPT)

    run_id = str(events[0].get("run_id", "core-check")) if events else "core-check"
    workflow = str(events[0].get("workflow") or events[0].get("scenario") or "check")
    report = {
        "api_version": "v1",
        "results": outcome["results"],
        "run_id": run_id,
        "verdict": outcome["verdict"],
    }
    warnings = trace_warnings(events)
    if warnings:  # absent otherwise, so a clean report keeps its bytes
        report["warnings"] = warnings
    comparison = None
    if baseline is not None:
        comparison = report["comparison"] = compare_reports(baseline, report)
    report_out = args.report_out or str(Path("reports") / f"{run_id}.verdict.json")

    def write_report(body: dict[str, Any]) -> None:
        Path(report_out).parent.mkdir(parents=True, exist_ok=True)
        Path(report_out).write_text(
            json.dumps(body, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )

    write_report(report)

    def show_results(body: dict[str, Any]) -> None:
        for row in body["results"]:
            mark = "PASS" if row["passed"] else "FAIL"
            verb = "satisfied" if row["passed"] else "violated!"
            emit(f"[{mark}] Invariant {row['id']} {verb} ({row['evidence']})")

    hits = []
    if args.scan_pii:
        from agentcrash.scan_pii import format_hits, scan_files

        targets = [str(trace_path)] + ([state_ref] if state_ref else [])
        hits = scan_files(targets)
        if not hits:
            emit(f"PII scan: clean ({', '.join(targets)})")
    if hits:
        show_results(report)
        emit(f"PII scan: {len(hits)} raw-PII hit(s) in trace/state:")
        emit(format_hits(hits))
        return fail(
            "E_PII_LEAK",
            f"{len(hits)} raw-PII hit(s); see locations above",
            EXIT_VERDICT_FAIL,
        )

    if args.fuzz:
        from agentcrash.evaluate import fuzz_and_shrink, simulate_trace_faults
        from agentcrash.verifiers import get_verifier

        invariants = [get_verifier(inv_id) for inv_id in args.invariant]
        boundaries = sorted({e.get("tool") for e in events if e.get("tool")})
        if not boundaries:
            boundaries = sorted({e.get("step") for e in events if e.get("step")})

        def runner_fn(
            sched: dict[str, dict[str, Any]],
        ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
            return simulate_trace_faults(events, sched)

        fuzz_res = fuzz_and_shrink(
            runner_fn,
            invariants,
            boundaries=boundaries,
            seed=args.seed,
            max_cases=args.max_cases,
        )
        if fuzz_res["failed"]:
            emit(
                f"fuzz: invariant failure found at seed {args.seed} (case {fuzz_res['cases_tested']})"
            )
            emit(
                f"fuzz: minimal schedule: {json.dumps(fuzz_res['minimal_schedule'], sort_keys=True)}"
            )
            fuzz_report = fuzz_res["report"]
            # ``fuzz`` marks a simulated verdict, which ``bundle`` refuses.
            fuzz_report.update(api_version="v1", fuzz=True, run_id=run_id)
            write_report(fuzz_report)
            show_results(fuzz_report)
            if args.junit_out:
                from agentcrash.junit import junit_xml

                write_junit(junit_xml(fuzz_report, workflow))
            emit(f"verdict={fuzz_report['verdict']} report={report_out}")
            if as_json:
                print(json.dumps(fuzz_report, sort_keys=True, indent=2))
            return EXIT_VERDICT_FAIL
        emit(f"fuzz: clean — {fuzz_res['cases_tested']} schedule combinations verified")

    if args.junit_out:
        from agentcrash.junit import junit_xml

        write_junit(junit_xml(report, workflow))
    show_results(report)
    for warning in warnings:
        emit(warning)
    emit(f"verdict={report['verdict']} report={report_out}")
    failed = report["verdict"] != "PASS"
    if comparison is not None:
        for name, label in (
            ("regressions", "regression(s)"),
            ("new_failures", "new failure(s)"),
            ("fixes", "fixed"),
            ("not_checked", "in the baseline but not checked now"),
        ):
            ids = comparison[name]
            if ids:
                emit(f"baseline: {len(ids)} {label}: {', '.join(ids)}")
        if args.fail_on_regression:
            failed = bool(comparison["regressions"] or comparison["new_failures"])
            if not failed:
                emit("baseline: no regression or new failure, so the exit code is 0")
    if as_json:
        print(json.dumps(report, sort_keys=True, indent=2))
    return EXIT_VERDICT_FAIL if failed else EXIT_OK


def cmd_bundle(argv: list[str]) -> int:
    """Execute ``agentcrash bundle`` (0 written, 1 PII, 2 usage, 3 mismatch)."""
    from agentcrash.bundle import BundleError, BundleLeak, BundleMismatch, build_bundle

    parser = argparse.ArgumentParser(
        prog="agentcrash bundle",
        description="Put a trace, its check report and what the verdict depends on into one "
        "archive that `agentcrash verify` can re-check offline.",
    )
    parser.add_argument("--trace", required=True, help="the JSONL trace that was checked")
    parser.add_argument(
        "--report", required=True, help="the JSON report `check` wrote for that trace"
    )
    parser.add_argument("--out", required=True, help="the bundle to write (.zip)")
    parser.add_argument("--state", help="the state snapshot passed to check")
    parser.add_argument("--policy", help="a policy file to carry along")
    parser.add_argument("--rules", help="the rules/v1 file of the proxy or interceptor run")
    parser.add_argument(
        "--plugin", action="append", default=[], help="module that registers host invariants"
    )
    parser.add_argument("--signing-key", help="HMAC key the trace was signed with")
    parser.add_argument(
        "--allow-pii",
        action="store_true",
        help="bundle files even though they hold email, card or token shapes",
    )
    args = parser.parse_args(argv)
    try:
        written = build_bundle(
            args.trace,
            args.report,
            args.out,
            state=args.state,
            policy=args.policy,
            rules=args.rules,
            plugins=args.plugin,
            signing_key=args.signing_key,
            allow_pii=args.allow_pii,
        )
    except (BundleError, OSError) as exc:
        code, name, hint = EXIT_USAGE, "E_CONFIG", str(exc)
    except BundleLeak as exc:
        code, name, hint = EXIT_VERDICT_FAIL, "E_PII_LEAK", str(exc)
    except BundleMismatch as exc:
        code, name, hint = EXIT_CORRUPT, "E_BUNDLE", str(exc)
    else:
        print(f"bundle: {args.out}")
        print(f"sha256: {written['sha256']}")
        print(f"verdict={written['verdict']}")
        return EXIT_OK
    print(f"agentcrash bundle: {name}: {hint}", file=sys.stderr)
    return code


def cmd_verify(argv: list[str]) -> int:
    """Execute ``agentcrash verify`` (0 it holds up, 2 usage, 3 mismatch).

    The exit code says whether the bundle holds up, not whether its verdict is PASS.
    """
    from agentcrash.bundle import BundleError, BundleMismatch, verify_bundle

    parser = argparse.ArgumentParser(
        prog="agentcrash verify",
        description="Check a bundle offline: its digests, its hash chain and every "
        "invariant, run again from the stored trace. Exit 0 means the bundle holds up; "
        "the summary states the verdict.",
    )
    parser.add_argument("bundle", help="the .zip that `agentcrash bundle` wrote")
    parser.add_argument(
        "--plugin",
        action="append",
        default=[],
        help="module that registers host invariants; only ones you name are imported",
    )
    parser.add_argument("--signing-key", help="HMAC key to check trace signatures with")
    parser.add_argument("--format", choices=("text", "json"), default="text")
    args = parser.parse_args(argv)
    try:
        found = verify_bundle(args.bundle, plugins=args.plugin, signing_key=args.signing_key)
    except (BundleError, OSError) as exc:
        code, name, hint = EXIT_USAGE, "E_CONFIG", str(exc)
    except BundleMismatch as exc:
        code, name, hint = EXIT_CORRUPT, "E_BUNDLE", str(exc)
    else:
        if args.format == "json":
            body = {"api_version": "v1", **{k: v for k, v in found.items() if k != "summary"}}
            print(json.dumps(body, sort_keys=True, indent=2))
        else:
            print("verified: digests, hash chain and re-run verdicts match")
            print(found["summary"], end="")
        return EXIT_OK
    if args.format == "json":
        print(json.dumps({"api_version": "v1", "code": name, "exit": code, "hint": hint}))
    else:
        print(f"agentcrash verify: {name}: {hint}", file=sys.stderr)
    return code


def cmd_serve(argv: list[str]) -> int:
    """Serve the AgentCrash control plane (Lab + ``/v1`` API, local only)."""
    parser = argparse.ArgumentParser(prog="agentcrash serve")
    parser.add_argument("--port", type=int, default=8901)
    parser.add_argument("--bind", default="127.0.0.1")
    args = parser.parse_args(argv)

    from agentcrash.server import serve

    server, port = serve(args.bind, args.port)
    print(f"AgentCrash control plane on http://{args.bind}:{port}/ (Lab + /v1 API)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return EXIT_OK


_MCP_PROXY_USAGE = (
    "mcp-proxy [--rules R] --trace-out T [--seed N] [--workflow W] -- <server command...>"
)


def cmd_mcp_proxy(argv: list[str]) -> int:
    """Execute ``agentcrash mcp-proxy`` (exit: the server's status, or 2 on a config error).

    stdout carries protocol messages only, so every diagnostic goes to stderr.
    """
    from agentcrash.mcp_proxy import SOURCE, ProxyConfigError, run_proxy
    from agentcrash.rules import RulesError

    split = argv.index("--") if "--" in argv else len(argv)
    options, command = argv[:split], argv[split + 1 :]
    parser = argparse.ArgumentParser(
        prog="agentcrash mcp-proxy",
        usage=f"agentcrash {_MCP_PROXY_USAGE}",
        description="Relay a stdio MCP server, record its tool calls and inject faults. "
        "Configure the MCP client to launch this command instead of the server.",
    )
    parser.add_argument("--rules", help="rules/v1 file (YAML or JSON): faults and tool settings")
    parser.add_argument(
        "--trace-out",
        required=True,
        help="JSONL trace; each proxy start appends a run, so delete it before a new test",
    )
    parser.add_argument(
        "--seed", type=int, help="seed recorded in the trace; overrides the rules file"
    )
    parser.add_argument(
        "--workflow", default=SOURCE, help=f"workflow name in the trace (default: {SOURCE})"
    )
    args, extra = parser.parse_known_args(options)

    def fail(hint: str) -> int:
        print(f"agentcrash mcp-proxy: E_CONFIG: {hint}", file=sys.stderr)
        return EXIT_USAGE

    if not command:
        return fail("no server command: put it after --")
    if extra:
        return fail(f"unrecognized arguments before --: {' '.join(extra)}")
    try:
        return run_proxy(
            command,
            args.trace_out,
            rules_path=args.rules,
            seed=args.seed,
            workflow=args.workflow,
        )
    except (RulesError, ProxyConfigError) as exc:
        return fail(str(exc))


_INTERCEPT_USAGE = (
    "intercept [--rules R] --trace-out T [--seed N] [--workflow W] "
    "[--project P] -- <python command...>"
)


def cmd_intercept(argv: list[str]) -> int:
    """Execute ``agentcrash intercept``; return the child's exit code."""
    from agentcrash.http_intercept import InterceptConfigError, run_launcher
    from agentcrash.rules import RulesError

    split = argv.index("--") if "--" in argv else len(argv)
    options, command = argv[:split], argv[split + 1 :]
    parser = argparse.ArgumentParser(
        prog="agentcrash intercept",
        usage=f"agentcrash {_INTERCEPT_USAGE}",
        description="Run a Python command with its httpx2, httpx and requests calls recorded "
        "and faulted. It needs no AgentCrash code.",
    )
    parser.add_argument("--rules", help="rules/v1 file (YAML or JSON): faults and tool mappings")
    parser.add_argument(
        "--trace-out",
        required=True,
        help="JSONL trace to write; an existing file is overwritten, and each Python "
        "process the command starts adds its own run",
    )
    parser.add_argument(
        "--seed", type=int, help="seed recorded in the trace; overrides the rules file"
    )
    parser.add_argument(
        "--workflow",
        default="http-intercept",
        help="workflow name in the trace (default: http-intercept)",
    )
    parser.add_argument(
        "--project", default="default", help="project name in the trace (default: default)"
    )
    args, extra = parser.parse_known_args(options)

    def fail(hint: str) -> int:
        print(f"agentcrash intercept: E_CONFIG: {hint}", file=sys.stderr)
        return EXIT_USAGE

    if not command:
        return fail("no child command: put it after --")
    if extra:
        return fail(f"unrecognized arguments before --: {' '.join(extra)}")
    try:
        return run_launcher(
            command,
            args.trace_out,
            rules_path=args.rules,
            seed=args.seed,
            workflow=args.workflow,
            project=args.project,
        )
    except (RulesError, InterceptConfigError, OSError) as exc:
        return fail(str(exc))


def main(argv: list[str] | None = None) -> int:
    """Dispatch subcommands: check, bundle, verify, serve, mcp-proxy, intercept."""
    raw = list(sys.argv[1:] if argv is None else argv)
    # Arguments after ``--`` belong to the server command that mcp-proxy launches.
    if "--version" in (raw[: raw.index("--")] if "--" in raw else raw):
        print(f"agentcrash {__version__}")
        return EXIT_OK
    if not raw or raw[0] in ("-h", "--help"):
        print(
            "usage: agentcrash [--version] "
            "{check, bundle, verify, serve, mcp-proxy, intercept} ..."
        )
        print("  check: verify registry invariants against an SDK trace")
        print("  bundle --trace T --report R --out B.zip: pack a checked run as evidence")
        print("  verify B.zip: re-check a bundle offline")
        print("  serve: run the control plane (Lab + /v1 API, local only)")
        print(f"  {_MCP_PROXY_USAGE}:")
        print("    record a stdio MCP server's tool calls and inject faults")
        print(f"  {_INTERCEPT_USAGE}:")
        print("    record and fault a Python child's HTTP calls (httpx2, httpx, requests)")
        return EXIT_OK if raw else EXIT_USAGE
    command, rest = raw[0], raw[1:]
    if command == "check":
        return cmd_check(rest)
    if command == "bundle":
        return cmd_bundle(rest)
    if command == "verify":
        return cmd_verify(rest)
    if command == "serve":
        return cmd_serve(rest)
    if command == "mcp-proxy":
        return cmd_mcp_proxy(rest)
    if command == "intercept":
        return cmd_intercept(rest)
    print(f"agentcrash: unknown command {command!r}", file=sys.stderr)
    return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
