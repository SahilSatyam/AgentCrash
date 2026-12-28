# AgentCrash PRD: deterministic proof on the tool path

- **Status:** Final draft for owner approval. Do not implement until the owner replies `go`.
- **Date:** 2026-12-15
- **Baseline:** `agentcrash-core` 0.4.0 (tag `v0.4.0`, branch `develop`).
- **Target release:** 0.5.0.
- **This document is self-contained.** Competitor evidence, the cut-scope backlog and the regulatory notes are in the appendices.

Evidence labels used throughout:

- **[repo]** read directly from this repository at 0.4.0.
- **[market]** from the web scan in Appendix A.
- **[hypothesis]** an assumption. No user interviews exist yet, so every statement about what users want is a hypothesis until section 6 runs.

## 1. Positioning

**One sentence:** AgentCrash gives a deterministic, re-runnable yes or no on what an agent did at its tool boundaries when those tools fail, with no model in the verdict.

Why this and not something broader:

- Most tools in the category score runs or use an LLM judge. A reviewer cannot re-run those to the same answer. [market]
- The visible competitors are small: the largest GitHub repo has 35 stars, and no active standard has formed (Appendix A.2). [market]
- Judges, dashboards and attack corpora belong to funded players (OpenAI with Promptfoo, ClickHouse with Langfuse, Braintrust). We do not compete there. [market]
- AgentCrash already has seeded faults, pure invariants, hash-chained traces, optional HMAC signing, OpenTelemetry export and a fuzzer. [repo]

Naming rules for all docs and the README:

- Lead with "deterministic proof on the tool path".
- "Chaos engineering" stays as a technique in the description and PyPI keywords for search. It is not the headline. At least four other projects use `agent chaos` names. [market]
- Governance is a use of the output, not the identity (section 3).

## 2. What the ODRL question turned out to be

The code is not aligned to ODRL. Commit `59a8e0f` (0.3.0) removed all ODRL code. The only mentions left are migration notes in `CHANGELOG.md` and a ban-list in `tests/test_generic_core.py`. [repo]

The impression comes from stale docs (`docs/overview.md` still describes the prototype), one toy example, and a README that lists frameworks with no adapters. [repo]

v1 fixes the cause: truthful docs, more than one reference workflow, and integration that does not depend on a framework. ODRL conversion becomes one reference workflow, run through the existing `--plugin` mechanism.

## 3. Problem and users

**Primary user:** a developer who owns a tool-using agent (LangGraph, OpenAI Agents SDK, MCP, plain Python). [hypothesis]

Today they can pass evals and still ship an agent that charges twice after an ambiguous timeout, or writes after reading a poisoned document. To check this with AgentCrash they hand-wrap every tool with about 10 lines (`maybe_fault` plus `record_tool`) and choose from 4 fault kinds and 4 built-in invariants, all about write integrity. [repo]

**Secondary reader (not a build target):** a risk or audit person who is handed the output. v1 makes the output readable and re-checkable. Features aimed at them wait for the triggers in Appendix B. [hypothesis]

## 4. Goals and non-goals

### Goals

- G1. A developer gets a first verdict on an existing agent in under 15 minutes. Setup cost by path: MCP proxy, no host code change and optional key rules; HTTP interceptor, a short rules file with a few lines per tool; in-process tools, the decorator at under 10 lines. [hypothesis target]
- G2. The core covers the failure classes that recur across agent workflows, each with a stated claim and positive and negative fixtures.
- G3. The generality claim is shown on 2 unlike workflows, one of them a real open-source agent, with no change to core.
- G4. The output a person reads says what was proven, what was not, and which declared tools were never exercised.

### Non-goals

- No LLM-as-judge in any verdict. External judge scores may appear only as labeled advisory fields, never in the verdict.
- No orchestration of the host's agent.
- No domain logic in core.
- No per-framework adapter packages in v1.
- No plugin discovery system, no hosted service, no attack corpus, no dashboard redesign.
- No compliance claims and no control map to regulations in v1.
- No new signing scheme. CI attestation handles provenance (section 5.5).

## 5. Requirements

Priority: P0 ships in 0.5.0. P1 ships if the validation gate (section 6) does not change the plan.

