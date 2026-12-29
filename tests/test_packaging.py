"""The core keeps its two required dependencies; the interceptor is optional."""

import tomllib
from pathlib import Path


def test_core_has_two_required_dependencies():
    data = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["dependencies"] == ["pyyaml", "jsonschema"]
    assert data["project"]["optional-dependencies"]["http"] == ["httpx2>=2.16,<3"]
