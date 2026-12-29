"""Evidence bundle and offline ``verify`` (ADR-016).

A bundle is one archive with a trace, the verdicts reached on it and what is
needed to reach them again. :func:`verify_bundle` checks the archive and the hash
chains, re-runs every invariant from the stored trace and writes the result in
plain words.

The archive is stored (not compressed) with sorted members and fixed metadata, so
the same members give the same bytes on any machine, and ``verify`` can require
exactly those bytes. No wall-clock, no network, no model calls. The digests catch
edits and damage; someone who rewrites a whole bundle is caught only by an outside
record of its digest, such as a CI attestation.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import platform
import re
import struct
import sys
import tempfile
import zipfile
import zlib
from importlib import metadata
from pathlib import Path
from typing import Any

from agentcrash.evaluate import trace_warnings
from agentcrash.invariants import builtin_invariant
from agentcrash.rules import RulesError, load_rules
from agentcrash.scan_pii import format_hits, scan_files
from agentcrash.verifiers import (
    TraceCorruptError,
    UnknownVerifierError,
    VerifierError,
    get_verifier,
    load_state_snapshot,
    load_trace_events,
    register_verifier,
    run_verifiers,
    with_unanswered,
)

SCHEMA = "bundle/v1"
SCOPE_STATEMENT = (
    "This is test evidence, not a compliance certification. The host controls what is recorded."
)
DECLARED_ONLY_STATEMENT = (
    "This list covers declared tools only. AgentCrash cannot detect a tool that was never "
    "wrapped and never declared."
)
MANIFEST = "manifest.json"
MEMBERS = frozenset(
    {
        MANIFEST,
        "trace.jsonl",
        "report.json",
        "state.json",
        "policy.yaml",
        "rules.yaml",
        "rules.json",
        "summary.txt",
    }
)
MAX_BUNDLE_BYTES = 512 * 1024 * 1024
#: 1980-01-01, the first date a zip can hold, as an MS-DOS date word.
_DOS_DATE = (1 << 5) | 1
#: Characters that could forge or hide a line of a summary read in a terminal.
_UNPRINTABLE = re.compile("[\x00-\x1f\x7f-\x9f\u200e\u200f\u2028-\u202e\u2066-\u2069]")


class BundleError(ValueError):
    """Bad input or a missing plugin (exit 2)."""


class BundleMismatch(ValueError):
    """The bundle, its chain or a re-run verdict does not hold up (exit 3)."""


class BundleLeak(ValueError):
    """A file going into a bundle holds raw PII or a token (exit 1)."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


# -- archive --------------------------------------------------------------


def write_archive(members: dict[str, bytes]) -> bytes:
    """The one zip encoding of ``members``."""
    out, directory = bytearray(), bytearray()
    for name in sorted(members):
        data, raw = members[name], name.encode("ascii")
        size, crc, offset = len(data), zlib.crc32(data), len(out)
        out += struct.pack(
            "<4s5H3L2H", b"PK\x03\x04", 20, 0, 0, 0, _DOS_DATE, crc, size, size, len(raw), 0
        )
        out += raw + data
        directory += struct.pack(
            "<4s6H3L5H2L",
            b"PK\x01\x02",
            (3 << 8) | 20,
            20,
            0,
            0,
            0,
            _DOS_DATE,
            crc,
            size,
            size,
            len(raw),
            0,
            0,
            0,
            0,
            0o100644 << 16,
            offset,
        )
        directory += raw
    end = struct.pack(
        "<4s4H2LH", b"PK\x05\x06", 0, 0, len(members), len(members), len(directory), len(out), 0
    )
    return bytes(out + directory + end)


def read_archive(data: bytes) -> dict[str, bytes]:
    """The members of a canonical bundle; raises :exc:`BundleMismatch` otherwise."""
    members: dict[str, bytes] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for info in archive.infolist():
                name = info.filename
                if name not in MEMBERS or name in members:
                    raise BundleMismatch(f"unexpected or repeated member {name!r}")
                if info.compress_type != zipfile.ZIP_STORED or info.file_size > len(data):
                    raise BundleMismatch(f"member {name!r} is not stored as a bundle stores it")
                members[name] = archive.read(info)
    except BundleMismatch:
        raise
    except Exception as exc:  # zipfile raises many types on damage
        raise BundleMismatch(f"the archive is damaged: {type(exc).__name__}: {exc}") from exc
    if write_archive(members) != data:
        raise BundleMismatch("the archive bytes are not the ones bundle writes: it was altered")
    return members


