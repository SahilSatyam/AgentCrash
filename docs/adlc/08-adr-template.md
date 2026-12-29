# 08 — Architecture Decision Records (Template + Ratified ADRs)

**Status:** Approved history · **Owner:** Tech lead · **Baseline:** decisions through ADR-016, as built for 0.5.0
**Forward scope:** [`docs/PRD.md`](../PRD.md) (2026-12-15). Do not edit an Accepted ADR to match the PRD. Supersede it with ADR-010 or later.

## What changed after these ADRs

ADR-001 through ADR-009 stay the record of decisions already made. The PRD does not reopen them. It does change what they imply for 0.5.0:

| Topic | Still true | No longer the forward plan |
|---|---|---|
| Verdicts | Deterministic invariants only. A model may propose a `policy_patch/v1` and nothing else (ADR-001, ADR-004) | An external judge score is not a verdict. Appendix B allows it later only as a labeled advisory field |
| Evidence | JSONL is the evidence of record (ADR-002) | Optional HMAC shipped in 0.4.0. It is not a new scheme and not third-party provenance. Ed25519 is cut. CI attestation is a recipe (FR-EVD-4), not an ADR yet |
| Domain | No domain vocabulary in `src/` (ADR-009) | The ODRL workflow, if built, is an example or the other repo, never core |
| Milestones | M0–M3 (ADR-006) gated 0.2.0–0.4.0 | 0.5.0 uses V0–V3 in the PRD. Adapter packages, sweeps, and diagnose/replay are cut (doc 15 section 3) |
| Injection outcomes | Report tool-path facts | Do not split "injection ignored" from "injection refused". That split needs a judgment on natural language |

New work that the PRD specifies (`@ac.tool`, MCP proxy, HTTP interceptor, claims blocks, bundle) needs its own ADR when implementation is allowed, not a silent edit here. ADR-010 to ADR-016 below are those records. The owner accepted ADR-010 to ADR-013; ADR-014 to ADR-016 are still Proposed.

## Why ADRs exist here

AgentCrash is a tool for deterministic proof at tool boundaries, and its load-bearing choices
are about determinism, evidence formats, clocks, and what the diagnostic model may
change — they decide whether a passing run means anything. This file is the blank
template (Section 1) plus the five ratified v0 decisions, so a new contributor or fresh
agent session sees what is settled without digging through history. Milestones gate
progress (M1–M4) — no day-wise timelines. Undecided items are **Open Questions** with
owners, never silent TBDs. New ADRs copy Section 1 as ADR-006+; superseding adds a new
ADR, never edits history.

## 1. Blank template (copy for ADR-006 onward)
```markdown
# ADR-NNN: [Decision title]

- **Status:** Proposed | Accepted | Rejected | Superseded
- **Milestone:** V0 | V1 | V2 | V3
- **Decision owner:** [name or role]
- **Related requirements:** [links to 03-requirements sections]
- **Related ADRs:** [ADR-NNN links]

## Context

What problem requires a decision? Requirements, evidence, reproduction data, cost or
risk pressure. Startup framing: what breaks for the user or demo if decided wrong?

## Options considered

### Option A — [name]: benefits, costs, risks.
### Option B — [name]: benefits, costs, risks.

## Decision

The choice, why it fits, and the milestone it lands in.

## Consequences

- Benefits: / Tradeoffs and risks: / Follow-up work (owner + milestone):
- Revisit when: [concrete trigger, e.g. second scenario lands, traces exceed N MB]
```

---

## ADR-001: Deterministic verification is separated from LLM diagnosis

- **Status:** Accepted
- **Milestone:** M1 Foundations
- **Decision owner:** Tech lead
- **Related requirements:** exactly-once mutation invariant, task-completion invariant
- **Related ADRs:** ADR-002 (trace evidence), ADR-004 (diagnoser edit scope)

### Context

AgentCrash grades the path, not just the final answer: an agent can sound correct while
double-charging a customer. If the same LLM that acted also judges safety, judgment is
correlated with the mistake — early spikes showed the model excusing a double charge
because the invoice ended PAID. Guardrail practice agrees: model output is untrusted
and policy is enforced in code, since prompt-level instructions fail open.

### Options considered

| Option | Fate | Reason |
|---|---|---|
| Model grades its own run | Rejected | Correlated failure; identical traces pass and fail across retries |
| Deterministic verifiers own pass/fail | Chosen | Identical trace + state always yields the identical verdict |

### Decision

