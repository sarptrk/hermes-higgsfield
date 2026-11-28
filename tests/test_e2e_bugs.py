"""Regressions for the bugs the 2026-11-27 live e2e run found (B1, B2)."""

from __future__ import annotations

from fakes import FakeResponse
from test_auto_commands import explain
from test_providers import api_settings, patch_api, providers


def test_b1_explain_video_says_text_to_video():
    text = explain("video", "--duration", "5")
    assert "Request: text-to-video" in text
    assert "text-to-image" not in text


def test_b1_explain_image_still_says_text_to_image():
    assert "Request: text-to-image" in explain("image")


def test_b2_sub_cent_cap_message_keeps_the_digits(monkeypatch, getter):
    patch_api(monkeypatch, [FakeResponse(200, {"usd": "0.004"})])
    provider = providers.HiggsfieldImageProvider(api_settings(getter, max_cost_usd=0.001))
    result = provider.generate("x")
    assert result["error_type"] == "cost_limit"
    assert "$0.004" in result["error"] and "$0.001" in result["error"]
    assert "$0.00 " not in result["error"]


def test_b2_whole_cent_amounts_unchanged(monkeypatch, getter):
    patch_api(monkeypatch, [FakeResponse(200, {"usd": "0.9"})])
    provider = providers.HiggsfieldImageProvider(api_settings(getter, max_cost_usd=0.25))
    result = provider.generate("x")
    assert "$0.90 is above max_cost_usd $0.25" in result["error"]


# -- B3: pixverse/v6/image-to-video failed live twice (1 s and 5 s) ----------

from _bootstrap import PLUGIN  # noqa: E402

auto = PLUGIN.auto
catalog = PLUGIN.catalog

PIXVERSE_I2V = "pixverse/v6/image-to-video"
I2V = auto.Requirements(needs_reference=True, reference_count=1)


def test_b3_auto_never_picks_the_failing_pixverse_i2v():
    only = {PIXVERSE_I2V: catalog.API_VIDEO_MODELS[PIXVERSE_I2V]}
    choice = auto.choose(catalog.VIDEO, I2V, only)
    assert choice.refused and not choice.model_id
    row = next(c for c in choice.candidates if c.model_id == PIXVERSE_I2V)
    assert "failed live" in row.dropped


def test_b3_auto_still_picks_another_i2v_model():
    choice = auto.choose(catalog.VIDEO, I2V, catalog.API_VIDEO_MODELS)
    assert choice.model_id and choice.model_id != PIXVERSE_I2V


def test_b3_pixverse_i2v_stays_in_the_catalog_for_explicit_pins():
    assert PIXVERSE_I2V in catalog.API_VIDEO_MODELS
    assert PIXVERSE_I2V in auto.VIDEO_LADDER
