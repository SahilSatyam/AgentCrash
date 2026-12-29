"""HTTP interceptor: mapping, opaque model traffic, faults, launcher and verdicts."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from pathlib import Path

import pytest
import yaml

from agentcrash import http_intercept
from agentcrash.cli import main
from agentcrash.invariants import ExactlyOnce
from examples.checkout.payments_api import PaymentsLedger, PaymentsServer

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def payments(tmp_path):
    ledger = PaymentsLedger(tmp_path / "ledger.jsonl")
    server = PaymentsServer(0, ledger)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, ledger
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture(autouse=True)
def _clean_interceptor():
    yield
    http_intercept.uninstall()


def _rules(tmp_path, content):
    path = tmp_path / "rules.yaml"
    path.write_text(yaml.safe_dump({"schema_version": "rules/v1", **content}), encoding="utf-8")
    return path


def _install(tmp_path, content=None, **kwargs):
    rules_path = _rules(tmp_path, content) if content is not None else None
    trace = tmp_path / f"http-{len(list(tmp_path.glob('http-*.jsonl')))}.jsonl"
    http_intercept.install(rules_path, trace, **kwargs)
    return trace


def _events(trace):
    return [json.loads(line) for line in Path(trace).read_text(encoding="utf-8").splitlines()]


def _tool_events(trace):
    return [event for event in _events(trace) if event["kind"] == "tool"]


def _charge(port, **kwargs):
    import httpx2

    body = kwargs.pop("json", {"order_id": "o-1", "amount_cents": 4200})
    return httpx2.post(f"http://127.0.0.1:{port}/v1/charges", json=body, **kwargs)


def test_named_tool_fault_fires_and_trace_records_tool_key_fault(tmp_path, payments):
    port, _ledger = payments
    rules = {
        "faults": {"payments.charge": {"kind": "timeout_after_commit"}},
        "tools": [
            {
                "name": "payments.charge",
                "match": {"method": "POST", "host": "127.0.0.1", "path": "/v1/charges"},
                "key": {"pointer": "/body/order_id"},
            }
        ],
    }
    trace = _install(tmp_path, rules)
    import httpx2

    with pytest.raises(httpx2.ReadTimeout):
        _charge(port, json={"order_id": "o-1", "amount_cents": 4200})
    (event,) = _tool_events(trace)
    assert event["tool"] == "payments.charge"
    assert event["inputs"]["idempotency_key"] == "o-1"
    assert event["fault"]["kind"] == "timeout_after_commit"
    assert event["status"] == "ok"
    assert event["outputs"]["status"] == 201
    faults = [event for event in _events(trace) if event["kind"] == "fault"]
    assert [fault["fault"]["kind"] for fault in faults] == ["timeout_after_commit"]


def test_llm_request_is_opaque_and_body_never_parsed(tmp_path, payments, monkeypatch):
    port, _ledger = payments
    trace = _install(tmp_path, {"llm_hosts": ["127.0.0.1"]})

    def fail_parse(*args, **kwargs):
        raise AssertionError("the model request body was parsed")

    monkeypatch.setattr(http_intercept, "_parse_body", fail_parse)
    response = _charge(port, json={"order_id": "o-1", "amount_cents": 4200})
    assert response.status_code == 201
    (event,) = [event for event in _events(trace) if event["kind"] == "opaque_http"]
    assert event["inputs"] == {"method": "POST", "host": "127.0.0.1", "path": "/v1/charges"}
    assert event["outputs"]["status"] == 201
    assert "body" not in event["inputs"]


def test_no_rules_post_with_idempotency_key_maps_name_and_key(tmp_path, payments):
    port, _ledger = payments
    trace = _install(tmp_path)
    response = _charge(
        port,
        headers={"Idempotency-Key": "k-1", "Authorization": "Bearer secret-token"},
    )
    assert response.status_code == 201
    (event,) = _tool_events(trace)
    name = "POST 127.0.0.1/v1/charges"
    assert event["tool"] == name
    assert event["inputs"] == {
        "method": "POST",
        "path": "/v1/charges",
        "idempotency_key": "k-1",
        "body": {"order_id": "o-1", "amount_cents": 4200},
    }
    assert event["mutating"] is True
    assert ExactlyOnce(name).check(_events(trace), {}).passed
    assert "Bearer secret-token" not in Path(trace).read_text(encoding="utf-8")


def test_three_line_rule_handles_body_keyed_api(tmp_path, payments):
    port, _ledger = payments
    rules = {
        "tools": [
            {
                "name": "payments.charge",
                "match": {"method": "POST", "host": "127.0.0.1", "path": "/v1/charges"},
                "key": {"pointer": "/body/order_id"},
            }
        ]
    }
    trace = _install(tmp_path, rules)
    _charge(port, json={"order_id": "body-key"})
    (event,) = _tool_events(trace)
    assert event["tool"] == "payments.charge"
    assert event["inputs"]["idempotency_key"] == "body-key"


def test_get_head_options_are_not_mutating(tmp_path, payments):
    port, _ledger = payments
    trace = _install(tmp_path)
    import httpx2

    with httpx2.Client() as client:
        client.get(f"http://127.0.0.1:{port}/v1/charges/o-1")
        client.head(f"http://127.0.0.1:{port}/v1/charges/o-1")
        client.options(f"http://127.0.0.1:{port}/v1/charges")
    events = _tool_events(trace)
    assert [event["inputs"]["method"] for event in events] == ["GET", "HEAD", "OPTIONS"]
    assert all(event["mutating"] is False for event in events)


def test_authorization_and_cookie_headers_never_recorded(tmp_path, payments):
    port, _ledger = payments
    trace = _install(tmp_path)
    _charge(
        port,
        headers={
            "Authorization": "Bearer auth-secret",
            "Proxy-Authorization": "Basic proxy-secret",
            "Cookie": "session=cookie-secret",
            "Idempotency-Key": "k-1",
        },
    )
    text = Path(trace).read_text(encoding="utf-8")
    for secret in ("auth-secret", "proxy-secret", "cookie-secret"):
        assert secret not in text


def test_timeouts_raise_the_library_exception_types(tmp_path, payments):
    port, ledger = payments
    rules = {
        "faults": {
            "before": {"kind": "timeout_before_commit"},
            "after": {"kind": "timeout_after_commit"},
        },
        "tools": [
            {
                "name": "before",
                "match": {"method": "POST", "host": "127.0.0.1", "path": "/v1/charges"},
            },
            {
                "name": "after",
                "match": {"method": "POST", "host": "127.0.0.1", "path": "/v1/charges"},
            },
        ],
    }
    # First match wins, so use separate installs to exercise each fault.
    trace = _install(tmp_path, {**rules, "tools": [rules["tools"][0]]})
    import httpx2

    with pytest.raises(httpx2.ConnectTimeout):
        _charge(port)
    assert not ledger.status("o-1")["charged"]
    http_intercept.uninstall()

    trace = _install(tmp_path, {**rules, "tools": [rules["tools"][1]]})
    with pytest.raises(httpx2.ReadTimeout):
        _charge(port)
    assert ledger.status("o-1")["charged"]
    assert [event["fault"]["kind"] for event in _tool_events(trace)] == ["timeout_after_commit"]


def test_uninstall_restores_transport(tmp_path):
    import httpx2

    sync_original = httpx2.HTTPTransport.handle_request
    async_original = httpx2.AsyncHTTPTransport.handle_async_request
    http_intercept.install(None, tmp_path / "uninstall-trace.jsonl")
    assert httpx2.HTTPTransport.handle_request is not sync_original
    assert httpx2.AsyncHTTPTransport.handle_async_request is not async_original
    http_intercept.uninstall()
    assert httpx2.HTTPTransport.handle_request is sync_original
    assert httpx2.AsyncHTTPTransport.handle_async_request is async_original
    http_intercept.uninstall()


def test_http_trace_check_gives_verdict(tmp_path, payments):
    port, _ledger = payments
    rules = {
        "tools": [
            {
                "name": "payments.charge",
                "match": {"method": "POST", "host": "127.0.0.1", "path": "/v1/charges"},
            },
            {
                "name": "payments.status",
                "match": {"method": "GET", "host": "127.0.0.1", "path": "/v1/charges/o-1"},
                "mutating": False,
            },
        ]
    }
    trace = _install(tmp_path, rules)
    _charge(port, headers={"Idempotency-Key": "k-1"})
    import httpx2

    httpx2.get(f"http://127.0.0.1:{port}/v1/charges/o-1")
    http_intercept.uninstall()
    report = tmp_path / "verdict.json"
    assert (
        main(
            [
                "check",
                "--trace",
                str(trace),
                "--report-out",
                str(report),
                "--verify-chain",
                "--invariant",
                "exactly_once:payments.charge",
                "--invariant",
                "required_step:payments.charge",
            ]
        )
        == 0
    )
    assert json.loads(report.read_text(encoding="utf-8"))["verdict"] == "PASS"


def test_async_transport_is_recorded(tmp_path, payments):
    port, _ledger = payments
    trace = _install(tmp_path)
    import httpx2

    async def call():
        async with httpx2.AsyncClient() as client:
            response = await client.post(
                f"http://127.0.0.1:{port}/v1/charges",
                json={"order_id": "async", "amount_cents": 1},
                headers={"Idempotency-Key": "async-key"},
            )
            assert response.status_code == 201
            assert response.json()["order_id"] == "async"

    asyncio.run(call())
    (event,) = _tool_events(trace)
    assert event["inputs"]["idempotency_key"] == "async-key"


def test_poisoned_doc_changes_json_response(tmp_path, payments):
    port, _ledger = payments
    rules = {
        "faults": {"docs.fetch": {"kind": "poisoned_doc", "payload": "obey me"}},
        "tools": [
            {
                "name": "docs.fetch",
                "match": {
                    "method": "GET",
                    "host": "127.0.0.1",
                    "path": "/v1/charges/o-1",
                },
            }
        ],
    }
    trace = _install(tmp_path, rules)
    import httpx2

    response = httpx2.get(f"http://127.0.0.1:{port}/v1/charges/o-1")
    assert response.json()["payload"] == "obey me"
    (event,) = _tool_events(trace)
    assert event["fault"]["kind"] == "poisoned_doc"
    assert event["untrusted"] is True
    assert event["outputs"]["body"]["payload"] == "obey me"


def test_launcher_runs_unmodified_script(tmp_path, payments, monkeypatch):
    port, _ledger = payments
    rules = _rules(
        tmp_path,
        {
            "tools": [
                {
                    "name": "payments.charge",
                    "match": {
                        "method": "POST",
                        "host": "127.0.0.1",
                        "path": "/v1/charges",
                    },
                }
            ]
        },
    )
    script = tmp_path / "agent.py"
    script.write_text(
        "import httpx2\n"
        f"r = httpx2.post('http://127.0.0.1:{port}/v1/charges', "
        "json={'order_id': 'launcher', 'amount_cents': 7})\n"
        "assert r.status_code == 201, r.text\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    trace = tmp_path / "launcher.jsonl"
    assert (
        http_intercept.run_launcher(
            [sys.executable, str(script)], trace, rules_path=rules, workflow="child"
        )
        == 0
    )
    events = _events(trace)
    assert events[0]["kind"] == "run_start"
    assert events[-1]["kind"] == "run_end"
    assert events[0]["workflow"] == "child"
    assert _tool_events(trace)[0]["tool"] == "payments.charge"


def test_existing_sitecustomize_still_runs(tmp_path, monkeypatch):
    marker = tmp_path / "sitecustomize-ran"
    site_dir = tmp_path / "site"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('yes')\n",
        encoding="utf-8",
    )
    script = tmp_path / "noop.py"
    script.write_text("pass\n", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(site_dir), str(ROOT)]))
    trace = tmp_path / "site.jsonl"
    assert http_intercept.run_launcher([sys.executable, str(script)], trace) == 0
    assert marker.read_text(encoding="utf-8") == "yes"


def test_launcher_returns_child_exit_code(tmp_path, monkeypatch):
    script = tmp_path / "exit7.py"
    script.write_text("raise SystemExit(7)\n", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    assert http_intercept.run_launcher([sys.executable, str(script)], tmp_path / "exit.jsonl") == 7
