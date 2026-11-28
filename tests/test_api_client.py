"""Cloud API client: submit, poll, retries, uploads, error mapping."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
import requests
from _bootstrap import PLUGIN
from fakes import FakeResponse, FakeSession

api_mod = PLUGIN.api_client
errors_mod = PLUGIN.errors


class Clock:
    """Deterministic clock: ``sleep`` advances it, so deadlines are exact."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_api(session, clock=None, **kwargs):
    clock = clock or Clock()
    return api_mod.HiggsfieldAPI(
        "kid:secret",
        session=session,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        jitter=lambda: 0.0,
        **kwargs,
    )


def test_submit_sends_key_and_idempotency_key():
    session = FakeSession([FakeResponse(200, {"request_id": "r1", "status_url": "/s/1"})])
    job = make_api(session).submit("higgsfield-ai/soul/v2/standard", {"prompt": "cat"})
    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"].endswith("/higgsfield-ai/soul/v2/standard")
    assert call["headers"]["Authorization"] == "Key kid:secret"
    assert call["headers"]["Idempotency-Key"]
    assert call["timeout"] is not None
    assert job["request_id"] == "r1"


def test_idempotency_key_is_stable_when_passed():
    session = FakeSession([FakeResponse(200, {"request_id": "r1"})])
    make_api(session).submit("m", {}, idempotency_key="fixed-key")
    assert session.calls[0]["headers"]["Idempotency-Key"] == "fixed-key"


def test_the_user_agent_is_the_hermes_identity():
    """Built by Hermes where the request is built, not a fabricated version (C8)."""
    from hermes_cli.version_info import hermes_user_agent

    api = api_mod.HiggsfieldAPI("kid:secret")
    headers = api._headers("https://api.higgsfield.ai/higgsfield-ai/soul/standard", None)
    assert headers["User-Agent"] == hermes_user_agent("higgsfield")


def test_the_user_agent_falls_back_on_a_hermes_without_the_helper(monkeypatch):
    """The plugin must keep working when ``hermes_cli.version_info`` is absent (C8)."""
    import sys

    monkeypatch.setitem(sys.modules, "hermes_cli.version_info", None)
    api = api_mod.HiggsfieldAPI("kid:secret")
    user_agent = api._headers("https://api.higgsfield.ai/x", None)["User-Agent"]
    assert user_agent.startswith("Hermes-Agent")
    assert "higgsfield" in user_agent


def test_poll_backs_off_until_completed():
    clock = Clock()
    session = FakeSession(
        [
            FakeResponse(200, {"status": "queued"}),
            FakeResponse(200, {"status": "in_progress"}),
            FakeResponse(200, {"status": "completed", "images": [{"url": "https://x/1.png"}]}),
        ]
    )
    body = make_api(session, clock).poll("https://api.higgsfield.ai/requests/r1/status", timeout_s=180, kind="image")
    assert body["status"] == "completed"
    assert clock.sleeps == [2.0, 2.8]
    assert api_mod.extract_media(body, "image") == "https://x/1.png"


def test_poll_respects_the_deadline():
    clock = Clock()
    session = FakeSession([FakeResponse(200, {"status": "in_progress"}) for _ in range(20)])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session, clock).poll("https://api.higgsfield.ai/requests/r1/status", timeout_s=6, kind="video")
    assert caught.value.kind == "outcome_unknown"
    assert caught.value.outcome_unknown is True
    assert "did not finish within 6s" in caught.value.message
    assert clock.now >= 6


class HangingSession:
    """Every request hangs until its read timeout, then raises ``requests.Timeout``.

    The fake clock advances by the timeout each request was given, so the
    elapsed time is exactly what the client allowed itself.
    """

    def __init__(self, clock, answers=()):
        self.clock = clock
        self.answers = list(answers)
        self.timeouts: list[tuple[float, float]] = []

    def request(self, method, url, **kwargs):
        if self.answers:
            return self.answers.pop(0)
        return self.hang(kwargs["timeout"])

    def hang(self, timeout):
        self.timeouts.append(timeout)
        self.clock.now += timeout[1]
        raise requests.ReadTimeout("read timed out")

    def close(self):
        pass


