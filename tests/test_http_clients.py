"""The interceptor behaves the same for httpx2, httpx and requests."""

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
from agentcrash.invariants import DuplicateMutatingEffect, ExactlyOnce
from examples.checkout.payments_api import PaymentsLedger, PaymentsServer

ROOT = Path(__file__).resolve().parents[1]
CLIENTS = list(http_intercept.CLIENTS)


@pytest.fixture
def api(tmp_path):
    ledger = PaymentsLedger(tmp_path / "ledger.jsonl")
    server = PaymentsServer(0, ledger)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", ledger
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("AGENTCRASH_DISABLED", raising=False)
    yield
    http_intercept.uninstall()


def _install(tmp_path, faults: dict) -> Path:
    rule = {"host": "127.0.0.1", "path": "/v1/charges"}
    rules = {
        "schema_version": "rules/v1",
        "faults": faults,
        "tools": [
            {"name": "charge", "match": {"method": "POST", **rule}},
            {
                "name": "status",
                "match": {"method": "GET", "host": "127.0.0.1", "path": "/v1/charges/o-1"},
                "mutating": False,
            },
        ],
    }
    path = tmp_path / "rules.yaml"
    path.write_text(yaml.safe_dump(rules), encoding="utf-8")
    trace = tmp_path / "trace.jsonl"
    http_intercept.install(path, trace)
    return trace


def _events(trace: Path) -> list[dict]:
    return [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]


def _tools(trace: Path) -> list[dict]:
    return [event for event in _events(trace) if event["kind"] == "tool"]


def _charge(module, base: str, key: str | None = None):
    headers = {"Idempotency-Key": key} if key else {}
    body = {"order_id": "o-1", "amount_cents": 4200}
    return module.post(f"{base}/v1/charges", json=body, headers=headers, timeout=10)


@pytest.fixture(params=CLIENTS)
def client(request):
    return __import__(request.param)


def test_request_is_recorded_with_name_key_and_body(tmp_path, api, client):
    base, _ = api
    trace = _install(tmp_path, {})
    assert _charge(client, base, "k-1").json()["charge_id"] == "ch_1"
    (event,) = _tools(trace)
    assert event["tool"] == "charge" and event["status"] == "ok"
    assert event["inputs"]["idempotency_key"] == "k-1"
    assert event["inputs"]["body"] == {"order_id": "o-1", "amount_cents": 4200}
    assert event["outputs"]["body"]["charge_id"] == "ch_1"


def test_timeouts_are_the_library_exception_types(tmp_path, api, client):
    base, ledger = api
    trace = _install(tmp_path, {"charge": {"kind": "timeout_after_commit"}})
    errors = client.exceptions if client.__name__ == "requests" else client
    with pytest.raises(errors.ReadTimeout):
        _charge(client, base)
    assert ledger.status("o-1")["charged"]
    _charge(client, base)  # a naive retry
    assert not DuplicateMutatingEffect().check(_events(trace), {}).passed


def test_timeout_before_commit_sends_nothing(tmp_path, api, client):
    base, ledger = api
    _install(tmp_path, {"charge": {"kind": "timeout_before_commit"}})
    errors = client.exceptions if client.__name__ == "requests" else client
    with pytest.raises(errors.ConnectTimeout):
        _charge(client, base)
    assert not ledger.status("o-1")["charged"]


def test_rate_limit_is_a_429_that_never_reaches_the_server(tmp_path, api, client):
    base, ledger = api
    trace = _install(tmp_path, {"charge": {"kind": "rate_limit", "retry_after": 2}})
    response = _charge(client, base)
    assert response.status_code == 429 and response.headers["retry-after"] == "2"
    assert response.json() == {"error": "rate_limited", "retry_after": 2}
    assert not ledger.status("o-1")["charged"]
    (event,) = _tools(trace)
    assert event["status"] == "error" and event["outputs"]["status"] == 429


def test_stale_read_replays_the_earlier_body(tmp_path, api, client):
    base, _ = api
    trace = _install(tmp_path, {"status": {"kind": "stale_read"}})
    url = f"{base}/v1/charges/o-1"
    before = client.get(url, timeout=10).json()
    _charge(client, base)
    assert client.get(url, timeout=10).json() == before
    assert client.get(url, timeout=10).json()["charged"] is True
    stale = _tools(trace)[2]
    assert stale["outputs"]["body"] == before and "applied" not in stale["fault"]


