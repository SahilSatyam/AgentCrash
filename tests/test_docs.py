"""Documentation guards (FR-DOC-1..4, FR-INT-4). Offline, stdlib only."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC12 = "docs/adlc/12-non-functional-requirements.md"

POSITIONING = (
    "AgentCrash gives a deterministic, re-runnable yes or no on what an agent did at its "
    "tool boundaries when those tools fail, with no model in the verdict."
)
SCOPE_STATEMENT = (
    "This is test evidence, not a compliance certification. The host controls what is recorded."
)
PROTOTYPE_TERMS = (
    "synthetic tools",
    "diagnoser",
    "replay runner",
    "scenario 1",
    "prototype slice",
    "`run`, `check`, `replay`",
)
#: Framework name -> (how a mention looks, the ``examples/`` directory that would back it).
FRAMEWORKS = {
    "LangGraph": (r"lang[\s_-]?graph", "langgraph"),
    "OpenAI Agents SDK": (r"openai[\s_-]?agents", "openai_agents"),
    "CrewAI": (r"crew[\s_-]?ai", "crewai"),
    "pydantic-ai": (r"pydantic[\s_-]?ai", "pydantic_ai"),
    "AutoGen": (r"autogen", "autogen"),
    "LlamaIndex": (r"llama[\s_-]?index", "llamaindex"),
    "Semantic Kernel": (r"semantic[\s_-]?kernel", "semantic_kernel"),
}


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return " ".join(text.split())


def _cells(row: str) -> list[str]:
    return [cell.strip() for cell in row.strip().strip("|").split("|")]


def _tables(text: str) -> list[list[str]]:
    return [block.splitlines() for block in re.findall(r"(?:^\|.*\n?)+", text, flags=re.MULTILINE)]


def _without_code(text: str) -> str:
    """Drop fenced and inline code, where ``](`` is not a link."""
    text = re.sub(r"^[ \t]*(```|~~~).*?^[ \t]*\1[ \t]*$", "", text, flags=re.DOTALL | re.MULTILINE)
    return re.sub(r"`[^`\n]*`", "", text)


def _measured_overhead_patterns() -> list[str]:
    """Regexes for the overhead figures doc 12 reports in its NFR-PERF-01 rows."""
    patterns = []
    for table in _tables(_read(DOC12)):
        header = _cells(table[0])
        measured = [i for i, name in enumerate(header) if name.startswith("Measured")]
        if not measured:
            continue
        for row in map(_cells, table[2:]):
            if not row[0].startswith("NFR-PERF-01"):
                continue
            cell = row[measured[0]]
            targets = re.findall(r"\d+(?:\.\d+)?(?=\s?%)", row[header.index("Target")])
            for figure in re.findall(r"\d+(?:\.\d+)?(?=\s?%)", cell):
                if figure not in targets:
                    patterns.append(rf"(?<![\d.]){re.escape(figure)}\s?%")
            for ratio in re.findall(r"overhead_ratio`?\s*(\d*\.\d+)", cell):
                patterns.append(rf"(?<![\d.]){re.escape(ratio)}(?!\d)")
    return patterns


def test_overview_has_no_prototype_terms():
    text = _flat(_read("docs/overview.md").lower())
    assert [term for term in PROTOTYPE_TERMS if term in text] == []


def test_overhead_number_lives_only_in_doc12():
    patterns = _measured_overhead_patterns()
    assert patterns, f"no measured overhead figure found in {DOC12}"
    paths = [ROOT / "README.md", ROOT / "docs/overview.md", ROOT / "docs/setup.md"]
    paths.append(ROOT / "docs/comparison.md")
    paths += [p for p in (ROOT / "docs/adlc").glob("*.md") if p != ROOT / DOC12]
    repeated = [
        f"{path.relative_to(ROOT).as_posix()}: {match.group(0)}"
        for path in paths
        for pattern in patterns
        for match in re.finditer(pattern, path.read_text(encoding="utf-8"))
    ]
    assert repeated == []


def test_comparison_rows_have_source_and_date():
    tables = _tables(_read("docs/comparison.md"))
    assert tables
    for table in tables:
        header = _cells(table[0])
        assert header[-2:] == ["Source", "Collected"], table[0]
        assert len(table) > 2, table[0]
        for row in table[2:]:
            cells = _cells(row)
            assert len(cells) == len(header), row
            assert re.search(r"\]\((?:https://|\.\.?/)[^)\s]+\)", cells[-2]), row
            date.fromisoformat(cells[-1])


def test_readme_names_only_tested_integrations():
    readme = _read("README.md")
    ci = _read(".github/workflows/ci.yml")
    for name, (mention, slug) in FRAMEWORKS.items():
        if re.search(mention, readme, flags=re.IGNORECASE):
            assert (ROOT / "examples" / slug).is_dir(), f"{name} has no examples/{slug}/"
            assert f"examples/{slug}" in ci, f"examples/{slug} does not run in CI"


def test_relative_links_resolve():
    files = [ROOT / "README.md", ROOT / "AGENTS.md", ROOT / "examples/README.md"]
    files += sorted((ROOT / "docs").rglob("*.md"))
    broken = []
    for path in files:
        prose = _without_code(path.read_text(encoding="utf-8"))
        for target in re.findall(r"\]\(\s*<?([^)\s>]+)", prose):
            if re.match(r"[a-z][a-z0-9+.-]*:|#", target, flags=re.IGNORECASE):
                continue
            if not (path.parent / target.split("#")[0]).exists():
                broken.append(f"{path.relative_to(ROOT).as_posix()} -> {target}")
    assert broken == []


def test_readme_states_positioning_and_scope():
    lines = _read("README.md").splitlines()
    assert "chaos" not in lines[0].lower()
    assert POSITIONING in _flat(" ".join(lines[:15]))
    assert SCOPE_STATEMENT in _flat(" ".join(lines))
