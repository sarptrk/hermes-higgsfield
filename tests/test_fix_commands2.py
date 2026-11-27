"""Second round of command-layer fixes: C4, C5, C8, C9, C10, C14.

Each test pins the behaviour named by its finding, so a regression fails here
first. C15 lives in ``cli_runner.readiness`` and is reported as blocked.
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
import types

import pytest
from _bootstrap import PLUGIN, ROOT
from fakes import FakeCtx

auto = PLUGIN.auto
commands = PLUGIN.commands


def run(argv, ctx=None):
    ctx = ctx or FakeCtx()
    return commands.dispatch(argv, ctx=ctx, get=ctx.get_config, interactive=False)


def doctor(monkeypatch, ctx, key="kid:secret"):
    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lambda name: key)
    return run(["doctor"], ctx=ctx)


def block(text, needle):
    """One wrapped check line: the line holding ``needle`` and its continuations."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if needle in line)
    out = [lines[start]]
    for line in lines[start + 1:]:
        if not line.startswith("  "):
            break
        out.append(line)
    return " ".join(out)


# -- C4: `auto explain` forecasts the configured quality --------------------


def test_auto_explain_uses_the_configured_quality():
    ctx = FakeCtx(
        {
            "auth_mode": "api",
            "image_model": "auto",
            "auto_quality": "high",
            "max_cost_usd": 1.5,
        }
    )
    text = run(["auto", "explain", "image"], ctx)
    settings = PLUGIN.settings.Settings.load(ctx.get_config)
    high = auto.choose(
        "image", auto.Requirements(), settings.models("image"),
        cap_usd=1.5, quality="high",
    )
    standard = auto.choose(
        "image", auto.Requirements(), settings.models("image"),
        cap_usd=1.5, quality="standard",
    )
    assert high.model_id != standard.model_id  # the test discriminates
    assert "quality high" in text
    assert f"Pick: {high.model_id}" in text


# -- C5: pressing Enter in the wizard keeps `auto` --------------------------


def test_setup_wizard_defaults_to_auto_when_auto_is_configured(monkeypatch):
    seen: dict[str, object] = {}
    setup = types.ModuleType("hermes_cli.setup")
    parent = types.ModuleType("hermes_cli")
    config = types.ModuleType("hermes_cli.config")

    def prompt_choice(question, options, default=0, description=None):
        seen["labels"] = list(options)
        seen["default"] = default
        return default  # what pressing Enter does

    setup.prompt_choice = prompt_choice
    setup.prompt_yes_no = lambda question, default=True, description=None: False
    setup.prompt = lambda question, default=None, password=False: ""
    config.set_config_value = lambda key, value: None
    for name, module in (
        ("hermes_cli", parent), ("hermes_cli.setup", setup),
        ("hermes_cli.config", config),
    ):
        monkeypatch.setitem(sys.modules, name, module)
        setattr(parent, name.split(".")[-1], module)
    monkeypatch.setattr(commands, "_auto_available", lambda: True)

    ctx = FakeCtx({"auth_mode": "api", "image_model": "auto"})
    settings = PLUGIN.settings.Settings.load(ctx.get_config)
    commands._pick_model(ctx, settings, "image", "api")
    assert seen["labels"][0].startswith("auto")
    assert seen["default"] == 0
    assert ctx.writes == {"image_model": "auto"}


# -- C8: status never calls a blocking cap "ignored" -----------------------


def test_status_does_not_call_a_blocking_cap_ignored():
    ctx = FakeCtx(
        {"auth_mode": "api", "max_cost_usd": 0.5, "max_credits": "ten"}
    )
    text = run(["status"], ctx)
    assert "ignored" not in text.lower()
    line = block(text, "Cost cap:")
    assert line.startswith("Cost cap: BROKEN")
    assert "max_credits" in line
    assert "refused" in line


# -- C10: doctor's cap fix names the key that is broken --------------------


