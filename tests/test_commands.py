"""Command surfaces: registration, verbs, wizard guard rails."""

from __future__ import annotations

import argparse
import json

import pytest
from _bootstrap import PLUGIN
from fakes import FakeCompleted, FakeCtx

commands = PLUGIN.commands
providers = PLUGIN.providers
catalog = PLUGIN.catalog

#: The real probe function, captured before the autouse fixture replaces it.
_REAL_CLI_READINESS = commands._cli_readiness


def make_ctx(**values):
    return FakeCtx(values)


def run(argv, ctx=None, interactive=False):
    ctx = ctx or make_ctx()
    return commands.dispatch(argv, ctx=ctx, get=ctx.get_config, interactive=interactive)


class _ReadyCLI:
    """A HiggsfieldCLI stand-in whose readiness probe says ready; never spawns."""

    def __init__(self, binary, timeout_s=1200):
        self.binary = binary

    def readiness(self):
        return PLUGIN.cli_runner.Readiness("ready", "ok")


def test_register_wires_providers_and_both_command_surfaces():
    ctx = make_ctx()
    PLUGIN.register(ctx)
    assert isinstance(ctx.registered["image"], providers.HiggsfieldImageProvider)
    assert isinstance(ctx.registered["video"], providers.HiggsfieldVideoProvider)
    assert ctx.registered["cli"]["name"] == "higgsfield"
    assert ctx.registered["cli"]["handler_fn"] is not None
    assert ctx.registered["command"]["name"] == "higgsfield"
    assert "model" in ctx.registered["command"]["args_hint"]


def test_status_shows_route_models_and_cap(monkeypatch):
    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lambda name: "abcdef12:secret")
    text = run(["status"], ctx=make_ctx(auth_mode="api"))
    assert "Route: api" in text
    assert "API key: stored" in text
    assert "abcdef12" not in text and "abcd…12" not in text  # never the key, not even a mask
    assert "Cost cap: off" in text
    assert "Image model: higgsfield-ai/soul/standard" in text


def test_status_warns_about_credits_on_the_cli_route(monkeypatch):
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    text = run(["status"], ctx=make_ctx(auth_mode="cli"))
    assert "Route: cli" in text
    assert "deducts plan credits" in text


def _status_with_cli_output(monkeypatch, tmp_path, code, stderr):
    """`status` through the real probe, with a fake subprocess behind the CLI wrapper."""
    monkeypatch.undo()  # drop the conftest stub that skips the probe
    # undo() also dropped the isolated HERMES_HOME; keep the probe cache out of the real home.
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))
    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lambda name: "")
    monkeypatch.setattr(PLUGIN.settings, "_host_model", lambda kind: "")
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return FakeCompleted(code, "", stderr)

    real_init = PLUGIN.cli_runner.HiggsfieldCLI.__init__

    def init(self, binary, **kwargs):
        real_init(self, binary, runner=fake_run, **kwargs)

    monkeypatch.setattr(PLUGIN.cli_runner.HiggsfieldCLI, "__init__", init)
    return run(["status"], ctx=make_ctx(auth_mode="cli")), calls


def test_status_says_not_ready_for_a_cli_that_was_never_logged_in(monkeypatch, tmp_path):
    text, calls = _status_with_cli_output(
        monkeypatch,
        tmp_path,
        4,
        "Error: No workspace selected.\nHint: Run: hf workspace set <workspace_id>\n",
    )
    assert "CLI login: not logged in" in text
    assert "higgsfield auth login" in text
    assert "higgsfield workspace set <id>" in text
    assert "Traceback" not in text and "Error:" not in text
    assert [call[1:] for call in calls] == [["model", "list", "--json"]]  # free probe only


def test_status_says_ready_when_the_probe_succeeds(monkeypatch, tmp_path):
    text, _ = _status_with_cli_output(monkeypatch, tmp_path, 0, "")
    assert "CLI login: ready" in text


def _counting_readiness(monkeypatch, result=None, error=None):
    """Point the real probe at a counted fake CLI; return (settings, calls)."""
    calls = []

    class CountingCLI:
        def __init__(self, binary, timeout_s=1200):
            self.binary = binary

        def readiness(self):
            calls.append(self.binary)
            if error is not None:
                raise error
            return result

    monkeypatch.setattr(commands, "HiggsfieldCLI", CountingCLI)
    monkeypatch.setattr(commands, "_cli_readiness", _REAL_CLI_READINESS)
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    settings = commands.Settings.load(
        lambda key, default=None: {"auth_mode": "cli"}.get(key, default),
        use_secret_scope=False,
    )
    return settings, calls


def test_status_probes_the_cli_once_and_caches_the_answer(monkeypatch):
    state = PLUGIN.cli_runner.Readiness("ready", "logged in")
    settings, calls = _counting_readiness(monkeypatch, result=state)
    first = commands._cli_readiness(settings)
    second = commands._cli_readiness(settings)
    assert first == second == state
    assert len(calls) == 1  # the second status call reused the cache (C15)


