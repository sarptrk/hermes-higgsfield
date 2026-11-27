"""Load the plugin directory as an importable package for the tests.

The directory name (``hermes-higgsfield``) is not a valid module name, so the
package is loaded under ``hermes_higgsfield`` with its own path on the search
list; that keeps the relative imports inside the plugin intact. The provider
ABCs come from a Hermes checkout when Hermes itself is not installed.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
#: A Hermes checkout to import ``agent.*`` from when Hermes is not installed.
HERMES_SRC = Path("/root/.hermes/hermes-agent")


def _ensure_hermes_importable() -> None:
    try:
        import agent.image_gen_provider  # noqa: F401
    except ModuleNotFoundError:
        if HERMES_SRC.is_dir() and str(HERMES_SRC) not in sys.path:
            sys.path.insert(0, str(HERMES_SRC))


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


_ensure_hermes_importable()
PLUGIN = load_plugin()

# Import every module once so ``PLUGIN.settings`` and friends resolve as attributes.
for _module in ("catalog", "errors", "settings", "api_client", "cli_runner",
                "providers", "commands"):
    importlib.import_module(f"{PLUGIN.__name__}.{_module}")
