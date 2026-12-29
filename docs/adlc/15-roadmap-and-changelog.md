# 15 - Roadmap and Changelog (AgentCrash)

**Status:** Aligned to the PRD | **Owner:** Founder / technical lead
**Baseline:** `agentcrash-core` 0.4.0. V0 and V1 are done in the source tree, neither released. **Forward plan:** [`docs/PRD.md`](../PRD.md) sections 6 and 7 and Appendix B.
**Gating rule:** no calendar dates. The owner replied `go` on the [implementation plan](../plans/0.5.0-core-implementation-plan.md). A milestone exits only when its exit criteria are evidenced.
**Shipped history:** `CHANGELOG.md` wins over section 5 if they differ.

## 1. Where this stands

0.4.0 is the baseline the PRD was written against: seeded faults, pure invariants, hash-chained traces, optional HMAC, OpenTelemetry-compatible span export with no extra required dependency, a fuzzer, and a control plane that defaults to SQLite WAL.

The older roadmap (`docs/plans/2026-11-14-sota-roadmap.md`, items R1-R7, milestones M0-M3) is not the plan for 0.5.0. It was removed from the tree and remains in git history. Where it conflicted with the PRD, the PRD wins. Several R items were cut; the trigger that would reopen each one is in PRD Appendix B.

**FR-DOC-2 and FR-DOC-3.** Both name files that were removed (`docs/architecture-decoupling.md` and the old roadmap). Those files are not restored. FR-DOC-2, one overhead statement, is satisfied by [doc 12](12-non-functional-requirements.md), NFR-PERF-01. FR-DOC-3, "where we stand" at 0.4.0, is satisfied by this section.

## 2. Forward milestones (PRD section 7)

The order and the gates below still apply.

| Milestone | Scope | Exit | Status |
|---|---|---|---|
| V0 docs and decorator | FR-DOC-1..4, FR-INT-1, FR-INT-4 | Docs match this positioning and the 0.4.0 design; `@ac.tool` matches the manual 3-call trace pattern; `AGENTCRASH_DISABLED=1` leaves return values unchanged | Done, unreleased |
| V1 proxies and two workflows | FR-INT-2, FR-INT-3, FR-INT-5, FR-REF-1, FR-REF-2 | MCP and HTTP each produce a verdict; the real-agent integration log is written and its bugs are fixed; **then** run the validation gate | Done, unreleased: MCP proxy (FR-INT-2, MCP half of FR-INT-5), HTTP interceptor (FR-INT-3, HTTP half of FR-INT-5), checkout workflow (FR-REF-1) and the real-agent run (FR-REF-2, [integration log](../integration-logs/dspy-airline.md)). The validation gate has not run |
| V2 vocabulary and CI | FR-FLT-1..3, FR-INV-1..4, FR-CI-1, FR-CI-2 | `rate_limit`, `stale_read`, `duplicate_delivery`; `exactly_once`, `bounded_retries`, `no_action_after_untrusted`; claims block on every built-in; JUnit; `--baseline` with `--fail-on-regression` | Not started |
| V3 evidence | FR-EVD-1..3, FR-EVD-5, then FR-EVD-4 and FR-REF-3 if the gate allows | `agentcrash bundle` and `verify`; tamper test fails; scope sentence and declared-only sentence present | Not started |

Release 0.5.0 after V3. Decide the `develop` to `main` path before V0.

### Validation gate (not a milestone of features)

After V1, and only then: 5 developer sessions and 3 governance-reader conversations. Stop rules, hypotheses H1-H4, and the rule that a theme counts only when 3 or more people raise it are in PRD section 6. Five sessions are not a percentage. If nobody can be recruited in the window the owner sets, ship 0.5.0 as specified and log that the gate did not run.

## 3. What happened to R1-R7

| Old id | Old item | Disposition under the PRD |
|---|---|---|
| R1 | Framework adapter packages, plus a `@ac.tool` decorator | Decorator moves to V0 (FR-INT-1). Adapter packages are cut. MCP is a proxy (FR-INT-2), not an adapter package. CrewAI and pydantic-ai are recipes or nothing |
| R2 | Fault catalog v2, including 5xx, latency, partial response, schema drift, LLM-layer faults | V2 keeps `rate_limit`, `stale_read`, `duplicate_delivery` only. The rest is Appendix B |
| R3 | Invariant library v2, including a split between "injection ignored" and "injection refused" | V2 keeps `exactly_once`, `bounded_retries`, `no_action_after_untrusted`, plus a claims block. The ignored-vs-refused split is cut because it is not deterministic |
| R4 | `sweep`, pass^k, fault-tolerance curves | Cut until a user runs more than one seed per CI job by hand. `compare_reports` already exists; wiring it to `--fail-on-regression` is V2 (FR-CI-2) |
| R5 | OpenTelemetry export | Shipped in 0.4.0 as span dicts (`to_otel_spans`, `export_otel_spans`). No pinned GenAI convention version is claimed. JSONL stays the evidence of record |
| R6 | Generic diagnose and replay | Cut until a user asks for automated fixes after a verdict |
| R7 | Release hygiene | Partly done in 0.3.0/0.4.0 (license, trusted publishing workflow, migration table, perf budget). Still open: yank decision for 0.2.0, and this doc set matching the PRD (this revision) |

