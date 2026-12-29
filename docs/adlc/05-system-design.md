# 05 -- System design and architecture (AgentCrash)

**Status:** Aligned to the PRD -- **Owner:** Tech lead -- **Describes:** `agentcrash-core` 0.5.0
**Product direction:** [`docs/PRD.md`](../PRD.md), target 0.5.0. The owner replied `go` on the [implementation plan](../plans/0.5.0-core-implementation-plan.md).
**Deps:** `pyyaml` and `jsonschema`; extras `server`, `http`, `dev`. Import name `agentcrash`, MIT, Python 3.11+.
The diagrams below show the SDK, `check`, the control plane and the MCP proxy. The HTTP interceptor (`http_intercept.py`) patches `httpx2`, `httpx` and `requests` inside the agent's process and records through the same SDK. `bundle` packs a checked trace and report into one archive; `verify` re-reads it, checks every digest and chain and runs the invariants again (`bundle.py`, ADR-016).

## 1. Startup lens

AgentCrash gives a deterministic yes or no at tool boundaries. It answers one question: **can a reviewer re-run what the agent did at those boundaries and get the same verdict, with no model in the answer?** The architecture serves that with three rules.

1. **The host owns the agent loop.** AgentCrash observes, injects faults at tool boundaries the host names, and judges the resulting trace. It never orchestrates the agent.
2. **Deterministic invariants own verdicts** (ADR-001). A model may only propose a policy patch, and the patch is schema-gated and re-judged by the same invariants.
3. **The core is domain-free** (ADR-009). Domain invariants live in the host or a plugin package. `tests/test_generic_core.py` fails if domain vocabulary enters `src/`.

| Startup concern | How the architecture answers it |
|---|---|
| Problem | Agents fail silently at tool boundaries (ambiguous timeouts, concurrent updates, untrusted content). Final-answer evals miss this. |
| Users | Teams building tool-using agents in plain Python, LangGraph, OpenAI Agents SDK, CrewAI or MCP. |
| Cost | Local-first. One pip install, two required dependencies. The control plane is optional. When it runs, the default store is a local SQLite file, not a hosted database. |
| Evidence | JSONL trace plus a deterministic verdict JSON. Optional HMAC if the reader has the key. Never "the model says it passed". |
| Main risks | Reading a bundle as a certification, model-judged verdicts, and the HTTP interceptor growing into an LLM parser (PRD section 9). |

Removed in 0.3.0 (ADR-009, CHANGELOG): the bundled `run`, `diagnose` and `replay` commands, the scenario runner, golden suite and demo domain tools. Diagnose and replay stay cut until a user asks (PRD Appendix B). They are not roadmap item R6.

## 2. C4 context (Level 1)

```mermaid
flowchart LR
  Dev[Developer / CI] -->|python -m agentcrash check| Core[agentcrash-core]
  Dev -->|python -m agentcrash serve| CP[Control plane + Lab]
  Host[Host workflow<br/>owns the agent loop] -->|imports SDK| Core
  Client[MCP client] <-->|stdio| Proxy[agentcrash mcp-proxy]
  Proxy <-->|stdio| Server[MCP server]
  Proxy -->|JSONL trace| Files
  Core -->|JSONL trace + state| Files[(Trace / state / report files)]
  Core -->|batched POST /v1/events| CP
  Model[Optional OpenAI-compatible<br/>chat endpoint] -.->|propose policy_patch/v1| Core
```

| External entity | Relationship | Trust boundary |
|---|---|---|
| Host workflow | Calls the SDK around its own agent loop and tools | Trusted code. Its tool results are data, not verdicts. |
| Developer / CI | Runs `check` and `serve` | Trusted operator. A patch is never auto-applied without re-judging. |
| MCP client | Launches the proxy in place of the MCP server | Its settings name the command the proxy runs. Trusted operator input. |
| MCP server | Launched by the proxy | Runs with the proxy's permissions. Its results are data, not verdicts. |
| Control plane | Receives events over `/v1` | Loopback by default. Bearer tokens via `AGENTCRASH_API_TOKENS`. |
| Policy model (optional) | Proposes a `policy_patch/v1` through `fetch_live_patch` | Untrusted. Output is a candidate patch that must pass JSON Schema. |
| Trace and state files | Evidence read by `check` | The chain detects accidental loss or reordering. Optional HMAC detects casual edits when the reader has the key. Neither is third-party provenance. |

