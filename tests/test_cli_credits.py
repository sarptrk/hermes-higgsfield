"""``max_credits``: the CLI's own price, read before anything is created.

``higgsfield generate cost`` takes the create arguments and answers
``{"credits": N}`` without generating. With a cap set, the plugin prices the
exact call first and refuses above it — or when the price cannot be read, or when
the cost call fails at all (fail closed). Nothing is created in any refusal.
"""

from __future__ import annotations

import base64
import json

import pytest
from _bootstrap import PLUGIN
from fakes import FakeCompleted

cli_mod = PLUGIN.cli_runner
errors_mod = PLUGIN.errors
catalog = PLUGIN.catalog
providers = PLUGIN.providers

BINARY = "/usr/local/bin/higgsfield"
JOB = {"status": "completed", "images": [{"url": "https://cdn/1.png"}]}
VIDEO_JOB = {"status": "completed", "video": {"url": "https://cdn/1.mp4"}}


class Scripted:
    """One scripted CLI answer per spawn, recording the argv each time."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[list[str]] = []

    def __call__(self, argv, **kwargs):
        self.calls.append([str(part) for part in argv])
        if not self.answers:
            return FakeCompleted(0, "", "")
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def creates(self) -> list[list[str]]:
        return [call for call in self.calls if call[1:3] == ["generate", "create"]]

    def costs(self) -> list[list[str]]:
        return [call for call in self.calls if call[1:3] == ["generate", "cost"]]


def cost(credits, code: int = 0, stderr: str = "") -> FakeCompleted:
    if credits is None:
        return FakeCompleted(code, "not json at all", stderr)
    return FakeCompleted(code, json.dumps({"credits": credits}), stderr)


def make_cli(*answers, timeout_s: float = 600) -> tuple[cli_mod.HiggsfieldCLI, Scripted]:
    scripted = Scripted(*answers)
    return cli_mod.HiggsfieldCLI(BINARY, runner=scripted, timeout_s=timeout_s), scripted


def run_generate(cli, **kwargs):
    return cli.generate(
        catalog.CLI_IMAGE_MODELS["gpt_image_2_5"],
        prompt="a cat",
        aspect_ratio="16:9",
        **kwargs,
    )


def test_the_price_check_runs_first_and_prices_the_same_call():
    cli, scripted = make_cli(cost(6), FakeCompleted(0, json.dumps(JOB)))
    run_generate(cli, max_credits=10)
    assert len(scripted.calls) == 2
    cost_argv, create_argv = scripted.calls
    assert cost_argv[1:3] == ["generate", "cost"]
    assert create_argv[1:3] == ["generate", "create"]
    assert cost_argv[:2] == [BINARY, "generate"]
    assert cost_argv[2] == "cost" and cost_argv[3] == create_argv[3] == "gpt_image_2_5"
    # Same arguments as the create call, minus the waiting; --json is kept.
    assert "--wait" not in cost_argv and "--wait-timeout" not in cost_argv
    assert "600s" not in cost_argv
    assert cost_argv[-1] == "--json"
    expected, skip = [], False
    for word in create_argv[4:]:
        if skip:
            skip = False
        elif word == "--wait":
            continue
        elif word == "--wait-timeout":
            skip = True
        else:
            expected.append(word)
    assert cost_argv[4:] == expected


def test_a_price_above_the_cap_refuses_before_creating():
    cli, scripted = make_cli(cost(28))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        run_generate(cli, max_credits=10)
    assert caught.value.kind == "cost_limit"
    assert "28" in str(caught.value) and "10" in str(caught.value)
    assert "Nothing was generated or charged" in str(caught.value)
    assert scripted.creates() == []


def test_a_price_exactly_at_the_cap_is_allowed():
    cli, scripted = make_cli(cost(10), FakeCompleted(0, json.dumps(JOB)))
    job = run_generate(cli, max_credits=10)
    assert job["status"] == "completed"
    assert len(scripted.creates()) == 1


def test_an_unreadable_price_is_refused():
    cli, scripted = make_cli(cost(None))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        run_generate(cli, max_credits=5)
    assert caught.value.kind == "cost_limit"
    assert "no readable credit figure" in str(caught.value)
    assert scripted.creates() == []


def test_a_cost_failure_is_refused():
    cli, scripted = make_cli(FakeCompleted(1, "", "boom"), FakeCompleted(0, json.dumps(JOB)))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        run_generate(cli, max_credits=5)
    assert caught.value.kind == "cost_limit"
    assert "exit 1" in str(caught.value) and "boom" in str(caught.value)
    assert scripted.creates() == []


def test_exit_3_is_the_cli_rejecting_the_arguments():
    cli, scripted = make_cli(
        FakeCompleted(3, "", "Error: duration: Input should be greater than or equal to 2")
    )
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        run_generate(cli, max_credits=5)
    assert caught.value.kind == "invalid_input"
    assert "greater than or equal to 2" in str(caught.value)
    assert scripted.creates() == []


def test_a_cost_call_that_cannot_run_is_refused():
    timeout = errors_mod.HiggsfieldError("`higgsfield generate cost` did not finish", "timeout")
    cli, scripted = make_cli(timeout)
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        run_generate(cli, max_credits=5)
    assert caught.value.kind == "cost_limit"
    assert "could not run" in str(caught.value)
    assert scripted.creates() == []


def test_zero_means_no_price_check_at_all():
    cli, scripted = make_cli(FakeCompleted(0, json.dumps(JOB)))
    run_generate(cli, max_credits=0)
    assert scripted.costs() == []
    assert len(scripted.creates()) == 1


def test_the_cap_changes_nothing_about_the_argv():
    without, scripted_a = make_cli(FakeCompleted(0, json.dumps(JOB)))
    run_generate(without)
    with_cap, scripted_b = make_cli(cost(1), FakeCompleted(0, json.dumps(JOB)))
    run_generate(with_cap, max_credits=50)
    assert scripted_a.creates() == scripted_b.creates()


def test_the_cost_argv_drops_every_waiting_flag():
    argv = [
        "generate", "create", "m", "--prompt", "p",
        "--wait", "--wait-timeout", "90s", "--json",
    ]
    assert cli_mod._cost_argv(argv) == [
        "generate", "cost", "m", "--prompt", "p", "--json",
    ]


def test_the_credit_figure_is_found_in_a_nested_answer():
    assert cli_mod._credits(json.dumps({"credits": 6})) == 6.0
    assert cli_mod._credits(json.dumps({"data": {"estimated_credits": 2.5}})) == 2.5
    assert cli_mod._credits(json.dumps({"cost": {"credits": 4}})) == 4.0
    assert cli_mod._credits("nothing") is None
    assert cli_mod._credits(json.dumps({"credits": True})) is None


# -- through the provider path ----------------------------------------------


def image_settings(tmp_path, **values):
    from fakes import FakeCtx

    binary = tmp_path / "higgsfield"
    binary.write_text("#!/bin/sh\nexit 1\n")
    binary.chmod(0o755)
    config = {"auth_mode": "cli", "cli_path": str(binary)}
    config.update(values)
    ctx = FakeCtx(config)
    return PLUGIN.settings.Settings.load(ctx.get_config), ctx.get_config


def _answer(scripted, cli, args):
    """Run the scripted CLI for one argv and hand back what ``_exec`` would."""
    seen = scripted([cli.binary, *args])
    if isinstance(seen, Exception):
        raise seen
    return seen.returncode, seen.stdout or "", seen.stderr or ""


def test_the_image_provider_passes_the_cap_and_refuses(monkeypatch, tmp_path):
    settings, get = image_settings(tmp_path, max_credits=10)
    scripted = Scripted(cost(100))
    monkeypatch.setattr(
        cli_mod.HiggsfieldCLI, "_exec", lambda self, args, t: _answer(scripted, self, args)
    )
    result = providers.HiggsfieldImageProvider(get).generate("a cat")
    assert result["success"] is False
    assert result["error_type"] == "cost_limit"
    assert scripted.creates() == []


def test_the_video_provider_passes_the_cap_too(monkeypatch, tmp_path):
    settings, get = image_settings(tmp_path, max_credits=4)
    scripted = Scripted(cost(6, stderr=""))
    monkeypatch.setattr(
        cli_mod.HiggsfieldCLI, "_exec", lambda self, args, t: _answer(scripted, self, args)
    )
    result = providers.HiggsfieldVideoProvider(get).generate("a wave")
    assert result["success"] is False
    assert result["error_type"] == "cost_limit"
    assert scripted.creates() == []
    assert scripted.costs()[0][1:3] == ["generate", "cost"]


def test_without_a_cap_nothing_is_priced_on_the_provider_path(monkeypatch, tmp_path):
    settings, get = image_settings(tmp_path)
    scripted = Scripted(FakeCompleted(0, json.dumps(JOB)))
    monkeypatch.setattr(
        cli_mod.HiggsfieldCLI, "_exec", lambda self, args, t: _answer(scripted, self, args)
    )
    result = providers.HiggsfieldImageProvider(get).generate("a cat")
    assert result["success"] is True
    assert scripted.costs() == []
    assert len(scripted.creates()) == 1


def test_a_broken_credit_cap_refuses_before_the_cli_runs():
    """0 is "off"; an unreadable cap is a refusal, not a silent free pass."""
    settings = PLUGIN.settings.Settings.load(
        lambda key, default=None: {"auth_mode": "cli", "max_credits": "plenty"}.get(key, default)
    )
    provider = providers.HiggsfieldImageProvider(lambda key, default=None: None)
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        provider._cli(settings, catalog.CLI_IMAGE_MODELS["gpt_image_2_5"], "a cat", "16:9", None, [])
    assert caught.value.kind == "cost_limit"
    assert "max_credits" in str(caught.value)


def test_an_oversized_inline_reference_is_refused_before_it_is_written(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_mod, "MAX_REFERENCE_BYTES", 16)
    encoded = base64.b64encode(b"x" * 4096).decode()
    staging = cli_mod._Staging(str(tmp_path))
    try:
        with pytest.raises(errors_mod.HiggsfieldError) as caught:
            staging.materialise(f"data:image/png;base64,{encoded}", 1)
        assert "once decoded" in str(caught.value)
        assert list(tmp_path.iterdir()) == []
    finally:
        staging.cleanup()
