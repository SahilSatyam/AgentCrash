# 01 - Planning and Feasibility (AgentCrash)

**Status:** Aligned to the PRD | **Owner:** Founder / technical lead | **Baseline:** `agentcrash-core` 0.4.0
**Product direction:** [`docs/PRD.md`](../PRD.md) (2026-12-15), target 0.5.0. The owner replied `go` on the [implementation plan](../plans/0.5.0-core-implementation-plan.md).
**ADLC lens:** Startup feasibility. Milestone-gated, no calendar dates.

## 1. Project at a glance

- **Product:** AgentCrash, PyPI package `agentcrash-core` (import `agentcrash`, MIT, Python 3.11+), version 0.4.0.
- **One sentence:** a deterministic, re-runnable yes or no on what an agent did at its tool boundaries when those tools fail, with no model in the verdict.
- **How:** the host names tool boundaries. AgentCrash injects seeded faults, writes a hash-chained JSONL trace (optional HMAC), and judges it with pure invariants.
- **Framework-neutral by omission:** there is no adapter package. A host in plain Python, LangGraph, OpenAI Agents SDK, CrewAI or MCP uses the SDK the same way. The host owns the loop (ADR-009). Recipes, not packages, are how 0.5.0 will show that. Tools served over stdio MCP can also go through `agentcrash mcp-proxy` (unreleased).
- **Hard rule:** deterministic invariants own every verdict. A model may only propose a `policy_patch/v1` document (ADR-001, ADR-004).
- **Dependencies:** `pyyaml`, `jsonschema`. Optional extras: `server` (fastapi, uvicorn) and `dev`. OpenTelemetry export is dicts in-process. It does not add a required dependency.
- **Surface today:** SDK, four fault kinds, four built-in invariants plus plugins, tracer, optional HMAC, span export, fuzzer (`check --fuzz`), policy merge patch, control plane (SQLite WAL by default), CLI `check` and `serve`. Unreleased additions are in section 4.

## 2. Problem and opportunity

Agents call tools with real side effects. Evals mostly grade the final text, so a correct-looking answer can hide a double charge, a lost update, or a write that followed untrusted content. A timeout is ambiguous: the write may have committed. Most tools in this category score a run or call an LLM judge. A reviewer cannot re-run those to the same answer.

The PRD's market scan (Appendix A, collected 2026-12-15) is the evidence for the gap. It is a snapshot, not a demand study. No user interviews exist yet. Every claim about what users want stays a hypothesis until PRD section 6 runs.

What 0.4.0 still costs the host: hand-wrapping each tool and picking from a write-integrity catalog. The 0.5.0 bet is that lowering that wrap cost, and stating what a verdict does not prove, matters more than adding a judge.

## 3. Options considered

| Option | Verdict | Reason |
|---|---|---|
| Ship a bundled demo app with scenarios, a runner and a model adapter | Rejected (removed in 0.3.0) | Domain assumptions leaked into core (ADR-009) |
| Ship a domain-free SDK the host wraps around its own loop | Chosen, and shipped | One install path, two required dependencies |
| LLM-as-judge for verdicts | Rejected | Non-deterministic; a reviewer cannot re-run it (ADR-001). Still a non-goal in the PRD |
| Own the agent loop | Rejected | Host owns the loop |
| Per-framework adapter packages as the integration path | Cut from 0.5.0 | Frameworks change often. The PRD uses a decorator, an MCP proxy and an HTTP interceptor instead. Adapters return only if 3 users on one framework say recipes are not enough |
| New signature scheme (Ed25519) for third-party proof | Cut | A local key held by the test author is weak provenance. HMAC already covers casual edits. CI attestation is the PRD's provenance recipe, and only if the gate allows it |
| Compliance control map in v1 | Cut | No named governance user has said they would rely on it. Appendix C of the PRD is notes, not a claim |

## 4. What is already built

Shipped through 0.4.0 (doc 15 and `CHANGELOG.md`):

1. SDK with event schema v1, hash chain, optional HMAC, write-time redaction (including Luhn card checks and JWT or cloud-token shapes), bounded export, best-effort flush. `AGENTCRASH_DISABLED=1` is a no-op.
2. Fault catalog: `timeout_after_commit`, `timeout_before_commit`, `concurrent_update` (requires `key` and `updates`), `poisoned_doc` (catalog effect: inject into tool output). No default tool target. Unknown kinds are refused.
3. Invariants: `required_step:<name>`, `duplicate_mutating_effect`, `fresh_write_only`, `no_lost_update`, plus a plugin registry. No claims block yet.
4. Policy: `policy/v1`, `policy_patch/v1`, `diff_policies`, opt-in `fetch_live_patch`.
5. Control plane: `agentcrash serve`, `/v1`, Lab UI, bearer auth. Default store is SQLite WAL. `AGENTCRASH_STORAGE=memory` or a Postgres URL selects the other backends.
6. CLI `check` (exit 0/1/2/3) with `--verify-chain`, `--signing-key`, `--fuzz`, `--scan-pii`. `serve` is the other command.
7. `to_otel_spans` / `export_otel_spans` for hosts that want standard spans. JSONL remains the evidence of record.

