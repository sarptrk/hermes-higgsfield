"""The `auto` surface: the models row, `model <kind> auto`, `auto explain`.

Every explanation must come from the same pure router the providers call, so
these tests read the printed text — ladder order, drop reasons, the pick — and
assert that explaining costs nothing: no spawn, no request, no config write.
"""

from __future__ import annotations

import argparse

from _bootstrap import PLUGIN
from fakes import FakeCtx

commands = PLUGIN.commands
providers = PLUGIN.providers
catalog = PLUGIN.catalog


def make_ctx(**values):
    return FakeCtx(values)


def run(argv, ctx=None):
    ctx = ctx or make_ctx()
    return commands.dispatch(argv, ctx=ctx, get=ctx.get_config, interactive=False)


def explain(*words, **settings):
    """Run `auto explain ...` with the key present so the API catalog is active."""
    return run(["auto", "explain", *words], ctx=make_ctx(auth_mode="api", **settings))


# -- `models` ---------------------------------------------------------------


def test_models_lists_auto_first_with_one_line_of_explanation():
    text = run(["models", "image"], ctx=make_ctx(auth_mode="api"))
    rows = text.splitlines()
    image_rows = rows[rows.index("Image:") + 1 :]
    first = image_rows[0]
    assert "auto" in first
    assert "picks the cheapest image model" in first
    assert "auto explain image" in first
    # Every explicit id is still there, unchanged and in catalog order.
    for model_id in catalog.API_IMAGE_MODELS:
        assert any(row.split("  —  ")[0].strip().endswith(model_id) for row in image_rows)


def test_models_offers_auto_for_video_too():
    text = run(["models", "video"], ctx=make_ctx(auth_mode="cli"))
    rows = text.splitlines()
    video_rows = rows[rows.index("Video:") + 1 :]
    assert "auto" in video_rows[0]
    assert "audio" in video_rows[0] and "auto explain video" in video_rows[0]
    assert all(model_id in text for model_id in catalog.CLI_VIDEO_MODELS)


def test_models_marks_auto_when_it_is_configured(monkeypatch):
    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lambda name: "kid:secret")
    text = run(["models", "image"], ctx=make_ctx(auth_mode="api", image_model="auto"))
    rows = text.splitlines()
    image_rows = rows[rows.index("Image:") + 1 :]
    assert image_rows[0].startswith("  * auto")
    # No explicit row claims to be the current default while auto is chosen.
    assert not any(row.startswith("  * ") and "auto" not in row for row in image_rows)


def test_models_without_auto_keeps_marking_the_route_default(monkeypatch):
    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lambda name: "kid:secret")
    text = run(["models", "image"], ctx=make_ctx(auth_mode="api"))
    assert "* higgsfield-ai/soul/standard" in text


# -- `model <kind> auto` ----------------------------------------------------


def test_model_image_auto_sets_the_router():
    ctx = make_ctx(auth_mode="api")
    text = run(["model", "image", "auto"], ctx=ctx)
    assert ctx.writes == {"image_model": "auto"}
    assert "✓" in text
    assert "auto explain image" in text


def test_model_video_auto_sets_the_router():
    ctx = make_ctx(auth_mode="cli")
    text = run(["model", "video", "AUTO"], ctx=ctx)
    assert ctx.writes == {"video_model": "auto"}
    assert "✓" in text


def test_model_auto_warns_when_the_host_model_takes_precedence(monkeypatch):
    monkeypatch.setattr(PLUGIN.settings, "_host_model", lambda kind: "nano_banana_2")
    ctx = make_ctx(auth_mode="cli")
    text = run(["model", "image", "auto"], ctx=ctx)
    assert ctx.writes == {"image_model": "auto"}
    assert "takes precedence" in text


def test_model_still_refuses_an_unknown_id():
    text = run(["model", "image", "nope"], ctx=make_ctx(auth_mode="api"))
    assert text.startswith("✗")
    assert "Known ids" in text


