"""The API route against Higgsfield's *published* contract (docs.higgsfield.ai).

Every expectation here is a quote or a field table from the public docs (the
``docs/openapi.json`` spec, the per-model pages in ``llms-full.txt`` and the
``higgsfield-client`` SDK), not a guess. A failing test means the plugin drifted
from the docs, not that the docs should bend. Nothing here touches the network.
"""

from __future__ import annotations

import pytest
import requests
from _bootstrap import PLUGIN
from fakes import FakeResponse, FakeSession

api_mod = PLUGIN.api_client
catalog = PLUGIN.catalog
errors_mod = PLUGIN.errors
providers = PLUGIN.providers

REQUEST_ID = "d7e6c0f3-6699-4f6c-bb45-2ad7fd9158ff"
RECEIPT = {
    "status": "queued",
    "request_id": REQUEST_ID,
    "status_url": f"https://api.higgsfield.ai/requests/{REQUEST_ID}/status",
    "cancel_url": f"https://api.higgsfield.ai/requests/{REQUEST_ID}/cancel",
    "expires_after": 604800,
}


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_api(session, clock=None):
    clock = clock or Clock()
    return api_mod.HiggsfieldAPI(
        "kid:secret",
        session=session,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        jitter=lambda: 0.0,
    )


def patch_api(monkeypatch, script):
    session = FakeSession(script)
    clock = Clock()
    monkeypatch.setattr(
        providers,
        "HiggsfieldAPI",
        lambda key, **kw: api_mod.HiggsfieldAPI(
            key,
            session=session,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
            jitter=lambda: 0.0,
        ),
    )
    monkeypatch.setattr(
        providers, "save_url_image", lambda url, prefix="image", **_: f"/cache/{prefix}.png"
    )
    monkeypatch.setattr(
        providers, "save_url_video", lambda url, prefix="video", **_: f"/cache/{prefix}.mp4"
    )
    return session


def api_settings(getter, **extra):
    return getter({"auth_mode": "api", "api_key": "kid:secret", **extra})


def done_image(url="https://cdn/o.png"):
    return FakeResponse(
        200, {"status": "completed", "request_id": "r", "images": [{"url": url}]}
    )


def done_video(url="https://cdn/v.mp4"):
    return FakeResponse(200, {"status": "completed", "request_id": "r", "video": {"url": url}})


UPLOAD_TICKET = {
    "public_url": "https://cdn.example.com/input/example.jpeg",
    "upload_url": "https://storage.example.com/presigned-upload-url",
    "content_type": "image/jpeg",
    "upload_headers": {"Content-Type": "image/jpeg", "x-amz-tagging": "retention=temporary"},
}


# -- estimate (docs: Billing and retention) ----------------------------------


def test_estimate_reads_the_documented_usd_string():
    """Docs: ``POST /estimate/higgsfield-ai/soul/v2/standard`` -> ``{"usd": "0.094"}``."""
    session = FakeSession([FakeResponse(200, {"usd": "0.094"})])
    cost = make_api(session).estimate("higgsfield-ai/soul/v2/standard", {"prompt": "x"})
    assert cost == pytest.approx(0.094)
    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.higgsfield.ai/estimate/higgsfield-ai/soul/v2/standard"


@pytest.mark.parametrize("body", [{"usd": "n/a"}, {"usd": None}, {"usd": True}, {}])
def test_estimate_without_a_readable_amount_is_unknown_not_zero(body):
    assert make_api(FakeSession([FakeResponse(200, body)])).estimate("m", {}) is None


def test_cost_cap_blocks_on_the_documented_estimate_shape(monkeypatch, getter):
    session = patch_api(monkeypatch, [FakeResponse(200, {"usd": "0.9"})])
    provider = providers.HiggsfieldImageProvider(api_settings(getter, max_cost_usd=0.25))
    result = provider.generate("x")
    assert result["error_type"] == "cost_limit"
    assert len(session.calls) == 1


# -- file uploads (docs: File uploads) ----------------------------------------


