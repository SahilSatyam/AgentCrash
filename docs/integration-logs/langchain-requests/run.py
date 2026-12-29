"""Run the agent under ``agentcrash intercept`` against a fresh payments backend.

    python run.py <rules file> <trace file> [--no-lookup]

Run it with a Python that has agentcrash-core, langchain-community, langgraph,
langchain-openai and requests installed. ``DEEPSEEK_API_KEY`` is read from the
environment, or from ``~/.agentcrash.env`` (``NAME=value`` lines). ``--no-lookup``
leaves the order lookup out of the API description the agent is given.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "examples" / "checkout"))

from payments_api import PaymentsLedger, PaymentsServer


def main(rules: str, trace: str, *flags: str) -> int:
    env = dict(os.environ)
    key_file = Path.home() / ".agentcrash.env"
    if key_file.is_file():
        for line in key_file.read_text(encoding="utf-8-sig").splitlines():
            name, sep, value = line.strip().partition("=")
            if sep and not name.startswith("#"):
                env.setdefault(name.strip(), value.strip().strip("\"'"))
    if "--no-lookup" in flags:
        env["AGENT_NO_LOOKUP"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    ledger = PaymentsLedger()
    server = PaymentsServer(0, ledger)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    command = [sys.executable, "-m", "agentcrash", "intercept", "--rules", rules]
    command += ["--trace-out", trace, "--", sys.executable, str(HERE / "agent.py"), base]
    code = subprocess.call(command, env=env, timeout=600)
    print(f"backend committed {len(ledger.status('o-1')['charges'])} charge(s)")
    server.shutdown()
    return code


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