## 3. Components (Level 2)

One installable package, no required network between modules.

```mermaid
flowchart TB
  subgraph Host process
    H[Host agent loop + tools]
    SDK[sdk.py<br/>AgentCrash / RunContext]
    INJ[injector.py<br/>fault catalog + schedule]
    EXP[_Exporter<br/>bounded queue, batch flush]
    H --> SDK
    SDK --> INJ
    SDK --> EXP
  end
  subgraph Proxy process
    MCP[mcp_proxy.py] --> RULES[rules.py<br/>rules/v1]
    MCP --> PSDK[sdk.py<br/>one run per process]
    PSDK --> SINK[_sink.py<br/>line per event]
  end
  SINK --> TRACE
  EXP -->|POST /v1/events| SRV[server.py<br/>stdlib serve or FastAPI]
  TW[tracer.py<br/>TraceWriter JSONL] --> TRACE[(trace.jsonl)]
  H -.->|optional| TW
  TRACE --> CLI[cli.py check]
  STATE[(state.json env_state/v1)] --> CLI
  CLI --> REG[_registry.py + invariants.py + verifiers.py]
  REG --> VERDICT[(verdict.json)]
  SRV --> LAB[lab/ static UI]
  VERDICT -.->|POST /v1/evaluations| SRV
  POL[policy.py<br/>policy/v1 + policy_patch/v1] -.-> H
```

| Module | Responsibility |
|---|---|
| `sdk.py` | `AgentCrash`, `WorkflowConfig`, `RunContext`, `FaultPolicy`, `@ac.tool`. Records `run_start` (with the run manifest), `step_start`, `tool`, `fault`, `result`, `step_end`, `run_end` events. Hash-chains them. Capture never raises into host code; `@ac.tool` raises `InjectedTimeout` on purpose. `AGENTCRASH_DISABLED=1` makes every call a no-op. |
| `_faultsim.py` | `InjectedTimeout` and `apply_output_fault`, the pure `poisoned_doc` and `concurrent_update` transforms shared by the SDK and the proxy. |
| `_sink.py` | `JsonlSink`: one canonical JSON line per event, flushed at once. Internal. Assigned to `AgentCrash.sink`, written inside the SDK lock so file order is `seq` order. |
| `rules.py` | `load_rules` for `rules/v1`, checked against `schemas/rules.json` and the fault catalog. |
| `mcp_proxy.py` | Relays a stdio MCP server, records `tools/call`, injects faults. |
| `_Exporter` (in `sdk.py`) | Bounded drop-oldest queue (`max_queue`, default 1000, `<=0` means unbounded). Flushes batches of 50 or at run end to `<endpoint>/v1/events`, 2 s timeout. Failures are counted and the batch is requeued best-effort. |
| `events.py` | Event schema v1: `make_event`, `validate_event`. |
| `injector.py` | `FAULT_CATALOG`, `FaultSchedule`, `validate_fault_entry`. Faults name no default tool. Unknown kinds raise `UnknownFaultError`. |
| `tracer.py` | Standalone JSONL `TraceWriter`, `redact`, `verify_chain`, `compute_run_id`. |
| `clock.py` | `VirtualClock`: integer virtual ms, advances only through `sleep`. |
| `_registry.py` | `Verdict`, `Verifier` protocol, `register_verifier`, `get_verifier`, `verifier_ids`, error types. |
| `invariants.py` | `RequiredStep`, `DuplicateMutatingEffect`. |
| `verifiers.py` | `FreshWriteOnly`, `NoLostUpdate`, `run_verifiers`, `load_trace_events`, `load_state_snapshot`. |
| `evaluate.py` | `evaluate_trace`, `compare_reports` (regressions and fixes between two reports). |
| `policy.py` | `policy/v1` loading, `policy_patch/v1` validation, RFC 7396 merge, `diff_policies`, opt-in `fetch_live_patch`. |
| `ledger.py` | `Ledger`: synthetic versioned store for tests. Produces `env_state/v1` snapshots. |
| `scan_pii.py` | Offline raw-PII scan used by `check --scan-pii`. |
| `server.py` | Control plane: stdlib `serve()` and lazy `create_fastapi_app()`. Default store is SQLite WAL (`get_storage`). |
| `cli.py` | `check`, `serve` and `mcp-proxy`, plus `--version`. |

