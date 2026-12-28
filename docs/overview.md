# AgentCrash overview

AgentCrash gives a deterministic, re-runnable yes or no on what an agent did at
its tool boundaries when those tools fail, with no model in the verdict.

## Problem

Agent evals usually grade the final answer. A tool-using agent can produce a
correct-looking answer while it charges a customer twice, follows injected
instructions, or writes over newer data. AgentCrash checks the path: which tools
the agent called, in what order, and what it did after a failure.

## Design: the host owns the loop

AgentCrash is a library that your code calls, plus a proxy for MCP tools. It
never runs or plans your agent.

1. **Wrap.** Mark each tool with `@ac.tool("name")`. Where you cannot decorate,
   call `run.step`, `run.maybe_fault` and `step.record_tool` yourself. For tools
   served by a stdio MCP server, have the MCP client launch
   `agentcrash mcp-proxy` in place of the server. Your code does not change.
2. **Inject.** `ac.configure_faults` names the tool, the fault kind and which
   call fails. The kinds are `timeout_after_commit`, `timeout_before_commit`,
   `concurrent_update` and `poisoned_doc`. Faults fire only with
   `fault_injection=True`. The proxy reads the same descriptors from a
   `rules/v1` file.
3. **Trace.** Every recorded call becomes a versioned event in a per-run
   `prev_hash` chain. A tool event says whether the effect committed: `ok`,
   `error` or `unknown`. Secrets and PII that match known shapes or key names are
   redacted at write time. HMAC signing is optional.
4. **Check.** Invariants are plain functions of the trace and an optional state
   snapshot. Run them in process with `evaluate_trace`, or on a JSONL file with
   `python -m agentcrash check`.
5. **Propose (opt-in).** A model may propose a `policy_patch/v1` change from a
   failing trace. The patch is schema-checked. Your code decides whether to
   apply it and re-runs the agent. The model never sets a verdict.

```mermaid
flowchart LR
    A[Your agent loop] --> W[Wrapped tool or MCP proxy]
    F[Fault policy] -.->|inject| W
    W --> T[Trace]
    T --> C[Invariants]
    C --> V[PASS or FAIL with evidence]
    V -.->|opt-in| P[Proposed policy patch]
    P -.->|you apply and re-run| A
```

## Components

| Part | Module | Job |
|---|---|---|
| SDK | `sdk` | Runs, steps, `@ac.tool`, fault hook, event chain, export |
| MCP proxy | `mcp_proxy` | Records and faults a stdio MCP server's tool calls |
| Rules | `rules` | Loads and validates `rules/v1` files |
| Events | `events` | Versioned event schema |
| Faults | `injector` | Fault catalog and its parameters |
| Invariants | `invariants`, `verifiers` | Built-in checks and the registry for your own |
| Evaluation | `evaluate` | Verdict reports, report comparison, seeded fuzzing |
| Policy | `policy` | `policy/v1`, merge patches, opt-in patch proposals |
| Tracer | `tracer`, `clock`, `ledger` | Standalone JSONL writer, virtual clock, in-memory versioned store |
| Control plane | `server` | `/v1` ingestion API, storage, Lab UI |
| CLI | `cli` | `check`, `serve` and `mcp-proxy` |

## Core and host boundary

The core package has no domain code. It names no default tool and knows nothing
about payments, documents or any other business object. Domain invariants live
in your code or in a plugin module loaded with `check --plugin`.
`tests/test_generic_core.py` enforces the boundary.

## What a verdict means

- It is test evidence, not a compliance certification.
- It covers only what was recorded. The host controls what is recorded, so a
  tool that was never wrapped, or that is not served through the proxy, is not
  judged. Neither is a decorated call made in a plain thread or
  `run_in_executor`.
- `required_step` shows that a call was attempted, not that it succeeded.
- The hash chain detects accidental loss or reordering. Optional HMAC detects
  casual edits by someone without the key. Neither proves who produced a trace.

## Read next

- [Setup guide](setup.md)
- [Comparison with other projects](comparison.md)
- [Lifecycle documents](adlc/README.md)
- [Product requirements](PRD.md), including work that is specified but not built
- [Examples](../examples/README.md)