def test_upload_asks_with_only_content_type_and_sends_every_upload_header():
    session = FakeSession([FakeResponse(200, UPLOAD_TICKET), FakeResponse(200)])
    url = make_api(session).upload_file(b"jpg-bytes", "shot.jpg", "image/jpeg")
    assert url == "https://cdn.example.com/input/example.jpeg"
    ask = session.calls[0]
    assert ask["method"] == "POST"
    assert ask["url"] == "https://api.higgsfield.ai/files/generate-upload-url"
    assert ask["json"] == {"content_type": "image/jpeg"}
    put = session.puts[0]
    assert put["url"] == UPLOAD_TICKET["upload_url"]
    assert put["headers"] == UPLOAD_TICKET["upload_headers"]
    assert put["data"] == b"jpg-bytes"
    # "Do not send Higgsfield API credentials to the presigned storage URL."
    assert not any(name.lower() == "authorization" for name in put["headers"])


def test_upload_without_upload_headers_falls_back_to_content_type():
    ticket = {"upload_url": "https://s3/p", "public_url": "https://cdn/p.png"}
    session = FakeSession([FakeResponse(200, ticket), FakeResponse(200)])
    make_api(session).upload_file(b"x", "p.png", "image/png")
    assert session.puts[0]["headers"] == {"Content-Type": "image/png"}


@pytest.mark.parametrize(
    "content_type",
    ["image/jpeg", "image/jpg", "image/png", "image/webp", "image/gif", "IMAGE/PNG; charset=x"],
)
def test_documented_image_content_types_are_accepted(content_type):
    session = FakeSession([FakeResponse(200, UPLOAD_TICKET), FakeResponse(200)])
    assert make_api(session).upload_file(b"x", "f", content_type)
    assert session.calls[0]["json"]["content_type"] == content_type.split(";")[0].lower()


@pytest.mark.parametrize(
    "content_type", ["image/bmp", "image/avif", "application/octet-stream", ""]
)
def test_undocumented_content_types_fail_before_any_request(content_type):
    session = FakeSession([])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).upload_file(b"x", "f", content_type)
    assert caught.value.kind == "invalid_input"
    assert session.calls == [] and session.puts == []


# -- errors (docs: Errors and retries, Rate limits, Headers) -------------------


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (400, {"detail": "bad input"}, "invalid_input"),
        (401, {"detail": "Invalid credentials"}, "auth_required"),
        (403, {"detail": "Insufficient balance"}, "insufficient_balance"),
        (404, {"detail": "Model not found"}, "model_not_found"),
        (409, {"detail": "still running"}, "api_error"),
        (
            422,
            {"detail": "Idempotency-Key was already used with different request parameters"},
            "invalid_input",
        ),
        (423, {"detail": "Model is temporarily blocked"}, "model_unavailable"),
    ],
)
def test_documented_statuses_map_to_one_kind_without_retrying(status, body, kind):
    session = FakeSession([FakeResponse(status, body)])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).submit("m", {"prompt": "x"})
    assert caught.value.kind == kind
    assert body["detail"] in caught.value.message
    assert len(session.calls) == 1


def test_403_with_no_store_is_a_disabled_or_expired_key_not_a_low_balance():
    """Docs: ``Cache-Control: no-store`` on ``403`` means a disabled or expired API key."""
    session = FakeSession(
        [FakeResponse(403, {"detail": "API key expired"}, {"Cache-Control": "no-store"})]
    )
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).submit("m", {"prompt": "x"})
    assert caught.value.kind == "auth_required"
    assert "expired" in caught.value.message


def test_validation_errors_arrive_as_a_detail_list():
    body = {
        "detail": [{"loc": ["body", "aspect_ratio"], "msg": "unexpected value", "type": "enum"}]
    }
    session = FakeSession([FakeResponse(422, body)])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).submit("m", {"prompt": "x"})
    assert caught.value.kind == "invalid_input"
    assert "aspect_ratio: unexpected value" in caught.value.message


QUEUE_FULL = {
    "detail": {
        "code": "account_queue_full",
        "message": "Too many queued generations for this account",
        "retryable": True,
        "limit": 40,
        "retry_after_seconds": 30,
    }
}


def test_queue_full_waits_retry_after_and_resubmits_with_the_same_idempotency_key():
    """Docs: wait for ``Retry-After`` seconds, submit again with the same Idempotency-Key."""
    clock = Clock()
    session = FakeSession(
        [FakeResponse(429, QUEUE_FULL, {"Retry-After": "30"}), FakeResponse(200, RECEIPT)]
    )
    job = make_api(session, clock).submit("m", {"prompt": "x"})
    assert job["request_id"] == REQUEST_ID
    assert clock.sleeps == [30.0]
    keys = {call["headers"]["Idempotency-Key"] for call in session.calls}
    assert len(session.calls) == 2 and len(keys) == 1


