# 02 - Product Requirements Document and Project Brief (AgentCrash)

**Status:** Aligned to the PRD | **Owner:** Founder (product) | **Baseline:** `agentcrash-core` 0.4.0
**Product source of truth:** [`docs/PRD.md`](../PRD.md) (2026-12-15), target 0.5.0. The owner replied `go` on the [implementation plan](../plans/0.5.0-core-implementation-plan.md).
**This file:** the short brief. It states who the product is for, what 0.4.0 does, what 0.5.0 is allowed to add, and where the overhead number lives. It does not restate the requirement tables.

## 1. Summary

**One sentence:** AgentCrash gives a deterministic, re-runnable yes or no on what an agent did at its tool boundaries when those tools fail, with no model in the verdict.

**Product:** `agentcrash-core` (`import agentcrash`). Chaos engineering is a technique inside that sentence, and a PyPI keyword. It is not the name of the product category we lead with.

**What 0.4.0 does:** The host wraps named tool boundaries. AgentCrash injects reproducible faults (`timeout_after_commit`, `timeout_before_commit`, `concurrent_update`, `poisoned_doc`), records hash-chained JSONL with optional HMAC, and judges the trace with deterministic invariants.

**For whom:** a developer who owns a tool-using agent (plain Python today; LangGraph, OpenAI Agents SDK, CrewAI and MCP are host choices, not adapter packages). A risk or audit reader may be handed the output. v1 of the PRD makes that output readable. Features aimed at that reader wait for the triggers in PRD Appendix B.

**What it is not:** an agent framework, a judge, a dashboard product, or a compliance tool. The host owns the loop (ADR-009).

Lifecycle today: Wrap -> Inject -> Trace -> Check -> (opt-in) Propose a policy patch -> Re-check.

## 2. Problem statement

A **host developer** needs **a verdict they can re-run** on tool-boundary failures, because a correct final answer can hide a duplicate mutation, a lost update, or a write after untrusted content. Today, with 0.4.0, they hand-wrap every tool (`maybe_fault` plus `record_tool`, on the order of 10 lines) and choose from 4 fault kinds and 4 built-in invariants, all about write integrity.

That wrapping cost is the adoption bet in the PRD (hypothesis H1). The 0.5.0 plan answers it with a decorator, an MCP proxy and an HTTP interceptor, not with more judge scores.

Statements about what users want are hypotheses until the PRD section 6 sessions run. This brief does not turn them into facts.

## 3. Personas

| Persona | Role | Touchpoint today (0.4.0) | Touchpoint in the PRD (not in 0.4.0) |
|---|---|---|---|
| Host developer (primary) | Owns an agent; wants a first verdict | `AgentCrash`, `ac.run`, `step`, `record_tool`, `maybe_fault`, `@ac.workflow`, `agentcrash check` | `@ac.tool` and MCP proxy (both built, unreleased), HTTP interceptor (not built). Target: first verdict in under 15 minutes |
| Invariant author | Encodes a host rule | `register_verifier`, `check --plugin` | Same, plus a claims block on every built-in ("Proves" / "Does not prove") |
| CI job | Fails the build on a violated invariant | Exit codes, JSON report, `--fuzz`, `--verify-chain` | JUnit next to JSON; `--baseline` with `--fail-on-regression` |
| Governance reader (secondary, not a build target) | Reads what was and was not tested | A JSON report and a hash chain. HMAC helps only if they hold the key | Bundle summary, `verify`, declared-but-unexercised list. CI attestation is a recipe (FR-EVD-4), not a new signature scheme |

Platform and SRE work uses the same CLI and the optional control plane. It is not a separate product.

## 4. User journeys (shipped)

### Journey 1: first verdict (host developer)

1. `pip install agentcrash-core`.
2. Wrap the workflow: `ac = AgentCrash(WorkflowConfig(project="billing", environment="dev", fault_injection=True, seed=42))`, then `with ac.run("pay-invoice") as run:` and `with run.step("charge") as s:`.
3. Call `run.maybe_fault("payments.charge")` at the boundary and `s.record_tool(...)` after the call.
4. Arm a fault: `ac.configure_faults({"payments.charge": {"kind": "timeout_after_commit", "occurrence": 1}})`.
5. `python -m agentcrash check --trace run.jsonl --invariant duplicate_mutating_effect`.
6. Read the verdict. Exit code 1 means the workflow recorded two successful calls with the same inputs.

Success: a verdict with no model and no bundled demo. The overhead bench measures this path and the `@ac.tool` path. It does not measure an MCP or HTTP path.

### Journey 2: add a host invariant

1. Implement the verifier protocol and call `register_verifier`, or use `FreshWriteOnly(tools=["crm.update"])`.
2. Run `agentcrash check --plugin my_agent.invariants --trace run.jsonl --invariant my_rule`.
3. Add positive and negative trace fixtures in the host repo.

### Journey 3: gate CI

1. Run `agentcrash check --format json --report-out report.json`, with `--scan-pii` where traces leave the machine and `--verify-chain` when the chain matters.
2. Fail the job on exit 1, 2 or 3.
3. Optionally run `agentcrash serve`. The default store is SQLite WAL, so runs survive a process restart. Point `WorkflowConfig.endpoint` at it for ingestion. `compare_reports` can diff two reports; `--fail-on-regression` is PRD work (FR-CI-2), not a flag today.

### Journey 4: propose a fix (opt-in)

