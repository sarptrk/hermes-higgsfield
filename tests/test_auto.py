"""The ``auto`` router: filtering, ladder order, caps and refusals.

``auto`` is a pure module, so these tests pin the whole decision: which model a
request gets, why every other model was dropped, and when the router refuses
instead of downgrading. The providers are tested separately in
``test_providers.py``; here the function is the only subject.
"""

from __future__ import annotations

import dataclasses
import inspect

import pytest
from _bootstrap import PLUGIN

auto = PLUGIN.auto
catalog = PLUGIN.catalog

API_IMAGE = catalog.API_IMAGE_MODELS
API_VIDEO = catalog.API_VIDEO_MODELS
CLI_IMAGE = catalog.CLI_IMAGE_MODELS
CLI_VIDEO = catalog.CLI_VIDEO_MODELS


def dropped(choice) -> dict[str, str]:
    return {row.model_id: row.dropped for row in choice.candidates if row.dropped}


# -- the ladders ------------------------------------------------------------


@pytest.mark.parametrize("kind", [catalog.IMAGE, catalog.VIDEO])
def test_every_catalog_model_sits_on_exactly_one_rung(kind):
    """A new catalog entry cannot be silently unranked: the ladder has to name it."""
    ladder = auto.LADDERS[kind]
    assert len(ladder) == len(set(ladder)), "a rung is duplicated"
    catalog_ids = set(catalog.catalog("cli", kind)) | set(catalog.catalog("api", kind))
    assert set(ladder) == catalog_ids


@pytest.mark.parametrize("kind", [catalog.IMAGE, catalog.VIDEO])
def test_every_rung_is_commented_with_its_trade_off(kind):
    """Each rung's line in auto.py sits under a comment: price and speed/quality."""
    source = inspect.getsource(auto)
    marker = f"{kind.upper()}_LADDER: tuple[str, ...] = (\n"
    block = source.split(marker, 1)[1].split("\n)\n", 1)[0]
    lines = [line for line in block.splitlines() if line.strip()]
    rungs = [line for line in lines if line.strip().startswith('"')]
    assert rungs, "ladder not found in the source"
    for index, line in enumerate(lines):
        if line.strip().startswith('"'):
            previous = lines[index - 1].strip()
            assert previous.startswith("#"), f"{line.strip()} has no comment above it"
            assert "—" in previous, f"{line.strip()}'s comment names no trade-off"


def test_the_router_imports_no_settings_at_module_level():
    """`auto` must stay pure: settings would make it depend on config and secrets."""
    source = inspect.getsource(auto)
    assert "from .settings" not in source
    assert "import settings" not in source
    choice = auto.choose(catalog.IMAGE, None, API_IMAGE)
    assert choice.model_id


# -- standard / high --------------------------------------------------------


def test_standard_image_on_the_api_route_picks_the_docs_quickstart_model():
    choice = auto.choose(catalog.IMAGE, auto.Requirements(aspect="16:9"), API_IMAGE)
    assert choice.model_id == "higgsfield-ai/soul/v2/standard"
    assert "cheapest" in choice.reason
    assert "$0.004" in choice.reason
    # `standard` is sorted by price, not by the benchmark ladder.
    assert "public benchmark" not in choice.reason


def test_standard_image_on_the_cli_route_picks_the_cheapest_curated_model():
    choice = auto.choose(catalog.IMAGE, None, CLI_IMAGE)
    assert choice.model_id == "text2image_soul_v2"
    assert "0.12 credits" in choice.reason


def test_quality_high_walks_the_same_ladder_from_the_best_end():
    assert auto.choose(catalog.IMAGE, None, CLI_IMAGE).model_id == "text2image_soul_v2"
    assert auto.choose(catalog.IMAGE, None, CLI_IMAGE, quality="high").model_id == "gpt_image_2_5"
    assert auto.choose(catalog.VIDEO, None, CLI_VIDEO, quality="high").model_id == "seedance_2_5"


