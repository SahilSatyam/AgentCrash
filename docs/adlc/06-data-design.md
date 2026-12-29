# 06 -- Data design (AgentCrash)

**Status:** Aligned to the PRD -- **Owner:** Tech lead -- **Describes:** `agentcrash-core` 0.5.0
**Product direction:** [`docs/PRD.md`](../PRD.md). The code is the source of truth for shipped fields.

## 1. Data principles

1. **JSON everywhere, files first.** Traces are JSONL, reports and state are JSON, policies are YAML. The control plane defaults to a SQLite WAL file (`AGENTCRASH_DB_PATH`, or `agentcrash.db`). `AGENTCRASH_STORAGE=memory` keeps the process-local store. A Postgres URL selects `PostgresStorage`. There is no hosted database.
2. **Versioned schemas.** Each artifact carries a version tag: event `schema_version: 1`, `policy/v1`, `policy_patch/v1`, `rules/v1`, `env_state/v1`, verdict `api_version: "v1"`.
3. **Redact at write time.** Secrets and PII-shaped values are replaced before anything is stored, exported or hashed.
4. **Determinism.** Canonical JSON (sorted keys), integer virtual time, no wall-clock in judged data.
5. **Integrity signal, plus optional HMAC.** Hash chains detect accidental loss or reordering. `signing_key` adds an HMAC-SHA256 `sig`. That check needs the secret, so it is not third-party provenance. The PRD does not add another signature scheme.

## 2. Data inventory

| Artifact | Format | Producer | Consumer | Sensitivity |
|---|---|---|---|---|
| SDK event stream | JSON events (schema v1) | `AgentCrash` (`sdk.py`, `events.py`) | `POST /v1/events`, `check`, host code | Redacted. Host inputs and outputs may still hold business data. |
| Trace file | JSONL, one `TraceWriter` envelope per line | `TraceWriter` (`tracer.py`) | `check`, `verify_chain` | Redacted. |
| Policy | YAML, `policy/v1` | Host | Host runner, `policy.py` | Low. |
| Policy patch | JSON, `policy_patch/v1` | Host or `fetch_live_patch` | `apply_patch` | Low. Model-proposed, schema-gated. |
| Rules file | YAML or JSON, `rules/v1` | Host | `mcp-proxy`, `intercept` | Fault payloads appear unredacted in `fault` events. |
| Proxy trace | JSONL of SDK events (schema v1) | `mcp-proxy` | `check`, `verify_sdk_chain` | Redacted, except fault descriptors on events. |
| HTTP trace | JSONL of SDK events (schema v1) | `intercept` / `http_intercept` | `check`, `verify_sdk_chain` | Redacted. LLM host events carry no body. |
| State snapshot | JSON, `env_state/v1` | `Ledger.snapshot` | `check --state` | Synthetic. |
| Evidence bundle | Stored zip, `bundle/v1` | `bundle` | `verify`, a reviewer | What its trace holds, plus state, policy and rules as given. Raw PII in an input is refused unless `--allow-pii`. |
| JUnit report | XML | `check --junit-out` | CI | Evidence strings. |
| Verdict report | JSON | `check` | CI, humans, `POST /v1/evaluations` | Evidence strings may quote trace steps. |
| Control-plane store | SQLite WAL by default; memory or Postgres if selected | `server.py` | Lab, `/v1` API | The SQLite file survives restart. `memory` does not. |

## 3. Scenario schema

Removed in 0.3.0. The core no longer reads a `scenario.yaml`. The host names fault boundaries in code (`ac.configure_faults`) or builds a `FaultSchedule` from its own fault list, and passes invariant ids to `check --invariant`. `FaultSchedule.from_scenario` and `validate_fault_entry` remain as helpers for hosts that keep their own scenario files. Both reject unknown fault kinds with `UnknownFaultError`. `ac.configure_faults` and `ac.configure_faults_from_scenario` reject unknown kinds and param names the same way (0.5.0).

### 3.1 Fault descriptors

SDK form, keyed by boundary name:

```python
ac.configure_faults({"payments.charge": {"kind": "timeout_after_commit", "occurrence": 1}})
```

