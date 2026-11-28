"""Provider behaviour: both routes, error mapping, cost cap, capabilities."""

from __future__ import annotations

import json

import pytest
from _bootstrap import PLUGIN
from fakes import FakeResponse, FakeSession

providers = PLUGIN.providers
api_mod = PLUGIN.api_client
catalog = PLUGIN.catalog


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def patch_api(monkeypatch, script):
    session = FakeSession(script)
    clock = Clock()

    def factory(api_key, **kwargs):
        return api_mod.HiggsfieldAPI(
            api_key,
            session=session,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
            jitter=lambda: 0.0,
        )

    monkeypatch.setattr(providers, "HiggsfieldAPI", factory)
    monkeypatch.setattr(
        providers, "save_url_image", lambda url, prefix="image", **_: f"/cache/{prefix}.png"
    )
    monkeypatch.setattr(
        providers, "save_url_video", lambda url, prefix="video", **_: f"/cache/{prefix}.mp4"
    )
    return session


def api_settings(getter, **extra):
    return getter({"auth_mode": "api", "api_key": "kid:secret", **extra})


def _http_status_error(status=403):
    import httpx

    request = httpx.Request("GET", "https://cdn/out.png")
    return httpx.HTTPStatusError(
        f"HTTP {status}", request=request, response=httpx.Response(status, request=request)
    )


@pytest.mark.parametrize("kind", ["image", "video"])
def test_a_download_http_error_returns_the_url_not_a_failure(kind, monkeypatch, getter):
    """The job ran and billed: a CDN 403/404 on the download must not turn it into an error (review #2 missing test 6)."""
    done = (
        {"status": "completed", "images": [{"url": "https://cdn/out.png"}]}
        if kind == "image"
        else {"status": "completed", "video": {"url": "https://cdn/out.png"}}
    )
    patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(200, done),
        ],
    )

    def refuse(url, prefix="higgsfield", **_):
        raise _http_status_error(403)

    monkeypatch.setattr(providers, "save_url_image", refuse)
    monkeypatch.setattr(providers, "save_url_video", refuse)
    cls = providers.HiggsfieldImageProvider if kind == "image" else providers.HiggsfieldVideoProvider
    result = cls(api_settings(getter)).generate("a cat")
    assert result["success"] is True, result
    assert result[kind] == "https://cdn/out.png"


def test_image_api_happy_path(monkeypatch, getter):
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(
                200,
                {
                    "status": "completed",
                    "images": [{"url": "https://cdn/out.png"}],
                    "cost_usd": 0.04,
                },
            ),
        ],
    )
    provider = providers.HiggsfieldImageProvider(api_settings(getter))
    result = provider.generate("a cat", "square")
    assert result["success"] is True
    assert result["image"] == "/cache/higgsfield.png"
    assert result["model"] == catalog.API_DEFAULT_IMAGE
    assert result["modality"] == "text"
    assert result["url"] == "https://cdn/out.png"
    assert result["mode"] == "api"
    assert result["cost_usd"] == 0.04
    body = session.calls[0]["json"]
    assert body["prompt"] == "a cat"
    assert body["aspect_ratio"] == "1:1"


def test_a_text_only_image_model_refuses_a_source_image(monkeypatch, getter):
    session = patch_api(monkeypatch, [])
    provider = providers.HiggsfieldImageProvider(api_settings(getter))
    result = provider.generate(
        "make it blue", "landscape", image_url="https://cdn/in.png"
    )
    assert result["success"] is False
    assert result["error_type"] == "invalid_input"
    assert "cannot take a source image" in result["error"]
    assert session.calls == []  # nothing was uploaded, nothing was billed


def test_401_is_reported_as_auth_required(monkeypatch, getter):
    patch_api(monkeypatch, [FakeResponse(401, {"detail": "bad key"})])
    provider = providers.HiggsfieldImageProvider(api_settings(getter))
    result = provider.generate("x")
    assert result["success"] is False
    assert result["error_type"] == "auth_required"
    assert "bad key" in result["error"]


def test_nsfw_job_is_content_policy(monkeypatch, getter):
    patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(200, {"status": "nsfw"}),
        ],
    )
    provider = providers.HiggsfieldImageProvider(api_settings(getter))
    result = provider.generate("x")
    assert result["error_type"] == "content_policy"


def test_cost_cap_refuses_before_submitting(monkeypatch, getter):
    session = patch_api(monkeypatch, [FakeResponse(200, {"usd": "0.9"})])
    provider = providers.HiggsfieldImageProvider(api_settings(getter, max_cost_usd=0.25))
    result = provider.generate("x")
    assert result["success"] is False
    assert result["error_type"] == "cost_limit"
    assert "0.90" in result["error"]
    assert len(session.calls) == 1  # only the estimate; nothing was submitted


def test_cost_cap_lets_an_affordable_job_through(monkeypatch, getter):
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"usd": "0.05"}),
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(200, {"status": "completed", "images": ["https://cdn/o.png"]}),
        ],
    )
    provider = providers.HiggsfieldImageProvider(api_settings(getter, max_cost_usd=0.25))
    assert provider.generate("x")["success"] is True
    assert len(session.calls) == 3


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
PLACEHOLDER = "https://example.com/hermes-higgsfield-estimate.png"
STATUS_URL = "https://api.higgsfield.ai/requests/r1/status"