def test_a_failed_readiness_probe_is_unknown_not_an_exception(monkeypatch):
    """Status is a read; a probe that raises must still answer (C15)."""
    settings, _ = _counting_readiness(monkeypatch, error=RuntimeError("probe exploded"))
    state = commands._cli_readiness(settings)
    assert state == PLUGIN.cli_runner.Readiness("unknown", "probe failed: probe exploded")
    # One of the three words status may print, with the probe's own detail.
    assert commands._login_line(state) == "CLI login: not logged in — could not verify: probe failed: probe exploded"


def test_a_stale_readiness_cache_is_probed_again(monkeypatch):
    state = PLUGIN.cli_runner.Readiness("ready", "logged in")
    settings, calls = _counting_readiness(monkeypatch, result=state)
    commands._cli_readiness(settings)
    cache = PLUGIN.discovery.cache_path().parent / "cli-readiness.json"
    document = json.loads(cache.read_text(encoding="utf-8"))
    document["checked_at"] = 1.0  # older than any TTL
    cache.write_text(json.dumps(document), encoding="utf-8")
    commands._cli_readiness(settings)
    assert len(calls) == 2


def test_the_readiness_cache_is_per_hermes_home(monkeypatch, tmp_path):
    state = PLUGIN.cli_runner.Readiness("ready", "logged in")
    settings, calls = _counting_readiness(monkeypatch, result=state)
    commands._cli_readiness(settings)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "another-home"))
    commands._cli_readiness(settings)
    assert len(calls) == 2


def test_status_does_not_probe_the_cli_on_the_api_route(monkeypatch):
    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lambda name: "abcdef12:secret")
    text = run(["status"], ctx=make_ctx(auth_mode="api"))
    assert "CLI login" not in text


def test_status_on_auto_without_a_key_does_not_use_or_probe_the_cli(monkeypatch):
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    monkeypatch.setattr(
        commands, "_cli_readiness", lambda settings: pytest.fail("probed the CLI")
    )
    text = run(["status"], ctx=make_ctx(auth_mode="auto"))
    assert "Route: unavailable" in text
    assert "host-wide" in text and "mode cli" in text
    assert "Image model: higgsfield-ai/soul/standard" in text  # the API catalog auto would use


def test_status_explains_an_unconfigured_install(monkeypatch):
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: None)
    text = run(["status"], ctx=make_ctx())
    assert "Route: unavailable" in text
    assert "hermes higgsfield setup" in text


def test_models_lists_only_the_active_route(monkeypatch):
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    text = run(["models"], ctx=make_ctx(auth_mode="cli"))
    assert "gpt_image_2_5" in text
    assert "seedance_2_5" in text
    assert "higgsfield-ai/soul/v2/standard" not in text
    assert "* gpt_image_2_5" in text  # the current default is marked


def test_model_lines_count_references_the_hermes_way(monkeypatch):
    """Hermes' schema offers image_url + max_reference_images refs; the list says the same (review #2 nit)."""
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    text = run(["models", "image"], ctx=make_ctx(auth_mode="cli"))
    line = next(row for row in text.splitlines() if " nano_banana_2 " in row)
    spec = catalog.CLI_IMAGE_MODELS["nano_banana_2"]
    assert spec.max_reference_images == 14
    assert "image_url + 13 refs" in line
    assert "14 refs" not in line


def test_help_works_even_when_the_settings_cannot_load(monkeypatch):
    """`help` needs no settings, so a broken settings load cannot hide it (review #2 nit)."""

    def broken(cls, get, **kwargs):
        raise RuntimeError("settings exploded")

    monkeypatch.setattr(commands.Settings, "load", classmethod(broken))
    text = run(["help"])
    assert "settings exploded" not in text
    assert "/higgsfield" in text or "higgsfield" in text.lower()
    assert "model" in text and "mode" in text


def test_models_for_one_kind_only():
    text = run(["models", "video"], ctx=make_ctx(auth_mode="cli"))
    assert "seedance_2_5" in text
    assert "* veo3_1_lite" in text  # the CLI default video, confirmed live 2026-11-27
    assert "gpt_image_2_5" not in text


def test_model_sets_the_setting():
    ctx = make_ctx(auth_mode="cli")
    text = run(["model", "image", "nano_banana_2"], ctx=ctx)
    assert "✓" in text
    assert ctx.writes["image_model"] == "nano_banana_2"
    assert "takes precedence" not in text  # no host model set


def test_model_warns_when_the_host_model_takes_precedence(monkeypatch):
    hosts = {"image": "seedream_v4_5", "video": ""}
    monkeypatch.setattr(PLUGIN.settings, "_host_model", lambda kind: hosts[kind])
    ctx = make_ctx(auth_mode="cli")
    text = run(["model", "image", "nano_banana_2"], ctx=ctx)
    assert ctx.writes == {"image_model": "nano_banana_2"}  # never writes image_gen.model
    note = text.splitlines()[-1]
    assert "image_gen.model is seedream_v4_5" in note
    assert "`hermes tools`" in note and "takes precedence" in note
    assert "hermes config set image_gen.model nano_banana_2" in note
    # Same model, or a foreign host id: nothing to warn about.
    assert "takes precedence" not in run(["model", "image", "seedream_v4_5"], ctx=make_ctx(auth_mode="cli"))
    hosts["image"] = "fal-ai/flux-2-pro"
    assert "takes precedence" not in run(["model", "image", "nano_banana_2"], ctx=make_ctx(auth_mode="cli"))