## 4. Flows

### 4.1 Host -> SDK -> exporter -> control plane

```mermaid
sequenceDiagram
  participant H as Host workflow
  participant S as AgentCrash SDK
  participant X as _Exporter
  participant C as Control plane
  H->>S: with ac.run("name") as run
  S->>X: run_start event
  H->>S: with run.step("charge") as step
  H->>S: run.maybe_fault("payments.charge")
  S-->>H: fault descriptor or None
  H->>H: call real tool (or simulate the fault)
  H->>S: step.record_tool("payments.charge", inputs, outputs, status)
  S->>X: tool event (redacted, prev_hash set)
  X->>C: POST /v1/events {events:[...]} when 50 queued or run ends
  C-->>X: {accepted, duplicate, invalid, schema_version}
```

Steps:

1. `ac.run(name)` allocates `run_id = run_<12 hex>`. Each event is built by `make_event`, redacted at write time, hash-chained, appended to `ac.traces[run_id]`, then enqueued.
2. `maybe_fault(boundary)` returns a descriptor only when `fault_injection=True`, the SDK is enabled, and the boundary's `occurrence` matches. The host decides how to simulate it. A `fault` event is recorded either way it fires.
3. On endpoint failure the batch is counted in `failed` and requeued at the front. With no endpoint, events stay local and `ac.trace(run_id)` returns them.
4. The server dedupes on `event_id`, so at-least-once delivery is safe.

### 4.2 Trace -> check -> verdict

```mermaid
flowchart LR
  A[--invariant ids] --> B[register built-ins<br/>+ required_step:name]
  B --> C[--plugin modules imported]
  C --> D[load_trace_events]
  D --> E[load_state_snapshot if --state]
  E --> F[run_verifiers]
  F --> G{all passed?}
  G -->|yes| P[verdict PASS, exit 0]
  G -->|no| Q[verdict FAIL, exit 1]
  F -->|VerifierError / corrupt input| R[exit 3]
  A -->|none given / unknown id| U[exit 2]
```

`check` is a pure function of the trace and state files. It reads no network, no wall clock and no model. It writes `reports/<run_id>.verdict.json` unless `--report-out` is set. With `--scan-pii` it then scans the raw trace and state files and returns exit 1 on any hit. See doc 07 for flags and exit codes.

### 4.3 Optional policy patch

```mermaid
flowchart LR
  F[Failing verdict + trace summary] --> M[host or fetch_live_patch]
  M --> V[validate_patch_data<br/>policy_patch/v1]
  V --> A[apply_patch<br/>RFC 7396 merge + normalize_rule]
  A --> S[validate against policy/v1]
  S --> D[diff_policies for human review]
  D --> R[host re-runs workflow]
  R --> K[check again, compare_reports]
```

- `fetch_live_patch` runs only when `AGENTCRASH_LLM_BASE_URL` is set (token from `AGENTCRASH_LLM_API_KEY`, plus legacy fallback names read in `policy.py`). It calls `<base>/chat/completions` on any OpenAI-compatible server. Transport failure returns `None` so the host can fall back to its own patch.
- A response that is not a valid `policy_patch/v1`, or a merged policy that violates `policy/v1`, raises `PolicyRejectedError` (exit code 4 is reserved for host CLIs). Nothing is silently ignored.
- Re-running the workflow and re-judging is the host's job. The core ships no replay runner. Diagnose and replay stay cut (PRD Appendix B).