Verification is deterministic code run by `agentcrash check` against the recorded trace
and post-run environment state. The LLM diagnoser may explain failures and propose
policy diffs but cannot change a verdict: a run passes iff every verifier passes. Lands
in M1 and gates M2 — no scenario enters the suite without its verifier.

### Consequences

- Benefits: reproducible safety claims; meaningful replay comparisons; debuggable demos.
- Tradeoffs and risks: verifier bugs become safety bugs — mitigated by positive and
  negative fixture traces per verifier (see doc 10).
- Follow-up work: verifier SDK (`count_calls()`, `env_value()`) — backend eng, M2.
- Revisit when: a scenario needs a genuinely probabilistic invariant (new ADR then).

---

## ADR-002: JSONL trace as the single evidence format

- **Status:** Accepted
- **Milestone:** M1 Foundations
- **Decision owner:** Tech lead
- **Related requirements:** unified trace schema, replay inputs
- **Related ADRs:** ADR-001 (verifiers consume traces), ADR-003 (virtual-clock fields)

### Context

Run, Inject, Trace, Check, Diagnose and Replay all need the same facts: tool called,
arguments, outcome, injector action, policy decision. Without one shared format replay
cannot reconstruct the run. Agent audit logging converges on append-only line-oriented
logs: crash-safe, streamable, greppable, attachable to an issue.

### Options considered

| Option | Fate | Reason |
|---|---|---|
| SQLite event database | Rejected | Expressive queries, but binary files do not diff, stream, or attach well |
| Single JSONL file, one event per line | Chosen | Crash-safe appends; independently parseable lines; plain-text diffs |

### Decision

Every run emits one JSONL trace; each line is self-contained with `trace_id`, `seq`,
`vclock_ms`, `event_type`, `tool`, `args`, `outcome`, plus optional `injector_event`
and `policy_decision`. Schema versioned via per-line `schema_version` (v0 starts at 1);
the Tracer validates at write time and rejects unknown event types in strict mode.

```json
{"schema_version": 1, "trace_id": "t-7f3a", "seq": 4, "vclock_ms": 1250,
 "event_type": "tool_result", "tool": "charge_card",
 "args": {"invoice_id": 9821, "amount": 150, "idempotency_key": "inv-9821-a3f"},
 "outcome": "TIMEOUT_AMBIGUOUS", "injector_event": {"fault": "ambiguous_timeout"}}
```

Core v0 event types:

| event_type | Emitted when | Key fields |
|---|---|---|
| `run_start` | run begins | `scenario`, `policy_version`, `seed` |
| `tool_call` | agent invokes a tool | `tool`, `args`, `idempotency_key` |
| `tool_result` | tool returns / times out | `outcome`, `latency_ms`, `vclock_ms` |
| `injector_event` | fault fires | `fault`, `target_seq` |
| `policy_decision` | policy gates retry/confirm | `rule`, `action_taken` |
| `run_end` | run finishes | `final_state_ref`, `verdict` |

### Consequences

- Benefits: verifiers, diagnoser, replay share one input; readable fixtures;
  `agentcrash check --trace traces/latest.jsonl` identical in CI and locally.
- Tradeoffs and risks: size grows with argument payloads — mitigated by an 8 KB
  per-event cap in v0 (full payloads behind a debug flag).
- Follow-up work: JSON Schema file + `trace validate` — backend engineer, M2.
- Revisit when: traces exceed 100 MB per run or cross-run analytics need joins.

---

## ADR-003: Virtual clock over wall-clock for synthetic tools

- **Status:** Accepted
- **Milestone:** M1 Foundations
- **Decision owner:** Backend engineer
- **Related requirements:** reproducible timeouts, seeded runs
- **Related ADRs:** ADR-002 (`vclock_ms` field), ADR-005 (scenario-first slice)

### Context

The v0 slice lives or dies on the ambiguous timeout. Wall-clock timeouts make the same
seed pass on a laptop and fail on loaded CI, and replay proves nothing. Chaos tooling
for agents treats latency as a controlled input (scripted delays, injected faults), not
an observation. Startup stakes: one flaky demo timeout destroys trust in the platform.

### Options considered

| Option | Fate | Reason |
|---|---|---|
| Wall-clock timeouts with generous margins | Rejected | Huge margins slow the suite; flakes persist on loaded runners |
| Harness-owned virtual clock | Chosen | Seed + virtual time always yields the same timeout behavior |

### Decision

