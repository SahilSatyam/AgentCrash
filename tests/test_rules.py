"""``rules/v1`` loading: YAML or JSON in, ``RulesError`` for every problem."""

import json

import pytest
import yaml

from agentcrash import AgentCrash, WorkflowConfig
from agentcrash.rules import RulesError, load_rules

FULL = {
    "schema_version": "rules/v1",
    "seed": 42,
    "declared_tools": ["payments.charge", "payments.status"],
    "faults": {
        "payments.charge": {"kind": "timeout_after_commit", "occurrence": 1, "as": "jsonrpc_error"},
        "store.read": {"kind": "concurrent_update", "key": "order-1", "updates": {"s": "x"}},
        "docs.fetch": {"kind": "poisoned_doc", "occurrence": "all", "as": "tool_error"},
    },
    "tools": [
        {
            "match": {"method": "POST", "host": "pay.local", "path": "/v1/charges"},
            "name": "payments.charge",
            "key": {"pointer": "/body/order_id"},
            "mutating": True,
        },
        {"name": "payments.status", "key": {"header": "Idempotency-Key"}, "mutating": False},
        {"name": "plain"},
    ],
    "llm_hosts": ["api.example-llm.com"],
}


def _write(tmp_path, content, name="rules.yaml"):
    path = tmp_path / name
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        text = content if isinstance(content, str) else yaml.safe_dump(content)
        path.write_text(text, encoding="utf-8")
    return path


def _with(**changes):
    return {**FULL, **changes}


def _fault(entry):
    return _with(faults={"t": entry})


def _tool(**entry):
    return _with(tools=[{"name": "t", **entry}])


@pytest.mark.parametrize(
    "name,text",
    [
        ("rules.yaml", yaml.safe_dump(FULL)),
        ("rules.yml", yaml.safe_dump(FULL)),
        ("rules.json", json.dumps(FULL, indent="\t")),  # tab indents are not valid YAML
        ("rules.JSON", json.dumps(FULL)),
        ("rules.conf", json.dumps(FULL)),
        ("bom.yaml", "\ufeff" + yaml.safe_dump(FULL)),
        ("bom.json", "\ufeff" + json.dumps(FULL)),
    ],
)
def test_yaml_and_json_load_as_written(tmp_path, name, text):
    path = _write(tmp_path, text, name)
    assert load_rules(path) == FULL
    assert load_rules(str(path)) == FULL


def test_only_the_schema_version_is_required(tmp_path):
    assert load_rules(_write(tmp_path, "schema_version: rules/v1\n")) == {
        "schema_version": "rules/v1"
    }


def test_loaded_faults_arm_the_sdk(tmp_path):
    rules = load_rules(_write(tmp_path, FULL))
    ac = AgentCrash(WorkflowConfig(project="p", fault_injection=True, seed=rules["seed"]))
    ac.configure_faults(rules["faults"])
    with ac.run("wf") as run:
        fault = run.maybe_fault("payments.charge")
    assert fault["kind"] == "timeout_after_commit" and fault["as"] == "jsonrpc_error"


@pytest.mark.parametrize("key", [{"pointer": "/a~0b/~1c/0"}, {"pointer": "/"}, {"header": "X-Id"}])
def test_key_pointer_and_header_forms(tmp_path, key):
    assert load_rules(_write(tmp_path, _tool(key=key)))["tools"][0]["key"] == key


@pytest.mark.parametrize(
    "key",
    [
        {},
        {"pointer": "/a", "header": "X-Id"},
        {"pointer": ""},
        {"pointer": "body.order_id"},
        {"pointer": "#/body"},
        {"pointer": "/a~2b"},
        {"pointer": "/a~"},
        {"pointer": 1},
        {"header": ""},
        {"jsonpath": "$.a"},
        "/body/order_id",
    ],
)
def test_bad_keys_are_rejected(tmp_path, key):
    with pytest.raises(RulesError, match="tools/0/key"):
        load_rules(_write(tmp_path, _tool(key=key)))


@pytest.mark.parametrize(
    "data",
    [
        {k: v for k, v in FULL.items() if k != "schema_version"},
        _with(schema_version="rules/v9"),
        _with(seeed=1),
        _with(seed="42"),
        _with(seed=True),
        _with(declared_tools="payments.charge"),
        _with(declared_tools=[1]),
        _with(llm_hosts=[None]),
        _with(faults=["payments.charge"]),
        _with(faults={1: {"kind": "timeout_after_commit"}}),
        _fault("timeout_after_commit"),
        _fault({"occurrence": 1}),
        _fault({"kind": "alien_fault"}),
        _fault({"kind": 3}),
        _fault({"kind": "timeout_after_commit", "occurence": 2}),
        _fault({"kind": "timeout_after_commit", 1: "x", "y": 2}),
        _fault({"kind": "timeout_after_commit", "occurrence": "first"}),
        _fault({"kind": "timeout_after_commit", "occurrence": 0}),
        _fault({"kind": "timeout_after_commit", "as": "http_error"}),
        _fault({"kind": "concurrent_update", "key": "order-1"}),
        _with(tools={"name": "t"}),
        _with(tools=[{"mutating": True}]),
        _tool(name=""),
        _tool(mutating="yes"),
        _tool(timeout=1),
        _tool(match={"method": "GET", "host": "h"}),
        _tool(match={"method": "GET", "host": "h", "path": "/", "query": "a"}),
    ],
)
def test_schema_and_catalog_violations_are_rejected(tmp_path, data):
    with pytest.raises(RulesError):
        load_rules(_write(tmp_path, data))


@pytest.mark.parametrize(
    "name,content",
    [
        ("empty.yaml", ""),
        ("list.yaml", "- a\n- b\n"),
        ("scalar.json", "3"),
        ("broken.yaml", "schema_version: [rules/v1\n"),
        ("broken.json", '{"schema_version": "rules/v1",}'),
        ("date.yaml", "schema_version: rules/v1\nseed: 2026-13-45\n"),
        ("tag.yaml", "!!python/object/apply:os.getcwd []\n"),
        ("latin1.yaml", b"schema_version: rules/v1 # \xff\n"),
    ],
)
def test_unreadable_content_is_rejected(tmp_path, name, content):
    with pytest.raises(RulesError):
        load_rules(_write(tmp_path, content, name))


def test_missing_file_and_directory_are_rejected(tmp_path):
    assert issubclass(RulesError, ValueError)
    for path in (tmp_path / "absent.yaml", tmp_path):
        with pytest.raises(RulesError, match="cannot read rules"):
            load_rules(path)


def test_errors_name_the_offending_entry(tmp_path):
    with pytest.raises(RulesError, match="fault for 't'.*alien_fault"):
        load_rules(_write(tmp_path, _fault({"kind": "alien_fault"})))
