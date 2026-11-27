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


def test_auto_without_a_key_never_uses_the_cli_login(getter, monkeypatch):
    """SF4 / catalog rule 11: the host-wide CLI login is opt-in (auth_mode cli) only."""
    monkeypatch.setattr(settings_mod.shutil, "which", lambda name: "/usr/bin/higgsfield")
    mode, reason = _settings(getter).availability()
    assert mode is None
    assert "/usr/bin/higgsfield" in reason
    assert "`hermes higgsfield mode cli`" in reason and "`/higgsfield mode cli`" in reason
    assert "host-wide" in reason and "every Hermes profile on this machine" in reason
    assert "not profile-scoped" in reason


def test_auto_without_a_key_has_the_api_catalog(getter, monkeypatch):
    """Unavailable auto shows the models it would run once a key is stored."""
    monkeypatch.setattr(settings_mod.shutil, "which", lambda name: "/usr/bin/higgsfield")
    settings = _settings(getter)
    assert settings.route_hint == "api"
    assert settings.resolve_model("image").id == catalog.API_DEFAULT_IMAGE
    assert _settings(getter, auth_mode="cli").route_hint == "cli"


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


def test_a_windows_executable_needs_no_posix_execute_bits(getter, tmp_path, monkeypatch):
    """On Windows ``.exe`` files have no POSIX execute bits but are runnable (C13)."""
    from types import SimpleNamespace

    binary = tmp_path / "higgsfield.exe"
    binary.write_text("MZ")
    binary.chmod(0o644)
    # Replace only the plugin module's view of the platform: patching the real
    # ``os.name`` would make pathlib build a WindowsPath on this POSIX host.
    monkeypatch.setattr(settings_mod, "os", SimpleNamespace(name="nt"), raising=False)
    settings = _settings(getter, auth_mode="cli", cli_path=str(binary))
    assert settings.binary == str(binary)


