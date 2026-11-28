"""F2: one paid generation at a time, and a sticky unknown outcome.

The desktop backend cannot know whether a submitted job is still running after a
timeout, a lost connection or an unreadable answer. These tests pin the guard
that stops a second click from becoming a second charge: the process lock, the
sticky ``unknown`` record, the explicit confirm, and the API route's cancel of a
job that is still queued at the deadline.
"""

from __future__ import annotations

import json
import subprocess
import threading

import pytest
from _bootstrap import PLUGIN
from fakes import FakeCompleted, FakeResponse, FakeSession
from test_api_client import Clock, make_api
from test_cli_credits import make_cli, run_generate
from test_plugin_api import KEY, _body, _load_api, _Run
from test_providers import api_settings, patch_api

api_mod = PLUGIN.api_client
errors_mod = PLUGIN.errors
providers = PLUGIN.providers


@pytest.fixture
def api(monkeypatch, getter):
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


def _token(api) -> str:
    status, body = api.estimate_payload(_body())
    assert status == 200, body
    return body["estimate_id"]


def _success() -> dict:
    return {
        "success": True,
        "image": "/tmp/cache/higgsfield-1.png",
        "url": "https://cdn.example.com/higgsfield-1.png",
        "model": "higgsfield-ai/soul/standard",
        "modality": "text",
        "provider": "higgsfield",
    }


# -- the process lock ---------------------------------------------------------


def test_a_second_generate_while_one_is_running_is_a_409(api, monkeypatch):
    entered = threading.Event()
    release = threading.Event()

    def run(settings, request):
        entered.set()
        assert release.wait(5), "the test never released the fake generation"
        return _success()

    monkeypatch.setattr(api, "_run", run)
    first_token, second_token = _token(api), _token(api)
    result: dict = {}

    thread = threading.Thread(
        target=lambda: result.setdefault(
            "first", api.generate_payload(_body(estimate_id=first_token))
        )
    )
    thread.start()
    try:
        assert entered.wait(5)
        second = api.generate_payload(_body(estimate_id=second_token))
        assert second[0] == 409
        error = second[1]["error"]
        assert error["type"] == "generation_in_progress"
        assert "already running" in error["message"]
        assert "higgsfield-ai/soul/standard" in error["message"]
        assert "started" in error["message"]
        assert error["in_flight"]["model"] == "higgsfield-ai/soul/standard"

        status = api.status_payload()[1]
        assert status["in_flight"]["model"] == "higgsfield-ai/soul/standard"
        assert status["in_flight"]["started_at"]
        assert status["unknown"] is None
    finally:
        release.set()
        thread.join(5)

    assert result["first"][0] == 200
    assert api.status_payload()[1]["in_flight"] is None
    # The lock was released: a fresh estimate can generate again.
    third = api.generate_payload(_body(estimate_id=_token(api)))
    assert third[0] == 200


def test_the_lock_is_released_after_an_exception(api, monkeypatch):
    def boom(settings, request):
        raise RuntimeError("a provider bug before submit")

    monkeypatch.setattr(api, "_run", boom)
    first = api.generate_payload(_body(estimate_id=_token(api)))
    assert first[0] == 502
    status = api.status_payload()[1]
    assert status["in_flight"] is None
    assert status["unknown"] is None

    monkeypatch.setattr(api, "_run", _Run())
    second = api.generate_payload(_body(estimate_id=_token(api)))
    assert second[0] == 200 and second[1]["ok"] is True


# -- sticky unknown outcomes --------------------------------------------------


def _unknown_response() -> dict:
    return {
        "success": False,
        "error": "the job may still be running",
        "error_type": "outcome_unknown",
        "outcome_unknown": True,
        "request_id": "rq_123",
    }


def test_an_unknown_outcome_is_sticky_until_confirmed(api, monkeypatch):
    monkeypatch.setattr(api, "_run", lambda settings, request: dict(_unknown_response()))
    first = api.generate_payload(_body(estimate_id=_token(api)))
    assert first[0] == 200
    assert first[1]["ok"] is False
    error = first[1]["error"]
    assert error["type"] == "outcome_unknown"
    assert "may still be running" in error["message"]
    assert "billed only if it succeeds" in error["message"]
    assert "dashboard" in error["message"]
    assert "rq_123" in error["message"]
    assert error["unknown"] == {
        "model": "higgsfield-ai/soul/standard",
        "price": "$0.094 USD",
        "request_id": "rq_123",
        "at": error["unknown"]["at"],
    }

    status = api.status_payload()[1]["unknown"]
    assert status["model"] == "higgsfield-ai/soul/standard"
    assert status["price"] == "$0.094 USD"
    assert status["request_id"] == "rq_123"
    assert status["at"]

    # The next click is refused, with the same details, and does not spend.
    token = _token(api)
    monkeypatch.setattr(api, "_run", _Run())
    refused = api.generate_payload(_body(estimate_id=token))
    assert refused[0] == 409
    assert refused[1]["error"]["type"] == "previous_outcome_unknown"
    assert "rq_123" in refused[1]["error"]["message"]
    assert refused[1]["error"]["unknown"]["request_id"] == "rq_123"

    # ... unless the body explicitly says the dashboard was checked.
    confirmed = api.generate_payload(
        _body(estimate_id=token, confirm_after_unknown=True)
    )
    assert confirmed[0] == 200 and confirmed[1]["ok"] is True
    assert api.status_payload()[1]["unknown"] is None

    # A confirmed generation cleared the record; the following one is normal.
    allowed = api.generate_payload(_body(estimate_id=_token(api)))
    assert allowed[0] == 200 and allowed[1]["ok"] is True


