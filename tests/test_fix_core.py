"""Regression tests for the core fix plan (T1): router, provider, settings, catalog.

Each section names the audit ids it covers. Everything runs on the fakes from
``fakes.py``: no network, no subprocess, no secret.
"""

from __future__ import annotations

import dataclasses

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
        providers, "save_url_image", lambda url, prefix="image", **_: f"/cache/{prefix}.png"
    )
    monkeypatch.setattr(
        providers, "save_url_video", lambda url, prefix="video", **_: f"/cache/{prefix}.mp4"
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


# -- A2 (D-AUTO-1): an explicit catalog id beats the plugin setting `auto` --


def _used_path(session) -> str:
    return session.calls[0]["url"]


def test_explicit_video_model_beats_plugin_auto(monkeypatch, getter):
    session = patch_api(monkeypatch, [submit_ok(), video_job()])
    provider = providers.HiggsfieldVideoProvider(api_settings(getter, video_model="auto"))
    result = provider.generate(
        "a cat", model="kling-video/v3.0/pro/text-to-video", aspect_ratio="16:9"
    )
    assert result["success"] is True, result
    assert result["model"] == "kling-video/v3.0/pro/text-to-video"
    assert _used_path(session).endswith("/kling-video/v3.0/pro/text-to-video")


def test_explicit_image_model_beats_plugin_auto(monkeypatch, getter):
    session = patch_api(monkeypatch, [submit_ok(), image_job()])
    provider = providers.HiggsfieldImageProvider(api_settings(getter, image_model="auto"))
    result = provider.generate("a cat", "square", model="higgsfield-ai/soul/standard")
    assert result["success"] is True, result
    assert result["model"] == "higgsfield-ai/soul/standard"
    assert _used_path(session).endswith("/higgsfield-ai/soul/standard")


def test_the_cli_route_honours_an_explicit_id_under_auto(monkeypatch, getter):
    seen = {}

    class StubCLI:
        def __init__(self, binary, timeout_s=1200):
            pass

        def generate(self, spec, **kwargs):
            seen["spec"] = spec.id
            return {"status": "completed", "video": {"url": "https://cdn/cli.mp4"}}

    monkeypatch.setattr(providers, "HiggsfieldCLI", StubCLI)
    monkeypatch.setattr(providers, "save_url_video", lambda url, prefix="video", **_: "/cache/cli.mp4")
    monkeypatch.setattr(settings_mod.shutil, "which", lambda name: "/usr/bin/higgsfield")
    provider = providers.HiggsfieldVideoProvider(cli_settings(getter, video_model="auto"))
    result = provider.generate("waves", model="kling3_0", aspect_ratio="16:9")
    assert result["success"] is True, result
    assert seen["spec"] == "kling3_0"


@pytest.mark.parametrize("requested", ["", None, "auto", "AUTO", " auto "])
def test_empty_or_auto_still_routes(getter, requested):
    settings = settings_mod.Settings.load(api_settings(getter, video_model="auto"))
    assert settings.wants_auto("video", requested) is True


def test_a_foreign_requested_id_does_not_disable_auto(getter):
    """An id that is not in this route's catalog is skipped, never trusted."""
    settings = settings_mod.Settings.load(api_settings(getter, video_model="auto"))
    assert settings.wants_auto("video", "fal-ai/some-other-model") is True
    assert settings.wants_auto("video", "kling3_0") is True  # a CLI id on the API route


def test_a_catalog_id_of_the_other_kind_does_not_disable_auto(getter):
    settings = settings_mod.Settings.load(api_settings(getter, video_model="auto"))
    assert settings.wants_auto("video", "higgsfield-ai/soul/standard") is True


def test_an_explicit_id_wins_over_a_host_auto(monkeypatch, getter):
    monkeypatch.setattr(settings_mod, "_host_model", lambda kind: "auto")
    settings = settings_mod.Settings.load(api_settings(getter))
    assert settings.wants_auto("video") is True
    assert settings.wants_auto("video", "minimax/h3/text-to-video") is False


# -- A3 / S2 (D-AUTO-2): under auto the host sees "auto" and the envelope ---


def _envelope(specs):
    specs = list(specs)
    return {
        "modalities": {m for s in specs for m in s.modalities},
        "refs": max(s.extra_references for s in specs),
        "audio": any(s.supports_audio for s in specs),
        "negative": any(s.supports_negative_prompt for s in specs),
        "seed": any(s.supports_seed for s in specs),
        "aspects": {a for s in specs for a in s.aspect_ratios},
        "resolutions": {r for s in specs for r in s.resolutions},
    }


def test_default_model_is_auto_under_auto_on_both_kinds_and_routes(monkeypatch, getter):
    api_image = providers.HiggsfieldImageProvider(api_settings(getter, image_model="auto"))
    api_video = providers.HiggsfieldVideoProvider(api_settings(getter, video_model="auto"))
    assert api_image.default_model() == "auto"
    assert api_video.default_model() == "auto"
    monkeypatch.setattr(settings_mod.shutil, "which", lambda name: "/usr/bin/higgsfield")
    cli_image = providers.HiggsfieldImageProvider(
        cli_settings(getter, image_model="auto", model_cache_ttl_hours=0)
    )
    cli_video = providers.HiggsfieldVideoProvider(
        cli_settings(getter, video_model="auto", model_cache_ttl_hours=0)
    )
    assert cli_image.default_model() == "auto"
    assert cli_video.default_model() == "auto"


def test_default_model_is_unchanged_without_auto(getter):
    assert (
        providers.HiggsfieldImageProvider(api_settings(getter)).default_model()
        == catalog.API_DEFAULT_IMAGE
    )
    assert (
        providers.HiggsfieldVideoProvider(api_settings(getter)).default_model()
        == catalog.API_DEFAULT_VIDEO
    )


def test_a_pinned_plugin_model_is_still_the_default_model(getter):
    provider = providers.HiggsfieldVideoProvider(
        api_settings(getter, video_model="kling-video/v3.0/pro/text-to-video")
    )
    assert provider.default_model() == "kling-video/v3.0/pro/text-to-video"


def test_api_image_capabilities_are_the_envelope_under_auto(getter):
    caps = providers.HiggsfieldImageProvider(
        api_settings(getter, image_model="auto")
    ).capabilities()
    expected = _envelope(catalog.API_IMAGE_MODELS.values())
    assert set(caps["modalities"]) == {"text", "image"} == expected["modalities"]
    assert caps["max_reference_images"] == expected["refs"] == 9
    assert caps["creative_controls"] == ["resolution"]


def test_api_video_capabilities_are_the_envelope_under_auto(getter):
    caps = providers.HiggsfieldVideoProvider(
        api_settings(getter, video_model="auto")
    ).capabilities()
    expected = _envelope(catalog.API_VIDEO_MODELS.values())
    assert set(caps["modalities"]) == {"text", "image"}
    assert caps["max_reference_images"] == expected["refs"]
    assert caps["supports_negative_prompt"] is True
    assert caps["supports_seed"] is True
    assert caps["supports_upscale"] is False
    assert set(caps["aspect_ratios"]) == expected["aspects"]
    assert set(caps["resolutions"]) == expected["resolutions"]
    assert caps["supports_audio"] is expected["audio"]
    assert caps["min_duration"] == 1  # PixVerse
    assert caps["max_duration"] == 30  # Wan 3.0 / Seedance 2.5


def test_cli_capabilities_are_the_envelope_under_auto(monkeypatch, getter):
    monkeypatch.setattr(settings_mod.shutil, "which", lambda name: "/usr/bin/higgsfield")
    image = providers.HiggsfieldImageProvider(
        cli_settings(getter, image_model="auto", model_cache_ttl_hours=0)
    ).capabilities()
    expected_image = _envelope(catalog.CLI_IMAGE_MODELS.values())
    assert set(image["modalities"]) == {"text", "image"}
    assert image["max_reference_images"] == expected_image["refs"] == 15
    video = providers.HiggsfieldVideoProvider(
        cli_settings(getter, video_model="auto", model_cache_ttl_hours=0)
    ).capabilities()
    expected_video = _envelope(catalog.CLI_VIDEO_MODELS.values())
    assert video["supports_audio"] is True
    assert video["max_reference_images"] == expected_video["refs"] == 8
    assert set(video["aspect_ratios"]) == expected_video["aspects"]
    assert set(video["resolutions"]) == expected_video["resolutions"]
    assert video["min_duration"] == 2 and video["max_duration"] == 30


def test_capabilities_are_unchanged_when_a_model_is_pinned(getter):
    provider = providers.HiggsfieldVideoProvider(api_settings(getter))
    spec = catalog.API_VIDEO_MODELS[catalog.API_DEFAULT_VIDEO]
    caps = provider.capabilities()
    assert caps["modalities"] == list(spec.modalities)
    assert caps["max_reference_images"] == 0
    assert caps["min_duration"] == 6 and caps["max_duration"] == 10


def test_the_host_video_schema_offers_image_inputs_under_auto(monkeypatch, getter):
    """Hermes builds the schema from capabilities(); under auto it must offer i2v."""
    video_tool = pytest.importorskip("tools.video_generation_tool")
    provider = providers.HiggsfieldVideoProvider(api_settings(getter, video_model="auto"))
    monkeypatch.setattr(video_tool, "_resolve_active_provider", lambda: provider)
    monkeypatch.setattr(video_tool, "_read_configured_video_model", lambda: None)
    schema = video_tool._build_dynamic_video_schema()
    properties = schema["parameters"]["properties"]
    assert "image_url" in properties
    assert "text-to-video only" not in schema["description"]
    # No API video model takes sources beyond image_url, so advertising extra
    # reference slots would offer an input the router must then refuse.
    assert "reference_image_urls" not in properties


def test_the_host_video_schema_offers_multi_reference_under_auto_on_the_cli(monkeypatch, getter):
    """The CLI route does have multi-reference models, and they must be reachable."""
    video_tool = pytest.importorskip("tools.video_generation_tool")
    provider = providers.HiggsfieldVideoProvider(cli_settings(getter, video_model="auto"))
    monkeypatch.setattr(video_tool, "_resolve_active_provider", lambda: provider)
    monkeypatch.setattr(video_tool, "_read_configured_video_model", lambda: None)
    schema = video_tool._build_dynamic_video_schema()
    properties = schema["parameters"]["properties"]
    assert "image_url" in properties
    assert properties["reference_image_urls"]["maxItems"] == 8


def test_the_host_image_schema_offers_editing_under_auto(monkeypatch, getter):
    image_tool = pytest.importorskip("tools.image_generation_tool")
    provider = providers.HiggsfieldImageProvider(api_settings(getter, image_model="auto"))
    monkeypatch.setattr(image_tool, "_read_configured_image_provider", lambda: "higgsfield")
    monkeypatch.setattr(image_tool, "_managed_model_plugin", lambda: None)
    monkeypatch.setattr(image_tool, "_read_configured_image_model", lambda: None)
    monkeypatch.setattr(image_tool, "_get_plugin_provider", lambda name, force=False: provider)
    properties = image_tool._build_dynamic_image_schema()["parameters"]["properties"]
    assert "image_url" in properties
    assert "reference_image_urls" in properties


def test_the_host_hands_auto_back_unchanged(monkeypatch, getter):
    """The video tool passes ``model=default_model()`` straight to generate(): auto must route."""
    session = patch_api(monkeypatch, [submit_ok(), video_job()])
    provider = providers.HiggsfieldVideoProvider(api_settings(getter, video_model="auto"))
    result = provider.generate("waves", model=provider.default_model(), aspect_ratio="16:9")
    assert result["success"] is True, result
    assert result["model"] == "alibaba/wan-3.0/text-to-video"
    assert _used_path(session).endswith("/alibaba/wan-3.0/text-to-video")


# -- A4 / S4: a reference request does not require an aspect_ratio field ------


def dropped(choice):
    return {row.model_id: row.dropped for row in choice.candidates}


def test_a4_reference_requests_keep_models_without_an_aspect_field():
    """For image-to-video the framing follows the source; no aspect field is fine."""
    choice = auto.choose(
        catalog.VIDEO,
        auto.Requirements(needs_reference=True, aspect="16:9"),
        catalog.API_VIDEO_MODELS,
    )
    assert choice.model_id == "kling-video/v2.5-turbo/standard/image-to-video", choice.reason
    assert "no aspect_ratio field" not in dropped(choice)[
        "kling-video/v2.5-turbo/standard/image-to-video"
    ]
    # Without a source image there is nothing to take the framing from.
    text_only = auto.choose(
        catalog.VIDEO, auto.Requirements(aspect="16:9"), catalog.API_VIDEO_MODELS
    )
    assert "no aspect_ratio field" in dropped(text_only)[
        "minimax/hailuo-2.3/standard/text-to-video"
    ]


# -- A5 / S4: the reference count reaches the router -------------------------


def test_a5_auto_image_pick_honours_the_reference_count(monkeypatch, getter):
    """Four sources: qwen edit takes three, so auto must pick the model that takes ten."""
    session = patch_api(monkeypatch, [submit_ok(), image_job()])
    provider = providers.HiggsfieldImageProvider(api_settings(getter, image_model="auto"))
    refs = [f"https://cdn/ref{index}.png" for index in range(1, 4)]
    result = provider.generate(
        "merge these", "square", image_url="https://cdn/ref0.png", reference_image_urls=refs
    )
    assert result["success"] is True, result
    assert result["model"] == "xai/grok-imagine-image-2.0"
    assert "qwen-image-3/edit" not in session.calls[0]["url"]
    assert session.calls[0]["url"].endswith("/xai/grok-imagine-image-2.0")


def test_a5_more_references_than_any_model_takes_refuses_naming_the_limit(monkeypatch, getter):
    session = patch_api(monkeypatch, [])
    provider = providers.HiggsfieldImageProvider(api_settings(getter, image_model="auto"))
    refs = [f"https://cdn/ref{index}.png" for index in range(1, 11)]
    result = provider.generate(
        "merge these", "square", image_url="https://cdn/ref0.png", reference_image_urls=refs
    )
    assert result["success"] is False, result
    assert result["error_type"] == "invalid_input"
    assert "11 source images" in result["error"]
    assert "limit is 10" in result["error"]
    assert session.calls == [] and session.built == 0


# -- A5: the Wan 3.0 audio flag reaches the API payload ----------------------


def test_a5_audio_refuses_on_a_pinned_silent_video_model(monkeypatch, getter):
    session = patch_api(monkeypatch, [])
    provider = providers.HiggsfieldVideoProvider(api_settings(getter))
    result = provider.generate(
        "waves",
        model="kling-video/v3.0-turbo/text-to-video",
        aspect_ratio="16:9",
        audio=True,
    )
    assert result["success"] is False, result
    assert result["error_type"] == "invalid_input"
    assert "audio" in result["error"]
    assert "kling-video/v3.0-turbo/text-to-video" in result["error"]
    assert session.calls == [] and session.built == 0


def test_a5_audio_selects_a_model_that_supports_it(monkeypatch, getter):
    """Wan 3.0 has native audio: audio=True must reach it instead of dropping all models."""
    session = patch_api(monkeypatch, [submit_ok(), video_job()])
    provider = providers.HiggsfieldVideoProvider(api_settings(getter, video_model="auto"))
    result = provider.generate("waves", aspect_ratio="16:9", audio=True)
    assert result["success"] is True, result
    assert result["model"] == "alibaba/wan-3.0/text-to-video"
    assert session.calls[0]["json"]["generate_audio"] is True


@pytest.mark.parametrize("audio,expected", [(False, False), (True, True), (None, True)])
def test_a5_wan_audio_flag_reaches_generate_audio(monkeypatch, getter, audio, expected):
    session = patch_api(monkeypatch, [submit_ok(), video_job()])
    provider = providers.HiggsfieldVideoProvider(api_settings(getter))
    result = provider.generate(
        "waves",
        model="alibaba/wan-3.0/text-to-video",
        aspect_ratio="16:9",
        audio=audio,
    )
    assert result["success"] is True, result
    assert session.calls[0]["json"]["generate_audio"] is expected


# -- D-CAP-3: the CLI route drops credit prices it cannot stand behind ------


def test_dcap3_the_credit_cap_drops_an_over_cap_candidate():
    choice = auto.choose(
        catalog.IMAGE, None, catalog.CLI_IMAGE_MODELS, cap_credits=1.0, quality="high"
    )
    # gpt_image_2_5 is the benchmark ladder's top rung and costs 0.25 credits.
    assert choice.model_id == "gpt_image_2_5"
    assert "over max_credits 1" in dropped(choice)["nano_banana_2"]
    assert "under max_credits 1" in choice.reason


def test_dcap3_an_unpriced_cli_candidate_is_dropped_under_a_credit_cap():
    """A clip price for another duration is unknown for this request: never free."""
    unknown = dataclasses.replace(catalog.CLI_VIDEO_MODELS["wan2_7"], price="$0.30 (5 s)")
    candidates = {
        unknown.id: unknown,
        "kling3_0_turbo": catalog.CLI_VIDEO_MODELS["kling3_0_turbo"],
    }
    choice = auto.choose(
        catalog.VIDEO, auto.Requirements(duration_s=10), candidates, cap_credits=5
    )
    assert choice.model_id == "kling3_0_turbo"
    assert "not documented in credits" in dropped(choice)["wan2_7"]


def test_f2_an_unpriced_cli_model_makes_room_for_a_priced_one():
    unpriced = dataclasses.replace(catalog.CLI_IMAGE_MODELS["text2image_soul_v2"], price="")
    candidates = {**catalog.CLI_IMAGE_MODELS, unpriced.id: unpriced}
    choice = auto.choose(catalog.IMAGE, None, candidates, cap_credits=5)
    assert choice.model_id == "gpt_image_2_5"
    assert "not documented" in dropped(choice)["text2image_soul_v2"]


def test_a7_a_credit_cap_does_not_veto_an_api_pick():
    """max_credits is a plan-credit cap; on the USD route it must not refuse anything."""
    choice = auto.choose(
        catalog.IMAGE,
        auto.Requirements(needs_reference=True),
        catalog.API_IMAGE_MODELS,
        cap_credits=10,
    )
    assert choice.model_id and not choice.refused
    assert "max_credits" not in choice.reason


# -- D-CAP-4: the API route leaves unknown and range prices to /estimate -----


def test_dcap4_a_range_spanning_api_price_is_kept_for_the_live_estimate():
    spec = catalog.API_VIDEO_MODELS["alibaba/wan-3.0/text-to-video"]
    choice = auto.choose(
        catalog.VIDEO, auto.Requirements(aspect="16:9"), {spec.id: spec}, cap_usd=0.5
    )
    assert choice.model_id == spec.id and not choice.refused, choice.refused


def test_dcap4_an_unpriced_api_model_is_kept_for_the_live_estimate():
    spec = catalog.API_IMAGE_MODELS["alibaba/qwen-image-3/edit"]
    choice = auto.choose(
        catalog.IMAGE,
        auto.Requirements(needs_reference=True),
        {spec.id: spec},
        cap_usd=0.5,
        route="api",
    )
    assert choice.model_id == spec.id and not choice.refused
    assert "price is unknown" in choice.reason


# -- D-CAP-5: one price basis, and the estimate prices the submitted model ---


def test_dcap5_cap_boundary_prices_and_submits_the_same_model(monkeypatch, getter):
    """A $0.1575 model at a $0.1575 cap runs: the estimate, submit and result agree."""
    session = patch_api(
        monkeypatch,
        [FakeResponse(200, {"usd": "0.1575"}), submit_ok(), video_job()],
    )
    provider = providers.HiggsfieldVideoProvider(
        api_settings(getter, video_model="auto", max_cost_usd=0.1575)
    )
    result = provider.generate(
        "animate", image_url="https://cdn/ref0.png", aspect_ratio="16:9", duration=5
    )
    assert result["success"] is True, result
    model_id = "kling-video/v2.5-turbo/standard/image-to-video"
    assert result["model"] == model_id
    assert "/estimate/" + model_id in session.calls[0]["url"]
    assert session.calls[1]["url"].endswith("/" + model_id)


def test_dcap5_one_cent_over_the_cap_refuses_naming_the_model(monkeypatch, getter):
    session = patch_api(monkeypatch, [])
    provider = providers.HiggsfieldVideoProvider(
        api_settings(getter, video_model="auto", max_cost_usd=0.1475)
    )
    result = provider.generate(
        "animate", image_url="https://cdn/ref0.png", aspect_ratio="16:9", duration=5
    )
    assert result["success"] is False, result
    assert result["error_type"] == "cost_limit"
    assert "kling-video/v2.5-turbo/standard/image-to-video" in result["error"]
    assert "max_cost_usd 0.1475" in result["error"]
    assert session.calls == [] and session.built == 0