def test_quality_high_picks_the_benchmark_leader_on_each_route():
    """The best end is the measured best, not the priciest rung (report 2026-11-28)."""
    assert auto.choose(catalog.IMAGE, None, CLI_IMAGE, quality="high").model_id == "gpt_image_2_5"
    assert (
        auto.choose(catalog.IMAGE, None, API_IMAGE, quality="high").model_id
        == "xai/grok-imagine-image-2.0"
    )
    assert auto.choose(catalog.VIDEO, None, CLI_VIDEO, quality="high").model_id == "seedance_2_5"
    assert (
        auto.choose(catalog.VIDEO, None, API_VIDEO, quality="high").model_id
        == "alibaba/wan-3.0/text-to-video"
    )


def test_the_ladder_ranks_measured_quality_ahead_of_price():
    """Wan 3.0 t2v is both cheapest and #1 T2V; Nano Banana 2 beats its Pro sibling."""
    image = auto.IMAGE_LADDER
    assert image.index("nano_banana_flash") > image.index("nano_banana_2")
    video = auto.VIDEO_LADDER
    assert video.index("alibaba/wan-3.0/text-to-video") > video.index("veo3_1")
    assert video[-1] == "alibaba/wan-3.0/text-to-video"
    assert image[-1] == "gpt_image_2_5"


def test_a_high_pick_cites_the_benchmark_basis():
    choice = auto.choose(catalog.IMAGE, None, CLI_IMAGE, quality="high")
    assert "ranked by public benchmark" in choice.reason
    assert "2026-11-28" in choice.reason


def test_an_unbenchmarked_high_pick_says_no_public_benchmark():
    """The Soul family has no public score: the reason must not imply a measured win."""
    souls = {
        key: API_IMAGE[key]
        for key in (
            "higgsfield-ai/soul/v2/standard",
            "higgsfield-ai/soul/cinema",
            "higgsfield-ai/soul/standard",
        )
    }
    choice = auto.choose(catalog.IMAGE, None, souls, quality="high")
    assert choice.model_id == "higgsfield-ai/soul/standard"
    assert "no public benchmark" in choice.reason
    assert "ranked by public benchmark" not in choice.reason


def test_standard_video_never_picks_a_model_the_provider_would_refuse():
    """No source image: a text-to-video model, not the cheaper i2v rung."""
    choice = auto.choose(catalog.VIDEO, auto.Requirements(aspect="16:9"), API_VIDEO)
    assert choice.model_id == "alibaba/wan-3.0/text-to-video"
    assert "needs a source image" in dropped(choice)["kling-video/v2.5-turbo/standard/image-to-video"]


# -- requirements -----------------------------------------------------------


def test_a_source_image_drops_text_only_models_with_a_named_reason():
    choice = auto.choose(
        catalog.IMAGE, auto.Requirements(needs_reference=True), API_IMAGE
    )
    assert choice.model_id in {"alibaba/qwen-image-3/edit", "xai/grok-imagine-image-2.0"}
    reasons = dropped(choice)
    assert "takes no source image" in reasons["higgsfield-ai/soul/v2/standard"]
    assert "takes no source image" in reasons["recraft/v4.1/text-to-image"]
    # Kept models are not marked as dropped.
    assert all(not row.dropped for row in choice.candidates if row.model_id == choice.model_id)


def test_audio_requirement_drops_silent_videos_with_a_named_reason():
    choice = auto.choose(
        catalog.VIDEO, auto.Requirements(wants_audio=True), CLI_VIDEO
    )
    reasons = dropped(choice)
    assert "no audio switch" in reasons["wan2_7"]
    assert "no audio switch" in reasons["veo3_1"]
    assert choice.model_id in {"kling3_0", "veo3_1_lite", "seedance_2_0", "seedance_2_5"}


def test_audio_is_ignored_for_images():
    """An image request cannot carry sound; --audio must not drop every model."""
    without = auto.choose(catalog.IMAGE, None, CLI_IMAGE)
    with_audio = auto.choose(catalog.IMAGE, auto.Requirements(wants_audio=True), CLI_IMAGE)
    assert without == with_audio


