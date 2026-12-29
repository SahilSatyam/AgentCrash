# ADLC Document Set - AgentCrash

**Status:** Aligned to the PRD | **Owner:** Tech lead | **Baseline:** `agentcrash-core` 0.4.0
**Product direction:** [`docs/PRD.md`](../PRD.md) (2026-12-15), target release 0.5.0. The owner replied `go` on the [implementation plan](../plans/0.5.0-core-implementation-plan.md). V0 and V1 are done, neither released.
**Lens:** ADLC (AI/Agentic Development Lifecycle) for a startup idea: problem, users, MVP, risks, costs. No corporate bureaucracy, no day-wise timelines.

**Positioning.** AgentCrash gives a deterministic, re-runnable yes or no on what an agent did at its tool boundaries when those tools fail, with no model in the verdict. "Chaos engineering" stays as a technique in the description and as a PyPI keyword. It is not the headline.

The package is `agentcrash-core` (import `agentcrash`, MIT, Python 3.11+). The host owns the agent loop. AgentCrash observes, injects faults at named tool boundaries, and judges traces with deterministic invariants. A model may only propose schema-gated policy patches. The core is domain-free (ADR-009), and `tests/test_generic_core.py` fails if domain vocabulary enters `src/`.

Shipped surface in 0.4.0, one line each:

- **SDK:** `AgentCrash(WorkflowConfig(...))`, `ac.run`, `run.step`, `record_tool`, `maybe_fault`, `@ac.workflow`, `ac.configure_faults`, `ac.trace`. Optional `signing_key` writes an HMAC-SHA256 `sig` on the chain.
- **Faults:** `timeout_after_commit`, `timeout_before_commit`, `concurrent_update`, `poisoned_doc`. The catalog describes `poisoned_doc` as injecting into tool output. It is not an inert marker.
- **Invariants:** `required_step:<name>`, `duplicate_mutating_effect`, `fresh_write_only`, `no_lost_update`, plus plugins. None of these yet carry the PRD claims block.
- **Policy:** `policy/v1`, `policy_patch/v1` (RFC 7396 merge patch), opt-in `fetch_live_patch`.
- **Evidence extras:** `verify_sdk_chain` (optional HMAC), `to_otel_spans` / `export_otel_spans` (dicts, no required OpenTelemetry dependency), `check --fuzz` with shrinking.
- **Control plane:** `agentcrash serve`, `/v1` API, Lab UI, bearer auth via `AGENTCRASH_API_TOKENS`. Default store is SQLite WAL (`AGENTCRASH_STORAGE=sqlite`). `memory` and Postgres (`AGENTCRASH_DB_URL`) are selectable.
- **CLI:** `agentcrash check` and `agentcrash serve` only (plus `--version`). `check` flags include `--verify-chain`, `--signing-key`, `--fuzz`, `--max-cases`, `--seed`, `--scan-pii`. Exit codes for `check`: 0 PASS, 1 FAIL or PII leak, 2 usage or config, 3 corrupt trace. On Windows, `python -m agentcrash` is equivalent to the console script.

Built after 0.4.0 and not yet released: `@ac.tool`, `InjectedTimeout`, the `mutating` and `untrusted` event fields, the run manifest, `rules/v1`, `agentcrash mcp-proxy`, `agentcrash intercept` with the `httpx2` HTTP interceptor, the checkout reference workflow, Windows in CI, and the `tool_succeeded:<tool>` and `exactly_once:<tool>[,key=<pointer>]` verdict checks.
Not shipped. The rest of the PRD's 0.5.0 work is specified and not built: `rate_limit` / `stale_read` / `duplicate_delivery`, `bounded_retries` / `no_action_after_untrusted`, claims blocks, JUnit, `--baseline`, `agentcrash bundle` / `verify`, the ODRL conversion workflow. There is no per-framework adapter package.

Features from the original prototype (scenario runner, `run`/`diagnose`/`replay` commands, model adapter, bundled domain demo) were removed in 0.3.0. See ADR-009 and `CHANGELOG.md`. Generic diagnose and replay stay on the PRD backlog until a user asks.

## Status convention

| Status | Meaning | Who sets it |
|---|---|---|
| **Draft** | Proposed wording; requires review | Doc author |
| **Approved** | Explicitly agreed by the project owner | Tech lead or founder |
| **Superseded** | Replaced by a named successor; kept for history, never edited | Tech lead |
| **Open Question** | Genuinely undecided; always paired with an owner and a resolve-by milestone | Doc author |
| **Planned** | Specified in the PRD. Not a requirement of the running code until the change and its test land | Product lead |

Placeholders are never silent: an unknown is an Open Question with an owner. Dates never appear as schedule commitments. Forward gates are the PRD milestones V0-V3. The older M0-M3 scheme (ADR-006) remains the record of how 0.2.0-0.4.0 was gated. It is not the plan for 0.5.0.

## Milestones

Historical (ADR-006), through the 0.4.0 baseline:

| Milestone | Name | What landed |
|---|---|---|
| M0 | Core package | Domain-free SDK, `check`, `serve`, PyPI package. Exit items that are still open are the owner's, not new scope: yank decision for 0.2.0, and whether `develop` is the release branch |
| M1-M3 as originally written | Adapters, sweeps, generic diagnose | Superseded as a forward plan. See the PRD. Several of those items are cut (Appendix B) |

Forward plan, from the PRD.

| Milestone | Scope | Exit | Status |
|---|---|---|---|
| V0 | FR-DOC-1..4, FR-INT-1, FR-INT-4 | Docs consistent with 0.4.0 and this positioning; decorator parity test passes | Done, unreleased |
| V1 | FR-INT-2, FR-INT-3, FR-INT-5, FR-REF-1, FR-REF-2 | MCP and HTTP paths each produce a verdict; the real-agent integration log is written; then run the validation gate | Done, unreleased: MCP proxy, HTTP interceptor, checkout workflow and the real-agent run ([integration log](../integration-logs/dspy-airline.md)). The validation gate has not run |
| V2 | FR-FLT-1..3, FR-INV-1..4, FR-CI-1, FR-CI-2 | Every built-in invariant has a claims block; the CI example parses JUnit | Not started |
| V3 | FR-EVD-1..3, FR-EVD-5, then FR-EVD-4 and FR-REF-3 if the gate allows | Bundle verifies offline; a one-byte trace change fails `verify` | Not started |

Release 0.5.0 after V3. Detail, stop rules and the cut backlog: [`docs/PRD.md`](../PRD.md) sections 6, 7 and Appendix B.

## Document map

| # | Document | Question it answers | Owner | Gated by |
|---|---|---|---|---|
| 01 | [Planning and feasibility](01-planning-and-feasibility.md) | Should we build this? Problem, options, MVP, risks, costs | Founder | Baseline shipped; next bet is the PRD |
| 02 | [PRD and project brief](02-prd-and-project-brief.md) | Who integrates it, what outcomes, what is out of scope? | Product lead | Points at `docs/PRD.md` |
| 03 | [Requirements and SRS](03-requirements-and-srs.md) | What testable behaviors must hold in the shipped package? | Product lead | 0.4.0 plus unreleased rows. Planned rows are labeled |
| 04 | [Glossary and domain model](04-glossary-and-domain-model.md) | What do our words mean? | Tech lead | 0.4.0 and unreleased terms; planned terms marked |
| 05 | [System design](05-system-design.md) | How do the components fit and flow? | Tech lead | 0.4.0 plus unreleased |
| 06 | [Data design](06-data-design.md) | What state exists and where does it live? | Backend engineer | 0.4.0 plus unreleased |
| 07 | [API contracts](07-api-contracts.md) | What are the SDK, CLI and HTTP boundaries? | Backend engineer | 0.4.0 plus unreleased |
| 08 | [ADR template + ratified ADRs](08-adr-template.md) | What did we decide and why? (ADR-001 to ADR-016) | Tech lead | ADR-001 to ADR-012 are history (ADR-010 to 012 accepted for unreleased work). ADR-013 to 016 are Proposed |
| 09 | [Agent context](09-agent-context.md) | What must an agent session load to contribute? | Tech lead | 0.4.0 plus unreleased |
| 10 | [Testing strategy](10-testing-strategy.md) | How do we prove it works? | Backend engineer | Current suite; the remaining 0.5.0 tests are planned |
| 11 | [Security and compliance](11-security-and-compliance.md) | What can go wrong adversarially? | Tech lead | 0.4.0 plus the MCP proxy. No compliance claim |
| 12 | [Non-functional requirements](12-non-functional-requirements.md) | How fast, how reliable, how cheap? | Tech lead | 0.4.0 plus unreleased. Overhead numbers live only here |
| 13 | [Contributing and workflow](13-contributing-and-workflow.md) | How do we work, review, and release? | Tech lead | Current |
| 14 | [Runbook](14-runbook.md) | How do we install, run, and operate it? | Tech lead | 0.4.0 |
| 15 | [Roadmap and changelog](15-roadmap-and-changelog.md) | What ships when, and what changed? | Founder | PRD milestones |

If a doc and the code disagree, the code, `CHANGELOG.md` and ADR-009 win. If a doc and the PRD disagree about **future** scope, the PRD wins. Please file the drift.

## How to read these docs (in order)

### Humans (founders, engineers, reviewers)

1. [`docs/PRD.md`](../PRD.md) for what 0.5.0 is and is not. Then this README.
2. `01` (why this bet), `02` (personas and the overhead rule), `03` (what 0.4.0 actually does).
3. `05` (architecture), `08` (ADRs; ADR-009 first).
4. `13` (how to contribute), `14` (how to run it).
5. Deep dives as needed: `04`, `06`, `07`, `09`, `10`, `11`, `12`, `15`.

### AI agents (new session, onboarding to contribute)

Read in this order before writing code, and cite the docs that justify each change:

1. `AGENTS.md`, then this README, then [`docs/PRD.md`](../PRD.md) and the implementation plan.
2. `04` glossary. Use canonical terms exactly (`boundary`, `occurrence`, `ts_virtual`, idempotency key).
3. `08` ADRs. Hard constraints: model output never sets a verdict; evidence is JSONL; no wall-clock in deterministic paths; patches follow `policy_patch/v1`; no domain vocabulary in `src/` (ADR-009).
4. `09` agent context for session bootstrap and command recipes.
5. `05` and `07` for where a 0.4.0 change lands.
6. `13` for branch, PR and lint/test gates (ruff, black at line 100, pytest).
7. `10` for which tests to add or update.
8. `14` if the change touches install or operations.

## Core loop

```text
Wrap     host names tool boundaries with the SDK (host owns the agent loop)
Inject   seeded faults at those boundaries
Trace    hash-chained JSONL, schema v1, write-time redaction, optional HMAC
Check    deterministic invariants -> PASS / FAIL (exit 0 / 1). No model in the verdict
Propose  opt-in: model suggests a policy_patch/v1; schema gate; human reviews the diff
```

The MCP proxy and the HTTP interceptor are additional ways to wrap, built and unreleased. The 0.5.0 plan also adds a bundle a second person can re-check. The bundle does not exist yet.

## Anchors (verifiable in code at 0.4.0)

| Anchor | Value | Where |
|---|---|---|
| Package / import | `agentcrash-core` / `agentcrash` | `pyproject.toml` |
| Version | 0.4.0 | `pyproject.toml`, `agentcrash.__version__` |
| Python | 3.11+ (CI 3.11-3.13 on Ubuntu and Windows) | `.github/workflows/ci.yml` |
| Dependencies | `pyyaml`, `jsonschema`; extras `server`, `dev` | `pyproject.toml` |
| Event schema | v1, `prev_hash` chain; optional HMAC `sig` | `src/agentcrash/events.py`, `sdk.py`, `tracer.py` |
| Policy schemas | `policy/v1`, `policy_patch/v1` | `src/agentcrash/schemas/` |
| Disable switch | `AGENTCRASH_DISABLED=1` | `sdk.py` |
| Control-plane store | SQLite WAL by default | `server.get_storage`, `AGENTCRASH_STORAGE` |
| Perf evidence | Budget at most 10%. The measured figure lives only in [doc 12](12-non-functional-requirements.md) | `bench/run_overhead.py` |
| Tests | Offline pytest suite | `tests/` |
| Neutral example tools | `payments.charge`, `crm.update`, `kv` store | docs and tests |

## Open Questions

Taken from PRD section 10. Owners unchanged.

| # | Question | Owner | Resolves by |
|---|---|---|---|
| OQ-D1 | Which real open-source agent should FR-REF-2 target? It needs MCP or HTTP tools, async loops, and an active maintainer | Founder | Before V1, and only after `go` |
| OQ-D2 | Who can be reached for 5 developer and 3 governance conversations, and by what date does the validation gate run or get skipped? | Founder | PRD section 6 |
| OQ-D3 | Should the ODRL conversion workflow (FR-REF-3) live in this repo's `examples/` or in the archived `NL-to-ODRL` project? | Founder | Before V3 |
| OQ-D4 | Yank 0.2.0 (it shipped domain code)? | Founder | Still open from the 0.4.0 baseline |
| OQ-D5 | Is the `develop` to `main` flow for 0.4.0 intentional? Tag `v0.4.0` is on `develop`; `origin/main` was at v0.3.0 when the PRD was written | Founder | Before V0 |

## Contributing to these docs

Docs change by PR like code: one concern per PR, owner review required, status transitions explicit. New architectural decisions go in `08` as ADR-010 and later. Never add a calendar date or Gantt-style schedule. Do not copy PRD requirements into doc 03 until the code that satisfies them exists; until then, link the PRD id and mark the row **Planned**.

## Doc ownership

| Docs | Approver | Consulted |
|---|---|---|
| 01, 02, 15, and edits that restate the PRD | Founder | Product lead, tech lead |
| 03, 04 (requirements, glossary) | Product lead | Tech lead |
| 05, 06, 07, 10, 11, 12 (design, data, API, testing, security, NFRs) | Tech lead | Backend engineer |
| 08 (ADRs) | Tech lead | Founder for scope-affecting decisions |
| 09, 13, 14, this README | Tech lead | All contributors |

## FAQ

**Where does a behavior change start?** In the PRD if it is 0.5.0 scope, otherwise in doc 03 (requirement) or doc 08 (ADR), then code, then tests. Code-first behavior changes are sent back. **Planned** rows are built in the phase order of the implementation plan.

**What if two docs disagree?** File the conflict as a PR against the older doc and let the owner rule. ADRs win over design prose until a superseding ADR says otherwise. Code and `CHANGELOG.md` win on shipped behavior. The PRD wins on future scope.

**What stays out of these docs?** Calendar dates, sprint assignments, performance reviews, and compliance claims. A bundle is test evidence, not a certification.
