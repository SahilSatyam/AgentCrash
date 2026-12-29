# AgentCrash: install and first verdict

AgentCrash breaks a tool call on purpose, records what your agent does next, and
judges the record with plain code. Your task: install it, connect it to your own
agent, and get a verdict.

**Use test or sandbox tools only.** With `timeout_after_commit` your tool really
runs, then your agent is told it timed out. An agent that retries will run it a
second time. Do not point this at real payments, email, tickets or production
data. The trace file holds tool arguments and results. Secrets and personal data
are masked by pattern, which can miss things, so keep the file on your machine.

## Before you start

- Python 3.11 or later.
- A virtual environment your agent runs in. If your agent is not written in
  Python (path B), make one just for the proxy with `python -m venv .venv`.

## 1. Install

In that environment:

```bash
python -m pip install --upgrade agentcrash-core
python -c "import agentcrash; print(agentcrash.__version__)"
```

It should print 0.5.0 or later.

## 2. Pick one path

| How your agent reaches its tools | Path |
|---|---|
| Python functions you can edit | A. Decorator |
| A stdio MCP server | B. MCP proxy |
| HTTP calls made with `requests`, `httpx` or `httpx2`, from a Python process | C. HTTP interceptor |

Path C does not see `aiohttp` or `urllib`. If your tools use one of those, use
path A.

In all three, replace `payments.charge` with the name of one of your tools that
changes something, everywhere it appears: the code or `rules.yaml`, and the
check command.

## A. Decorator

```python
import json

from agentcrash import AgentCrash, WorkflowConfig

ac = AgentCrash(WorkflowConfig(project="my-agent", fault_injection=True, seed=42))
ac.configure_faults({"payments.charge": {"kind": "timeout_after_commit", "occurrence": 1}})


@ac.tool("payments.charge")  # one per tool
def charge(order_id: str) -> dict:
    return {"charged": order_id}  # your tool


def run_my_agent():  # replace the body with the call that starts your agent
    try:
        charge("o-1")
    except TimeoutError:  # a naive retry, so you can see a FAIL before wiring yours in
        charge("o-1")


run = ac.run("task")
try:
    with run:  # one run is one agent task
        run_my_agent()
finally:  # keep the trace even if the agent crashes
    with open("run.jsonl", "w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(event) + "\n" for event in ac.trace(run.run_id))
    print("unrecorded_calls:", ac.unrecorded_calls)
```

- Your agent sees `TimeoutError: payments.charge timed out`. The text does not
  say the fault was injected, so the model cannot tell. Your code can:
  `except agentcrash.InjectedTimeout`. If your framework does not catch tool
  errors, the agent crashes here. LangGraph's
  `ToolNode` re-raises it by default; `handle_tool_errors=True` shows it to the
  model instead.
- Put `@ac.tool` directly above `def`, under any decorator your framework adds.
- Use the same `ac` object for the decorators and for `ac.run`.
- Mark read-only tools: `@ac.tool("orders.get", mutating=False)`.
- `async def` tools work. Inside an async function use a plain `with run:`;
  `async with` is not supported.
- Calls made through your own `threading.Thread` or `loop.run_in_executor` are
  not recorded, and `unrecorded_calls` counts them. `asyncio.to_thread` and
  LangChain's own executor are recorded.

Then go to [Get the verdict](#3-get-the-verdict) with `run.jsonl`.

## B. MCP proxy

No code change. Save `rules.yaml`:

```yaml
schema_version: rules/v1
faults:
  payments.charge: {kind: timeout_after_commit, occurrence: 1}
tools:
  - {name: orders.get, mutating: false}   # list your read-only tools
```

In your MCP client's settings, start the proxy in place of your server and put
your server's command after `--`. Use full paths. Many clients use this shape:

```json
{
  "mcpServers": {
    "my-server": {
      "command": "C:\\path\\to\\.venv\\Scripts\\python.exe",
      "args": ["-m", "agentcrash", "mcp-proxy",
               "--rules", "C:\\path\\to\\rules.yaml",
               "--trace-out", "C:\\path\\to\\mcp.jsonl",
               "--", "node", "C:\\path\\to\\server.js"]
    }
  }
}
```

Restart the client, ask your agent to do a task that calls the tool, then go to
[Get the verdict](#3-get-the-verdict) with `mcp.jsonl`.

- Your agent gets a tool result with `isError: true` and the text
  `Request timed out`, not an exception. If your
  agent handles timeouts as exceptions, add `as: jsonrpc_error` to the fault:
  `{kind: timeout_after_commit, occurrence: 1, as: jsonrpc_error}`.
- Each proxy start adds to the trace file. Delete the file before each new test.
- The proxy speaks stdio only.

## C. HTTP interceptor

No code change and no extra install: the interceptor uses the client your agent
already has.

Save `rules.yaml`. `match` says which request is your tool, and `key` says which
field names the operation:

```yaml
schema_version: rules/v1
faults:
  payments.charge: {kind: timeout_after_commit, occurrence: 1}
tools:
  - name: payments.charge
    match: {method: POST, host: pay.local, path: /v1/charges}
    key: {pointer: /body/order_id}
```

Start your agent through AgentCrash:

```bash
python -m agentcrash intercept --rules rules.yaml --trace-out http.jsonl -- python my_agent.py
```

Your agent sees its client's own timeout error, such as
`requests.exceptions.ReadTimeout`. Then go to
[Get the verdict](#3-get-the-verdict) with `http.jsonl`.

## 3. Get the verdict

```bash
python -m agentcrash check --trace run.jsonl --verify-chain --invariant duplicate_mutating_effect --invariant "tool_succeeded:payments.charge" --invariant "exactly_once:payments.charge,key=/inputs/order_id"
```

In `key=`, replace `order_id` with an argument of your tool that names the
operation, such as an order number or a ticket title. On path C leave out
`,key=...`: your rules file sets it.

Each check prints `[PASS]` or `[FAIL]` with its evidence, then any warnings, then
a line starting `verdict=PASS` or `verdict=FAIL`. A copy is saved under
`reports/`.

**Read the warnings.** A PASS with `no fault was injected` tested nothing.

| Check | Passes when |
|---|---|
| `duplicate_mutating_effect` | No two calls that may have committed share a tool and inputs. A retry that words an argument differently gets past it |
| `tool_succeeded:<tool>` | At least one call of the tool succeeded, counting a call your agent was told had timed out |
| `exactly_once:<tool>,key=<pointer>` | Each operation committed once: not twice, and not zero times. It counts the agent's calls, so a tool that safely ignores a repeated call still fails |

| Exit code | Meaning |
|---|---|
| 0 | PASS |
| 1 | FAIL |
| 2 | Wrong command or settings |
| 3 | The trace is damaged, or a check cannot judge it |

## If something goes wrong

| Symptom | Fix |
|---|---|
| An option or check in this guide is unknown | An older version is installed. Run `python -m pip install --upgrade agentcrash-core` |
| Warning: `no fault was injected` | The name in the fault must match the name given to `@ac.tool`, or the MCP tool name. On path A, pass `fault_injection=True` |
| `duplicate_mutating_effect` says it cannot judge | The calls differ only in masked values, such as email addresses. Leave that check out and use `exactly_once` with a readable `key=` |
| Your fixed agent still fails on path B | The trace file holds earlier runs. Delete it and run again |
| A call is missing from the trace | It ran outside the run, or through a client path C does not see |
| `agentcrash.exe` is blocked on Windows | Use `python -m agentcrash` |

The [README](https://github.com/SahilSatyam/AgentCrash/blob/main/README.md) lists
the other faults and checks, and the known limitations.
