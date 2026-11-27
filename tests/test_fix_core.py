"""Regression tests for the core fix plan (T1): router, provider, settings, catalog.

Each section names the audit ids it covers. Everything runs on the fakes from
``fakes.py``: no network, no subprocess, no secret.
"""

from __future__ import annotations

import pytest
from _bootstrap import PLUGIN
from fakes import FakeResponse, FakeSession

providers = PLUGIN.providers
api_mod = PLUGIN.api_client
catalog = PLUGIN.catalog
settings_mod = PLUGIN.settings
auto = PLUGIN.auto


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def patch_api(monkeypatch, script):
    """A scripted API transport; ``session.built`` counts the clients the provider built."""
    session = FakeSession(script)
    session.built = 0
    clock = Clock()

    def factory(api_key, **kwargs):
        session.built += 1
        return api_mod.HiggsfieldAPI(
            api_key,
            session=session,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
            jitter=lambda: 0.0,
        )

    monkeypatch.setattr(providers, "HiggsfieldAPI", factory)
    monkeypatch.setattr(
        providers, "save_url_image", lambda url, prefix="image": f"/cache/{prefix}.png"
    )
    monkeypatch.setattr(
        providers, "save_url_video", lambda url, prefix="video": f"/cache/{prefix}.mp4"
    )
    return session


def api_settings(getter, **extra):
    return getter({"auth_mode": "api", "api_key": "kid:secret", **extra})


def cli_settings(getter, **extra):
    return getter({"auth_mode": "cli", **extra})


def submit_ok(request_id: str = "r1"):
    return FakeResponse(200, {"request_id": request_id, "status_url": "https://api/status"})


def image_job(url: str = "https://cdn/out.png", **extra):
    return FakeResponse(200, {"status": "completed", "images": [{"url": url}], **extra})


def video_job(url: str = "https://cdn/out.mp4", **extra):
    return FakeResponse(200, {"status": "completed", "video": {"url": url}, **extra})


# -- A1 / F1 / C1: an unreadable USD cap refuses on the API route -----------

UNREADABLE_CAPS = [
    pytest.param("ten", id="word"),
    pytest.param(-1, id="negative"),
    pytest.param("inf", id="inf-string"),
    pytest.param(float("inf"), id="inf-float"),
]


@pytest.mark.parametrize("cap", UNREADABLE_CAPS)
def test_api_image_refuses_on_an_unreadable_usd_cap(monkeypatch, getter, cap):
    session = patch_api(monkeypatch, [])
    provider = providers.HiggsfieldImageProvider(api_settings(getter, max_cost_usd=cap))
    result = provider.generate("a poster", "landscape")
    assert result["success"] is False, result
    assert result["error_type"] == "cost_limit"
    assert "max_cost_usd" in result["error"]
    assert session.calls == []
    assert session.built == 0


@pytest.mark.parametrize("cap", UNREADABLE_CAPS)
def test_api_video_refuses_on_an_unreadable_usd_cap(monkeypatch, getter, cap):
    session = patch_api(monkeypatch, [])
    provider = providers.HiggsfieldVideoProvider(api_settings(getter, max_cost_usd=cap))
    result = provider.generate("waves", aspect_ratio="16:9")
    assert result["success"] is False, result
    assert result["error_type"] == "cost_limit"
    assert "max_cost_usd" in result["error"]
    assert session.calls == []
    assert session.built == 0


def test_api_refuses_on_an_unreadable_credit_cap_too(monkeypatch, getter):
    """The broken key may be the *other* cap: still no unchecked spend."""
    session = patch_api(monkeypatch, [])
    image = providers.HiggsfieldImageProvider(api_settings(getter, max_credits="lots"))
    video = providers.HiggsfieldVideoProvider(api_settings(getter, max_credits="lots"))
    for result in (image.generate("a poster"), video.generate("waves")):
        assert result["success"] is False, result
        assert result["error_type"] == "cost_limit"
        assert "max_credits" in result["error"]
    assert session.calls == []
    assert session.built == 0


# -- A15: bool caps and non-finite timeouts ---------------------------------


@pytest.mark.parametrize("key", ["max_cost_usd", "max_credits"])
@pytest.mark.parametrize("value", [True, False], ids=["true", "false"])
def test_a_yaml_boolean_is_not_a_cap(getter, key, value):
    """``max_cost_usd: true`` used to become a silent $1.00 cap (bool is an int)."""
    settings = settings_mod.Settings.load(getter({key: value}))
    assert settings.cap_error
    assert key in settings.cap_error
    assert getattr(settings, key) == 0.0


def test_a_boolean_cap_refuses_generation(monkeypatch, getter):
    session = patch_api(monkeypatch, [])
    provider = providers.HiggsfieldImageProvider(api_settings(getter, max_cost_usd=True))
    result = provider.generate("a poster")
    assert result["success"] is False
    assert result["error_type"] == "cost_limit"
    assert session.calls == [] and session.built == 0


@pytest.mark.parametrize("raw", ["inf", float("inf"), "-inf", "nan", float("nan")])
def test_timeouts_stay_finite(getter, raw):
    settings = settings_mod.Settings.load(
        getter(
            {
                "image_timeout_s": raw,
                "video_timeout_s": raw,
                "cli_timeout_s": raw,
                "model_cache_ttl_hours": raw,
            }
        )
    )
    import math

    for value in (
        settings.image_timeout_s,
        settings.video_timeout_s,
        settings.cli_timeout_s,
        settings.model_cache_ttl_hours,
    ):
        assert math.isfinite(value)
    # An unreadable timeout falls back to its default, it is not stretched.
    assert settings.video_timeout_s == 900.0
    assert settings.image_timeout_s == 300.0
    assert settings.cli_timeout_s == 1200.0


# -- A13 / C10 (settings half): both cap errors are kept --------------------


def test_both_cap_errors_are_kept_and_name_their_keys(getter):
    settings = settings_mod.Settings.load(
        getter({"max_cost_usd": "ten", "max_credits": "lots"})
    )
    error = settings.cap_error
    assert error.startswith("max_cost_usd")
    assert "; max_credits" in error  # joined with "; ", each naming its key
    assert "'ten'" in error and "'lots'" in error


def test_a_single_cap_error_names_only_its_own_key(getter):
    only_credits = settings_mod.Settings.load(getter({"max_credits": "lots"}))
    assert only_credits.cap_error.startswith("max_credits")
    assert "max_cost_usd" not in only_credits.cap_error
    only_usd = settings_mod.Settings.load(getter({"max_cost_usd": -1}))
    assert only_usd.cap_error.startswith("max_cost_usd")
    assert "max_credits" not in only_usd.cap_error
    assert settings_mod.Settings.load(getter({})).cap_error == ""