1. Set `AGENTCRASH_LLM_BASE_URL` and `AGENTCRASH_LLM_API_KEY` for any OpenAI-compatible endpoint.
2. Call `fetch_live_patch`. Output must validate as `policy_patch/v1` or it is refused.
3. Review the diff from `diff_policies`, apply with `policy.apply_patch`, re-run the host workflow, and re-check. The verdict still comes from the invariants.

The next two journeys need a source checkout. They are not in the 0.4.0 release.

### Journey 5: decorate a tool (unreleased)

1. Add `@ac.tool("payments.charge")` to the tool and `mutating=False` to reads.
2. Arm a fault and run the workflow inside `ac.run`. The agent sees `InjectedTimeout`.
3. Write `ac.trace(run_id)` to JSONL and run `check`.

### Journey 6: MCP tools, no code change (unreleased)

1. Write a rules file that names the fault and marks read-only tools.
2. In the MCP client's settings, launch `agentcrash mcp-proxy --rules rules.yaml --trace-out mcp.jsonl -- <server command>` in place of the server.
3. Use the agent as usual, then run `agentcrash check --trace mcp.jsonl --invariant duplicate_mutating_effect`.

## 5. Goals and the overhead number

Goals for 0.5.0 are G1-G4 in the PRD. Metrics and which of them are testable now are in PRD section 8. This brief does not invent a second set.

**Overhead, one source of truth.** Doc 12, NFR-PERF-01 and 01b, is the only place that states the budget and the measurement. Other docs cite it. They do not restate a different figure.

| Item | Value | Where |
|---|---|---|
| Budget | Median instrumented run at most 10% slower than the median bare run | Doc 12, NFR-PERF-01 |
| Measured on the manual SDK path | Stated only in [doc 12](12-non-functional-requirements.md) | `bench/run_overhead.py` |
| What that path is | 12 steps, 2 ms stub, `run` / `step` / `maybe_fault` / `record_tool` | Doc 12 section 2 |
| Decorator path (`@ac.tool`) | Same budget as the manual path (PRD FR-INT-1 and section 8). Measurement stated only in doc 12 | Doc 12, NFR-PERF-01b |

`docs/architecture-decoupling.md` is named by the PRD (FR-DOC-2) and was removed. [Doc 12](12-non-functional-requirements.md) is the one overhead statement, which satisfies FR-DOC-2. Do not add a second one beside it.

Other shipped targets, also owned by doc 12: 100-step trace at most 2 MB (measured about 38 KB), SDK must not raise into the host, domain vocabulary in `src/` is 0, tests need no network or model.

## 6. Scope

In the 0.4.0 package: SDK, four fault kinds, four built-in invariants plus plugins, tracer, optional HMAC, OpenTelemetry-compatible span dicts with no extra required dependency, seeded fuzzer on `check --fuzz`, policy schemas and merge patch, control plane (SQLite WAL default), `check` and `serve`.

Specified for 0.5.0 and not in 0.4.0, in PRD order: V0 docs and decorator (done, unreleased), V1 MCP proxy and HTTP interceptor plus two reference workflows (the MCP proxy and the checkout workflow are built and unreleased; the HTTP interceptor and the real-agent run are not built), V2 three more faults and three more invariants with claims blocks plus JUnit and baseline gating, V3 bundle and `verify`. The ODRL workflow is one reference example through `--plugin` (FR-REF-3), and only if the validation gate allows it. ODRL logic does not re-enter `src/`.

Cut from v1, with the trigger that would bring each item back: PRD Appendix B. That includes per-framework adapter packages, plugin entry-point discovery, LLM-layer faults, sweeps and pass^k, a control map to NIST or the EU AI Act, Ed25519 signing, and generic diagnose/replay.

## 7. Non-goals

- No LLM-as-judge in any verdict. An external judge score may appear later only as a labeled advisory field, and only if a user asks (Appendix B).
- No orchestration of the host's agent.
- No domain logic in core.
- No per-framework adapter packages in 0.5.0. Framework use is a tested recipe in `examples/` when that work is allowed, not a package.
- No plugin discovery system, no hosted service, no attack corpus, no dashboard redesign.
- No compliance claims and no control map in 0.5.0. Regulatory notes in PRD Appendix C are background for a later trigger. They are not marketing copy.
- No new signing scheme. Optional HMAC is already in 0.4.0. It checks casual edits when the reader has the secret. Third-party provenance, if the gate allows it, is a CI attestation recipe (FR-EVD-4), not a key the test author holds.
- No automatic repair of host source code. Patches change policy documents only.
- Real payment rails, real PII or production credentials in fixtures or traces.

## 8. Requirements pointers

Shipped, testable behavior: doc 03. Terms: doc 04. Design: doc 05. Data: doc 06. API: doc 07. NFRs: doc 12. Decisions already made: doc 08 (ADR-001 to ADR-009). Forward requirements and acceptance: [`docs/PRD.md`](../PRD.md) section 5. Do not copy those IDs into doc 03 until the tests exist.

## 9. Open questions

The five questions in PRD section 10 are the open product questions: which public agent FR-REF-2 should use, who the validation-gate conversations are, where the ODRL example lives, whether to yank 0.2.0, and whether the `develop` to `main` split is intentional. Doc 15 tracks them as OQ-D1 to OQ-D5.

Retired by the PRD, so they are not open:

| Old question | Why it is closed |
|---|---|
| Which framework adapter lands first? | Adapter packages are a non-goal until 3 users on one framework say recipes are not enough |
| Is `sweep` a CLI command? | Sweeps are backlog until a user runs more than one seed per CI job by hand |
| What does a host runner for diagnose/replay look like? | Diagnose and replay stay cut until a user asks for automated fixes |
