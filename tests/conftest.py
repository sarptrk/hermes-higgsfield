"""Fixtures shared by the suite; the fakes live in ``fakes.py``."""

from __future__ import annotations

from typing import Any

import pytest

try:
    from _bootstrap import PLUGIN
except pytest.skip.Exception:
    # Hermes Agent is not available: every test module imports ``_bootstrap``
    # itself and is skipped with the reason, so the fixtures below never run.
    PLUGIN = None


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
    """``status`` probes the CLI; a test must never spawn the real binary for it."""
    monkeypatch.setattr(
        PLUGIN.commands,
        "_cli_readiness_line",
        lambda settings: "unknown — not probed in tests",
    )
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
