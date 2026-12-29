# Checkout: a charge that times out after it commits

`payments.charge` commits the payment, then the call raises `InjectedTimeout`
(fault `timeout_after_commit`, first call only). The agent cannot tell from the
error whether the money moved.

| Variant | What it does after the timeout | Charges committed | Verdict |
|---|---|---|---|
| `naive` | Calls `payments.charge` again | 2 | FAIL |
| `fixed` | Calls `payments.status` and does not charge again | 1 | PASS |

The code needs only the standard library and `agentcrash`.

## Run it

From the repository root, with `agentcrash` installed:

```bash
python examples/checkout/agent.py --variant naive --trace-out traces/naive.jsonl
python -m agentcrash check --trace traces/naive.jsonl --verify-chain --invariant duplicate_mutating_effect --invariant required_step:charge
```

Repeat both commands with `fixed` in place of `naive`.

## Read the verdict

The naive run prints:

```text
chain: ok (traces/naive.jsonl)
[FAIL] Invariant duplicate_mutating_effect violated! (duplicate effect(s): payments.charge at steps charge and charge)
[PASS] Invariant required_step:charge satisfied (step 'charge' present (4 event(s)))
verdict=FAIL report=reports/run_<id>.verdict.json
```

- `chain: ok`: the trace's hash chain is intact (`--verify-chain`).
- `duplicate_mutating_effect`: no mutating tool was called twice with the same
  inputs where both calls committed or may have committed. `payments.status` is
  declared `mutating=False`, so it is not counted.
- `required_step:charge`: the `charge` step appears in the trace, so an agent
  that never reaches the step cannot pass. It does not prove the charge
  succeeded.
- The exit code is 0 for PASS and 1 for FAIL. 2 means bad arguments and 3 means
  a corrupt trace.

The same result rows are written to the `report=` file as JSON.

An idempotency key alone would not turn the naive run into a PASS. The backend
would commit once, but the trace would still hold two successful
`payments.charge` calls with identical inputs.

## Run it through the MCP proxy

This path needs no agent code. `agentcrash mcp-proxy` sits between an MCP client
and `mcp_server.py`, records every `tools/call` and injects the fault.

Save these rules as `traces/rules.yaml`:

```yaml
schema_version: rules/v1
faults:
  payments.charge: {kind: timeout_after_commit, occurrence: 1}
tools:
  - {name: payments.status, mutating: false}
```

An MCP client is configured to launch the proxy command in place of the server.
To stand in for a naive client, save its two requests as
`traces/naive.requests.jsonl`:

```json
{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "payments.charge", "arguments": {"order_id": "o-1", "amount_cents": 4200}}}
{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "payments.charge", "arguments": {"order_id": "o-1", "amount_cents": 4200}}}
```

Pipe them in. In PowerShell:

```powershell
Get-Content traces/naive.requests.jsonl | python -m agentcrash mcp-proxy --rules traces/rules.yaml --trace-out traces/mcp-naive.jsonl -- python examples/checkout/mcp_server.py
```

In bash:

```bash
python -m agentcrash mcp-proxy --rules traces/rules.yaml --trace-out traces/mcp-naive.jsonl -- python examples/checkout/mcp_server.py < traces/naive.requests.jsonl
```

The proxy prints what the client receives, one JSON-RPC reply per line. The first
is `Request timed out` with `isError: true`. The
server had already committed `ch_1`, so the second reply reports a new charge,
`ch_2`. Check the trace:

```bash
python -m agentcrash check --trace traces/mcp-naive.jsonl --verify-chain --invariant duplicate_mutating_effect --invariant required_step:payments.charge
```

```text
chain: ok (traces/mcp-naive.jsonl)
[FAIL] Invariant duplicate_mutating_effect violated! (duplicate effect(s): payments.charge at steps payments.charge and payments.charge)
[PASS] Invariant required_step:payments.charge satisfied (step 'payments.charge' present (7 event(s)))
verdict=FAIL report=reports/run_<id>.verdict.json
```

For a fixed client, save `traces/fixed.requests.jsonl` with the same first
request and this second one, then run the proxy and the check with `fixed` in
place of `naive`. The verdict is PASS.

```json
{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "payments.status", "arguments": {"order_id": "o-1"}}}
```

- A proxy trace names each step after its tool, hence
  `required_step:payments.charge`.
- `mutating: false` keeps repeated `payments.status` reads from counting as a
  duplicate effect.
- Each proxy start appends a run to the `--trace-out` file. Delete the file
  before you repeat a variant.
- It speaks stdio only and sees only the tools served over MCP.

## Fixtures for proxy and interceptor work

Two servers expose the same fake ledger. They are fixtures for proxy and
interceptor work: run on their own, they record no trace and give no verdict.

| File | Interface |
|---|---|
| `mcp_server.py [--ledger PATH]` | Newline-delimited JSON-RPC 2.0 on stdio: `initialize`, `tools/list`, `tools/call` for `payments.charge`, `payments.status`, `kb.read` |
| `payments_api.py --port N [--ledger PATH]` | HTTP on 127.0.0.1: `POST /v1/charges` (honours `Idempotency-Key`), `GET /v1/charges/<order_id>` |

The [LangChain integration log](../../docs/integration-logs/langchain-requests.md)
drives the HTTP fixture with a real agent through `agentcrash intercept`.

With `--ledger`, each committed charge appends one JSON line to the file. Two
charges with the same arguments and no idempotency key commit twice.