def test_confirm_must_be_a_real_boolean(api, monkeypatch):
    monkeypatch.setattr(api, "_run", lambda settings, request: dict(_unknown_response()))
    api.generate_payload(_body(estimate_id=_token(api)))
    refused = api.generate_payload(
        _body(estimate_id=_token(api), confirm_after_unknown="true")
    )
    assert refused[0] == 409
    assert refused[1]["error"]["type"] == "previous_outcome_unknown"


def test_a_pre_submit_failure_is_not_sticky(api, monkeypatch):
    """A cap/validation failure proves nothing was submitted: no dashboard step."""

    def refuse(settings, request):
        return {
            "success": False,
            "error": "log in first",
            "error_type": "auth_required",
        }

    monkeypatch.setattr(api, "_run", refuse)
    first = api.generate_payload(_body(estimate_id=_token(api)))
    assert first[0] == 200 and first[1]["ok"] is False
    assert first[1]["error"]["type"] == "auth_required"
    assert api.status_payload()[1]["unknown"] is None

    monkeypatch.setattr(api, "_run", _Run())
    second = api.generate_payload(_body(estimate_id=_token(api)))
    assert second[0] == 200 and second[1]["ok"] is True


def test_a_generic_post_submit_exception_becomes_unknown(api, monkeypatch):
    class Crash(RuntimeError):
        outcome_unknown = True
        request_id = "rq_crash"

    def crash(settings, request):
        raise Crash("connection reset after submit")

    monkeypatch.setattr(api, "_run", crash)
    first = api.generate_payload(_body(estimate_id=_token(api)))
    assert first[0] == 200
    assert first[1]["error"]["type"] == "outcome_unknown"
    assert first[1]["error"]["unknown"]["request_id"] == "rq_crash"
    assert api.status_payload()[1]["unknown"]["request_id"] == "rq_crash"


def test_status_reports_a_client_timeout_above_the_backend_deadline(
    api, monkeypatch, getter
):
    from test_plugin_api import _fake_quote

    _fake_quote(api, monkeypatch)
    data = {"auth_mode": "api", "api_key": KEY, "video_timeout_s": 900}
    monkeypatch.setattr(
        api, "_settings", lambda: PLUGIN.settings.Settings.load(getter(data))
    )
    status = api.status_payload()[1]
    # API: 900 s poll + 180 s submit/upload/download + 60 s margin.
    assert status["generate_timeout_ms"] >= (900 + 180 + 60) * 1000
    assert status["in_flight"] is None and status["unknown"] is None
    assert status["model_params_error"] == ""


# -- the API route: cancel only while queued ----------------------------------


def _queued_script(count: int = 4) -> list:
    return [
        FakeResponse(
            200,
            {"id": "r1", "status": "queued", "request_id": "r1"},
        )
        for _ in range(count)
    ]


JOB = {
    "request_id": "r1",
    "status_url": "https://api.higgsfield.ai/requests/r1/status",
    "cancel_url": "https://api.higgsfield.ai/requests/r1/cancel",
}


def test_a_job_still_queued_at_the_deadline_is_canceled_and_refunded():
    # The documented cancel answer is 202 with no body: that is the proof.
    # Three queued reads fit before the deadline; the fourth request is the cancel.
    session = FakeSession(_queued_script(3) + [FakeResponse(202)])
    clock = Clock()
    api = make_api(session, clock)
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        api.poll(JOB["status_url"], timeout_s=5, kind="video", job=JOB)
    error = caught.value
    assert error.kind == "canceled"
    assert "canceled while still queued" in error.message
    assert "refunded" in error.message and "nothing was charged" in error.message
    assert error.outcome_unknown is False
    assert error.request_id == "r1"
    assert session.calls[-1]["method"] == "POST"
    assert session.calls[-1]["url"] == JOB["cancel_url"]
    assert session.calls[-1]["allow_redirects"] is False
    assert len([call for call in session.calls if call["method"] == "POST"]) == 1