def test_cost_cap_refuses_a_local_reference_before_any_upload(monkeypatch, getter, tmp_path):
    """SF1: cap + local file -> one estimate call (placeholder URL), zero uploads."""
    image = tmp_path / "in.png"
    image.write_bytes(PNG)
    session = patch_api(monkeypatch, [FakeResponse(200, {"usd": "0.280"})])
    provider = providers.HiggsfieldVideoProvider(
        api_settings(
            getter,
            video_model="minimax/hailuo-2.3/standard/image-to-video",
            max_cost_usd=0.25,
        )
    )
    result = provider.generate("pan", image_url=str(image))
    assert result["error_type"] == "cost_limit", result
    assert "Nothing was submitted, uploaded or billed" in result["error"]
    assert session.puts == []  # no presigned PUT
    assert [call["url"] for call in session.calls] == [
        "https://api.higgsfield.ai/estimate/minimax/hailuo-2.3/standard/image-to-video"
    ]  # no POST /files/generate-upload-url, no submit
    assert session.calls[0]["json"]["image_url"] == PLACEHOLDER


def test_cost_cap_prices_with_placeholders_then_uploads_and_submits(monkeypatch, getter, tmp_path):
    image = tmp_path / "in.png"
    image.write_bytes(PNG)
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"usd": "0.070"}),
            FakeResponse(200, {"upload_url": "https://s3/put", "public_url": "https://cdn/up.png"}),
            FakeResponse(200, {}),  # the presigned PUT
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(200, {"status": "completed", "images": ["https://cdn/o.png"]}),
        ],
    )
    provider = providers.HiggsfieldImageProvider(
        api_settings(getter, image_model="xai/grok-imagine-image-2.0", max_cost_usd=0.25)
    )
    result = provider.generate(
        "edit", image_url="https://cdn/remote.png", reference_image_urls=[str(image)]
    )
    assert result["success"] is True, result
    estimate, upload, submit = session.calls[:3]
    assert estimate["url"].endswith("/estimate/xai/grok-imagine-image-2.0")
    # Remote URLs as given, local files as the fixed placeholder.
    assert estimate["json"]["image_urls"] == ["https://cdn/remote.png", PLACEHOLDER]
    assert upload["url"].endswith("/files/generate-upload-url")
    assert [put["url"] for put in session.puts] == ["https://s3/put"]
    assert submit["json"]["image_urls"] == ["https://cdn/remote.png", "https://cdn/up.png"]


def test_a_bad_local_reference_is_refused_before_the_price_check(monkeypatch, getter, tmp_path):
    session = patch_api(monkeypatch, [])
    provider = providers.HiggsfieldVideoProvider(
        api_settings(
            getter,
            video_model="minimax/hailuo-2.3/standard/image-to-video",
            max_cost_usd=0.25,
        )
    )
    result = provider.generate("pan", image_url=str(tmp_path / "missing.png"))
    assert result["error_type"] == "invalid_input"
    assert session.calls == [] and session.puts == []

@pytest.mark.parametrize(
    "status_url",
    ["https://evil.example/steal", "http://api.higgsfield.ai/requests/r1/status"],
)
def test_a_foreign_status_url_is_polled_on_the_base_host_instead(monkeypatch, getter, status_url):
    """SF2: the key never follows a status_url off https://api.higgsfield.ai."""
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": status_url}),
            FakeResponse(200, {"status": "completed", "images": ["https://cdn/o.png"]}),
        ],
    )
    result = providers.HiggsfieldImageProvider(api_settings(getter)).generate("x")
    assert result["success"] is True, result
    poll = session.calls[1]
    assert poll["url"] == "https://api.higgsfield.ai/requests/r1/status"
    assert poll["headers"]["Authorization"] == "Key kid:secret"
    assert all(call["url"] != status_url for call in session.calls)


def test_the_result_download_never_carries_the_key(monkeypatch, getter):
    patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": STATUS_URL}),
            FakeResponse(200, {"status": "completed", "video": {"url": "https://cdn/v.mp4"}}),
        ],
    )
    seen = []
    monkeypatch.setattr(
        providers, "save_url_video", lambda url, **kwargs: seen.append((url, kwargs)) or "/c.mp4"
    )
    providers.HiggsfieldVideoProvider(api_settings(getter)).generate("waves")
    # no headers= (the key never goes to a CDN host), and the download is bounded
    assert seen == [("https://cdn/v.mp4", {"prefix": "higgsfield", "timeout": 180.0})]


def test_auto_without_a_key_never_spawns_the_cli(monkeypatch, getter):
    """SF4: a CLI on PATH is not used unless auth_mode is cli."""
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")

    def spawn(*args, **kwargs):
        raise AssertionError("the CLI must not be spawned on auto")

    monkeypatch.setattr(providers, "HiggsfieldCLI", spawn)
    for provider in (
        providers.HiggsfieldImageProvider(getter({"auth_mode": "auto"})),
        providers.HiggsfieldVideoProvider(getter({"auth_mode": "auto"})),
    ):
        assert provider.is_available() is False
        result = provider.generate("x")
        assert result["success"] is False
        assert result["error_type"] == "auth_required"
        assert "mode cli" in result["error"]


def test_without_credentials_the_provider_is_unavailable(getter):
    get = getter({"auth_mode": "api"})
    provider = providers.HiggsfieldImageProvider(get)
    assert provider.is_available() is False
    result = provider.generate("x")
    assert result["error_type"] == "auth_required"
    assert "no key" in result["error"]


def test_video_api_happy_path(monkeypatch, getter):
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(200, {"status": "completed", "video": {"url": "https://cdn/v.mp4"}}),
        ],
    )
    provider = providers.HiggsfieldVideoProvider(api_settings(getter))
    result = provider.generate("waves", duration=10, aspect_ratio="9:16")
    assert result["success"] is True
    assert result["video"] == "/cache/higgsfield.mp4"
    assert result["duration"] == 10
    assert result["model"] == catalog.API_DEFAULT_VIDEO
    body = session.calls[0]["json"]
    assert body["duration"] == 10
    # Kling 2.5 documents no aspect_ratio field, so none is sent (see test_api_contract).
    assert "aspect_ratio" not in body