# -- `auto explain` ---------------------------------------------------------


def test_explain_prints_the_ladder_the_filter_and_the_pick():
    text = explain("image")
    assert "Auto router — image, quality standard" in text
    assert "Ladder (cheap/fast → best" in text
    assert "higgsfield-ai/soul/v2/standard" in text
    assert "0.004" in text
    assert "10 models, 9 kept, 1 dropped." in text
    assert "Pick: higgsfield-ai/soul/v2/standard —" in text
    assert "cheapest of 9 qualifying image models" in text


def test_explain_drops_are_named_not_silent():
    text = explain("image")
    assert "alibaba/qwen-image-3/edit" in text
    assert "it needs a source image" in text


def test_explain_reference_changes_the_pick():
    text = explain("image", "--reference")
    assert "Request: a source image" in text
    # Grok is the cheapest documented editing model; qwen edit is unpriced.
    assert "Pick: xai/grok-imagine-image-2.0" in text
    assert "$0.080 text / $0.070 edit" in text


def test_explain_aspect_and_duration_filter():
    text = explain("video", "--aspect", "9:16", "--duration", "9")
    assert "Request: text-to-video · no audio · 9:16 framing · 9 s" in text
    # Kling 2.5 only runs 5 or 10 s.
    assert "does not run 9 s" in text


def test_explain_quality_high_walks_from_the_best_end():
    text = explain("image", "--quality", "high")
    assert "best end first" in text
    assert "Pick: nano_banana_2" not in text  # Nano Banana Pro is #19, not the best rung
    assert "Pick: xai/grok-imagine-image-2.0" in text  # the API route's measured best
    assert "ranked by public benchmark" in text


def test_explain_says_audio_is_a_video_requirement_for_images():
    text = explain("image", "--audio")
    assert "--audio changes nothing for images" in text


def test_explain_shows_a_refusal_instead_of_a_pick():
    text = explain("video", "--audio", "--duration", "45")
    assert "Pick: none —" in text
    assert "45 s" in text.splitlines()[-1]


def test_explain_accepts_the_equals_form():
    text = explain("video", "--duration=9")
    assert "· 9 s" in text


def test_explain_makes_no_request_and_spawns_nothing(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("explaining must not touch the network")

    monkeypatch.setattr(PLUGIN.api_client.HiggsfieldAPI, "submit", refuse)
    monkeypatch.setattr(
        PLUGIN.discovery, "cli_for", lambda settings: (_ for _ in ()).throw(
            AssertionError("explaining must not spawn the CLI")
        )
    )
    assert "Pick: " in explain("video")


def test_explain_usage_errors_are_plain():
    assert run(["auto"], ctx=make_ctx()).startswith("✗ Usage:")
    assert "must be a whole number" in explain("video", "--duration", "soon")
    assert "must be one of" in explain("image", "--quality", "ultra")
    assert "needs a value" in explain("image", "--aspect")
    assert "Unknown argument" in explain("image", "--turbo")
    assert run(["auto", "explain"], ctx=make_ctx()).startswith("✗ Usage:")


def test_help_mentions_the_auto_verbs():
    text = run(["help"], ctx=make_ctx())
    assert "model image|video <id|auto>" in text
    assert "auto explain image|video" in text


# -- the argparse surface ---------------------------------------------------


def test_the_cli_parser_accepts_auto_explain_and_model_auto():
    parser = argparse.ArgumentParser()
    commands._cli_setup(parser)
    args = parser.parse_args(
        ["auto", "explain", "video", "--reference", "--audio", "--duration", "8",
         "--quality", "high", "--aspect", "16:9"]
    )
    assert args.action == "auto"
    assert commands._argv_from_args("auto", args) == [
        "auto", "explain", "video", "--reference", "--audio", "--aspect", "16:9",
        "--duration", "8", "--quality", "high",
    ]
    model = parser.parse_args(["model", "image", "auto"])
    assert commands._argv_from_args("model", model) == ["model", "image", "auto"]
