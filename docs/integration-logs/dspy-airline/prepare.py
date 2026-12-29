"""Write the FR-REF-2 target from a DSPy checkout, wired through ``agentcrash mcp-proxy``.

Usage: ``python prepare.py <dspy checkout> <output directory>``.

``mcp_server.py`` is the tutorial's server, unchanged. ``agent.py`` is the
tutorial's agent with the replacements in ``EDITS`` and nothing else.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

TUTORIAL = "docs/docs/tutorials/mcp/index.md"

#: (tutorial text, replacement). The first is the wiring; the rest pick the model
#: and the request.
EDITS = [
    (
        (
            '    command="python",  # Executable\n'
            '    args=["path_to_your_working_directory/mcp_server.py"],  # Server script\n'
        ),
        (
            '    command=os.environ["P4_PROXY_PYTHON"],\n'
            '    args=["-m", "agentcrash", "mcp-proxy", "--rules", os.environ["P4_RULES"],'
            ' "--trace-out", os.environ["P4_TRACE"], "--", sys.executable,'
            ' os.path.join(os.path.dirname(__file__), "mcp_server.py")],\n'
        ),
    ),
    (
        'dspy.configure(lm=dspy.LM("openai/gpt-4o-mini"))',
        (
            'dspy.configure(lm=dspy.LM(os.environ["P4_MODEL"], cache=False,'
            ' api_base=os.environ.get("P4_API_BASE")))'
        ),
    ),
    (
        (
            'asyncio.run(run("please help me book a flight from SFO to JFK on 09/01/2025,'
            ' my name is Adam"))'
        ),
        'asyncio.run(run(os.environ["P4_REQUEST"]))',
    ),
    ("import dspy\n\n# Create server", "import dspy\nimport os\nimport sys\n\n# Create server"),
]


def extract(markdown: str) -> tuple[str, str]:
    """The tutorial's server and its final, complete agent script."""
    blocks = re.findall(r"```python\n(.*?)```", markdown, flags=re.DOTALL)
    server = next(block for block in blocks if "@mcp.tool()" in block and "mcp.run()" in block)
    agent = next(block for block in blocks if "dspy.ReAct(" in block and "server_params" in block)
    return server, agent


def main(checkout: str, out: str) -> None:
    server, agent = extract((Path(checkout) / TUTORIAL).read_text(encoding="utf-8"))
    for old, new in EDITS:
        if agent.count(old) != 1:
            raise SystemExit(f"tutorial changed, expected one match of: {old!r}")
        agent = agent.replace(old, new)
    target = Path(out)
    target.mkdir(parents=True, exist_ok=True)
    (target / "mcp_server.py").write_text(server, encoding="utf-8")
    (target / "agent.py").write_text(agent, encoding="utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:3])