def test_doctor_fix_names_the_broken_cap(monkeypatch):
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    ctx = FakeCtx(
        {"auth_mode": "api", "max_cost_usd": 0.5, "max_credits": "ten"}
    )
    text = doctor(monkeypatch, ctx)
    line = block(text, "Cost cap:")
    assert line.startswith("✗ Cost cap")
    fix = line.split("fix:", 1)[1]
    assert "max_credits" in fix
    assert "max_cost_usd" not in fix  # that key is fine; don't tell the user to rewrite it


def test_doctor_fix_names_both_broken_caps(monkeypatch):
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    ctx = FakeCtx(
        {"auth_mode": "api", "max_cost_usd": "ten", "max_credits": "lots"}
    )
    text = doctor(monkeypatch, ctx)
    fix = block(text, "Cost cap:").split("fix:", 1)[1]
    assert "max_cost_usd" in fix
    assert "max_credits" in fix


# -- C14: doctor --refresh says when it refreshed nothing ------------------


def test_doctor_refresh_says_when_it_did_nothing(monkeypatch):
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lambda name: "kid:secret")
    text = run(["doctor", "--refresh"], FakeCtx({"auth_mode": "api", "max_cost_usd": 0.5}))
    assert "the API catalog is fixed" in text


def test_doctor_refresh_says_when_discovery_is_off(monkeypatch):
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    monkeypatch.setattr(PLUGIN.discovery, "cli_for", lambda settings: pytest.fail("spawned"))
    ctx = FakeCtx(
        {"auth_mode": "cli", "model_cache_ttl_hours": 0, "max_credits": 10}
    )
    text = run(["doctor", "--refresh"], ctx)
    assert "model discovery is off" in text


# -- C9: the smoke script's `auto` router sees the real settings -----------


def load_smoke():
    spec = importlib.util.spec_from_file_location(
        "live_smoke_commands2", ROOT / "scripts" / "live_smoke.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def smoke_setup(monkeypatch, settings_values, argv):
    """The script module plus a plugin stand-in and parsed args, no config file."""
    smoke = load_smoke()
    monkeypatch.setattr(smoke, "read_plugin_settings", lambda home: dict(settings_values))
    args = smoke.build_parser().parse_args([*argv, "--hermes-home", "/unused"])
    plugin = types.SimpleNamespace(
        __name__=PLUGIN.__name__,
        settings=PLUGIN.settings,
        catalog=PLUGIN.catalog,
    )
    importlib.import_module(f"{PLUGIN.__name__}.auto")
    return smoke, plugin, args


def test_live_smoke_auto_pick_respects_the_cost_cap(monkeypatch, capsys):
    smoke, plugin, args = smoke_setup(
        monkeypatch, {}, ["--route", "api", "--kind", "video", "--model", "auto",
                          "--max-usd", "0.05"])
    model, duration = smoke.pick_model(plugin, args, "api", "video")
    capsys.readouterr()
    if model:
        price = auto.price_of(PLUGIN.catalog.catalog("api", "video")[model], duration)
        assert price.low is None or price.low <= 0.05, price.text


def test_live_smoke_auto_pick_uses_the_configured_quality(monkeypatch, capsys):
    smoke, plugin, args = smoke_setup(
        monkeypatch,
        {"auto_quality": "high", "max_cost_usd": 0.25},
        ["--route", "api", "--kind", "image", "--model", "auto"],
    )
    model, _ = smoke.pick_model(plugin, args, "api", "image")
    capsys.readouterr()
    high = auto.choose(
        "image", auto.Requirements(), PLUGIN.catalog.catalog("api", "image"),
        cap_usd=0.25, quality="high",
    )
    standard = auto.choose(
        "image", auto.Requirements(), PLUGIN.catalog.catalog("api", "image"),
        cap_usd=0.25, quality="standard",
    )
    assert high.model_id != standard.model_id  # the test discriminates
    assert model == high.model_id
