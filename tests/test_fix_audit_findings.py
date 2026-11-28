"""Regression tests for the 2026-11-28 security-review findings.

1. The CLI cost check must price exactly what ``generate create`` submits, even
   when a caller-chosen value looks like one of the waiting flags.
2. A 2xx submit that cannot be turned into a pollable job is an uncertain
   outcome (check the dashboard), not a plain retryable failure.
3. A rejected presigned PUT surfaces as a HiggsfieldError, not a TypeError.
4. The presigned upload goes over https only and does not follow redirects.
"""

from __future__ import annotations

import pytest
from _bootstrap import PLUGIN
from fakes import FakeResponse, FakeSession

api_mod = PLUGIN.api_client
cli_mod = PLUGIN.cli_runner
errors_mod = PLUGIN.errors

TICKET = {
    "public_url": "https://cdn.example.com/input/example.jpeg",
    "upload_url": "https://storage.example.com/presigned-upload-url",
    "content_type": "image/jpeg",
}


def make_api(session):
    return api_mod.HiggsfieldAPI(
        "kid:secret",
        session=session,
        sleep=lambda _s: None,
        monotonic=lambda: 0.0,
        jitter=lambda: 0.0,
    )


# -- 1. cost argv ----------------------------------------------------------


@pytest.mark.parametrize("value", ["--wait-timeout", "--wait-interval", "--wait"])
def test_a_prompt_that_looks_like_a_wait_flag_keeps_every_priced_flag(value):
    create = [
        "generate", "create", "minimax_hailuo", "--prompt", value,
        "--duration", "10", "--variant", "minimax-2.3",
        "--wait", "--wait-timeout", "90s", "--json",
    ]
    assert cli_mod._cost_argv(create) == [
        "generate", "cost", "minimax_hailuo", "--prompt", value,
        "--duration", "10", "--variant", "minimax-2.3", "--json",
    ]


def test_a_negative_prompt_that_looks_like_a_wait_flag_keeps_the_next_flag():
    create = [
        "generate", "create", "m", "--prompt", "p",
        "--negative_prompt", "--wait-timeout", "--audio", "true",
        "--wait", "--wait-timeout", "90s", "--json",
    ]
    assert cli_mod._cost_argv(create) == [
        "generate", "cost", "m", "--prompt", "p",
        "--negative_prompt", "--wait-timeout", "--audio", "true", "--json",
    ]


def test_the_cost_argv_still_drops_an_interval_in_the_waiting_tail():
    create = [
        "generate", "create", "m", "--prompt", "p",
        "--wait", "--wait-timeout", "90s", "--wait-interval", "2s", "--json",
    ]
    assert cli_mod._cost_argv(create) == [
        "generate", "cost", "m", "--prompt", "p", "--json",
    ]


# -- 2. unpollable 2xx submit ------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        FakeResponse(200, text="<html>ok</html>"),
        FakeResponse(200, {"status": "queued"}),
        FakeResponse(200, text=""),
        FakeResponse(200, ["not", "an", "object"]),
    ],
    ids=["non_json", "no_poll_target", "empty", "not_an_object"],
)
def test_an_unpollable_2xx_submit_says_check_the_dashboard(answer):
    session = FakeSession([answer])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).submit("m", {"prompt": "x"})
    assert len(session.calls) == 1
    assert "may have been accepted" in str(caught.value)
    assert "dashboard" in caught.value.hint


def test_a_normal_receipt_still_submits():
    receipt = {"status": "queued", "request_id": "r1"}
    job = make_api(FakeSession([FakeResponse(200, receipt)])).submit("m", {"prompt": "x"})
    assert job == receipt


# -- 3 + 4. presigned upload -------------------------------------------------


@pytest.mark.parametrize("status", [403, 500])
def test_a_rejected_put_is_a_provider_error_not_a_type_error(status):
    session = FakeSession([FakeResponse(200, TICKET), FakeResponse(status)])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).upload_file(b"jpg-bytes", "shot.jpg", "image/jpeg")
    assert caught.value.kind == "api_error"
    assert f"HTTP {status}" in str(caught.value)


def test_a_plain_http_upload_url_is_refused_before_any_put():
    ticket = dict(TICKET, upload_url="http://storage.example.com/presigned")
    session = FakeSession([FakeResponse(200, ticket)])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).upload_file(b"jpg-bytes", "shot.jpg", "image/jpeg")
    assert caught.value.kind == "invalid_response"
    assert session.puts == []


def test_the_upload_put_does_not_follow_redirects():
    session = FakeSession([FakeResponse(200, TICKET), FakeResponse(200)])
    make_api(session).upload_file(b"jpg-bytes", "shot.jpg", "image/jpeg")
    assert session.puts[0]["allow_redirects"] is False


def test_a_redirected_put_is_a_failure_not_a_success():
    session = FakeSession(
        [FakeResponse(200, TICKET), FakeResponse(307, headers={"Location": "https://x/"})]
    )
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).upload_file(b"jpg-bytes", "shot.jpg", "image/jpeg")
    assert "HTTP 307" in str(caught.value)
