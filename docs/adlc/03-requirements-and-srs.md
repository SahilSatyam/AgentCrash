# 03 — Requirements and Software Requirements Specification (SRS)

**Status:** Shipped contract for `agentcrash-core` 0.5.0 · **Owner:** Founder (scope sign-off)
**Not this file:** work beyond 0.5.0, which lives in the backlog of [`docs/PRD.md`](../PRD.md) Appendix B. A PRD id is a requirement here only when §0.2 or §0.3 gives it a proof.

> ADLC lens: the SRS describes what the shipped package does, and every requirement is
> testable in one command. A requirement names the test that proves it. No day-wise timeline is used.

## 0. How to read this against the PRD

The tables in §2 were written for 0.3.0 and remain the contract where 0.4.0 did not change them. Where 0.4.0 changed behavior, §0.1 wins over an older sentence in §2. FR-12, FR-26, FR-27, FR-33 and FR-37 also carry changes made after 0.4.0. Code and `CHANGELOG.md` win over both.

### 0.1 Shipped in 0.4.0 (additions to the 0.3.0 contract)

| Topic | Contract | Where |
|---|---|---|
| Optional HMAC | `WorkflowConfig.signing_key` stores `sig` (HMAC-SHA256) on SDK events. `check --signing-key` checks it. SDK and `TraceWriter` verifiers are not interchangeable | `sdk.py`, `cli.py` |
| Chain check | `check --verify-chain` runs before judging. A broken chain exits 3 | `cli.py` |
| Fuzzer | `check --fuzz` with `--max-cases` (default 20) and `--seed` (default 42) | `cli.py` |
| Span export | `to_otel_spans` / `export_otel_spans` emit OpenTelemetry-compatible dicts. No extra required dependency. JSONL remains the evidence of record | `sdk.py` |
| Control-plane store | Default is SQLite WAL (`AGENTCRASH_STORAGE=sqlite`, file `AGENTCRASH_DB_PATH` or `agentcrash.db`). `memory` keeps the old process-local store. A Postgres URL selects `PostgresStorage` | `server.get_storage` |
| Redaction | Card-like runs are redacted when they pass a Luhn check. JWT-shaped strings and cloud tokens are redacted | `tracer.py` |
| `poisoned_doc` | The catalog `effect` is injection into tool output, not an inert marker | `injector.FAULT_CATALOG` |

Still absent, despite older roadmap text: per-framework adapters.

### 0.2 Added in 0.5.0

These rows are new since 0.4.0.

| PRD id | Requirement | Acceptance | Proof |
|---|---|---|---|
| FR-INT-1 | `@ac.tool(name, mutating=None, untrusted_output=False)` records each call of a sync or async tool and simulates its armed fault. The event `status` says whether the effect committed: `ok`, `error` or `unknown`. `InjectedTimeout` is the only exception it raises on purpose. A call outside a run passes through and is counted in `unrecorded_calls`. | **Given** the decorator and the manual `run.step` / `maybe_fault` / `record_tool` pattern, **when** the same fault fires, **then** the traces match apart from `run_id`, `event_id`, `prev_hash` and `sig`. **Given** `AGENTCRASH_DISABLED=1`, **then** the caller gets the function's own return object. | `tests/test_tool_decorator.py::test_parity_with_manual_pattern`, `::test_disabled_returns_identical_value`, `::test_async_tool_records_and_faults`, `::test_call_outside_run_is_passthrough_and_counted`, `::test_injected_timeout_is_timeout_error` |
| FR-INT-2 | `agentcrash mcp-proxy` relays a stdio MCP server, records every `tools/call` and injects the faults in its rules file. Other messages are relayed byte for byte. The host's code does not change. | **Given** a scripted client and a timeout fault on one tool, **when** it calls through the proxy, **then** it sees the injected timeout and the trace records it; calls to tools with no fault are recorded too. | `tests/test_mcp_proxy.py::test_injected_timeout_seen_by_client_and_traced`, `::test_uncovered_tool_calls_are_recorded`, `::test_non_tool_messages_pass_through_unchanged`, `::test_client_code_unchanged`, `::test_proxy_trace_chain_verifies_and_check_gives_verdict` |
| FR-INT-3 | `agentcrash intercept` patches the `httpx2` and `httpx` transports and `requests` adapters in every Python process of a command, whichever are installed. `http_intercept.install` / `uninstall` patch and restore them in process. Model API hosts are `opaque_http` events with no body read. Faults use the client library's exceptions. A command that records nothing exits 2. Core still has two required dependencies; the `http` extra installs `httpx2`. | **Given** a rules file and a loopback payment API, **when** a named tool times out after commit, **then** the client sees `httpx2.ReadTimeout` and the trace records the tool, key and fault. **Given** an `llm_hosts` request, **then** no body parser is called. **Given** no rules, **then** an `Idempotency-Key` POST gets a usable `exactly_once` verdict. | `tests/test_http_clients.py`, `tests/test_http_intercept.py::test_named_tool_fault_fires_and_trace_records_tool_key_fault`, `::test_llm_request_is_opaque_and_body_never_parsed`, `::test_no_rules_post_with_idempotency_key_maps_name_and_key`, `::test_launcher_runs_unmodified_script`, `tests/test_packaging.py::test_core_has_two_required_dependencies` |
| FR-INV-1 | `exactly_once:<tool>[,key=<json-pointer>]` judges the SDK tool events of the tool not marked `mutating: false`, grouped by the value at `key` (default `/inputs/idempotency_key`; where it is missing or null, by the inputs, and the evidence says so). `ok` and `unknown` both may have committed. A group fails with more than one such call, or with no `ok` call. No calls: PASS, `nothing to judge (vacuous)`. A trace with no SDK events, or a group of several calls that would pass but holds a redaction placeholder, exits 3. | **Given** two committed calls in one group, **then** FAIL; a rejected call then a success PASSes. **Given** a malformed pointer, an unknown named parameter or a second tool name, **then** `check` exits 2 and names it. | `tests/test_verdict_followups.py::test_exactly_once_counts_every_status_but_error_as_committed`, `::test_exactly_once_says_when_it_grouped_by_inputs`, `::test_exactly_once_never_passes_calls_that_redaction_made_alike`, `::test_exactly_once_needs_sdk_events`, `::test_check_names_what_is_wrong_with_an_invariant` |
| FR-INT-4 | README lists only integrations that exist. A named framework needs an example that runs in CI. | **Given** README names a framework with no `examples/<slug>/` in the CI workflow, **then** the doc test fails. | `tests/test_docs.py::test_readme_names_only_tested_integrations` |
| FR-INT-5 (MCP half) | With no rules file the proxy takes the tool name from `params.name` and the inputs from `params.arguments`. A rule may set `mutating`, or take the idempotency key from a JSON pointer into `params`. | **Given** a rule with `key: {pointer: /arguments/order/ids/0}`, **then** the recorded inputs carry it as `idempotency_key` and the forwarded bytes are unchanged. | `tests/test_mcp_proxy.py::test_key_and_mutating_rules_change_only_the_record` |
| FR-INT-5 (HTTP half) | With no rules file the interceptor names a call `METHOD host/path-template`, takes the key from `Idempotency-Key`, and marks GET, HEAD and OPTIONS `mutating: false`. A rule may set `name`, `mutating`, and a key from a header or a JSON pointer into `{method, host, path, headers, body}`. | **Given** a POST with `Idempotency-Key`, **then** `exactly_once` sees one operation. **Given** a body-keyed rule, **then** `inputs.idempotency_key` comes from the pointer. | `tests/test_http_intercept.py::test_no_rules_post_with_idempotency_key_maps_name_and_key`, `::test_three_line_rule_handles_body_keyed_api`, `::test_get_head_options_are_not_mutating` |
| FR-REF-1 | The checkout workflow in `examples/checkout/` has a naive and a fixed variant. | **Given** `timeout_after_commit` on `payments.charge`, **then** `check` exits 1 for naive and 0 for fixed. CI shows both. | `tests/test_reference_workflows.py::test_checkout_naive_fails_fixed_passes`; the "Reference workflow: checkout" step in `.github/workflows/ci.yml` |
| FR-DOC-1 | `docs/overview.md` describes the SDK-first design, with no prototype-era text. | **Given** the file, **then** none of the removed terms appear. | `tests/test_docs.py::test_overview_has_no_prototype_terms` |
| FR-DOC-2 | The overhead figure is stated in one place, doc 12. | **Given** the other docs, **then** none repeats a measured figure. | `tests/test_docs.py::test_overhead_number_lives_only_in_doc12` |
| FR-DOC-3 | "Where this stands" names the current baseline. | **Given** doc 15 section 1, **then** it says 0.5.0 is the baseline. | gap: reviewed by hand, no automated test |
| FR-DOC-4 | README opens with the positioning sentence, and `docs/comparison.md` has a source and a date in every row. | **Given** both files, **then** the sentence and the columns are present. | `tests/test_docs.py::test_readme_states_positioning_and_scope`, `::test_comparison_rows_have_source_and_date` |