def _executable(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n")
    path.chmod(0o755)
    return path


def test_a_home_relative_cli_path_is_returned_expanded(getter, tmp_path, monkeypatch):
    """SF3: a "~" path passes the check, so it must also be spawnable (no shell expands it)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    binary = _executable(tmp_path / "bin" / "higgsfield")
    settings = _settings(getter, auth_mode="cli", cli_path="~/bin/higgsfield")
    assert settings.binary == str(binary.resolve())
    assert settings.availability() == ("cli", f"CLI mode (forced): {binary.resolve()}.")


def test_a_relative_cli_path_is_returned_absolute(getter, tmp_path, monkeypatch):
    binary = _executable(tmp_path / "tools" / "higgsfield")
    link = tmp_path / "hf-link"
    link.symlink_to(binary)
    monkeypatch.chdir(tmp_path)
    assert _settings(getter, auth_mode="cli", cli_path="tools/higgsfield").binary == str(
        binary.resolve()
    )
    assert _settings(getter, auth_mode="cli", cli_path="hf-link").binary == str(binary.resolve())


def test_unknown_auth_mode_falls_back_to_auto(getter):
    assert _settings(getter, auth_mode="mcp").auth_mode == "auto"


def test_timeouts_are_floored_and_coerced(getter):
    settings = _settings(getter, image_timeout_s="abc", video_timeout_s=1, max_cost_usd=-3)
    assert settings.image_timeout_s == 300.0
    assert settings.video_timeout_s == 30.0
    assert settings.max_cost_usd == 0.0


def _cli_settings(getter, monkeypatch, host_image="", **values):
    monkeypatch.setattr(settings_mod, "_host_model", lambda kind: host_image if kind == "image" else "")
    return settings_mod.Settings.load(getter({"auth_mode": "cli", **values}), use_secret_scope=False)


def test_the_requested_model_beats_the_host_model_and_the_plugin_setting(getter, monkeypatch):
    settings = _cli_settings(getter, monkeypatch, host_image="seedream_v4_5", image_model="nano_banana_2")
    assert settings.resolve_model("image", "gpt_image_2_5").id == "gpt_image_2_5"


def test_the_host_model_beats_the_plugin_setting(getter, monkeypatch):
    # B1: Hermes passes `<kind>_gen.model` to generate() and builds the schema from it.
    settings = _cli_settings(getter, monkeypatch, host_image="seedream_v4_5", image_model="nano_banana_2")
    assert settings.resolve_model("image").id == "seedream_v4_5"
    assert settings.host_override("image") == "seedream_v4_5"


def test_foreign_requested_and_host_ids_fall_through_to_the_plugin_setting(getter, monkeypatch):
    settings = _cli_settings(
        getter, monkeypatch, host_image="fal-ai/flux-2-pro", image_model="nano_banana_2"
    )
    assert settings.resolve_model("image", "google/gemini-2.5-flash-image").id == "nano_banana_2"
    assert settings.host_override("image") == ""  # a foreign host id never overrides


def test_tool_model_used_only_when_empty_setting(getter):
    get = getter({"auth_mode": "cli"})
    settings = settings_mod.Settings.load(get, use_secret_scope=False)
    assert settings.resolve_model("image", "seedream_v4_5").id == "seedream_v4_5"


def test_the_host_model_stands_in_when_no_model_is_requested(getter, monkeypatch):
    monkeypatch.setattr(settings_mod, "_host_model", lambda kind: "seedream_v4_5" if kind == "image" else "")
    settings = settings_mod.Settings.load(getter({"auth_mode": "cli"}), use_secret_scope=False)
    assert settings.resolve_model("image").id == "seedream_v4_5"
    assert settings.resolve_model("video").id == catalog.CLI_DEFAULT_VIDEO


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


def test_a_config_api_key_is_ignored_even_when_the_getter_returns_it(monkeypatch):
    # The conftest getter pops ``api_key`` into the secret scope; this one does
    # not, so a config-file key really is offered to Settings.load.
    values = {"auth_mode": "api", "api_key": "kid:fromconfigfile"}
    monkeypatch.setattr(settings_mod, "get_secret_str", lambda name: "")
    settings = settings_mod.Settings.load(lambda key, default=None: values.get(key, default))
    assert settings.api_key == ""
    assert settings.mode is None


def _unscoped(name, *args):
    from agent.secret_scope import UnscopedSecretError

    raise UnscopedSecretError(name, "test: no scope installed")


@pytest.mark.parametrize("auth_mode", ["auto", "api"])
def test_an_unscoped_secret_never_falls_back_to_the_cli(getter, monkeypatch, auth_mode):
    get = getter({"auth_mode": auth_mode})
    monkeypatch.setattr(settings_mod, "get_secret_str", _unscoped)
    monkeypatch.setattr(settings_mod.shutil, "which", lambda name: "/usr/bin/higgsfield")
    settings = settings_mod.Settings.load(get)
    mode, reason = settings.availability()
    assert mode is None  # not "cli": that login may bill another profile's plan
    assert "secret scope unavailable" in reason.lower()
    assert "hermes gateway restart" in reason  # Hermes' own actionable sentence


def test_an_unscoped_secret_still_allows_a_forced_cli_route(getter, monkeypatch):
    get = getter({"auth_mode": "cli"})
    monkeypatch.setattr(settings_mod, "get_secret_str", _unscoped)
    monkeypatch.setattr(settings_mod.shutil, "which", lambda name: "/usr/bin/higgsfield")
    assert settings_mod.Settings.load(get).mode == "cli"


def test_other_secret_errors_are_not_swallowed(getter, monkeypatch):
    get = getter({})

    def broken(name, *args):
        raise RuntimeError("secret backend exploded")

    monkeypatch.setattr(settings_mod, "get_secret_str", broken)
    with pytest.raises(RuntimeError, match="exploded"):
        settings_mod.Settings.load(get)


def test_a_cli_path_that_cannot_be_stat_ed_is_not_a_binary(getter, tmp_path, monkeypatch):
    import pathlib

    binary = tmp_path / "higgsfield"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    monkeypatch.setattr(pathlib.Path, "is_file", lambda self: True)

    def denied(self, *args, **kwargs):
        raise PermissionError("stat denied")

    monkeypatch.setattr(pathlib.Path, "stat", denied)
    settings = _settings(getter, auth_mode="cli", cli_path=str(binary))
    assert settings.binary is None
    assert settings.mode is None


@pytest.mark.parametrize("kind", ["image", "video"])
def test_every_route_has_a_default_model(kind):
    for settings in (
        settings_mod.Settings(auth_mode="api", api_key="kid:secret"),
        settings_mod.Settings(auth_mode="cli"),
    ):
        assert settings.resolve_model(kind).id == catalog.default_model(
            settings.mode, kind
        )
def test_a_cap_that_cannot_be_read_is_an_error_not_free(getter):
    """A typo must not turn a spending cap off: 0 means off, "ten" means broken."""
    for raw in ("ten", "5 USD", float("inf"), -3):
        settings = _settings(getter, auth_mode="api", max_cost_usd=raw)
        assert settings.max_cost_usd == 0.0
        assert "max_cost_usd" in settings.cap_error
    assert _settings(getter, auth_mode="api", max_cost_usd=5).cap_error == ""


def test_a_broken_credit_cap_is_an_error_too(getter):
    settings = _settings(getter, auth_mode="cli", max_credits="plenty")
    assert settings.max_credits == 0.0
    assert "max_credits" in settings.cap_error


def test_the_cli_route_never_reads_the_api_key(monkeypatch):
    """A forced CLI route bills the plan; an unreadable secret scope must not matter."""

    def boom(name):
        raise AssertionError("the CLI route must not read the API key")

    monkeypatch.setattr(settings_mod, "get_secret_str", boom)
    settings = settings_mod.Settings.load(lambda key, default=None: {"auth_mode": "cli"}.get(key, default))
    assert settings.api_key == "" and settings.secret_error == ""