def test_the_wizard_model_step_warns_when_the_host_model_takes_precedence(monkeypatch):
    saved, switched = {}, []
    _stub_hermes_cli(
        # index 0 is now `auto`, so the explicit ids start at 1
        monkeypatch, choices=[1, 1, 1], yes_no=[False], answer="", saved=saved, switched=switched
    )
    monkeypatch.setattr(commands, "_is_interactive", lambda: True)
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    monkeypatch.setattr(
        PLUGIN.settings, "_host_model", lambda kind: "kling3_0" if kind == "video" else ""
    )
    monkeypatch.setattr(commands, "HiggsfieldCLI", _ReadyCLI)
    first_video = next(iter(catalog.CLI_VIDEO_MODELS))
    assert first_video != "kling3_0"
    # The picker's default follows resolve_model (the host model); index 0 is another one.
    text = run(["setup"], ctx=make_ctx(auth_mode="cli"), interactive=True)
    assert "video_gen.model is kling3_0" in text
    assert "image_gen.model" not in text


def test_model_rejects_a_foreign_id_and_lists_the_catalog():
    ctx = make_ctx(auth_mode="cli")
    text = run(["model", "image", "google/gemini-2.5-flash-image"], ctx=ctx)
    assert "not a cli image model" in text
    assert "gpt_image_2_5" in text
    assert "image_model" not in ctx.writes


def test_model_rejects_a_bad_kind_and_missing_arguments():
    assert "Unknown kind" in run(["model", "audio", "x"], ctx=make_ctx(auth_mode="cli"))
    assert "Usage:" in run(["model", "image"], ctx=make_ctx(auth_mode="cli"))


def test_mode_sets_the_setting_and_warns_about_credits():
    ctx = make_ctx()
    text = run(["mode", "cli"], ctx=ctx)
    assert ctx.writes["auth_mode"] == "cli"
    assert "deducts plan credits" in text
    assert "host-wide" in text and "every Hermes profile" in text


def test_mode_auto_says_it_never_uses_the_cli_login(monkeypatch):
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    ctx = make_ctx()
    text = run(["mode", "auto"], ctx=ctx)
    assert ctx.writes["auth_mode"] == "auto"
    assert "Route now: unavailable" in text
    assert "deducts plan credits" not in text  # auto never spends plan credits


def test_mode_rejects_an_unknown_value():
    ctx = make_ctx()
    text = run(["mode", "mcp"], ctx=ctx)
    assert "Unknown mode" in text
    assert "auth_mode" not in ctx.writes


def test_mode_without_an_argument_reports_the_route():
    assert "Current route:" in run(["mode"], ctx=make_ctx(auth_mode="cli"))


def test_setup_is_refused_from_chat():
    text = run(["setup"], ctx=make_ctx(), interactive=False)
    assert "needs a terminal" in text
    assert "hermes higgsfield setup" in text


def test_setup_is_refused_when_stdin_is_not_a_tty(monkeypatch):
    # pytest's stdin is not a TTY, which is exactly the gateway/cron case.
    text = run(["setup"], ctx=make_ctx(), interactive=True)
    assert "needs an interactive terminal" in text


def test_unknown_verb_prints_help():
    text = run(["banana"], ctx=make_ctx())
    assert "Unknown verb" in text
    assert "hermes higgsfield status" in text


def test_cli_parser_and_handler_round_trip(capsys):
    ctx = make_ctx(auth_mode="cli")
    commands.register(ctx, ctx.get_config)
    parser = argparse.ArgumentParser()
    ctx.registered["cli"]["setup_fn"](parser)
    args = parser.parse_args(["model", "video", "kling3_0"])
    code = ctx.registered["cli"]["handler_fn"](args)
    out = capsys.readouterr().out
    assert code == 0
    assert "kling3_0" in out
    assert ctx.writes["video_model"] == "kling3_0"


def test_cli_handler_returns_a_nonzero_code_on_a_bad_request(capsys):
    ctx = make_ctx(auth_mode="cli")
    commands.register(ctx, ctx.get_config)
    parser = argparse.ArgumentParser()
    ctx.registered["cli"]["setup_fn"](parser)
    code = ctx.registered["cli"]["handler_fn"](parser.parse_args(["model", "image", "nope"]))
    assert code == 1
    assert "not a cli image model" in capsys.readouterr().out


def test_slash_handler_returns_text_without_printing(capsys):
    ctx = make_ctx(auth_mode="cli")
    commands.register(ctx, ctx.get_config)
    text = ctx.registered["command"]["handler"]("model image flux_2")
    assert ctx.writes["image_model"] == "flux_2"
    assert capsys.readouterr().out == ""
    assert isinstance(text, str) and text


def test_slash_handler_defaults_to_status():
    ctx = make_ctx(auth_mode="cli")
    commands.register(ctx, ctx.get_config)
    assert "Route:" in ctx.registered["command"]["handler"]("")


# -- the wizard, with the prompts stubbed ----------------------------------


