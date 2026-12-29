# 12 — Non-Functional Requirements (NFRs)

**Status:** Current for `agentcrash-core` 0.5.0 · **Owner:** Founder (scope sign-off)
**This file is the only statement of the overhead budget and the measured number.** Doc 02 cites it and does not restate a second figure. [`docs/PRD.md`](../PRD.md) uses the same 10% budget for the decorator path (`@ac.tool`), which is NFR-PERF-01b.

> ADLC lens: these targets keep a laptop-run library honest. Every NFR
> names a metric, a target, the workload it holds under and a verification command or test.
> An NFR with no way to verify it is not listed. No day-wise timeline.

## 1. Determinism and reproducibility

| ID | Metric | Target | Workload / conditions | Verification | Priority |
|---|---|---|---|---|---|
| NFR-DET-01 | Deterministic modules read no wall-clock or global RNG | `clock.py`, `tracer.py`, `ledger.py`, `injector.py`, `verifiers.py`, `invariants.py`, `_faultsim.py`, `_sink.py`, `rules.py`, `mcp_proxy.py`, `junit.py`, `bundle.py`, `_program.py` import none of `time`, `datetime`, `random` | Source tree | `pytest tests/test_acr001.py` (AST check; also its own CI step). Covers FR-51 | P0 |
| NFR-DET-02 | Verdict report stability | Two `check` runs on the same trace, invariants and state write byte-identical report files (sorted keys, no timestamps) | Any SDK-schema trace | Run `check --report-out a.json` twice and compare file hashes `tests/test_gaps.py::test_check_reports_are_byte_identical_across_runs`. Covers FR-31, FR-36 | P0 |
| NFR-DET-03 | Trace evidence is order-stable | `TraceWriter` output has sorted keys, gapless `event_id`, monotonic `ts_virtual`; `verify_chain` returns `ok` on any untouched file | 200-event writer run | `tests/test_tracer.py`, `tests/test_generic_core.py::test_tracer_never_redacts_its_own_hash_fields`. Covers FR-20, FR-21 | P0 |
| NFR-DET-04 | Virtual-clock purity | Synthetic time advances only through `VirtualClock.sleep`; negative inputs refused | `clock.py` | `tests/test_clock.py`. Covers FR-24 | P1 |
| NFR-DET-05 | Bundle stability and tamper detection | The same inputs on the same versions give a byte-identical bundle; any single-byte change makes `verify` refuse it | `bundle` then `verify` | `tests/test_bundle.py::test_the_same_inputs_give_the_same_bytes`, `::test_every_single_byte_change_is_refused`. Covers PRD FR-EVD-1, FR-EVD-2 | P0 |

Principle kept from the original design: one seeded source of entropy and one virtual clock,
so a seed reproduces a fault schedule. SDK `run_id` values are random (`uuid4`) by design;
byte-equality claims apply to verdict reports and `TraceWriter` output, not to SDK run ids.

## 2. Performance budgets

Method (`bench/run_overhead.py`, result in `bench/results/bench.json`): three loops are run
150 times each, interleaved so machine drift hits all three equally, after one warm-up each. They
are a bare 12-step loop, the same loop instrumented through the manual SDK path (`run`, `step`,
`maybe_fault`, `record_tool`), and the same steps through an `@ac.tool`-decorated stub inside
one run. Both instrumented loops record three hash-chained, redacted events per step. Each stub
step does 75,000 loop iterations of CPU work, about 2 ms on the reference laptop, standing in for
a tool or model call. That is a harsh floor: networked tool calls typically take 10 ms or more
and model calls 100 ms or more, so real overhead is smaller. Each ratio is the median of the
per-iteration differences from the bare loop, divided by the bare median. The script exits
non-zero on a budget miss. Absolute per-event costs do not depend on the stub size.

The stub is a fixed amount of work, not a fixed time, so it slows down with the CPU as the SDK
does. The values below were measured on a Windows laptop (Ryzen 7 7735HS, Python 3.12, Balanced
power plan, on AC). On that laptop the decorator ratio stayed between 0.047 and 0.083 under
Windows efficiency mode, a busy sibling thread and 8 busy processes. With the earlier 2 ms timed
stub, efficiency mode alone pushed it over 0.10. Absolute microsecond figures still rise on a
slower CPU.

