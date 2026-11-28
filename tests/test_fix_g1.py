"""G1: a failed status read after a successful submit is an unknown outcome.

A submit that returned a job has already happened: Higgsfield may render (and
bill) it whatever the next status read answers. So every poll failure that is
not an explicit terminal job body must carry ``outcome_unknown`` and the request
id — a 401, 404, 405, a redirect or a 5xx after retries included — or the
dashboard's lock is released while the job can still bill.
"""

from __future__ import annotations

import pytest
from _bootstrap import PLUGIN
from fakes import FakeResponse, FakeSession
from test_api_client import Clock, make_api

errors_mod = PLUGIN.errors

STATUS = "https://api.higgsfield.ai/requests/r1/status"
JOB = {"request_id": "r1", "status_url": STATUS}


@pytest.mark.parametrize(
    ("answers", "fragment"),
    [
        ([FakeResponse(401, {"detail": "Invalid credentials"})], "Invalid credentials"),
        ([FakeResponse(404, {"detail": "Not found"})], "Not found"),
        ([FakeResponse(405, {"detail": "Method Not Allowed"})], "Method Not Allowed"),
        ([FakeResponse(302, {}, {"Location": "https://evil.example/x"})], "302"),
        ([FakeResponse(500, {"detail": "boom"})] * 3, "boom"),
        ([FakeResponse(503, {"detail": "busy"})] * 3, "busy"),
    ],
    ids=["401", "404", "405", "302", "500", "503"],
)
def test_a_failed_status_read_after_submit_is_an_unknown_outcome(answers, fragment):
    api = make_api(FakeSession(list(answers)), Clock())
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        api.poll(STATUS, timeout_s=60, kind="image", job=JOB)
    error = caught.value
    assert error.outcome_unknown is True
    assert error.request_id == "r1"
    # The diagnostic is kept, not replaced by a generic sentence.
    assert fragment in error.message
    assert "may still be running" in error.message


def test_a_poll_after_a_successful_submit_reports_the_job_id_from_the_body():
    """The id comes from the last status body when the submit answer had none."""
    api = make_api(
        FakeSession(
            [
                FakeResponse(200, {"status": "in_progress"}),
                FakeResponse(404, {"detail": "Not found"}),
            ]
        ),
        Clock(),
    )
    job = {"status_url": STATUS}
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        api.poll(STATUS, timeout_s=60, kind="video", job=job)
    assert caught.value.outcome_unknown is True


def test_a_terminal_body_is_still_a_known_outcome():
    """A failed job is terminal and not charged: it must not become unknown."""
    api = make_api(FakeSession([FakeResponse(200, {"status": "failed", "id": "r1"})]))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        api.poll(STATUS, timeout_s=60, kind="image", job=JOB)
    assert caught.value.kind == "provider_error"
    assert caught.value.outcome_unknown is False


# -- end to end through the dashboard's /generate ----------------------------

KEY = "3f9c1a7b2d:sk_liv...7890"


@pytest.fixture
def dashboard(monkeypatch, getter):
    """The real dashboard module with a real provider over a scripted session."""
    from test_plugin_api import _load_api

    module = _load_api()
    module._PACKAGE = PLUGIN
    module._clear_estimates()
    module._reset_generation_state()

    data = {"auth_mode": "auto", "api_key": KEY}
    get = getter(data)
    monkeypatch.setattr(module, "_settings", lambda: PLUGIN.settings.Settings.load(get))
    monkeypatch.setattr(
        PLUGIN.settings,
        "_api_key",
        lambda use_secret_scope=True: (data["api_key"], ""),
    )
    monkeypatch.setattr(
        module,
        "_quote",
        lambda settings, request: module._Price(0.094, "USD", "$0.094 USD"),
    )
    yield module
    module._reset_generation_state()


def _body(**overrides):
    return {
        "kind": "image",
        "model": "auto",
        "prompt": "a red bicycle leaning on a wall",
        "aspect_ratio": "16:9",
        **overrides,
    }


def test_a_status_404_after_submit_blocks_the_next_generate_until_confirmed(
    dashboard, monkeypatch
):
    from test_providers import patch_api

    patch_api(
        monkeypatch,
        [
            FakeResponse(
                200,
                {"request_id": "r1", "status_url": STATUS},
            ),
            FakeResponse(404, {"detail": "Not found"}),
        ],
    )
    status, body = dashboard.estimate_payload(_body())
    assert status == 200, body
    first = dashboard.generate_payload(_body(estimate_id=body["estimate_id"]))
    assert first[0] == 200, first[1]
    assert first[1]["ok"] is False
    error = first[1]["error"]
    assert error["type"] == "outcome_unknown"
    assert error["unknown"]["request_id"] == "r1"
    assert dashboard.status_payload()[1]["unknown"]["request_id"] == "r1"

    refused_status, refused_body = dashboard.estimate_payload(_body())
    assert refused_status == 200, refused_body
    refused = dashboard.generate_payload(
        _body(estimate_id=refused_body["estimate_id"])
    )
    assert refused[0] == 409
    assert refused[1]["error"]["type"] == "previous_outcome_unknown"