def _stub_hermes_cli(monkeypatch, *, choices, yes_no, answer, saved, switched, seen=None):
    """Replace the three public helpers the wizard prompts through.

    ``seen`` collects every options list the pickers were given, in order.
    """
    import sys
    import types

    parent = types.ModuleType("hermes_cli")
    setup = types.ModuleType("hermes_cli.setup")
    wizard = types.ModuleType("hermes_cli.gateway_setup_wizard")
    config = types.ModuleType("hermes_cli.config")

    choice_iter, yes_iter = iter(choices), iter(yes_no)

    def prompt_choice(question, options, default=0, description=None):
        if seen is not None:
            seen.append(list(options))
        picked = next(choice_iter)
        assert 0 <= picked < len(options)
        return picked

    setup.prompt_choice = prompt_choice
    setup.prompt_yes_no = lambda question, default=True, description=None: next(yes_iter)
    setup.prompt = lambda question, default=None, password=False: answer
    wizard.save_env_values = lambda **values: saved.update(values)
    config.set_config_value = lambda key, value: switched.append((key, value))

    for name, module in (
        ("hermes_cli", parent),
        ("hermes_cli.setup", setup),
        ("hermes_cli.gateway_setup_wizard", wizard),
        ("hermes_cli.config", config),
    ):
        monkeypatch.setitem(sys.modules, name, module)
        setattr(parent, name.split(".")[-1], module)


def test_setup_wizard_stores_the_key_models_and_provider(monkeypatch):
    saved, switched = {}, []
    _stub_hermes_cli(
        monkeypatch,
        choices=[0, 2, 1],  # api route, second image model (auto is 0), first video model
        yes_no=[True, True],
        answer="kid:secret",
        saved=saved,
        switched=switched,
    )
    monkeypatch.setattr(commands, "_is_interactive", lambda: True)
    ctx = make_ctx(auth_mode="auto")
    text = run(["setup"], ctx=ctx, interactive=True)
    assert ctx.writes["auth_mode"] == "api"
    assert saved == {"HIGGSFIELD_API_KEY": "kid:secret"}
    # The API route's own ids — the wizard must not fall back to the CLI catalog.
    assert ctx.writes["image_model"] == "higgsfield-ai/soul/standard"
    assert ctx.writes["video_model"] == "kling-video/v2.5-turbo/pro/text-to-video"  # index 0
    assert ("image_gen.provider", "higgsfield") in switched
    assert ("video_gen.provider", "higgsfield") in switched
    assert "kid:secret" not in text  # the key is only ever shown masked
    assert "done" in text.lower()


def test_setup_wizard_cli_route_checks_the_binary(monkeypatch):
    saved, switched = {}, []
    _stub_hermes_cli(
        monkeypatch,
        choices=[1, 1, 1],
        yes_no=[False],
        answer="",
        saved=saved,
        switched=switched,
    )
    monkeypatch.setattr(commands, "_is_interactive", lambda: True)

    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")

    class StubCLI:
        def __init__(self, binary, timeout_s=1200):
            self.binary = binary

        def readiness(self):
            return PLUGIN.cli_runner.Readiness("not_ready", PLUGIN.cli_runner.WORKSPACE_FIX)

    monkeypatch.setattr(commands, "HiggsfieldCLI", StubCLI)
    ctx = make_ctx(auth_mode="auto")
    text = run(["setup"], ctx=ctx, interactive=True)
    assert ctx.writes["auth_mode"] == "cli"  # stored explicitly: auto never means the CLI
    assert saved == {}
    assert "higgsfield auth login" in text
    assert "host-wide" in text
    assert switched == []  # declined the provider switch


def test_setup_wizard_on_auto_offers_the_api_catalog_after_storing_a_key(monkeypatch):
    """The stored key is not visible to the secret scope yet; auto must still mean api."""
    saved, switched = {}, []
    _stub_hermes_cli(
        monkeypatch,
        choices=[2, 1, 1],  # auto route, then the first image and video model
        yes_no=[True, False],  # store a key, decline the provider switch
        answer="kid:secret",
        saved=saved,
        switched=switched,
    )
    monkeypatch.setattr(commands, "_is_interactive", lambda: True)
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")

    class StubCLI:
        def __init__(self, binary, timeout_s=1200):
            self.binary = binary

        def readiness(self):
            return PLUGIN.cli_runner.Readiness("ready", "ok")

    monkeypatch.setattr(commands, "HiggsfieldCLI", StubCLI)
    ctx = make_ctx(auth_mode="auto")
    text = run(["setup"], ctx=ctx, interactive=True)
    assert ctx.writes["auth_mode"] == "auto"
    assert saved == {"HIGGSFIELD_API_KEY": "kid:secret"}
    assert ctx.writes["image_model"] in catalog.API_IMAGE_MODELS
    assert ctx.writes["video_model"] in catalog.API_VIDEO_MODELS
    assert "kid:secret" not in text