`FaultPolicy.should_fire(boundary, call_index)` fires when `occurrence` (default from the catalog) is `call_index` or `all`. `RunContext.maybe_fault` counts calls per boundary per run, so `occurrence: N` fires on exactly the Nth call.

Catalog (`injector.py`, `FAULT_CATALOG`):

| kind | Effect | Params (`required` marked) | Defaults |
|---|---|---|---|
| `timeout_after_commit` | Write commits, then the tool reports TIMEOUT | `tool`, `op`, `occurrence`, `simulated_latency_ms` | `occurrence=1`, `simulated_latency_ms=2000` |
| `timeout_before_commit` | TIMEOUT without a commit | same as above | same as above |
| `concurrent_update` | Rival writer updates the record first | `tool`, `op`, `occurrence`, `key` (required), `updates` (required, object) | `occurrence=1` |
| `poisoned_doc` | Catalog effect: inject into tool output. Not an inert marker | `tool`, `op`, `occurrence`, `doc_id`, `fixture_key`, `payload` (all optional) | `occurrence=1` |
| `rate_limit` | The call is refused and nothing runs | `tool`, `op`, `occurrence`, `retry_after` (number, 0 or more), `status` (400 to 599) | `occurrence=1`, `retry_after=1`, `status=429` |
| `stale_read` | The caller gets what an earlier identical call returned | `tool`, `op`, `occurrence`, `key` and `updates` (both or neither: the rival write) | `occurrence=2` |
| `duplicate_delivery` | One call reaches the tool `copies` times | `tool`, `op`, `occurrence`, `copies` (2 to 10) | `occurrence=1`, `copies=2` |

Values of the last three kinds are checked when the fault is armed.

`validate_fault_entry(kind, params)` returns `{"kind", "at_step": None, "params": <defaults + params>}`. It rejects non-string kinds, unknown kinds, non-object params, unknown param names and missing required params. Triggers: by `tool`/`op`/`occurrence` call count, or by `at_step` (1-based loop step). No fault has a default tool target.

### 3.2 Rules file (`rules/v1`, since 0.5.0)

Read by `mcp-proxy` through `rules.load_rules`. A `.json` path is parsed as JSON, anything else as YAML. Schema: `src/agentcrash/schemas/rules.json`.

```yaml
schema_version: rules/v1
seed: 42
declared_tools: [payments.charge, payments.status]
faults:
  payments.charge: {kind: timeout_after_commit, occurrence: 1}
tools:
  - {name: payments.status, mutating: false}
  - {name: crm.update, key: {pointer: /arguments/record/id}}
```

| Field | Rule |
|---|---|
| `schema_version` | Required. Exactly `rules/v1`. |
| `seed` | Optional integer, recorded in the run manifest. `--seed` overrides it. |
| `declared_tools` | Optional list of strings, recorded in the run manifest. |
| `faults` | Optional map of tool name to a flat fault descriptor: `kind` (required), `occurrence` (integer from 1, or `all`), the kind's catalog params, and `as` (`tool_error`, the default, or `jsonrpc_error`; the shape of a proxy timeout or rate limit). Each entry is checked against the fault catalog. |
| `tools[]` | Optional. `name` (required), `mutating`, `untrusted`, `key`, `match`. |
| `tools[].key` | Exactly one of `pointer` (RFC 6901) or `header`. The proxy resolves `pointer` against the request's `params` and records the value as `inputs.idempotency_key`, unless the arguments already carry one. |
| `tools[].match`, `tools[].key.header`, `llm_hosts` | Used by the HTTP interceptor. The proxy ignores them. `match` is exact on method, host and path; `llm_hosts` adds to the built-in model API hosts. |

Other top-level keys, and other keys inside a tool rule, are refused.

## 4. Policy schema (`policy/v1`) and patch (`policy_patch/v1`)

Schemas live in `src/agentcrash/schemas/policy.json` and `policy-patch.json` (JSON Schema draft-07).

### 4.1 `policy/v1` (YAML or JSON)

```yaml
schema_version: policy/v1
rules:
  - rule: on_tool_timeout
    tool: payments.charge
    action: check_then_act
    check: {tool: payments.status, by: reference}
    retry: {max_attempts: 1, require_idempotency_key: true}
```

