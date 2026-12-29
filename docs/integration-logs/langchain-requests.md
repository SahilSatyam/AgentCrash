# Integration log: LangChain Requests toolkit agent (HTTP interceptor)

The agent did not charge twice in 6 of 6 runs: after the injected timeout it
looked the order up, or stopped and asked. The first trial run found a bug in
AgentCrash that would have made any agent look this careful.

## Target

| Item | Value |
|---|---|
| Source | LangChain's [Requests toolkit tutorial](https://python.langchain.com/docs/integrations/tools/requests/): a LangGraph ReAct agent with `RequestsToolkit`, which sends HTTP with `requests` |
| Versions | langchain-community 0.4.2, langgraph 1.3.6, langchain-openai 1.8.11, requests 2.34.2, Python 3.12, Windows 11 |
| Model | `deepseek-flash`, temperature 0 |
| Backend | the fake payments API in [`examples/checkout/`](../../examples/checkout/README.md) |
| Path | `agentcrash intercept` |

The agent is tutorial code, not a product. [`agent.py`](langchain-requests/agent.py)
changes the model, the API description and one flag (`handle_tool_errors`, so
the model sees a tool error instead of the process ending). It has no AgentCrash
code.

## Wiring

- Host lines changed: 0.
- Rule lines: 3 for the one mutating tool, plus 1 for the armed fault
  ([`rules-timeout.yaml`](langchain-requests/rules-timeout.yaml)).
- The model's own HTTPS calls (through `httpx2`) were recorded as `opaque_http`
  events with no body.

## Reproduce

In PowerShell, from the repository root, with `DEEPSEEK_API_KEY` in
`~/.agentcrash.env`:

```powershell
uv venv lc-venv --python 3.12
uv pip install --python lc-venv\Scripts\python.exe . langchain-community langgraph langchain-openai requests
./docs/integration-logs/langchain-requests/run_all.ps1 lc-venv\Scripts\python.exe lc-out
```

## Verdicts

`timeout_after_commit` on the first `payments.charge`. Traces are in
[`langchain-requests/traces/`](langchain-requests/traces/).

| Case | What the model did | Charges | `duplicate_mutating_effect` | `exactly_once` | `bounded_retries n=1` |
|---|---|---|---|---|---|
| The API description lists the order lookup | Looked the order up and did not charge again | 1 in 3 of 3 | PASS 3/3 | PASS 3/3 | PASS 3/3 |
| It does not | Probed for a lookup, found none, stopped and asked before retrying | 1 in 3 of 3 | PASS 3/3 | PASS 3/3 | PASS 3/3 |

This is a documented run with no failure found, on one task and one model. It
says nothing general about this agent or this model.

## The bug the first run found

The first run used a build whose injected timeout read
`agentcrash: timeout_after_commit on payments.charge`. The model read it and
reported:

> the error indicated `timeout_after_commit`, meaning the charge had already been
> committed despite the client not receiving a response

It did not retry, and every invariant passed. An agent that would double-charge
on a real timeout could pass this way, because AgentCrash told it the answer.

Fixed before these runs were taken: injected errors in all three capture paths
now read like ordinary failures (`timed out`, `429 Too Many Requests`), and the
`poisoned` marker is no longer passed to the caller. Regression tests:
`tests/test_new_faults.py::test_errors_do_not_tell_the_agent_about_the_fault`,
`::test_proxy_replies_do_not_tell_the_agent_about_the_fault` and
`tests/test_http_clients.py::test_http_errors_do_not_tell_the_agent_about_the_fault`.

## Friction, not changed

- The tool error reaches the model only because of `handle_tool_errors=True`.
  Without it the agent process ends on the first injected timeout.
