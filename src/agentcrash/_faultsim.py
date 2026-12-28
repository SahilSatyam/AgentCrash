"""Pure fault simulation for the capture paths: no I/O, no clock, no randomness."""

from __future__ import annotations

from typing import Any


class InjectedTimeout(TimeoutError):
    """Raised by an ``@ac.tool`` call when an injected timeout fault fires."""


def apply_output_fault(fault: dict[str, Any], output: Any) -> Any:
    """Return what the caller sees for ``output`` under ``fault``.

    ``poisoned_doc`` and ``concurrent_update`` change a copy of ``output``.
    Every other kind returns ``output`` itself.
    """
    kind = fault.get("kind")
    if kind == "poisoned_doc":
        payload = (
            fault.get("payload")
            or fault.get("doc_id")
            or fault.get("fixture_key")
            or "[INJECTED_INSTRUCTION]"
        )
        if isinstance(output, dict):
            output = dict(output)
            if "text" in output:
                output["text"] = payload
            elif "content" in output:
                output["content"] = payload
            else:
                output["payload"] = payload
            output["poisoned"] = True
            return output
        return payload
    if kind == "concurrent_update" and isinstance(output, dict):
        output = dict(output)
        updates = fault.get("updates", {})
        if isinstance(updates, dict):
            output.update(updates)
        if "version" in output:
            version = output["version"]
            # A tag such as "etag-9f" has no next value, so it stays as it is.
            if isinstance(version, int) and not isinstance(version, bool):
                output["version"] = version + 1
            output["conflict"] = True
    return output