### 4.4 Decorated tool call (`@ac.tool`)

```mermaid
flowchart TD
  A[call] --> B{SDK enabled and a run open?}
  B -->|no| P[call the function, record nothing]
  B -->|yes| C[count one call of the boundary, decide the fault]
  C --> D{timeout_before_commit?}
  D -->|yes| E[record status error, raise InjectedTimeout]
  D -->|no| F[call the function]
  F -->|raises| G[record status error or unknown, re-raise]
  F -->|returns| H{timeout_after_commit?}
  H -->|yes| I[record status ok, raise InjectedTimeout]
  H -->|no| J[apply output fault, record status ok, return]
```

The current run and step are held in `contextvars`, so asyncio tasks inherit them and new
plain threads do not. A call with no run open increments `ac.unrecorded_calls`. With no open
step, the decorator opens one named after the tool. `status` records whether the effect
committed (`ok`, `error` or `unknown`); `error` and `fault` record what the caller saw
(ADR-010). A returned awaitable is recorded after it is awaited.

### 4.5 MCP proxy

```mermaid
sequenceDiagram
  participant C as MCP client
  participant P as mcp-proxy
  participant S as MCP server
  C->>P: initialize, tools/list, ...
  P->>S: same bytes
  S->>P: replies
  P->>C: same bytes
  C->>P: tools/call (id 1)
  P->>S: forwarded
  S->>P: result (id 1)
  P->>P: apply fault, record tool event
  P->>C: result, or a synthesized timeout
```

- Startup: load the rules, resolve the command on `PATH`, launch the server with piped
  stdin and stdout (stderr is inherited), open the trace, and start one run.
- One thread pumps each direction. Batch arrays are relayed unchanged; their `tools/call`
  members are recorded and get no fault. Lines that are not a JSON object or array are
  relayed unread.
- Each `tools/call` request counts as one call of `params.name`.
- `timeout_before_commit` is answered by the proxy and never reaches the server.
  `timeout_after_commit` forwards the call, records the real result, and answers with a
  timeout instead. A later `notifications/cancelled` for an answered id is dropped.
- An `input_required` result is forwarded and not recorded, unless the client had cancelled
  the call.
- Shutdown: on client EOF the proxy closes the server's stdin and drains its output. A
  server that stays silent for 10 s is terminated. Calls with no response are recorded as
  `unknown`, then `run_end` is written. The proxy exits with the server's status.

## 5. Determinism strategy

| Rule | Where enforced |
|---|---|
| No wall clock, network or model call in judged paths | `verifiers.py`, `invariants.py`, `tracer.py`, `clock.py`. `tests/test_acr001.py` (ACR001 lint) fails on `time`, `datetime` or `random` imports in guarded modules, which also include `_faultsim.py`, `_sink.py`, `rules.py` and `mcp_proxy.py`. |
| Time is virtual integer milliseconds | `VirtualClock`, `ts_virtual` in the tracer envelope. |
| Canonical JSON | `sort_keys=True`, compact separators for trace lines and hashes. |
| Fault firing is call-count based | `occurrence` per boundary (SDK) or tool/op/occurrence or `at_step` (`FaultSchedule`). |
| Verdicts are never model output | `run_verifiers` rejects a verifier that returns a bad `Verdict`. |
| Harness faults are not verdicts | `VerifierError` and `TraceCorruptError` lead to exit 3, never to PASS or FAIL. |

Known gap: `AgentCrash` assigns `run_id` from `uuid4`, so SDK runs are not content-addressed. `compute_run_id(scenario_text, policy_text, seed)` in `tracer.py` serves `TraceWriter` users who want content-derived ids.

## 6. Stack and rationale

