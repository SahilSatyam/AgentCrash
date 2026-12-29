# Validation gate record

**Outcome: the gate did not run.** The owner had no developers or governance
readers to recruit and chose to finish 0.5.0 first. PRD section 6, stop rule 4,
allows this: ship 0.5.0 as specified and record that the gate did not run.

## What this means

| Hypothesis | State |
|---|---|
| H1: wrapping friction, not lack of fault kinds, is the main adoption barrier | Unknown |
| H2: write-integrity failures are the most common incident class | Unknown |
| H3: developers prefer a deterministic verdict to an LLM-judged score in CI | Unknown |
| H4: a governance reader can use a re-checkable bundle with a CI attestation | Unknown |

No stop rule was applied, because no session took place. The V2 and V3 scope
follows the PRD unchanged.

## What stood in for it

Neither of these is user research. They find defects, not demand.

- Rehearsals by simulated developers before V2, whose false and silent verdicts
  were fixed in `fbf92e8`.
- Two runs on real agent stacks with a real model: [DSPy over
  MCP](integration-logs/dspy-airline.md) and [LangChain over
  HTTP](integration-logs/langchain-requests.md).

## If people become available

The [session script](validation/session-script.md), [install
guide](validation/install-guide.md) and [recording
template](validation/recording-template.md) are ready. Re-check the install
guide against the released version first. Even one developer's session would say
more about H1 than anything above.