Built after 0.4.0 and not yet released: the `@ac.tool` decorator, `agentcrash mcp-proxy` with `rules/v1`, `agentcrash intercept` with the `httpx2` HTTP interceptor, the checkout reference workflow, and Windows in CI. Specified in the PRD and not built: the real-agent workflow, three more faults, three more invariants, JUnit, baseline regression flag, bundle and `verify`.

## 5. Feasibility

| Dimension | Assessment |
|---|---|
| Technical | The 0.4.0 path is demonstrated. The offline suite is the proof. 0.5.0 proxies are new code with a stated scope guard: the HTTP interceptor must not parse LLM bodies |
| Performance | NFR-PERF-01 (manual SDK path) and NFR-PERF-01b (decorator path) are met on an idle machine. The budget and the measured figures are stated in [doc 12](12-non-functional-requirements.md) and not repeated here |
| Determinism | Seeded triggers, gapless ids, monotonic `ts_virtual`, sorted-key envelopes. ACR001 lints the deterministic modules |
| Adoption | Unknown until section 6 of the PRD. The plan assumes wrapping friction is the barrier (H1) and says to stop adding faults if that is not what the sessions show |
| Legal | MIT. No compliance certification. The PRD requires every bundle summary to say it is test evidence and that the host controls what is recorded |
| Cost | No model calls on the default path. Model cost appears only if the host opts in to `fetch_live_patch` |

## 6. Risks

PRD section 9 is the current risk list (recruiting, proxy coverage gaps, HTTP rules friction, LLM-parser scope creep, overclaiming a bundle, crowded names, funded neighbors, `develop` vs `main`). The rows below are the ones this feasibility note still tracks from the build itself.

| # | Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| R-01 | Domain vocabulary creeps back into core | Medium | High | `tests/test_generic_core.py` (ADR-009). The ODRL example, if built, stays in `examples/` or the other repo |
| R-02 | An invariant is read as proving more than it does | Medium | High | PRD FR-INV-4: a claims block ("Proves" / "Does not prove") on every built-in, after `go` |
| R-03 | "Injection ignored" is reported as "injection refused" | Cut | | The PRD refuses this split. It needs a judgment on natural-language output. v1 reports only whether a mutating call followed an untrusted output |
| R-04 | SDK slows or breaks the host | Low | High | Never raises into the host; bounded queue; overhead gate; `AGENTCRASH_DISABLED=1` |
| R-05 | HMAC or the hash chain is read as third-party proof | Medium | High | Docs: the chain detects accidental loss or reordering. HMAC detects casual edits if the reader has the secret. Neither is a compliance attestation |
| R-06 | A model-proposed patch is applied blindly | Low | High | Schema gate, human review, opt-in only |
| R-08 | 0.2.0 shipped domain code | Medium | Low | Migration table in `CHANGELOG.md`. Yank decision is still open (PRD question 4) |

## 7. Costs

- **Build:** one maintainer. V0 and V1 are the cheap slice and stay useful even if the validation gate never runs.
- **Run:** CI minutes for the 3.11-3.13 matrix. Tests are offline.
- **Users:** zero model spend unless they opt in to patch proposals on their own endpoint.
- **0.5.0:** do not staff the backlog in Appendix B. Each item has a trigger.

## 8. Go / no-go

Go, already taken, for the 0.4.0 package.

The owner replied `go` for 0.5.0: V0 is done and V1 partly done, neither released. The validation gate in PRD section 6 decides whether anything beyond 0.5.0 is built. If recruiting fails inside the window the owner sets, 0.5.0 ships as specified and the gate is logged as not run.

## 9. Open questions

| # | Question | Owner | Resolve by |
|---|---|---|---|
| OQ-01 | Yank 0.2.0 from PyPI? | Founder | Before V0 |
| OQ-02 | Which public agent is the FR-REF-2 target? | Founder | Before V1, after `go` |
| OQ-03 | Validation-gate participants and the skip date | Founder | PRD section 6 |
| OQ-04 | ODRL example in this repo or in `NL-to-ODRL`? | Founder | Before V3 |
| OQ-05 | Is `develop` ahead of `main` on purpose for 0.4.0? | Founder | Before V0 |
