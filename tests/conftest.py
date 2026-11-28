"""Fixtures shared by the suite; the fakes live in ``fakes.py``."""

from __future__ import annotations

from typing import Any

import pytest

try:
    from _bootstrap import PLUGIN
except pytest.skip.Exception as exc:
    # Hermes Agent is not available: every test module imports ``_bootstrap``
    # itself and is skipped with the reason, and the hook below also skips the
    # one module that deliberately runs without Hermes (``test_bootstrap``).
    PLUGIN = None
    _NO_HERMES_REASON = str(exc)
else:
    _NO_HERMES_REASON = ""


def pytest_collection_modifyitems(config, items):
    """Without Hermes, skip every collected test with the same clear reason.

    Test modules skip at import (``_bootstrap``) before any fixture runs; this
    hook covers the modules that do not import it, so a bare ``pytest tests``
    is all-skipped with one reason and exit 0 instead of fixture errors.
    """
    if PLUGIN is None:
        skip = pytest.mark.skip(reason=_NO_HERMES_REASON)
        for item in items:
            item.add_marker(skip)


def pytest_sessionfinish(session, exitstatus):
    """Without Hermes every module is skipped; that is a clean skip, not "no tests" (5)."""
    if PLUGIN is None and exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED:
        session.exitstatus = pytest.ExitCode.OK


@pytest.fixture(scope="session")
def plugin():
    return PLUGIN


@pytest.fixture(scope="session")
def modules():
    return {
        "settings": PLUGIN.settings,
        "catalog": PLUGIN.catalog,
        "errors": PLUGIN.errors,
        "api": PLUGIN.api_client,
        "cli": PLUGIN.cli_runner,
        "providers": PLUGIN.providers,
        "commands": PLUGIN.commands,
    }


@pytest.fixture(autouse=True)
def no_live_secret(monkeypatch):
    """Never read the operator's real API key while testing."""
    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lambda name: "")
    return None


@pytest.fixture(autouse=True)
def no_host_config(monkeypatch):
    """Never read the operator's real config.yaml: no host image/video model by default."""
    monkeypatch.setattr(PLUGIN.settings, "_host_model", lambda kind: "", raising=False)
    return None


@pytest.fixture(autouse=True)
def no_real_cli_probe(monkeypatch):
    """``status`` and ``doctor`` probe the CLI; a test must never spawn the binary.

    The stub keeps the real contract: no binary reads as "not found", a binary
    that exists reads as ready. ``--version`` is stubbed to nothing (doctor then
    prints the path alone); the doctor tests script both themselves.
    """

    def readiness(settings: Any):
        if not settings.binary:
            return None
        return PLUGIN.cli_runner.Readiness("ready", "not probed in tests")

    monkeypatch.setattr(PLUGIN.commands, "_cli_readiness", readiness)
    monkeypatch.setattr(PLUGIN.commands, "_cli_version", lambda binary: "")
    return None


class NoSpawnCLI:
    """A discovery CLI that admits it was asked and answers nothing usable.

    Model discovery is allowed to spawn only in ``models --refresh``, the setup
    wizard and a CLI-route ``generate()``; no test may reach the real binary, so
    the autouse fixture below installs this. Tests that want a scripted list
    replace ``discovery.cli_for`` themselves.
    """

    def __init__(self, settings: Any = None) -> None:
        self.settings = settings

    def list_models(self, **kwargs: Any):
        raise PLUGIN.errors.HiggsfieldError("tests never spawn", "missing_dependency")

    def version(self, **kwargs: Any):
        raise PLUGIN.errors.HiggsfieldError("tests never spawn", "missing_dependency")

    def model_schema(self, model_id: str, **kwargs: Any):
        raise PLUGIN.errors.HiggsfieldError("tests never spawn", "missing_dependency")


@pytest.fixture(autouse=True)
def isolated_model_cache(monkeypatch, tmp_path):
    """Discovery reads a per-test Hermes home, never the operator's real cache."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))
    return None


@pytest.fixture(autouse=True)
def no_discovery_spawn(monkeypatch):
    """A discovered model's list or schema is never read from a real binary in tests.

    Tolerates a run without Hermes (``PLUGIN`` is ``None`` there and every test
    skips): the fixture still has to not explode while collecting.
    """
    discovery = getattr(PLUGIN, "discovery", None) if PLUGIN is not None else None
    if discovery is None:
        return None
    monkeypatch.setattr(discovery, "cli_for", lambda settings: NoSpawnCLI(settings))
    return None


@pytest.fixture
def getter(monkeypatch):
    """A ``Settings.load``-compatible getter over a dict.

    ``api_key`` is not a config value any more: the key lives in the secret
    scope, so a dict entry is routed there to exercise the real path.
    """

    def make(values: dict[str, Any] | None = None):
        data = dict(values or {})
        key = str(data.pop("api_key", "") or "")
        monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lambda name, _key=key: _key)

        def get(key: str, default: Any = None) -> Any:
            return data.get(key, default)

        get.data = data  # type: ignore[attr-defined]
        return get

    return make
