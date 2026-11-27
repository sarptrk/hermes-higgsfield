"""Per-second ``description`` estimates and the USD cap they now satisfy.

Live answer shapes (free, authenticated probes, 2026-11-27): ``type: estimate``
carries ``usd``; Kling/Seedance/Wan answer ``type: description`` with only a
per-second rate table, which used to make ``max_cost_usd`` refuse those models.
"""

from __future__ import annotations

import pytest
from _bootstrap import PLUGIN
from fakes import FakeResponse, FakeSession

api_mod = PLUGIN.api_client
catalog = PLUGIN.catalog
providers = PLUGIN.providers

KLING_TURBO = (
    "Standard self-serve rates in USD per video second: 720p: $0.0839; "
    "1080p: $0.1049. Total price = selected rate × output duration in seconds."
)
KLING_STD = (
    "Standard self-serve rates in USD per video second: 720p: $0.0714. "
    "Total price = selected rate × output duration in seconds. For explicit "
    "multi-shot requests, output duration is the sum of the shot durations."
)
TOKEN_PRICING = (
    "Per 1M tokens: text input $5, cached text input $1.25, text output $10; "
    "image input $8, cached image input $2, image output $30."
)


def description(text: str) -> dict:
    return {"type": "description", "pricing_description": text}


def spec_of(path: str):
    return catalog.API_VIDEO_MODELS[path]


# -- the happy path -------------------------------------------------------------


def test_rate_comes_from_the_payload_resolution_case_insensitively():
    spec = spec_of("kling-video/v3.0-turbo/text-to-video")
    body = description(KLING_TURBO)
    assert api_mod.per_second_cost(body, {"duration": 5, "resolution": "720p"}, spec) == pytest.approx(0.4195)
    assert api_mod.per_second_cost(body, {"duration": 5, "resolution": "1080p"}, spec) == pytest.approx(0.5245)
    # The payload is built from a case-insensitive pick, but accept any case.
    assert api_mod.per_second_cost(body, {"duration": 5, "resolution": "1080P"}, spec) == pytest.approx(0.5245)


def test_a_model_without_a_resolution_field_uses_its_only_rate():
    # Kling 3.0 Standard's page has no resolution field, so its table has one rate.
    assert api_mod.per_second_cost(
        description(KLING_STD), {"duration": 10}, spec_of("kling-video/v3.0/std/text-to-video")
    ) == pytest.approx(0.714)


def test_no_resolution_falls_back_to_the_highest_rate():
    # Conservative: an absent resolution and no catalog default must not price
    # at the cheapest tier.
    assert api_mod.per_second_cost(description(KLING_TURBO), {"duration": 5}) == pytest.approx(0.5245)


def test_no_resolution_uses_the_documented_default_when_one_is_known():
    spec = spec_of("wan/v2.7/text-to-video")  # default resolution 720p
    assert api_mod.per_second_cost(
        description(
            "Standard self-serve rates in USD per video second: 720p: $0.0750; "
            "1080p: $0.1125. Total price = selected rate × output duration in seconds."
        ),
        {"duration": 5},
        spec,
    ) == pytest.approx(0.375)


def test_no_duration_falls_back_to_the_documented_default():
    spec = spec_of("kling-video/v3.0-turbo/text-to-video")  # documented default 5 s
    assert api_mod.per_second_cost(description(KLING_TURBO), {"resolution": "720p"}, spec) == pytest.approx(0.4195)


# -- fail closed -----------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        description(TOKEN_PRICING),  # token pricing, not per second
        description("Standard self-serve rates in USD per video second: ask us."),
        description(""),
        {"type": "description"},
        {"type": "other", "pricing_description": KLING_TURBO},
    ],
)
def test_unpriceable_descriptions_return_none(body):
    assert api_mod.per_second_cost(body, {"duration": 5, "resolution": "720p"}) is None


def test_an_unknown_resolution_label_fails_closed():
    spec = spec_of("kling-video/v3.0-turbo/text-to-video")
    assert api_mod.per_second_cost(description(KLING_TURBO), {"duration": 5, "resolution": "4k"}, spec) is None