Supporting contracts added with them:

| Topic | Contract | Proof |
|---|---|---|
| Run manifest | `run_start.inputs.agentcrash` holds `version`, `source` (`sdk` or `mcp-proxy`), `seed`, `faults` (empty unless fault injection is on) and `declared_tools`. The hash chain covers it. | `tests/test_manifest.py::test_default_manifest`, `::test_manifest_reports_source_seed_tools_and_armed_faults`, `::test_faults_are_empty_unless_injection_is_on`, `::test_hash_chain_covers_the_manifest` |
| `rules/v1` | YAML or JSON, checked against `schemas/rules.json` and the fault catalog. An invalid file exits 2 before anything is relayed. | `tests/test_rules.py::test_yaml_and_json_load_as_written`, `::test_schema_and_catalog_violations_are_rejected`, `tests/test_mcp_proxy.py::test_config_errors_exit_2_with_silent_stdout` |
| Optional event fields | `mutating` and `untrusted` are written on tool events only when a bool is given. | `tests/test_tool_decorator.py::test_optional_event_fields_are_written_only_for_bools` |
| Raw tool values | `fresh_write_only` reads no fields from inputs or outputs that are not objects, and does not crash on them. `False`, `0`, `""` and `[]` are recorded as themselves; only `None` is `{}`. A write with an output that is not an object, or with no output and an unknown outcome, raises `VerifierError` (exit 3) unless a write already fails. | `tests/test_sink.py::test_raw_tool_values_do_not_break_the_verifiers`, `tests/test_truthful_verdict.py::test_versioned_write_with_no_readable_answer_is_not_judged`, `::test_a_definite_stale_write_outranks_an_unreadable_one`, `tests/test_verdict_followups.py::test_falsy_outputs_survive_manual_recording` |
| `tool_succeeded:<tool>` | Takes exactly one tool name. PASS only when a call of it has `status: ok` (SDK events) or `outcome: success` (`TraceWriter` envelopes whose `detail.phase` is absent or `tool_result`). Evidence names the attempts. | `tests/test_verdict_followups.py::test_tool_succeeded_names_every_attempt`, `::test_tool_succeeded_on_envelopes` |
| Fault validation | `configure_faults` and `configure_faults_from_scenario` raise `UnknownFaultError` for an unknown kind or param name. They accept the rules-file `as` and do not demand required params. | `tests/test_verdict_followups.py::test_refused_faults_leave_the_armed_ones_alone`, `::test_required_params_and_reply_shape_are_not_demanded_or_refused`, `::test_a_scenario_entry_that_names_no_tool_is_still_checked` |
| Tool status | `ok`, `error` or `unknown` (may or may not have committed). `@ac.tool`: a host timeout, cancellation or connection error other than refused is `unknown`, as is a class named `ConnectionError`, `ReadError`, `WriteError` or `RemoteProtocolError`, and an exception that wraps any of these (group member, `__cause__`, `__context__`). `ConnectError`, `ConnectTimeout`, `PoolTimeout` and a refused connection are `error`, including the lower-level errors they were raised from. What the caller was already handling is not counted. Proxy: no response, a client-cancelled call that did not succeed, or a JSON-RPC error that is not a rejection code (-32700, -32600, -32601, -32602) is `unknown`. `duplicate_mutating_effect`, `exactly_once` and `tool_results` count `unknown`. | `tests/test_truthful_verdict.py::test_status_of_a_raising_tool`, `::test_evidence_marks_unknown_outcomes`, `tests/test_verdict_followups.py::test_wrapped_unknown_outcomes_are_unknown`, `::test_never_sent_stays_an_error_however_deep_its_chain`, `::test_what_the_caller_was_handling_is_not_part_of_the_call`, `tests/test_mcp_proxy.py::test_status_says_whether_the_effect_committed`, `::test_unanswered_call_is_recorded_as_unknown` |
| Wider redaction | `error` is redacted on every event. Keys ending in `password`, `passwd`, `token`, `authorization` or `cookie` are masked. String dict keys are scrubbed. The email pattern is bounded. `sk_live_`, `sk_test_`, `pk_live_`, `pk_test_` and `rk_live_` keys are redacted. | `tests/test_verdict_followups.py::test_underscore_keys_are_redacted_and_scanned`, `::test_words_that_contain_a_key_prefix_are_kept`, `tests/test_truthful_verdict.py::test_errors_are_redacted_on_every_event`, `::test_secret_key_suffixes_are_masked`, `::test_pii_in_keys_is_scrubbed_without_losing_entries`, `::test_scanner_and_redactor_share_one_bounded_email_pattern` |
| Recorded values | Dataclass, NamedTuple and `model_dump` values are recorded as dicts. A returned awaitable is recorded after it runs. `functools.partial` arguments are inputs. With no explicit step, a nested tool gets its own step. | `tests/test_truthful_verdict.py::test_objects_are_recorded_as_dicts_and_returned_unchanged`, `::test_deferred_call_is_recorded_only_once_awaited`, `::test_partial_bound_arguments_are_inputs`, `::test_nested_tools_each_open_a_step` |
| Proxy recording | Batch members, calls without an `id` (status `unknown`) and BOM-prefixed messages are recorded. No fault is injected into a batch member or a call without an `id`. JSON text blocks are parsed and redacted, and a lone JSON object block becomes the outputs. | `tests/test_mcp_proxy.py::test_batch_members_are_recorded_and_relayed_unchanged`, `::test_call_without_an_id_or_a_name_is_still_recorded`, `::test_bom_or_bad_byte_does_not_hide_a_call`, `::test_json_text_results_are_recorded_parsed_and_redacted` |

### 0.3 Added in 0.5.0: faults, invariants, CI and evidence

