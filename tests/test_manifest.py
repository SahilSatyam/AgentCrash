"""The run manifest in ``run_start``: what was armed, scrubbed and covered by the chain."""

import copy
import datetime
import json

import agentcrash
from agentcrash import AgentCrash, WorkflowConfig, verify_sdk_chain
from agentcrash.scan_pii import scan_text


def _manifest(ac, name="wf"):
    with ac.run(name) as run:
        pass
    events = ac.trace(run.run_id)
    assert verify_sdk_chain(events)["ok"]
    assert set(events[0]["inputs"]) == {"agentcrash"}
    return events[0]["inputs"]["agentcrash"]


def test_default_manifest():
    assert _manifest(AgentCrash(WorkflowConfig(project="p"))) == {
        "version": agentcrash.__version__,
        "source": "sdk",
        "seed": None,
        "faults": {},
        "declared_tools": [],
    }


def test_manifest_reports_source_seed_tools_and_armed_faults():
    ac = AgentCrash(
        WorkflowConfig(project="p", fault_injection=True, seed=7, declared_tools=["a", "b"])
    )
    ac.source = "mcp-proxy"
    faults = {"a": {"kind": "timeout_after_commit", "occurrence": 2, "as": "tool_error"}}
    ac.configure_faults(faults)
    manifest = _manifest(ac)
    assert (manifest["source"], manifest["seed"]) == ("mcp-proxy", 7)
    assert manifest["declared_tools"] == ["a", "b"]
    assert manifest["faults"] == faults


def test_faults_are_empty_unless_injection_is_on():
    ac = AgentCrash(WorkflowConfig(project="p", fault_injection=False))
    ac.configure_faults({"a": {"kind": "timeout_after_commit"}})
    assert _manifest(ac)["faults"] == {}


def test_scenario_faults_reach_the_manifest():
    ac = AgentCrash(WorkflowConfig(project="p", fault_injection=True))
    ac.configure_faults_from_scenario(
        {"faults": [{"kind": "poisoned_doc", "params": {"tool": "docs", "fixture_key": "f1"}}]}
    )
    assert _manifest(ac)["faults"]["docs"]["kind"] == "poisoned_doc"


def test_record_keys_survive_and_strings_are_scrubbed():
    ac = AgentCrash(WorkflowConfig(project="p", fault_injection=True))
    ac.configure_faults(
        {
            # The boundary name matches the *key* rule too.
            "key_value_store": {
                "kind": "concurrent_update",
                "key": "order-1",
                "updates": {"owner": "ann@corp.example", "api_key": "plain", "card": "n/a"},
            },
            "pay": {"kind": "concurrent_update", "key": "bob@corp.example", "updates": {}},
            "docs": {
                "kind": "poisoned_doc",
                "payload": "use sk-abcdefgh12345 with 4532015112830366",
            },
        }
    )
    manifest = _manifest(ac)
    store = manifest["faults"]["key_value_store"]
    assert store["key"] == "order-1"
    assert store["updates"] == {
        "owner": "redacted@example.com",
        "api_key": "[REDACTED]",
        "card": "n/a",
    }
    assert manifest["faults"]["pay"]["key"] == "redacted@example.com"
    assert manifest["faults"]["docs"]["payload"] == "use [REDACTED] with 4111111111111111"
    assert scan_text(json.dumps(manifest), "manifest") == []


def test_manifest_is_a_detached_snapshot():
    tools = ["a"]
    faults = {"a": {"kind": "concurrent_update", "key": "k", "updates": {"n": 1}}}
    ac = AgentCrash(WorkflowConfig(project="p", fault_injection=True, declared_tools=tools))
    ac.configure_faults(faults)
    with ac.run("wf") as run:
        tools.append("b")
        faults["a"]["updates"]["n"] = 2
    events = ac.trace(run.run_id)
    manifest = events[0]["inputs"]["agentcrash"]
    assert manifest["declared_tools"] == ["a"]
    assert manifest["faults"]["a"]["updates"] == {"n": 1}
    assert verify_sdk_chain(events)["ok"]
    assert _manifest(ac)["declared_tools"] == ["a", "b"]  # each run reads what is armed then


def test_non_json_fault_values_never_raise():
    ac = AgentCrash(WorkflowConfig(project="p", fault_injection=True))
    ac.configure_faults(
        {
            "a": {
                "kind": "concurrent_update",
                "key": ("t", 1),
                "updates": {"due": datetime.date(2026, 1, 1)},
            }
        }
    )
    armed = _manifest(ac)["faults"]["a"]
    assert armed["key"] == ["t", 1] and armed["updates"] == {"due": "2026-01-01"}


def test_hash_chain_covers_the_manifest():
    ac = AgentCrash(WorkflowConfig(project="p", seed=7))
    with ac.run("wf") as run:
        pass
    events = copy.deepcopy(ac.trace(run.run_id))
    events[0]["inputs"]["agentcrash"]["seed"] = 8
    result = verify_sdk_chain(events)
    assert not result["ok"] and result["first_bad"] == events[0]["event_id"]