def test_aspect_mismatch_is_dropped_by_name_not_by_magic():
    choice = auto.choose(
        catalog.IMAGE, auto.Requirements(aspect="21:9"), API_IMAGE
    )
    reasons = dropped(choice)
    assert "no 21:9 framing" in reasons["higgsfield-ai/soul/v2/standard"]
    assert "16:9" in reasons["higgsfield-ai/soul/v2/standard"]
    assert choice.model_id  # some model still offers 21:9 (qwen t2i / recraft)


def test_duration_enum_mismatch_is_dropped_by_name():
    choice = auto.choose(
        catalog.VIDEO, auto.Requirements(duration_s=7), CLI_VIDEO
    )
    reasons = dropped(choice)
    assert "does not run 7 s" in reasons["veo3_1"]  # 4/6/8 s only
    assert choice.model_id  # a model with a 2-30 s bound still qualifies


def test_a_bound_mismatch_names_the_range():
    choice = auto.choose(catalog.VIDEO, auto.Requirements(duration_s=45), CLI_VIDEO)
    assert "runs 2-15 s, not 45 s" in dropped(choice)["wan2_7"]


def test_nothing_qualifies_refuses_and_says_which_requirements_failed():
    """No API video model runs 45 s, so audio + 45 s must refuse, not lie."""
    choice = auto.choose(
        catalog.VIDEO,
        auto.Requirements(wants_audio=True, aspect="16:9", duration_s=45),
        API_VIDEO,
    )
    assert choice.model_id == ""
    assert choice.refused
    assert "No video model" in choice.refused
    assert "audio" in choice.refused and "45 s" in choice.refused
    assert choice.refused_kind == "invalid_input"


# -- determinism ------------------------------------------------------------


def test_dict_order_never_changes_the_answer():
    forwards = dict(CLI_IMAGE)
    backwards = dict(reversed(list(CLI_IMAGE.items())))
    requirement = auto.Requirements(needs_reference=True, aspect="9:16")
    assert auto.choose(catalog.IMAGE, requirement, forwards) == auto.choose(
        catalog.IMAGE, requirement, backwards
    )
    # And the rows are ordered by the ladder, not by insertion order.
    assert [row.model_id for row in auto.choose(catalog.IMAGE, requirement, forwards).candidates] == [
        row.model_id for row in auto.choose(catalog.IMAGE, requirement, backwards).candidates
    ]


def test_an_unranked_model_never_beats_a_curated_rung():
    """A discovered CLI model is offered, but only after every curated rung."""
    unranked = dataclasses.replace(CLI_IMAGE["flux_2"], id="discovered_model", display="D")
    candidates = {**CLI_IMAGE, unranked.id: unranked}
    standard = auto.choose(catalog.IMAGE, None, candidates)
    assert standard.model_id == "text2image_soul_v2"
    assert standard.candidates[-1].model_id == "discovered_model"
    high = auto.choose(catalog.IMAGE, None, candidates, quality="high")
    assert high.model_id == "gpt_image_2_5"


def test_an_unranked_model_is_picked_when_it_is_the_only_one_left():
    unranked = dataclasses.replace(
        CLI_IMAGE["flux_2"], id="discovered_model", aspect_ratios=("7:3",)
    )
    choice = auto.choose(
        catalog.IMAGE, auto.Requirements(aspect="7:3"), {unranked.id: unranked}
    )
    assert choice.model_id == "discovered_model"
    assert "not on the quality ladder" in choice.reason


# -- caps -------------------------------------------------------------------


def test_cap_credits_refuses_and_names_the_cheapest_qualifying_alternative():
    choice = auto.choose(catalog.IMAGE, None, CLI_IMAGE, cap_credits=0.1)
    assert choice.model_id == ""  # never a silent downgrade
    assert choice.refused_kind == "cost_limit"
    assert "over max_credits 0.1" in choice.refused
    assert "cheapest qualifying alternative is gpt_image_2_5 at 0.25 credits" in choice.refused
    assert "also exceeds max_credits 0.1" in choice.refused