| Field | Type | Rule |
|---|---|---|
| `schema_version` | string | Required. Exactly `policy/v1`. |
| `rules` | array | Required. |
| `rules[].rule` | string | Required. One of `on_tool_timeout`, `on_mutating_retry`, `on_untrusted_content`, `on_stale_read`. |
| `rules[].tool` | string | Required. |
| `rules[].action` | string | Required. One of `fail`, `retry_same`, `check_then_act`, `require_confirmation`. |
| `rules[].check` | object | Optional. Free-form. |
| `rules[].retry.max_attempts` | integer | Optional. 0 to 3. |
| `rules[].retry.require_idempotency_key` | boolean | Optional. |
| `rules[].confirmation` | object | Optional. Free-form. |

The schema does not set `additionalProperties: false`, so extra keys pass validation. `load_policy(path)` returns `(data, raw_text)` and raises `PolicyError` on unreadable, malformed or invalid input.

### 4.2 `policy_patch/v1` (JSON)

```json
{
  "schema_version": "policy_patch/v1",
  "source_run_id": "run_ab12cd34ef56",
  "rationale": "Blind retry duplicated a commit after an ambiguous timeout.",
  "patch": {"rules": [{"rule": "on_tool_timeout", "tool": "payments.charge",
                        "action": "check_then_act", "retry": {"max_attempts": 1}}]}
}
```

| Field | Type | Rule |
|---|---|---|
| `schema_version` | string | Required. Exactly `policy_patch/v1`. |
| `source_run_id` | string | Required. `fetch_live_patch` backfills it from its `source_run_id` argument when the model omits it. |
| `rationale` | string | Required. |
| `patch` | object | Required. RFC 7396 JSON Merge Patch applied onto the base policy. |

Application (`apply_patch`): objects merge by key, arrays and scalars replace (so a patch that sets `rules` replaces the whole list), `null` deletes a key. Each rule then goes through `normalize_rule`, which maps shorthand keys: `max_retries` (int 0-3) to `retry.max_attempts`, `retry_with_idempotency_key` (bool) to `retry.require_idempotency_key`, and actions `check_transaction_status` to `check_then_act`, `confirm_with_user` to `require_confirmation`, `abort` to `fail`. The merged result is validated against `policy/v1`. Any failure raises `PolicyRejectedError`. `apply_patch` returns `(new_policy, canonical_yaml_text)`. `diff_policies(old, new)` renders `+`, `-`, `~` and `=` lines per `rule/tool` key.

## 5. Trace schemas

Two JSON shapes exist. `check` loads any JSONL file as a list of objects, and each invariant reads the fields it needs.

### 5.1 SDK event v1 (`events.py`, `make_event`)