| ID | Metric | Target | Measured (`bench.json`) | Workload / conditions | Verification | Priority |
|---|---|---|---|---|---|---|
| NFR-PERF-01 | SDK overhead vs bare loop, relative (manual path) | Median instrumented run ≤ 10% slower than median bare run | 4.83% (`overhead_ratio` 0.0483; 24.489 ms vs 23.468 ms) | 12 steps, 75,000-iteration stub, 150 interleaved runs, paired differences. Path is `run`, `step`, `maybe_fault`, `record_tool` | `python bench\run_overhead.py` (`overhead_pass`). Covers FR-01, FR-19 | P0 |
| NFR-PERF-01b | SDK overhead vs bare loop, relative (decorator path) | Median decorated run ≤ 10% slower than median bare run | 7.82% (`decorator_overhead_ratio` 0.0782; 25.211 ms vs 23.468 ms); 152.9 µs added per step (`decorator_overhead_us_per_step`) | Same steps, stub and runs as NFR-PERF-01. Each step is one call of an `@ac.tool` function inside one run | `python bench\run_overhead.py` (`decorator_overhead_pass`). Covers PRD FR-INT-1 | P0 |
| NFR-PERF-02 | Trace size | A 100-step trace ≤ 2 MiB (2,097,152 bytes) | 37,797 bytes (`hundred_step_bytes`), about 380 bytes per event | 100 `TraceWriter` events with a small `args`/`detail` payload | `python bench\run_overhead.py` (`trace_size_pass`). Covers FR-20 | P0 |
| NFR-PERF-03 | Tracer cost per event | `TraceWriter` ≤ 60 µs per event, flushed per line | 18.7 µs (`tracer_us_per_event`) | 2000 events, best of 5 | `python bench\run_overhead.py` (`tracer_pass`) | P0 |
| NFR-PERF-04 | SDK cost per event (absolute) | Reported, not gated | 9.3 µs per event (`sdk_us_per_event`); 94.5 µs added per step (`overhead_us_per_step`) | 2000 `record_tool` events, best of 5 | `bench.json` | P1 |

Rationale: the harness must be near-free next to tool and model time. Model latency is
excluded from every budget; only harness time counts. Removed in 0.3.0: the old
`check` latency and `replay` cost budgets, which measured commands that no longer exist.

## 3. Reliability (correctness of the harness itself)

| ID | Metric | Target | Workload / conditions | Verification | Priority |
|---|---|---|---|---|---|
| NFR-REL-01 | SDK never breaks the host | No exception from capture or export reaches host code; non-JSON values are stringified | Dead endpoint; datetime and custom-object outputs | `tests/test_sdk.py::test_dead_endpoint_never_breaks_host`, `tests/test_generic_core.py::test_sdk_accepts_non_json_tool_outputs`. Covers FR-06, FR-07 | P0 |
| NFR-REL-02 | Bounded memory | Export queue never exceeds `max_queue`; overflow drops oldest and is counted | `max_queue=4`, 10 steps | `tests/test_sdk.py::test_bounded_queue_drops_oldest`. Covers FR-05 | P0 |
| NFR-REL-03 | Chain integrity under concurrency | `seq` is gapless and every `prev_hash` recomputes with 8 threads | 400 tool events | `tests/test_generic_core.py::test_sdk_chain_is_consistent_under_threads`. Covers FR-19 | P0 |
| NFR-REL-04 | Idempotent ingestion | Re-posting a batch stores nothing new | Same batch twice | `tests/test_server_ingestion.py::test_idempotent_ingestion_and_run_detail`. Covers FR-38 | P0 |
| NFR-REL-05 | Fail closed | A corrupt trace exits 3, a usage or config error exits 2, and neither is ever reported as PASS; a verifier returning a bad verdict object aborts instead of passing | `check` with a non-JSON trace, no `--invariant`, a missing file | `tests/test_gaps.py::test_check_exit_2_usage_errors`, `::test_check_exit_3_corrupt_inputs`, `::test_no_lost_update_envelope_format_and_edge_cases`. Covers FR-29, FR-33, FR-34 | P0 |
| NFR-REL-06 | Patch gate | An invalid `policy/v1` or `policy_patch/v1` document raises before anything is applied | Unknown rule name; patch missing `source_run_id` | `tests/test_gaps.py` patch tests (malformed documents, schema-breaking rules, file errors, merge). Covers FR-46 to FR-48 | P0 |