def _cli_video_provider(monkeypatch, getter, job, model="veo3_1_lite"):
    """A CLI-route video provider whose binary returns ``job`` and never spawns."""

    class StubCLI:
        def __init__(self, binary, timeout_s=1200):
            pass

        def generate(self, spec, **kwargs):
            return dict(job)

    monkeypatch.setattr(providers, "HiggsfieldCLI", StubCLI)
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    monkeypatch.setattr(
        providers, "save_url_video", lambda url, prefix="video", **_: "/cache/higgsfield.mp4"
    )
    return providers.HiggsfieldVideoProvider(
        getter({"auth_mode": "cli", "video_model": model})
    )


def test_a_video_with_no_known_duration_omits_the_key(monkeypatch, getter):
    """C7: a caller-omitted duration is unknown; the job body says nothing, so no key."""
    provider = _cli_video_provider(
        monkeypatch, getter, {"status": "completed", "video": {"url": "https://cdn/v.mp4"}}
    )
    result = provider.generate("waves")
    assert result["success"] is True
    assert "duration" not in result


def test_a_video_reports_the_duration_the_job_reports(monkeypatch, getter):
    """The service's own answer beats the (absent) request: a string is still a number."""
    provider = _cli_video_provider(
        monkeypatch,
        getter,
        {"status": "completed", "video": {"url": "https://cdn/v.mp4"}, "duration": "8"},
    )
    result = provider.generate("waves")
    assert result["duration"] == 8


def test_a_video_reports_the_documented_default_duration(monkeypatch, getter):
    """An API model whose documented default is sent reports that default, not 0."""
    patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(200, {"status": "completed", "video": {"url": "https://cdn/v.mp4"}}),
        ],
    )
    provider = providers.HiggsfieldVideoProvider(
        api_settings(getter, video_model="lightricks/ltx-2.5/text-to-video/fast")
    )
    result = provider.generate("waves")
    assert result["duration"] == 6  # the catalog's documented default, sent and reported


def test_video_image_to_video_uploads_data_uris(monkeypatch, getter):
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"upload_url": "https://s3/p", "public_url": "https://cdn/s.png"}),
            FakeResponse(200),
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(200, {"status": "completed", "video": {"url": "https://cdn/v.mp4"}}),
        ],
    )
    provider = providers.HiggsfieldVideoProvider(
        api_settings(getter, video_model="kling-video/v2.5-turbo/pro/image-to-video")
    )
    result = provider.generate("pan left", image_url="data:image/png;base64,cG5n")
    assert result["success"] is True
    assert result["modality"] == "image"
    submit = [c for c in session.calls if c["method"] == "POST"][-1]
    assert submit["json"]["image_url"] == "https://cdn/s.png"


def test_cli_route_delegates_to_the_binary(monkeypatch, getter):
    calls = {}

    class StubCLI:
        def __init__(self, binary, timeout_s=1200):
            calls["binary"] = binary
            calls["timeout"] = timeout_s

        def generate(self, spec, **kwargs):
            calls["spec"] = spec.id
            calls["kwargs"] = kwargs
            return {
                "status": "completed",
                "images": [{"url": "https://cdn/cli.png"}],
                "id": "job-7",
            }

    monkeypatch.setattr(providers, "HiggsfieldCLI", StubCLI)
    monkeypatch.setattr(
        providers, "save_url_image", lambda url, prefix="image", **_: "/cache/cli.png"
    )
    # Never depend on a real `higgsfield` on PATH.
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    get = getter({"auth_mode": "cli", "cli_path": "", "image_model": "flux_2"})
    provider = providers.HiggsfieldImageProvider(get)
    result = provider.generate("a poster", "portrait")
    assert result["success"] is True
    assert result["model"] == "flux_2"
    assert result["job_id"] == "job-7"
    assert calls["spec"] == "flux_2"
    assert calls["kwargs"]["aspect_ratio"] == "9:16"
    assert calls["kwargs"]["params"]["variant"] == "pro"


def test_unfetchable_result_falls_back_to_the_url(monkeypatch, getter):
    patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(200, {"status": "completed", "images": ["https://cdn/o.png"]}),
        ],
    )

    def broken(url, prefix="image", **_):
        raise OSError("disk full")

    monkeypatch.setattr(providers, "save_url_image", broken)
    provider = providers.HiggsfieldImageProvider(api_settings(getter))
    assert provider.generate("x")["image"] == "https://cdn/o.png"


def test_image_capabilities_are_honest(getter):
    caps = providers.HiggsfieldImageProvider(getter({"auth_mode": "cli"})).capabilities()
    assert caps["modalities"] == ["text", "image"]
    assert caps["max_reference_images"] == 15  # on top of image_url: 16 in total
    assert caps["creative_controls"] == ["resolution"]


@pytest.mark.parametrize(
    ("model", "controls"),
    [
        ("higgsfield-ai/soul/standard", []),  # resolutions=(): the API sets the size
        ("higgsfield-ai/soul/v2/standard", []),  # 720p/1080p: Hermes' 1K/2K do not apply
        ("xai/grok-imagine-image-2.0", ["resolution"]),  # 1k/2k
        ("text2image_soul_v2", []),  # CLI: no resolution param, only quality 1.5k/2k
    ],
)
def test_resolution_is_advertised_only_when_hermes_values_apply(getter, model, controls):
    """SF5: Hermes' image `resolution` control is the enum ["1K", "2K"]."""
    caps = providers.HiggsfieldImageProvider(api_settings(getter, image_model=model)).capabilities()
    assert caps["creative_controls"] == controls