# -- analysis -------------------------------------------------------------


def _register(ids: list[str], plugins: list[str]) -> None:
    for invariant_id in ids:
        try:
            verifier = builtin_invariant(invariant_id)
        except ValueError as exc:
            raise BundleError(str(exc)) from exc
        if verifier is not None:
            register_verifier(verifier)
    here = str(Path.cwd())
    if plugins and here not in sys.path and "" not in sys.path:
        sys.path.append(here)
    for plugin in plugins:
        try:
            __import__(plugin)
        except ImportError as exc:
            raise BundleError(f"cannot import --plugin {plugin!r}: {exc}") from exc


def _report(data: bytes) -> dict[str, Any]:
    try:
        report = json.loads(data.decode("utf-8-sig"))
    except (ValueError, RecursionError) as exc:
        raise BundleMismatch(f"report.json is not JSON: {exc}") from exc
    rows = report.get("results") if isinstance(report, dict) else None
    if isinstance(report, dict) and (report.get("fuzz") or "invariants" in report):
        raise BundleError(
            "a fuzz report describes a simulated run, not recorded behavior; bundle the "
            "report of a plain check"
        )
    if (
        not isinstance(rows, list)
        or not rows
        or report.get("api_version") != "v1"
        or not all(
            isinstance(row, dict)
            and isinstance(row.get("id"), str)
            and isinstance(row.get("passed"), bool)
            for row in rows
        )
    ):
        raise BundleMismatch("report.json is not a check report")
    return report


def _runs(events: list[dict[str, Any]], trace: Path, signing_key: str | None) -> list[dict]:
    """One entry per run, after verifying its hash chain."""
    from agentcrash.cli import verify_trace_chain

    chain = verify_trace_chain(trace, events, signing_key=signing_key)
    if not chain["ok"]:
        raise BundleMismatch(f"chain broken at {chain['first_bad']}: {chain['reason']}")
    grouped: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        grouped.setdefault(str(event.get("run_id")), []).append(event)
    sdk = all("seq" in event and "kind" in event for event in events)
    last_line = [line for line in trace.read_bytes().splitlines() if line.strip()][-1]
    runs = []
    for run_id, items in grouped.items():
        first = items[0]
        start = next((e for e in items if e.get("kind") == "run_start"), {})
        inputs = start.get("inputs")
        armed = inputs.get("agentcrash") if isinstance(inputs, dict) else None
        armed = armed if isinstance(armed, dict) else {}
        head = max(items, key=lambda e: e["seq"]).get("prev_hash") if sdk else _sha256(last_line)
        runs.append(
            {
                "run_id": run_id,
                "project": first.get("project"),
                "workflow": first.get("workflow") or first.get("scenario"),
                "events": len(items),
                "head": head,
                "source": armed.get("source", "unknown"),
                "seed": armed.get("seed", "unknown"),
                "faults": armed.get("faults") if "faults" in armed else "unknown",
                "declared_tools": armed.get("declared_tools") or [],
            }
        )
    return runs


def _injected(events: list[dict[str, Any]], runs: list[dict]) -> list[str]:
    fired: dict[tuple[str, str], int] = {}
    for event in events:
        if event.get("kind") == "fault" and isinstance(event.get("fault"), dict):
            key = str(event.get("step")), str(event["fault"].get("kind"))
        elif isinstance(event.get("injector_event"), dict):
            key = str(event.get("tool")), str(event["injector_event"].get("fault"))
        else:
            continue
        fired[key] = fired.get(key, 0) + 1
    lines = [f"{tool}: {kind}, fired {count} time(s)" for (tool, kind), count in fired.items()]
    boundaries = {tool for tool, _ in fired}
    for run in runs:
        if isinstance(run["faults"], dict):
            lines += [
                f"{name}: armed in run {run['run_id']} but never fired"
                for name in sorted(set(run["faults"]) - boundaries)
            ]
    return sorted(set(lines))


