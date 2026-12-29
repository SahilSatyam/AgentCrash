"""Resolve a bare program name the way a shell does, for the commands that launch one."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def resolve_program(name: str) -> str:
    """Find a bare program name in the absolute ``PATH`` entries, honouring ``PATHEXT``.

    Left to itself, Windows looks beside the running interpreter first (a venv then
    starts the base Python for ``python``) and does not try ``PATHEXT``, so ``npx``
    would not be found. ``shutil.which`` is not used: on Windows it searches the
    working directory first, so a stray ``npx.cmd`` in a project folder would run.
    """
    if os.path.dirname(name):
        return name  # an explicit path is used as given
    suffixes = [""]
    if sys.platform == "win32":
        known = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(os.pathsep)
        if Path(name).suffix.upper() not in (ext.upper() for ext in known):
            suffixes = [ext for ext in known if ext]
    for directory in os.get_exec_path():
        if not os.path.isabs(directory):
            continue
        for suffix in suffixes:
            candidate = os.path.join(directory, name + suffix)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return name