def test_queue_full_uses_the_body_delay_when_the_header_is_missing():
    clock = Clock()
    session = FakeSession([FakeResponse(429, QUEUE_FULL), FakeResponse(200, RECEIPT)])
    make_api(session, clock).submit("m", {"prompt": "x"})
    assert clock.sleeps == [30.0]


def test_admission_control_unavailable_is_retried_with_backoff():
    body = {
        "detail": {"code": "admission_control_unavailable", "message": "later", "retryable": True}
    }
    clock = Clock()
    session = FakeSession([FakeResponse(503, body), FakeResponse(200, RECEIPT)])
    assert make_api(session, clock).submit("m", {})["request_id"]
    assert len(session.calls) == 2 and clock.sleeps


def test_503_model_not_ready_surfaces_as_model_unavailable():
    session = FakeSession([FakeResponse(503, {"detail": "Model is disabled"}) for _ in range(3)])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session, Clock()).submit("m", {})
    assert caught.value.kind == "model_unavailable"


def test_a_retried_submit_reuses_the_same_idempotency_key():
    """D-NET-1: only a refused submit is retried, and with the same key."""
    session = FakeSession([FakeResponse(429, {"detail": "later"}), FakeResponse(200, RECEIPT)])
    make_api(session, Clock()).submit("m", {"prompt": "x"})
    keys = [call["headers"]["Idempotency-Key"] for call in session.calls]
    assert len(keys) == 2 and keys[0] == keys[1]


def test_a_connect_timeout_is_retried_with_the_same_idempotency_key():
    # Safe to retry: a connect timeout happens before the request is sent.
    session = FakeSession([requests.ConnectTimeout("slow"), FakeResponse(200, RECEIPT)])
    make_api(session, Clock()).submit("m", {"prompt": "x"})
    keys = [call["headers"]["Idempotency-Key"] for call in session.calls]
    assert keys[0] == keys[1]


def test_authorization_header_is_key_id_colon_secret():
    session = FakeSession([FakeResponse(200, RECEIPT)])
    make_api(session).submit("higgsfield-ai/soul/standard", {"prompt": "x"})
    assert session.calls[0]["headers"]["Authorization"] == "Key kid:secret"
    assert session.calls[0]["url"] == "https://api.higgsfield.ai/higgsfield-ai/soul/standard"


# -- status and results (docs: Requests and lifecycle, Polling) ----------------


def test_poll_follows_the_status_url_from_the_receipt_to_a_completed_image():
    body = {
        "status": "completed",
        "request_id": REQUEST_ID,
        "expires_at": "2026-10-31T12:05:12.481Z",
        "images": [
            {"url": "https://cdn.example.com/image-1.jpg"},
            {"url": "https://cdn.example.com/image-2.jpg"},
        ],
    }
    session = FakeSession([FakeResponse(200, {"status": "queued"}), FakeResponse(200, body)])
    final = make_api(session).poll(RECEIPT["status_url"], timeout_s=60, kind="image")
    assert [call["url"] for call in session.calls] == [RECEIPT["status_url"]] * 2
    assert api_mod.extract_media(final, "image") == "https://cdn.example.com/image-1.jpg"


def test_completed_video_uses_video_url():
    body = {
        "status": "completed",
        "request_id": "r",
        "video": {"url": "https://cdn.example.com/video.mp4"},
    }
    assert api_mod.extract_media(body, "video") == "https://cdn.example.com/video.mp4"


def test_failed_status_carries_the_documented_error_string():
    body = {"status": "failed", "request_id": "r1", "error": "Generation failed"}
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(FakeSession([FakeResponse(200, body)])).poll(
            RECEIPT["status_url"], timeout_s=10, kind="video"
        )
    assert caught.value.kind == "provider_error"
    assert "Generation failed" in caught.value.message


def test_canceled_is_a_terminal_status():
    body = {"status": "canceled", "request_id": "r1"}
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(FakeSession([FakeResponse(200, body)])).poll(
            RECEIPT["status_url"], timeout_s=10, kind="image"
        )
    assert caught.value.kind == "canceled"