def _unexercised(
    events: list[dict[str, Any]], runs: list[dict], ids: list[str], rules: dict[str, Any]
) -> list[dict[str, Any]]:
    declared: dict[str, list[str]] = {}

    def add(tool: Any, source: str) -> None:
        if isinstance(tool, str) and tool and source not in declared.setdefault(tool, []):
            declared[tool].append(source)

    for run in runs:
        for name in run["faults"] if isinstance(run["faults"], dict) else ():
            add(name, "armed fault")
        for name in run["declared_tools"]:
            add(name, "the run's declared tool list")
    for invariant_id in ids:
        names = getattr(get_verifier(invariant_id), "declared_tools", None)
        for name in names() if callable(names) else ():
            add(name, f"invariant {invariant_id}")
    for name in rules.get("faults", {}):
        add(name, "rules file fault")
    for rule in rules.get("tools", []):
        add(rule.get("name"), "rules file tool rule")
    for name in rules.get("declared_tools", []):
        add(name, "rules file declared_tools")
    exercised = {
        event.get("tool")
        for event in with_unanswered(events)
        if event.get("kind") == "tool" or ("kind" not in event and event.get("tool"))
    }
    return [
        {"tool": tool, "declared_by": sources}
        for tool, sources in sorted(declared.items())
        if tool not in exercised
    ]


def analyze(
    members: dict[str, bytes], plugins: list[str], signing_key: str | None = None
) -> dict[str, Any]:
    """Re-check ``members``: chains, verdicts and what was declared but never ran."""
    missing = sorted({"trace.jsonl", "report.json"} - set(members))
    if missing:
        raise BundleMismatch(f"the bundle lacks {', '.join(missing)}")
    report = _report(members["report.json"])
    ids = [row["id"] for row in report["results"]]
    _register(ids, plugins)
    with tempfile.TemporaryDirectory(prefix="agentcrash-bundle-") as scratch:
        folder = Path(scratch)
        for name, data in members.items():
            (folder / name).write_bytes(data)
        try:
            events = load_trace_events(str(folder / "trace.jsonl"))
            state = (
                load_state_snapshot(str(folder / "state.json")) if "state.json" in members else {}
            )
            rules_name = next((n for n in ("rules.yaml", "rules.json") if n in members), None)
            rules = load_rules(folder / rules_name) if rules_name else {}
            runs = _runs(events, folder / "trace.jsonl", signing_key)
        except (TraceCorruptError, RulesError) as exc:
            raise BundleMismatch(str(exc).replace(scratch + os.sep, "")) from exc
    if str(report.get("run_id")) not in {run["run_id"] for run in runs}:
        raise BundleMismatch("report.json is about another trace: its run_id is not in this one")
    try:
        outcome = run_verifiers(events, state, ids)
    except UnknownVerifierError as exc:
        raise BundleError(f"{exc}. Pass the --plugin that registers it") from exc
    except VerifierError as exc:
        raise BundleMismatch(f"the stored trace cannot be judged: {exc}") from exc
    differing = [
        f"{stored['id']} (stored {'PASS' if stored['passed'] else 'FAIL'}, "
        f"re-run {'PASS' if again['passed'] else 'FAIL'})"
        for stored, again in zip(report["results"], outcome["results"], strict=True)
        if stored["passed"] != again["passed"]
    ]
    if differing:
        raise BundleMismatch(f"re-run verdicts differ: {', '.join(differing)}")
    if report.get("verdict") != outcome["verdict"]:
        raise BundleMismatch("report.json states a verdict its own results do not give")
    claims = {}
    for invariant_id in ids:
        stated = getattr(get_verifier(invariant_id), "claims", None)
        claims[invariant_id] = dict(stated) if isinstance(stated, dict) else None
    return {
        "runs": runs,
        "results": outcome["results"],
        "verdict": outcome["verdict"],
        "claims": claims,
        "injected": _injected(events, runs),
        "warnings": trace_warnings(events),
        "unexercised": _unexercised(events, runs, ids, rules),
        "signed": bool(signing_key),
    }


