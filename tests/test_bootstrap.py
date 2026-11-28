"""The suite and the scripts find Hermes without a hard-coded path, and skip cleanly without it.

This module does not import ``_bootstrap``, so it also runs where Hermes is missing.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_pytest_addopts_does_not_silence_the_summary():
    """A bare ``pytest tests`` must print ``N passed``, not only dots (C14)."""
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    ini = config["tool"]["pytest"]["ini_options"]
    assert "addopts" not in ini, (
        "addopts adds to the command line: with `pytest -q` it becomes -qq and "
        "hides the summary and skip reasons"
    )


def test_code_comments_credit_evidence_not_a_person():
    """A public repo attributes decisions to evidence, not to a first name (C16)."""
    person = "Sar" + "p"  # split so this check does not match itself
    offenders = sorted(
        str(path.relative_to(ROOT))
        for path in ROOT.rglob("*.py")
        if ".git" not in path.parts
        and "__pycache__" not in path.parts
        and person in path.read_text(encoding="utf-8", errors="replace")
    )
    assert offenders == [], f"first name in code: {offenders}"


def _finder():
    spec = importlib.util.spec_from_file_location("hf_src_finder_under_test", ROOT / "scripts" / "_hermes_src.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_tree(base: Path) -> Path:
    (base / "agent").mkdir(parents=True)
    (base / "hermes_cli").mkdir()
    (base / "hermes_cli" / "__init__.py").write_text("")
    return base


def test_hermes_src_env_wins(tmp_path):
    tree = _fake_tree(tmp_path / "hermes")
    path, how = _finder().find_hermes_src({"HERMES_SRC": str(tree)}, find_spec=lambda name: None)
    assert path == tree.resolve()
    assert "HERMES_SRC" in how


def test_a_wrong_hermes_src_is_reported_not_guessed(tmp_path):
    installed = _fake_tree(tmp_path / "installed")
    spec = SimpleNamespace(origin=str(installed / "hermes_cli" / "__init__.py"),
                           submodule_search_locations=[str(installed / "hermes_cli")])
    path, how = _finder().find_hermes_src({"HERMES_SRC": str(tmp_path / "nope")}, find_spec=lambda name: spec)
    assert path is None
    assert "is not a Hermes Agent checkout" in how


def test_the_installed_package_is_the_fallback(tmp_path):
    installed = _fake_tree(tmp_path / "installed")
    spec = SimpleNamespace(origin=str(installed / "hermes_cli" / "__init__.py"),
                           submodule_search_locations=[str(installed / "hermes_cli")])
    path, how = _finder().find_hermes_src({}, find_spec=lambda name: spec)
    assert path == installed.resolve()
    assert "installed hermes_cli" in how


def test_nothing_found_says_how_to_fix_it():
    def missing(name):
        raise ModuleNotFoundError(name)

    path, how = _finder().find_hermes_src({}, find_spec=missing)
    assert path is None
    assert "HERMES_SRC" in how and "install Hermes Agent" in how


_NO_HERMES = textwrap.dedent(
    """
    import sys

    class _NoHermes:
        BLOCKED = {"agent", "hermes_cli", "tools", "hermes_constants", "hermes_agent"}

        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] in self.BLOCKED:
                raise ModuleNotFoundError(f"No module named {name!r} (blocked by the test)")
            return None

    sys.meta_path.insert(0, _NoHermes())
    import pytest
    sys.exit(pytest.main(sys.argv[1:]))
    """
)


_CHILD_ENV = "HF_BOOTSTRAP_NO_HERMES_CHILD"


@pytest.mark.skipif(
    os.environ.get(_CHILD_ENV) == "1",
    reason="this is the subprocess the parent test started",
)
def test_the_suite_skips_cleanly_without_hermes():
    """Off-host: no HERMES_SRC, no installed Hermes -> every test skipped, no errors (review #2 SF7)."""
    env = {key: value for key, value in os.environ.items() if key not in ("HERMES_SRC", "HIGGSFIELD_API_KEY")}
    # The full directory, including this file: before the conftest fix its seven
    # tests errored on ``PLUGIN`` being ``None`` (exit 1) instead of skipping.
    env[_CHILD_ENV] = "1"
    done = subprocess.run(
        [sys.executable, "-c", _NO_HERMES, str(ROOT / "tests"), "-q", "-rs", "-p", "no:cacheprovider",
         "-o", "addopts="],
        capture_output=True, text=True, env=env, cwd=str(ROOT), timeout=120,
    )
    out = done.stdout + done.stderr
    assert done.returncode == 0, out[-3000:]
    assert "skipped" in out, out[-3000:]
    assert "passed" not in out and "error" not in out.lower(), out[-3000:]
    assert "hermes-higgsfield tests need Hermes Agent" in out, out[-3000:]
    assert "tests/test_bootstrap.py" in out, out[-3000:]