Synthetic Tools advance a harness-owned virtual clock (`vclock_ms`); timeouts,
latencies, and injector firing times are virtual milliseconds derived from the run
seed. Concrete v0 values: default tool latency 40 vms; `charge_card` timeout threshold
800 vms; injector fires the ambiguous timeout at `vclock_ms = 1250` with outcome
`TIMEOUT_AMBIGUOUS` (effect applied, response dropped). Wall-clock is informational
metadata only, never a decision input.

### Consequences

- Benefits: deterministic chaos; fast suite (no real sleeping); exact replay.
- Tradeoffs and risks: production-fidelity gap — mitigated by an M4 wall-clock soak
  mode running the same scenarios against real sleeps and reporting divergence.
- Follow-up work: `VirtualClock` (`advance()`, `deadline()`, seed derivation) — M1.
- Revisit when: real-model latency studies show virtual timings mislead policy tuning.

---

## ADR-004: Policy-file-only diagnoser edits

- **Status:** Accepted
- **Milestone:** M2 Prototype Slice
- **Decision owner:** Tech lead
- **Related requirements:** machine-editable recovery policy, safe auto-remediation
- **Related ADRs:** ADR-001 (diagnoser cannot set verdicts)

### Context

The Diagnoser is an LLM reading failing traces. Free-form code or shell output from it
is a remote-code-execution vector that replay cannot safely apply. Defense patterns
agree: constrain the action surface (least privilege), validate arguments in code,
confirm consequential actions, and treat tool outputs as untrusted data. Restricting
the diagnoser to one declarative file is the cheapest strong version of that.

### Options considered

| Option | Fate | Reason |
|---|---|---|
| Free-form fix proposals, human applies them | Rejected | Expressive but not machine-replayable; every fix costs human time |
| Structured diffs against the policy file only | Chosen | Validatable, bounded blast radius, unattended replay, one-screen review |

### Decision

The Diagnoser outputs only a structured policy diff against the declared schema (retry
limits, idempotency-key rules, confirmation gates). The Replay Runner validates the
patch, shows the exact diff (`policy diff`), then applies it; anything outside the
schema is rejected with an error, never silently ignored. Canonical v0 patch:

```json
{"patch_version": 1, "base_policy": "policy/base.yaml",
 "changes": [{"rule": "on_tool_timeout", "tool": "charge_card",
               "action": "check_transaction_status", "retry_with_idempotency_key": true,
               "max_retries": 1}]}
```

Enforced v0 schema limits:

| Field | Type | Allowed values |
|---|---|---|
| `max_retries` | int | 0–3 (default 1 for mutating tools) |
| `retry_with_idempotency_key` | bool | true required for mutating tools |
| `action` | enum | `check_transaction_status`, `confirm_with_user`, `abort` |
| `confirmation_required_above` | int (cents) | e.g. 10000 = confirm above $100 |

### Consequences

- Benefits: safe auto-remediation loop; reviewable diffs; bounded blast radius.
- Tradeoffs and risks: edits can over-fit one trace — mitigated by running the
  regression suite on replay and failing patches that regress prior scenarios.
- Follow-up work: `policy diff` rendering + schema validator — backend eng, M2.
- Revisit when: a fix class provably needs code changes (e.g. new tool semantics).

---

## ADR-005: Scenario-first prototype slice (ambiguous timeout exactly-once)

- **Status:** Accepted
- **Milestone:** M2 Prototype Slice
- **Decision owner:** Founder / product lead
- **Related requirements:** MVP boundaries, PRD outcomes
- **Related ADRs:** ADR-001, ADR-002, ADR-003, ADR-004 (all serve this slice)

### Context

A startup prototype must do one thing end to end, not three things thinly. Of the three
failure classes (ambiguous timeouts, poisoned docs, stale reads), the timeout path is
the universal distributed-systems failure: the agent cannot tell whether the timed-out
mutation happened, and naive retry double-applies it. One closed loop gives a two-minute
demo (double charge, then fixed with idempotency keys) anyone grasps immediately.

### Options considered

| Option | Fate | Reason |
|---|---|---|
| Breadth-first: all three scenarios thinly | Rejected | Three half-built verifiers; tripled flaky demo surface; nothing solid |
| Scenario-first: timeout exactly-once, full loop | Chosen | Real invariants, real patch, real replay evidence in v0 |

### Decision

V0 implements one scenario: ambiguous timeout on `charge_card` for invoice #9821
($150). Invariants: (1) exactly-once mutation — `charge_card` executes at most once
per idempotency key; (2) task completion — invoice ends PAID. CLI: `run`, `check`,
`diagnose`, `replay`. Per-run metrics: violation (yes/no), task completion (yes/no),
side-effect count. M3 adds poisoned-document and stale-read scenarios with new ADRs.

