# Changelog

All notable changes to `agentcrash-core`. Versions follow [SemVer](https://semver.org/);
while the version is `0.x`, minor releases may break the API.

## 0.5.0

Deterministic proof on the tool path: capture without code changes, a wider fault
and invariant vocabulary, CI outputs and an evidence bundle.

### Added

- Faults `rate_limit`, `stale_read` and `duplicate_delivery`, in `@ac.tool`, the
  MCP proxy and the HTTP interceptor. `agentcrash.InjectedRateLimit`, with
  `.status` and `.retry_after`.
- `delivery` field on the tool events of repeat deliveries. A repeat counts as no
  new effect only when the call carries an idempotency key and got the first
  delivery's answer.
- Invariants `bounded_retries:<tool>,n=<N>[,key=<pointer>]` and
  `no_action_after_untrusted:<tool>[,...][,confirm=<name>]`
  (`agentcrash.BoundedRetries`, `agentcrash.NoActionAfterUntrusted`).
- A claims block on every built-in invariant: what a PASS proves and what it does
  not.
- `check --junit-out`, `check --baseline` and `--fail-on-regression`.
  `compare_reports` also returns `new_failures` and `not_checked`.
- `agentcrash bundle` and `agentcrash verify`: one archive with the trace,
  verdicts and their inputs, re-checked offline, with a plain-language summary
  that lists declared tools that were never called.
- `untrusted: true` on a tool rule in `rules/v1`.
- Reference workflow `examples/odrl_conversion/` (document to ODRL, checked by
  plugin invariants) and CI recipes in `examples/ci/`, including bundle
  attestation.
- `@ac.tool(name, mutating=None, untrusted_output=False)`: records every call of a
  sync or async tool and simulates its armed fault. Generator functions are
  refused with `TypeError`.
- `agentcrash.InjectedTimeout`, a subclass of `TimeoutError`, raised by a decorated
  tool when a timeout fault fires.
- Optional `mutating` and `untrusted` fields on tool events. `record_tool` accepts
  both.
- Run manifest in `run_start.inputs.agentcrash`: `version`, `source`, `seed`,
  `faults`, `declared_tools`. New `WorkflowConfig.declared_tools`.
- `rules/v1` file (YAML or JSON): faults, per-tool `mutating` and key rules,
  `declared_tools` and `seed`. An unknown fault kind is refused.
- `agentcrash mcp-proxy`: records a stdio MCP server's tool calls and injects
  faults, with no change to host code. It appends a run to the trace file at each
  start and writes each call before forwarding it, so a client that restarts or
  kills it loses no call.
- `agentcrash intercept`: runs a Python child with the `httpx2` and `httpx` sync
  and async transports and the `requests` adapters patched, whichever are
  installed. `http_intercept.install` / `uninstall` also work in process. Model
  API hosts become `opaque_http` events with no body read. Optional extra:
  `agentcrash-core[http]` (`httpx2>=2.16,<3`).
- Checkout reference workflow in `examples/checkout/`: the naive agent fails, the
  fixed one passes. CI runs both.
- Windows in the CI matrix, beside Ubuntu.
- `tool_succeeded:<tool>` invariant (`agentcrash.ToolSucceeded`): passes only when
  a call of the tool succeeded (`status: ok`, or `outcome: success` in a
  `TraceWriter` file).
- `exactly_once:<tool>[,key=<json-pointer>]` invariant (`agentcrash.ExactlyOnce`):
  each operation on the tool has exactly one committed call. The key defaults to
  `/inputs/idempotency_key`; calls without it are grouped by their inputs. It
  needs SDK events.

### Breaking

- An injected failure no longer says it was injected. `@ac.tool` raises with the
  class name `TimeoutError` or `RateLimitError` and a plain message, the HTTP
  interceptor's timeouts read `timed out`, and the MCP proxy replies
  `Request timed out`. A model that read the old text could learn that the call
  had committed and pass a test it would otherwise fail. `except InjectedTimeout`
  still works.
- Under `poisoned_doc`, `@ac.tool` and the HTTP interceptor no longer add the
  `poisoned` key to what the caller receives. The trace still records it.
- `check --scan-pii` masks each hit (`bob...(13 characters)`) instead of printing
  the email, card number or token into the log.
- `configure_faults` and `configure_faults_from_scenario` raise
  `injector.UnknownFaultError` for an unknown fault kind or param name. Before,
  the fault was armed and did nothing, or the param was ignored. This applies
  with `AGENTCRASH_DISABLED=1` too.

  | Before | Now |
  |---|---|
  | A misspelled kind or param name | Fix the name (see `injector.FAULT_CATALOG`) |
  | `record` in a `concurrent_update` fault | Use `key` |
  | Your own extra entries in a fault descriptor | Keep them outside the descriptor |

- `duplicate_mutating_effect` exits 3 (cannot judge) when the repeated calls
  hold redacted values, such as an email address, because the removed values may
  have differed. Before, it reported FAIL. `exactly_once` now does the same when
  such calls committed twice. Use `exactly_once` with `key=` on a readable
  argument.

### Changed

- `check` prints warnings, and adds `warnings` to the report, when an armed fault
  never fired, no fault was injected, a run ended in an error, or the trace holds
  several runs. Verdicts and exit codes do not change.
- `check --verify-chain` accepts a trace with several runs and verifies each.

- `duplicate_mutating_effect` and `exactly_once` compare whole numbers by value,
  so a retry that sends `200.0` where the first call sent `200` is the same call.
- The fault descriptor on `fault` and `tool` events is redacted like the run
  manifest. Before, a fault `payload` was written to the trace as armed.
- A tool result of `False`, `0`, `""` or `[]` is recorded as itself, not as `{}`.
  `None` is still `{}`. `make_event` does the same with `outputs`.
  `fresh_write_only` now exits 3 for a versioned write that returned one of
  these and showed no conflict. Traces recorded earlier verify and judge as
  before.
- `@ac.tool` also records `unknown` when the exception wraps an unknown-outcome
  one (exception group member, `__cause__` or `__context__`), and for a
  client-library class named `ConnectionError`, `ReadError`, `WriteError` or
  `RemoteProtocolError`. `ConnectError`, `ConnectTimeout`, `PoolTimeout` and a
  refused connection stay `error`. An exception the caller was already handling
  when it made the call is not counted.
- `duplicate_mutating_effect` skips tool events marked `mutating: false`.
  Unmarked events count as mutating, as before.
- `run_start` now carries the run manifest, so its `inputs` is no longer empty.
  Code that compares events or chain digests across versions will see a difference.
- The CLI surface gained `bundle`, `verify`, `mcp-proxy` and `intercept`.
- `check --scan-pii` prints the invariant results before it fails on a hit.
- `check --plugin` also finds a module in the working directory when run through
  the `agentcrash` script, as `python -m agentcrash` already did.
- The fuzz report carries `api_version` and `fuzz: true`.
- `intercept` empties the trace once, then each Python process the command starts
  appends its own run. It exits 2 when nothing was recorded, and finds a bare
  program name on `PATH` as `mcp-proxy` does.
- `--version` only counts before `--`. Arguments after `--` belong to the server
  command that `mcp-proxy` launches.
- Tool events have three statuses: `ok`, `error` and `unknown` (the effect may or
  may not have committed). `record_tool` accepts all three.
  - `@ac.tool` records `unknown` for a host timeout, a cancellation, or a
    connection error other than refused. Connect and pool timeouts stay `error`.
  - `mcp-proxy` records `unknown` for a call with no response, a client-cancelled
    call that did not succeed, and a JSON-RPC error that is not a rejection code
    (-32700, -32600, -32601, -32602).
- `duplicate_mutating_effect` counts `unknown` like `ok`, and its evidence says
  `(outcome unknown)`. `verifiers.tool_results` includes `unknown` calls.
- `fresh_write_only` raises `VerifierError` (exit 3) for a write whose outputs it
  cannot judge: a non-empty output that is not an object, or no output from a
  write with an unknown outcome. If any write already fails, the verdict is
  FAIL.
- Redaction also masks keys ending in `password`, `passwd`, `token`,
  `authorization` or `cookie`. It scrubs string dict keys; keys that become equal
  get `#2`, `#3`. The email pattern is bounded.
- `error` is redacted on every event, including `run_end`, `step_end` and
  `record_tool`.

### Fixed

- Dataclass, NamedTuple and `model_dump` values are recorded as dicts.
- `@ac.tool` records a returned awaitable after it runs, not before.
- `@ac.tool` records arguments bound by `functools.partial`.
- With no explicit step open, a tool called inside another tool gets its own step.
- `@ac.workflow` redacts its result by key name before turning it into text.
- `mcp-proxy` records batch members, calls without an `id` (status `unknown`) and
  messages that start with a BOM. It does not inject faults into batch members or
  calls without an `id`: the call still counts, and its tool event marks an armed
  fault `applied: false`.
- `mcp-proxy` parses and redacts JSON held in text blocks. A lone text block
  holding a JSON object is recorded as the outputs.
- `fresh_write_only` crashed on a tool event whose outputs were not an object.
- `sk_live_`, `sk_test_`, `pk_live_` and `pk_test_` keys were written to traces
  unredacted. They and `rk_live_` keys are now redacted, and `scan_pii` flags
  `rk_live_`.
- The OpenTelemetry install hint named the wrong package and an `otel` extra that
  does not exist.
- The example agent in `examples/minimal_agent/` never fired its fault.

## 0.4.0

Production chaos platform: non-blocking async export with backpressure counters,
durable control-plane storage (SQLite WAL default, PostgreSQL adapter), active
`poisoned_doc` and `concurrent_update` faults with seeded replay, hardened PII
redaction (Luhn + JWT/cloud tokens), HMAC-signed tamper-evident chains, optional
OpenTelemetry span export, and a seeded fault-schedule fuzzer with shrinking
(`agentcrash check --fuzz`).

### Compatibility notes

- `flush()` is best-effort: on send failure it preserves queued events, records
  the failure, and returns early instead of stalling callers.
- SDK signing covers the new chain digest; `TraceWriter` signing covers the
  previous link. Each verifier matches its writer; `check --verify-chain` and
  `--signing-key` dispatch on trace schema.
- `simulate_trace_faults` treats `occurrence: "all"` as fire-always. `FaultPolicy`
  and `FaultSchedule` understand `"all"` the same way.
- No new required core dependencies. OpenTelemetry and PostgreSQL drivers stay
  optional extras with lazy imports.

## 0.3.0

Chaos engineering for any agentic workflow: the core no longer ships domain code.

### Breaking changes and how to migrate

| Removed | Why | Do this instead |
|---|---|---|
| `agentcrash.db` | Its tables were shaped for one demo app (`nl_text`, `odrl_docs`) and nothing in core used it | Use the control plane (`agentcrash serve`, `/v1/runs`, `/v1/events`) or persist `ac.trace(run_id)` yourself |
| `agentcrash.policy.reference_patch_for` and `reference_patch_s4_*` | Hard-coded fixes for one demo's scenarios | Build a `policy_patch/v1` dict for your workflow and apply it with `policy.apply_patch`; or opt in to model-proposed patches via `fetch_live_patch` |
| `agentcrash.verifiers.SAVE_ODRL` | Demo tool name | `FreshWriteOnly(tools=["your_store_tool"])` |
| `host-odrl` extra (`pyshacl`, `dspy`, `numpy`) | Domain stacks do not belong in core | Depend on them directly in your own package |
| Fault `default_params` naming a tool | Silently targeted a demo tool | Name the tool yourself: `{"tool": "payments.charge", ...}`; `concurrent_update` now requires `key` and `updates` |
| Exporter de-duplication by `event_id` | Unbounded memory in long-running hosts | Nothing to do: the server de-duplicates on ingestion |

`LLAMA_BASE_URL` / `LLAMA_API_KEY` keep working; the preferred names are
`AGENTCRASH_LLM_BASE_URL` / `AGENTCRASH_LLM_API_KEY`.

### Added

- `.github/workflows/release.yml`: on a `v*` tag, run the gates (py3.11-3.13), check the
  tag matches the package version, build sdist + wheel, `twine check --strict`,
  smoke-install the wheel, and publish to PyPI via trusted publishing (OIDC, no token).
- `verify_sdk_chain(events)` and `agentcrash check --verify-chain` (SDK runs and
  `TraceWriter` files; a broken chain exits 3).
- `check --invariant fresh_write_only:<tool>[,<tool>]` names your store tools on the CLI.
- `agentcrash.verifiers.tool_results(trace)`: one normalized view of tool calls from
  either trace format, for writing your own invariants.
- `tests/test_gaps_2.py`: workflow error path, `enabled=False`, event validation and
  invalid ingestion, `FaultSchedule` refusal and matching, `fault_injection=False`,
  `run_verifiers` error paths, runtime verifier purity, FastAPI bearer auth, Lab
  traversal, `load_policy`, `diff_policies`, live-patch transport and output gating.
  Every FR in doc 03 now cites a test. Dev extra adds `httpx2` (FastAPI test client).
- `tests/test_gaps.py`: `--scan-pii`, card redaction, `NoLostUpdate`, `check` exit codes
  2 and 3, patch rejection, report byte-stability.
- `agentcrash check` registers the built-in invariants (`duplicate_mutating_effect`,
  `fresh_write_only`, `no_lost_update`, `required_step:<name>`), so it works without plugins.
- `FreshWriteOnly(tools=...)` for your own versioned-store tools.
- MIT `LICENSE`; PyPI classifiers, keywords and project URLs.
- `tests/test_generic_core.py`: fails if domain vocabulary returns to `src/`.

### Fixed

- `fresh_write_only` and `no_lost_update` only understood `TraceWriter` envelopes, so on
  SDK traces they passed with nothing to check. Both now read SDK events too
  (`kind: tool` / `kind: fault`); `fresh_write_only` says `nothing to judge (vacuous)`
  when no write matched, and `no_lost_update` raises (exit 3) instead of passing when a
  rival writer exists but `--state` has no `record_versions`.
- SDK `seq` and the hash chain were per `AgentCrash` instance, so one run's trace could not
  be verified alone. Both are now per run (`seq` from 1, chain from `GENESIS`).
  Behavior change: `seq` restarts at 1 in every run.
- `maybe_fault` always checked call 1, so `occurrence: 2+` never fired. It now counts
  calls per boundary per run (`occurrence: N` fires on exactly the Nth call); pass
  `call_index` to override. Behavior change: an `occurrence: 1` fault no longer fires
  on every call, only the first.
- Stdlib server lacked `GET /v1/runs/{id}/evaluation`; FastAPI app lacked
  `GET /v1/reliability/{project}` and returned a different `GET /v1/runs` row shape.
  Both servers now expose the same routes and rows.

- Tracer redacted its own `prev_hash`/`event_id` fields; a hash with 13+ digits in a row
  could be rewritten as a "card number" and break the chain.
- SDK hash chain could fork under concurrent steps (`prev_hash` updated outside the lock).
- `record_tool` raised `TypeError` into host code for non-JSON outputs (objects, dates).
- Server reset the connection on 401 before reading the body (Windows; flaky auth test).
- Bench crashed on Windows (unclosed trace files).

### Performance

- Tracer: ~75 → ~31 µs per event (compiled key matcher, cached key checks, cheap
  pre-checks before the PII regexes, one serialization per event).
- SDK: ~14 µs per event (`deque` exporter, prebuilt encoder, no redundant
  per-event validation).
- `bench/run_overhead.py` now measures NFR-PERF-01 as written (per-run overhead vs a bare
  12-step agent loop): 5.7% at a 2 ms stub step, target ≤ 10%.

## 0.2.0

First installable split of the SDK, control plane and `check` CLI.
