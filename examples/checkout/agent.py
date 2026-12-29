"""Checkout agent: the charge commits, then its response times out.

    python examples/checkout/agent.py --variant naive --trace-out traces/naive.jsonl

``naive`` retries the charge blindly. ``fixed`` asks ``payments.status`` first.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from payments_api import PaymentsLedger

from agentcrash import AgentCrash, InjectedTimeout, WorkflowConfig

ORDER_ID = "o-1"
AMOUNT_CENTS = 4200

ac = AgentCrash(WorkflowConfig(project="checkout", environment="test", fault_injection=True))
ac.configure_faults({"payments.charge": {"kind": "timeout_after_commit"}})  # first call only
ledger = PaymentsLedger()


@ac.tool("payments.charge")
def charge(order_id: str, amount_cents: int) -> dict[str, Any]:
    return ledger.charge(order_id, amount_cents)


@ac.tool("payments.status", mutating=False)
def payment_status(order_id: str) -> dict[str, Any]:
    return ledger.status(order_id)


def checkout(variant: str) -> str:
    """Charge the order once and return the run id."""
    with ac.run("checkout") as run, run.step("charge"):
        try:
            charge(ORDER_ID, AMOUNT_CENTS)
        except InjectedTimeout:  # the caller cannot tell whether the charge committed
            if variant == "naive" or not payment_status(ORDER_ID)["charged"]:
                charge(ORDER_ID, AMOUNT_CENTS)
    return run.run_id


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the checkout agent and save its trace.")
    parser.add_argument("--variant", choices=("naive", "fixed"), required=True)
    parser.add_argument("--trace-out", type=Path, required=True)
    args = parser.parse_args()

    events = ac.trace(checkout(args.variant))
    args.trace_out.parent.mkdir(parents=True, exist_ok=True)
    args.trace_out.write_text(
        "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8", newline="\n"
    )
    committed = len(ledger.status(ORDER_ID)["charges"])
    print(f"{args.variant}: {committed} charge(s) committed; trace written to {args.trace_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