def test_hermes_resolution_values_map_onto_the_model_enum():
    cli, api = catalog.CLI_IMAGE_MODELS, catalog.API_IMAGE_MODELS
    # Case-insensitive exact match.
    assert cli["gpt_image_2_5"].pick_resolution("2K") == "2k"
    assert api["xai/grok-imagine-image-2.0"].pick_resolution("1K") == "1k"
    # No exact match: the model's own default.
    assert cli["nano_banana_2"].pick_resolution("8K") == "2k"
    # Soul V2 on the CLI has no resolution param (its size is ``quality``): none sent.
    assert cli["text2image_soul_v2"].pick_resolution("2K") is None
    # No resolutions at all, or no default: nothing is sent and the service decides.
    assert api["higgsfield-ai/soul/standard"].pick_resolution("2K") is None
    assert api["higgsfield-ai/soul/v2/standard"].pick_resolution("2K") is None
    assert api["higgsfield-ai/soul/v2/standard"].pick_resolution("1080p") == "1080p"


def test_video_capabilities_come_from_the_selected_model(getter):
    api_caps = providers.HiggsfieldVideoProvider(
        getter({"auth_mode": "api", "api_key": "k:s"})
    ).capabilities()
    api_spec = catalog.catalog("api", "video")[catalog.API_DEFAULT_VIDEO]
    assert api_caps["max_duration"] == max(api_spec.durations)
    assert api_caps["min_duration"] == min(api_spec.durations)
    assert api_caps["supports_audio"] is False
    assert api_caps["supports_seed"] is False
    # The default API video model is text-to-video only, so the schema says so.
    assert "image" not in api_caps["modalities"]
    assert api_caps["max_reference_images"] == api_spec.max_reference_images == 0

    cli_caps = providers.HiggsfieldVideoProvider(getter({"auth_mode": "cli"})).capabilities()
    cli_spec = catalog.catalog("cli", "video")[catalog.CLI_DEFAULT_VIDEO]
    # Veo 3.1 Lite (CLI default video, confirmed live 2026-11-27): fixed 4/6/8 s.
    assert catalog.CLI_DEFAULT_VIDEO == "veo3_1_lite"
    assert (cli_caps["min_duration"], cli_caps["max_duration"]) == (4, 8)
    assert cli_caps["supports_audio"] == cli_spec.supports_audio is True
    assert cli_caps["max_reference_images"] == cli_spec.max_reference_images - 1
    assert cli_caps["supports_upscale"] is False


def test_video_image_to_video_needs_an_image_model(getter):
    provider = providers.HiggsfieldVideoProvider(
        getter({"auth_mode": "api", "api_key": "k:s"})
    )
    result = provider.generate("animate", image_url="https://cdn/in.png")
    assert result["success"] is False
    assert result["error_type"] == "invalid_input"
    assert "cannot take a source image" in result["error"]


def test_capabilities_satisfy_the_video_schema_contract(getter):
    from agent.video_gen_provider import VideoGenProvider

    class _Dummy(VideoGenProvider):
        @property
        def name(self):
            return "dummy"

        def generate(self, *args, **kwargs):
            return {}

    default = _Dummy().capabilities()
    caps = providers.HiggsfieldVideoProvider(getter({"auth_mode": "cli"})).capabilities()
    assert set(default) == set(caps)
    assert caps["min_duration"] <= caps["max_duration"]
    assert caps["max_reference_images"] >= 0


def test_list_models_and_default_model_are_route_scoped(getter):
    get = getter({"auth_mode": "cli"})
    provider = providers.HiggsfieldImageProvider(get)
    ids = [row["id"] for row in provider.list_models()]
    assert "gpt_image_2_5" in ids
    assert "higgsfield-ai/soul/v2/standard" not in ids
    assert provider.default_model() == catalog.CLI_DEFAULT_IMAGE

    api_provider = providers.HiggsfieldImageProvider(
        getter({"auth_mode": "api", "api_key": "k:s"})
    )
    assert api_provider.default_model() == catalog.API_DEFAULT_IMAGE


def test_list_models_publishes_the_documented_price(getter):
    """The host picker renders a Price column from ``row["price"]`` (C1)."""
    def rows(cls, values):
        return {row["id"]: row for row in cls(getter(values)).list_models()}

    cli_images = rows(providers.HiggsfieldImageProvider, {"auth_mode": "cli"})
    assert cli_images["gpt_image_2_5"]["price"] == "0.25 credits"
    assert cli_images["text2image_soul_v2"]["price"] == "0.12 credits"

    cli_videos = rows(providers.HiggsfieldVideoProvider, {"auth_mode": "cli"})
    assert cli_videos["veo3_1_lite"]["price"] == "6 credits"
    assert cli_videos["seedance_2_5"]["price"] == "28 credits"

    api = {"auth_mode": "api", "api_key": "k:s"}
    api_images = rows(providers.HiggsfieldImageProvider, api)
    assert api_images["higgsfield-ai/soul/standard"]["price"] == "$0.094"
    # No live price was recorded for this path: the cell says so, never a guess.
    assert api_images["alibaba/qwen-image-3/edit"]["price"] == "not documented"

    api_videos = rows(providers.HiggsfieldVideoProvider, api)
    assert api_videos["minimax/hailuo-2.3/standard/text-to-video"]["price"] == "$0.28 (6 s)"