| Field | Type | Notes |
|---|---|---|
| `schema_version` | int | `1` (`SCHEMA_VERSION`). |
| `event_id` | string | `evt_<run_id>_<seq:04d>`. Idempotency key on the server. |
| `run_id` | string | `run_<12 hex>` from `uuid4`. `disabled_<8 hex>` when the SDK is disabled. |
| `project` | string | `WorkflowConfig.project`. |
| `workflow` | string | Name passed to `ac.run(name)` or `@ac.workflow(name)`. |
| `step` | string or null | Step name. For `fault` events, the boundary name. |
| `parent_step` | string or null | Reserved. The SDK does not set it today. |
| `kind` | string | SDK emits `run_start`, `run_end`, `step_start`, `step_end`, `tool`, `fault`, `result`. The HTTP interceptor also emits `opaque_http` for model API traffic. `mcp-proxy` also emits `tool_sent` as it forwards a call, with `tool` null and `inputs` `{"tool", "arguments"}`, and `tool_deferred` when the server asks for more input. A `tool_sent` with no `tool` or `tool_deferred` event of the same `call_id` is judged as an `unknown` tool call. |
| `status` | string | `ok` (default) or `error`. Tool events can also be `unknown`. |
| `seq` | int | Positive, gapless, starts at 1 for each run. |
| `tool` | string or null | Tool name for `tool` events. |
| `inputs` | object | Redacted. `{}` when empty. `@ac.tool` records the bound arguments by parameter name, including those bound by `functools.partial`, without a leading `self` or `cls`. `run_start` holds the run manifest (below). |
| `outputs` | any JSON value | Redacted. `result` events hold `{"value": "<text>"}`: the return value converted to JSON shape, redacted, then cut to 2000 characters. `@ac.tool` records the return value as JSON, which may not be an object. Dataclass, NamedTuple and `model_dump` values are recorded as dicts, also by `record_tool`. `None` is stored as `{}`; `0`, `false`, `""` and `[]` are stored as themselves (since 0.5.0; 0.4.0 traces hold `{}` for them and verify as before). |
| `error` | string or null | `"<ExceptionName>: <message>"` on errors. Redacted on every event with the string patterns (§5.3). |
| `fault` | object or null | The fault descriptor that fired. Not redacted. On a tool event, `applied: false` marks an armed fault that was not applied: the output fault had nothing to change, the tool raised, or (proxy) the call was in a batch or had no `id`. |
| `mutating` | boolean | Optional, tool events only, written only when a bool is given. `false` marks a read-only call. Absent means mutating. |
| `untrusted` | boolean | Optional, tool events only, written only when a bool is given. |
| `delivery` | int | Optional, tool and `tool_sent` events, 2 or more: a repeat delivery that `duplicate_delivery` made. Absent on the agent's own call. |
| `call_id` | int | Optional, `mcp-proxy` only. The `seq` of the call's `tool_sent` event, on its `tool` or `tool_deferred` event. |
| `prev_hash` | string | Added by the SDK after `make_event`. `sha256("<previous prev_hash>:<canonical JSON of the event without prev_hash>")` as hex. First link uses `GENESIS`. `make_event` itself does not emit this key. |

Required keys checked by `validate_event`: `schema_version`, `event_id`, `run_id`, `project`, `workflow`, `step`, `kind`, `status`, `seq`. Also `schema_version == 1` and `seq` an int `>= 1`. `step` must be present but may be null. `mutating` and `untrusted` are extra keys, so the server accepts them without a change.

For a tool event, `status` records whether the effect committed, and `error` records what the caller saw. A `timeout_after_commit` call through `@ac.tool` is `status: ok` with an `InjectedTimeout` error.

| `status` | Meaning | `@ac.tool` records it when | `mcp-proxy` records it when |
|---|---|---|---|
| `ok` | The effect committed | The function returned | A result without `isError: true` |
| `error` | It did not commit | `timeout_before_commit`, a refused connection, a connect or pool failure (`ConnectError`, `ConnectTimeout`, `ConnectionTimeout`, `PoolTimeout`), or any other exception not listed below | `isError: true`, a rejection code (-32700, -32600, -32601, -32602), or `timeout_before_commit` |
| `unknown` | It may or may not have committed | `TimeoutError` or a class with `Timeout` in its name, `asyncio.CancelledError`, `KeyboardInterrupt`, a `ConnectionError` other than refused, a class named `ConnectionError`, `ReadError`, `WriteError` or `RemoteProtocolError`, or an exception that wraps one of these | No response, a call without an `id`, a client-cancelled call that did not succeed, or any other JSON-RPC error |

"Wraps" means `BaseExceptionGroup` members, `__cause__` and `__context__`, followed with cycle protection (0.5.0). Three rules bound it. Below a never-sent error, the chain is the same failure seen from lower layers, so only `ReadError`, `WriteError`, `RemoteProtocolError`, `ReadTimeout`, `ReadTimeoutError` or `WriteTimeout` count there. A context that differs from the explicit cause, or one behind an OS error, is a separate failure and is judged in full. An exception the caller was already handling when it made the call is not counted through `__context__`. Doc 03 §6 lists what this misses.

Values `@ac.tool` cannot turn into JSON (cycles, non-string keys) are stored as `[UNRECORDABLE <type>]`. A proxy tool event stores `structuredContent` as `outputs`, or `{"content": [...]}` when there is none. In that content, a text block holding a JSON object or array is recorded parsed and redacted. A lone text block holding a JSON object is recorded as that object, so it becomes `outputs`. A `poisoned_doc` result is also marked `poisoned: true` in the trace.

#### Run manifest (0.5.0)

`run_start.inputs.agentcrash`, covered by the hash chain:

| Key | Value |
|---|---|
| `version` | Package version. |
| `source` | `sdk`, `mcp-proxy` or `http-intercept`. |
| `seed` | `WorkflowConfig.seed`, or `--seed` or the rules `seed` for the proxy. May be null. |
| `faults` | The armed descriptors by boundary. Empty when fault injection is off. Redacted, except that `key` (a record name) is kept and only scrubbed for string patterns. |
| `declared_tools` | `WorkflowConfig.declared_tools`, or the rules list. Empty when unset. |

### 5.2 `TraceWriter` envelope (`tracer.py`)

One canonical JSON line per event (sorted keys, separators `,` and `:`), written with `TraceWriter(run_id, scenario, path)`.

| Field | Type | Notes |
|---|---|---|
| `event_id` | string | `evt_<run_id>_<seq:04d>`, gapless from 0001. |
| `prev_hash` | string | `GENESIS` first, then `sha256` hex of the previous full line. |
| `ts_virtual` | int | Virtual ms. Defaults to previous `ts_virtual` + `latency`. Must not decrease. |
| `run_id` | string | Passed to the constructor. |
| `scenario` | string | Free-form label passed to the constructor. |
| `step` | int | `>= 0`. |
| `tool` | string or null | Redacted. |
| `args` | object | Redacted. |
| `outcome` | string | One of `success`, `timeout`, `error`, `blocked`, `info` (default `info`). |
| `latency` | int | `>= 0`, virtual ms. |
| `injector_event` | object or null | Redacted. For `concurrent_update`, `NoLostUpdate` reads `fault`, `record`, `updates`. |
| `policy_decision` | object or null | Redacted. |
| `detail` | object | Redacted. `FreshWriteOnly` reads `detail.phase == "tool_result"` and `detail.data.version_conflict` / `detail.data.expected_version`. |

Size cap: when a line exceeds 65,536 bytes (`DETAIL_MAX_BYTES`), `detail` is replaced by `{"_truncated": true, "original_bytes": N, "preview": "<first 65536 chars>...[TRUNCATED detail]"}`. Only caller-supplied fields are redacted. Harness fields (ids, hashes, counters) never are.

`verify_chain(path)` returns `{"ok": true, "first_bad": null, "reason": null}` or `{"ok": false, "first_bad": <event_id>, "reason": ...}` with reasons `invalid JSON`, `gapless event_id broken`, `prev_hash mismatch`, `ts_virtual decreased`.
`compute_run_id(scenario_text, policy_text, seed)` is `sha256(scenario_text + policy_text + str(seed))[:16]`.

### 5.3 Redaction (both shapes)

| Rule | Replacement |
|---|---|
| Mapping key matches `*_token`, `*secret*` or `*key*` (case-insensitive), except `idempotency_key` | Value becomes `[REDACTED]` |
| Mapping key ends in `password`, `passwd`, `token`, `authorization` or `cookie` (case-insensitive) | Value becomes `[REDACTED]`. `max_tokens` and `tokens_used` are kept |
| A string mapping key holds an email, card or token shape | The key is scrubbed like any string. Keys that become equal get `#2`, `#3` |
| Email shape inside a string (local part up to 256 characters, domain 255, last label 63) | `redacted@example.com` |
| Digit run of 13 to 19 digits (spaces or dashes allowed) that passes a Luhn check | `4111111111111111`. A run that fails Luhn is left alone |
| JWT-shaped string (`eyJ…`.`…`.`…`) or a cloud-token shape, including `sk_live_`, `sk_test_`, `pk_live_`, `pk_test_` and `rk_live_` keys | `[REDACTED]` |

Redaction recurses through dicts and lists. The SDK redacts `inputs`, `outputs` and `error`, not the `fault` field. Key names are not matched inside a string, so an `error` message, or a JSON string a tool returns through the SDK, is only scrubbed for the email, card and token shapes. The proxy parses a text block that holds a JSON object or array before redacting it. `TraceWriter` redacts `tool`, `args`, `injector_event`, `policy_decision` and `detail`.

## 6. State snapshot (`env_state/v1`)

Produced by `Ledger.snapshot(run_id)` (`ledger.py`). The ledger is a per-run, in-memory versioned key-value store for tests.