## 4. Portability and compatibility

| ID | Metric | Target | Workload / conditions | Verification | Priority |
|---|---|---|---|---|---|
| NFR-PORT-01 | Python support | 3.11, 3.12, 3.13 with no code changes; `requires-python = ">=3.11"` | CI matrix | `.github/workflows/ci.yml` runs ruff, black `--check`, `pytest -q` and the ACR001 test on each version | P0 |
| NFR-PORT-02 | Dependency footprint | 2 runtime dependencies (`pyyaml`, `jsonschema`); server stack only behind the `server` extra | Fresh `pip install agentcrash-core` | `pyproject.toml` review; `tests/test_second_app.py` pins a second app to stdlib plus `agentcrash` | P0 |
| NFR-PORT-03 | Offline operation | The full test suite needs no network, model or API key | `pytest -q` with no credentials set | 607 offline tests pass | P0 |
| NFR-PORT-04 | OS support | The CI workflow runs on Linux (ubuntu-latest) and Windows (windows-latest). Windows 11 is the maintainer's development platform; macOS is untested | `pytest -q` | CI log (both); manual run (Windows). Windows with Smart App Control: use `python -m agentcrash` | P1 |

## 5. Observability (every verdict explainable)

| ID | Metric | Target | Workload / conditions | Verification | Priority |
|---|---|---|---|---|---|
| NFR-OBS-01 | Verdict evidence | Every verdict row has a non-empty `evidence` string; a failing duplicate-effect verdict names the tool and both steps | `duplicate_mutating_effect`, `fresh_write_only` | `tests/test_generic_core.py::test_check_cli_knows_builtin_invariants`, `::test_fresh_write_only_accepts_user_named_store_tools`. Covers FR-26, FR-27 | P0 |
| NFR-OBS-02 | Report completeness | Report JSON always carries `api_version`, `run_id`, `verdict`, `results[]` | Any `check` run | Written by `cli.cmd_check`; `tests/test_generic_core.py::test_check_cli_knows_builtin_invariants` exercises the file write. Covers FR-36 | P0 |
| NFR-OBS-03 | Machine-readable errors | With `--format json`, a failure prints `{"api_version", "code", "exit", "hint"}` | Missing trace, no invariants | `tests/test_gaps.py::test_check_exit_3_corrupt_inputs`. Covers FR-33 | P1 |

## 6. Usability

| ID | Metric | Target | Workload / conditions | Verification | Priority |
|---|---|---|---|---|---|
| NFR-USE-01 | CLI self-description | `--help` of `check`, `serve`, `mcp-proxy`, `intercept`, `bundle` and `verify` lists every flag; an unknown command exits 2 | Every command | `tests/test_cli_help.py`. Covers FR-37 | P0 |
| NFR-USE-02 | Error actionability | Config errors name the bad value and the fix (`no invariants: pass at least one --invariant <id>`, `unknown invariant 'x'; known verifiers: ...`) | `check` misuse | Message review plus `UnknownVerifierError` text in `_registry.py` | P1 |

## 7. Security and maintainability

