"""JSONL trace sink: events reach disk as they happen, so a crash leaves a partial trace."""

from __future__ import annotations

import os
from typing import Any

from agentcrash.tracer import _canonical


class JsonlSink:
    """Write one canonical JSON line per event and flush it at once.

    Opening truncates ``path``, as :class:`~agentcrash.tracer.TraceWriter`
    does. Assign an instance to ``AgentCrash.sink`` to stream SDK events.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self._fh = open(path, "w", encoding="utf-8")  # noqa: SIM115

    def write(self, event: dict[str, Any]) -> None:
        """Append ``event``; raises ``OSError`` or ``ValueError`` if it cannot."""
        self._fh.write(_canonical(event) + "\n")
        self._fh.flush()

    def close(self) -> None:
        """Close the file; safe to call more than once."""
        self._fh.close()
