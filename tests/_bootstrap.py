"""Load the plugin directory as an importable package for the tests.

The directory name (``hermes-higgsfield``) is not a valid module name, so the
package is loaded under ``hermes_higgsfield`` with its own path on the search
list; that keeps the relative imports inside the plugin intact. The provider
ABCs come from Hermes: ``$HERMES_SRC`` or the installed package; without
either, every test module is skipped with the reason.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_finder():
    """``scripts/_hermes_src.py``: one finder for the suite and the scripts."""
    spec = importlib.util.spec_from_file_location(
        "hermes_higgsfield_src_finder", ROOT / "scripts" / "_hermes_src.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


find_hermes_src = _load_finder().find_hermes_src


def _ensure_hermes_importable() -> Path:
    """Put Hermes on ``sys.path`` or skip every test module with the reason.

    ``$HERMES_SRC`` first, then the installed ``hermes_cli`` package; no
    hard-coded path, so the suite skips cleanly on a machine without Hermes
    instead of erroring.
    """
    src, how = find_hermes_src()
    if src is None:
        pytest.skip(f"hermes-higgsfield tests need Hermes Agent: {how}", allow_module_level=True)
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    try:
        import agent.image_gen_provider  # noqa: F401
    except ImportError as exc:
        pytest.skip(
            f"hermes-higgsfield tests need Hermes Agent: {how}, but importing it failed ({exc})",
            allow_module_level=True,
        )
    return src


def load_plugin():
    name = "hermes_higgsfield"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    if spec is None or spec.loader is None:  # pragma: no cover - broken checkout
        raise ImportError(f"cannot load the plugin from {ROOT}")
    module = importlib.util.module_from_spec(spec)
    # A top-level name leaves ``__package__`` empty, which breaks ``from . import``.
    module.__package__ = name
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


#: The Hermes source tree the suite runs against (also handed to the scripts).
HERMES_SRC = _ensure_hermes_importable()
PLUGIN = load_plugin()

# Import every module once so ``PLUGIN.settings`` and friends resolve as attributes.
for _module in ("catalog", "errors", "settings", "api_client", "cli_runner",
                "discovery", "providers", "commands"):
    importlib.import_module(f"{PLUGIN.__name__}.{_module}")
