# AgentCrash examples

Sample hosts and CI recipes. Each host owns its workflow; AgentCrash only
observes and injects faults at the boundaries you name.

| Example | What it shows |
|---|---|
| [`checkout/`](checkout/README.md) | A charge that times out after it commits. Naive FAIL, fixed PASS, through `@ac.tool` or the MCP proxy |
| [`odrl_conversion/`](odrl_conversion/README.md) | Turn a usage policy into ODRL and publish it, with a poisoned document and a timeout. Host invariants load with `--plugin` |
| [`minimal_agent/app.py`](minimal_agent/app.py) | The smallest host: stdlib and `agentcrash` only |
| [`ci/github-actions.yml`](ci/github-actions.yml) | Fail a pull request on a new or regressed invariant, with JUnit output |
| [`ci/attest-bundle.yml`](ci/attest-bundle.yml) | Bundle the evidence and attest its digest |

## Install

```bash
pip install agentcrash-core            # core: SDK and CLI
pip install "agentcrash-core[server]"  # control-plane service extras
```

## Minimal counter agent (`minimal_agent/app.py`)

Stdlib and `agentcrash` only (enforced by `tests/test_second_app.py`). From the
repository root:

```python
from examples.minimal_agent.app import count_twice

count_twice({})  # {"state": {"n": 2}, "run_id": "run_..."}
```

Each call is one run. The example arms `timeout_after_commit` on the first
`counter.increment`: the increment commits and the caller gets a timeout. The
host reads the counter before retrying, so `n` ends at 2.
`AGENTCRASH_DISABLED=1` restores plain behavior.

## Writing your own host

Decorate each tool with `@ac.tool`:

```python
from agentcrash import AgentCrash, WorkflowConfig

ac = AgentCrash(WorkflowConfig(project="my-workflow", fault_injection=True))
ac.configure_faults({"payments.charge": {"kind": "timeout_after_commit", "occurrence": 1}})


@ac.tool("payments.charge")
def charge(order_id: str) -> dict:
    return {"ok": True}  # your real call


with ac.run(name="my-run") as run:
    try:
        charge("o-1")
    except TimeoutError:  # InjectedTimeout is a TimeoutError
        ...  # your recovery logic; AgentCrash never orchestrates it
```

The [README](../README.md#what-actool-does) says what each fault does to the
call. To record by hand, use `run.step`, `run.maybe_fault` and
`step.record_tool`. Judge either trace with invariants.

## Control-plane auth

Set `AGENTCRASH_API_TOKENS` (comma-separated) on the control plane to require
credentials on every `/v1/*` API call. Pass the same value as `api_key` in
`WorkflowConfig`, which sends it as an `Authorization` header. Unset means
loopback mode: all local traffic is accepted. Lab static assets stay public
either way.
