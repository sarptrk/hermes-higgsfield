"""Offline end-to-end: Hermes' real image/video tool handlers -> this plugin -> the real CLI.

Nothing here can spend. The script

* refuses to run unless ``HERMES_HOME`` points at a throwaway home (never the
  real ``~/.hermes``),
* replaces ``HOME`` and ``XDG_CONFIG_HOME`` with a fresh empty directory
  *before* importing Hermes or spawning anything, so the CLI has no login and a
  login appearing mid-run is impossible,
* then calls ``_handle_image_generate`` / ``_handle_video_generate`` (the same
  functions the agent's tools dispatch to) and checks that each returns a
  structured ``workspace_missing`` error, not a traceback.

Prepare the home once (see the README of this branch's handoff)::

    HERMES_HOME=<throwaway> hermes plugins enable higgsfield
    HERMES_HOME=<throwaway> hermes config set image_gen.provider higgsfield
    HERMES_HOME=<throwaway> hermes config set video_gen.provider higgsfield
    HERMES_HOME=<throwaway> hermes higgsfield mode cli
    ln -s <this checkout> <throwaway>/plugins/hermes-higgsfield

Run (``--hermes-src`` defaults to /root/.hermes/hermes-agent)::

    HERMES_HOME=<throwaway> python3 scripts/offline_e2e.py
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import tempfile
from pathlib import Path

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4//8/AwAI/AL+p5qg"
    "oAAAAABJRU5ErkJggg=="
)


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
    ok = result.get("success") is False and result.get("error_type") == error_type
    print(f"[{'ok' if ok else 'FAIL'}] {label}: error_type={result.get('error_type')!r}")
    print(f"       error: {result.get('error')}")
    if not ok:
        print(json.dumps(result, indent=2)[:1500])
        sys.exit(1)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--hermes-src", default="/root/.hermes/hermes-agent")
    args = parser.parse_args()

    hermes_home, empty_home = _lock_down()
    sys.path.insert(0, args.hermes_src)
    print(f"HERMES_HOME={hermes_home}")
    print(f"HOME={empty_home} (empty: {not any(empty_home.iterdir())})")

    from agent.image_gen_registry import get_provider as get_image_provider
    from agent.video_gen_registry import get_provider as get_video_provider
    from hermes_cli.plugins import _ensure_plugins_discovered
    from tools.image_generation_tool import (
        _handle_image_generate,
        _plugin_provider_name,
    )
    from tools.video_generation_tool import (
        _handle_video_generate,
        _read_configured_video_provider,
    )

    _ensure_plugins_discovered(force=True)
    image_provider = get_image_provider("higgsfield")
    video_provider = get_video_provider("higgsfield")
    assert image_provider is not None, "image provider 'higgsfield' was not discovered"
    assert video_provider is not None, "video provider 'higgsfield' was not discovered"
    print(f"discovered: image={type(image_provider).__name__} video={type(video_provider).__name__}")
    print(f"image_gen.provider -> {_plugin_provider_name()!r}; video_gen.provider -> "
          f"{_read_configured_video_provider()!r}")
    print(f"is_available: image={image_provider.is_available()} video={video_provider.is_available()}")
    settings = image_provider.settings()
    print(f"route: {settings.mode} (auth_mode={settings.auth_mode}, binary={settings.binary})")
    assert _plugin_provider_name() == "higgsfield"
    assert settings.mode == "cli", "set auth_mode=cli in this throwaway home"

    reference = empty_home / "reference.png"
    reference.write_bytes(PNG)
    start = empty_home / "start.png"
    start.write_bytes(PNG)

    _expect("image t2i", _handle_image_generate({"prompt": "a lighthouse at dawn"}),
            "workspace_missing")
    _expect(
        "image + local reference",
        _handle_image_generate(
            {"prompt": "make it dusk", "image_url": str(reference), "aspect_ratio": "square"}
        ),
        "workspace_missing",
    )
    _expect("video t2v", _handle_video_generate({"prompt": "waves", "duration": 5}),
            "workspace_missing")
    _expect(
        "video i2v (start image)",
        _handle_video_generate({"prompt": "waves", "image_url": str(start), "duration": 5}),
        "workspace_missing",
    )
    leftovers = sorted(p.name for p in Path(os.environ["TMPDIR"]).iterdir())
    print(f"staging leftovers in TMPDIR: {leftovers}")
    assert not leftovers
    print("all offline end-to-end checks passed; nothing was submitted")


if __name__ == "__main__":
    main()