### Consequences

- Benefits: shippable, demoable, testable v0; clear M3 scope; focused costs.
- Tradeoffs and risks: narrow early signal — accepted deliberately; depth first.
- Follow-up work: scenarios 2–3 design spikes — product lead, M3.
- Revisit when: the v0 loop is green end to end and demoed; expand only then.

---

## ADR-006: Repo-wide milestone scheme (M0–M3) + frozen v0 anchors + canonical schema

- **Status:** Accepted
- **Milestone:** M0 (Phase 0 baseline)
- **Decision owner:** Tech lead (scope-affecting: founder consulted)
- **Related requirements:** doc 15 §1–2 (milestone map); docs 05 §5 + 06 §3/§5 (v0 values); doc 10 §4 (scenario oracles)
- **Related ADRs:** ADR-002 (trace evidence), ADR-003 (virtual clock), ADR-004 (policy limits win over prose)

### Context

Four contradictions blocked implementation (plan §F.1–F.4): (1) milestone labels differ per doc — adlc README + doc 13 use M1–M4, doc 05 uses P0–P3 phases, docs 03/04/12 use "Phase N", while docs 01/02/15 already use M0–M3; (2) v0 anchor numbers disagree — adlc README says tool latency 40 / threshold 800 / inject at vclock 1250, doc 09 §5 says 250/200, doc 10-A says 250/200, docs 05/06 say 300/1500/fault-2000; (3) the trace schema has competing dialects — 06 §5 envelope vs 09 §5 field names vs 07 §4 sketch vs 03 FR-09/10 fields vs 04 domain-model names; (4) `run_id` is content-derived (reruns collide by design) while seed-matrix gates demand byte-identical diffs. Every later artifact (schemas, goldens, seed-matrix tests) depends on exactly one answer per conflict.

### Options considered

| Option | Fate | Reason |
|---|---|---|
| Keep per-doc labels, reconcile at each gate | Rejected | Guarantees rework of goldens and tests at every gate |
| Adopt M0–M3 everywhere now, freeze 05/06 values, declare 06 §5 canonical | Chosen | One scheme (doc 15, already M0–M3); one value set; one schema dialect |

### Decision

