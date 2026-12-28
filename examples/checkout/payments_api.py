"""Fake payments backend for the checkout example: the ledger and a loopback HTTP API.

    python examples/checkout/payments_api.py --port 8080 [--ledger charges.jsonl]

    POST /v1/charges              {"order_id": "o-1", "amount_cents": 4200}
                                  optional header: Idempotency-Key
    GET  /v1/charges/<order_id>

``agent.py`` and ``mcp_server.py`` use the same ``PaymentsLedger``.
"""

from __future__ import annotations

import argparse
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote

CHARGES = "/v1/charges"


class PaymentsLedger:
    """Charges held in memory; each committed one is also appended to ``path`` as a JSON line."""

    def __init__(self, path: str | None = None) -> None:
        self._path = Path(path) if path else None
        self._charges: list[dict[str, Any]] = []
        self._by_key: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def charge(
        self,
        order_id: str,
        amount_cents: int | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Commit a charge. A repeated ``idempotency_key`` returns the first charge instead."""
        _require_order_id(order_id)
        if amount_cents is not None and type(amount_cents) is not int:
            raise ValueError("amount_cents must be an integer")
        if idempotency_key is not None and not isinstance(idempotency_key, str):
            raise ValueError("idempotency_key must be a string")
        with self._lock:
            if idempotency_key and idempotency_key in self._by_key:
                return dict(self._by_key[idempotency_key])
            record = {
                "charge_id": f"ch_{len(self._charges) + 1}",
                "order_id": order_id,
                "amount_cents": amount_cents,
                "idempotency_key": idempotency_key,
            }
            if self._path:
                with self._path.open("a", encoding="utf-8", newline="\n") as ledger_file:
                    ledger_file.write(json.dumps(record) + "\n")
            self._charges.append(record)
            if idempotency_key:
                self._by_key[idempotency_key] = record
            return dict(record)

    def status(self, order_id: str) -> dict[str, Any]:
        """The charges committed for an order."""
        _require_order_id(order_id)
        with self._lock:
            charges = [dict(c) for c in self._charges if c["order_id"] == order_id]
        return {"order_id": order_id, "charged": bool(charges), "charges": charges}


def _require_order_id(order_id: Any) -> None:
    if not isinstance(order_id, str) or not order_id:
        raise ValueError("order_id must be a non-empty string")


class PaymentsServer(ThreadingHTTPServer):
    def __init__(self, port: int, ledger: PaymentsLedger) -> None:
        super().__init__(("127.0.0.1", port), _Handler)
        self.ledger = ledger


class _Handler(BaseHTTPRequestHandler):
    server: PaymentsServer

    def do_POST(self) -> None:
        if self.path != CHARGES:
            self._reply(404, {"error": "not found"})
            return
        try:
            length = max(int(self.headers.get("Content-Length") or 0), 0)
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise TypeError("body must be a JSON object")
            charge = self.server.ledger.charge(
                body.get("order_id"),
                body.get("amount_cents"),
                self.headers.get("Idempotency-Key"),
            )
        except (TypeError, ValueError) as exc:  # ValueError includes malformed JSON
            self._reply(400, {"error": str(exc)})
            return
        self._reply(201, charge)

    def do_GET(self) -> None:
        prefix = CHARGES + "/"
        order_id = unquote(self.path.removeprefix(prefix)) if self.path.startswith(prefix) else ""
        if not order_id:
            self._reply(404, {"error": "not found"})
            return
        self._reply(200, self.server.ledger.status(order_id))

    def _reply(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main() -> int:
    parser = argparse.ArgumentParser(description="Fake payments HTTP API on 127.0.0.1.")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--ledger", help="append each committed charge to this JSONL file")
    args = parser.parse_args()
    with PaymentsServer(args.port, PaymentsLedger(args.ledger)) as server:
        print(f"payments API on http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
