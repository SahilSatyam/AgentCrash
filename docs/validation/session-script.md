# Validation gate: session script

For the moderator. The gate is [PRD section 6](../PRD.md#6-validation-gate): 5
developer sessions and 3 governance-reader conversations. Record each one with the
[recording template](recording-template.md).

## Rules for every session

- Ask for permission to take notes. Say you are testing the tool, not them.
- Do not record names, employers or their data. In anything committed, people are
  D1 to D5 and G1 to G3. Keep filled templates outside the repository.
- Do not ask for their trace files.
- Write their words as they say them. Keep your interpretation in a separate line.
- Do not explain, defend or sell the product until the questions are done.

## Developer session (about 45 minutes)

### Before the day

Send them:

> Please have Python 3.11+, git, and an agent of yours that runs, with at least
> one tool that changes something, pointed at a test or sandbox system. The
> session runs that tool more than once, so it must not touch real data.

Do not send the install guide in advance. Run the guide yourself once, on the
commit it pins, within a day of the first session.

### 1. Questions first (10 minutes)

Ask these before they see AgentCrash, so its list of faults does not shape the
answers.

1. What does your agent do, and which framework does it use?
2. Tell me about the last time it did something wrong around a tool call. What
   happened, and how did you find out?
3. What do you use today to catch that? Why that?
4. What would have to be true for a test to block your merge?

### 2. The task (25 minutes)

Check the tools are sandboxed. Then say:

> Here is the install guide. Using your own agent, get a verdict on what it does
> when a tool call times out. Please think aloud. I will mostly stay quiet.

- **Start the timer** when they open the guide.
- **Stop it** at the first `verdict=` line for a trace of their own agent. The
  guide's placeholder demo does not count, and neither does a verdict printed
  with `no fault was injected`.
- At 15 minutes, note where they are, and let them continue.
- If they are stuck for 5 minutes, give one hint and write it down.
- Stop at 25 minutes if there is still no verdict.

A verdict counts toward stop rule 1 when it comes within 15 minutes with no hint.
Change this definition only before the first session.

### 3. Reading the verdict (5 minutes)

1. In your own words, what does this result say?
2. What does it not tell you?
3. What would you do next?

### 4. Close (5 minutes)

1. Where did you stop or hesitate most?
2. Is there a failure you care about that this cannot produce or catch?
3. Would you run this again next week? For what?

## Governance conversation (about 30 minutes)

### 1. Their practice first (5 minutes)

1. When a team says an AI system was tested, what do you ask to see?
2. Tell me about evidence you accepted recently, and evidence you turned down.

### 2. The sample (15 minutes)

Give them the [sample summary](governance-summary-prototype.md) with this
sentence and nothing more:

> This is a mock-up of a report that does not exist yet, built from a real test
> run of a demo payment agent.

1. What was tested?
2. What was not tested?
3. What would you need before you relied on this?

Write down every question they ask. Each one is something the summary does not
answer on its own.

### 3. Provenance (5 minutes)

Then say:

> The plan is that the CI system running the test signs a record of this file's
> fingerprint, so you can later check that the file came out of that pipeline run
> unchanged. It does not say the test was a good one.

1. Does that answer your question about where this came from? What is left over?

### 4. Close (5 minutes)

1. Would you rely on this as supporting evidence? Yes, no, or only if what?

Stop rule 3 needs a plain answer to this one. If they hedge, record the hedge and
ask what would turn it into a yes.

## After the sessions

A theme counts when 3 or more participants raise it independently. Report counts,
not percentages.

| Stop rule | It fires when | Effect |
|---|---|---|
| 1 | Fewer than 3 developers reach a verdict in 15 minutes | Fix integration friction before adding anything |
| 2 | Fewer than 3 developers report the same pain on failure types | The fault and invariant list stays as is |
| 3 | No governance reader would rely on the output | Freeze evidence work at FR-EVD-1 to FR-EVD-3 |
| 4 | No one can be recruited by the deadline | Ship 0.5.0 as is and log that the gate did not run |

| Hypothesis | Look in |
|---|---|
| H1: wrapping friction, not lack of fault kinds, is the main adoption barrier | Task timing and stops; developer close, question 2 |
| H2: write-integrity failures are the most common incident class | Developer questions first, question 2 |
| H3: developers prefer a deterministic verdict to an LLM-judged score in CI | Developer questions first, questions 3 and 4 |
| H4: a governance reader can use a re-checkable bundle with a CI attestation | Governance sample, provenance and close |

Mark each one confirmed, killed or unknown. "Unknown" is a normal result with
this many people.