def test_status_says_auto_and_names_the_empty_request_pick():
    """A router setting must never look like a pinned model in `status`.

    Replaces ``…names_the_baseline_it_would_fall_back_to``: the old wording
    printed ``resolve_model``, while the router's real empty-request pick is
    ``auto.choose``'s (A9/S3), and under ``auto`` ``default_model()`` answers
    ``"auto"`` rather than an id. The pick is now its own labelled line.
    """
    ctx = make_ctx(auth_mode="api", key="kid:secret", image_model="auto", video_model="auto")
    settings = commands.Settings.load(ctx.get_config)
    text = commands._status_text(settings)
    flat = " ".join(text.split())
    image_line = next(line for line in text.splitlines() if line.startswith("Image model:"))
    assert image_line.startswith("Image model: auto (picked per request)")
    assert "auto explain" in flat
    pick_line = next(
        line for line in text.splitlines() if line.startswith("Image pick (empty request):")
    )
    expected = PLUGIN.auto.choose(
        "image", PLUGIN.auto.Requirements(), settings.models("image"),
        cap_usd=settings.max_cost_usd, quality=settings.auto_quality,
    )
    assert expected.model_id in pick_line
    assert "Video model: auto (picked per request)" in flat
    # an explicit pin still reads as the model, not as the router
    pinned = make_ctx(auth_mode="api", key="kid:secret", image_model="higgsfield-ai/soul/v2/standard")
    pinned_text = commands._status_text(commands.Settings.load(pinned.get_config))
    assert "auto" not in next(
        line for line in pinned_text.splitlines() if line.startswith("Image model:")
    )


def test_setup_wizard_offers_auto_first_and_stores_it_as_a_router_choice(monkeypatch):
    """`auto` is its own entry beside the models, and it means the router, not a blank pin."""
    saved, switched, seen = {}, [], []
    _stub_hermes_cli(
        monkeypatch, choices=[2, 0, 0], yes_no=[False, False], answer="",
        saved=saved, switched=switched, seen=seen,
    )
    monkeypatch.setattr(commands, "_is_interactive", lambda: True)
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")

    class StubCLI:
        def __init__(self, binary, timeout_s=1200):
            self.binary = binary

        def readiness(self):
            return PLUGIN.cli_runner.Readiness("ready", "ok")

    monkeypatch.setattr(commands, "HiggsfieldCLI", StubCLI)
    ctx = make_ctx(auth_mode="auto")
    text = run(["setup"], ctx=ctx, interactive=True)

    model_choices = [options for options in seen if options and "auto" in options[0].lower()]
    assert model_choices, "the model picker never offered auto"
    assert all(options[0].startswith("auto") for options in model_choices)
    assert ctx.writes["image_model"] == "auto"
    assert ctx.writes["video_model"] == "auto"
    assert "no pin" not in text
    assert "auto explain" in text


def test_setup_wizard_on_auto_without_a_key_uses_neither_the_cli_nor_its_catalog(monkeypatch):
    saved, switched = {}, []
    _stub_hermes_cli(
        monkeypatch, choices=[2, 1, 1], yes_no=[False, False], answer="", saved=saved, switched=switched
    )
    monkeypatch.setattr(commands, "_is_interactive", lambda: True)
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")

    class NoCLI:
        def __init__(self, binary, timeout_s=1200):
            raise AssertionError("auto must not probe the CLI")

    monkeypatch.setattr(commands, "HiggsfieldCLI", NoCLI)
    ctx = make_ctx(auth_mode="auto")
    text = run(["setup"], ctx=ctx, interactive=True)
    assert saved == {}
    assert ctx.writes["auth_mode"] == "auto"
    assert ctx.writes["image_model"] in catalog.API_IMAGE_MODELS
    assert ctx.writes["video_model"] in catalog.API_VIDEO_MODELS
    assert "mode cli" in text  # tells the user how to opt in to the CLI login


def test_setup_cli_check_honours_cli_path(monkeypatch, tmp_path):
    binary = tmp_path / "hf-custom"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: None)
    seen = []

    class StubCLI:
        def __init__(self, binary, timeout_s=1200):
            seen.append(binary)

        def readiness(self):
            return PLUGIN.cli_runner.Readiness("ready", "ok")

    monkeypatch.setattr(commands, "HiggsfieldCLI", StubCLI)
    settings = PLUGIN.settings.Settings.load(
        lambda key, default=None: {"cli_path": str(binary)}.get(key, default), use_secret_scope=False
    )
    assert "CLI found at" in commands._cli_check(settings)
    assert seen == [str(binary)]
    missing = PLUGIN.settings.Settings.load(
        lambda key, default=None: {"cli_path": str(tmp_path / "nope")}.get(key, default),
        use_secret_scope=False,
    )
    assert "cli_path" in commands._cli_check(missing)


def test_the_wizard_masks_the_key_like_status_does():
    assert PLUGIN.settings.mask_key("abcdefghij:secret") == "abcd…ij"
    assert PLUGIN.settings.mask_key("abc:secret") == "ab…"
def test_status_shows_the_credit_cap_too(monkeypatch):
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    monkeypatch.setattr(
        commands, "_cli_readiness",
        lambda settings: PLUGIN.cli_runner.Readiness("ready", "ok"),
    )
    text = run(["status"], ctx=make_ctx(auth_mode="cli", max_credits=50))
    assert "50 credits (CLI)" in text
    assert "off (API)" in text


def test_status_names_a_cap_it_cannot_read(monkeypatch):
    text = run(["status"], ctx=make_ctx(auth_mode="api", max_cost_usd="ten"))
    assert "Cost cap: BROKEN — max_cost_usd is not a number" in text
    assert "refused until fixed" in text
    assert "ignored" not in text.lower()