## 4. Non-goals

Carried from PRD section 4. No domain logic in core. No LLM in a verdict. No orchestration. No per-framework adapter packages in 0.5.0. No plugin discovery, hosted service, attack corpus, or dashboard redesign. No compliance claims. No new signing scheme.

## 5. Changelog

Versions follow SemVer. While the version is `0.x`, minor releases may break the API. The text below is a pointer. `CHANGELOG.md` is complete.

### Unreleased

`@ac.tool`, `InjectedTimeout`, `mutating` and `untrusted` event fields, run manifest, `rules/v1`, `agentcrash mcp-proxy`, `agentcrash intercept` with the `httpx2` HTTP interceptor, `tool_succeeded`, `exactly_once`, checkout reference workflow, Windows in CI. `duplicate_mutating_effect` now skips `mutating: false` and counts the new `unknown` status. Redaction covers more key names and every `error`.

### 0.4.0

Production-path release on top of the domain-free core.

- Non-blocking export; flush stays best-effort.
- Control plane: SQLite WAL by default (`AGENTCRASH_STORAGE`), in-memory backend, Postgres when `AGENTCRASH_DB_URL` is a Postgres URL.
- Optional HMAC on traces (`WorkflowConfig.signing_key`, `check --signing-key`). SDK signatures and `TraceWriter` signatures are checked by the matching verifier.
- `to_otel_spans` / `export_otel_spans`. No new required dependency.
- `check --fuzz` with `--max-cases` and `--seed`.
- Redaction adds a Luhn check on card-like runs and strips JWT-shaped and cloud-token strings.
- Catalog text for `poisoned_doc` describes output injection. Do not document that kind as an inert marker.

### 0.3.0

Chaos engineering for any agentic workflow: the core no longer ships domain code (ADR-009).

**Breaking changes**

| Removed | Why | Do this instead |
|---|---|---|
| `agentcrash.db` | Tables were shaped for one demo app | Control plane, or persist `ac.trace(run_id)` yourself |
| `agentcrash.policy.reference_patch_for` and `reference_patch_s4_*` | Hard-coded fixes for one demo | Build a `policy_patch/v1` dict, or opt in to `fetch_live_patch` |
| A demo-specific tool-name constant in `agentcrash.verifiers` | Demo tool name | `FreshWriteOnly(tools=["your_store_tool"])` |
| The demo-domain extra | Domain stacks do not belong in core | Depend on them in your own package |
| Fault `default_params` naming a tool | Silently targeted a demo tool | Name the tool yourself. `concurrent_update` requires `key` and `updates` |
| Exporter de-duplication by `event_id` | Unbounded memory | The server de-duplicates on ingestion |

Preferred LLM endpoint variables: `AGENTCRASH_LLM_BASE_URL` and `AGENTCRASH_LLM_API_KEY`. Older names still work.

Also in 0.3.0: built-in invariants registered by `check`, MIT license, `tests/test_generic_core.py`, per-run hash chains, `check --verify-chain`, trusted-publishing workflow. Performance evidence for NFR-PERF-01 is in [doc 12](12-non-functional-requirements.md).

### 0.2.0

First installable split of the SDK, control plane and `check` CLI. It shipped domain code. Whether to yank it is still an open question (OQ-D4).

## 6. Cost tracking

Default runs make no model calls. Cost appears only when a host opts in to `fetch_live_patch` against its own endpoint. CI cost is the Python 3.11-3.13 matrix. Do not add a model to the verdict path to "save" a session.

## 7. Open questions

| # | Question | Owner | Resolve by |
|---|---|---|---|
| OQ-D1 | Which public agent is the FR-REF-2 target? | Founder | Before V1, after `go` |
| OQ-D2 | Who attends the 5 + 3 sessions, and what date skips the gate? | Founder | PRD section 6 |
| OQ-D3 | ODRL example in `examples/` or in the archived `NL-to-ODRL` project? | Founder | Before V3 |
| OQ-D4 | Yank 0.2.0? | Founder | Before V0 |
| OQ-D5 | Is `develop` ahead of `main` on purpose for 0.4.0? | Founder | Before V0 |