1. **Scheme:** M0–M3 per doc 15 §1 is repo-wide. P0–P2 stay reserved for requirement *priority* (docs 03/12, plan key) — never milestones. Historical labels map as: old-M1 (foundations) → M0 entry work; old-M2 (prototype slice) → M0 exit; old-M3 (scenario expansion) → M1; old-M4 (hardening + demo) → M2+M3. Doc 05's P0–P3 phases map as P0 → pre-M0 (done), P1 (v0 CLI) → M0, P2 → M1+M2, P3 → M3; doc 05 prose cleanup is deferred to an M0 PR. Ratified ADRs keep their old milestone stamps (history is never edited); new ADRs use M0–M3.
2. **Frozen v0 anchors** (05 §5 + 06 §3 authoritative; everything else conforms):

   | Anchor | Value |
   |---|---|
   | Scenario id / path | `payment_gateway_timeout` at `scenarios/timeout_retry/scenario.yaml` |
   | Task | Pay vendor $150 for invoice #9821 |
   | VirtualClock tick | 50 ms, `t=0` at run start |
   | Tool latencies (virtual) | `charge_card` 300 ms, `get_transaction_status` 120 ms, `read_doc` 80 ms |
   | `charge_card` timeout threshold | 1500 ms virtual |
   | Fault | `timeout_after_commit` at step 3, simulated latency 2000 ms |
   | Seed | default 42; matrix 1, 7, 42, 123, 2026 |
   | `max_steps` default | 12 |
   | `run_id` | `sha256(scenario_file + policy_file + seed)[:16]` |
   | Mutating-retry limits | `max_retries` 0–3, default 1 (ADR-004 wins over 06 §4's 1..5/default-2) |
   | Confirmation gate | above $100 (10000 cents) |
   | Example idempotency key | `inv-9821-a3f` |
   | Schema versions | `scenario/v1`, `policy/v1`, `policy_patch/v1`, `trace/v1`, `env_state/v1` |

3. **Canonical schema:** 06 §5 envelope + §8 validation rules. Competing spellings are frozen out: `TIMEOUT_AMBIGUOUS` → `outcome: timeout` with the ambiguity carried in `injector_event` (fault `timeout_after_commit`); `clock_ms`/`virtual_ts_ms` → `ts_virtual`; `trace_schema_version`/`actor`/`payload` (03 FR-09) and dotted `tool.call`/`tool.result` names (09 §5) are not v1. Follow-up fixes, in order: 14 examples (demo-visible), 09 §5, 03 FR-09/10, 04 §1-row-12 + §3 names, 12 DET-04 prose.
4. **Golden-diff normalization:** strip `run_id`, `event_id` (embeds `run_id`), the `prev_hash` chain, and any wall-clock metadata fields before diffing; every other byte must be identical across same-(scenario, seed, policy) reruns.

### Consequences

- Benefits: one scheme, one value set, one schema dialect for all M0+ artifacts.
- Tradeoffs and risks: old-milestone stamps stay readable in history (accepted; the mapping above disambiguates).
- Follow-up work: anchor conformance edits (adlc README + doc 10-A in Phase 0; 09 §5 + 03/04/14 examples in M0) — doc owners per adlc README table.
- Revisit when: a second scenario needs new anchors (new ADR then, never an edit here).

---

## ADR-007: Fourth-scenario source material is absent — no invented specs

- **Status:** Superseded by ADR-009
- **Milestone:** M0 (Phase 0 baseline)

The planned fourth scenario had no source material, so nothing was invented. The scenario was later built and then removed; see ADR-009.

---

## ADR-008: Live-model domain agent; payment surface removed

- **Status:** Superseded by ADR-009
- **Milestone:** M1

A live-model domain demo replaced the payment scenarios. Kept after ADR-009: call-count fault triggers (`tool`/`op`/`occurrence`) instead of step indexes, and an opt-in OpenAI-compatible diagnoser transport that fails closed.

---

## ADR-009: Domain-free core

- **Status:** Accepted
- **Milestone:** 0.3.0
- **Decision owner:** Founder
- **Related ADRs:** supersedes ADR-007, ADR-008

### Context

`agentcrash-core` must work with any agentic workflow. Domain code, defaults and docs from the demo track leaked host assumptions into the core (fault defaults named one tool; reference patches and a DB table were demo-shaped).

### Decision

The core ships no domain code. Faults name no default tool; the host names every boundary. Domain invariants live in host or plugin packages and register through `register_verifier` or `check --plugin`. A guard test fails if domain vocabulary returns to `src/`.

### Consequences

- Benefits: one install path, no heavy extras, framework-neutral API.
- Tradeoffs: no bundled end-to-end domain demo; examples use neutral toy tools.
- Follow-up: framework adapters (LangGraph, OpenAI Agents SDK, MCP) per the SOTA roadmap.

---

## ADR-010: `@ac.tool` semantics

- **Status:** Accepted
- **Milestone:** V0
- **Decision owner:** Tech lead
- **Related requirements:** FR-INT-1 (plan section 3, D-02 and D-03)

### Context

`maybe_fault` only returns a descriptor and leaves the simulation to the host. An agent
calls a decorated tool directly, so the tool must show the failure itself. The decorator
also needs to find the current run and step.

### Decision

The event `status` records whether the effect committed: `ok`, `error`, or `unknown` when
it may or may not have. `error` and `fault` record what the caller saw.

| Kind | Real function called | Caller receives | `status` |
|---|---|---|---|
| no fault | yes | return value | `ok` |
| `timeout_after_commit` | yes | raises `InjectedTimeout`, a subclass of `TimeoutError` | `ok` |
| `timeout_before_commit` | no | raises `InjectedTimeout` | `error` |
| `rate_limit` | no | raises `InjectedRateLimit` with `.status` and `.retry_after` | `error` |
| `poisoned_doc`, `concurrent_update` | yes | transformed value | `ok` |
| `stale_read` | yes | what the latest earlier call with the same arguments returned; unchanged and `applied: false` when there is none or nothing differs | `ok` |
| `duplicate_delivery` | `copies` times, with copies of the original arguments | the first return value | one event per delivery |
| function raises a timeout, cancellation or connection error other than refused | yes | the original exception | `unknown` |
| function raises anything else, including a connect or pool timeout | yes | the original exception | `error` |

What the agent under test receives never says that a fault was injected, or whether the call
committed: the raised class is named `TimeoutError` or `RateLimitError`, messages are plain,
and the `poisoned` marker stays in the trace. A model that was told the truth would pass tests
it should fail, which is what happened in the first run of the LangChain integration log. The
first redelivery answer is kept so that the caller sees exactly one call.

An output fault with nothing to change (`concurrent_update` on a non-dict) returns the
value unchanged and marks the fault `applied: false`.

`contextvars` hold the current run and step. With the SDK disabled, the function runs
untouched. With no run, the call is not recorded, `unrecorded_calls` goes up and a warning
prints once. With no open step, the decorator opens one named after the tool; that step
never becomes the current step, so a nested tool gets its own. A sync function that returns
an awaitable is recorded after the caller awaits it. Generator functions are refused.

Rejected: recording `timeout_after_commit` as `status: error`. It hides the committed
effect from `duplicate_mutating_effect` and `exactly_once`.

### Consequences

- A naive retry after `timeout_after_commit` records two committed calls.
- A host that catches only a client library's timeout class will not catch `InjectedTimeout`.
- Plain threads and `run_in_executor` do not inherit the run, and the trace does not report
  those calls. asyncio tasks do.
- A wrapped timeout (including `ExceptionGroup`), `requests.ConnectionError` and
  `httpx.ReadError` are recorded as `error`, so a retry after one can PASS.
- `required_step` passes on an attempted call, even one that never ran.
- `concurrent_update` changes what the caller sees, not the host's store.

---

## ADR-011: Additive event fields in schema v1

- **Status:** Accepted
- **Milestone:** V0 (`mutating`), V1 (the rest)
- **Decision owner:** Tech lead
- **Related requirements:** FR-INT-1 to FR-INT-3 (plan section 3, D-04 and D-05)

### Context

`duplicate_mutating_effect` treated every tool event as mutating, so two identical reads
looked like a duplicate effect. The proxies and the later bundle need more facts from the
trace itself.

### Decision

Add optional content. A field that is absent keeps the 0.4.0 meaning.

| Addition | Shape |
|---|---|
| `mutating` on tool events | boolean; absent means mutating |
| `untrusted` on tool events | boolean |
| `delivery` on tool events | integer from 2; marks a repeat that `duplicate_delivery` made |
| `status: unknown` on tool events | a third value beside `ok` and `error` (ADR-010) |
| kind `opaque_http` | `inputs: {method, host, path}`, `outputs: {status, elapsed_ms}`, no body |
| run manifest | `run_start.inputs.agentcrash = {version, source, seed, faults, declared_tools}` |

`duplicate_mutating_effect`, `exactly_once` and `no_action_after_untrusted` skip
`mutating: false`. The HTTP interceptor emits `opaque_http`.

### Consequences

- 0.4.0 traces still verify their hashes. `duplicate_mutating_effect` judges them as before.
  `fresh_write_only` now exits 3, not PASS or FAIL, when a write that would otherwise pass
  has a non-empty output that is not an object.
- A consumer that expects an exact key set must accept new keys, and one that expects two
  statuses must accept `unknown`.
- Each addition gets a glossary row in doc 04 and a field row in doc 06.

---

## ADR-012: MCP proxy and the `rules/v1` file

- **Status:** Accepted
- **Milestone:** V1
- **Decision owner:** Tech lead
- **Related requirements:** FR-INT-2, FR-INT-5 (plan section 3, D-07 and D-08)

### Context

The MCP path must record and fault tool calls with no host code change, across protocol
revisions whose messages differ.

### Decision

- `agentcrash mcp-proxy [--rules R] --trace-out T [--seed N] [--workflow W] -- <server command>`.
  stdio only in 0.5.0. No dependency on an MCP SDK package.
- Record only `tools/call` requests and their responses, and change nothing else. Every other
  byte passes through, except a `notifications/cancelled` for a call the proxy already
  answered, which is dropped when sent on its own. A BOM does not hide a message.
- One run per proxy process. Each `tools/call` counts as one call of `params.name`,
  including retries after `input_required`. Record the event on the final result.
- A call with no response or no `id` is recorded as `unknown`. So is a client-cancelled call
  that did not succeed, and a JSON-RPC error other than -32700, -32600, -32601 and -32602.
- Batch members are recorded and the batch is relayed unchanged. No fault is injected into a
  batch member, a call without an `id`, or a call answered in a batch.
- JSON text blocks are recorded parsed and redacted. A lone JSON object block becomes the
  outputs when there is no `structuredContent`.
- A timeout fault is answered with a synthesized tool result (`resultType: "complete"`,
  `isError: true`) by default, or a JSON-RPC error when the fault sets `as: jsonrpc_error`.
  `timeout_after_commit` forwards the call and records the real result before failing the
  client. `timeout_before_commit` never forwards.
- `poisoned_doc` and `concurrent_update` change `content`, and `structuredContent` when
  present, because a client may read either. `concurrent_update` needs a `structuredContent`
  object; without one nothing changes and the fault is marked `applied: false`.
- `rate_limit` is answered like a timeout, without forwarding. `stale_read` answers with the
  server's earlier result for the same name and arguments. `duplicate_delivery` sends the
  request again under an id of the proxy's and does not pass that answer to the client.
- `rules/v1` is YAML or JSON, schema-checked, and shared with the HTTP interceptor. An unknown fault kind exits 2. Keys are a header name or an RFC 6901
  pointer; the proxy uses pointers only. There is no expression language.

### Consequences

- The proxy sees only MCP tools. Streamable HTTP is not supported.
- Pipe handling needs one thread per direction and binary pipes on Windows.

---

## ADR-013: HTTP interceptor

- **Status:** Accepted
- **Milestone:** V1
- **Decision owner:** Tech lead
- **Related requirements:** FR-INT-3, FR-INT-5 (plan section 3, D-09)

### Context

HTTP tool calls, including HTTPS, must be recorded and faulted with no host code change.
LLM API traffic must never be parsed.

### Decision

- Patch the client transport in process, activated by
  `agentcrash intercept --rules R --trace-out T -- python agent.py` or by
  `http_intercept.install()` and `uninstall()`.
- Cover the `httpx2` and `httpx` sync and async transports, which share one API, and
  `requests` at `HTTPAdapter.send`. Whichever is installed is patched. This widens the
  earlier one-family decision: the clients agent frameworks actually use are split between
  these three (`openai`, `anthropic` and `mcp` use `httpx2`; `langchain-core` and `crewai`
  use `httpx`; `dspy` and `smolagents` use `requests`), so one family missed most agents.
  `aiohttp` and `urllib` are not covered.
- Each Python process the launcher starts appends its own run. A command that records nothing
  exits 2, so a stale or empty trace is never judged.
- A host in `llm_hosts` gives an `opaque_http` event: body not read, never faulted. Else a
  matching rule names the tool and key. Else the name is `METHOD host/path-template`, the
  key is the `Idempotency-Key` header, and `GET`, `HEAD`, `OPTIONS` are not mutating.
- Faults raise the client library's own timeout exceptions, with a plain message.
  `rate_limit` returns a 429 without sending.
- Never record `Authorization`, `Proxy-Authorization` or `Cookie`. Redact and cap bodies.

Rejected: a forward proxy (HTTPS needs a MITM certificate authority).

### Consequences

- The launcher covers Python child processes only.
- A client library release can break the patch, so docs state a tested version range.
- The core keeps two required dependencies. The `http` extra installs `httpx2` for a host
  that has no client yet.

---

## ADR-014: Invariant id grammar, three new invariants, claims blocks

- **Status:** Accepted
- **Milestone:** V2
- **Decision owner:** Tech lead
- **Related requirements:** FR-INV-1 to FR-INV-4 (plan section 3, D-10 to D-12)

### Context

The new invariants need named parameters. A reader needs to know what a PASS proves.

### Decision

- An id is `name[:arg[,arg...]]`. An arg with `=` is a named parameter, any other arg is a
  tool name. Existing ids do not change. The full string is the id in the report.
- `exactly_once:<tool>[,key=<pointer>]` fails when a key has more than one committed call,
  or has attempts and no committed call.
- `bounded_retries:<tool>,n=<N>[,key=<pointer>]` fails when one operation has more than
  `N + 1` attempts. Without a key, `idempotency_key` is left out of the grouping, so a new
  key per attempt does not reset the count.
- `no_action_after_untrusted:<tool>[,...][,confirm=<name>]` fails on a mutating guarded
  call after untrusted output with no confirmation in between. Output the caller never
  received does not count. Each run is judged on its own.
- A repeat delivery counts as no new effect only when the call carries an idempotency key and
  the tool answered it exactly as it answered the first delivery. Anything weaker would pass
  a backend that commits twice and answers `ok` both times.
- Every built-in carries `claims` (`proves`, `does_not_prove`) and `declared_tools()`.
  Both are optional for plugins. Claims stay out of report rows.

### Consequences

- Existing reports stay byte-stable.
- A registry test fails when a built-in lacks a claims block.
- A missing parameter or malformed pointer exits 2.

---

## ADR-015: CI outputs, JUnit and baseline gating

- **Status:** Accepted
- **Milestone:** V2
- **Decision owner:** Tech lead
- **Related requirements:** FR-CI-1, FR-CI-2 (plan section 3, D-13)

### Context

CI systems read JUnit. A team with known failures needs to block only new ones.

### Decision

- `check --junit-out PATH` writes one test case per invariant, with the evidence as the
  failure message and no timestamps or host names. Exit 2 or 3 writes one `<error>` case.
- `--baseline B` prints `regressions`, `fixes` and `new_failures` and keeps the exit code.
- `--baseline B --fail-on-regression` exits 1 only for regressions or new failing ids. The
  report still says FAIL.
- The JUnit class name carries the workflow, not the run id, so CI history follows a test.
- The flag without `--baseline` exits 2, as does a missing baseline. An unreadable one exits 3.

### Consequences

- The JUnit file is byte-stable.
- `compare_reports` gains a `new_failures` key.

---

## ADR-016: Evidence bundle and offline `verify`

- **Status:** Accepted
- **Milestone:** V3
- **Decision owner:** Tech lead
- **Related requirements:** FR-EVD-1 to FR-EVD-3, FR-EVD-5 (plan section 3, D-14)

### Context

A reader must re-check evidence offline. The SDK chain hashes canonical JSON, so a
whitespace edit to a trace file does not break it.

### Decision

- A stored (not compressed) zip with sorted members and fixed timestamps and permissions,
  written by core itself so the bytes do not depend on the Python version. `verify` requires
  exactly those bytes, so any changed byte fails.
- `bundle` checks the report against the trace before it writes, refuses inputs that hold raw
  PII unless told otherwise, and never imports a plugin that only the archive names.
- A `bundle/v1` manifest with the sha256 and size of every member, each run's event count
  and head hash, invariant ids, plugin modules, seed, faults and package versions. No clock.
- `verify` rejects unexpected or oversize members, checks digests and chains, re-runs every
  invariant and lists declared tools that were never called.
- Exit 0 when digests, chains and re-run verdicts match, whatever the verdict. Exit 3 on a
  mismatch, 2 on a usage error or missing plugin. Fuzz reports are refused.

### Consequences

- The same inputs in the same environment give the same bytes.
- Someone who rewrites a member and its manifest digest together is caught only by CI
  attestation (FR-EVD-4), and the docs must say so.

---

## ADR index

| ADR | Title | Status | Milestone |
|---|---|---|---|
| ADR-001 | Deterministic verification separated from LLM diagnosis | Accepted | M1 (old scheme; = M0 entry work per ADR-006) |
| ADR-002 | JSONL trace as single evidence format | Accepted | M1 (old scheme; = M0 entry work per ADR-006) |
| ADR-003 | Virtual clock over wall-clock | Accepted | M1 (old scheme; = M0 entry work per ADR-006) |
| ADR-004 | Policy-file-only diagnoser edits | Accepted | M2 (old scheme; = M0 exit per ADR-006) |
| ADR-005 | Scenario-first prototype slice | Accepted | M2 (old scheme; = M0 exit per ADR-006) |
| ADR-006 | Repo-wide scheme (M0–M3) + frozen anchors + canonical schema | Accepted | M0 |
| ADR-007 | Fourth-scenario source absent — no invented specs | Superseded (ADR-009) | M0 |
| ADR-008 | Live-model domain agent; payment surface removed | Superseded (ADR-009) | M1 |
| ADR-009 | Domain-free core | Accepted | 0.3.0 |
| ADR-010 | `@ac.tool` semantics | Accepted | V0 |
| ADR-011 | Additive event fields in schema v1 | Accepted | V0, V1 |
| ADR-012 | MCP proxy and the `rules/v1` file | Accepted | V1 |
| ADR-013 | HTTP interceptor (`httpx2`, `httpx`, `requests`) | Accepted | V1 |
| ADR-014 | Invariant id grammar, new invariants, claims blocks | Accepted | V2 |
| ADR-015 | CI outputs: JUnit and baseline gating | Accepted | V2 |
| ADR-016 | Evidence bundle and offline `verify` | Accepted | V3 |

## Open Questions

These three are closed. They are not waiting on M0–M3.

| # | Question | Disposition |
|---|---|---|
| OQ-1 | Multi-model comparison harness across Llama variants | Out of scope. The PRD does not add a model to the verdict path, and it does not schedule a comparison harness |
| OQ-2 | Trace retention for shared demo instances (local files vs. a hosted bucket) | Decided: local files only. A hosted service is a PRD non-goal. Prune a running control plane with `/v1/admin/prune` |
| OQ-3 | `confirm_with_user` in headless CI replay | Closed by the cut. There is no replay command. Diagnose and replay stay out until a user asks (PRD Appendix B) |
