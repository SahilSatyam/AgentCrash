# How AgentCrash compares

The projects are the ones in [PRD](PRD.md) Appendix A.1 and A.2. The rows about
AgentCrash describe 0.5.0. Data about the other projects was
collected on 2026-12-28 from the GitHub REST API, pypistats.org, PyPI and each
project's README.

Read this with its limits:

- Descriptions of other projects come from their own README or package page.
  None of them was installed or tested.
- "Not seen" means the README or package page does not mention it. It does not
  mean the feature is absent.
- Stars and downloads undercount private use and include CI, bots and mirrors.

## What each project does

| Project | Layer | Verdict style | License | Source | Collected |
|---|---|---|---|---|---|
| AgentCrash 0.5.0 | Faults at tool calls: decorator, SDK, MCP proxy, HTTP interceptor | Deterministic invariants, no model | MIT | [README](../README.md), [invariants](../src/agentcrash/invariants.py), [LICENSE](../LICENSE) | 2026-12-29 |
| agent-chaos | LLM and tool faults, stream cuts, prompt-injection input | Assertions, plus DeepEval and Pydantic Evals LLM judges | Apache-2.0 | [README](https://github.com/deepankarm/agent-chaos#readme), [GitHub API](https://api.github.com/repos/deepankarm/agent-chaos) | 2026-12-28 |
| BalaganAgent | Tool failures, delays, hallucinated values, context corruption, budget exhaustion | Reliability score, MTTR, error budgets | Apache-2.0 | [README](https://github.com/arielshad/balagan-agent#readme), [GitHub API](https://api.github.com/repos/arielshad/balagan-agent) | 2026-12-28 |
| Khaos SDK | Security attacks and faults across LLM, HTTP, tools, filesystem, data and MCP | Security and resilience scores with CI thresholds | BSL 1.1; production use needs a commercial license | [README](https://github.com/ExordexLabs/khaos-sdk#readme) | 2026-12-28 |
| AgentChaos (IntelligentDDS) | HTTP client layer of LLM APIs, no source changes | Robustness over benchmark tasks across 65 fault configurations | README badge says MIT; GitHub API reports no license | [README](https://github.com/IntelligentDDS/AgentChaos#readme), [GitHub API](https://api.github.com/repos/IntelligentDDS/AgentChaos) | 2026-12-28 |
| agentchaos-core | Repeated runs, tool timeout and argument mutation faults, trace spans | Failure detectors and reliability reports | Apache-2.0 | [PyPI](https://pypi.org/project/agentchaos-core/) | 2026-12-28 |
| agentchaos-reliability | Records runs of an HTTP agent and compares them with a baseline | Cost, token and tool-call budgets with exit codes | Apache-2.0 | [PyPI](https://pypi.org/project/agentchaos-reliability/) | 2026-12-28 |
| agentic-chaos | Faults on LLM calls and agentic workflows | Contracts, probes, a resilience score; heuristic or optional LLM judges | MIT | [PyPI](https://pypi.org/project/agentic-chaos/) | 2026-12-28 |

## Where AgentCrash differs

| Dimension | AgentCrash | Others | Source | Collected |
|---|---|---|---|---|
| Verdict | Deterministic invariants, no model, each with a stated limit | Scores, MTTR, detectors or LLM judges in the projects above | [invariants](../src/agentcrash/invariants.py), [verifiers](../src/agentcrash/verifiers.py), [agent-chaos](https://github.com/deepankarm/agent-chaos#readme), [BalaganAgent](https://github.com/arielshad/balagan-agent#readme), [Khaos](https://github.com/ExordexLabs/khaos-sdk#readme) | 2026-12-29 |
| Side-effect invariants (duplicate effect, exactly once, lost update) | Built in | Not seen | [invariants](../src/agentcrash/invariants.py), [agent-chaos](https://github.com/deepankarm/agent-chaos#readme), [BalaganAgent](https://github.com/arielshad/balagan-agent#readme), [Khaos](https://github.com/ExordexLabs/khaos-sdk#readme), [agentic-chaos](https://pypi.org/project/agentic-chaos/) | 2026-12-29 |
| Re-checkable evidence | Hash chain, optional HMAC, a bundle that `verify` re-checks offline | Not seen | [bundle](../src/agentcrash/bundle.py), [agent-chaos](https://github.com/deepankarm/agent-chaos#readme), [BalaganAgent](https://github.com/arielshad/balagan-agent#readme), [Khaos](https://github.com/ExordexLabs/khaos-sdk#readme), [agentic-chaos](https://pypi.org/project/agentic-chaos/) | 2026-12-29 |
| Injection without code changes | For stdio MCP servers, and for Python agents using `httpx2`, `httpx` or `requests` | AgentChaos patches the HTTP client of LLM APIs at runtime | [MCP proxy](../src/agentcrash/mcp_proxy.py), [HTTP interceptor](../src/agentcrash/http_intercept.py), [AgentChaos](https://github.com/IntelligentDDS/AgentChaos#readme) | 2026-12-29 |
| CI output | Exit codes, JSON, JUnit and baseline gating | Khaos has JUnit output, thresholds and baseline gating | [cli](../src/agentcrash/cli.py), [Khaos](https://github.com/ExordexLabs/khaos-sdk#readme) | 2026-12-29 |
| Budget and cost checks | None | BalaganAgent injects budget exhaustion; agentchaos-reliability gates on cost | [fault catalog](../src/agentcrash/injector.py), [BalaganAgent](https://github.com/arielshad/balagan-agent#readme), [agentchaos-reliability](https://pypi.org/project/agentchaos-reliability/) | 2026-12-28 |

## Traction snapshot

| Project | GitHub stars | Forks | Last push | PyPI last 30 days | Source | Collected |
|---|---|---|---|---|---|---|
| AgentCrash (`agentcrash-core`) | 0 | 0 | 2026-11-20 | 432 | [GitHub API](https://api.github.com/repos/SahilSatyam/AgentCrash), [pypistats](https://pypistats.org/api/packages/agentcrash-core/recent) | 2026-12-28 |
| agent-chaos | 35 | 0 | 2026-01-02 | 138 | [GitHub API](https://api.github.com/repos/deepankarm/agent-chaos), [pypistats](https://pypistats.org/api/packages/agent-chaos/recent) | 2026-12-28 |
| BalaganAgent | 13 | 2 | 2026-12-08 | 142 | [GitHub API](https://api.github.com/repos/arielshad/balagan-agent), [pypistats](https://pypistats.org/api/packages/balagan-agent/recent) | 2026-12-28 |
| Khaos SDK (`khaos-agent`) | 5 | 0 | 2026-03-02 | 92 | [GitHub API](https://api.github.com/repos/ExordexLabs/khaos-sdk), [pypistats](https://pypistats.org/api/packages/khaos-agent/recent) | 2026-12-28 |
| AgentChaos (IntelligentDDS) | 7 | 1 | 2026-08-06 | No package named in its README | [GitHub API](https://api.github.com/repos/IntelligentDDS/AgentChaos), [README](https://github.com/IntelligentDDS/AgentChaos#readme) | 2026-12-28 |
| agentchaos-core | 1 | 0 | 2026-06-03 | 88 | [GitHub API](https://api.github.com/repos/jeffery0929/agentchaos), [pypistats](https://pypistats.org/api/packages/agentchaos-core/recent) | 2026-12-28 |
| agentchaos-reliability | 1 | 0 | 2026-09-06 | 89 | [GitHub API](https://api.github.com/repos/NoraXu-0111/AgentChaos), [pypistats](https://pypistats.org/api/packages/agentchaos-reliability/recent) | 2026-12-28 |
| agentic-chaos | 79 | 20 | 2026-11-26 | 102,654 | [GitHub API](https://api.github.com/repos/DeepAgentLabs/agentic-chaos), [pypistats](https://pypistats.org/api/packages/agentic-chaos/recent) | 2026-12-28 |

agentic-chaos has the most GitHub stars in this list. Its download count is far
above the others and the cause is unknown, so do not read it as adoption.
AgentCrash's download count is not evidence of users either.
