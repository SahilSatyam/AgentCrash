"""Load ``rules/v1`` files (YAML or JSON): the armed faults and tool mappings.

The shape is checked against the bundled ``agentcrash/schemas/rules.json``
and every fault against the injector catalog, so a typo raises
:exc:`RulesError` instead of arming nothing.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import jsonschema
import yaml

from agentcrash.injector import UnknownFaultError, validate_fault_entry

_SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "rules.json"


class RulesError(ValueError):
    """Rules file is missing or invalid (E_CONFIG, exit 2)."""


def load_rules(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Parse and validate a rules file; ``.json`` is read as JSON, anything else as YAML.

    Returns the data as written. Fault entries stay in the flat form that
    ``AgentCrash.configure_faults`` accepts, with ``as`` preserved.
    """
    source = Path(path)
    try:
        text = source.read_text(encoding="utf-8-sig")  # Windows editors may add a BOM
    except (OSError, ValueError) as exc:
        raise RulesError(f"cannot read rules {path}: {exc}") from exc
    try:
        data = json.loads(text) if source.suffix.lower() == ".json" else yaml.safe_load(text)
    except (yaml.YAMLError, ValueError, RecursionError) as exc:
        raise RulesError(f"cannot parse rules {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise RulesError(f"rules {path} must contain a mapping")

    schema = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    error = next(jsonschema.Draft202012Validator(schema).iter_errors(data), None)
    if error is not None:
        where = "/".join(str(part) for part in error.absolute_path) or "top level"
        raise RulesError(f"rules {path} violates rules/v1 at {where}: {error.message}")

    for tool, entry in data.get("faults", {}).items():
        params = {key: value for key, value in entry.items() if key not in ("kind", "as")}
        try:
            validate_fault_entry(entry["kind"], params)
        except UnknownFaultError as exc:
            raise RulesError(f"rules {path}, fault for {tool!r}: {exc}") from exc
    return data