@pytest.mark.parametrize(
    "provider_cls, route",
    [
        (providers.HiggsfieldImageProvider, "cli"),
        (providers.HiggsfieldImageProvider, "api"),
        (providers.HiggsfieldVideoProvider, "cli"),
        (providers.HiggsfieldVideoProvider, "api"),
    ],
)
def test_every_listed_model_row_carries_a_price(getter, provider_cls, route):
    """``hermes tools`` prints ``row["price"]`` in its Price column (D1).

    A missing key renders as a blank cell in the host picker, so every row the
    provider publishes, on both routes, has to carry a non-empty string; a model
    whose price was never recorded says ``not documented`` instead.
    """
    values = {"auth_mode": route}
    if route == "api":
        values["api_key"] = "k:s"
    rows = provider_cls(getter(values)).list_models()
    assert rows
    missing = [row["id"] for row in rows if not str(row.get("price", "")).strip()]
    assert missing == []


def test_every_price_is_documented_or_empty():
    """No invented prices: every non-empty price is a credit count, USD or a sentinel."""
    for route in ("cli", "api"):
        for kind in (catalog.IMAGE, catalog.VIDEO):
            for spec in catalog.catalog(route, kind).values():
                price = spec.price
                if not price:
                    continue
                assert (
                    price.startswith("$")
                    or price.endswith("credit")
                    or price.endswith("credits")
                    or price == "not documented"
                ), (route, kind, spec.id, price)


def test_setup_schema_points_at_the_console(getter):
    schema = providers.HiggsfieldImageProvider(getter({})).get_setup_schema()
    assert schema["name"] == "Higgsfield"
    assert schema["badge"] == "paid"
    assert "image and video generation" in schema["tag"].lower()
    assert schema["env_vars"][0]["key"] == "HIGGSFIELD_API_KEY"
    assert "console.higgsfield.ai" in schema["env_vars"][0]["url"]


def test_setup_schema_tag_is_one_short_line(getter):
    """``tag`` is the one-line text under the name, not a status report (C9)."""
    tag = providers.HiggsfieldImageProvider(getter({})).get_setup_schema()["tag"]
    assert "\n" not in tag
    assert len(tag) <= 80
    assert "Active route" not in tag and "hermes higgsfield setup" not in tag


@pytest.mark.parametrize("prompt", ["", " ", "\n\t"])
@pytest.mark.parametrize("kind", ["image", "video"])
def test_a_blank_prompt_never_reaches_higgsfield(kind, prompt, monkeypatch, getter):
    """With a key and a live-looking route, a blank prompt still sends nothing (review #2 nit)."""
    session = patch_api(monkeypatch, [])  # any request would exhaust the script
    cls = providers.HiggsfieldImageProvider if kind == "image" else providers.HiggsfieldVideoProvider
    result = cls(api_settings(getter)).generate(prompt)
    assert result["success"] is False
    assert result["error_type"] == "invalid_input"
    assert "prompt is required" in result["error"]
    assert session.calls == []


@pytest.mark.parametrize("prompt", ["", " "])
def test_empty_prompt_is_rejected_by_the_tool_layer(prompt, monkeypatch, getter):
    """Hermes' real image_generate handler: "" stops in Hermes, " " stops in the plugin; nothing is sent."""
    from tools import image_generation_tool as image_tool

    session = patch_api(monkeypatch, [])
    provider = providers.HiggsfieldImageProvider(api_settings(getter))
    monkeypatch.setattr(image_tool, "_read_configured_image_provider", lambda: "higgsfield")
    monkeypatch.setattr(image_tool, "_read_configured_image_model", lambda: None)
    monkeypatch.setattr(image_tool, "_get_plugin_provider", lambda name, force=False: provider)
    result = json.loads(image_tool._handle_image_generate({"prompt": prompt}))
    assert result.get("success") is not True, result
    assert "prompt is required" in json.dumps(result), result
    assert session.calls == []


# -- the model the host's schema describes is the model that runs (B1) ---------


def test_default_model_is_the_plugin_choice_not_the_route_default(getter):
    i2v = "kling-video/v2.5-turbo/pro/image-to-video"
    video = providers.HiggsfieldVideoProvider(api_settings(getter, video_model=i2v))
    assert video.default_model() == i2v
    image = providers.HiggsfieldImageProvider(
        api_settings(getter, image_model="alibaba/qwen-image-3/edit")
    )
    assert image.default_model() == "alibaba/qwen-image-3/edit"
    # No plugin choice: the route default, as before.
    plain = providers.HiggsfieldVideoProvider(api_settings(getter))
    assert plain.default_model() == catalog.API_DEFAULT_VIDEO


def test_hermes_builds_an_image_to_video_schema_for_a_picked_i2v_model(monkeypatch, getter):
    """Hermes' real schema builder and handler, with video_gen.model and the plugin
    setting both set to different models of ours (any real install: `hermes tools`
    writes the first, the plugin wizard the second)."""
    from tools import video_generation_tool as host

    i2v = "kling-video/v2.5-turbo/pro/image-to-video"
    t2v = "minimax/hailuo-2.3/standard/text-to-video"
    _host_models(monkeypatch, video=i2v)  # what Settings reads from config.yaml
    monkeypatch.setattr(host, "_read_configured_video_model", lambda: i2v)  # what Hermes reads
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(200, {"status": "completed", "video": {"url": "https://cdn/v.mp4"}}),
        ],
    )
    provider = providers.HiggsfieldVideoProvider(api_settings(getter, video_model=t2v))
    monkeypatch.setattr(host, "_resolve_active_provider", lambda: provider)
    schema = host._build_dynamic_video_schema()
    assert "image_url" in schema["parameters"]["properties"]
    assert "text-to-video only" not in schema["description"]
    assert "image_url is REQUIRED" in schema["description"]
    # ... and the call Hermes then makes runs that same model.
    result = json.loads(
        host._handle_video_generate({"prompt": "pan", "image_url": "https://cdn/a.png"})
    )
    assert result["success"] is True, result
    assert result["model"] == i2v
    assert session.calls[0]["url"].endswith("/" + i2v)


