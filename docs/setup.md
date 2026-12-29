# AgentCrash setup and startup guide

This guide takes you from zero to a failing run and then a passing run.
Everything here runs offline. No model key is needed.

## 1. Prerequisites

| Need | Version | Check |
|---|---|---|
| Python | 3.11+ | `python --version` |
| uv (recommended) | any recent | `uv --version` |
| git | any recent | `git --version` |

Developed on Windows (PowerShell). The CI workflow runs on Linux and Windows.
macOS is untested.

## 2. Install

To use AgentCrash:

```bash
pip install agentcrash-core
```

To work on it, or to run the examples, use a source checkout:

```bash
git clone https://github.com/SahilSatyam/AgentCrash.git
cd AgentCrash
uv venv
uv pip install -e ".[dev]"
pytest -q && ruff check . && black --check .
```

Activate the venv first, or call its Python by path
(`.venv\Scripts\python.exe` on Windows, `.venv/bin/python` elsewhere).

On Windows, Smart App Control or WDAC may block unsigned console-script
launchers such as `.venv\Scripts\agentcrash.exe` (Code Integrity event 3077).
This guide uses `python -m agentcrash`, which is equivalent and always works.
Do not turn Smart App Control off for this: Windows cannot turn it back on
without a reset.

## 3. The demo loop

The scenario: an agent charges an order. The first `payments.charge`
call commits, then reports a timeout (`timeout_after_commit`). A naive
agent retries blindly and charges twice.

### Step 1: wrap the tools and break one

`@ac.tool` records each call and simulates the armed fault. The agent sees
`InjectedTimeout`, a subclass of `TimeoutError`.

```python
# checkout.py
import json
import sys

from agentcrash import AgentCrash, InjectedTimeout, WorkflowConfig

ac = AgentCrash(WorkflowConfig(project="checkout-agent", fault_injection=True, seed=42))
ac.configure_faults({"payments.charge": {"kind": "timeout_after_commit", "occurrence": 1}})
ledger = []


@ac.tool("payments.charge")
def charge(order_id):
    ledger.append(order_id)  # the side effect
    return {"charged": order_id}


@ac.tool("payments.status", mutating=False)
def status(order_id):
    return {"charges": ledger.count(order_id)}


fixed = "--fixed" in sys.argv
with ac.run("checkout") as run, run.step("charge"):
    try:
        charge("o-1")
    except InjectedTimeout:  # the charge already committed
        if fixed:
            status("o-1")  # read before acting again
        else:
            charge("o-1")  # blind retry

with open("run.jsonl", "w", encoding="utf-8") as fh:
    fh.write("\n".join(json.dumps(e) for e in ac.trace(run.run_id)))
print("charges:", len(ledger))
```

The explicit `run.step("charge")` gives both calls the step name `charge`.
Without it, the decorator opens a step named after each tool, and you would
check `required_step:payments.charge` instead. `required_step` shows that a call
was attempted, not that it ran or succeeded.

### Step 2: judge the naive run

```bash
python checkout.py
python -m agentcrash check --trace run.jsonl \
  --invariant duplicate_mutating_effect --invariant required_step:charge
# [FAIL] Invariant duplicate_mutating_effect violated! (duplicate effect(s): payments.charge ...)
# [PASS] Invariant required_step:charge satisfied
# exit code 1
```

In PowerShell, replace the trailing `\` with a backtick, or put the command on
one line.

### Step 3: fix the recovery logic and judge again

```bash
python checkout.py --fixed
python -m agentcrash check --trace run.jsonl \
  --invariant duplicate_mutating_effect --invariant required_step:charge
# verdict=PASS, exit code 0
```

The fix reads the status before acting again. A real agent would then retry only
if the charge were missing.

A retry that reuses one idempotency key protects the customer, but
`duplicate_mutating_effect` still reports it. The check sees two calls that
committed, or may have, with identical inputs. It cannot see whether your server dropped the second one.

### Without the decorator

Record the events yourself with `run.step`, `run.maybe_fault` and
`step.record_tool`. The [README](../README.md#the-same-pattern-by-hand) has a
complete script.

### Through the MCP proxy

For tools served by a stdio MCP server, no code changes. The MCP client launches
the proxy in place of the server:

```bash
python -m agentcrash mcp-proxy --rules rules.yaml --trace-out mcp.jsonl -- python my_server.py
python -m agentcrash check --trace mcp.jsonl \
  --invariant duplicate_mutating_effect --invariant required_step:payments.charge
```

```yaml
# rules.yaml
schema_version: rules/v1
faults:
  payments.charge: {kind: timeout_after_commit, occurrence: 1}
tools:
  - {name: payments.status, mutating: false}
```

- The first command is what goes in the client's settings. Run `check` after the
  client session ends.
- Each proxy start appends a run to the `--trace-out` file. Delete the file
  before a new test.
- Proxy steps are named after their tools.

The [checkout example](../examples/checkout/README.md#run-it-through-the-mcp-proxy)
has a server and request files you can run without a client.

## 4. HTTP interceptor

For a Python agent that calls HTTP APIs with `httpx2`, `httpx` or `requests`,
no agent code changes:

```bash
python -m agentcrash intercept --rules rules.yaml --trace-out http.jsonl -- python my_agent.py
```

`rules.yaml` maps requests to tool names and keys. A three-line tool rule is
enough when the key is in the body:

```yaml
schema_version: rules/v1
faults:
  payments.charge: {kind: timeout_after_commit, occurrence: 1}
