"""Find a Hermes Agent source tree for the maintainer scripts and the test suite.

Maintainer tooling only: the plugin itself never imports this file.

Order:

1. ``$HERMES_SRC``, when set. It must be a directory with an ``agent/`` package;
   a wrong value is reported, not silently replaced by a guess.
2. The directory the installed ``hermes_cli`` package lives in (a ``pip`` /
   editable install of Hermes, found with ``importlib.util.find_spec``).

Nothing is hard-coded. When neither is found the caller skips (tests) or exits
with status 2 (scripts) and shows the reason.
"""

from __future__ import annotations

import importlib.util
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

HINT = (
    "install Hermes Agent in this Python environment, or set HERMES_SRC to a "
    "Hermes Agent checkout"
)


def _is_hermes_tree(path: Path) -> bool:
    return (path / "agent").is_dir() and (path / "hermes_cli").is_dir()


def find_hermes_src(
    environ: Mapping[str, str] | None = None,
    find_spec: Callable[[str], Any] | None = None,
) -> tuple[Path | None, str]:
    """``(path, how)`` for a Hermes source tree, or ``(None, why not)``."""
    env = os.environ if environ is None else environ
    raw = (env.get("HERMES_SRC") or "").strip()
    if raw:
        path = Path(raw).expanduser().resolve()
        if _is_hermes_tree(path):
            return path, f"HERMES_SRC={path}"
        return None, f"HERMES_SRC={raw} is not a Hermes Agent checkout (no agent/ and hermes_cli/)"
    lookup = importlib.util.find_spec if find_spec is None else find_spec
    try:
        spec = lookup("hermes_cli")
    except (ImportError, ValueError):
        spec = None
    locations = list(getattr(spec, "submodule_search_locations", None) or [])
    origin = getattr(spec, "origin", None)
    if origin and origin not in ("built-in", "frozen"):
        locations.insert(0, str(Path(origin).parent))
    for location in locations:
        parent = Path(location).resolve().parent
        if _is_hermes_tree(parent):
            return parent, f"installed hermes_cli at {parent}"
    return None, f"Hermes Agent not found ({HINT})"
