"""JSONL trace sink: events reach disk as they happen, so a crash leaves a partial trace."""

from __future__ import annotations

import os
from typing import Any

from agentcrash.tracer import _canonical


def _ends_mid_line(path: str | os.PathLike[str]) -> bool:
    """True when ``path`` holds text whose last line was cut off."""
    try:
        with open(path, "rb") as fh:
            fh.seek(-1, os.SEEK_END)
            return fh.read(1) != b"\n"
    except OSError:  # missing or empty
        return False


class JsonlSink:
    """Write one canonical JSON line per event and flush it at once.

    Opening truncates ``path``, as :class:`~agentcrash.tracer.TraceWriter`
    does, unless ``append`` is set. Assign an instance to ``AgentCrash.sink``
    to stream SDK events.
    """

    def __init__(self, path: str | os.PathLike[str], *, append: bool = False) -> None:
        cut_off = append and _ends_mid_line(path)
        self._fh = open(path, "a" if append else "w", encoding="utf-8")  # noqa: SIM115
        if cut_off:  # a new event must not merge into a half-written line
            self._fh.write("\n")

    def write(self, event: dict[str, Any]) -> None:
        """Append ``event``; raises ``OSError`` or ``ValueError`` if it cannot."""
        self._fh.write(_canonical(event) + "\n")
        self._fh.flush()

    def close(self) -> None:
        """Close the file; safe to call more than once."""
        self._fh.close()
