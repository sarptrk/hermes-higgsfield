"""Answers observed live (free, authenticated calls, 2026-11-27), replayed offline.

* ``POST /<unknown model path>`` and ``POST /estimate/<unknown path>`` →
  ``404 {"detail": "model_not_found"}``;
* ``GET`` on a POST-only path (the old guessed ``/<model-path>/requests/<id>``) →
  ``405 {"detail": "Method Not Allowed"}``;
* ``GET /requests/<unknown id>/status`` → ``404 {"detail": "Not found"}``;
* ``POST /estimate/<path>`` → ``{"type": "estimate", "credits": "1.500", "usd":
  "0.094", "discount": null}`` for most models, but for Kling 2.5 Turbo Pro
  text-to-video ``{"type": "description", "pricing_description": "..."}`` with
  no ``usd``.

Nothing here touches the network.
"""

from __future__ import annotations

from datetime import UTC

import pytest
import requests
from _bootstrap import PLUGIN
from fakes import FakeResponse, FakeSession
from test_api_contract import api_settings, make_api, patch_api

errors_mod = PLUGIN.errors
providers = PLUGIN.providers

KLING_DESCRIPTION = {
    "type": "description",
    "pricing_description": (
        "Standard self-serve rates in USD per video second: 1080p: $0.0525. "
        "Total price = selected rate × output duration in seconds."
    ),
}
SOUL_ESTIMATE = {"type": "estimate", "credits": "1.500", "usd": "0.094", "discount": None}
RECEIPT = {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}


def _raised(session, call):
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        call(make_api(session))
    return caught.value


# -- 404 / 405 -----------------------------------------------------------------


def test_405_on_a_poll_is_a_wrong_endpoint_not_a_missing_model():
    session = FakeSession([FakeResponse(405, {"detail": "Method Not Allowed"})])
    error = _raised(session, lambda api: api.poll("/m/requests/r1", timeout_s=10, kind="image"))
    assert error.kind == "api_error"
    assert error.kind != "model_not_found"
    assert "405" in error.message and "Method Not Allowed" in error.message
    assert "not a missing model" in error.message
    assert len(session.calls) == 1  # not retried


def test_405_on_a_post_is_not_model_not_found_either():
    session = FakeSession([FakeResponse(405, {"detail": "Method Not Allowed"})])
    error = _raised(session, lambda api: api.submit("m", {"prompt": "x"}))
    assert error.kind == "api_error"


def test_404_on_a_status_poll_is_request_not_found_and_keeps_the_detail():
    session = FakeSession([FakeResponse(404, {"detail": "Not found"})])
    error = _raised(session, lambda api: api.poll("/requests/nope/status", timeout_s=10, kind="video"))
    assert error.kind == "request_not_found"
    assert "Not found" in error.message
    assert "dashboard" in error.hint


def test_404_model_not_found_on_submit_reads_the_detail():
    session = FakeSession([FakeResponse(404, {"detail": "model_not_found"})])
    error = _raised(session, lambda api: api.submit("no/such/model", {"prompt": "x"}))
    assert error.kind == "model_not_found"
    assert "no model at this path" in error.message


def test_a_non_json_405_body_is_still_a_wrong_endpoint():
    session = FakeSession([FakeResponse(405, text="<html>Method Not Allowed</html>")])
    error = _raised(session, lambda api: api.poll("/x", timeout_s=10, kind="image"))
    assert error.kind == "api_error"


# -- error bodies and retries ----------------------------------------------------


def test_malformed_json_in_an_error_body_is_reported_not_crashed():
    session = FakeSession([FakeResponse(400, text='{"detail": "bad inp')])
    error = _raised(session, lambda api: api.submit("m", {"prompt": "x"}))
    assert error.kind == "invalid_input"
    assert '{"detail": "bad inp' in error.message  # a bounded slice of what came back


def test_one_transient_poll_error_then_success():
    session = FakeSession(
        [
            FakeResponse(503, {"detail": "busy"}),
            requests.ConnectionError("reset"),
            FakeResponse(200, {"status": "completed", "images": [{"url": "https://cdn/o.png"}]}),
        ]
    )
    body = make_api(session).poll("/requests/r1/status", timeout_s=60, kind="image")
    assert body["status"] == "completed"
    assert len(session.calls) == 3