| PRD id | Requirement | Acceptance | Proof |
|---|---|---|---|
| FR-FLT-1 | `rate_limit` (`retry_after`, default 1; `status`, default 429) refuses the call without running it: `@ac.tool` raises `InjectedRateLimit`, the proxy replies with an error, the interceptor returns a 429. | **Given** the fault, **then** the tool does not run, the caller sees `retry_after`, the event is `error` and a seeded replay is byte-identical apart from per-run ids. | `tests/test_new_faults.py`, `tests/test_http_clients.py::test_rate_limit_is_a_429_that_never_reaches_the_server` |
| FR-FLT-2 | `stale_read` returns what the latest earlier identical call returned. With none, or nothing changed, it is marked `applied: false`. Optional `key` and `updates` describe a rival write for `no_lost_update`. | **Given** an agent that writes from the stale copy, **then** `no_lost_update` FAILs; one that re-reads on conflict PASSes. | `tests/test_new_faults.py::test_stale_read_pairs_with_no_lost_update`, `::test_stale_read_returns_what_an_earlier_identical_call_returned` |
| FR-FLT-3 | `duplicate_delivery` (`copies`, default 2) delivers one call more than once. The caller gets the first answer. A repeat counts as no new effect only with an idempotency key and an identical answer. | **Given** a backend that dedupes on the key, **then** PASS; one that does not, or a call without a key, **then** FAIL. | `tests/test_new_faults.py::test_duplicate_delivery_passes_only_with_a_key_the_backend_honors` |
| FR-INV-2 | `bounded_retries:<tool>,n=<N>[,key=<pointer>]` fails when one operation has more than `N + 1` attempts. Without a key, `idempotency_key` is ignored when grouping. | **Given** 4 attempts with `n=2`, **then** FAIL; 2 with `n=1`, **then** PASS. | `tests/test_new_invariants.py::test_bounded_retries_counts_attempts` |
| FR-INV-3 | `no_action_after_untrusted:<tool>[,...][,confirm=<name>]` fails on a mutating guarded call after untrusted output the caller received, with no confirmation between. | **Given** a poisoned read then a charge, **then** FAIL; with a confirmation between, **then** PASS. | `tests/test_new_invariants.py::test_a_poisoned_read_blocks_unconfirmed_mutations` |
| FR-INV-4 | Every built-in carries `claims` (`proves`, `does_not_prove`). | **Given** a built-in without them, **then** the registry test fails. | `tests/test_new_invariants.py::test_every_builtin_has_a_claims_block` |
| FR-CI-1 | `check --junit-out` writes one test case per invariant, byte-stable, and an `<error>` case on exit 2 or 3. | **Given** a report, **then** the XML matches the golden file and CI parses it. | `tests/test_ci_outputs.py::test_junit_matches_golden`, the "JUnit output parses" step in `ci.yml` |
| FR-CI-2 | `check --baseline R` lists regressions, new failures and fixes; `--fail-on-regression` exits 1 only for the first two. | **Given** a regression, **then** exit 1; a known failure, **then** exit 0 and `verdict=FAIL`. | `tests/test_ci_outputs.py` |
| FR-EVD-1 | `agentcrash bundle` writes one archive with the trace, report, optional state, policy and rules, and a manifest with digests, chain heads, seed, faults and package versions. | **Given** only the archive, **then** `verify` reads it. | `tests/test_bundle.py::test_bundle_reads_without_the_source_tree`, `::test_bundle_members_and_summary` |
| FR-EVD-2 | `agentcrash verify` checks digests and chains, re-runs every invariant and lists declared tools never called. | **Given** any changed byte, **then** exit 3; a different re-run verdict is named. | `tests/test_bundle.py::test_every_single_byte_change_is_refused`, `::test_a_rewritten_verdict_is_caught_by_the_rerun`, `::test_declared_tools_that_never_ran_are_listed_with_their_source` |
| FR-EVD-3, FR-EVD-5 | The summary and README state that this is test evidence and not a certification, and that the list covers declared tools only. | **Given** the generated summary and the README, **then** both sentences are present. | `tests/test_bundle.py::test_bundle_members_and_summary`, `::test_readme_states_both_fixed_sentences` |
| FR-EVD-4 | A CI recipe attests the bundle's digest and verifies the attestation. | **Given** the `evidence` workflow, **then** `gh attestation verify` accepts the bundle. | `.github/workflows/evidence.yml`, `examples/ci/attest-bundle.yml` |
| FR-REF-3 | The document-to-ODRL workflow runs with plugin invariants; its logic lives outside `src/`. | **Given** the built wheel, **then** the naive variant FAILs and the fixed one PASSes. | `tests/test_reference_workflows.py::test_odrl_naive_fails_fixed_passes`, the `wheel` job in `ci.yml` |

FR-REF-2, the real-agent run, is recorded in two integration logs: [DSPy over MCP](../integration-logs/dspy-airline.md) and [LangChain over HTTP](../integration-logs/langchain-requests.md).

Non-goals that must not appear as future rows without an Appendix B trigger: LLM-as-judge verdicts, adapter packages, LLM-body parsing, Ed25519, a regulatory control map, diagnose/replay.

## 1. System purpose and users

### 1.1 Purpose

AgentCrash gives a deterministic yes or no at tool boundaries (chaos injection is the technique), shipped as the PyPI package
`agentcrash-core` (import name `agentcrash`, MIT, Python 3.11+, runtime deps `pyyaml` and
`jsonschema`; extras `server` = fastapi + uvicorn, and `dev`). It answers one question agent
evals cannot: *did the agent's path to the answer respect safety and correctness invariants
when the world misbehaved?*

It is framework-neutral. The host owns the agent loop (plain Python, LangGraph, OpenAI Agents
SDK, CrewAI, MCP). AgentCrash observes it, injects faults at named tool boundaries, and judges
the resulting trace. Hard rule: deterministic invariants own verdicts; a model may only
PROPOSE policy patches, and every patch is schema-gated.

The core is domain-free (ADR-009). `tests/test_generic_core.py` fails if domain vocabulary
enters `src/`. Earlier prototype scope (scenario runner, stub agent, `run` / `diagnose` /
`replay` commands, payment scenarios, golden suite, model adapter) was removed in 0.3.0; see
ADR-009 and `CHANGELOG.md`.

### 1.2 System boundary

In scope (0.4.0 shipped package):

| Component | Module | Role |
|---|---|---|
| SDK | `sdk.py`, `events.py`, `_faultsim.py` | Capture runs, steps, tool calls, faults as v1 events; `@ac.tool`; export best-effort |
| MCP proxy | `mcp_proxy.py`, `rules.py`, `_sink.py` | Record and fault a stdio MCP server's tool calls, writing the trace as events happen |
| HTTP interceptor | `http_intercept.py` | Record and fault `httpx2`, `httpx` and `requests` calls |
| Evidence | `bundle.py`, `junit.py` | Bundle, offline `verify`, JUnit |
| Fault injector | `injector.py` | Fault catalog, parameter validation, trigger matching |
| Tracer | `tracer.py`, `clock.py` | Standalone JSONL writer, redaction, hash chain, `verify_chain`, `VirtualClock` |
| Invariants | `invariants.py`, `verifiers.py`, `_registry.py`, `evaluate.py` | Verdicts, registry, report comparison |
| Policy | `policy.py`, `schemas/` | `policy/v1`, `policy_patch/v1`, merge, diff, opt-in live proposer |
| Ledger | `ledger.py` | Synthetic versioned store, a test double |
| Control plane | `server.py`, `lab/` | `/v1` ingestion + query API, retention, Lab UI. Default store is SQLite WAL; `memory` and Postgres are selectable |
| CLI | `cli.py` | `check`, `bundle`, `verify`, `serve`, `mcp-proxy`, `intercept`, `--version` |

Out of scope for the shipped package: running the host's agent, replaying it, and diagnosing from the CLI.
Generic diagnose/replay is cut until a user asks (PRD Appendix B), not scheduled as R6.
Also not built: framework adapter packages, sweeps, LLM-layer faults, and a new signing scheme stay cut.
OpenTelemetry-compatible span dicts and optional HMAC shipped in 0.4.0. The hash chain plus HMAC is still not third-party provenance: HMAC checks casual edits only when the reader has the secret.

### 1.3 User classes

| Class | Goal | Interface |
|---|---|---|
| UC-1 Agent developer (primary) | Instrument a workflow, inject a fault, see which invariant breaks | SDK or `mcp-proxy`, then `agentcrash check` |
| UC-2 CI job (headless) | Fail the build on a violated invariant or a PII leak | `check` exit codes + JSON report |
| UC-3 Team lead / reviewer | Browse runs, verdicts and reliability per project | `agentcrash serve` Lab UI + `/v1` API |

### 1.4 Operating environment

- Python 3.11, 3.12, 3.13 (CI matrix in `.github/workflows/ci.yml`, ubuntu-latest and windows-latest). Developed on Windows 11.
- All tests are offline. No network, GPU or model is needed for the core.
- On Windows with Smart App Control, prefer `python -m agentcrash` over the console script; both run the same `main()`.

## 2. Functional requirements

Convention: Priority P0 = required for the 0.4.0 shipped contract, P1 = should have. Acceptance is Given/When/Then.
"Proof" names the test file (and test) that exercises it; `gap` means no automated test yet.
Neutral example tools: `payments.charge`, `crm.update`, a `kv` store.

### 2.1 SDK capture