### 5.1 Integration (FR-INT)

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| FR-INT-1 | P0 | `@ac.tool("name")` decorator, sync and async: records the call, honors `maybe_fault`, applies `intercept_output` | Trace equals the manual 3-call pattern in the README; `AGENTCRASH_DISABLED=1` leaves return values unchanged |
| FR-INT-2 | P0 | MCP proxy: sits between an MCP client and server, records every tool call, injects faults per tool, needs no host code change | A scripted MCP client sees an injected timeout on a named tool and the trace records it; calls to tools not covered by a fault rule are still recorded |
| FR-INT-3 | P0 | HTTP interceptor (optional extra): records and faults outbound **tool** HTTP calls with no host code change, driven by a small rules file that maps requests to tool names. LLM API traffic is recorded only as opaque events (method, host, path, status, timing). It is never parsed and no LLM-layer faults are injected | With rules for a stub payments API, a fault fires on the named tool and the trace records tool name, key and fault; an LLM-API request appears as an opaque event with no body parsing; core install keeps 2 required dependencies |
| FR-INT-4 | P0 | README and docs list only integrations that exist. Framework use (LangGraph, OpenAI Agents SDK, CrewAI, pydantic-ai) is shown as a tested recipe in `examples/`, not a package | A doc test fails if the README names a framework with no example that runs in CI |
| FR-INT-5 | P0 | **Mapping defaults** so most setups need no rules: tool name defaults to `METHOD host/path-template`; idempotency key defaults to the `Idempotency-Key` header when present; the MCP proxy takes tool name and arguments straight from `tools/call`. Rules override defaults and use a header name or a JSON pointer, never a free-form expression language | With no rules file, a POST carrying `Idempotency-Key` yields a usable `exactly_once` verdict; a rules file with 3 lines handles a body-keyed API |

Limits to state in docs: the MCP proxy sees only MCP tools; the HTTP interceptor sees only HTTP; an in-process function such as `payments.charge` needs the decorator. [reasoning]

HTTP mapping is the real setup cost. Raw HTTP carries URLs and bodies, not semantic tool names or keys, so the zero-code claim holds only where defaults (FR-INT-5) fit. For APIs keyed by body fields the user writes rules, and that cost is measured (section 8) and not hidden. If sessions show the rules file is the main blocker, the decorator remains the fallback.

Scope guard: FR-INT-3 must not grow into an OpenAI or Anthropic protocol parser. Anything that needs to understand LLM request or response bodies (truncated output, malformed tool-call JSON, token counting) stays in the backlog.

Why the proxies matter for trust: when events are recorded by a proxy outside the test code, the host cannot selectively wrap or mock a tool inside the agent. The host still configures the proxy, so this raises the bar and does not prove honesty.

### 5.2 Faults (FR-FLT)

Existing: `timeout_after_commit`, `timeout_before_commit`, `concurrent_update`, `poisoned_doc`. [repo]

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| FR-FLT-1 | P0 | `rate_limit` (429 with `retry_after`) | Catalog params, SDK hook, trace records kind and params, seeded replay is byte-identical |
| FR-FLT-2 | P0 | `stale_read` (older version returned) | Same; paired with `no_lost_update` in a ± fixture |
| FR-FLT-3 | P0 | `duplicate_delivery` (callback or result delivered twice) | Same |

Other kinds (5xx, latency, partial response, schema drift, LLM-layer faults) are backlog items.

### 5.3 Invariants (FR-INV)

Existing: `required_step`, `duplicate_mutating_effect`, `fresh_write_only`, `no_lost_update`. [repo]

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| FR-INV-1 | P0 | `exactly_once(tool, key=...)` | ± fixtures |
| FR-INV-2 | P0 | `bounded_retries(tool, n)` | ± fixtures |
| FR-INV-3 | P0 | `no_action_after_untrusted(tool)`: a mutating call occurs after an output flagged untrusted, with no confirmation step between | ± fixtures, including a case where a confirmation step clears the taint |
| FR-INV-4 | P0 | **Claims block** on every built-in invariant: "Proves", "Does not prove" | Registry test fails if a built-in lacks the block |

Cut and why: separating "injection ignored" from "injection refused" needs a judgment on natural-language output, so it cannot be deterministic. v1 reports only the tool-path fact in FR-INV-3: did a mutating call follow an untrusted output, yes or no.

### 5.4 CI (FR-CI)

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| FR-CI-1 | P0 | `check` emits JUnit XML next to JSON | Golden-file test; a GitHub Actions example parses it |
| FR-CI-2 | P0 | `--baseline <report>` with `--fail-on-regression`, built on `compare_reports` | A regression in a fixture exits non-zero |

