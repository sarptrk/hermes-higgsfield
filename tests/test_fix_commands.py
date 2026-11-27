"""Fixes for the command surfaces: doctor under auto/API-only, and status under auto.

Each test pins the behaviour named by its finding (C2, C3, F5, A9/S3), so a
regression fails here first.
"""

from __future__ import annotations

import pytest
from _bootstrap import PLUGIN
from fakes import FakeCtx

auto = PLUGIN.auto
commands = PLUGIN.commands


def run(argv, ctx=None):
    ctx = ctx or FakeCtx()
    return commands.dispatch(argv, ctx=ctx, get=ctx.get_config, interactive=False)


def script_cli(monkeypatch, *, binary="/usr/bin/higgsfield"):
    """Script the CLI's free reads; ``binary=None`` is an uninstalled CLI."""
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: binary)
    monkeypatch.setattr(
        commands,
        "_cli_readiness",
        lambda settings: None if not binary else PLUGIN.cli_runner.Readiness("ready", "ok"),
    )
    monkeypatch.setattr(commands, "_cli_version", lambda path: "1.2.2", raising=False)


def doctor(monkeypatch, ctx, key="kid:secret"):
    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lambda name: key)
    return run(["doctor"], ctx=ctx)


def check_line(text, label):
    return next(line for line in text.splitlines() if line[2:].startswith(f"{label}:"))


# -- C2: `auto` is a model choice, not an unknown id ------------------------


def test_doctor_accepts_the_router_as_the_configured_model(monkeypatch):
    script_cli(monkeypatch)
    ctx = FakeCtx(
        {
            "auth_mode": "api",
            "image_model": "auto",
            "video_model": "auto",
            "max_cost_usd": 1.5,
        }
    )
    text = doctor(monkeypatch, ctx)
    assert "✗" not in text
    for kind in ("image", "video"):
        line = check_line(text, f"{kind.title()} model")
        assert line.startswith(f"✓ {kind.title()} model: auto (picked per request")
        assert "fallback" in line
    assert commands._doctor_passed(text) is True


def test_doctor_accepts_a_host_that_asks_for_auto(monkeypatch):
    """`image_gen.model: auto` written by hand is a router choice, not a bad id."""
    monkeypatch.setattr(PLUGIN.settings, "_host_model", lambda kind: "auto")
    script_cli(monkeypatch)
    text = doctor(monkeypatch, FakeCtx({"auth_mode": "api", "max_cost_usd": 1.5}))
    line = check_line(text, "Image model")
    assert line.startswith("✓ Image model: auto (picked per request")
    assert "! Image model" not in text
    assert "✗" not in text


def test_doctor_still_warns_about_a_foreign_host_model_under_auto(monkeypatch):
    """The router must not silence the warning about another provider's id."""
    monkeypatch.setattr(
        PLUGIN.settings,
        "_host_model",
        lambda kind: "fal-ai/flux-2-pro" if kind == "image" else "",
    )
    script_cli(monkeypatch)
    ctx = FakeCtx({"auth_mode": "api", "image_model": "auto", "max_cost_usd": 1.5})
    text = doctor(monkeypatch, ctx)
    line = check_line(text, "Image model")
    assert line.startswith("! Image model: Hermes' image_gen.model 'fal-ai/flux-2-pro'")
    assert "fix: `hermes config set image_gen.model" in " ".join(text.split())
    assert commands._doctor_passed(text) is True


# -- C3: the API route does not need the CLI --------------------------------


def test_doctor_passes_an_api_only_install(monkeypatch):
    """A key and no binary is a healthy install: the CLI is only a warning."""
    script_cli(monkeypatch, binary=None)
    text = doctor(monkeypatch, FakeCtx({"auth_mode": "api", "max_cost_usd": 1.0}))
    assert check_line(text, "CLI").startswith("! CLI: not on PATH")
    assert "✗" not in text
    assert commands._doctor_passed(text) is True
    assert text.splitlines()[-1].startswith("No broken checks")


def test_doctor_still_fails_a_missing_cli_on_the_cli_route(monkeypatch):
    script_cli(monkeypatch, binary=None)
    text = doctor(monkeypatch, FakeCtx({"auth_mode": "cli", "max_credits": 50}))
    assert check_line(text, "CLI").startswith("✗ CLI: not on PATH")
    assert commands._doctor_passed(text) is False


def test_doctor_still_fails_a_missing_cli_when_nothing_is_configured(monkeypatch):
    script_cli(monkeypatch, binary=None)
    text = doctor(monkeypatch, FakeCtx(), key="")
    assert check_line(text, "CLI").startswith("✗ CLI: not on PATH")
    assert commands._doctor_passed(text) is False


# -- F5: doctor is a secret-free surface ------------------------------------


def test_doctor_never_prints_the_api_key(monkeypatch):
    key = "hfkey-1234:doctor-secret-5678"
    script_cli(monkeypatch)
    text = doctor(monkeypatch, FakeCtx({"auth_mode": "api", "max_cost_usd": 1.0}), key=key)
    assert "✓ API key: stored" in text
    for fragment in (key, key.split(":")[0], key.split(":")[1], PLUGIN.settings.mask_key(key)):
        assert fragment not in text


# -- A9/S3: status under auto names the empty-request pick ------------------


@pytest.mark.parametrize("mode, values", [
    ("api", {"max_cost_usd": 2.0}),
    ("api", {}),
    ("cli", {"max_credits": 50}),
])
def test_status_under_auto_names_the_router_and_its_empty_request_pick(mode, values):
    ctx = FakeCtx(
        {
            "auth_mode": mode,
            "key": "kid:secret",
            "image_model": "auto",
            "video_model": "auto",
            **values,
        }
    )
    settings = commands.Settings.load(ctx.get_config)
    text = commands._status_text(settings)
    lines = text.splitlines()
    route = settings.route_hint
    for kind in ("image", "video"):
        model_line = next(line for line in lines if line.startswith(f"{kind.title()} model:"))
        assert model_line.startswith(f"{kind.title()} model: auto (picked per request)")
        pick_line = next(
            line for line in lines if line.startswith(f"{kind.title()} pick (empty request):")
        )
        assert pick_line is not model_line
        expected = auto.choose(
            kind,
            auto.Requirements(),
            settings.models(kind),
            cap_credits=settings.max_credits if route == "cli" else None,
            cap_usd=settings.max_cost_usd if route == "api" else None,
            quality=settings.auto_quality,
        )
        assert expected.model_id, expected.reason
        assert expected.model_id in pick_line