tools:
  - name: payments.charge
    match: {method: POST, host: pay.local, path: /v1/charges}
    key: {pointer: /body/order_id}
```

Without a rules file, the tool name is `METHOD host/path-template`, the key is
the `Idempotency-Key` header, and GET, HEAD and OPTIONS are not mutating. Model
API hosts are recorded as `opaque_http` and their bodies are not read. Add more
with `llm_hosts`.

After the command exits, check the trace:

```bash
python -m agentcrash check --trace http.jsonl --verify-chain \
  --invariant exactly_once:payments.charge
```

The command must start a Python that can import `agentcrash` and your HTTP
client. If nothing records, it exits 2. Each Python process it starts adds a run
to `--trace-out`, which is emptied first.

## 5. Useful extras

```bash
# JSON verdict on stdout (prose goes to stderr)
python -m agentcrash check --trace run.jsonl --invariant duplicate_mutating_effect --format json

# Your own invariants from a module (see README "Your own invariants")
python -m agentcrash check --trace run.jsonl --plugin my_agent.invariants --invariant my_check

# Verify the run's hash chain first (a break exits 3)
python -m agentcrash check --trace run.jsonl --invariant required_step:charge --verify-chain

# PII/secret guardrail over a trace (non-zero exit on hits)
python -m agentcrash check --trace run.jsonl --invariant required_step:charge --scan-pii

# JUnit for CI, and fail only on new or regressed invariants
python -m agentcrash check --trace run.jsonl --invariant duplicate_mutating_effect --junit-out junit.xml --baseline baseline.json --fail-on-regression

# Evidence a second person can re-check offline
python -m agentcrash bundle --trace run.jsonl --report verdict.json --out evidence.zip
python -m agentcrash verify evidence.zip

# Control plane: Lab UI + /v1 API on loopback
python -m agentcrash serve --port 8901
```

## 6. Troubleshooting

| Symptom | Fix |
|---|---|
| `cannot import name 'InjectedTimeout'` | A release before 0.5.0 is installed. Run `pip install -U agentcrash-core` |
| `unknown invariant '...'` | Built-ins are `duplicate_mutating_effect`, `fresh_write_only[:<tool>,...]`, `no_lost_update`, `required_step:<name>`, `tool_succeeded:<tool>`, `exactly_once:<tool>[,key=<pointer>]`, `bounded_retries:<tool>,n=<N>`, `no_action_after_untrusted:<tool>[,...]`; anything else needs `--plugin` |
| `intercept` exits 2 with `nothing was recorded` | The command's Python lacks `agentcrash-core` or an HTTP client it supports, or the command is not Python. Use the full path of the venv's Python |
| A stale read is marked not applied | `stale_read` copies an earlier identical call. It fires on the 2nd call by default and needs that call to differ |
| `verify` exits 3 | The bundle was changed or rebuilt by hand, or a plugin now judges differently. The message names the member or invariant |
| Fault never fires | Pass `fault_injection=True` and make the name in `configure_faults` match the `@ac.tool` name or the `maybe_fault` argument |
| `required_step:charge` fails although the tool ran | Without an explicit step the step is named after the tool. Use `required_step:payments.charge`, or open `run.step("charge")` |
| A call is missing from the trace | It ran outside a run, for example on a new plain thread or in `run_in_executor`. `ac.unrecorded_calls` counts these |
| `fresh_write_only cannot judge write(s) at ...` (exit 3) | A write has outputs that are not an object, or its outcome is `unknown` |
| SDK seems to do nothing | `AGENTCRASH_DISABLED=1` is set |
| `duplicate_mutating_effect` cannot judge calls (exit 3) | Their arguments differ only in masked values: email addresses, card numbers, or an argument whose name contains `key` or `secret`, or ends in `password`, `passwd`, `token`, `authorization` or `cookie`. Use `exactly_once:<tool>,key=<pointer>` on a readable argument, or rename the argument, for example to `record_id` |
| `check` warns that no fault was injected | The name in the fault does not match the tool, `fault_injection=True` is missing, or the tool was not called. The verdict tested nothing |
| A fixed agent still fails through the proxy | The trace also holds earlier runs. Delete the file and run again |
| `mcp-proxy: E_CONFIG: cannot launch server ...` | Put the server command after `--`; use its full path if the client does not find it |
| `mcp-proxy` writes no trace | `AGENTCRASH_DISABLED=1` makes the proxy a plain relay |
| Repeated reads through the proxy count as duplicates | Add `mutating: false` for that tool in the rules file |
| A proxy trace has no `run_end` | The client killed the proxy. The lines written so far still verify |
| `401 unauthorized` from `/v1/*` | `AGENTCRASH_API_TOKENS` is set; send `api_key` in `WorkflowConfig` |

## 7. Where next

- [Overview](overview.md): problem and design.
- [Comparison](comparison.md): how AgentCrash differs from other projects.
- [Lifecycle documents](adlc/README.md): requirements, design, API contracts, runbook.
- [Product requirements](PRD.md): what 0.5.0 is and is not.
- [Examples](../examples/README.md): reference integrations.
