"""G3: a named price field that is present but unreadable fails the whole estimate.

``cost_of`` must never skip a dict-valued ``usd`` and then read a cheaper
``price`` behind it: ``{"usd": {}, "price": "0.01"}`` is an unreadable answer, so
a cap refuses it. Only the structural containers are searched.
"""

from __future__ import annotations

import pytest
from _bootstrap import PLUGIN
from fakes import FakeResponse
from test_providers import api_settings, patch_api

api_mod = PLUGIN.api_client
providers = PLUGIN.providers


@pytest.mark.parametrize(
    "body",
    [
        {"usd": {}, "price": "0.01"},
        {"usd": {"amount": "9.00"}, "price": "0.01"},
        {"cost": {"usd": "9.00"}, "price_usd": 0.01},
        {"estimate": {"usd": {}, "price": "0.01"}},
        {"data": {"pricing": {"usd": [], "price_usd": "0.01"}}},
    ],
    ids=["dict-usd", "amount-usd", "dict-cost", "nested", "deep"],
)
def test_a_present_but_unreadable_named_price_is_none(body):
    assert api_mod.cost_of(body) is None


def test_the_documented_and_per_second_shapes_still_price():
    assert api_mod.cost_of({"usd": "0.094"}) == pytest.approx(0.094)
    assert api_mod.cost_of({"estimate": {"usd": 0}}) == 0.0
    assert api_mod.cost_of({"data": {"result": {"price_usd": 1.5}}}) == 1.5
    description = {
        "type": "description",
        "pricing_description": (
            "Standard self-serve rates in USD per video second: 1080p: $0.1049. "
            "Total price = selected rate × output duration in seconds."
        ),
    }
    assert api_mod.cost_of(description) is None  # no named USD field at all
    assert api_mod.per_second_cost(description, {"resolution": "1080p", "duration": 5}) == (
        pytest.approx(0.5245)
    )


def test_a_dict_price_is_refused_under_a_cap_before_anything_is_submitted(
    monkeypatch, getter
):
    session = patch_api(monkeypatch, [FakeResponse(200, {"usd": {}, "price": "0.01"})])
    provider = providers.HiggsfieldImageProvider(api_settings(getter, max_cost_usd=0.25))
    result = provider.generate("x")
    assert result["success"] is False
    assert result["error_type"] == "cost_limit"
    assert len(session.calls) == 1  # the estimate only: nothing was submitted