@pytest.mark.parametrize("deadline", [100, 300])
def test_poll_deadline_is_hard_even_when_every_request_hangs(deadline):
    """3 x 90 s read timeouts + backoff used to run past the deadline (review #2 nit)."""
    clock = Clock()
    session = HangingSession(clock)
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session, clock).poll(
            "https://api.higgsfield.ai/requests/r1/status", timeout_s=deadline, kind="video"
        )
    assert caught.value.kind == "outcome_unknown"
    assert clock.now <= deadline + 1e-6
    assert all(read <= deadline for _, read in session.timeouts)


def test_a_late_hang_is_cut_at_the_deadline():
    """In-progress answers until <= 10 s are left, then a hang: still bounded by the deadline."""
    clock = Clock()
    progress = [FakeResponse(200, {"status": "in_progress"}) for _ in range(40)]

    class Session(HangingSession):
        def request(self, method, url, **kwargs):
            if self.clock.now < 290 and self.answers:
                return self.answers.pop(0)
            return self.hang(kwargs["timeout"])

    session = Session(clock, progress)
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session, clock).poll(
            "https://api.higgsfield.ai/requests/r1/status", timeout_s=300, kind="video"
        )
    assert caught.value.kind == "outcome_unknown"
    assert "did not finish within 300s" in caught.value.message
    assert clock.now <= 300 + 1e-6
    assert session.timeouts and session.timeouts[0][1] <= 10


def test_poll_nsfw_is_a_content_policy_error():
    session = FakeSession([FakeResponse(200, {"status": "nsfw"})])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).poll("https://api.higgsfield.ai/requests/r1/status", timeout_s=10, kind="image")
    assert caught.value.kind == "content_policy"
    assert "safety filter" in caught.value.message


def test_poll_failed_carries_the_server_detail():
    session = FakeSession(
        [FakeResponse(200, {"status": "failed", "error": "model overloaded", "id": "r9"})]
    )
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).poll("https://api.higgsfield.ai/requests/r1/status", timeout_s=10, kind="image")
    assert caught.value.kind == "provider_error"
    assert "model overloaded" in caught.value.message


def test_missing_status_url_is_an_invalid_response():
    session = FakeSession([FakeResponse(200, {"request_id": "r1"})])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).poll("", timeout_s=10, kind="image")
    assert caught.value.kind == "invalid_response"


def test_401_fails_fast_without_retrying():
    session = FakeSession([FakeResponse(401, {"detail": "bad key"})])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).submit("m", {"prompt": "x"})
    assert caught.value.kind == "auth_required"
    assert len(session.calls) == 1


def test_429_honours_retry_after_then_succeeds():
    clock = Clock()
    session = FakeSession(
        [
            FakeResponse(429, {"detail": "slow down"}, {"Retry-After": "3"}),
            FakeResponse(200, {"request_id": "r1", "status_url": "/s/1"}),
        ]
    )
    job = make_api(session, clock).submit("m", {"prompt": "x"})
    assert job["request_id"] == "r1"
    assert clock.sleeps == [3.0]
    assert len(session.calls) == 2


def test_account_queue_full_is_its_own_kind():
    # Documented body (docs: Rate limits): the code lives inside ``detail``.
    full = {
        "detail": {
            "code": "account_queue_full",
            "message": "Too many queued generations for this account",
            "retryable": True,
            "limit": 40,
            "retry_after_seconds": 30,
        }
    }
    session = FakeSession([FakeResponse(429, full, {"Retry-After": "30"}) for _ in range(3)])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).submit("m", {"prompt": "x"})
    assert caught.value.kind == "account_queue_full"
    assert caught.value.retry_after == 30.0


def test_500_on_submit_is_not_retried_and_points_at_the_dashboard():
    # D-NET-1: a 500 may mean the job was created, so it is never re-POSTed.
    session = FakeSession([FakeResponse(500, {"detail": "boom"}) for _ in range(3)])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).submit("m", {"prompt": "x"})
    assert caught.value.kind == "api_error"
    assert len(session.calls) == 1
    assert "dashboard" in caught.value.message


def test_transport_timeout_becomes_timeout():
    session = FakeSession([requests.Timeout("slow") for _ in range(3)])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).submit("m", {"prompt": "x"})
    assert caught.value.kind == "timeout"


def test_non_json_success_is_invalid_response():
    session = FakeSession([FakeResponse(200, None, text="<html>oops</html>")])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).submit("m", {"prompt": "x"})
    assert caught.value.kind == "invalid_response"