def _fake_image_only_cli_model(monkeypatch):
    spec = catalog.ModelSpec(
        id="fake_i2v", display="Fake image-to-video", kind="video",
        modalities=("image",), max_reference_images=1, durations=(5,),
    )
    monkeypatch.setitem(catalog.CLI_VIDEO_MODELS, spec.id, spec)
    return spec


def test_an_image_only_model_without_a_source_is_refused_on_the_cli_route(monkeypatch, getter):
    _fake_image_only_cli_model(monkeypatch)
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    spawned = []

    class StubCLI:
        def __init__(self, binary, timeout_s=1200):
            spawned.append(binary)

        def generate(self, spec, **kwargs):
            raise AssertionError("the CLI must not be spawned")

    monkeypatch.setattr(providers, "HiggsfieldCLI", StubCLI)
    provider = providers.HiggsfieldVideoProvider(
        getter({"auth_mode": "cli", "video_model": "fake_i2v"})
    )
    result = provider.generate("animate it")
    assert result["success"] is False
    assert result["error_type"] == "invalid_input"
    assert "only works on a source image" in result["error"]
    assert "seedance_2_5" in result["error"]  # names a text-capable model on this route
    assert spawned == []


@pytest.mark.parametrize(
    ("kind", "model"),
    [("image", "alibaba/qwen-image-3/edit"), ("video", "minimax/hailuo-2.3/standard/image-to-video")],
)
def test_an_image_only_model_without_a_source_is_refused_on_the_api_route(
    monkeypatch, getter, kind, model
):
    session = patch_api(monkeypatch, [])
    cls = providers.HiggsfieldImageProvider if kind == "image" else providers.HiggsfieldVideoProvider
    result = cls(api_settings(getter, **{f"{kind}_model": model})).generate("x")
    assert result["error_type"] == "invalid_input"
    assert "only works on a source image" in result["error"]
    assert session.calls == [] and session.puts == []


# -- capabilities() and generate() use the same model (S6) ---------------------


def _host_models(monkeypatch, image="", video=""):
    models = {"image": image, "video": video}
    monkeypatch.setattr(PLUGIN.settings, "_host_model", lambda kind: models[kind])


def test_capabilities_follow_the_host_model_like_generate_does(monkeypatch, getter):
    _host_models(monkeypatch, video="kling-video/v2.5-turbo/pro/image-to-video")
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(200, {"status": "completed", "video": {"url": "https://cdn/v.mp4"}}),
        ],
    )
    provider = providers.HiggsfieldVideoProvider(api_settings(getter))
    caps = provider.capabilities()
    assert caps["modalities"] == ["image"]  # the host model, not the route default
    result = provider.generate(
        "pan", model="kling-video/v2.5-turbo/pro/image-to-video", image_url="https://cdn/a.png"
    )
    assert result["model"] == "kling-video/v2.5-turbo/pro/image-to-video"
    assert session.calls[0]["url"].endswith("/kling-video/v2.5-turbo/pro/image-to-video")


def test_image_capabilities_follow_the_host_model(monkeypatch, getter):
    _host_models(monkeypatch, image="xai/grok-imagine-image-2.0")
    caps = providers.HiggsfieldImageProvider(api_settings(getter)).capabilities()
    assert caps["modalities"] == ["text", "image"]


def test_the_host_model_beats_the_plugin_setting_in_schema_and_run(monkeypatch, getter):
    """B1: both set and different -> capabilities, default_model and generate agree."""
    i2v = "kling-video/v2.5-turbo/pro/image-to-video"
    _host_models(monkeypatch, video=i2v)
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(200, {"status": "completed", "video": {"url": "https://cdn/v.mp4"}}),
        ],
    )
    provider = providers.HiggsfieldVideoProvider(
        api_settings(getter, video_model="minimax/hailuo-2.3/standard/text-to-video")
    )
    assert provider.capabilities()["modalities"] == ["image"]
    assert provider.default_model() == i2v
    # Exactly what Hermes sends: model = video_gen.model or default_model().
    result = provider.generate("pan", model=i2v, image_url="https://cdn/a.png")
    assert result["success"] is True, result
    assert result["model"] == i2v
    assert session.calls[0]["url"].endswith("/" + i2v)


def test_a_requested_model_of_ours_beats_host_and_plugin_setting(monkeypatch, getter):
    _host_models(monkeypatch, video="kling-video/v2.5-turbo/pro/image-to-video")
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(200, {"status": "completed", "video": {"url": "https://cdn/v.mp4"}}),
        ],
    )
    provider = providers.HiggsfieldVideoProvider(
        api_settings(getter, video_model="minimax/hailuo-2.3/standard/text-to-video")
    )
    t2v = "kling-video/v2.5-turbo/pro/text-to-video"
    result = provider.generate("waves", model=t2v)
    assert result["model"] == t2v
    assert session.calls[0]["url"].endswith("/" + t2v)


def test_a_foreign_requested_model_falls_through_to_the_plugin_setting(monkeypatch, getter):
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(200, {"status": "completed", "video": {"url": "https://cdn/v.mp4"}}),
        ],
    )
    hailuo = "minimax/hailuo-2.3/standard/text-to-video"
    provider = providers.HiggsfieldVideoProvider(api_settings(getter, video_model=hailuo))
    result = provider.generate("waves", model="fal-ai/veo3")
    assert result["model"] == hailuo
    assert session.calls[0]["url"].endswith("/" + hailuo)


def test_a_foreign_host_model_is_ignored_by_capabilities(monkeypatch, getter):
    _host_models(monkeypatch, image="google/gemini-2.5-flash-image")
    provider = providers.HiggsfieldImageProvider(api_settings(getter))
    assert provider.capabilities()["modalities"] == ["text"]  # soul/standard, the default
    assert provider.default_model() == catalog.API_DEFAULT_IMAGE


