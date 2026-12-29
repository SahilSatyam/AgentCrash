# Sample: test evidence summary

This is what `agentcrash verify` prints for a bundle of a real run of a demo
payment agent against a fake backend. The trace is
[sample-trace.jsonl](sample-trace.jsonl). To produce it, from the repository root:

```bash
python -m agentcrash check --trace docs/validation/sample-trace.jsonl --verify-chain --invariant "exactly_once:payments.charge,key=/inputs/order_id" --invariant duplicate_mutating_effect --invariant required_step:charge --report-out report.json
python -m agentcrash bundle --trace docs/validation/sample-trace.jsonl --report report.json --out evidence.zip
python -m agentcrash verify evidence.zip
```

Your bundle digest and the versions on the "Bundled with" line will differ.

```text
AgentCrash evidence summary
Bundle sha256: 4bdb83a55a79bbb92d72d8beea0f7311987f5d91ed74df84e212bf471301047e
Bundled with: agentcrash-core 0.5.0, jsonschema 4.26.0, python 3.12.10, pyyaml 6.0.3

Agent under test
  run run_ca3a13bf49fb: project checkout, workflow checkout, recorded by sdk, seed 42

Failures injected
  - payments.charge: timeout_after_commit, fired 1 time(s)
  - payments.refund: armed in run run_ca3a13bf49fb but never fired

Integrity
  run run_ca3a13bf49fb: 7 event(s), hash chain ok, signature not checked (no signing key), head ca14d825d035b166

Invariants, run again from the stored trace
  [PASS] exactly_once:payments.charge,key=/inputs/order_id: 1 operation(s) each committed exactly once
  [PASS] duplicate_mutating_effect: no duplicate mutating tool effects
  [PASS] required_step:charge: step 'charge' present (4 event(s))

Verdict: PASS

Proven on this trace
  - For each operation seen on the recorded calls of 'payments.charge', exactly one call committed. (exactly_once:payments.charge,key=/inputs/order_id)
  - No two calls to the same tool that may have committed carry identical recorded inputs, apart from a repeat delivery answered the same way under an idempotency key. (duplicate_mutating_effect)
  - At least one recorded event carries step 'charge'. (required_step:charge)

Not proven
  - exactly_once:payments.charge,key=/inputs/order_id: That keys were assigned one per user intent, or that the remote side deduplicated a repeat it answered the same way.
  - duplicate_mutating_effect: That retries with different inputs, such as a new idempotency key per attempt, were not duplicates of one intent.
  - required_step:charge: That the step succeeded or did its work.

Warnings
  - no fault was injected on 'payments.refund': no call matched it

Declared but never exercised
  - payments.refund (declared by: armed fault, the run's declared tool list)
This list covers declared tools only. AgentCrash cannot detect a tool that was never wrapped and never declared.

This is test evidence, not a compliance certification. The host controls what is recorded.
```