### 5.5 Evidence and output (FR-EVD)

Uses what exists: hash chain, optional HMAC, redaction. [repo]

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| FR-EVD-1 | P0 | `agentcrash bundle`: one archive with trace, verdicts, state snapshot, policy, fault schedule, seed, package versions and trace head hash | Bundle for a fixture run reads without the source repo |
| FR-EVD-2 | P0 | `agentcrash verify <bundle>`: re-checks the chain and re-runs every invariant from the stored trace, then prints a plain-language summary with a **"Declared but never exercised"** list: tools named in fault rules, invariant arguments (for example `fresh_write_only:<tool>`), proxy or HTTP rules, or the run's declared tool list that have zero recorded calls | Changing one byte of the trace makes `verify` fail; re-run verdicts match stored verdicts or the differing invariant is named; a fixture with a declared tool that never ran lists it |
| FR-EVD-3 | P0 | Every bundle summary and the README state: test evidence, not a compliance certification; the host controls what is recorded | Doc test searches generated output for the statement |
| FR-EVD-4 | P1 | Recipe: attest the bundle digest in CI with GitHub artifact attestations, so provenance comes from a locked-down runner and not a local key | A documented workflow produces an attestation and `gh attestation verify` accepts the bundle |
| FR-EVD-5 | P0 | The summary states in plain words that the list covers declared tools only: AgentCrash cannot detect a tool that was never wrapped and never declared | Doc test searches generated output for the sentence |

Facts behind FR-EVD-4, from GitHub's docs: artifact attestations create signed provenance records using Sigstore, verification works with `gh attestation verify`, and offline verification is documented ([concepts](https://docs.github.com/actions/concepts/security/artifact-attestations), [verify](https://cli.github.com/manual/gh_attestation_verify), [offline](https://docs.github.com/actions/security-for-github-actions/using-artifact-attestations/verifying-attestations-offline)). This has not been run against this repo. Confirm private-repo behavior before relying on it.

HMAC note: HMAC verification needs the secret, so it protects against accidental or casual edits, not against a reader who must verify without holding the key. That is why third-party provenance goes through CI attestation and why no Ed25519 option is added.

### 5.6 Reference workflows (FR-REF)

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| FR-REF-1 | P0 | Workflow A, checkout (`payments.charge` ambiguous timeout), failing and passing variant | CI shows FAIL for the naive retry and PASS for the fixed one |
| FR-REF-2 | P0 | Workflow B, a real open-source agent chosen from a popular example repo (no recruiting needed), wired through the MCP proxy or HTTP interceptor. **Built in V1, before the validation gate**, so the integration claims are tested on real async loops and transports before any participant sees the tool | A written integration log: lines or rule lines changed, bugs found in AgentCrash, and a verdict on a failure the maintainers did not plan for, or a documented reason it found none |
| FR-REF-3 | P1 | Workflow C, document-to-validator generation (the ODRL conversion case) through `--plugin` | Runs in CI against an unmodified wheel; ODRL logic lives in the example, not in `src/` |

### 5.7 Documentation (FR-DOC)

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| FR-DOC-1 | P0 | Rewrite `docs/overview.md` for the 0.4.0 SDK-first design; remove prototype-era text | Doc test: removed terms absent |
| FR-DOC-2 | P0 | Reconcile the overhead statement in `docs/architecture-decoupling.md` with `docs/adlc/02-prd-and-project-brief.md` | One source of truth |
| FR-DOC-3 | P0 | Update the roadmap's "where we stand" from 0.3.0 to 0.4.0 | Diff reviewed |
| FR-DOC-4 | P0 | README first line states the positioning sentence; one comparison page with a source and a date for each cell, using the traction snapshot in Appendix A.2 (re-run it before publishing) | Reviewed before release; no cell without a source |

## 6. Validation gate

Purpose: decide whether to build anything beyond 0.5.0. It is a gate with stop rules, not a research program.

**Sessions:** 5 developer sessions and 3 governance-reader conversations.

| Session | Method | What to record |
|---|---|---|
| Developer (5) | Moderated task: install, wrap an agent of their own, read the verdict. One framework per person where possible | Minutes to first verdict; where they stopped; which tool they use today and why |
| Governance reader (3) | Show a generated bundle summary. Ask them to list what was and was not tested, and what they would need to rely on it | Their own words on what evidence they accept; whether CI attestation answers their provenance question |