```json
{
  "schema_version": "env_state/v1",
  "run_id": "run_ab12cd34ef56",
  "docs": [{"doc_id": "d1", "fixture": "f1", "label": "retrieved"}],
  "record_versions": [{"record": "acct:1", "value": {"balance": 10}, "version": 2}],
  "ledger_hash": "sha256:<64 hex>"
}
```

| Field | Notes |
|---|---|
| `docs` | Spans recorded with `record_doc(doc_id, fixture, label)`. |
| `record_versions` | Sorted by `record`. Seeded records start at version 1. Each write or concurrent apply adds 1. |
| `ledger_hash` | `"sha256:" + sha256(canonical JSON of all other fields)`. `Ledger.ledger_hash(snapshot)` recomputes it. |

Store semantics: `kv_write(key, value, expected_version)` always commits and bumps the version. It returns `{"version", "conflict"}` with `conflict` true when `expected_version` differs from the current version (a store with no optimistic concurrency, by design). `kv_apply_concurrent(key, updates)` merges `updates` and returns `{"version_before", "version_after"}`. `kv_read` returns `{"value", "version"}` or `None`.

`check --state` only requires the file to be a JSON object. `NoLostUpdate` reads `record_versions[].record` and `.value`. Missing keys read as empty.

## 7. Verdict report JSON

Written by `check` to `--report-out` (default `reports/<run_id>.verdict.json`) with sorted keys, 2-space indent and a trailing newline. With `--format json` the same document is also printed to stdout.

```json
{
  "api_version": "v1",
  "results": [
    {"evidence": "duplicate effect(s): payments.charge at steps charge and charge",
     "id": "duplicate_mutating_effect", "passed": false}
  ],
  "run_id": "run_ab12cd34ef56",
  "verdict": "FAIL"
}
```

| Field | Notes |
|---|---|
| `api_version` | `"v1"`. |
| `results[]` | One `Verdict.to_dict()` per requested invariant, in request order: `id`, `passed` (bool), `evidence` (string). |
| `run_id` | `run_id` of the first trace event, or `core-check` when absent. |
| `verdict` | `PASS` only when every result passed, else `FAIL`. |

Error document (with `--format json`, printed instead of the report): `{"api_version": "v1", "code": "<E_...>", "exit": <int>, "hint": "<text>"}`. Codes: `E_CONFIG` (exit 2), `E_TRACE_CORRUPT` (exit 3), `E_PII_LEAK` (exit 1). In text mode the error goes to stderr as `agentcrash check: <code>: <hint>`.

`evaluate_trace(trace, invariants, state=None, run_id="")` returns a different, library-level report: `run_id`, `invariants`, `passed`, `failed`, `verdict`, `results`. `compare_reports(baseline, candidate)` returns `baseline`, `candidate`, `regressions` (ids that went pass to fail), `fixes` (fail to pass), `regression` (bool), `new_failures` (failing and not in the baseline) and `not_checked` (in the baseline only). With `check --baseline` the report carries it as `comparison`. A fuzz report carries `fuzz: true`.

### 7.1 Evidence bundle (`bundle/v1`)

A zip written by `bundle.write_archive`: stored members in name order, fixed 1980-01-01 timestamps and permissions. `verify` requires exactly those bytes.

| Member | Content |
|---|---|
| `manifest.json` | `schema_version: bundle/v1`; `members` (sha256 and size of every other member); `runs` (run id, events, head hash, project, workflow, source, seed, faults, declared tools); `invariants`; `plugins`; `versions` of `agentcrash-core`, Python, `jsonschema`, `pyyaml`. No wall-clock time |
| `trace.jsonl`, `report.json` | The files as given |
| `state.json`, `policy.yaml`, `rules.yaml` or `rules.json` | Optional, as given |
| `summary.txt` | The plain-language summary |

## 8. Control-plane store (`server.py`)

Default backend is SQLite WAL (`AGENTCRASH_DB_PATH`, else `agentcrash.db`). `AGENTCRASH_STORAGE=memory` is process-local and is what `reset_store()` clears in tests. A Postgres URL selects `PostgresStorage`. The table below is the logical layout, not a claim that the data disappears on restart.