def test_cap_usd_refuses_and_names_the_cheapest_qualifying_alternative():
    choice = auto.choose(catalog.IMAGE, None, API_IMAGE, cap_usd=0.002)
    assert choice.model_id == ""
    assert "over max_cost_usd 0.002" in choice.refused
    assert "cheapest qualifying alternative is higgsfield-ai/soul/cinema at $0.004" in choice.refused


def test_a_cap_the_pick_fits_is_reported_not_silent():
    choice = auto.choose(catalog.IMAGE, None, CLI_IMAGE, cap_credits=0.2)
    assert choice.model_id == "text2image_soul_v2"
    assert "under max_credits 0.2" in choice.reason


def test_a_cap_in_another_currency_does_not_apply():
    """max_credits is a plan-credit cap: it says nothing about a USD-priced route."""
    choice = auto.choose(catalog.IMAGE, None, API_IMAGE, cap_credits=0.001)
    assert choice.model_id == "higgsfield-ai/soul/v2/standard"


def test_an_unknown_price_is_reported_never_treated_as_free():
    """qwen-image-3/edit has no documented price: the reason has to say so."""
    choice = auto.choose(
        catalog.IMAGE,
        auto.Requirements(needs_reference=True, aspect="1:1"),
        {key: API_IMAGE[key] for key in ("alibaba/qwen-image-3/edit",)},
    )
    assert choice.model_id == "alibaba/qwen-image-3/edit"
    assert "price is unknown" in choice.reason


def test_an_unknown_price_under_a_cap_is_a_refusal():
    """A cap that cannot be checked is not the same as no cap."""
    choice = auto.choose(
        catalog.IMAGE,
        auto.Requirements(needs_reference=True),
        {"alibaba/qwen-image-3/edit": API_IMAGE["alibaba/qwen-image-3/edit"]},
        cap_usd=0.5,
    )
    assert choice.model_id == ""
    assert choice.refused_kind == "cost_limit"
    assert "not documented" in choice.refused and "max_cost_usd 0.5" in choice.refused


# -- prices -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("model_id", "duration", "value", "currency", "text"),
    [
        ("gpt_image_2_5", None, 0.25, "credits", "0.25 credits"),
        ("higgsfield-ai/soul/v2/standard", None, 0.004, "usd", "$0.004"),
        (
            "kling-video/v2.5-turbo/pro/text-to-video",
            10,
            0.525,
            "usd",
            "$0.525 at $0.0525/s for 10 s",
        ),
        (
            "kling-video/v3.0-turbo/text-to-video",
            5,
            0.5245,
            "usd",
            "$0.4195-$0.5245 at $0.0839–$0.1049/s for 5 s",
        ),
        ("pixverse/v6/text-to-video", None, 0.3, "usd", "$0.30 per 5 s"),
        ("pixverse/v6/text-to-video", 10, None, "usd", "$0.30 per 5 s only; 10 s is not priced"),
        ("alibaba/qwen-image-3/edit", None, None, "", "no documented price"),
    ],
)
def test_documented_prices_are_parsed_without_guessing(
    model_id, duration, value, currency, text
):
    spec = catalog.API_IMAGE_MODELS.get(model_id) or catalog.API_VIDEO_MODELS.get(model_id) \
        or catalog.CLI_IMAGE_MODELS.get(model_id) or catalog.CLI_VIDEO_MODELS[model_id]
    price = auto.price_of(spec, duration)
    assert price.currency == currency
    if value is None:
        assert price.value is None
    else:
        assert price.value == pytest.approx(value)
    assert price.text == text


def test_an_undocumented_model_price_is_unknown_not_zero():
    empty = dataclasses.replace(CLI_IMAGE["flux_2"], price="")
    price = auto.price_of(empty)
    assert price.value is None and not price.known
    assert "no documented price" in price.text


def test_unknown_kind_and_quality_are_programming_errors():
    with pytest.raises(ValueError):
        auto.choose("audio", None, CLI_IMAGE)
    with pytest.raises(ValueError):
        auto.choose(catalog.IMAGE, None, CLI_IMAGE, quality="best")
