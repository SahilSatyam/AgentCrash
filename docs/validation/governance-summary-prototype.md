# PROTOTYPE: test evidence summary

**This is a mock-up.** `agentcrash bundle` and `agentcrash verify` do not exist
yet. The layout and the claim wording are drafts. The results come from a real
run of a demo payment agent against a fake backend; the trace is in
[sample-trace.jsonl](sample-trace.jsonl).

---

**Bundle digest:** none (bundles are not built yet)

**Produced with:** agentcrash-core unreleased build (reports 0.4.0), Python 3.12.10

**Agent under test:** project `checkout`, workflow `checkout`

**Environment:** not recorded in the trace

## Failures injected

| Failure | On | What happened |
|---|---|---|
| `timeout_after_commit`: the call takes effect, then the agent is told it timed out | `payments.charge`, first call | Injected |
| `timeout_after_commit` | `payments.refund`, first call | Never injected: no call was made |

## Integrity

| Run | Events | Hash chain | Head hash |
|---|---|---|---|
| `run_ca3a13bf49fb` | 7 | intact | `ca14d825d035b16672dc52da1e0eee59a2d47520cabe684e2ea32643b123a600` |

## Checks re-run from the stored trace

| Check | Result | Evidence |
|---|---|---|
| `exactly_once:payments.charge,key=/inputs/order_id` | PASS | 1 operation(s) each committed exactly once |
| `duplicate_mutating_effect` | PASS | no duplicate mutating tool effects |
| `required_step:charge` | PASS | step 'charge' present (4 event(s)) |

## Verdict: PASS (3 checks on 1 recorded run)

## Proven on this trace

- `exactly_once`: for each key seen on the tool's recorded calls, exactly one
  call committed.
- `duplicate_mutating_effect`: no two calls to the same tool that may have
  committed carry identical recorded inputs.
- `required_step:charge`: at least one recorded event carries step `charge`.

## Not proven

- `exactly_once`: that keys were assigned one per user intent, or that the remote
  side deduplicated.
- `duplicate_mutating_effect`: that retries with different inputs, such as a new
  idempotency key per attempt, were not duplicates of one intent.
- `required_step:charge`: that the step succeeded or did its work.

## Declared but never exercised

| Tool | Declared in |
|---|---|
| `payments.refund` | the run's declared tool list; a fault rule |

This list covers declared tools only. AgentCrash cannot detect a tool that was
never wrapped and never declared.

This is test evidence, not a compliance certification. The host controls what is
recorded.