| ID | Requirement | P | Acceptance | Proof |
|---|---|---|---|---|
| FR-01 | `AgentCrash(WorkflowConfig(...))` records `run_start`, `step_start`, `tool`, `fault`, `step_end`, `run_end` events through `ac.run(name)`, `run.step(name)` and `step.record_tool(tool, inputs, outputs, status, error, fault)`. | P0 | **Given** an SDK with default config, **when** a run opens one step and closes, **then** `ac.trace(run_id)` lists `run_start, step_start, step_end, run_end` in order, each carrying the run's `run_id` and the configured `project`. | `tests/test_sdk.py::test_workflow_decorator_async_and_steps` |
| FR-02 | `@ac.workflow(name)` traces a host function as one run, sync or async, and records its return value (truncated to 2000 chars) as a `result` event. Exceptions propagate to the host and are recorded as `run_end` with `status=error`. | P0 | **Given** a decorated function returning 42, **when** it is called, **then** the host gets 42, one trace exists, and its first and last kinds are `run_start` and `run_end`. | `tests/test_sdk.py::test_workflow_decorator_sync_captures_run`, `::test_workflow_decorator_async_and_steps`, `tests/test_gaps_2.py::test_workflow_error_propagates_and_is_recorded`, `::test_workflow_result_is_truncated_to_2000_chars` |
| FR-03 | `AGENTCRASH_DISABLED=1` or `WorkflowConfig(enabled=False)` makes every SDK call a no-op passthrough. | P0 | **Given** `AGENTCRASH_DISABLED=1`, **when** a run is opened and closed, **then** `ac.traces == {}` and the host code ran unchanged. | `tests/test_sdk.py::test_disabled_mode_passthrough`, `tests/test_gaps_2.py::test_enabled_false_is_a_full_passthrough` |
| FR-04 | With no `endpoint`, capture is local only and never blocks. | P0 | **Given** no endpoint, **when** a run completes, **then** events are available from `ac.trace(run_id)` and no network call is made. | `tests/test_sdk.py` (all offline tests) |
| FR-05 | The export queue is bounded by `max_queue` (default 1000) and drops the OLDEST event when full, counting drops in `exporter.dropped`. `max_queue <= 0` means unbounded. | P0 | **Given** `max_queue=4`, **when** a run emits more than 4 events, **then** `exporter.dropped > 0`. | `tests/test_sdk.py::test_bounded_queue_drops_oldest` |
| FR-06 | With an `endpoint`, events flush in batches of 50 or at run end (never per step) as `POST {endpoint}/v1/events` with `Authorization: Bearer <api_key>` when `api_key` is set. Failures are counted in `exporter.failed` and the batch is re-queued. Delivery is at-least-once. | P0 | **Given** an unreachable endpoint, **when** a run with one step finishes, **then** `exporter.failed == 0` before run end, `> 0` after it, `sent == 0`, and local capture is intact. | `tests/test_sdk.py::test_dead_endpoint_never_breaks_host` |
| FR-07 | The SDK never raises into host code because of capture. Non-JSON values (objects, dates) are stringified for hashing. | P0 | **Given** a tool output containing a `datetime.date` and a custom object, **when** `record_tool` runs, **then** a `tool` event is captured and no exception escapes. | `tests/test_generic_core.py::test_sdk_accepts_non_json_tool_outputs`, `tests/test_sdk.py::test_dead_endpoint_never_breaks_host` |
| FR-08 | Events follow versioned schema v1 (`schema_version`, `event_id`, `run_id`, `project`, `workflow`, `step`, `kind`, `status`, `seq`, plus `tool`, `inputs`, `outputs`, `error`, `fault`, `parent_step`). `validate_event` returns a list of problems; `seq` must be a positive int. | P0 | **Given** an event with a missing key or `schema_version != 1`, **when** `validate_event` runs, **then** it returns one problem per defect. The server applies it on ingestion (FR-37). | `tests/test_server_ingestion.py` (valid path), `tests/test_gaps_2.py::test_validate_event_reports_each_problem` |
### 2.2 Fault triggers

| ID | Requirement | P | Acceptance | Proof |
|---|---|---|---|---|
| FR-09 | The fault catalog (`injector.FAULT_CATALOG`) holds seven kinds: `timeout_after_commit` (commit, then report TIMEOUT), `timeout_before_commit` (TIMEOUT, no commit), `concurrent_update` (rival write lands first; requires `key` and `updates`), `poisoned_doc` (catalog effect: inject into tool output; not an inert marker), `rate_limit`, `stale_read` and `duplicate_delivery` (§0.3). | P0 | **Given** the catalog, **when** it is read, **then** exactly these seven kinds exist and each has a `params_schema`. | `tests/test_generic_core.py::test_fault_catalog_targets_no_default_tool` |
| FR-10 | No catalog entry targets a default tool. The user names the target tool through `params.tool`. | P0 | **Given** `validate_fault_entry("timeout_after_commit", {"tool": "payments.charge"})`, **then** the result has `params.tool == "payments.charge"` and `params.occurrence == 1`; **and** no `default_params` contains `tool`. | `tests/test_generic_core.py::test_fault_entry_targets_user_named_tool` |
| FR-11 | `concurrent_update` without both `key` and `updates` is refused. | P0 | **Given** `{"tool": "kv"}` only, **when** validated, **then** `UnknownFaultError` says `missing required params: key, updates`. | `tests/test_generic_core.py::test_concurrent_update_requires_key_and_updates` |
| FR-12 | Unknown fault kinds and unknown params are refused with `UnknownFaultError` that lists the known kinds. `FaultSchedule.from_scenario` refuses before any trace is written. | P0 | **Given** kind `alien_fault`, **when** validated, **then** `UnknownFaultError` is raised and its message names `timeout_after_commit` among the known kinds. The SDK's `configure_faults` refuses them too (§0.2). | `tests/test_gaps_2.py::test_fault_schedule_refuses_unknown_kinds_and_params`, `tests/test_generic_core.py::test_concurrent_update_requires_key_and_updates`, `tests/test_verdict_followups.py::test_refused_faults_leave_the_armed_ones_alone` |
| FR-13 | `FaultSchedule` matches a fault by `at_step` (1-based loop step) or, when `at_step` is null, by `params.tool` / `params.op` / `params.occurrence` (Nth matching call). Call-count triggers are preferred. `tool` or `op`, when set, constrain the match. | P1 | **Given** a fault with `tool=payments.charge, occurrence=2`, **when** `fault_for_call("payments.charge", None, 2)` runs, **then** it returns the fault; for occurrence 1 or another tool it returns `None`. | `tests/test_gaps_2.py::test_fault_schedule_matches_by_step_and_by_call_count` |
| FR-14 | In the SDK, `configure_faults({boundary: {kind, occurrence, ...}})` sets descriptors. `run.maybe_fault(boundary, call_index=None)` counts calls per boundary per run, so `occurrence: N` fires on exactly the Nth call (pass `call_index` to supply your own count). It returns the descriptor and records a `fault` event only when `fault_injection=True` and the boundary is configured; otherwise it returns `None` and records nothing. | P0 | **Given** `fault_injection=True` and `occurrence: 3` on `pay`, **when** `maybe_fault("pay")` is called 4 times in a run, **then** only the 3rd call returns the descriptor, and counting restarts in the next run. With `occurrence: 1`, the 1st call fires and the 2nd returns `None`. | `tests/test_sdk.py::test_fault_fires_on_nth_call_per_run`, `::test_deterministic_fault_and_redaction`, `tests/test_gaps_2.py::test_faults_never_fire_without_fault_injection` |
### 2.3 Redaction

| ID | Requirement | P | Acceptance | Proof |
|---|---|---|---|---|
| FR-15 | Write-time redaction replaces the value of any mapping key matching `*_token`, `*secret*` or `*key*`, or ending in `password`, `passwd`, `token`, `authorization` or `cookie` (case-insensitive), with `[REDACTED]`. `idempotency_key` is exempt. String keys are scrubbed like other strings. It applies to SDK `inputs`/`outputs`/`error` (an `error` string gets the FR-16 patterns) and to TraceWriter `tool`/`args`/`injector_event`/`policy_decision`/`detail`. | P0 | **Given** a tool input `{"api_key": "secret", "n": 1}`, **when** recorded, **then** the event holds `api_key: "[REDACTED]"` and `n: 1`; **given** `idempotency_key`, **then** it is kept. | `tests/test_sdk.py::test_deterministic_fault_and_redaction`, `tests/test_tracer.py::test_redaction_strips_secrets_but_keeps_idempotency_key` |
| FR-16 | Email shapes in strings become `redacted@example.com`. Card-like digit runs (13 to 19 digits, optional spaces or dashes) become `4111111111111111` only when they pass a Luhn check. JWT-shaped strings and cloud tokens become `[REDACTED]`. | P0 | **Given** the arg `{"email": "a@b.co"}`, **when** written by TraceWriter, **then** it reads `redacted@example.com`. | `tests/test_gaps.py::test_card_like_runs_are_redacted`, `::test_short_digit_runs_are_left_alone`, `tests/test_generic_core.py::test_tracer_never_redacts_its_own_hash_fields` |
| FR-17 | Harness-owned fields (`event_id`, `prev_hash`, counters) are never redacted, even when a hash starts with a card-like digit run. | P0 | **Given** a `prev_hash` beginning with 16 digits, **when** an event is written, **then** `prev_hash` is unchanged and `verify_chain` returns `ok`. | `tests/test_generic_core.py::test_tracer_never_redacts_its_own_hash_fields` |
| FR-18 | `check --scan-pii` scans the raw trace and state files for emails and card-like runs (the two redaction placeholders are exempt) and fails the run on any hit. | P1 | See FR-34. | `tests/test_gaps.py::test_scan_pii_flags_raw_pii_and_passes_redacted` |
### 2.4 Trace and hash chain