# -- summary --------------------------------------------------------------


def _clean(value: Any) -> str:
    return _UNPRINTABLE.sub(" ", str(value))


def render_summary(facts: dict[str, Any], produced_with: str, digest: str | None = None) -> str:
    """The plain-language summary of :func:`analyze`."""
    lines = ["AgentCrash evidence summary"]
    if digest:
        lines.append(f"Bundle sha256: {digest}")
    lines += [f"Bundled with: {_clean(produced_with)}", "", "Agent under test"]
    for run in facts["runs"]:
        lines.append(
            _clean(
                f"  run {run['run_id']}: project {run['project']}, workflow {run['workflow']}, "
                f"recorded by {run['source']}, seed {run['seed']}"
            )
        )
    lines += ["", "Failures injected"]
    lines += [f"  - {_clean(line)}" for line in facts["injected"]] or [
        "  none: a PASS says nothing about how the agent handles a failure"
    ]
    lines += ["", "Integrity"]
    signature = "signature ok" if facts["signed"] else "signature not checked (no signing key)"
    for run in facts["runs"]:
        lines.append(
            _clean(
                f"  run {run['run_id']}: {run['events']} event(s), hash chain ok, {signature}, "
                f"head {str(run['head'])[:16]}"
            )
        )
    lines += ["", "Invariants, run again from the stored trace"]
    for row in facts["results"]:
        mark = "PASS" if row["passed"] else "FAIL"
        lines.append(_clean(f"  [{mark}] {row['id']}: {row['evidence']}"))
    lines += ["", f"Verdict: {facts['verdict']}", "", "Proven on this trace"]
    proven = [
        _clean(f"  - {facts['claims'][row['id']].get('proves', '')} ({row['id']})")
        for row in facts["results"]
        if row["passed"] and facts["claims"][row["id"]]
    ]
    lines += proven or ["  nothing"]
    lines += ["", "Not proven"]
    for invariant_id, claims in facts["claims"].items():
        limit = claims.get("does_not_prove", "") if claims else "no claims block supplied"
        lines.append(_clean(f"  - {invariant_id}: {limit}"))
    if facts["warnings"]:
        lines += ["", "Warnings"]
        lines += [f"  - {_clean(line.removeprefix('warning: '))}" for line in facts["warnings"]]
    lines += ["", "Declared but never exercised"]
    lines += [
        _clean(f"  - {item['tool']} (declared by: {', '.join(item['declared_by'])})")
        for item in facts["unexercised"]
    ] or ["  none"]
    lines += [DECLARED_ONLY_STATEMENT, "", SCOPE_STATEMENT]
    return "\n".join(lines) + "\n"


# -- build and verify -----------------------------------------------------


def _version(package: str) -> str:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return "unknown"


def _versions() -> dict[str, str]:
    from agentcrash import __version__

    return {
        "agentcrash-core": __version__,
        "python": platform.python_version(),
        "jsonschema": _version("jsonschema"),
        "pyyaml": _version("pyyaml"),
    }


def _produced_with(versions: Any) -> str:
    versions = versions if isinstance(versions, dict) else {}
    return ", ".join(f"{name} {value}" for name, value in sorted(versions.items())) or "unknown"