| ID | Metric | Target | Workload / conditions | Verification | Priority |
|---|---|---|---|---|---|
| NFR-SEC-01 | No secrets or PII in captured artifacts | Keys matching `*_token`, `*secret*`, `*key*` (except `idempotency_key`), or ending in `password`, `passwd`, `token`, `authorization` or `cookie`, are `[REDACTED]`; emails and card-like runs are replaced with fixed constants | Planted `api_key` input; planted email | `tests/test_sdk.py::test_deterministic_fault_and_redaction`, `tests/test_tracer.py::test_redaction_strips_secrets_but_keeps_idempotency_key`. `check --scan-pii` is the CI guard for files (`tests/test_gaps.py::test_scan_pii_flags_raw_pii_and_passes_redacted`, card cases in `::test_card_like_runs_are_redacted`). Covers FR-15 to FR-18 | P0 |
| NFR-SEC-02 | Control-plane auth | With `AGENTCRASH_API_TOKENS` set, every `/v1/*` call without a listed bearer token gets 401; Lab assets stay public | Stdlib server | `tests/test_server_ingestion.py::test_auth_allowlist_gates_api_but_not_lab`. Covers FR-40 | P0 |
| NFR-SEC-03 | Local by default | `agentcrash serve` binds `127.0.0.1`. Any other bind is an explicit `--bind` | `serve --help` | `cli.cmd_serve` default; `tests/test_cli_help.py` checks the flag is documented. Covers FR-44 | P0 |
| NFR-SEC-04 | Model is never a trust boundary | A model can only propose a patch; verdicts come from deterministic invariants; live proposals are opt-in and schema-gated | Env var unset; invalid model output | `tests/test_generic_core.py::test_live_patch_is_opt_in`. Covers FR-50 | P0 |
| NFR-MNT-01 | Domain-free core | No domain vocabulary in `src/`, no baked-in default tool target in the fault catalog | `src/agentcrash` | `tests/test_generic_core.py::test_core_source_has_no_domain_vocabulary`, `::test_fault_catalog_targets_no_default_tool`. Covers FR-52 | P0 |
| NFR-MNT-02 | Code hygiene | ruff clean, black clean (line length 100) | Whole repo | CI steps `ruff check .` and `black --check .` | P1 |
| NFR-MNT-03 | New invariants are additive | A host adds an invariant by registering a `Verifier`; no core file changes | Plugin loaded with `check --plugin` | `register_verifier` API; `tests/test_second_app.py` shows a second app integrating with no core edits | P1 |

Security note: the hash chain detects accidental loss or reordering. Optional HMAC detects a casual edit when the reader has the key. Neither is third-party provenance. The control-plane default store is SQLite WAL, not an in-memory-only process. `AGENTCRASH_STORAGE=memory` is the process-local backend.

## 8. Prioritization, gaps and cost ceiling

Gating set for the 0.4.0 baseline: NFR-DET-01…03, NFR-PERF-01…03, NFR-REL-01…04,
NFR-PORT-01…03, NFR-OBS-01/02, NFR-USE-01, NFR-SEC-01…04, NFR-MNT-01. 0.5.0 adds
NFR-PERF-01b and NFR-DET-05.

PRD section 8 adds targets that are not NFRs here: median time to first verdict under 15 minutes (a hypothesis, unmeasured because the [validation gate](../validation-gate.md) did not run), 0 host lines for MCP or HTTP, at most 3 rule lines when HTTP defaults do not fit, and under 10 lines for an in-process tool. A claims block on every built-in is pinned by `tests/test_new_invariants.py::test_every_builtin_has_a_claims_block`. The PRD's decorator-path overhead row is NFR-PERF-01b and its bundle row is NFR-DET-05.

Known gaps: none among the listed NFRs. NFR-DET-02, NFR-REL-05, NFR-REL-06, NFR-OBS-03 and
the PII scan in NFR-SEC-01 are now automated in `tests/test_gaps.py`. Not listed because they
cannot be verified today: OS coverage beyond
Linux and Windows, and any latency budget for commands that do not exist.

Cost ceiling: $0 infrastructure. The library and its tests run on a laptop and a free CI tier.
Live patch proposal is the only paid path and it is opt-in. Owner approving exceptions: Founder.

## 9. Worked verification plan

Commands run from the repo root in PowerShell with the project venv. Expected values are
exact; any deviation fails the gate.

1. Determinism drill (DET-01…03): `.\.venv\Scripts\python -m pytest tests/test_acr001.py tests/test_tracer.py -q` passes.
   Run `check --report-out a.json` and `--report-out b.json` on the same trace; `Get-FileHash a.json, b.json` shows equal hashes (DET-02).