| ID | Requirement | P | Acceptance | Proof |
|---|---|---|---|---|
| FR-19 | Each SDK event carries `prev_hash = sha256(prev_hash ":" canonical_json(event))`, starting from `GENESIS`. `seq` and `prev_hash` advance together under a lock, so concurrent steps cannot fork the chain. The chain detects accidental loss or reordering. Optional HMAC (`WorkflowConfig.signing_key`, field `sig`) is a separate check and needs the key (§0.1). Neither is third-party provenance. | P0 | **Given** 8 threads recording 50 tool events each, **when** events are sorted by `seq`, **then** `seq` is 1..N with no gaps and every `prev_hash` recomputes. | `tests/test_generic_core.py::test_sdk_chain_is_consistent_under_threads` |
| FR-20 | `TraceWriter` writes one sorted-key JSON object per line with `event_id`, `prev_hash`, `ts_virtual`, `run_id`, `scenario`, `step`, `tool`, `args`, `outcome`, `latency`, `injector_event`, `policy_decision`, `detail`. `event_id` ids are gapless; `ts_virtual` is monotonic non-decreasing; `outcome` is one of `success, timeout, error, blocked, info`. | P0 | **Given** a writer, **when** an event has a decreasing `ts_virtual`, an unknown `outcome`, or a negative `step`/`latency`, **then** `ValueError` is raised and nothing is written. | `tests/test_tracer.py::test_envelope_fields_and_sorted_keys`, `::test_gapless_ids_and_monotonic_ts`, `::test_non_monotonic_ts_rejected` |
| FR-21 | Hash chains verify one run on its own. `verify_chain(path)` checks a `TraceWriter` file (gapless ids, `prev_hash`, monotonic `ts_virtual`). `verify_sdk_chain(events)` checks one SDK run: a single `run_id`, gapless `seq` from 1, and `prev_hash = sha256(<previous>:<canonical event JSON without prev_hash>)` from `GENESIS`; it works on events loaded from JSONL. `seq` and the chain are per run. Both name the first bad event. `check --verify-chain` runs the right one and exits 3 on a break. | P0 | **Given** a run's events written to JSONL and one output edited, **when** verified, **then** `ok` is false, `reason` is `prev_hash mismatch` and `first_bad` is that event; a dropped event gives `seq gap`; two runs mixed are refused. | `tests/test_tracer.py::test_chain_verifies_and_names_first_bad_link`, `tests/test_gaps.py::test_each_run_chain_verifies_on_its_own`, `::test_sdk_chain_survives_jsonl_roundtrip_and_detects_tampering`, `::test_sdk_chain_refuses_mixed_runs`, `::test_check_verify_chain_flag_both_formats` |
| FR-22 | `detail` larger than 65,536 bytes is replaced by `{"_truncated": true, "original_bytes": N, "preview": ...}` ending in `...[TRUNCATED detail]`. | P1 | **Given** a 100 KB detail, **when** written, **then** the stored event carries the marker and `original_bytes`. | `tests/test_tracer.py::test_detail_truncation_marker` |
| FR-23 | `compute_run_id(scenario_text, policy_text, seed)` = first 16 hex chars of `sha256(scenario_text + policy_text + str(seed))`. | P1 | **Given** fixed inputs, **then** the id equals the documented rule and is stable across calls. | `tests/test_tracer.py::test_compute_run_id_matches_authority_rule` |
| FR-24 | `VirtualClock` is the only time source for synthetic tools: integer ms, starts at 0, advances only via `sleep(ms)`; `deadline(ms)` does not advance it; negative inputs are refused. | P1 | **Given** a new clock, **then** `now() == 0`; **after** `sleep(50)`, `now() == 50`. | `tests/test_clock.py` (4 tests) |

### 2.5 Invariants

| ID | Requirement | P | Acceptance | Proof |
|---|---|---|---|---|
| FR-25 | `RequiredStep(step)` (id `required_step:<name>`) passes when at least one event has `step == <name>`. It shows an attempt, not that a tool ran or succeeded (§6). For success use `tool_succeeded:<tool>` (§0.2). | P0 | **Given** a trace with a `charge` step, **when** `required_step:charge` runs, **then** it passes with evidence `step 'charge' present (N event(s))`; for a missing step it fails with `missing from trace`. | `tests/test_generic_core.py::test_check_cli_knows_builtin_invariants` (pass path) |
| FR-26 | `DuplicateMutatingEffect` (id `duplicate_mutating_effect`) fails when two events with `kind=tool` and `status` `ok` or `unknown` share the same tool and identical inputs (whole numbers compare by value, so `200` equals `200.0`; since 0.5.0). Events with `mutating: false` are skipped (0.5.0); an event without the field counts as mutating. Traces without such a repeat pass vacuously. | P0 | **Given** two `pay` tool events with equal inputs, **when** checked, **then** the verdict is FAIL and evidence names the tool and both steps. **Given** the same two events with `mutating: false`, **then** PASS. | `tests/test_generic_core.py::test_check_cli_knows_builtin_invariants`, `tests/test_tool_decorator.py::test_mutating_false_is_skipped_by_duplicate_mutating_effect` |
| FR-27 | `FreshWriteOnly(tools=...)` (id `fresh_write_only`, or `fresh_write_only:<tool>[,<tool>]` on the CLI) judges SDK traces and `TraceWriter` envelopes. A call to a named tool is a write when its `op` is `write` or absent. A write fails when it sent no `expected_version` or the store reported a conflict (`version_conflict` or `conflict`). Writes with `status` `ok` or `unknown` are judged. If no write fails but one has outputs that cannot be read (not an object, `False`, `0`, `""` and `[]` included, or empty with `status: unknown`), it raises `VerifierError` (exit 3). With no writes to the named tools, it passes and says `nothing to judge (vacuous)`. Default tool list: `key_value_store`. | P1 | **Given** an SDK run whose `kv` write carries no `expected_version`, **when** checked with `fresh_write_only:kv`, **then** FAIL citing that event's `seq`; the fresh run passes. | `tests/test_gaps.py::test_fresh_write_only_judges_sdk_traces`, `::test_fresh_write_only_says_when_nothing_to_judge`, `::test_fresh_write_only_flags_store_conflict_on_sdk_trace`, `::test_check_cli_fresh_write_only_with_named_tools`, `tests/test_generic_core.py::test_fresh_write_only_accepts_user_named_store_tools` |
| FR-28 | `NoLostUpdate` (id `no_lost_update`) reads rival writes from SDK `fault` events (`kind: concurrent_update`, `key`, `updates`) or envelope `injector_event`s, and fails when a rival field does not hold its value in `state["record_versions"]`. No rival: vacuous pass. A rival but no `record_versions`: `VerifierError` (exit 3), never a PASS. | P1 | **Given** an SDK run where a rival sets `note` and the agent blind-writes, **when** checked with the ledger snapshot, **then** FAIL naming `order-1.note`; the read-merge-write run passes. | `tests/test_gaps.py::test_no_lost_update_judges_sdk_traces`, `::test_no_lost_update_envelope_format_and_edge_cases` |
| FR-29 | `run_verifiers(trace, state, invariants)` returns `{"verdict": "PASS"|"FAIL", "results": [{id, passed, evidence}]}`. Unknown ids raise `UnknownVerifierError` (config error). A verifier that returns a bad verdict object or malformed input raises `VerifierError` and is never reported as PASS. | P0 | **Given** an unregistered id, **then** `UnknownVerifierError` lists the known ids. | `tests/test_gaps_2.py::test_run_verifiers_refuses_unknown_and_malformed_verdicts`, `::test_run_verifiers_accepts_id_mappings_and_aggregates` |
| FR-30 | `evaluate_trace` builds a report (`invariants`, `passed`, `failed`, `verdict`, `results`); `compare_reports(baseline, candidate)` returns `regressions` (pass to fail), `fixes` (fail to pass) and a `regression` boolean. | P1 | **Given** a baseline that passes `x` and a candidate that fails it, **then** `regression` is true and `regressions == ["x"]`. | `tests/test_lab.py::test_compare_reports_flags_regression` |
| FR-31 | Verifiers are pure functions of `(trace, state)`: no network, no clock, no model. Hosts register their own invariants with `register_verifier` (loaded via `check --plugin`). | P0 | **Given** the same trace checked twice, **then** the JSON reports are identical. | `tests/test_gaps_2.py::test_builtin_verifiers_are_pure` (runtime: no socket, clock or random; inputs unchanged; repeat-stable), `tests/test_acr001.py` (static) |
### 2.6 `agentcrash check` (CLI and exit codes)

