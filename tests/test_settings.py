"""Route resolution and model precedence: all offline decisions."""

from __future__ import annotations

import pytest
from _bootstrap import PLUGIN

settings_mod = PLUGIN.settings
catalog = PLUGIN.catalog


def _settings(getter, **values):
    """Settings built the way production builds them, key from the secret scope."""
    return settings_mod.Settings.load(getter(values))


def test_auto_prefers_the_key(getter, tmp_path, monkeypatch):
    monkeypatch.setattr(settings_mod.shutil, "which", lambda name: "/usr/bin/higgsfield")
    settings = _settings(getter, api_key="kid:secret")
    assert settings.mode == "api"
    assert "key present" in settings.availability()[1]


def test_auto_falls_back_to_the_binary(getter, monkeypatch):
    monkeypatch.setattr(settings_mod.shutil, "which", lambda name: "/usr/bin/higgsfield")
    settings = _settings(getter)
    assert settings.mode == "cli"
    assert "/usr/bin/higgsfield" in settings.availability()[1]


def test_nothing_configured_is_unavailable(getter, monkeypatch):
    monkeypatch.setattr(settings_mod.shutil, "which", lambda name: None)
    mode, reason = _settings(getter).availability()
    assert mode is None
    assert "hermes higgsfield setup" in reason


def test_forced_api_without_key_is_unavailable(getter, monkeypatch):
    monkeypatch.setattr(settings_mod.shutil, "which", lambda name: "/usr/bin/higgsfield")
    mode, reason = _settings(getter, auth_mode="api").availability()
    assert mode is None
    assert "no key" in reason


def test_forced_cli_without_binary_is_unavailable(getter):
    mode, reason = _settings(getter, auth_mode="cli", cli_path="/nope/higgsfield").availability()
    assert mode is None
    assert "npm install -g @higgsfield/cli" in reason


def test_cli_path_setting_must_be_executable(getter, tmp_path):
    binary = tmp_path / "higgsfield"
    binary.write_text("#!/bin/sh\n")
    settings = _settings(getter, auth_mode="cli", cli_path=str(binary))
    assert settings.binary is None  # not executable yet
    binary.chmod(0o755)
    settings = _settings(getter, auth_mode="cli", cli_path=str(binary))
    assert settings.binary == str(binary)


def test_unknown_auth_mode_falls_back_to_auto(getter):
    assert _settings(getter, auth_mode="mcp").auth_mode == "auto"


def test_timeouts_are_floored_and_coerced(getter):
    settings = _settings(getter, image_timeout_s="abc", video_timeout_s=1, max_cost_usd=-3)
    assert settings.image_timeout_s == 300.0
    assert settings.video_timeout_s == 30.0
    assert settings.max_cost_usd == 0.0


def test_plugin_setting_wins_over_the_tool_model(getter):
    get = getter(
        {
            "auth_mode": "cli",
            "cli_path": "",
            "image_model": "nano_banana_2",
            "video_model": "kling3_0",
        }
    )
    settings = settings_mod.Settings.load(get, use_secret_scope=False)
    assert settings.resolve_model("image", "gpt_image_2_5").id == "nano_banana_2"
    assert settings.resolve_model("video", "seedance_2_5").id == "kling3_0"


def test_tool_model_used_only_when_empty_setting(getter):
    get = getter({"auth_mode": "cli"})
    settings = settings_mod.Settings.load(get, use_secret_scope=False)
    assert settings.resolve_model("image", "seedream_v4_5").id == "seedream_v4_5"


def test_foreign_model_id_is_ignored(getter):
    get = getter({"auth_mode": "cli"})
    settings = settings_mod.Settings.load(get, use_secret_scope=False)
    # An OpenRouter slug under image_gen.model must never reach Higgsfield.
    assert settings.resolve_model("image", "google/gemini-2.5-flash-image").id == (
        catalog.CLI_DEFAULT_IMAGE
    )


def test_model_id_from_the_other_route_is_ignored(getter):
    get = getter({"auth_mode": "api", "api_key": "kid:secret"})
    settings = settings_mod.Settings.load(get)
    assert settings.mode == "api"
    assert settings.resolve_model("image", "gpt_image_2_5").id == catalog.API_DEFAULT_IMAGE


def test_model_params_override_catalog_defaults(getter):
    get = getter({"auth_mode": "cli", "model_params": {"kling3_0": {"mode": "pro"}}})
    settings = settings_mod.Settings.load(get, use_secret_scope=False)
    spec = settings.resolve_model("video", "kling3_0")
    assert settings.extra_params(spec)["mode"] == "pro"
    assert settings.extra_params(spec)["sound"] == "on"


def test_key_masking_never_shows_the_secret(getter):
    settings = _settings(getter, api_key="abcdef12:supersecret")
    assert settings.masked_key() == "abcd…12"
    assert "supersecret" not in settings.masked_key()


def test_the_key_is_read_only_from_the_secret_scope(getter, monkeypatch):
    get = getter({"api_key": "kid:fromconfigfile"})
    monkeypatch.setattr(settings_mod, "get_secret_str", lambda name: "kid:fromscope")
    assert settings_mod.Settings.load(get).api_key == "kid:fromscope"
    assert settings_mod.Settings.load(get, use_secret_scope=False).api_key == ""


@pytest.mark.parametrize("kind", ["image", "video"])
def test_every_route_has_a_default_model(kind):
    for settings in (
        settings_mod.Settings(auth_mode="api", api_key="kid:secret"),
        settings_mod.Settings(auth_mode="cli"),
    ):
        assert settings.resolve_model(kind).id == catalog.default_model(
            settings.mode, kind
        )