def test_a_job_that_started_has_no_cancel_and_is_unknown():
    script = [
        FakeResponse(200, {"id": "r1", "status": "in_progress", "request_id": "r1"})
        for _ in range(4)
    ]
    session = FakeSession(script)
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session, Clock()).poll(
            JOB["status_url"], timeout_s=5, kind="video", job=JOB
        )
    assert caught.value.kind == "outcome_unknown"
    assert caught.value.outcome_unknown is True
    assert caught.value.request_id == "r1"
    assert "may still be running" in caught.value.message
    assert all(call["method"] == "GET" for call in session.calls)


@pytest.mark.parametrize(
    "cancel_url",
    [
        "http://api.higgsfield.ai/requests/r1/cancel",
        "https://evil.example/requests/r1/cancel",
        "https://api.higgsfield.ai.evil.example/requests/r1/cancel",
        "/requests/r1/cancel",
        "",
    ],
)
def test_the_cancel_url_must_be_https_on_the_api_host(cancel_url):
    job = {**JOB, "cancel_url": cancel_url}
    session = FakeSession(_queued_script())
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session, Clock()).poll(
            JOB["status_url"], timeout_s=5, kind="video", job=job
        )
    assert caught.value.kind == "outcome_unknown"
    assert all(call["method"] == "GET" for call in session.calls)


def test_a_failed_cancel_is_unknown_not_a_refund():
    # Three queued reads fit before the deadline; the fourth request is the cancel.
    session = FakeSession(_queued_script(3) + [FakeResponse(409, {"detail": "started"})])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session, Clock()).poll(
            JOB["status_url"], timeout_s=5, kind="video", job=JOB
        )
    assert caught.value.kind == "outcome_unknown"
    assert caught.value.outcome_unknown is True
    posts = [call for call in session.calls if call["method"] == "POST"]
    assert len(posts) == 1  # one cancel attempt: never retried


def test_the_provider_carries_the_unknown_flag_and_request_id(monkeypatch, getter):
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"usd": 0.09}),
            FakeResponse(
                200,
                {
                    "request_id": "r1",
                    "status_url": "https://api.higgsfield.ai/requests/r1/status",
                },
            ),
        ],
    )

    def deadline(self, status_url, *, timeout_s, kind, job=None):
        error = errors_mod.HiggsfieldError("the job may still run", "outcome_unknown")
        error.outcome_unknown = True
        error.request_id = "r1"
        raise error

    monkeypatch.setattr(api_mod.HiggsfieldAPI, "poll", deadline)
    provider = providers.HiggsfieldImageProvider(api_settings(getter, max_cost_usd=0.25))
    result = provider.generate("x")
    assert result["success"] is False
    assert result["error_type"] == "outcome_unknown"
    assert result.get("outcome_unknown") is True
    assert result.get("request_id") == "r1"
    assert len(session.calls) == 2  # estimate + submit; the fake poll sent nothing


# -- the CLI route: a timeout has no cancel -----------------------------------


def test_a_cli_timeout_says_there_is_no_cancel_and_is_unknown():
    cli, _ = make_cli(subprocess.TimeoutExpired("higgsfield", 600))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        run_generate(cli)
    error = caught.value
    assert error.kind == "timeout"
    assert error.outcome_unknown is True
    assert "no cancel" in str(error).lower()
    assert "may still finish" in str(error).lower()


def test_a_successful_cli_generate_is_not_unknown():
    cli, _ = make_cli(FakeCompleted(0, json.dumps({"status": "completed"})))
    job = run_generate(cli)
    assert job["status"] == "completed"


def test_a_cost_probe_timeout_is_not_an_unknown_outcome():
    """A free `generate cost` timeout created nothing; it must not block the next run."""
    cli, _ = make_cli(subprocess.TimeoutExpired("higgsfield", 120))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        cli.check_cost("generate create gpt_image_2_5 --prompt p --json", 2.0)
    # check_cost turns the timeout into a cost_limit refusal (it priced nothing).
    assert caught.value.kind == "cost_limit"
    assert caught.value.outcome_unknown is False


# -- 0.3.1: every status answer says when it was produced --------------------


def test_the_status_answer_is_stamped_so_the_pane_can_tell_which_is_newer(api):
    from datetime import datetime

    first = api.status_payload()[1]["served_at"]
    second = api.status_payload()[1]["served_at"]
    assert isinstance(first, str) and first.endswith("+00:00")
    parsed = datetime.fromisoformat(first)
    assert parsed.tzinfo is not None
    assert second >= first