2. Budget drill (PERF-01…04, including 01b): `.\.venv\Scripts\python bench\run_overhead.py` prints and writes
   `bench/results/bench.json` (pass `--out <path>` to leave the evidence file untouched) and exits 0. Values in that file:
   `overhead_ratio` 0.0483 and `decorator_overhead_ratio` 0.0782 against the 0.10 target (`overhead_pass` and
   `decorator_overhead_pass` true), `overhead_us_per_step` 94.5, `decorator_overhead_us_per_step` 152.9, `sdk_us_per_event` 9.3,
   `tracer_us_per_event` 18.7 against 60.0 (`tracer_pass` true), `hundred_step_bytes` 37,797 against 2,097,152 (`trace_size_pass`
   true). A run on other hardware may differ; the pass flags are the gate, the numbers are the evidence. The microsecond figures
   rise on a slower CPU, so compare them across runs only on the same machine in the same power state.
3. Harness-correctness drill (REL-01…04): `.\.venv\Scripts\python -m pytest tests/test_sdk.py tests/test_generic_core.py tests/test_server_ingestion.py -q` passes.
   Fail-closed spot check (REL-05): `agentcrash check --trace <non-JSON file> --invariant duplicate_mutating_effect` exits 3; `agentcrash check --trace x.jsonl` exits 2.
4. Portability drill (PORT-01…03): CI matrix (Python 3.11, 3.12, 3.13 on Ubuntu and Windows) runs ruff, black, `pytest -q` (607 tests) and the ACR001 test.
   `pyproject.toml` lists two runtime dependencies.
5. Observability and usability drill (OBS-01/02, USE-01): `.\.venv\Scripts\python -m pytest tests/test_cli_help.py -q` passes; a failing
   `check` run prints `[FAIL] Invariant <id> violated! (<evidence>)` and writes a report with `verdict: FAIL`.
6. Security drill (SEC-01…04, MNT-01): `.\.venv\Scripts\python -m pytest -q` passes, covering redaction, auth allowlist,
   opt-in live patch and the domain-free guard.

Exit rule: all six drills green means the milestone gate passes. Any red drill keeps it open;
the founder records the exception and the compensating milestone in the exit note. No silent
waivers.

## 9a. Sizing note: why the trace budget holds

The committed 100-step trace is 37,797 bytes, about 380 bytes per event (`TraceWriter`, small
payloads). Real payloads are larger because tool outputs carry content. The 2 MiB budget for 100 events
allows about 20 KB per event, which is 50 times the measured size.

| Run length | Bytes at 380 B/event (measured) |
|---|---|
| 100 events | 38 KB |
| 1,000 events | 380 KB |
| 5,000 events | 1.9 MB |

`detail` is capped at 65,536 bytes per event by `TraceWriter`, so one event can never exceed
64 KiB plus envelope. If tool outputs routinely exceed a few KB, this table is revised before
the 2 MiB target is.

## 10. Change history

| Milestone | Change | Author |
|---|---|---|
| Pre-M0 draft | NFR skeleton with placeholder targets | Pre-M0 skeleton (author unrecorded) |
| M0 draft | Full NFR set for the scenario-runner prototype | Group B |
| 0.3.0 rewrite | PERF-01/02 reworded to the interleaved-median SDK method and numbers in `bench.json`; tracer and SDK per-event budgets added; unverifiable NFRs (golden suite, replay cost, demo time, model-backed items) removed; verification drills rewritten to commands that exist | Docs rewrite |
| 0.5.0 WP1.7 | NFR-PERF-01b added for `@ac.tool`; performance figures and evidence path moved to `bench/results/bench.json`; idle-machine condition stated | Docs |
| 0.5.0 release | NFR-DET-05 added; ACR001 list and help coverage extended to the new modules and commands; performance figures and test count re-measured | Docs |
| 0.5.0 pre-gate | Stub step changed from 2 ms of clock time to a fixed 75,000 iterations, 30 runs to 150, ratios from paired differences; targets unchanged; figures re-measured | Docs |
