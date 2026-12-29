"""JUnit XML for a ``check`` report: one test case per invariant.

No timestamps, durations or host names, so the same report gives the same bytes.
The class name carries the workflow, not the run id, so CI test history follows
an invariant from one run to the next.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any

SUITE = "agentcrash.check"
#: Characters XML 1.0 cannot hold, even escaped.
_NOT_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _text(value: Any) -> str:
    return _NOT_XML.sub("?", str(value))


def _suite(tests: int, failures: int, errors: int) -> ET.Element:
    return ET.Element(
        "testsuite",
        name=SUITE,
        tests=str(tests),
        failures=str(failures),
        errors=str(errors),
        skipped="0",
    )


def _render(suite: ET.Element) -> str:
    root = ET.Element("testsuites")
    root.append(suite)
    ET.indent(root)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def junit_xml(report: dict[str, Any], workflow: str = "check") -> str:
    """The XML for a report that reached a verdict."""
    rows = report.get("results", [])
    suite = _suite(len(rows), sum(not row.get("passed") for row in rows), 0)
    properties = ET.SubElement(suite, "properties")
    for name in ("run_id", "verdict"):
        ET.SubElement(properties, "property", name=name, value=_text(report.get(name, "")))
    for row in rows:
        case = ET.SubElement(
            suite,
            "testcase",
            classname=f"agentcrash.{_text(workflow)}",
            name=_text(row.get("id")),
            time="0",
        )
        if not row.get("passed"):
            evidence = _text(row.get("evidence", ""))
            failure = ET.SubElement(case, "failure", message=evidence, type="InvariantViolated")
            failure.text = evidence
    if report.get("warnings"):
        ET.SubElement(suite, "system-out").text = _text("\n".join(report["warnings"]))
    return _render(suite)


def junit_error_xml(code: str, hint: str) -> str:
    """The XML for a check that could not reach a verdict."""
    suite = _suite(1, 0, 1)
    case = ET.SubElement(suite, "testcase", classname="agentcrash.check", name="check", time="0")
    error = ET.SubElement(case, "error", message=_text(hint), type=_text(code))
    error.text = _text(hint)
    return _render(suite)
