# AgentCrash reference integrations

Sample hosts prove the framework is reusable. Each owns its workflow;
AgentCrash only observes and injects faults at the boundaries you name.

## Install

```bash
pip install agentcrash-core            # core: SDK + control plane client
pip install "agentcrash-core[server]"  # control-plane service extras
```

`@ac.tool` is newer than the 0.4.0 release. To use it, install from this
repository with `pip install -e .`.

## Minimal counter agent (`minimal_agent/app.py`)

Stdlib + `agentcrash` only (enforced by `tests/test_second_app.py`). From the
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

What the decorator does:

- It records each call in the open run, inside the open step or else a step
  named after the tool. Arguments are recorded by parameter name, without
  `self` or `cls`.
- Outside a run the tool runs unrecorded and `ac.unrecorded_calls` goes up. A
  new `threading.Thread` does not inherit the run.
- `timeout_after_commit` calls the function, then raises `InjectedTimeout`.
  `timeout_before_commit` raises it without calling the function.
- `poisoned_doc` and `concurrent_update` change the value the caller receives.
- `mutating=False` marks a read-only tool, which `duplicate_mutating_effect`
  skips. `untrusted_output=True` marks the output as untrusted.
- Async functions work the same way.

To record by hand, use `run.step`, `run.maybe_fault` and `step.record_tool`.
Judge either trace with invariants.

## Auth

Set `AGENTCRASH_API_TOKENS` (comma-separated) on the control plane to
require credentials on every `/v1/*` API call; pass the same value as
`api_key` in `WorkflowConfig` (sent as an `Authorization` header).
Unset means loopback mode: all local traffic accepted. Lab static
assets stay public either way.