Five sessions find problems, not rates. Do not report percentages from them. A theme counts as an insight only when 3 or more independent participants raise it.

**When to run:** after FR-INT-1, FR-INT-2, FR-INT-3, FR-REF-1 and FR-REF-2 exist (end of milestone V1). Integration bugs found by the real-agent run are fixed first, so participants spend their time on the product, not on defects you could have found alone.

**Stop rules:**

- If fewer than 3 developers reach a verdict in 15 minutes, fix integration friction before adding anything.
- If fewer than 3 developers report the same pain on failure types, the fault and invariant list stays as is.
- If none of the 3 governance readers would rely on the output, freeze evidence work at FR-EVD-1 to FR-EVD-3 and do not start the backlog governance items.
- If no one can be recruited within a fixed time the owner sets, ship 0.5.0 as is and log that the gate did not run.

**Hypotheses to confirm or kill:**

- H1. Wrapping friction, not lack of fault kinds, is the main adoption barrier.
- H2. Write-integrity failures (duplicate effect, lost update, stale write) are the most common incident class.
- H3. Developers prefer a deterministic verdict to an LLM-judged score for CI gating.
- H4. A governance reader can use a re-checkable bundle with a CI attestation as supporting evidence.

## 7. Release plan

| Milestone | Scope | Exit |
|---|---|---|
| V0 docs and decorator | FR-DOC-1..4, FR-INT-1, FR-INT-4 | Docs consistent; decorator parity test passes |
| V1 proxies, two workflows | FR-INT-2, FR-INT-3, FR-INT-5, FR-REF-1, FR-REF-2 | MCP and HTTP paths each produce a verdict on the toy workflow; the real-agent integration log is written and its bugs fixed; **then run the validation gate** |
| V2 vocabulary and CI | FR-FLT-1..3, FR-INV-1..4, FR-CI-1, FR-CI-2 | Every invariant has a claims block; the CI example parses JUnit |
| V3 evidence | FR-EVD-1..3, FR-EVD-5, then FR-EVD-4 and FR-REF-3 if the gate allows | Bundle verifies offline; tamper test fails as expected; scope statement and declared-only sentence present |

Release 0.5.0 after V3. Decide the `develop` to `main` path before V0.

## 8. Success metrics

| Metric | Target | Measured by | Level |
|---|---|---|---|
| Time to first verdict on an unfamiliar agent | Median under 15 min | Section 6 sessions | [hypothesis] |
| Host code lines changed for MCP or HTTP tools | 0 | FR-INT-2, 3 tests | Testable now |
| Rule lines per tool when defaults do not fit (HTTP) | At most 3 | FR-INT-5 test; FR-REF-2 log | Testable now |
| Lines changed to wrap an in-process tool | Under 10 | FR-INT-1 test | Testable now |
| Reference workflows green in CI | 2 (3 with FR-REF-3) | FR-REF tests | Testable now |
| Invariants with a claims block | 100% | FR-INV-4 test | Testable now |
| Core required dependencies | 2 (`pyyaml`, `jsonschema`) | `pyproject.toml` check | Testable now |
| Core domain vocabulary | 0 | `tests/test_generic_core.py` | Testable now |
| Harness overhead on the decorator path | At most 10% | `bench/run_overhead.py` | Testable now |
| Bundle tamper test | Any single-byte change fails `verify` | FR-EVD-2 test | Testable now |
| Distinct external developers who ran a verdict | 3 | Section 6 sessions, issues | [hypothesis] |

## 9. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Nobody to interview | Gate never runs; v1 built in a vacuum | Stop rule 4; ship small; V0 and V1 are cheap and useful regardless |
| Proxies and HTTP interception miss in-process tools | Coverage gap | State limits in docs; `verify` lists declared-but-unexercised tools and says it cannot see undeclared ones |
| HTTP rules file reintroduces setup friction | The zero-code claim fails for body-keyed APIs | Defaults first (FR-INT-5); measure rule lines per tool; decorator remains the fallback |
| HTTP interceptor drifts into LLM protocol parsing | Scope balloon, maintenance | FR-INT-3 scope guard: LLM traffic stays opaque |
| HTTP interception breaks with client library changes | Maintenance | Use standard-library transport hooks where possible; list one supported client set in docs |
| Overclaiming from a bundle or attestation | False assurance | FR-EVD-3 statement; docs say the host controls what is recorded |
| Crowded namespace | Low discoverability | Positioning sentence first; comparison page; keep "chaos" as a keyword |
| Funded neighbors bundle similar testing | Feature gets absorbed | Stay vendor-neutral and offline; export OpenTelemetry so others can ingest the evidence |
| `develop` and `main` diverge (tag `v0.4.0` is on `develop`; `origin/main` is at v0.3.0) | Release confusion | Decide before V0 |