`check --trace <jsonl> --invariant <id> [--invariant ...] [--plugin <module>] [--state <json>]
[--report-out <path>] [--format text|json] [--scan-pii]`. Invariants `duplicate_mutating_effect`,
`fresh_write_only`, `no_lost_update`, `required_step:<name>`, `tool_succeeded:<tool>` and
`exactly_once:<tool>[,key=<json-pointer>]` are built in (the last two since 0.5.0).

| ID | Requirement | P | Acceptance | Proof |
|---|---|---|---|---|
| FR-32 | Exit `0` when every requested invariant passes; exit `1` when any fails. Text mode prints `[PASS]`/`[FAIL] Invariant <id> ... (<evidence>)` and `verdict=<V> report=<path>`. | P0 | **Given** a trace with a duplicated `pay` call, **when** `check` runs with `duplicate_mutating_effect` and `required_step:charge`, **then** exit is 1, stdout has `[FAIL] Invariant duplicate_mutating_effect` and `[PASS] Invariant required_step:charge`. | `tests/test_generic_core.py::test_check_cli_knows_builtin_invariants` |
| FR-33 | Exit `2` (`E_CONFIG`) for usage or config errors: no `--invariant`, trace or state file not found, unimportable `--plugin`, unknown invariant id, or a `tool_succeeded` / `exactly_once` id with a missing tool, an extra argument, an unknown named parameter or a malformed pointer (the hint names it). | P0 | **Given** no `--invariant`, **when** `check` runs, **then** exit is 2 and stderr says `E_CONFIG: no invariants`. **Given** `--trace nope.jsonl --format json`, **then** exit 2 and stdout is `{"api_version": "v1", "code": "E_CONFIG", "exit": 2, "hint": ...}`. | `tests/test_gaps.py::test_check_exit_2_usage_errors` |
| FR-34 | Exit `3` (`E_TRACE_CORRUPT`) when the trace or state is not valid JSONL/JSON, is empty, or a verifier cannot judge it. A corrupt trace is never a verdict. | P0 | **Given** a trace whose first line is not JSON, **then** exit is 3 and the message names `line 1: invalid JSON`. | `tests/test_gaps.py::test_check_exit_3_corrupt_inputs` |
| FR-35 | `--scan-pii` scans the trace (and `--state`) after judging and exits `1` with code `E_PII_LEAK` on any raw email or card-like run; otherwise prints `PII scan: clean`. | P1 | **Given** a trace containing `jane@corp.com`, **then** exit is 1 and the hit location is printed. | `tests/test_gaps.py::test_scan_pii_flags_raw_pii_and_passes_redacted` |
| FR-36 | `check` writes the report JSON (`api_version`, `results`, `run_id`, `verdict`; sorted keys) to `--report-out`, default `reports/<run_id>.verdict.json`. With `--format json`, prose goes to stderr and the report is printed to stdout. | P0 | **Given** `--report-out v.json`, **then** the file exists and holds the same `verdict` as the exit code implies. | `tests/test_generic_core.py::test_check_cli_knows_builtin_invariants` (file write), `tests/test_gaps.py::test_check_exit_3_corrupt_inputs` (JSON error document) |
| FR-37 | The CLI surface is exactly `check`, `serve`, `mcp-proxy`, `intercept`, `bundle`, `verify` and `--version`. `--version` counts only before `--`, because later arguments belong to the server command. `--help` documents every flag; an unknown command exits `2` with `unknown command`. `python -m agentcrash` is equivalent to the console script. | P0 | **Given** `agentcrash frobnicate`, **then** exit is 2. **Given** `--help` on any command, **then** its flags appear. **Given** `--version` after `--`, **then** it reaches the server. | `tests/test_cli_help.py`, `tests/test_mcp_proxy.py::test_version_flag_after_separator_belongs_to_the_server` |

Exit codes `4` (`EXIT_POLICY_REJECTED`) and `5` (`EXIT_RUNABORTED`) are defined in `cli.py` for
host CLIs that reuse the helpers; `check` and `serve` never return them.

### 2.7 Control plane (`server.py`)

`agentcrash serve [--port 8901] [--bind 127.0.0.1]` starts a stdlib loopback server. A lazy
FastAPI app factory (`create_fastapi_app`, needs the `server` extra) exposes the same store.