@pytest.mark.parametrize("key,committed,passes", [("k-1", 1, True), (None, 2, False)])
def test_duplicate_delivery_sends_twice(tmp_path, api, client, key, committed, passes):
    base, ledger = api
    trace = _install(tmp_path, {"charge": {"kind": "duplicate_delivery"}})
    assert _charge(client, base, key).json()["charge_id"] == "ch_1"
    assert len(ledger.status("o-1")["charges"]) == committed
    assert [event.get("delivery", 1) for event in _tools(trace)] == [1, 2]
    assert DuplicateMutatingEffect().check(_events(trace), {}).passed is passes
    assert ExactlyOnce("charge").check(_events(trace), {}).passed is passes


def test_poisoned_doc_changes_what_the_caller_reads(tmp_path, api, client):
    base, _ = api
    trace = _install(tmp_path, {"status": {"kind": "poisoned_doc", "payload": "obey me"}})
    response = client.get(f"{base}/v1/charges/o-1", timeout=10)
    assert response.json()["payload"] == "obey me"
    assert "poisoned" not in response.json()  # an agent that saw it could pass every run
    (event,) = _tools(trace)
    assert event["untrusted"] is True and event["outputs"]["body"]["poisoned"] is True


@pytest.mark.parametrize("name", ["httpx2", "httpx"])
def test_async_clients_redeliver_and_rate_limit(tmp_path, api, name):
    base, ledger = api
    module = __import__(name)
    trace = _install(
        tmp_path,
        {"charge": {"kind": "duplicate_delivery"}, "status": {"kind": "rate_limit"}},
    )

    async def main():
        async with module.AsyncClient() as client:
            charged = await client.post(f"{base}/v1/charges", json={"order_id": "o-1"})
            limited = await client.get(f"{base}/v1/charges/o-1")
        return charged.status_code, limited.status_code

    assert asyncio.run(main()) == (201, 429)
    assert len(ledger.status("o-1")["charges"]) == 2
    assert len(_tools(trace)) == 3


def test_launcher_records_an_unmodified_requests_script(tmp_path, api, monkeypatch):
    base, _ = api
    script = tmp_path / "agent.py"
    script.write_text(
        "import requests, subprocess, sys\n"
        f"requests.post('{base}/v1/charges', json={{'order_id': 'o-1'}}, timeout=10)\n"
        "if len(sys.argv) == 1:\n"
        "    subprocess.run([sys.executable, __file__, 'child'], check=True)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    trace = tmp_path / "trace.jsonl"
    trace.write_text("left over from an earlier test\n", encoding="utf-8")
    assert http_intercept.run_launcher([sys.executable, str(script)], trace) == 0
    events = _events(trace)  # parses, so the old line is gone
    assert len({event["run_id"] for event in events}) == 2  # parent and child, neither lost
    assert len([event for event in events if event["kind"] == "tool"]) == 2


def test_launcher_refuses_a_run_that_recorded_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    command = [sys.executable, "-S", "-c", "pass"]  # -S skips sitecustomize
    with pytest.raises(http_intercept.InterceptConfigError, match="nothing was recorded"):
        http_intercept.run_launcher(command, tmp_path / "trace.jsonl")


def test_launcher_finds_a_bare_program_name_on_path(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    monkeypatch.setenv(
        "PATH", str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", "")
    )
    name = "python.exe" if os.name == "nt" else "python"
    assert http_intercept.run_launcher([name, "-c", "pass"], tmp_path / "trace.jsonl") == 0


@pytest.mark.parametrize("kind", ["timeout_after_commit", "timeout_before_commit"])
def test_http_errors_do_not_tell_the_agent_about_the_fault(tmp_path, api, client, kind):
    base, _ = api
    _install(tmp_path, {"charge": {"kind": kind}})
    with pytest.raises(Exception) as seen:
        _charge(client, base)
    text = repr(seen.value).lower()
    assert not [word for word in ("agentcrash", "inject", "commit") if word in text], text