# -- status: readable in the first five minutes ----------------------------
#
# The three things a new install must be able to answer without reading the docs:
# is a key stored, can the CLI generate, and what do I run next.


def _script_cli(
    monkeypatch,
    *,
    state=("ready", "ok"),
    version="1.2.2",
    binary="/usr/bin/higgsfield",
):
    """Script the CLI's free reads; ``binary=None`` is an uninstalled CLI."""
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: binary)
    monkeypatch.setattr(
        commands,
        "_cli_readiness",
        lambda settings: (
            None if not binary or state is None else PLUGIN.cli_runner.Readiness(*state)
        ),
    )
    monkeypatch.setattr(commands, "_cli_version", lambda path: version, raising=False)


def test_status_says_not_set_for_a_missing_key():
    text = commands.dispatch(
        ["status"], ctx=make_ctx(), get=make_ctx().get_config, interactive=False
    )
    assert "API key: not set" in text
    assert "API key: stored" not in text


def test_status_never_prints_the_key_even_masked(monkeypatch):
    """The masked form was the bug: `***` reads as "maybe authenticated"."""
    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lambda name: "abcdefghij:supersecret")
    text = run(["status"], ctx=make_ctx(auth_mode="api"))
    assert "API key: stored" in text
    for fragment in ("abcdefghij", "abcd…ij", "supersecret", settings_mask()):
        assert fragment not in text


def settings_mask() -> str:
    """What the old line printed; it must not come back."""
    return PLUGIN.settings.mask_key("abcdefghij:supersecret")


def test_a_forced_cli_route_without_a_binary_says_why_and_how_to_fix_it(monkeypatch):
    """No binary on a forced CLI route: one actionable sentence, not a login line."""
    _script_cli(monkeypatch, binary=None)
    text = run(["status"], ctx=make_ctx(auth_mode="cli"))
    flat = " ".join(text.split())
    assert "CLI mode is forced" in flat
    assert "npm install -g @higgsfield/cli" in flat
    assert "Next: npm install -g @higgsfield/cli" in flat
    assert "CLI login" not in text


def test_an_api_only_box_is_not_told_about_a_login_it_cannot_use(monkeypatch):
    """No binary and no CLI route: the binary line already says not found; a login line is noise."""
    _script_cli(monkeypatch, binary=None)
    text = run(["status"], ctx=make_ctx(auth_mode="api"))
    assert "CLI login" not in text
    assert "CLI binary: (not found on PATH)" in text


def test_status_cli_login_speaks_only_the_three_words(monkeypatch):
    """`ready`, `not logged in`, `not found` — no `unknown`, no `not ready:`."""
    _script_cli(monkeypatch, state=("not_ready", "log in with `higgsfield auth login`"))
    not_logged_in = run(["status"], ctx=make_ctx(auth_mode="cli"))
    _script_cli(monkeypatch, state=("unknown", "the probe timed out"))
    unknown = run(["status"], ctx=make_ctx(auth_mode="cli"))
    _script_cli(monkeypatch, state=("ready", "ok"))
    ready = run(["status"], ctx=make_ctx(auth_mode="cli"))
    for text, word in (
        (not_logged_in, "not logged in"),
        (unknown, "not logged in"),
        (ready, "ready"),
    ):
        line = next(row for row in text.splitlines() if row.startswith("CLI login:"))
        assert line.split(": ", 1)[1].startswith(word)
    assert "not ready:" not in not_logged_in


#: values, key, binary, readiness, the one `Next:` command each case earns.
_NEXT_CASES = [
    ({"auth_mode": "auto"}, "", None, None, "hermes higgsfield setup"),
    ({"auth_mode": "auto"}, "", "/usr/bin/higgsfield", None, "hermes higgsfield setup"),
    ({"auth_mode": "api"}, "kid:secret", None, None, "hermes higgsfield models"),
    ({"auth_mode": "cli"}, "", None, None, "npm install -g @higgsfield/cli"),
    (
        {"auth_mode": "cli"},
        "",
        "/usr/bin/higgsfield",
        ("not_ready", "no session"),
        "higgsfield auth login",
    ),
    ({"auth_mode": "cli"}, "", "/usr/bin/higgsfield", ("ready", "ok"),
     "hermes higgsfield models"),
]


@pytest.mark.parametrize(("values", "key", "binary", "state", "expected"), _NEXT_CASES)
def test_status_ends_with_exactly_one_next_line(
    monkeypatch, values, key, binary, state, expected
):
    _script_cli(monkeypatch, state=state, binary=binary)
    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lambda name: key)
    text = run(["status"], ctx=make_ctx(**values))
    nexts = [row for row in text.splitlines() if row.startswith("Next:")]
    assert nexts == [f"Next: {expected}"]
    assert text.splitlines()[-1] == f"Next: {expected}"


@pytest.mark.parametrize(("values", "key", "binary", "state", "expected"), _NEXT_CASES)
def test_status_lines_stay_under_100_columns(
    monkeypatch, values, key, binary, state, expected
):
    _script_cli(monkeypatch, state=state, binary=binary)
    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lambda name: key)
    text = run(["status"], ctx=make_ctx(**values))
    long = [row for row in text.splitlines() if len(row) >= 100]
    assert long == []


