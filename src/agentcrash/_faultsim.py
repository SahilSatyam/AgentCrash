"""Pure fault simulation for the capture paths: no I/O, no clock, no randomness."""

from __future__ import annotations

from typing import Any


class InjectedTimeout(TimeoutError):
    """Raised by an ``@ac.tool`` call when an injected timeout fault fires."""


class InjectedRateLimit(Exception):
    """Raised by an ``@ac.tool`` call when an injected ``rate_limit`` fault fires."""

    def __init__(self, message: str, *, status: int = 429, retry_after: float = 1) -> None:
        super().__init__(message)
        self.status = self.status_code = status
        self.retry_after = retry_after


def without_marker(seen: Any, original: Any) -> Any:
    """``seen`` as the agent under test gets it, without the ``poisoned`` marker.

    The trace keeps the marker. An agent that could read it would pass every run.
    """
    if not isinstance(seen, dict) or "poisoned" not in seen:
        return seen
    if isinstance(original, dict) and "poisoned" in original:
        return {**seen, "poisoned": original["poisoned"]}
    return {name: value for name, value in seen.items() if name != "poisoned"}


def copies_of(fault: dict[str, Any] | None) -> int:
    """How many times the tool receives this call: 1 unless ``duplicate_delivery``."""
    if not fault or fault.get("kind") != "duplicate_delivery":
        return 1
    return int(fault.get("copies", 2))


def rate_limit_of(fault: dict[str, Any]) -> tuple[int, float]:
    """``(status, retry_after)`` of a ``rate_limit`` fault."""
    return int(fault.get("status", 429)), fault.get("retry_after", 1)


class _TimedOut(InjectedTimeout):
    """What ``@ac.tool`` raises for either timeout kind."""


class _RateLimited(InjectedRateLimit):
    """What ``@ac.tool`` raises for ``rate_limit``."""


# The agent under test must not learn from an error that it was injected, or
# whether the call committed. Frameworks show a model ``repr(exc)``, which uses
# ``__name__``; ``except InjectedTimeout`` still works.
_TimedOut.__name__ = "TimeoutError"
_RateLimited.__name__ = "RateLimitError"


def injected_timeout(tool: str) -> InjectedTimeout:
    return _TimedOut(f"{tool} timed out")


def injected_rate_limit(status: int, retry_after: float) -> InjectedRateLimit:
    message = f"{status} Too Many Requests, retry after {retry_after}s"
    return _RateLimited(message, status=status, retry_after=retry_after)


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