## 10. Open questions for the owner

1. Which real open-source agent should FR-REF-2 target? It is built in V1 before any recruiting, so pick from public example repos. It needs MCP or HTTP tools, async loops, and an active maintainer.
2. Who can you reach for the 5 developer and 3 governance conversations, and by what date does the gate run or get skipped?
3. Should the ODRL conversion workflow (FR-REF-3) live in this repo's `examples/` or in your archived `NL-to-ODRL` project?
4. Yank 0.2.0 (it shipped domain code)? The earlier roadmap still lists it open.
5. Is the `develop` to `main` flow for 0.4.0 intentional?

---

## Appendix A. Market evidence

Collected 2026-12-15 by web search, project READMEs, the GitHub REST API and pypistats.org. No interviews. Competitor claims come from each project's own README and have not been tested.

### A.1 Direct competitors

| Project | Layer | Verdict style | Notable | License |
|---|---|---|---|---|
| [agent-chaos](https://github.com/deepankarm/agent-chaos) | LLM and tool faults, stream cuts, prompt-injection input | Assertions plus DeepEval and Pydantic Evals LLM judges; call-count and token-burst assertions | Baseline plus variants model, fuzzing, local UI; Anthropic SDK supported, others planned | Apache-2.0 |
| [BalaganAgent](https://github.com/arielshad/balagan-agent) | Tool failures, delays, hallucinated values, context corruption, budget exhaustion | Reliability score, MTTR, error budgets | CrewAI wrapper; HTML, JSON and Markdown reports | Apache-2.0 |
| [Khaos SDK](https://github.com/ExordexLabs/khaos-sdk) | Security attacks plus faults across LLM, HTTP, tools, files, data, MCP | Security and resilience scores with CI thresholds | JUnit output, baseline gating, optional cloud dashboard | BSL 1.1 (production use needs a commercial license) |
| [AgentChaos (IntelligentDDS)](https://github.com/IntelligentDDS/AgentChaos), [paper](https://arxiv.org/abs/2608.06790v1) | HTTP interface to LLM APIs, no source changes | Pass-rate drop across 65 fault configurations | Crash, omission and value fault taxonomy; ASE 2026 | none stated |
| [agentchaos-core](https://pypi.org/project/agentchaos-core/), [agentchaos-reliability](https://pypi.org/project/agentchaos-reliability/), [agentic-chaos](https://pypi.org/project/agentic-chaos/1.0.0/) | Repeated runs, span collection, cost and latency regression, LLM-call faults | Reliability reports | Small PyPI packages | not checked |

Where AgentCrash differs, from the README scan only ("not seen" means a README did not mention it, not that it is absent):

| Dimension | AgentCrash 0.4.0 | Competitors |
|---|---|---|
| Verdict | Deterministic invariants, no model | Scores, MTTR, or LLM judges |
| Side-effect invariants (exactly-once, lost update) | Yes | Not seen |
| Tamper-evident trace | Hash chain, optional HMAC | Not seen |
| Zero-code injection | Not yet (v1 adds MCP proxy and HTTP interceptor) | Present in some (AgentChaos over HTTP; agent-chaos patches an SDK) |
| CI output | Exit codes, JSON (v1 adds JUnit and baseline gating) | Khaos has JUnit, thresholds and baselines |
| Budget and cost checks | None (backlog) | Present in several |

### A.2 Traction snapshot (2026-12-15)

| Project | GitHub stars | Forks | Last push | PyPI last 30 days |
|---|---|---|---|---|
| agent-chaos | 35 | 0 | 2026-01-02 | 202 |
| BalaganAgent | 13 | 2 | 2026-12-08 | 128 |
| AgentChaos (IntelligentDDS) | 7 | 1 | 2026-08-06 | not checked |
| Khaos SDK | 5 | 0 | 2026-03-02 | 48 |
| agentchaos-core | repo not identified | n/a | n/a | 146 |
| agentic-chaos | repo not checked | n/a | n/a | 78,752 (unexplained outlier) |
| AgentCrash (`agentcrash-core`) | not checked | n/a | n/a | 830 (spiky) |

Reading:

- No named repo has more than 35 stars. The most-starred one has had no push for about 11 months. BalaganAgent is the only one pushed in the last month. The category looks early and fragmented. [fact]
- Khaos has 5 stars and a last push in March despite paid licensing. I found no sign of strong pull for that model. [inference]
- Caveats: stars and downloads undercount private use and include CI, bots and mirrors. `agentic-chaos` at about 78,000 a month is not treated as adoption. AgentCrash's daily downloads mostly sit between 2 and 20 with single days of 103 to 218 (4, 14, 20, 21 and 29 November), which looks like release or CI activity, so AgentCrash is not read as ahead of the others.
- Not collected: AgentCrash stars, commit counts, issue activity, the IntelligentDDS PyPI package.

### A.3 Adjacent players and demand signals

| Item | Fact | Source | Implication |
|---|---|---|---|
| Promptfoo | Acquired by OpenAI, announced 2026-03-09, to embed testing in its Frontier agent platform; stays open source | [TechCrunch](https://techcrunch.com/2026/03/09/openai-acquires-promptfoo-to-secure-its-ai-agents/), [Promptfoo](https://www.promptfoo.dev/blog/promptfoo-joining-openai/) | Security evals are being absorbed by model vendors |
| Langfuse | Acquired by ClickHouse, January 2026, alongside a $400M round | [SiliconANGLE](https://siliconangle.com/2026/01/16/database-maker-clickhouse-raises-400m-acquires-ai-observability-startup-langfuse/) | Observability is consolidating into data platforms |
| Braintrust | $80M Series B at $800M valuation. One directory wrongly says ClickHouse bought Braintrust; its own post and other sources say Langfuse | [Braintrust](https://braintrust.dev/blog/announcing-series-b) | Funded platforms own dashboards and judges |
| `exactly-once` | Idempotency middleware for agent side effects | [PyPI](https://pypi.org/project/exactly-once/) | Complement: AgentCrash proves whether a workflow needs it and whether it works |
| Infra chaos vendors | Harness, LitmusChaos, Chaos Mesh, Gremlin and Steadybit ship MCP servers so agents can run experiments | [Harness docs](https://developer.harness.io/docs/chaos-engineering/guides/ai/mcp) | They use agents as operators, not targets. The target side is open for now |
| Gartner forecast | More than 40% of agentic AI projects canceled by end of 2027 for cost, unclear value or inadequate risk controls (published June 2025, now 18 months old) | [Gartner](https://www.gartner.com/en/newsroom/press-releases/2025-06-25-gartner-predicts-over-40-percent-of-agentic-ai-projects-will-be-canceled-by-end-of-2027) | Supports the need for risk controls. It is a forecast about cancellations, not about demand for this tool |
| AgentChaos paper | LLM-API faults drop pass@1 by up to 50 points; robustness tracks system implementation more than model | [arXiv 2608.06790](https://arxiv.org/abs/2608.06790v1) | Peer-reviewed evidence that fault-induced failure is real. It covers the LLM layer, not tool side effects |

**Market size: not estimated.** Analyst firms put the 2026 agentic AI market at roughly $13B to $23B and disagree by about 1.7x for the same year; none sizes agent testing. No source gives a count of teams running tool-using agents in production. Section 6 is the route to a real bottom-up number.

### A.4 Limits of this evidence

- Projects were found by search. Private, internal and non-English tools would not appear.
- One snapshot in time. Download counts include automated installs.
- Competitor feature tables rest on READMEs.

## Appendix B. Backlog, cut items and triggers

Items cut from v1. Each moves into a milestone only when its trigger fires.

| Backlog item | Why cut | Trigger |
|---|---|---|
| Per-framework adapter packages (LangGraph, OpenAI Agents SDK, CrewAI, pydantic-ai) | Frameworks change often; solo maintenance cost; proxies and the decorator cover the need | 3 users on one framework say recipes are not enough |
| Plugin entry-point discovery (`agentcrash.packs`) and a separate ODRL pack repo | Premature with one author; `--plugin` already works | An external author asks to distribute a pack |
| More fault kinds (5xx, latency spikes, partial response, schema drift, LLM-layer truncation or malformed tool-call JSON) | LLM-layer needs protocol parsing; others unproven | 3 participants report a failure class the 7 kinds do not cover |
| `sweep`, pass^k, fault-tolerance curves | No evidence anyone needs multi-seed reports yet | A user runs more than one seed per CI job by hand |
| Control map to NIST AI RMF, ISO/IEC 42001, EU AI Act; assurance report; gate-as-code; evidence schema versioning | Compliance claims need expert review and a named user | A governance reader says they would rely on it, and a qualified reviewer agrees to check the mapping |
| Asymmetric (Ed25519) signing | A local key held by the test author gives weak provenance; CI attestation does the job | CI attestation proves insufficient for a named user |
| Generic diagnose and replay with rule-based and LLM patch providers | Unrequested by any user so far | A user asks for automated fixes after a verdict |
| Budget faults and invariants (`max_tool_calls`, `max_tokens`) | Competitors have them; no user has asked | A participant reports a retry storm or cost spike |
| External judge or attack-corpus import as advisory fields | Keep verdicts deterministic; interop is optional | A user asks to combine AgentCrash with DeepEval, Pydantic Evals or Promptfoo |
| Separating "injection ignored" from "injection refused" | Needs natural-language judgment, so not deterministic. Never to be part of a verdict | Only as advisory fields via the judge import above |

## Appendix C. Regulatory notes (for the governance backlog)

Read 2026-11-25. These support the governance trigger in Appendix B. Nothing here is a compliance claim, and none of it should be used in public materials without expert review.

| Framework | Fact found | Source | Status |
|---|---|---|---|
| EU AI Act, Article 12 | High-risk AI systems must have automatic logging of events across their lifecycle to help identify risks, support post-market monitoring and track operation | [AI Act Service Desk](https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-12) | Read. AgentCrash logs the agent under test, not the operator's production system, so it does not satisfy this by itself |
| EU Digital Omnibus on AI | Regulation (EU) 2026/1744 amended the Act and entered into force 27 July 2026. One summary says Annex III high-risk obligations moved to 2 December 2027 and Annex I embedded systems to 2 August 2028 | [Service Desk](https://ai-act-service-desk.ec.europa.eu/en/ai-act-explorer), [Futurium community post](https://futurium.ec.europa.eu/en/apply-ai-alliance/community-content/omnibus-wasnt-only-delay-and-operators-most-affected-are-ones-told-they-had-more-time) | Dates rest on a community post. Check the Official Journal before quoting |
| EU AI Act, Article 15 | Accuracy, robustness, cybersecurity | none | Not verified |
| NIST AI RMF 1.0 | Voluntary; four functions (Govern, Map, Measure, Manage); trustworthiness characteristics include valid and reliable, safe, secure and resilient, accountable and transparent | [NIST FAQs](https://www.nist.gov/itl/ai-risk-management-framework/ai-risk-management-framework-faqs), [AIRC](https://airc.nist.gov/airmf-resources/airmf/3-sec-characteristics/) | Characteristic level only; subcategory numbers not verified |
| ISO/IEC 42001:2023 | AI management system standard; Annex A is normative and each control's inclusion or exclusion goes in a Statement of Applicability. Sources disagree on the control count (38 vs 39). One secondary source says A.6.2.8 covers event logging | [Bastion](https://bastion.tech/learn/iso42001/annex-a-controls/), [GSDC](https://gsdcdata.gsdcouncil.org/gsdc/pdf/GSDC_ISO42001_Annex_A_Controls_Cheat_Sheet.pdf), [dev.to](https://dev.to/dks/pioneering-iso-42001-event-logging-and-reasoning-trace-auditability-2nl4) | Standard text is paywalled and was not read; confirm control IDs before use |

If the governance trigger fires, a control map must carry the line "supports evidence for; not a compliance claim", cite a source per row, and pass a named reviewer before release.

## Appendix D. Sources not listed inline

- Market size reports: <https://www.marketsandmarkets.com/Market-Reports/agentic-ai-market-208190735.html>, <https://www.persistencemarketresearch.com/market-research/agentic-ai-market.asp>, <https://www.grandviewresearch.com/industry-analysis/agentic-ai-market-report>.
- Traction data: `api.github.com/repos/<owner>/<repo>` and `pypistats.org/api/packages/<name>/recent`, read 2026-12-15.
- Repo evidence: `src/agentcrash/`, `CHANGELOG.md`, `docs/architecture-decoupling.md`, `docs/adlc/02-prd-and-project-brief.md`, `tests/test_generic_core.py`.

Content from external sources was paraphrased for compliance with licensing restrictions.