def test_the_fold_never_splits_a_command_in_two():
    line = "Route: unavailable — " + "word " * 30 + "run `hermes higgsfield setup`."
    folded = commands._wrap(line)
    assert all(len(row) < 100 for row in folded.splitlines())
    assert "`hermes higgsfield setup`" in folded


# -- doctor ----------------------------------------------------------------

#: A CLI whose answers are scripted here; nothing is spawned.
_DOCTOR_CACHE = {
    "fetched_at": None,
    "cli_version": "1.2.2",
    "models": [{"display_name": "Seedance 2.5", "job_type": "seedance_2_5", "type": "video"}],
    "schemas": {},
}


def _write_cache(**overrides):
    """A CLI model cache in this test's Hermes home; returns it for assertions."""
    import time as _time

    document = dict(_DOCTOR_CACHE)
    document["fetched_at"] = _time.time()
    document.update(overrides)
    cache = PLUGIN.discovery.ModelCache(ttl_hours=24)
    assert cache.save(document)
    return cache


def _doctor_lines(text):
    """The check lines only: the header, the blank ones and the summary dropped."""
    return [
        row for row in text.splitlines()
        if row[:2] in ("✓ ", "✗ ", "! ")
    ]


def test_doctor_passes_a_working_install(monkeypatch):
    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lambda name: "kid:secret")
    _script_cli(monkeypatch)
    text = run(["doctor"], ctx=make_ctx(auth_mode="api", max_cost_usd=1.5))
    assert "✗" not in text
    assert "✓ API key: stored" in text
    assert "✓ CLI: higgsfield 1.2.2 at /usr/bin/higgsfield" in text
    assert "✓ CLI login: ready" in text
    assert "✓ Cost cap: $1.50 API per generation" in text
    assert text.splitlines()[-1].startswith("All checks passed")


def test_doctor_fails_an_unconfigured_install_and_names_each_fix(monkeypatch):
    _script_cli(monkeypatch, binary=None)
    text = run(["doctor"], ctx=make_ctx())
    assert "✗ API key: not set — fix: `hermes higgsfield setup`" in text
    assert "✗ CLI: not on PATH — fix: `npm install -g @higgsfield/cli`" in text
    assert "2 checks failed" in text
    assert commands._doctor_passed(text) is False


def test_doctor_covers_every_named_check(monkeypatch):
    """Key, binary+version, login, cache age, caps, and both model ids."""
    _script_cli(monkeypatch)
    _write_cache()
    text = run(["doctor"], ctx=make_ctx(auth_mode="cli", max_credits=50))
    labels = [row.split(":")[0][2:] for row in _doctor_lines(text)]
    assert labels == [
        "API key", "CLI", "CLI login", "Model cache", "Cost cap", "Image model", "Video model"
    ]


def test_doctor_warns_about_an_empty_model_cache(monkeypatch):
    _script_cli(monkeypatch)
    text = run(["doctor"], ctx=make_ctx(auth_mode="cli"))
    assert (
        "! Model cache: empty: nothing fetched yet — fix: `hermes higgsfield models --refresh`"
        in text
    )


def test_doctor_warns_about_a_stale_model_cache(monkeypatch):
    import time as _time

    _script_cli(monkeypatch)
    _write_cache(fetched_at=_time.time() - 3 * 86400)
    text = run(["doctor"], ctx=make_ctx(auth_mode="cli"))
    assert "! Model cache: 1 model, fetched 3 days ago, past the 24 h TTL" in text
    assert "`hermes higgsfield models --refresh`" in text


def test_doctor_passes_a_fresh_model_cache(monkeypatch):
    _script_cli(monkeypatch)
    _write_cache()
    text = run(["doctor"], ctx=make_ctx(auth_mode="cli"))
    assert "✓ Model cache: 1 model, fetched just now" in text


def test_doctor_flags_a_pinned_model_missing_from_the_catalog(monkeypatch):
    _script_cli(monkeypatch)
    text = run(["doctor"], ctx=make_ctx(auth_mode="cli", image_model="retired_model"))
    assert "✗ Image model: 'retired_model' is not in the cli catalog" in text
    assert "fix: `hermes higgsfield model image gpt_image_2_5`" in text
    assert not commands._doctor_passed(text)


def test_doctor_warns_when_hermes_pins_a_foreign_image_model(monkeypatch):
    monkeypatch.setattr(
        PLUGIN.settings,
        "_host_model",
        lambda kind: "fal-ai/flux-2-pro" if kind == "image" else "",
    )
    _script_cli(monkeypatch)
    text = run(["doctor"], ctx=make_ctx(auth_mode="api"))
    assert "! Image model: Hermes' image_gen.model 'fal-ai/flux-2-pro'" in text
    assert "fix: `hermes config set image_gen.model higgsfield-ai/soul/standard`" in text


def test_doctor_fails_a_cap_it_cannot_read(monkeypatch):
    _script_cli(monkeypatch)
    text = run(["doctor"], ctx=make_ctx(auth_mode="api", max_cost_usd="ten"))
    assert "✗ Cost cap: max_cost_usd is not a number" in text
    assert not commands._doctor_passed(text)