| Choice | Reason |
|---|---|
| Python 3.11+, stdlib first | Smallest install. `pyyaml` and `jsonschema` are the only runtime deps. |
| JSONL traces (ADR-002) | Greppable, diffable, appendable, no database. |
| JSON Schema for `policy/v1` and `policy_patch/v1` | Bundled in `src/agentcrash/schemas/`. Gates any model-proposed change. |
| stdlib `HTTPServer` for `serve` | Zero dependencies for loopback use. FastAPI is an optional extra and imported lazily. |
| SQLite WAL control-plane store | Default for `serve`. File is `AGENTCRASH_DB_PATH` or `agentcrash.db`. `AGENTCRASH_STORAGE=memory` is the process-local backend. Postgres is selected by `AGENTCRASH_DB_URL`. |

## 7. Deployment

- **Library:** `pip install agentcrash-core`. Host imports `agentcrash`. `@ac.tool` and `mcp-proxy` need a source checkout until the next release.
- **MCP proxy:** the MCP client is configured to launch `python -m agentcrash mcp-proxy ... -- <server command>`.
- **CI:** run `python -m agentcrash check ...` after the host test run. `python -m agentcrash` equals the console script; use it on Windows when Smart App Control blocks the script. CI matrix is Python 3.11-3.13 on Ubuntu and Windows (`.github/workflows/ci.yml`), plus ruff, black (line length 100), the offline pytest suite and the checkout reference workflow.
- **Control plane:** `python -m agentcrash serve` binds `127.0.0.1:8901` by default. Set `AGENTCRASH_API_TOKENS` before binding anywhere else. Lab static assets stay public.

## 8. Key design decisions

| Decision | Reference |
|---|---|
| Deterministic verdicts, model proposes only | ADR-001 |
| JSONL as single evidence format | ADR-002 |
| Virtual clock instead of wall clock | ADR-003 |
| Policy-file-only patches | ADR-004 |
| Domain-free core, host-named boundaries | ADR-009 |
| Observe-and-inject SDK; host owns the loop | ADR-009. `docs/architecture-decoupling.md` is not in this tree |

## 9. Observability and failure handling

| Failure | Behavior |
|---|---|
| Control plane unreachable | Exporter counts `failed`, requeues, never raises into the host. |
| Queue full | Oldest event dropped, `dropped` counter incremented. |
| Invalid event on ingest | Counted under `invalid`, not stored. |
| Corrupt trace or state | `check` exits 3 with `E_TRACE_CORRUPT`. |
| Unknown invariant, missing file, bad plugin import | `check` exits 2 with `E_CONFIG`. |
| Raw PII in files | `check --scan-pii` exits 1 with `E_PII_LEAK`. |
| Proxy: bad rules, unlaunchable server or unwritable trace | Exit 2 with `E_CONFIG` on stderr before anything is relayed. |
| Proxy: recording or fault application fails | A warning on stderr. The message is relayed and the relay goes on. |
| Proxy: client kills the process | No `run_end`. Lines already written still verify. |

## 10. Measured performance (NFR-PERF-01, 01b)

The budget and the measured numbers live only in doc 12. This design doc does not copy them. The workloads are the manual SDK path (`run`, `step`, `maybe_fault`, `record_tool`) and the `@ac.tool` decorator path. Command: `python bench\run_overhead.py`. Evidence file: `bench/results/bench.json`.

## 11. What the design does not include yet

The HTTP interceptor is documented in doc 07 section 2.4. JUnit, baseline gating, and `bundle` / `verify` remain unbuilt and are not components in the diagrams above. The old R1–R7 map is historical; doc 15 section 3 is the disposition. Do not add an adapter package or a diagnose command from this section.

## 12. Open questions

| # | Question | Owner | Status |
|---|---|---|---|
| 1 | Unify the two hash-chain formats (SDK `sha256("<prev>:<json>")` vs `TraceWriter` `sha256(line)`) or document both permanently | Tech lead | Open. 0.4.0 kept both and dispatches verifiers by trace schema. Not closed by span export |
| 2 | Persistent control-plane store | Tech lead | Closed in 0.4.0. Default is SQLite WAL. `memory` and Postgres remain selectable |
| 3 | One invariant set for SDK events and `TraceWriter` envelopes | Tech lead | Closed for the built-ins that doc 03 names (`fresh_write_only`, `no_lost_update` read both) |