def test_host_model_is_read_from_hermes_config(monkeypatch):
    import sys
    import types

    monkeypatch.undo()  # restore the real reader the conftest stubbed
    fake = types.ModuleType("hermes_cli.config")
    fake.cfg_get = lambda cfg, *keys, default=None: (cfg.get(keys[0]) or {}).get(keys[1], default)
    fake.load_config_readonly = lambda: {"video_gen": {"model": " kling3_0 "}}
    monkeypatch.setitem(sys.modules, "hermes_cli.config", fake)
    assert PLUGIN.settings._host_model("video") == "kling3_0"
    assert PLUGIN.settings._host_model("image") == ""

    def broken():
        raise OSError("config unreadable")

    fake.load_config_readonly = broken
    assert PLUGIN.settings._host_model("video") == ""


# -- reference counts: Hermes' max_reference_images is on top of image_url (S3) --


@pytest.mark.parametrize("route", ["api", "cli"])
def test_advertised_references_plus_image_url_is_what_the_model_accepts(getter, route):
    for kind, cls in (("image", providers.HiggsfieldImageProvider), ("video", providers.HiggsfieldVideoProvider)):
        for spec in catalog.catalog(route, kind).values():
            values = {"auth_mode": route, f"{kind}_model": spec.id}
            if route == "api":
                values["api_key"] = "k:s"
            caps = cls(getter(values)).capabilities()
            if "image" in spec.modalities:
                assert caps["max_reference_images"] + 1 == spec.max_sources, spec.id
            else:
                assert caps["max_reference_images"] == 0, spec.id


def test_too_many_images_on_the_cli_route_are_refused_before_any_spawn(monkeypatch, getter):
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    monkeypatch.setattr(
        PLUGIN.cli_runner.subprocess, "run",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("spawned")),
    )
    provider = providers.HiggsfieldVideoProvider(getter({"auth_mode": "cli", "video_model": "kling3_0"}))
    uuids = ["3f2a9c1e-5b7d-4e8a-9c0f-1a2b3c4d5e6f", "4f2a9c1e-5b7d-4e8a-9c0f-1a2b3c4d5e6f"]
    result = provider.generate("pan", image_url=uuids[0], reference_image_urls=uuids[1:])
    assert result["error_type"] == "invalid_input"
    assert "at most 1 source image" in result["error"]


# -- nits: durations, data: case, local paths through the providers ----------


def test_a_video_model_without_duration_fields_advertises_no_bounds(monkeypatch, getter):
    spec = catalog.ModelSpec(id="fake_nodur", display="No duration", kind="video")
    monkeypatch.setitem(catalog.CLI_VIDEO_MODELS, spec.id, spec)
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    caps = providers.HiggsfieldVideoProvider(
        getter({"auth_mode": "cli", "video_model": "fake_nodur"})
    ).capabilities()
    assert "min_duration" not in caps and "max_duration" not in caps


def test_a_video_model_with_durations_still_advertises_them(getter):
    caps = providers.HiggsfieldVideoProvider(api_settings(getter)).capabilities()
    spec = catalog.catalog("api", "video")[catalog.API_DEFAULT_VIDEO]
    assert spec.durations
    assert (caps["min_duration"], caps["max_duration"]) == (min(spec.durations), max(spec.durations))


def test_uppercase_data_uri_is_uploaded_on_the_api_route(monkeypatch, getter):
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"upload_url": "https://put/x", "public_url": "https://cdn/s.png"}),
            FakeResponse(200),
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(200, {"status": "completed", "images": [{"url": "https://cdn/o.png"}]}),
        ],
    )
    provider = providers.HiggsfieldImageProvider(
        api_settings(getter, image_model="xai/grok-imagine-image-2.0")
    )
    result = provider.generate("edit", image_url="DATA:image/png;base64,cG5n")
    assert result["success"] is True, result
    submit = [c for c in session.calls if c["method"] == "POST"][-1]
    assert submit["json"]["image_urls"] == ["https://cdn/s.png"]


def test_uppercase_data_uri_is_staged_on_the_cli_route(tmp_path):
    import json

    from fakes import FakeCompleted
    from test_cli_runner import Recorder, make_cli

    recorder = Recorder(FakeCompleted(0, json.dumps({"status": "completed"})))
    make_cli(recorder, temp_dir=str(tmp_path)).generate(
        catalog.CLI_IMAGE_MODELS["nano_banana_2"],
        prompt="x", aspect_ratio="1:1", image_url="Data:image/png;base64,cG5n",
    )
    argv = recorder.calls[0][0]
    staged = argv[argv.index("--image") + 1]
    assert staged.endswith(".png") and not staged.lower().startswith("data:")


def _cli_provider(monkeypatch, getter, model="nano_banana_2"):
    """A CLI-route image provider whose spawns are recorded, never run."""
    import json

    from fakes import FakeCompleted
    from test_cli_runner import Recorder

    recorder = Recorder(
        FakeCompleted(0, json.dumps({"status": "completed", "images": [{"url": "https://cdn/o.png"}]}))
    )
    real = PLUGIN.cli_runner.HiggsfieldCLI
    monkeypatch.setattr(
        providers, "HiggsfieldCLI", lambda binary, timeout_s=1200: real(binary, runner=recorder)
    )
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    monkeypatch.setattr(providers, "save_url_image", lambda url, prefix="image", **_: "/cache/o.png")
    provider = providers.HiggsfieldImageProvider(getter({"auth_mode": "cli", "image_model": model}))
    return provider, recorder