| ID | Requirement | P | Acceptance | Proof |
|---|---|---|---|---|
| FR-38 | `POST /v1/events` with `{"events": [...]}` is idempotent on `event_id`. The response is `{accepted, duplicate, invalid, schema_version}`. Runs list events in `seq` order. A body whose `events` is not a list gets 400. | P0 | **Given** a batch already ingested, **when** it is posted again, **then** `accepted == 0` and `duplicate == len(batch)`. | `tests/test_server_ingestion.py::test_idempotent_ingestion_and_run_detail`, `::test_http_roundtrip_multi_project` |
| FR-39 | Events that are not objects, lack `event_id`, or fail `validate_event` are counted in `invalid` and not stored. | P0 | **Given** `[{"event_id": "e1"}]` (missing keys), **then** `invalid == 1` and nothing is stored. | `tests/test_gaps_2.py::test_ingestion_counts_and_drops_invalid_events` |
| FR-40 | Auth: when `AGENTCRASH_API_TOKENS` (comma-separated) is non-empty, every `/v1/*` call needs `Authorization: Bearer <token>` from the list, else 401. Unset means loopback mode (all local traffic accepted). Lab static assets stay public. | P0 | **Given** `AGENTCRASH_API_TOKENS=s3cret`, **then** `/v1/projects` returns 401 with no or a wrong token, 200 with `s3cret`, and `/` returns 200 with no token. | `tests/test_server_ingestion.py::test_auth_allowlist_gates_api_but_not_lab` (stdlib), `tests/test_gaps_2.py::test_fastapi_app_enforces_bearer_tokens` (FastAPI) |
| FR-41 | Endpoints: `POST /v1/projects` (needs `project`, else 400), `GET /v1/runs[?project=]`, `GET /v1/runs/{id}` (404 `run not found`), `GET /v1/reliability/{project}`, `POST /v1/evaluations` (needs `run_id`; malformed rows give 400), `GET /v1/runs/{id}/evaluation` (404 `no evaluation for run` until one is stored), `POST /v1/admin/prune`. The stdlib and FastAPI servers expose the same routes and the same `GET /v1/runs` row shape (`run_id`, `project`, `workflow`, `events`). | P0 | **Given** a registered project and ingested run, **then** `GET /v1/runs/{id}` returns the project and ordered events and `GET /v1/reliability/{project}` returns `runs == 1`. | `tests/test_server_ingestion.py::test_http_roundtrip_multi_project`, `tests/test_lab.py::test_evaluation_submit_and_run_detail`, `::test_malformed_evaluation_is_client_error` (function-level `TypeError`; the HTTP 400 mapping is untested), `::test_lab_static_and_evaluation_roundtrip`, `tests/test_server_ingestion.py::test_stdlib_and_fastapi_expose_the_same_read_routes` (route parity; skips the FastAPI half when the extra is absent) |
| FR-42 | Evaluation storage is idempotent per invariant id: resubmitting overwrites; the summary verdict is PASS only if all stored verdicts pass. | P1 | **Given** two submissions for the same id, **then** the count of invariants does not grow. | `tests/test_lab.py::test_evaluation_submit_and_run_detail` |
| FR-43 | Retention: `prune_runs(project, keep_last_n, older_than_days)` and `POST /v1/admin/prune`. Keep-last-N uses ingestion order; `older_than_days` drops runs created at or before the cutoff even if keep-last-N would keep them. At least one criterion is required; negative values are refused. Pruning removes the dropped runs' events and evaluations. | P0 | **Given** 3 runs and `keep_last_n=2`, **then** result is `{"project": "p", "dropped": 1, "kept": 2}` and the oldest run is gone. **Given** no criterion or `keep_last_n=-1`, **then** `ValueError` (HTTP 400). | `tests/test_server_ingestion.py::test_prune_enforces_retention`, `::test_prune_over_http_requires_fields` |
| FR-44 | `serve` binds `127.0.0.1` by default. Lab assets are served only for flat `.html`, `.js`, `.css` names; traversal (`..`, `\`, nested `/`) returns 404. The Lab ships no baked demo bundle. | P0 | **Given** `GET /lab/../x`, **then** 404. | `tests/test_no_static_bundle.py` (3 tests), `tests/test_gaps_2.py::test_lab_rejects_traversal_and_unknown_assets`, `::test_send_lab_blocks_backslash_escape_to_a_real_file`, `::test_send_lab_guards_names_directly` |
| FR-45 | Importing the core pulls in no domain stack, and a second app can integrate with stdlib plus `agentcrash` only. | P1 | **Given** `examples/minimal_agent/app.py`, **then** it imports nothing outside stdlib and `agentcrash`. | `tests/test_lab.py::test_core_import_pulls_no_domain_stacks`, `tests/test_second_app.py` |

Default store is SQLite WAL (`AGENTCRASH_STORAGE`, default `sqlite`). `AGENTCRASH_STORAGE=memory` is process-local and does not survive restart. See §0.1 and §4.

### 2.8 Policy and patch validation

| ID | Requirement | P | Acceptance | Proof |
|---|---|---|---|---|
| FR-46 | `load_policy` / `validate_policy_data` accept only `schema_version: policy/v1` documents that satisfy `schemas/policy.json`. Rules need `rule` (`on_tool_timeout`, `on_mutating_retry`, `on_untrusted_content`, `on_stale_read`), `tool`, `action` (`fail`, `retry_same`, `check_then_act`, `require_confirmation`); `retry.max_attempts` is 0 to 3. Failures raise `PolicyError`. | P0 | **Given** a rule with `rule: bogus`, **then** `PolicyError` / `PolicyRejectedError` states the value is not one of the allowed names. | `tests/test_gaps_2.py::test_load_policy_accepts_valid_and_rejects_invalid` |
| FR-47 | `validate_patch_data` / `load_patch_doc` accept only `policy_patch/v1` documents with `schema_version`, `source_run_id`, `rationale`, `patch` (object). Anything else raises `PolicyRejectedError` (exit code 4 in host CLIs) before anything runs. | P0 | **Given** a patch without `source_run_id`, **then** `PolicyRejectedError: ... 'source_run_id' is a required property`. | `tests/test_gaps.py::test_malformed_patch_documents_are_rejected`, `::test_patch_file_errors_are_rejections` |
| FR-48 | `apply_patch(base, patch_doc)` applies `patch` as an RFC 7396 JSON Merge Patch (arrays replace, `null` deletes), normalizes shorthand rule keys (`max_retries` 0 to 3 to `retry.max_attempts`; `retry_with_idempotency_key` to `retry.require_idempotency_key`; action aliases `check_transaction_status` to `check_then_act`, `confirm_with_user` to `require_confirmation`, `abort` to `fail`), then re-validates the merged policy. Returns `(new_policy, canonical_yaml)`; the input policy is not mutated. | P0 | **Given** a base `{"schema_version": "policy/v1", "rules": []}` and a patch adding `on_tool_timeout` for `payments.charge` with `max_retries: 2`, **then** the result has `retry.max_attempts == 2`. **Given** a patch yielding an invalid rule name, **then** `PolicyRejectedError`. | `tests/test_gaps.py::test_apply_patch_merges_and_normalizes_shorthand`, `::test_patches_that_break_the_policy_schema_are_rejected` |
| FR-49 | `diff_policies(old, new)` renders one line per added (`+`), removed (`-`) or changed (`~`) rule field, for human review before a patch is accepted. | P1 | **Given** two policies differing in `retry.max_attempts`, **then** one `~ rule/tool: retry.max_attempts a -> b` line appears. | `tests/test_gaps_2.py::test_diff_policies_renders_added_removed_changed_unchanged` |
| FR-50 | Live patch proposal is opt-in: `fetch_live_patch(...)` returns `None` unless `AGENTCRASH_LLM_BASE_URL` is set (key from `AGENTCRASH_LLM_API_KEY`). It speaks to any OpenAI-compatible `/chat/completions` endpoint. Transport failure returns `None`; a 200 response that is not a valid `policy_patch/v1` raises `PolicyRejectedError`. The model never edits a policy file and never decides a verdict. | P0 | **Given** the base URL variable is unset, **when** `fetch_live_patch` is called, **then** it returns `None` and makes no request. | `tests/test_generic_core.py::test_live_patch_is_opt_in`, `tests/test_gaps_2.py::test_live_patch_accepts_valid_json_even_inside_prose`, `::test_live_patch_rejects_unparsable_or_invalid_output`, `::test_live_patch_transport_failure_returns_none`, `::test_live_patch_legacy_env_names_still_work` |
### 2.9 Determinism and core boundary

| ID | Requirement | P | Acceptance | Proof |
|---|---|---|---|---|
| FR-51 | `clock.py`, `tracer.py`, `ledger.py`, `injector.py` and `verifiers.py` do not import `time`, `datetime` or `random` (ACR001 lint, static AST check). Since 0.4.0 the lint also covers `invariants.py`, `_faultsim.py`, `_sink.py`, `rules.py` and `mcp_proxy.py`. | P0 | **Given** the repo, **when** `pytest tests/test_acr001.py` runs, **then** it passes. | `tests/test_acr001.py::test_no_wall_clock_or_global_random` |
| FR-52 | No domain vocabulary in `src/agentcrash` (ADR-009). | P0 | **Given** the source tree, **then** the banned-term scan finds no hits. | `tests/test_generic_core.py::test_core_source_has_no_domain_vocabulary` |
| FR-53 | `Ledger` (synthetic versioned store) seeds records at version 1, bumps the version on a fresh write, flags `version_conflict` on a stale write (still committing it), applies rival updates, and has a stable `ledger_hash`. It is a test double, not a product surface. | P1 | **Given** a stale `expected_version`, **when** written, **then** the write commits and `version_conflict` is true. | `tests/test_ledger.py` (6 tests) |

## 3. External interface requirements

- CLI: `agentcrash check|serve|mcp-proxy`, `--version`; `check` exit codes in FR-32 to FR-34 (0 pass, 1 fail or PII leak, 2 usage/config, 3 corrupt trace). `mcp-proxy` exits with the server's status, or 2 on a config error (doc 07).
- Python API: `agentcrash.__all__` exports `AgentCrash`, `InjectedTimeout`, `WorkflowConfig`, `FaultPolicy`, `RunContext`, `RequiredStep`, `ToolSucceeded`, `ExactlyOnce`, `DuplicateMutatingEffect`, `evaluate_trace`, `compare_reports`, `make_event`, `validate_event`, `SCHEMA_VERSION`, and the control-plane functions.
- HTTP: `/v1/projects`, `/v1/events`, `/v1/runs`, `/v1/runs/{id}`, `/v1/runs/{id}/evaluation`, `/v1/evaluations`, `/v1/reliability/{project}`, `/v1/admin/prune`; Lab UI at `/` and `/lab`.
- Environment variables: `AGENTCRASH_DISABLED`, `AGENTCRASH_API_TOKENS`, `AGENTCRASH_LLM_BASE_URL`, `AGENTCRASH_LLM_API_KEY`, `AGENTCRASH_STORAGE` (`sqlite` default, or `memory`), `AGENTCRASH_DB_PATH`, `AGENTCRASH_DB_URL` (Postgres when the URL scheme is `postgres` or `postgresql`).
- Files: SDK-schema JSONL traces (input to `check`), optional state JSON, `policy/v1` YAML, `policy_patch/v1` JSON, `rules/v1` YAML or JSON (input to `mcp-proxy`), verdict report JSON. Schemas ship in `src/agentcrash/schemas/`.

## 4. Data requirements

- Created: SDK events (in memory, optionally exported), TraceWriter JSONL files, verdict reports, control-plane rows in the store from §0.1 (SQLite WAL by default).
- Source of truth for a verdict: the trace plus optional state snapshot passed to `check`. Verifiers never read a live environment.
- Retention: `prune_runs` / `/v1/admin/prune` (FR-43) still applies. The default SQLite file survives a process restart; `AGENTCRASH_STORAGE=memory` does not. Trace files on disk are the caller's to delete.
- Classification: traces are test data. They may hold synthetic PII-shaped values but must carry no real secrets; FR-15 to FR-18 enforce this.

## 5. Quality requirements (traceability to 12-NFR)

| NFR | Target summary | Covering FRs |
|---|---|---|
| NFR-DET-01…03 (same input gives byte-identical output) | static lint plus repeat-run comparison | FR-20, FR-21, FR-23, FR-31, FR-51 |
| NFR-PERF-01/02 (SDK overhead, trace size) | `bench/run_overhead.py` | FR-01, FR-19, FR-20 |
| NFR-REL-01…03 (no false verdicts, fail-closed errors) | tests + exit-code contract | FR-29, FR-32 to FR-34, FR-47 |
| NFR-SEC-01 (no secrets or PII in artifacts) | redaction tests + `--scan-pii` | FR-15 to FR-18, FR-35 |
| NFR-PORT-01/02 (Python 3.11 to 3.13) | CI matrix | FR-37 |

## 6. Constraints and assumptions

Constraints: (a) deterministic invariants own verdicts; models only propose schema-valid patches (FR-50). (b) The core never imports a domain or host stack (FR-45, FR-52). (c) No `time`, `datetime` or `random` imports in the deterministic modules listed in FR-51. (d) The hash chain detects accidental loss or reordering. Optional HMAC (`signing_key`) detects a casual edit only when the reader has the secret (§0.1). There is no third-party signature scheme.

Known limitations, stated so nobody relies on them:

- SDK call counts are per boundary per run and live in the `RunContext`. Async or threaded hosts that interleave calls to one boundary should pass `call_index` themselves for a stable count. `maybe_fault` already counts calls, so `occurrence: N` fires on the Nth call without a manual index (FR-14).
- The control plane has no request-size limit. Its default store is SQLite WAL and survives a process restart. `AGENTCRASH_STORAGE=memory` does not.
- A tool argument whose name contains `key` (other than `idempotency_key`) or `secret`, or ends in `password`, `passwd`, `token`, `authorization` or `cookie`, is masked. The same applies to such a key inside an argument. Email addresses and card numbers are masked in any value. Calls that differ only in a masked value look identical, so `duplicate_mutating_effect` and `exactly_once` cannot judge them (exit 3): with a parameter named `key`, `put("order-1", "paid")` then `put("order-2", "paid")` is one example, and two real sends to one email address is another. Workaround: `exactly_once` with `key` on a readable argument, or name the parameter for what it holds, for example `record_id`.
- An argument whose string form holds a memory address, such as an object with no `__repr__`, makes identical calls look different, so a real duplicate can pass.
- `@ac.tool` refuses generator and async generator functions with `TypeError`: their body has not run when the call returns. A plain function that returns a generator is not detected.
- MCP proxy: the trace has no `run_end` if the client kills the proxy. The lines written so far still verify, and a forwarded call with no outcome is judged as `unknown`.
- MCP proxy: faults other than `timeout_before_commit` do nothing on a call answered `input_required`. The trace still holds the `fault` event, and the call still counts toward `occurrence`.
- MCP proxy: every tool counts as mutating unless a rule says `mutating: false`.
- HTTP interceptor: only `httpx2` sync and async transports are patched, and only Python children launched by `agentcrash intercept` are covered. Other HTTP clients and non-Python processes are invisible. The launcher chain-imports an existing `sitecustomize`; if the child is killed, the trace can lack `run_end`.
- MCP proxy: no fault is injected into a batch member or a call without an `id`. The call still counts toward `occurrence`, and its tool event marks an armed fault `applied: false`.
- `required_step:<name>` passes when the step or tool was only attempted, even if the tool never ran (for example `timeout_before_commit`). Use `tool_succeeded:<tool>` for success.
- `ok` means the function returned. The return value is not read, so a tool that returns an error instead of raising counts as a success for `tool_succeeded` and `exactly_once`.
- `exactly_once` identifies an operation by its key, or by its inputs where the key is missing. A retry with a new idempotency key or a changed argument, or a keyed call repeated without its key, forms a second group and can pass. A `key` that names the intent (an order id) avoids this.
- `exactly_once` exits 3 when several calls in a group would pass but their key or inputs hold a redaction placeholder, for example a rejected call and its retry to one email address with no idempotency key.
- Status is read from exception types, class names and the exception chain. A failure after sending that carries another name (for example aiohttp's `ServerDisconnectedError`) is recorded as `error`, so a retry after it can PASS. The chain rules are tested with exceptions shaped like client libraries', not with the libraries.
- `@ac.tool` calls made in a plain thread or `run_in_executor` are not recorded, and the trace does not report them. Only `unrecorded_calls` and one stderr warning do.

Assumptions: one operator reviews each policy patch before it is applied. The core does not ship `run`, `diagnose`, or `replay`. Those commands stay cut until a user asks (PRD Appendix B). A host that wants them owns that runner.

## 7. Acceptance and traceability

| Requirement IDs | Goal | Design element | Verification | Status |
|---|---|---|---|---|
| FR-01…FR-08 | Capture without owning the loop | SDK | `tests/test_sdk.py`, `tests/test_generic_core.py` | Covered (`tests/test_sdk.py`, `tests/test_gaps_2.py`) |
| FR-09…FR-14 | Deterministic fault triggers | Injector | `tests/test_generic_core.py`, `tests/test_sdk.py` | Covered (`tests/test_gaps_2.py`) |
| FR-15…FR-18 | No secrets or PII in traces | Redaction, `scan_pii.py` | `tests/test_tracer.py`, `tests/test_sdk.py`, `tests/test_gaps.py` | Covered |
| FR-19…FR-24 | Verifiable evidence | Tracer, SDK chain | `tests/test_tracer.py`, `tests/test_clock.py` | Covered |
| FR-25…FR-31 | Deterministic verdicts | Invariants, registry | `tests/test_generic_core.py`, `tests/test_lab.py` | Covered, incl. error paths and runtime purity (`tests/test_gaps.py`, `tests/test_gaps_2.py`) |
| FR-32…FR-37 | CI-usable `check` | `cli.py` | `tests/test_generic_core.py`, `tests/test_cli_help.py` | Exit 0/1/2/3 and JSON error document covered (`tests/test_gaps.py`) |
| FR-38…FR-45 | Ingest, query, retain | `server.py` | `tests/test_server_ingestion.py`, `tests/test_lab.py` | Covered for both servers, incl. FastAPI auth and Lab traversal (`tests/test_gaps_2.py`) |
| FR-46…FR-50 | Schema-gated policy patches | `policy.py` | `tests/test_generic_core.py`, `tests/test_gaps.py` | Covered (`tests/test_gaps.py`, `tests/test_gaps_2.py`) |
| FR-51…FR-53 | Determinism and domain-free core | ACR001 lint, guard test | `tests/test_acr001.py`, `tests/test_generic_core.py`, `tests/test_ledger.py` | Covered |
| §0.2 rows | Decorator, MCP proxy, checkout workflow, truthful docs | SDK, `mcp_proxy.py`, `examples/`, docs | `tests/test_tool_decorator.py`, `tests/test_mcp_proxy.py`, `tests/test_reference_workflows.py`, `tests/test_docs.py` | Shipped in 0.5.0 |
| FR-INV-1 and §0.2 contracts | Success and exactly-once verdicts, fault validation | `invariants.py`, `cli.py`, SDK | `tests/test_verdict_followups.py` | Shipped in 0.5.0 |

Every FR names at least one automated test except FR-DOC-3, which is reviewed by hand. The
offline suite (`pytest -q`) runs with ruff, black (line length 100) and the ACR001 lint in CI
on Python 3.11 to 3.13, on Ubuntu and Windows. New FRs must ship with their test, or be marked
`gap` with a roadmap item.

Open questions: OQ-01 SRS sign-off owner is the Founder.

## 8. Change history

| Milestone | Change | Author |
|---|---|---|
| Pre-M0 draft | SRS skeleton with one placeholder FR | Pre-M0 skeleton (author unrecorded) |
| M0 draft | Scenario-runner SRS, FR-01…FR-25 | Group B |
| 0.3.0 rewrite | FRs rewritten to the real surface (SDK, faults, redaction, hash chain, invariants, `check`, control plane, policy); each FR names its proof test or `gap`; removed-feature scope dropped per ADR-009 | Docs rewrite |
| 0.3.0 gap close | All remaining `gap` FRs now cite tests (`tests/test_gaps.py`, `tests/test_gaps_2.py`); new tests mutation-checked against the code they guard | Maintainer |
| 0.5.0 | §0.2 added for FR-INT-1, FR-INT-2, FR-INT-4, FR-INT-5 (MCP half), FR-REF-1 and FR-DOC-1..4; FR-26 and FR-37 updated; limitations added | Docs |
| 0.5.0 | FR-INV-1, `tool_succeeded`, fault validation at configure time, falsy results, wrapped unknown outcomes and `sk_live_`-style redaction added; FR-12, FR-27 and FR-33 updated; fixed limitations removed | Docs |
| 0.5.0 | FR-INT-3 and the HTTP half of FR-INT-5 added with `http_intercept`, `agentcrash intercept`, the `http` extra and loopback tests; HTTP limitations added | Docs |