def test_no_duration_and_no_documented_default_fails_closed():
    # An unknown model path has no documented default; nothing to multiply by.
    assert api_mod.per_second_cost(description(KLING_TURBO), {"resolution": "720p"}) is None


@pytest.mark.parametrize("multi", [{"multi_shots": True}, {"multi_prompt": [{"prompt": "x", "duration": 3}]}])
def test_multi_shot_payloads_fail_closed(multi):
    spec = spec_of("kling-video/v3.0-turbo/text-to-video")
    payload = {"duration": 5, "resolution": "720p", **multi}
    assert api_mod.per_second_cost(description(KLING_TURBO), payload, spec) is None


# -- estimate() wiring -----------------------------------------------------------


def test_estimate_returns_the_derived_usd_and_keeps_the_raw_body():
    api = api_mod.HiggsfieldAPI("kid:secret", session=FakeSession([FakeResponse(200, description(KLING_TURBO))]))
    cost = api.estimate("kling-video/v3.0-turbo/text-to-video", {"duration": 5, "resolution": "1080p"})
    assert cost == pytest.approx(0.5245)
    assert api.last_estimate["type"] == "description"
    assert api.last_estimate["pricing_description"] == KLING_TURBO
    assert api.last_estimate["derivation"] == {
        "type": "per_second",
        "resolution": "1080p",
        "resolution_basis": "payload",
        "rate_usd": 0.1049,
        "duration_s": 5,
        "duration_basis": "payload",
        "usd": 0.5245,
    }


def test_estimate_keeps_type_estimate_behaviour_unchanged():
    body = {"type": "estimate", "credits": "1.500", "usd": "0.094", "discount": None}
    api = api_mod.HiggsfieldAPI("kid:secret", session=FakeSession([FakeResponse(200, body)]))
    assert api.estimate("higgsfield-ai/soul/standard", {"prompt": "x"}) == pytest.approx(0.094)
    assert api.last_estimate == body


def test_a_failed_parse_leaves_the_raw_body_without_a_derivation():
    api = api_mod.HiggsfieldAPI("kid:secret", session=FakeSession([FakeResponse(200, description(TOKEN_PRICING))]))
    assert api.estimate("marketing-studio/image", {"prompt": "x"}) is None
    assert "derivation" not in api.last_estimate


# -- the cap on a Kling 3.0 payload ---------------------------------------------


def test_cap_allows_a_kling_30_job_priced_from_the_description(monkeypatch, getter):
    from test_api_contract import RECEIPT, api_settings, done_video, patch_api

    session = patch_api(
        monkeypatch,
        [FakeResponse(200, description(KLING_TURBO)), FakeResponse(200, RECEIPT), done_video()],
    )
    provider = providers.HiggsfieldVideoProvider(api_settings(getter, max_cost_usd=0.5))
    result = provider.generate("a fox", model="kling-video/v3.0-turbo/text-to-video", duration=5)
    assert result["success"] is True, result
    assert len(session.calls) == 3  # estimate, submit, poll
    assert "/estimate/kling-video/v3.0-turbo/text-to-video" in session.calls[0]["url"]
    assert session.calls[1]["json"]["duration"] == 5


def test_cap_refuses_a_kling_30_job_above_the_cap(monkeypatch, getter):
    from test_api_contract import api_settings, patch_api

    session = patch_api(monkeypatch, [FakeResponse(200, description(KLING_TURBO))])
    provider = providers.HiggsfieldVideoProvider(api_settings(getter, max_cost_usd=0.3))
    result = provider.generate("a fox", model="kling-video/v3.0-turbo/text-to-video", duration=5)
    assert result["success"] is False
    assert result["error_type"] == "cost_limit"
    assert "$0.42" in result["error"] and "$0.30" in result["error"]
    assert "Nothing was submitted, uploaded or billed" in result["error"]
    assert len(session.calls) == 1  # the estimate only
