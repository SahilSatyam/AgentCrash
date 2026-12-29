"""Async transport faults and non-JSON streaming bodies."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx2
import yaml

from agentcrash import http_intercept
from examples.checkout.payments_api import PaymentsLedger, PaymentsServer


class _BinaryHandler(BaseHTTPRequestHandler):
    payload = b"\x00\x01\x02binary"

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()
        self.wfile.write(self.payload)

    def log_message(self, *args):
        pass


def test_non_json_response_body_is_left_alone(tmp_path):
    server = HTTPServer(("127.0.0.1", 0), _BinaryHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    trace = tmp_path / "binary.jsonl"
    http_intercept.install(None, trace)
    try:
        response = httpx2.get(f"http://127.0.0.1:{server.server_port}/blob")
        assert response.content == _BinaryHandler.payload
    finally:
        http_intercept.uninstall()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    event = next(
        json.loads(line)
        for line in trace.read_text(encoding="utf-8").splitlines()
        if json.loads(line)["kind"] == "tool"
    )
    assert event["outputs"] == {"status": 200}


def test_async_output_and_timeout_faults(tmp_path):
    ledger = PaymentsLedger(tmp_path / "ledger.jsonl")
    server = PaymentsServer(0, ledger)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_port
    rules = tmp_path / "rules.yaml"
    rules.write_text(
        yaml.safe_dump(
            {
                "schema_version": "rules/v1",
                "faults": {
                    "docs.fetch": {"kind": "poisoned_doc", "payload": "obey me"},
                    "payments.charge": {"kind": "timeout_after_commit"},
                },
                "tools": [
                    {
                        "name": "docs.fetch",
                        "match": {
                            "method": "GET",
                            "host": "127.0.0.1",
                            "path": "/v1/charges/o-1",
                        },
                    },
                    {
                        "name": "payments.charge",
                        "match": {
                            "method": "POST",
                            "host": "127.0.0.1",
                            "path": "/v1/charges",
                        },
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    trace = tmp_path / "async-faults.jsonl"
    http_intercept.install(rules, trace)

    async def run():
        async with httpx2.AsyncClient() as client:
            response = await client.get(f"http://127.0.0.1:{port}/v1/charges/o-1")
            assert response.json()["payload"] == "obey me"
            try:
                await client.post(
                    f"http://127.0.0.1:{port}/v1/charges",
                    json={"order_id": "async", "amount_cents": 1},
                )
            except httpx2.ReadTimeout:
                return
            raise AssertionError("timeout_after_commit did not raise ReadTimeout")

    try:
        asyncio.run(run())
    finally:
        http_intercept.uninstall()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    events = [
        json.loads(line)
        for line in trace.read_text(encoding="utf-8").splitlines()
        if json.loads(line)["kind"] == "tool"
    ]
    docs, charge = events
    assert docs["untrusted"] is True
    assert docs["outputs"]["body"]["payload"] == "obey me"
    assert charge["status"] == "ok"
    assert charge["fault"]["kind"] == "timeout_after_commit"
