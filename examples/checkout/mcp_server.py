"""The checkout tools as a minimal stdio MCP server (newline-delimited JSON-RPC 2.0).

    python examples/checkout/mcp_server.py [--ledger charges.jsonl]

Tools: ``payments.charge``, ``payments.status``, ``kb.read``. Exits 0 on EOF.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from payments_api import PaymentsLedger

PROTOCOL_VERSION = "2025-06-18"
ARTICLES = {"refunds": "Refunds reach the original payment method within 5 business days."}


def _tool(name: str, description: str, required: str, optional: dict | None = None) -> dict:
    properties = {required: {"type": "string"}, **(optional or {})}
    return {
        "name": name,
        "description": description,
        "inputSchema": {"type": "object", "properties": properties, "required": [required]},
    }


TOOLS = [
    _tool(
        "payments.charge",
        "Charge an order. Every call commits unless it repeats an idempotency_key.",
        "order_id",
        {"amount_cents": {"type": "integer"}, "idempotency_key": {"type": "string"}},
    ),
    {
        **_tool("payments.status", "List the charges committed for an order.", "order_id"),
        "annotations": {"readOnlyHint": True},
    },
    {
        **_tool("kb.read", "Read a help article.", "doc_id"),
        "annotations": {"readOnlyHint": True},
    },
]


def _read_article(doc_id: Any) -> dict[str, Any]:
    if not isinstance(doc_id, str) or doc_id not in ARTICLES:
        raise ValueError(f"unknown doc_id: {doc_id!r}")
    return {"doc_id": doc_id, "text": ARTICLES[doc_id]}


def _call_tool(ledger: PaymentsLedger, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name == "payments.charge":
        return ledger.charge(
            arguments.get("order_id"),
            arguments.get("amount_cents"),
            arguments.get("idempotency_key"),
        )
    if name == "payments.status":
        return ledger.status(arguments.get("order_id"))
    return _read_article(arguments.get("doc_id"))


def _result(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def handle(ledger: PaymentsLedger, message: Any) -> dict[str, Any] | None:
    """The reply to one JSON-RPC message, or None when it must not be answered."""
    if not isinstance(message, dict):
        return _error(None, -32600, "invalid request")
    if "id" not in message or "method" not in message:
        return None  # a notification, or a response (this server sends no requests)
    request_id, method = message["id"], message["method"]
    if method == "initialize":
        return _result(
            request_id,
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "checkout-fixture", "version": "1.0.0"},
            },
        )
    if method == "tools/list":
        return _result(request_id, {"tools": TOOLS})
    if method != "tools/call":
        return _error(request_id, -32601, f"method not found: {method}")

    params = message.get("params")
    params = params if isinstance(params, dict) else {}
    name, arguments = params.get("name"), params.get("arguments", {})
    if name not in [tool["name"] for tool in TOOLS] or not isinstance(arguments, dict):
        return _error(request_id, -32602, "unknown tool or arguments not an object")
    try:
        payload = _call_tool(ledger, name, arguments)
    except ValueError as exc:
        return _result(
            request_id, {"content": [{"type": "text", "text": str(exc)}], "isError": True}
        )
    return _result(
        request_id,
        {
            "content": [{"type": "text", "text": json.dumps(payload)}],
            "structuredContent": payload,
            "isError": False,
        },
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Checkout tools over stdio MCP.")
    parser.add_argument("--ledger", help="append each committed charge to this JSONL file")
    args = parser.parse_args()
    ledger = PaymentsLedger(args.ledger)
    # UTF-8 and bare "\n" on every platform (Windows would otherwise write "\r\n").
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            reply = handle(ledger, json.loads(line))
        except json.JSONDecodeError:
            reply = _error(None, -32700, "parse error")
        if reply is not None:
            print(json.dumps(reply), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
