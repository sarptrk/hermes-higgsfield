"""The cheap questions never spawn the CLI — proved in a subprocess.

``tests/_no_spawn_probe.py`` blocks ``subprocess``/``exec`` before importing the
plugin, then calls ``is_available``, ``list_models``, ``capabilities``,
``get_setup_schema`` and ``default_model`` on both providers, plus ``import`` and
``register``. Any spawn — a refresh that should not happen, a readiness probe, a
version check — turns into an assertion failure there, and a fake binary on
``PATH`` writes a marker if something slips past the guards.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

from _bootstrap import PLUGIN  # noqa: F401 - importing it skips this module without Hermes

ROOT = Path(__file__).resolve().parent.parent
PROBE = Path(__file__).resolve().parent / "_no_spawn_probe.py"
TESTS = Path(__file__).resolve().parent


def test_import_and_the_cheap_questions_never_spawn(tmp_path):
    binary = tmp_path / "bin" / "higgsfield"
    binary.parent.mkdir(parents=True)
    marker = tmp_path / "spawned.txt"
    binary.write_text(f"#!/bin/sh\necho ran >> {marker}\nexit 1\n", encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("HIGGSFIELD_API_KEY", "HIGGSFIELD_WORKSPACE_ID")
    }
    env.update(
        {
            "PROBE_MARKER": str(marker),
            "PROBE_TESTS_DIR": str(TESTS),
            "PROBE_BINARY": str(binary),
            "PATH": f"{binary.parent}{os.pathsep}{env.get('PATH', '')}",
            "HERMES_HOME": str(tmp_path / "hermes-home"),
        }
    )
    done = subprocess.run(
        [sys.executable, str(PROBE)],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert done.returncode == 0, f"probe failed:\n{done.stdout}\n{done.stderr}"
    assert "no-spawn-ok" in done.stdout
    assert not marker.exists(), "the higgsfield binary was executed"