def test_status_404_stops_polling():
    """Docs (Polling): 404 -> stop and verify the request ID and account."""
    session = FakeSession([FakeResponse(404, {"detail": "not found"})])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).poll(RECEIPT["status_url"], timeout_s=10, kind="image")
    # The request is unknown, not the model (live: GET /requests/<bad id>/status).
    assert caught.value.kind == "request_not_found" and len(session.calls) == 1


def test_a_receipt_without_status_url_falls_back_to_the_documented_status_path():
    api = make_api(FakeSession())
    assert api.status_target({"request_id": "abc"}) == "requests/abc/status"
    assert api._url(api.status_target({"request_id": "abc"})) == (
        "https://api.higgsfield.ai/requests/abc/status"
    )


# -- request bodies per model (docs: each model page's Input schema) ------------


def test_kling_text_to_video_sends_only_documented_fields(monkeypatch, getter):
    """Kling 2.5 Turbo page: "does not expose a sound or aspect_ratio field"."""
    session = patch_api(monkeypatch, [FakeResponse(200, RECEIPT), done_video()])
    result = providers.HiggsfieldVideoProvider(api_settings(getter)).generate(
        "waves",
        model="kling-video/v2.5-turbo/pro/text-to-video",
        duration=10,
        aspect_ratio="9:16",
        resolution="1080p",
        seed=7,
        negative_prompt="blur",
    )
    assert result["success"] is True
    assert session.calls[0]["json"] == {
        "prompt": "waves",
        "duration": 10,
        "negative_prompt": "blur",
        "cfg_scale": 0.5,
    }
    assert session.calls[0]["url"].endswith("/kling-video/v2.5-turbo/pro/text-to-video")


def test_hailuo_sends_no_aspect_ratio_or_resolution(monkeypatch, getter):
    """Hailuo 2.3 Standard page: fixed 768P, "resolution is not a configurable field"."""
    session = patch_api(monkeypatch, [FakeResponse(200, RECEIPT), done_video()])
    provider = providers.HiggsfieldVideoProvider(
        api_settings(getter, video_model="minimax/hailuo-2.3/standard/text-to-video")
    )
    provider.generate("waves", duration=6, aspect_ratio="9:16", resolution="1080p")
    assert session.calls[0]["json"] == {
        "prompt": "waves",
        "duration": 6,
        "prompt_optimizer": True,
    }


def test_image_to_video_sends_one_image_url_and_no_reference_list(monkeypatch, getter):
    session = patch_api(monkeypatch, [FakeResponse(200, RECEIPT), done_video()])
    provider = providers.HiggsfieldVideoProvider(
        api_settings(getter, video_model="kling-video/v2.5-turbo/standard/image-to-video")
    )
    assert provider.capabilities()["max_reference_images"] == 0  # image_url only
    provider.generate("pan", image_url="https://cdn/a.png")
    body = session.calls[0]["json"]
    assert body["image_url"] == "https://cdn/a.png"
    assert "reference_image_urls" not in body and "image_urls" not in body
    assert "aspect_ratio" not in body


@pytest.mark.parametrize(
    "path",
    [
        "kling-video/v2.5-turbo/pro/image-to-video",
        "kling-video/v2.5-turbo/standard/image-to-video",
        "minimax/hailuo-2.3/standard/image-to-video",
    ],
)
def test_image_to_video_without_a_source_fails_before_any_call(monkeypatch, getter, path):
    """``image_url`` is a required field of every image-to-video schema."""
    session = patch_api(monkeypatch, [])
    provider = providers.HiggsfieldVideoProvider(api_settings(getter, video_model=path))
    result = provider.generate("animate")
    assert result["error_type"] == "invalid_input"
    assert session.calls == []


def test_soul_v2_sends_prompt_and_ratio_and_only_a_requested_resolution(monkeypatch, getter):
    session = patch_api(monkeypatch, [FakeResponse(200, RECEIPT), done_image()])
    provider = providers.HiggsfieldImageProvider(
        api_settings(getter, image_model="higgsfield-ai/soul/v2/standard")
    )
    provider.generate("portrait", "portrait")
    assert session.calls[0]["json"] == {"prompt": "portrait", "aspect_ratio": "9:16"}
    session = patch_api(monkeypatch, [FakeResponse(200, RECEIPT), done_image()])
    provider.generate("portrait", "square", resolution="1080p")
    assert session.calls[0]["json"] == {
        "prompt": "portrait",
        "aspect_ratio": "1:1",
        "resolution": "1080p",
    }


