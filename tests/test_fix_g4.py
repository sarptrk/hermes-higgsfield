"""G4: a canceled-and-refunded claim needs the documented HTTP 202.

``POST /requests/{id}/cancel`` answers ``202 The request was canceled.`` with no
body. Any other 2xx (or a 400 "already started") proves nothing about a job that
may be rendering and billing, so it must stay ``outcome_unknown``.
"""

from __future__ import annotations

import pytest
from _bootstrap import PLUGIN
from fakes import FakeResponse, FakeSession
from test_api_client import Clock, make_api

errors_mod = PLUGIN.errors

JOB = {
    "request_id": "r1",
    "status_url": "https://api.higgsfield.ai/requests/r1/status",
    "cancel_url": "https://api.higgsfield.ai/requests/r1/cancel",
}


def _queued(count: int = 3) -> list:
    return [
        FakeResponse(200, {"id": "r1", "status": "queued", "request_id": "r1"})
        for _ in range(count)
    ]


def _deadline(session):
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session, Clock()).poll(
            JOB["status_url"], timeout_s=5, kind="video", job=JOB
        )
    return caught.value


@pytest.mark.parametrize(
    "answer",
    [
        FakeResponse(200, {}),
        FakeResponse(200, {"status": "canceled"}),
        FakeResponse(200, {"status": "in_progress"}),
        FakeResponse(204),
        FakeResponse(400, {"detail": "already started, can no longer be canceled"}),
    ],
    ids=["200-empty", "200-canceled-body", "200-in-progress", "204", "400"],
)
def test_only_a_202_is_canceled_and_refunded(answer):
    error = _deadline(FakeSession(_queued() + [answer]))
    assert error.kind == "outcome_unknown"
    assert error.outcome_unknown is True
    assert "could not be confirmed" in error.message
    assert "refunded" not in error.message
    assert "nothing was charged" not in error.message
    assert error.request_id == "r1"


def test_a_202_with_no_body_is_the_documented_cancel():
    session = FakeSession(_queued() + [FakeResponse(202)])
    error = _deadline(session)
    assert error.kind == "canceled"
    assert "refunded" in error.message and "nothing was charged" in error.message
    post = session.calls[-1]
    assert post["method"] == "POST" and post["url"] == JOB["cancel_url"]
    assert post["allow_redirects"] is False


def test_a_failed_cancel_says_so_and_stays_unknown():
    error = _deadline(FakeSession(_queued() + [FakeResponse(500, {"detail": "boom"})]))
    assert error.outcome_unknown is True
    assert "cancel could not be confirmed" in error.message
    assert "HTTP 500" in error.message or "boom" in error.message
