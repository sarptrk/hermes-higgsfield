"""Offline end-to-end: Hermes' real image/video tools -> this plugin -> the real CLI.

Maintainer tooling, not part of the plugin: the plugin never imports this file.
It drives Hermes the way the agent does, through public surfaces only:
``tools.registry.discover_builtin_tools()`` registers the core tools and
``tools.registry.registry.dispatch("image_generate" | "video_generate", args)``
runs the same handlers the agent's tool calls reach (Hermes discovers the
plugin providers itself); ``hermes_cli.config.load_config()`` reads the
throwaway home's settings.

Nothing here can spend. The script

* refuses to run unless ``HERMES_HOME`` points at a throwaway home (never the
  real ``~/.hermes``),
* replaces ``HOME`` and ``XDG_CONFIG_HOME`` with a fresh empty directory
  *before* importing Hermes or spawning anything, so the CLI has no login and a
  login appearing mid-run is impossible,
* then dispatches ``image_generate`` / ``video_generate`` and checks that each
  returns a structured ``workspace_missing`` error from the ``higgsfield``
  provider, not a traceback.

Prepare the home once::

    HERMES_HOME=<throwaway> hermes plugins enable higgsfield
    HERMES_HOME=<throwaway> hermes config set image_gen.provider higgsfield
    HERMES_HOME=<throwaway> hermes config set video_gen.provider higgsfield
    HERMES_HOME=<throwaway> hermes higgsfield mode cli
    ln -s <this checkout> <throwaway>/plugins/hermes-higgsfield

Run (Hermes is found through ``--hermes-src``, ``$HERMES_SRC`` or the installed
``hermes_cli``; exit 2 when none is found)::

    HERMES_HOME=<throwaway> python3 scripts/offline_e2e.py
"""

from __future__ import annotations

import argparse
import base64
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4//8/AwAI/AL+p5qg"
    "oAAAAABJRU5ErkJggg=="
)


def _find_hermes_src(explicit: str) -> tuple[Path | None, str]:
    spec = importlib.util.spec_from_file_location(
        "hermes_higgsfield_src_finder", Path(__file__).resolve().parent / "_hermes_src.py"
    )
    if spec is None or spec.loader is None:
        return None, "scripts/_hermes_src.py is missing"
    finder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(finder)
    return finder.find_hermes_src({**os.environ, "HERMES_SRC": explicit} if explicit else None)


def _lock_down() -> tuple[Path, Path]:
    """Return ``(hermes_home, empty_home)`` after making real credentials unreachable."""
    raw = os.environ.get("HERMES_HOME", "")
    real = (Path.home() / ".hermes").resolve()
    if not raw:
        sys.exit("refusing to run: set HERMES_HOME to a throwaway Hermes home")
    hermes_home = Path(raw).resolve()
    if hermes_home == real:
        sys.exit(f"refusing to run against the real Hermes home {real}")
    empty = Path(tempfile.mkdtemp(prefix="hf-e2e-home-", dir=os.environ.get("TMPDIR")))
    os.environ["HOME"] = str(empty)
    os.environ["XDG_CONFIG_HOME"] = str(empty / ".config")
    # Staged reference files land here, so leftovers are visible at the end.
    scratch = Path(tempfile.mkdtemp(prefix="hf-e2e-tmp-", dir=os.environ.get("TMPDIR")))
    os.environ["TMPDIR"] = str(scratch)
    tempfile.tempdir = str(scratch)
    for name in list(os.environ):
        if name.startswith("HIGGSFIELD_"):
            del os.environ[name]
    return hermes_home, empty


def _expect(label: str, raw: str, error_type: str) -> dict:
    result = json.loads(raw)
    ok = (
        result.get("success") is False
        and result.get("error_type") == error_type
        and result.get("provider") == "higgsfield"
    )
    print(f"[{'ok' if ok else 'FAIL'}] {label}: error_type={result.get('error_type')!r}")
    print(f"       error: {result.get('error')}")
    if not ok:
        print(json.dumps(result, indent=2)[:1500])
        sys.exit(1)
    return result


def _dispatch(tool: str, args: dict) -> str:
    from tools.registry import registry

    result = registry.dispatch(tool, args)
    return result if isinstance(result, str) else json.dumps(result)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--hermes-src", default="",
                        help="Hermes Agent checkout (default: $HERMES_SRC, else the installed hermes_cli)")
    args = parser.parse_args()

    hermes_src, how = _find_hermes_src(args.hermes_src)
    if hermes_src is None:
        print(f"cannot find Hermes Agent: {how}; pass --hermes-src", file=sys.stderr)
        sys.exit(2)
    hermes_home, empty_home = _lock_down()
    if str(hermes_src) not in sys.path:
        sys.path.insert(0, str(hermes_src))
    print(f"Hermes: {how}")
    print(f"HERMES_HOME={hermes_home}")
    print(f"HOME={empty_home} (empty: {not any(empty_home.iterdir())})")

    from hermes_cli.config import load_config
    from tools.registry import discover_builtin_tools, registry

    config = load_config()
    image_provider = (config.get("image_gen") or {}).get("provider")
    video_provider = (config.get("video_gen") or {}).get("provider")
    plugin = ((config.get("plugins") or {}).get("entries") or {}).get("higgsfield") or {}
    auth_mode = (plugin.get("settings") or {}).get("auth_mode")
    print(f"image_gen.provider={image_provider!r} video_gen.provider={video_provider!r} "
          f"auth_mode={auth_mode!r}")
    assert image_provider == "higgsfield" and video_provider == "higgsfield", (
        "set image_gen.provider and video_gen.provider to higgsfield in this throwaway home"
    )
    assert auth_mode == "cli", "set auth_mode=cli in this throwaway home"

    discover_builtin_tools()
    for tool in ("image_generate", "video_generate"):
        assert registry.get_entry(tool) is not None, f"Hermes registered no {tool} tool"

    reference = empty_home / "reference.png"
    reference.write_bytes(PNG)
    start = empty_home / "start.png"
    start.write_bytes(PNG)

    _expect("image t2i", _dispatch("image_generate", {"prompt": "a lighthouse at dawn"}),
            "workspace_missing")
    _expect(
        "image + local reference",
        _dispatch(
            "image_generate",
            {"prompt": "make it dusk", "image_url": str(reference), "aspect_ratio": "square"}
        ),
        "workspace_missing",
    )
    _expect("video t2v", _dispatch("video_generate", {"prompt": "waves", "duration": 5}),
            "workspace_missing")
    _expect(
        "video i2v (start image)",
        _dispatch("video_generate", {"prompt": "waves", "image_url": str(start), "duration": 5}),
        "workspace_missing",
    )
    leftovers = sorted(p.name for p in Path(os.environ["TMPDIR"]).iterdir())
    print(f"staging leftovers in TMPDIR: {leftovers}")
    assert not leftovers
    print("all offline end-to-end checks passed; nothing was submitted")


if __name__ == "__main__":
    main()