def test_soul_standard_never_sends_resolution_because_the_docs_disagree(monkeypatch, getter):
    """Model page says 720p/1080p, the published openapi says 2K/4K: send neither."""
    session = patch_api(monkeypatch, [FakeResponse(200, RECEIPT), done_image()])
    providers.HiggsfieldImageProvider(api_settings(getter)).generate(
        "x", "landscape", resolution="2K"
    )
    assert session.calls[0]["json"] == {"prompt": "x", "aspect_ratio": "16:9"}


def test_grok_image_edit_sends_image_urls_as_a_list(monkeypatch, getter):
    """Grok Image 2.0: "supply up to 10 references for editing" under ``image_urls``."""
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, UPLOAD_TICKET),
            FakeResponse(200),
            FakeResponse(200, RECEIPT),
            done_image(),
        ],
    )
    provider = providers.HiggsfieldImageProvider(
        api_settings(getter, image_model="xai/grok-imagine-image-2.0")
    )
    result = provider.generate(
        "make it night",
        "square",
        image_url="data:image/png;base64,cG5n",
        reference_image_urls=["https://cdn/ref.png"],
        resolution="2k",
    )
    assert result["success"] is True and result["modality"] == "image"
    submit = [c for c in session.calls if c["method"] == "POST"][-1]
    assert submit["url"].endswith("/xai/grok-imagine-image-2.0")
    assert submit["json"] == {
        "prompt": "make it night",
        "aspect_ratio": "1:1",
        "resolution": "2k",
        "image_urls": [UPLOAD_TICKET["public_url"], "https://cdn/ref.png"],
    }


def test_grok_text_to_image_omits_image_urls(monkeypatch, getter):
    session = patch_api(monkeypatch, [FakeResponse(200, RECEIPT), done_image()])
    provider = providers.HiggsfieldImageProvider(
        api_settings(getter, image_model="xai/grok-imagine-image-2.0")
    )
    assert provider.generate("a cat", "landscape")["success"] is True
    assert "image_urls" not in session.calls[0]["json"]
    assert "image_url" not in session.calls[0]["json"]


def test_grok_takes_ten_sources_and_refuses_more(monkeypatch, getter):
    session = patch_api(monkeypatch, [FakeResponse(200, RECEIPT), done_image()])
    provider = providers.HiggsfieldImageProvider(
        api_settings(getter, image_model="xai/grok-imagine-image-2.0")
    )
    assert provider.capabilities()["max_reference_images"] == 9  # + image_url = 10
    provider.generate(
        "x",
        image_url="https://cdn/0.png",
        reference_image_urls=[f"https://cdn/{i}.png" for i in range(1, 10)],
    )
    assert len(session.calls[0]["json"]["image_urls"]) == 10
    session = patch_api(monkeypatch, [])
    result = provider.generate(
        "x", reference_image_urls=[f"https://cdn/{i}.png" for i in range(12)]
    )
    assert result["error_type"] == "invalid_input"
    assert "at most 10 source images" in result["error"]
    assert session.calls == [] and session.puts == []


def test_qwen_edit_requires_a_source_and_caps_at_three(monkeypatch, getter):
    """Qwen Image 3 edit: "Provide 1-3 ordered reference image URLs. The list is required"."""
    session = patch_api(monkeypatch, [])
    provider = providers.HiggsfieldImageProvider(
        api_settings(getter, image_model="alibaba/qwen-image-3/edit")
    )
    assert provider.generate("make it blue")["error_type"] == "invalid_input"
    assert session.calls == []
    session = patch_api(monkeypatch, [FakeResponse(200, RECEIPT), done_image()])
    provider.generate(
        "make it blue",
        image_url="https://cdn/0.png",
        reference_image_urls=[f"https://cdn/{i}.png" for i in range(1, 3)],
    )
    assert session.calls[0]["json"]["image_urls"] == [f"https://cdn/{i}.png" for i in range(3)]
    session = patch_api(monkeypatch, [])
    result = provider.generate(
        "make it blue",
        image_url="https://cdn/0.png",
        reference_image_urls=[f"https://cdn/{i}.png" for i in range(1, 6)],
    )
    assert result["error_type"] == "invalid_input"
    assert session.calls == []