def test_estimate_returns_usd_and_tolerates_404():
    session = FakeSession(
        [FakeResponse(200, {"usd": "0.12"}), FakeResponse(404, {"detail": "no estimator"})]
    )
    api = make_api(session)
    assert api.estimate("kling-video/x", {"prompt": "x"}) == 0.12
    assert api.estimate("kling-video/x", {"prompt": "x"}) is None
    assert session.calls[0]["url"].endswith("/estimate/kling-video/x")


def test_upload_flow_puts_bytes_and_returns_public_url():
    session = FakeSession(
        [
            FakeResponse(
                200,
                {
                    "upload_url": "https://s3/put",
                    "public_url": "https://cdn/ref.png",
                    "content_type": "image/png",
                    "upload_headers": {"Content-Type": "image/png"},
                },
            ),
            FakeResponse(200, {}),
        ]
    )
    raw = b"\x89PNG-fake"
    url = make_api(session).upload_file(raw, "ref.png", "image/png")
    assert url == "https://cdn/ref.png"
    assert session.calls[0]["url"].endswith("/files/generate-upload-url")
    assert session.calls[0]["json"]["content_type"] == "image/png"
    assert session.puts[0]["data"] == raw
    assert session.puts[0]["headers"]["Content-Type"] == "image/png"


def test_upload_failure_without_public_url_is_invalid_response():
    session = FakeSession([FakeResponse(200, {"upload_url": "https://s3/put"}), FakeResponse(200)])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).upload_file(b"x", "ref.png", "image/png")
    assert caught.value.kind == "invalid_response"


def test_data_uri_reference_is_uploaded():
    blob = b"image-bytes"
    encoded = base64.b64encode(blob).decode()
    session = FakeSession(
        [
            FakeResponse(200, {"upload_url": "https://s3/put", "public_url": "https://cdn/a.png"}),
            FakeResponse(200),
        ]
    )
    url = make_api(session).reference_url(f"data:image/png;base64,{encoded}")
    assert url == "https://cdn/a.png"
    assert session.puts[0]["data"] == blob


def test_local_path_reference_is_uploaded(tmp_path):
    image = tmp_path / "shot.png"
    image.write_bytes(b"png")
    session = FakeSession(
        [
            FakeResponse(200, {"upload_url": "https://s3/put", "public_url": "https://cdn/s.png"}),
            FakeResponse(200),
        ]
    )
    assert make_api(session).reference_url(str(image)) == "https://cdn/s.png"


def test_https_reference_passes_through_untouched():
    session = FakeSession([])
    assert make_api(session).reference_url("https://cdn/x.png") == "https://cdn/x.png"
    assert session.calls == []


def test_a_credential_path_is_refused_before_it_is_read():
    session = FakeSession([])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).reference_url("~/.hermes/.env")
    assert caught.value.kind == "invalid_input"
    assert "Cannot use that reference image" in str(caught.value)
    assert session.calls == []


def test_a_transient_estimate_error_is_no_price_not_an_exception():
    # The client reports "unknown" (None, no last_estimate); the provider's cap decides.
    session = FakeSession([FakeResponse(503, {"detail": "try later"})])
    api = make_api(session)
    assert api.estimate("m", {"prompt": "x"}) is None
    assert api.last_estimate is None


@pytest.mark.parametrize(("status", "kind"), [(401, "auth_required"), (403, "insufficient_balance")])
def test_auth_and_balance_errors_on_the_estimate_stop_the_job(status, kind):
    session = FakeSession([FakeResponse(status, {"detail": "no"})])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).estimate("m", {"prompt": "x"})
    assert caught.value.kind == kind


def test_an_oversized_reference_is_refused_by_size_before_it_is_read(tmp_path, monkeypatch):
    """A 65 MB file is refused from its stat, never loaded: no 10 GB spike."""
    big = tmp_path / "huge.png"
    with open(big, "wb") as handle:
        handle.truncate(api_mod._MAX_REFERENCE_BYTES + 1)

    def _explode(*args, **kwargs):  # pragma: no cover - the fix is that it is never called
        raise AssertionError("read_bytes() ran before the size check")

    monkeypatch.setattr(Path, "read_bytes", _explode)
    session = FakeSession([])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).reference_url(str(big))
    assert caught.value.kind == "invalid_input"
    assert "64 MB" in str(caught.value)
    assert session.calls == []


def test_unknown_reference_shape_is_invalid_input():
    session = FakeSession([])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).reference_url("not-a-path")
    assert caught.value.kind == "invalid_input"