def test_doctor_warns_when_no_cap_is_set(monkeypatch):
    _script_cli(monkeypatch)
    text = run(["doctor"], ctx=make_ctx(auth_mode="api"))
    assert "! Cost cap: off on both routes" in text
    assert "plugins.entries.higgsfield.settings.max_cost_usd" in text


def test_doctor_on_the_cli_route_wants_no_api_key(monkeypatch):
    """A logged-in CLI is a working install; a missing key is not a failure there."""
    _script_cli(monkeypatch)
    text = run(["doctor"], ctx=make_ctx(auth_mode="cli", max_credits=50))
    assert "! API key: not set (the cli route does not use it)" in text
    assert "✗" not in text
    assert commands._doctor_passed(text) is True


def test_doctor_refresh_is_off_by_default(monkeypatch):
    _script_cli(monkeypatch)
    monkeypatch.setattr(PLUGIN.discovery, "cli_for", lambda settings: pytest.fail("spawned"))
    text = run(["doctor"], ctx=make_ctx(auth_mode="cli"))
    assert "Model cache: empty" in text  # it reported the cache, it did not refresh it


def test_doctor_refresh_reads_the_free_model_list_once(monkeypatch):
    _script_cli(monkeypatch)
    calls = []

    class RefreshCLI:
        def __init__(self, binary, timeout_s=1200):
            pass

        def list_models(self, **kwargs):
            calls.append("list")
            return [{"display_name": "Seedance 2.5", "job_type": "seedance_2_5",
                     "type": "video"}]

        def version(self, **kwargs):
            calls.append("version")
            return "1.2.2"

    monkeypatch.setattr(PLUGIN.discovery, "cli_for", lambda settings: RefreshCLI("hf"))
    text = run(["doctor", "--refresh"], ctx=make_ctx(auth_mode="cli"))
    assert calls == ["list", "version"]  # `model list --json` and `--version`, nothing else
    assert "✓ Model cache: 1 model, fetched just now" in text


def test_doctor_refresh_does_nothing_on_the_api_route(monkeypatch):
    _script_cli(monkeypatch)
    monkeypatch.setattr(PLUGIN.discovery, "cli_for", lambda settings: pytest.fail("spawned"))
    text = run(["doctor", "--refresh"], ctx=make_ctx(auth_mode="api"))
    assert "Model cache: n/a" in text


def test_doctor_exit_code_is_zero_only_without_a_cross(capsys, monkeypatch):
    _script_cli(monkeypatch)
    parser = argparse.ArgumentParser()
    healthy = make_ctx(auth_mode="api", max_cost_usd=1.0)
    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lambda name: "kid:secret")
    commands.register(healthy, healthy.get_config)
    healthy.registered["cli"]["setup_fn"](parser)
    assert healthy.registered["cli"]["handler_fn"](parser.parse_args(["doctor"])) == 0

    broken = make_ctx(auth_mode="api")  # no key stored
    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lambda name: "")
    commands.register(broken, broken.get_config)
    assert broken.registered["cli"]["handler_fn"](parser.parse_args(["doctor"])) == 1
    assert "✗ API key: not set" in capsys.readouterr().out


# -- the wizard's model picker and auto.py ---------------------------------


def test_auto_is_offered_only_when_auto_py_is_in_the_tree():
    """No auto.py in this tree: `_auto_available()` says so, so today's list stands."""
    import pathlib

    module = pathlib.Path(commands.__file__).with_name("auto.py")
    assert commands._AUTO_MODULE == module
    assert commands._auto_available() is module.is_file()


def test_the_model_picker_lists_only_explicit_ids_without_auto_py(monkeypatch):
    seen = []
    _stub_hermes_cli(
        monkeypatch, choices=[0], yes_no=[], answer="", saved={}, switched=[], seen=seen
    )
    monkeypatch.setattr(commands, "_auto_available", lambda: False)
    ctx = make_ctx(auth_mode="api")
    settings = commands.Settings.load(ctx.get_config)
    commands._pick_model(ctx, settings, "image", "api")
    assert seen == [[f"{spec.id} — {spec.display}" for spec in catalog.catalog("api", "image").values()]]
    assert "auto" not in " ".join(seen[0])


def test_the_model_picker_offers_auto_when_auto_py_exists(monkeypatch):
    seen = []
    _stub_hermes_cli(
        monkeypatch, choices=[0, 1], yes_no=[], answer="", saved={}, switched=[], seen=seen
    )
    monkeypatch.setattr(commands, "_auto_available", lambda: True)
    specs = list(catalog.catalog("api", "image").values())
    settings = commands.Settings.load(make_ctx(auth_mode="api").get_config)
    auto_ctx = make_ctx(auth_mode="api")
    line = commands._pick_model(auto_ctx, settings, "image", "api")
    assert seen[0][0].startswith("auto")  # beside the explicit ids, first
    assert len(seen[0]) == len(specs) + 1
    assert auto_ctx.writes == {"image_model": "auto"}  # the router, not a blank pin
    assert "auto" in line
    explicit_ctx = make_ctx(auth_mode="api")
    commands._pick_model(explicit_ctx, settings, "image", "api")  # index 1 = the first id
    assert explicit_ctx.writes == {"image_model": specs[0].id}