def test_a_text_only_api_image_model_points_at_an_editing_model(monkeypatch, getter):
    patch_api(monkeypatch, [])
    result = providers.HiggsfieldImageProvider(api_settings(getter)).generate(
        "edit", image_url="https://cdn/a.png"
    )
    assert result["error_type"] == "invalid_input"
    assert "xai/grok-imagine-image-2.0" in result["error"]


# -- catalog against the docs' field tables -------------------------------------

_SOUL = {"1:1", "4:3", "3:4", "3:2", "2:3", "16:9", "9:16"}
_GROK = {"auto", "1:1", "1:2", "2:1", "3:2", "2:3", "4:3", "3:4", "16:9", "9:16"}
_QWEN = {"1:1", "2:3", "3:2", "3:4", "4:3", "7:9", "9:7", "9:16", "16:9", "21:9"}

# path -> (kind, modalities, aspect ratios, resolutions, durations, max refs, ref key)
DOCUMENTED = {
    "higgsfield-ai/soul/standard": ("image", {"text"}, _SOUL, set(), set(), 0, ""),
    "higgsfield-ai/soul/v2/standard": (
        "image", {"text"}, _SOUL, {"720p", "1080p"}, set(), 0, "",
    ),
    "xai/grok-imagine-image-2.0": (
        "image", {"text", "image"}, _GROK, {"1k", "2k"}, set(), 10, "image_urls",
    ),
    "alibaba/qwen-image-3/edit": (
        "image", {"image"}, _QWEN, {"1k", "2k"}, set(), 3, "image_urls",
    ),
    "kling-video/v2.5-turbo/pro/text-to-video": (
        "video", {"text"}, set(), set(), {5, 10}, 0, "",
    ),
    "kling-video/v2.5-turbo/pro/image-to-video": (
        "video", {"image"}, set(), set(), {5, 10}, 1, "image_url",
    ),
    "kling-video/v2.5-turbo/standard/image-to-video": (
        "video", {"image"}, set(), set(), {5, 10}, 1, "image_url",
    ),
    "minimax/hailuo-2.3/standard/text-to-video": (
        "video", {"text"}, set(), set(), {6, 10}, 0, "",
    ),
    "minimax/hailuo-2.3/standard/image-to-video": (
        "video", {"image"}, set(), set(), {6, 10}, 1, "image_url",
    ),
}


def _api_catalog():
    return {**catalog.API_IMAGE_MODELS, **catalog.API_VIDEO_MODELS}


def test_every_api_catalog_entry_is_documented_and_vice_versa():
    # The nine entries tabulated here are the original API catalog; the 2026-11
    # additions are covered against tests/fixtures/api_models.json in
    # tests/test_api_models_docs.py, which owns the exact set equality.
    assert set(DOCUMENTED) <= set(_api_catalog())


@pytest.mark.parametrize("path", sorted(DOCUMENTED))
def test_api_catalog_entry_matches_the_docs(path):
    kind, modalities, aspects, resolutions, durations, refs, key = DOCUMENTED[path]
    spec = _api_catalog()[path]
    assert spec.kind == kind
    assert set(spec.modalities) == modalities
    assert set(spec.aspect_ratios) == aspects
    assert set(spec.resolutions) == resolutions
    assert set(spec.durations) == durations
    assert spec.max_reference_images == refs
    if key:
        assert spec.reference_key == key
        assert spec.reference_list is key.endswith("s")


def test_the_api_route_can_edit_images_and_animate_a_still():
    editors = {s.id for s in catalog.API_IMAGE_MODELS.values() if "image" in s.modalities}
    assert editors >= {"xai/grok-imagine-image-2.0", "alibaba/qwen-image-3/edit"}
    animators = [s for s in catalog.API_VIDEO_MODELS.values() if "image" in s.modalities]
    assert animators and all(s.max_reference_images == 1 for s in animators)


@pytest.mark.parametrize(
    ("kind", "default"),
    [("image", "API_DEFAULT_IMAGE"), ("video", "API_DEFAULT_VIDEO")],
)
def test_api_defaults_exist_and_accept_plain_text(kind, default):
    spec = catalog.catalog("api", kind)[getattr(catalog, default)]
    assert "text" in spec.modalities