def test_extract_media_reads_video_and_result_shapes():
    assert api_mod.extract_media({"video": {"url": "https://v/1.mp4"}}, "video") == "https://v/1.mp4"
    assert api_mod.extract_media({"results": [{"result_url": "https://i/1.png"}]}, "image") == (
        "https://i/1.png"
    )
    with pytest.raises(errors_mod.HiggsfieldError):
        api_mod.extract_media({"status": "completed"}, "image")


def test_cost_of_finds_nested_estimates():
    assert api_mod.cost_of({"estimate": {"cost": 0.5}}) == 0.5
    assert api_mod.cost_of({"credits": 3}) is None


# -- the key never leaves api.higgsfield.ai (review #2 SF2) -----------------

STATUS = "https://api.higgsfield.ai/requests/r1/status"


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/steal",
        "http://api.higgsfield.ai/requests/r1/status",  # right host, plain http
        "https://api.higgsfield.ai.evil.example/requests/r1/status",
        "https://api.higgsfield.ai:8443/requests/r1/status",
    ],
)
def test_poll_refuses_to_send_the_key_off_host_or_over_http(url):
    session = FakeSession([FakeResponse(200, {"status": "completed"})])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).poll(url, timeout_s=10, kind="image")
    assert caught.value.kind == "invalid_response"
    assert session.calls == []  # nothing was sent, with or without the key


def test_the_key_goes_only_to_https_on_the_base_host():
    api = make_api(FakeSession())
    assert api.is_trusted(STATUS)
    assert api.is_trusted("https://API.higgsfield.ai:443/x")
    assert not api.is_trusted("http://api.higgsfield.ai/x")
    assert not api.is_trusted("https://cdn.higgsfield.ai/x")
    assert not api.is_trusted("https://evil.example/x")


def test_status_target_falls_back_to_the_request_id_on_the_base_host():
    api = make_api(FakeSession())
    assert api.status_target({"request_id": "r1", "status_url": STATUS}) == STATUS
    assert api.status_target({"request_id": "r1", "status_url": "/requests/r1/status"}) == (
        "/requests/r1/status"
    )
    for foreign in ("https://evil.example/steal", "http://api.higgsfield.ai/requests/r1/status"):
        assert api.status_target({"request_id": "r1", "status_url": foreign}) == (
            "requests/r1/status"
        )
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        api.status_target({"status_url": "https://evil.example/steal"})
    assert caught.value.kind == "invalid_response"
def test_an_oversized_inline_reference_is_refused_before_decoding(monkeypatch):
    """The limit is checked on the encoded length, so nothing huge is decoded."""
    monkeypatch.setattr(api_mod, "_MAX_REFERENCE_BYTES", 16)
    encoded = base64.b64encode(b"x" * 4096).decode()
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(FakeSession([])).reference_url(f"data:image/png;base64,{encoded}")
    assert caught.value.kind == "invalid_input"
    assert "once decoded" in str(caught.value)


def test_a_denied_image_typed_reference_is_refused_by_the_file_safety_guard(tmp_path, monkeypatch):
    """A path Hermes denies is refused by the guard itself, never read or uploaded.

    The file is named ``.png`` so the upload content-type check cannot mask a
    missing guard: without ``raise_if_read_blocked`` it would be read and sent.
    """
    home = tmp_path / "guard-home"
    (home / "vault").mkdir(parents=True)
    secret = home / "vault" / "proof.png"
    secret.write_bytes(b"\x89PNG\r\n\x1a\nnot really a png")
    monkeypatch.setenv("HERMES_HOME", str(home))
    reads: list[str] = []
    real_read_bytes = Path.read_bytes

    def _recording_read_bytes(self, *args, **kwargs):
        reads.append(str(self))
        return real_read_bytes(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", _recording_read_bytes)
    # Scripted so that, without the guard, the upload would succeed silently.
    session = FakeSession(
        [
            FakeResponse(200, {"id": "u", "upload_url": "https://u/x", "public_url": "https://p/x"}),
            FakeResponse(200, {}),
            FakeResponse(200, {}),
        ]
    )
    try:
        outcome: object = make_api(session).reference_url(str(secret))
    except errors_mod.HiggsfieldError as exc:
        outcome = exc
    assert reads == [], f"the denied file was read: {reads}"
    assert session.calls == [] and session.puts == [], "the denied file reached the network"
    assert isinstance(outcome, errors_mod.HiggsfieldError), f"not refused: {outcome!r}"
    assert outcome.kind == "invalid_input"
    assert "Cannot use that reference image" in str(outcome)
    assert "vault" in str(outcome)