def test_cli_timeout_s_bounds_the_cli_wait_and_the_subprocess(monkeypatch, getter):
    """The configured cli_timeout_s is what the CLI run is bounded by (docs: hard limit)."""
    import json

    from fakes import FakeCompleted
    from test_cli_runner import Recorder

    recorder = Recorder(
        FakeCompleted(0, json.dumps({"status": "completed", "images": [{"url": "https://cdn/o.png"}]}))
    )
    real = PLUGIN.cli_runner.HiggsfieldCLI
    monkeypatch.setattr(
        providers, "HiggsfieldCLI", lambda binary, timeout_s: real(binary, timeout_s=timeout_s, runner=recorder)
    )
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    monkeypatch.setattr(providers, "save_url_image", lambda url, prefix="image", **_: "/cache/o.png")
    provider = providers.HiggsfieldImageProvider(getter({"auth_mode": "cli", "cli_timeout_s": 90}))
    assert provider.generate("a cat", aspect_ratio="square")["success"] is True
    argv, kwargs = recorder.calls[0]
    assert argv[argv.index("--wait-timeout") + 1] == "90s"
    assert kwargs["timeout"] == 120.0


def _png(path):
    from test_cli_runner import PNG

    path.write_bytes(PNG)
    return path


@pytest.fixture
def blocked_symlink(tmp_path):
    """``innocent.png`` -> a project ``.env`` (a denied read in Hermes' file_safety)."""
    secret = tmp_path / ".env"
    secret.write_text("NOT_A_REAL_SECRET=1\n")
    link = tmp_path / "innocent.png"
    link.symlink_to(secret)
    return link


def test_a_symlink_to_a_denied_file_is_refused_on_the_cli_route(monkeypatch, getter, blocked_symlink):
    provider, recorder = _cli_provider(monkeypatch, getter)
    result = provider.generate("x", image_url=str(blocked_symlink))
    assert result["error_type"] == "invalid_input"
    assert "Cannot use that reference image" in result["error"]
    assert recorder.calls == []


def test_a_symlink_to_a_denied_file_is_refused_on_the_api_route(monkeypatch, getter, blocked_symlink):
    session = patch_api(monkeypatch, [])
    provider = providers.HiggsfieldImageProvider(
        api_settings(getter, image_model="xai/grok-imagine-image-2.0")
    )
    result = provider.generate("x", image_url=str(blocked_symlink))
    assert result["error_type"] == "invalid_input"
    assert "Cannot use that reference image" in result["error"]
    assert session.calls == [] and session.puts == []


@pytest.mark.parametrize("name", ["pic.png", "ünïcødé 图 片.png"])
def test_tilde_and_unicode_paths_reach_the_cli_absolute_and_resolved(monkeypatch, getter, tmp_path, name):
    home = tmp_path / "home"
    home.mkdir()
    real = _png(home / name)
    link = home / f"link-{name}"
    link.symlink_to(real)
    monkeypatch.setenv("HOME", str(home))
    provider, recorder = _cli_provider(monkeypatch, getter)
    result = provider.generate("x", image_url=f"~/link-{name}")
    assert result["success"] is True, result
    argv = recorder.calls[0][0]
    assert argv[argv.index("--image") + 1] == str(real.resolve())


@pytest.mark.parametrize("name", ["pic.png", "ünïcødé 图 片.png"])
def test_tilde_and_unicode_paths_are_uploaded_on_the_api_route(monkeypatch, getter, tmp_path, name):
    home = tmp_path / "home"
    home.mkdir()
    _png(home / name)
    monkeypatch.setenv("HOME", str(home))
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"upload_url": "https://put/x", "public_url": "https://cdn/s.png"}),
            FakeResponse(200),
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(200, {"status": "completed", "images": [{"url": "https://cdn/o.png"}]}),
        ],
    )
    provider = providers.HiggsfieldImageProvider(
        api_settings(getter, image_model="xai/grok-imagine-image-2.0")
    )
    result = provider.generate("x", image_url=f"~/{name}")
    assert result["success"] is True, result
    assert len(session.puts) == 1


def test_the_cli_route_never_applies_max_cost_usd(monkeypatch, getter):
    """max_cost_usd is an API-route cap: no estimate, no `generate cost`, no refusal."""
    _, recorder = _cli_provider(monkeypatch, getter)
    provider = providers.HiggsfieldImageProvider(
        getter({"auth_mode": "cli", "image_model": "nano_banana_2", "max_cost_usd": 0.01})
    )
    result = provider.generate("x")
    assert result["success"] is True, result
    assert len(recorder.calls) == 1
    assert recorder.calls[0][0][1:3] == ["generate", "create"]


@pytest.mark.parametrize("field", ["cost", "price", "cost_usd", "credits"])
def test_the_cli_route_never_reports_credits_as_cost_usd(monkeypatch, getter, field):
    """CLI JSON prices in plan credits; extra must carry no ``cost_usd`` (review #2 SF6)."""
    import json

    from fakes import FakeCompleted

    provider, recorder = _cli_provider(monkeypatch, getter)
    recorder.result = FakeCompleted(
        0,
        json.dumps(
            {"status": "completed", "id": "job-1", field: 4.48,
             "images": [{"url": "https://cdn/o.png"}]}
        ),
    )
    result = provider.generate("x")
    assert result["success"] is True, result
    assert result["route"] == "cli"
    assert result["job_id"] == "job-1"
    assert "cost_usd" not in result


def test_the_api_route_still_reports_cost_usd(monkeypatch, getter):
    patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(200, {"status": "completed", "images": [{"url": "https://cdn/o.png"}], "cost": 0.094}),
        ],
    )
    result = providers.HiggsfieldImageProvider(api_settings(getter)).generate("x")
    assert result["success"] is True, result
    assert result["cost_usd"] == 0.094
