"""Run the wired agent once under a rules file.

Usage: ``python run.py <agent directory> <rules file> <trace file>``, with the
Python that has DSPy installed. ``P4_PROXY_PYTHON`` must name a Python that has
AgentCrash installed. Keys are read from ``~/.agentcrash.env`` (``NAME=value``
lines) into the agent process only; the MCP client does not pass them on to the
proxy or the server.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REQUEST = "please help me book a flight from SFO to JFK on 09/01/2025, my name is Adam"
KEY_FILE = Path.home() / ".agentcrash.env"


def environment(rules: str, trace: str) -> dict[str, str]:
    env = dict(os.environ)
    if KEY_FILE.is_file():
        for line in KEY_FILE.read_text(encoding="utf-8-sig").splitlines():
            name, sep, value = line.strip().partition("=")
            if sep and not name.startswith("#"):
                env[name.strip()] = value.strip().strip("\"'")
    env.setdefault("P4_MODEL", "deepseek/deepseek-flash")
    env.setdefault("P4_REQUEST", REQUEST)
    env["P4_RULES"] = str(Path(rules).resolve())
    env["P4_TRACE"] = str(Path(trace).resolve())
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def main(agent_dir: str, rules: str, trace: str) -> int:
    agent = str(Path(agent_dir).resolve() / "agent.py")
    return subprocess.call([sys.executable, agent], env=environment(rules, trace), timeout=600)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))