def build_bundle(
    trace: str | os.PathLike[str],
    report: str | os.PathLike[str],
    out: str | os.PathLike[str],
    *,
    state: str | os.PathLike[str] | None = None,
    policy: str | os.PathLike[str] | None = None,
    rules: str | os.PathLike[str] | None = None,
    plugins: list[str] | None = None,
    signing_key: str | None = None,
    allow_pii: bool = False,
) -> dict[str, Any]:
    """Write a bundle to ``out``; return ``{"sha256", "verdict"}``.

    The report is checked against the trace first, so a bundle that would fail
    ``verify`` is never written. Raises :exc:`BundleLeak` when an input holds raw
    PII and ``allow_pii`` is False.
    """
    sources = {"trace.jsonl": trace, "report.json": report}
    if state is not None:
        sources["state.json"] = state
    if policy is not None:
        sources["policy.yaml"] = policy
    if rules is not None:
        suffix = "json" if Path(rules).suffix.lower() == ".json" else "yaml"
        sources[f"rules.{suffix}"] = rules
    members: dict[str, bytes] = {}
    for name, source in sources.items():
        try:
            members[name] = Path(source).read_bytes()
        except OSError as exc:
            raise BundleError(f"cannot read {source}: {exc}") from exc
    if sum(len(data) for data in members.values()) > MAX_BUNDLE_BYTES:
        raise BundleError(f"the inputs exceed {MAX_BUNDLE_BYTES} bytes")
    if not allow_pii:
        try:
            hits = scan_files([Path(source) for source in sources.values()])
        except UnicodeDecodeError as exc:
            raise BundleError(f"an input is not UTF-8 text: {exc}") from exc
        if hits:
            raise BundleLeak(
                f"{len(hits)} raw PII or token hit(s):\n{format_hits(hits)}\n"
                "Remove them, or pass --allow-pii to bundle them anyway"
            )
    plugins = list(plugins or [])
    facts = analyze(members, plugins, signing_key)
    versions = _versions()
    members["summary.txt"] = render_summary(
        {**facts, "signed": False}, _produced_with(versions)
    ).encode()
    manifest = {
        "schema_version": SCHEMA,
        "members": {
            name: {"sha256": _sha256(data), "size": len(data)} for name, data in members.items()
        },
        "runs": facts["runs"],
        "invariants": [row["id"] for row in facts["results"]],
        "plugins": plugins,
        "versions": versions,
    }
    members[MANIFEST] = _json_bytes(manifest)
    data = write_archive(members)
    target = Path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return {"sha256": _sha256(data), "verdict": facts["verdict"]}


def verify_bundle(
    path: str | os.PathLike[str],
    *,
    plugins: list[str] | None = None,
    signing_key: str | None = None,
) -> dict[str, Any]:
    """Check a bundle offline; return :func:`analyze` plus ``sha256`` and ``summary``.

    Plugins are imported only when named here, never because a bundle names them.
    """
    source = Path(path)
    if not source.is_file():
        raise BundleError(f"bundle not found: {str(path)!r}")
    if source.stat().st_size > MAX_BUNDLE_BYTES:
        raise BundleMismatch(f"the bundle exceeds {MAX_BUNDLE_BYTES} bytes")
    data = source.read_bytes()
    members = read_archive(data)
    try:
        manifest = json.loads(members[MANIFEST])
        listed = manifest["members"]
        if manifest["schema_version"] != SCHEMA or not isinstance(listed, dict):
            raise BundleMismatch(f"not a {SCHEMA} manifest")
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise BundleMismatch(f"manifest.json is missing or malformed: {exc}") from exc
    for name in sorted(set(listed) | (set(members) - {MANIFEST})):
        entry, found = listed.get(name), members.get(name)
        if found is None or not isinstance(entry, dict):
            raise BundleMismatch(f"member {name!r} and the manifest do not agree")
        if entry.get("sha256") != _sha256(found) or entry.get("size") != len(found):
            raise BundleMismatch(f"member {name!r} does not match its digest")
    required = manifest.get("plugins") or []
    try:
        facts = analyze(members, list(plugins or []), signing_key)
    except BundleError as exc:
        wanted = f" The bundle was made with --plugin {', '.join(map(_clean, required))}."
        raise BundleError(f"{exc}{wanted if required else ''}") from exc
    recorded = [(run["run_id"], run["events"], run["head"]) for run in facts["runs"]]
    stated = [
        (run.get("run_id"), run.get("events"), run.get("head"))
        for run in manifest.get("runs", [])
        if isinstance(run, dict)
    ]
    if recorded != stated:
        raise BundleMismatch("the runs in the trace are not the ones the manifest lists")
    digest = _sha256(data)
    summary = render_summary(facts, _produced_with(manifest.get("versions")), digest)
    return {**facts, "sha256": digest, "summary": summary}
