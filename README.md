# AgentCrash: deterministic proof on the tool path

[![CI](https://github.com/SahilSatyam/AgentCrash/actions/workflows/ci.yml/badge.svg)](https://github.com/SahilSatyam/AgentCrash/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/agentcrash-core.svg)](https://pypi.org/project/agentcrash-core/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

AgentCrash gives a deterministic, re-runnable yes or no on what an agent did at its tool boundaries when those tools fail, with no model in the verdict.

An agent can give a correct-looking answer after it charged a customer twice,
overwrote a newer record, or followed instructions hidden in a document.
AgentCrash injects a failure at the tool call, records what the agent did next
in a hash-chained trace, and judges the trace with plain-code invariants. The
technique is chaos engineering: break a tool on purpose and check the path the
agent takes.

This is test evidence, not a compliance certification. The host controls what is recorded.

## Install

```bash
pip install agentcrash-core
```

The `@ac.tool` decorator and the `mcp-proxy` command are not in the 0.4.0
release on PyPI. To use them now, install from a source checkout (Python 3.11+):

```bash
git clone https://github.com/SahilSatyam/AgentCrash.git
cd AgentCrash
uv venv
uv pip install -e .
```

## Catch a double charge

This script is complete. The first call to `payments.charge` commits and then
reports a timeout. The naive agent retries, so the customer is charged twice.

```python
from agentcrash import (
    AgentCrash,
    DuplicateMutatingEffect,
    InjectedTimeout,
    WorkflowConfig,
    evaluate_trace,
)

ac = AgentCrash(WorkflowConfig(project="checkout-agent", fault_injection=True, seed=42))
ac.configure_faults({"payments.charge": {"kind": "timeout_after_commit", "occurrence": 1}})


@ac.tool("payments.charge")
def charge(order_id: str) -> dict:
    return {"charged": order_id}  # your real side effect goes here


with ac.run("checkout") as run:
    try:
        charge("o-1")
    except InjectedTimeout:
        charge("o-1")  # naive retry: the first call already committed

report = evaluate_trace(ac.trace(run.run_id), [DuplicateMutatingEffect()], run_id=run.run_id)
print(report["verdict"])
for result in report["results"]:
    print(result["evidence"])
```

It prints:

```text
FAIL
duplicate effect(s): payments.charge at steps payments.charge and payments.charge
```

To fix the agent, read the payment status after a timeout and retry only if the
charge is missing. Retrying with the same idempotency key does not change this
verdict: the check compares recorded calls and cannot see whether your server
dropped the second one.

## The same pattern by hand

Use `run.step`, `maybe_fault` and `record_tool` when you cannot decorate the
call. Your code then simulates the failure and records the events.

```python
from agentcrash import AgentCrash, DuplicateMutatingEffect, WorkflowConfig, evaluate_trace

ac = AgentCrash(WorkflowConfig(project="checkout-agent", fault_injection=True, seed=42))
ac.configure_faults({"payments.charge": {"kind": "timeout_after_commit", "occurrence": 1}})


def charge(run, step, order_id):
    fault = run.maybe_fault("payments.charge")
    # Your side effect runs here. With timeout_after_commit it still commits.
    step.record_tool(
        "payments.charge",
        inputs={"order_id": order_id},
        outputs={"charged": order_id},
        error="timeout after commit" if fault else None,
        fault=fault,
    )
    return fault  # not None means the agent saw a timeout


for fixed in (False, True):
    with ac.run("checkout") as run, run.step("charge") as step:
        if charge(run, step, "o-1"):
            if fixed:  # read the status before acting again
                step.record_tool(
                    "payments.status",
                    inputs={"order_id": "o-1"},
                    outputs={"charged": True},
                    mutating=False,
                )
            else:  # blind retry
                charge(run, step, "o-1")
    report = evaluate_trace(ac.trace(run.run_id), [DuplicateMutatingEffect()], run_id=run.run_id)
    print("fixed" if fixed else "naive", report["verdict"])
```

It prints `naive FAIL`, then `fixed PASS`.

`record_tool` takes `status="ok"` (the default), `"error"` or `"unknown"`. Use
`unknown` when you cannot tell whether the call committed.

## What `@ac.tool` does

| Fault kind | Your function runs | Your agent gets | Recorded `status` |
|---|---|---|---|
| none | yes | the return value | `ok` |
| `timeout_after_commit` | yes | `InjectedTimeout` | `ok`, because the effect committed |
| `timeout_before_commit` | no | `InjectedTimeout` | `error` |
| `poisoned_doc` | yes | a changed return value | `ok` |
| `concurrent_update` | yes | a changed return value | `ok` |

- It works on sync and async functions.
- Faults fire only with `fault_injection=True`.
- `InjectedTimeout` is a subclass of `TimeoutError`. Code that catches only a
  client library's own timeout class will not catch it.
- If your function raises, the exception reaches your code unchanged. The event
  is `unknown` (may or may not have committed) for a timeout, a cancellation or a
  connection error other than refused, including a client library's
  `ConnectionError`, `ReadError`, `WriteError` or `RemoteProtocolError`, and for
  an exception that wraps one of these (exception group, `__cause__` or
  `__context__`). `ConnectError`, `ConnectTimeout`, `PoolTimeout`, a refused
  connection and any other exception are `error`. `duplicate_mutating_effect` and
  `exactly_once` count `unknown` as possibly committed.
- `ok` means your function returned. The return value is not read, so a tool that
  returns an error instead of raising counts as a success.
- `configure_faults` raises `UnknownFaultError` for a fault kind or param name it
  does not know.
- `@ac.tool(name, mutating=False)` marks a read. `duplicate_mutating_effect`
  skips it. `record_tool` accepts `mutating=False` too.
- `@ac.tool(name, untrusted_output=True)` marks the output as untrusted. No
  built-in invariant reads the flag yet.
- To check that a tool worked, use `tool_succeeded:payments.charge`.
- With no open step, the decorator opens one named after the tool, so
  `required_step:payments.charge` finds the call. It shows an attempt, not a
  success. `required_step:charge` needs an explicit `with run.step("charge"):`.
- A call outside a run passes through and is counted in `ac.unrecorded_calls`.
  Plain threads and `run_in_executor` do not inherit the run. asyncio tasks do.
- `AGENTCRASH_DISABLED=1` turns the decorator into a passthrough.
- `concurrent_update` changes what the agent sees, not your store. For
  `no_lost_update`, your state snapshot must contain the rival write.

## Integrations

AgentCrash has four integrations today. Your code owns the agent loop in all of
them.

| Integration | Use it when |
|---|---|
| `@ac.tool` decorator | The tool is a Python function you can decorate |
| Manual SDK: `run`, `step`, `maybe_fault`, `record_tool` | You cannot decorate the call, or you want to choose what is recorded |
| `agentcrash mcp-proxy` | The agent reaches its tools through a stdio MCP server |
| `agentcrash intercept` | The agent calls HTTP APIs with `httpx2` and runs as a Python child |

## MCP proxy

The proxy needs no change to your code. In the MCP client's settings, launch it
in place of the server and put the server command after `--`:

```bash
python -m agentcrash mcp-proxy --rules rules.yaml --trace-out traces/mcp.jsonl -- python my_server.py
```

`rules.yaml` names the faults and marks read-only tools:

```yaml
schema_version: rules/v1
faults:
  payments.charge: {kind: timeout_after_commit, occurrence: 1}
tools:
  - {name: payments.status, mutating: false}
```

- It records every `tools/call` and injects the faults in `--rules`. Without
  `--rules` it only records. Unless a fault fires, messages pass through
  unchanged.
- It writes each call to the trace before forwarding it. A call that never gets
  an answer, for example because the client gave up, is judged as `unknown`.
- On an injected timeout the client gets a tool result with `isError: true`, not
  an exception. Add `as: jsonrpc_error` to the fault to send JSON-RPC error
  -32001 instead, which MCP SDKs raise.
- It records calls sent in a batch or without an `id`, but injects no fault into
  them.
- It speaks stdio only. Streamable HTTP is not supported.
- Each start appends a run to the `--trace-out` file, so a client that restarts
  the server mid-task loses nothing. Delete the file before a new test.
- It launches the command you give it, with your permissions.
- Use `tool_succeeded:payments.charge` to check that the call worked.
  `required_step:payments.charge` only shows that it was attempted.
- The client may not activate your virtual environment. Give it the full path of
  the Python that has AgentCrash installed.

The [checkout example](examples/checkout/README.md) runs the proxy end to end.

## HTTP interceptor
`agentcrash intercept` runs a Python child with the interceptor installed. It
needs no change to the child's code:
```bash
python -m agentcrash intercept --rules rules.yaml --trace-out traces/http.jsonl -- python my_agent.py
```
A rules file can name tools and take the idempotency key from the JSON body:
```yaml
schema_version: rules/v1
faults:
  payments.charge: {kind: timeout_after_commit, occurrence: 1}
tools:
  - name: payments.charge
    match: {method: POST, host: pay.local, path: /v1/charges}
    key: {pointer: /body/order_id}
```
- The interceptor patches `httpx2` sync and async transports only. Install the
  optional extra: `pip install -e ".[http]"` from a source checkout.
- Without rules, a tool is `METHOD host/path-template`, the key is the
  `Idempotency-Key` header, and GET, HEAD and OPTIONS are read-only.
- Calls to model API hosts are `opaque_http` events. Their bodies are not read.
  Add hosts with `llm_hosts` in the rules.
- `Authorization`, `Proxy-Authorization` and `Cookie` headers are never recorded.
- `--trace-out` is overwritten each time the child starts.
- The launcher covers Python child processes only. It prepends a temporary
  `sitecustomize` and chain-imports an existing one.
## Judge a saved trace

`ac.trace(run_id)` returns a list of events. Write one JSON object per line to
`run.jsonl`, then run:

```bash
python -m agentcrash check --trace run.jsonl \
  --invariant "tool_succeeded:payments.charge" \
  --invariant "exactly_once:payments.charge,key=/inputs/order_id"
```

Exit code 0 is PASS, 1 is FAIL, 2 is a usage or config error, and 3 is a corrupt
trace or one a verifier cannot judge. `--format json`, `--report-out`,
`--verify-chain` and `--scan-pii` are also available. Quote ids that hold a
comma: PowerShell splits them otherwise.

| Invariant | Passes when |
|---|---|
| `tool_succeeded:<tool>` | At least one call of the tool succeeded |
| `exactly_once:<tool>[,key=<json-pointer>]` | Each operation on the tool committed exactly once |
| `duplicate_mutating_effect` | No two calls that may have committed share a tool and inputs |
| `fresh_write_only[:<tool>,...]` | Every write sent an expected version and saw no conflict |
| `no_lost_update` | Every injected rival update is still in the `--state` snapshot |
| `required_step:<name>` | The step or tool was attempted. It is not proof of success |

`exactly_once` groups the tool's calls by the value at `key`, which defaults to
`/inputs/idempotency_key`. A call without that value is grouped by its inputs,
and the evidence says so. A group fails when more than one call may have
committed (`ok` or `unknown`), or when none succeeded. Calls marked
`mutating=False` are skipped, and a tool that was never called passes: add
`tool_succeeded` if it must run. It exits 3 on a trace without SDK events.

`exactly_once` and `duplicate_mutating_effect` also exit 3 when redaction makes
repeated calls look alike, because the removed values may have differed. A tool
that takes an email address is the usual case: use `exactly_once` with a `key`
on a readable argument, and drop `duplicate_mutating_effect`.

`check` prints a warning, and lists it under `warnings` in the report, when an
armed fault never fired, no fault was injected at all, a run ended in an error,
or the trace holds more than one run. A warning does not change the verdict or
the exit code, so read them: a PASS without an injected fault tests nothing.

## What you get

| Part | What it does |
|---|---|
| SDK (`AgentCrash`) | `@ac.tool`, `run` / `step` / `record_tool` / `maybe_fault`; sync and async; no-op when `AGENTCRASH_DISABLED=1` |
| Fault injection | Seeded and reproducible; fires on a named boundary and call number. Kinds: `timeout_after_commit`, `timeout_before_commit`, `concurrent_update`, `poisoned_doc` |
| Traces | Versioned events, `prev_hash` chain, optional HMAC, secrets and PII redacted at write time |
| Invariants | Pure `(trace, state) -> Verdict`; built-ins `tool_succeeded:<tool>`, `exactly_once:<tool>`, `duplicate_mutating_effect`, `fresh_write_only:<tools>`, `no_lost_update`, `required_step:<step>`; register your own |
| MCP proxy | `agentcrash mcp-proxy`: record and fault a stdio MCP server's tool calls |
| `agentcrash check` | Judge a JSONL trace; JSON output, exit codes, `--plugin` for your invariants |
| Recovery policy | `policy/v1` YAML and RFC 7396 merge patches; a model may propose a patch if you opt in, and it is schema-checked |
| Control plane | `agentcrash serve`: `/v1` API, idempotent ingestion, Lab UI, bearer auth, retention |

## Known limitations

- A tool argument whose name contains `key` (other than `idempotency_key`) or
  `secret`, or ends in `password`, `passwd`, `token`, `authorization` or
  `cookie`, is masked in the trace, as are email addresses and card numbers in
  any value. Calls that differ only in such a value look identical, so
  `duplicate_mutating_effect` cannot judge them (exit 3). With a parameter named
  `key`, `put("order-1", "paid")` then `put("order-2", "paid")` is one example.
  Name it `record_id` or similar.
- `required_step:<name>` passes when the step or tool was only attempted, even if
  the tool never ran, for example under `timeout_before_commit`. Use
  `tool_succeeded:<tool>` for success.
- `exactly_once` sees operations only through the key or the inputs. A retry with
  a new idempotency key or a changed argument counts as a new operation and can
  pass, and so can a keyed call repeated without its key. Pick a `key` that names
  the intent, such as an order id.
- The status comes from exception types and class names. A failure after sending
  that has another name, such as aiohttp's `ServerDisconnectedError`, is
  recorded as `error`, so a retry after it can PASS.
- `@ac.tool` calls made in a plain thread or `run_in_executor` are not recorded,
  and the trace does not report them. Check `ac.unrecorded_calls`.
- An argument whose text form holds a memory address, such as an object with no
  `__repr__`, makes identical calls look different. A real duplicate can pass.
- MCP proxy: if the client kills the proxy, the trace has no `run_end`. Calls it
  had forwarded are still there.
- MCP proxy: on a call the server answers with `input_required`, faults other
  than `timeout_before_commit` do nothing.
- MCP proxy: faults are not injected into batch members or calls without an `id`.
- MCP proxy: every tool counts as mutating unless a rule says `mutating: false`.
- HTTP interceptor: only `httpx2` sync and async transports are patched, and
  only Python children launched by `agentcrash intercept` are covered. Other
  HTTP clients and non-Python processes are invisible to it.

## How it fits together

```mermaid
flowchart LR
    H[Your agent] -->|tool calls| SDK[AgentCrash SDK]
    F[Fault policy<br/>seeded] -.->|inject| SDK
    SDK --> T[Hash-chained trace<br/>+ state snapshot]
    SDK -.->|optional batch flush| S[Control plane<br/>agentcrash serve]
    T --> C[Invariants<br/>no model in the loop]
    C --> V[Verdict + evidence<br/>PASS / FAIL]
    V -.->|optional| P[Policy patch<br/>model may propose]
    P -.->|you apply and re-run| H
```

## Your own invariants

Save this as `my_agent/invariants.py`:

```python
from agentcrash.verifiers import Verdict, register_verifier


class NoRefundOverLimit:
    id = "no_refund_over_limit"

    def check(self, trace, state):
        big = [
            e["step"]
            for e in trace
            if e.get("tool") == "refund" and e.get("inputs", {}).get("amount", 0) > 500
        ]
        return Verdict(self.id, not big, f"refunds over limit at {big}" if big else "ok")


register_verifier(NoRefundOverLimit())
```

```bash
python -m agentcrash check --trace run.jsonl --plugin my_agent.invariants \
  --invariant no_refund_over_limit --format json --report-out verdict.json
```

## Install options

| You want | Command |
|---|---|
| SDK and `check` (released 0.4.0) | `pip install agentcrash-core` |
| Control-plane service | `pip install "agentcrash-core[server]"` |
| HTTP interception from source | `uv venv && uv pip install -e ".[http]"` |
| Source checkout with test tools | `uv venv && uv pip install -e ".[dev]"` |

No API key is needed, and the test suite runs offline.

On Windows with Smart App Control or WDAC, unsigned console-script launchers
(`agentcrash.exe`, and any other pip or uv installed `.exe`) may be blocked. Use
`python -m agentcrash ...`, which is equivalent.

Upgrading from 0.2? See [CHANGELOG.md](CHANGELOG.md) for the migration table.

## Configuration

| Variable | Effect |
|---|---|
| `AGENTCRASH_DISABLED=1` | Every SDK call becomes a no-op passthrough. `configure_faults` still refuses an unknown fault |
| `AGENTCRASH_API_TOKENS` | Comma-separated bearer tokens required on `/v1/*`; empty = loopback mode |
| `AGENTCRASH_LLM_BASE_URL` | Opt-in: send failing traces to an OpenAI-compatible `/chat/completions` endpoint for a candidate policy patch |
| `AGENTCRASH_LLM_API_KEY` | Bearer token for that call; sent as a header only, never traced |

`LLAMA_BASE_URL` / `LLAMA_API_KEY` still work as fallbacks.

## Develop

```bash
git clone https://github.com/SahilSatyam/AgentCrash.git && cd AgentCrash
uv venv && uv pip install -e ".[dev]"
pytest -q && ruff check . && black --check .
```

## Layout

- `src/agentcrash/`: `sdk`, `events`, `injector`, `mcp_proxy`, `rules`,
  `tracer`, `clock`, `invariants`, `verifiers`, `evaluate`, `policy`, `ledger`,
  `server`, `cli`, `scan_pii`, `lab/`, `schemas/`
- `examples/`: reference integrations (`checkout/`, `minimal_agent/`)
- `bench/`: overhead benchmark

## Read next

- [Setup guide](docs/setup.md)
- [Overview](docs/overview.md)
- [How AgentCrash compares](docs/comparison.md)
- [Overhead budget and measurement](docs/adlc/12-non-functional-requirements.md)
- [Product requirements](docs/PRD.md)