def test_retry_after_as_an_http_date_is_honoured():
    from datetime import datetime, timedelta
    from email.utils import format_datetime

    when = format_datetime(datetime.now(UTC) + timedelta(seconds=20), usegmt=True)
    session = FakeSession(
        [FakeResponse(429, {"detail": "slow down"}, {"Retry-After": when}), FakeResponse(200, RECEIPT)]
    )
    slept = []
    api = make_api(session)
    api._sleep = slept.append
    assert api.submit("m", {"prompt": "x"})["request_id"] == "r1"
    assert len(slept) == 1 and 15.0 <= slept[0] <= 21.0  # the date, not the 2s default


# -- estimate: the two live shapes -------------------------------------------------


def test_the_live_estimate_shape_is_read():
    api = make_api(FakeSession([FakeResponse(200, SOUL_ESTIMATE)]))
    assert api.estimate("higgsfield-ai/soul/standard", {"prompt": "x"}) == pytest.approx(0.094)
    assert api.last_estimate == SOUL_ESTIMATE


def test_a_description_estimate_has_no_usd_but_is_kept():
    api = make_api(FakeSession([FakeResponse(200, KLING_DESCRIPTION)]))
    assert api.estimate("kling-video/v2.5-turbo/pro/text-to-video", {"prompt": "x"}) is None
    assert api.last_estimate == KLING_DESCRIPTION


def test_a_failed_estimate_leaves_no_answer():
    api = make_api(FakeSession([FakeResponse(503, {"detail": "busy"})]))
    assert api.estimate("m", {"prompt": "x"}) is None
    assert api.last_estimate is None


def test_a_cap_refuses_a_description_estimate_before_submitting(monkeypatch, getter):
    session = patch_api(monkeypatch, [FakeResponse(200, KLING_DESCRIPTION)])
    provider = providers.HiggsfieldVideoProvider(api_settings(getter, max_cost_usd=1.0))
    result = provider.generate("a fox", model="kling-video/v2.5-turbo/pro/text-to-video")
    assert result["success"] is False
    assert result["error_type"] == "cost_limit"
    assert "$0.0525" in result["error"]  # the pricing description, verbatim
    assert "Nothing was submitted, uploaded or billed" in result["error"]
    assert "max_cost_usd to 0" in result["error"]
    assert len(session.calls) == 1  # the estimate only
    assert "/estimate/" in session.calls[0]["url"]


def test_without_a_cap_a_description_model_runs_and_no_estimate_is_asked(monkeypatch, getter):
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, RECEIPT),
            FakeResponse(200, {"status": "completed", "video": {"url": "https://cdn/v.mp4"}}),
        ],
    )
    result = providers.HiggsfieldVideoProvider(api_settings(getter)).generate("a fox")
    assert result["success"] is True
    assert not any("/estimate/" in call["url"] for call in session.calls)


def test_a_cap_lets_a_priced_job_through(monkeypatch, getter):
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, SOUL_ESTIMATE),
            FakeResponse(200, RECEIPT),
            FakeResponse(200, {"status": "completed", "images": [{"url": "https://cdn/o.png"}]}),
        ],
    )
    result = providers.HiggsfieldImageProvider(api_settings(getter, max_cost_usd=0.5)).generate("x")
    assert result["success"] is True
    assert len(session.calls) == 3


def test_a_cap_refuses_when_the_price_check_itself_fails(monkeypatch, getter):
    # Fail closed: with a cap set, a 503 on /estimate must not turn into an unchecked job.
    session = patch_api(monkeypatch, [FakeResponse(503, {"detail": "busy"})])
    provider = providers.HiggsfieldImageProvider(api_settings(getter, max_cost_usd=0.5))
    result = provider.generate("a fox")
    assert result["success"] is False
    assert result["error_type"] == "cost_limit"
    assert "price check" in result["error"]
    assert "Nothing was submitted, uploaded or billed" in result["error"]
    assert all("/estimate/" in call["url"] for call in session.calls)  # never submitted


def test_the_default_api_video_model_is_priced_in_usd_so_a_cap_works(monkeypatch, getter):
    hailuo = {"type": "estimate", "credits": "4.480", "usd": "0.280", "discount": None}
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, hailuo),
            FakeResponse(200, RECEIPT),
            FakeResponse(200, {"status": "completed", "video": {"url": "https://cdn/v.mp4"}}),
        ],
    )
    result = providers.HiggsfieldVideoProvider(api_settings(getter, max_cost_usd=0.5)).generate("a fox")
    assert result["success"] is True, result
    assert result["model"] == "minimax/hailuo-2.3/standard/text-to-video"
    assert "/estimate/minimax/hailuo-2.3/standard/text-to-video" in session.calls[0]["url"]