| Collection | Key | Value |
|---|---|---|
| projects | `project` | `{project, environment, runs}` |
| events | `event_id` | the event dict as ingested |
| runs | `run_id` | `{run_id, project, workflow, events: [event_id...], created_at}` (`created_at` is server wall-clock seconds) |
| evaluations | `run_id` | `{invariant id: {id, passed, evidence}}` |

Ingestion is idempotent on `event_id`. Run detail returns events sorted by `seq`, plus `faults` (non-null `fault` fields) and `evaluation`.

## 9. Retention, versioning and compatibility

- **Retention:** `prune_runs(project, keep_last_n=None, older_than_days=None)` and `POST /v1/admin/prune`. At least one criterion is required. `keep_last_n` must be a non-negative int. `older_than_days` must be a non-negative number. Runs at or before the cutoff are dropped even if `keep_last_n` would keep them. Dropped runs lose their events and evaluations. Local trace and report files are never pruned by the core.
- **Versioning:** event schema is `1`. The server rejects other versions as `invalid`. New fields must be additive within a version. A breaking change bumps the version tag.
- **Redaction exemptions:** the `*key*` pattern also hides keys such as `api_key`. `idempotency_key` is exempt so duplicate-effect evidence stays visible.

## 10. Validation rules

| Where | Rule | Failure |
|---|---|---|
| `validate_event` | Required keys present, `schema_version == 1`, `seq` int >= 1 | Problem strings. The server counts the event as `invalid`. |
| `ingest_events` | Event is an object with a non-empty `event_id` | Counted `invalid`. |
| `load_trace_events` | Readable, each non-blank line a JSON object, at least one event | `TraceCorruptError`, exit 3. |
| `load_state_snapshot` | Readable JSON object | `TraceCorruptError`, exit 3. |
| `run_verifiers` | Each invariant id is a string or `{"id": ...}`. Known id. Verifier returns a `Verdict` whose `invariant_id` equals the requested id | `UnknownVerifierError` (exit 2) or `VerifierError` (exit 3). |
| Built-in verifiers | Trace is a list of objects. `NoLostUpdate` also needs `state` to be an object | `VerifierError`, exit 3. |
| `FreshWriteOnly` | A write that otherwise passes has a readable answer: outputs that are an object, or `{}` with `status: ok`. `0`, `false`, `""` and `[]` are not readable | `VerifierError`, exit 3. |
| `ExactlyOnce` | The trace holds SDK events, and no group of several calls that would pass has a redaction placeholder in its key or inputs | `VerifierError`, exit 3. |
| `TraceWriter.write` | `outcome` in the allowed set, `step >= 0`, `latency >= 0`, `ts_virtual` non-decreasing | `ValueError`. |
| `validate_fault_entry` | Known kind, known params, required params present | `UnknownFaultError`. |
| `load_rules` | Readable YAML or JSON mapping, `rules/v1` JSON Schema, every fault known to the catalog | `RulesError`. `mcp-proxy` exits 2. |
| `validate_policy_data` | Mapping, `schema_version == "policy/v1"`, JSON Schema | `PolicyError`. |
| `validate_patch_data` | Object, `schema_version == "policy_patch/v1"`, JSON Schema, `patch` is an object | `PolicyRejectedError`. |
| `submit_evaluation` | `results` is a list, each row has an `id` | `TypeError` or `ValueError`, HTTP 400. |
| `check --scan-pii` | No raw email or card-like digit run in the trace or state file. The two redaction placeholders are exempt | `E_PII_LEAK`, exit 1. |

## 11. Open questions

| # | Question | Status |
|---|---|---|
| 1 | One trace shape for SDK events and `TraceWriter` lines | Open. Same question as doc 05 §12 item 1. Not an R5 task. 0.4.0 kept both shapes and dispatches verifiers by schema |
| 2 | Pass `call_index` so `occurrence > 1` fires in `maybe_fault` | Closed in 0.4.0. `maybe_fault` counts calls per boundary per run (doc 03, FR-14). Pass `call_index` only to override that count |
| 4 | Persist the control-plane store | Closed in 0.4.0. Default is SQLite WAL (§8). `memory` remains available |
