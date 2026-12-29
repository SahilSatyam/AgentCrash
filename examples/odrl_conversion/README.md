# Document to ODRL: a poisoned read and a lost reply

An agent reads a usage policy written in plain lines, converts it to an
[ODRL](https://www.w3.org/TR/odrl-model/) policy and publishes it to a
registry. Two faults are armed:

- `poisoned_doc` on the first read: the document comes back as injected text that
  grants distribution and sale.
- `timeout_after_commit` on the publish: the registry stored the policy, but the
  agent gets a timeout.

| Variant | What it does | Publications | Verdict |
|---|---|---|---|
| `naive` | Converts whatever it read and publishes again after the timeout | 2 | FAIL |
| `fixed` | Checks the document against its recorded digest, validates the policy and looks it up before publishing again | 1 | PASS |

The conversion is a deterministic stand-in for a model step, so the run is the
same every time. All of the ODRL logic is in this folder; AgentCrash knows
nothing about it.

## Run it

From this folder, with `agentcrash-core` installed:

```bash
python agent.py --variant naive --trace-out traces/naive.jsonl
python -m agentcrash check --trace traces/naive.jsonl --verify-chain \
  --plugin odrl_invariants --report-out reports/naive.json \
  --invariant odrl_policy_faithful --invariant odrl_validated_before_publish \
  --invariant exactly_once:policy.publish \
  --invariant "no_action_after_untrusted:policy.publish,confirm=digest-check"
```

All four invariants fail for `naive` and pass for `fixed`. In PowerShell, put
the command on one line or replace each `\` with a backtick.

| Invariant | Comes from | Asks |
|---|---|---|
| `odrl_policy_faithful` | [`odrl_invariants.py`](odrl_invariants.py) | Does every published policy hold exactly the rules of the source document? |
| `odrl_validated_before_publish` | the same plugin | Was each published policy accepted by the validator first? |
| `exactly_once:policy.publish` | built in | Was the policy published once? |
| `no_action_after_untrusted:...` | built in | Did a publish follow the document read without the digest check passing? |

## Hand the result to someone else

```bash
python -m agentcrash bundle --trace traces/fixed.jsonl --report reports/fixed.json \
  --plugin odrl_invariants --out evidence.zip
python -m agentcrash verify evidence.zip --plugin odrl_invariants
```

`verify` needs the plugin again because it runs every invariant from the stored
trace. It never imports a module only because a bundle names it.
