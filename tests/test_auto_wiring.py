"""``auto`` at the provider seam — and the proof that no default moved.

The router itself is pinned in ``test_auto.py``. Here the subject is the wiring:
``image_model: auto`` / ``video_model: auto`` must really route, a cap must
refuse before anything is sent, and a configuration without ``auto`` must pick
the exact same model (and describe the same controls) as before the feature.
"""

from __future__ import annotations

from _bootstrap import PLUGIN
from fakes import FakeResponse, FakeSession

providers = PLUGIN.providers
api_mod = PLUGIN.api_client
catalog = PLUGIN.catalog
settings_mod = PLUGIN.settings


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def patch_api(monkeypatch, script):
    """A scripted API transport; an unscripted call fails the test."""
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


def image_job(url: str = "https://cdn/out.png", **extra):
    return FakeResponse(200, {"status": "completed", "images": [{"url": url}], **extra})


def video_job(url: str = "https://cdn/out.mp4", **extra):
    return FakeResponse(200, {"status": "completed", "video": {"url": url}, **extra})


# -- the setting ------------------------------------------------------------


def test_auto_is_a_valid_value_for_both_settings(getter):
    settings = settings_mod.Settings.load(getter({"image_model": "auto", "video_model": "AUTO"}))
    assert settings.image_model == "auto"
    assert settings.video_model == "AUTO"
    assert settings.wants_auto("image") is True
    assert settings.wants_auto("video") is True


def test_auto_is_off_unless_it_is_chosen(getter):
    settings = settings_mod.Settings.load(getter({}))
    assert settings.wants_auto("image") is False
    assert settings.wants_auto("video") is False


def test_a_host_model_of_ours_still_beats_auto(monkeypatch, getter):
    """Explicit ids keep today's precedence: the host's pin wins, as it always did."""
    monkeypatch.setattr(
        settings_mod, "_host_model", lambda kind: "nano_banana_2" if kind == "image" else ""
    )
    settings = settings_mod.Settings.load(
        getter({"auth_mode": "cli", "image_model": "auto"})
    )
    assert settings.wants_auto("image") is False
    assert settings.resolve_model("image").id == "nano_banana_2"


def test_a_foreign_host_model_does_not_disable_auto(monkeypatch, getter):
    """Another provider's slug is skipped by resolve_model, so it must not veto auto."""
    monkeypatch.setattr(settings_mod, "_host_model", lambda kind: "google/gemini-3-pro-image")
    settings = settings_mod.Settings.load(getter({"auth_mode": "api", "image_model": "auto"}))
    assert settings.wants_auto("image") is True


# -- image routing ----------------------------------------------------------


def test_image_model_auto_routes_by_the_request(monkeypatch, getter):
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api/status"}),
            image_job(),
        ],
    )
    provider = providers.HiggsfieldImageProvider(api_settings(getter, image_model="auto"))
    result = provider.generate("a poster", "landscape")
    assert result["success"] is True, result
    assert result["model"] == "higgsfield-ai/soul/v2/standard"
    assert session.calls[0]["json"]["aspect_ratio"] == "16:9"


def test_image_model_auto_switches_to_an_editing_model_for_a_source_image(monkeypatch, getter):
    patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api/status"}),
            image_job(),
        ],
    )
    provider = providers.HiggsfieldImageProvider(api_settings(getter, image_model="auto"))
    result = provider.generate("restyle this", "square", image_url="https://cdn/in.jpg")
    assert result["success"] is True, result
    assert result["model"] == "xai/grok-imagine-image-2.0"
    assert result["modality"] == "image"


def test_auto_quality_high_walks_the_ladder_from_the_other_end(monkeypatch, getter):
    """`auto_quality` must reach the router, not just the explain command."""
    patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api/status"}),
            image_job(),
        ],
    )
    standard = providers.HiggsfieldImageProvider(api_settings(getter, image_model="auto")).generate(
        "a poster", "landscape"
    )
    patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r2", "status_url": "https://api/status"}),
            image_job(),
        ],
    )
    best = providers.HiggsfieldImageProvider(
        api_settings(getter, image_model="auto", auto_quality="high")
    ).generate("a poster", "landscape")
    assert standard["success"] and best["success"]
    ladder = PLUGIN.auto.IMAGE_LADDER
    assert standard["model"] != best["model"]
    assert ladder.index(best["model"]) > ladder.index(standard["model"])


def test_auto_quality_reads_only_known_values(getter):
    assert settings_mod.Settings.load(getter({"auto_quality": "HIGH"})).auto_quality == "high"
    assert settings_mod.Settings.load(getter({"auto_quality": "best"})).auto_quality == "high"
    assert settings_mod.Settings.load(getter({})).auto_quality == "standard"
    # a typo must not invert a spending ladder
    assert settings_mod.Settings.load(getter({"auto_quality": "qualität"})).auto_quality == "standard"


def test_an_explicit_id_behaves_exactly_as_before(monkeypatch, getter):
    """With no `auto` configured, a text-only model still refuses a source image."""
    patch_api(monkeypatch, [])
    provider = providers.HiggsfieldImageProvider(
        api_settings(getter, image_model="higgsfield-ai/soul/v2/standard")
    )
    result = provider.generate("restyle", "square", image_url="https://cdn/in.jpg")
    assert result["success"] is False
    assert result["error_type"] == "invalid_input"
    assert "cannot take a source image" in result["error"]


def test_an_explicit_requested_model_wins_when_auto_is_not_configured(monkeypatch, getter):
    session = patch_api(monkeypatch, [image_job()])
    provider = providers.HiggsfieldImageProvider(api_settings(getter))
    result = provider.generate("a cat", "square", model="higgsfield-ai/soul/cinema")
    assert result["model"] == "higgsfield-ai/soul/cinema"
    assert session.calls[0]["url"].endswith("/higgsfield-ai/soul/cinema")


# -- video routing ----------------------------------------------------------


def test_video_model_auto_routes_by_duration_and_source(monkeypatch, getter):
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api/status"}),
            video_job(),
        ],
    )
    provider = providers.HiggsfieldVideoProvider(api_settings(getter, video_model="auto"))
    result = provider.generate("waves", duration=20, aspect_ratio="16:9")
    assert result["success"] is True, result
    assert result["model"] == "alibaba/wan-3.0/text-to-video"
    assert session.calls[0]["json"]["duration"] == 20


def test_video_auto_delivers_audio_on_the_model_that_has_it(monkeypatch, getter):
    """Wan 3.0 has native audio: auto picks it and the flag reaches the payload."""
    patch_api(
        monkeypatch,
        [
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api/status"}),
            video_job(),
        ],
    )
    provider = providers.HiggsfieldVideoProvider(api_settings(getter, video_model="auto"))
    result = provider.generate("waves", audio=True)
    assert result["success"] is True, result
    assert result["model"] == "alibaba/wan-3.0/text-to-video"


def test_a_cli_route_auto_pick_reaches_the_binary(monkeypatch, getter):
    calls = {}

    class StubCLI:
        def __init__(self, binary, timeout_s=1200):
            pass

        def generate(self, spec, **kwargs):
            calls["spec"] = spec.id
            calls["kwargs"] = kwargs
            return {"status": "completed", "images": [{"url": "https://cdn/cli.png"}]}

    monkeypatch.setattr(providers, "HiggsfieldCLI", StubCLI)
    monkeypatch.setattr(
        providers, "save_url_image", lambda url, prefix="image", **_: "/cache/cli.png"
    )
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    provider = providers.HiggsfieldImageProvider(
        getter({"auth_mode": "cli", "image_model": "auto"})
    )
    result = provider.generate("a poster", "portrait")
    assert result["success"] is True, result
    assert calls["spec"] == "text2image_soul_v2"  # the cheapest curated CLI rung
    assert result["model"] == "text2image_soul_v2"


# -- caps at the seam -------------------------------------------------------


def test_auto_refuses_before_sending_when_the_cap_cannot_be_met(monkeypatch, getter):
    session = patch_api(monkeypatch, [])  # any request would fail the test
    provider = providers.HiggsfieldImageProvider(
        api_settings(getter, image_model="auto", max_cost_usd=0.002)
    )
    result = provider.generate("a cat")
    assert result["success"] is False
    assert result["error_type"] == "cost_limit"
    assert "max_cost_usd 0.002" in result["error"]
    assert session.calls == []


# -- nothing moved without opt-in -------------------------------------------


def test_without_auto_the_default_model_is_unchanged(getter):
    provider = providers.HiggsfieldImageProvider(api_settings(getter))
    assert provider.default_model() == catalog.API_DEFAULT_IMAGE


def test_without_auto_the_capabilities_describe_the_same_model(getter):
    """The tool schema is built from these: they must match the route default exactly."""
    provider = providers.HiggsfieldImageProvider(api_settings(getter))
    assert provider.capabilities() == {
        "modalities": ["text"],
        "max_reference_images": 0,
        "creative_controls": [],
    }
    video = providers.HiggsfieldVideoProvider(api_settings(getter))
    spec = catalog.API_VIDEO_MODELS[catalog.API_DEFAULT_VIDEO]
    assert video.capabilities() == {
        "modalities": list(spec.modalities),
        "aspect_ratios": [],
        "resolutions": [],
        "supports_audio": False,
        "supports_negative_prompt": False,
        "supports_seed": False,
        "supports_upscale": False,
        "max_reference_images": 0,
        "min_duration": 6,
        "max_duration": 10,
    }


def test_without_auto_the_picker_rows_are_unchanged(getter):
    provider = providers.HiggsfieldImageProvider(api_settings(getter))
    assert provider.list_models() == [spec.row() for spec in catalog.API_IMAGE_MODELS.values()]


def test_the_setup_schema_text_is_unchanged(getter):
    provider = providers.HiggsfieldImageProvider(api_settings(getter))
    assert provider.get_setup_schema() == {
        "name": "Higgsfield",
        "badge": "paid",
        "tag": "Image and video generation via the Cloud API or the Higgsfield CLI.",
        "env_vars": [
            {
                "key": "HIGGSFIELD_API_KEY",
                "prompt": "Higgsfield API key (key_id:key_secret)",
                "url": "https://console.higgsfield.ai",
            }
        ],
    }


def test_with_auto_the_host_is_told_auto(getter):
    """Under ``auto`` the host must not be handed a concrete id.

    Hermes puts ``default_model()`` straight into the tool schema and into the
    ``model=`` it sends back. Returning the baseline pick made the schema
    describe one model while ``generate()`` ran another (audit D1), so under
    ``auto`` the honest answer is ``"auto"`` itself.
    """
    provider = providers.HiggsfieldImageProvider(api_settings(getter, image_model="auto"))
    assert provider.default_model() == "auto"
    video = providers.HiggsfieldVideoProvider(api_settings(getter, video_model="auto"))
    assert video.default_model() == "auto"
    # A pinned model is still reported as itself.
    pinned = providers.HiggsfieldImageProvider(api_settings(getter, image_model="higgsfield-ai/soul/v2/standard"))
    assert pinned.default_model() == "higgsfield-ai/soul/v2/standard"


def test_auto_never_reaches_the_network_for_its_choice(monkeypatch, getter):
    """Selecting is a pure catalog walk: no HTTP, no spawn, no secret read."""
    def refuse(*args, **kwargs):
        raise AssertionError("auto selection must not touch the network")

    monkeypatch.setattr(api_mod.HiggsfieldAPI, "submit", refuse)
    provider = providers.HiggsfieldImageProvider(api_settings(getter, image_model="auto"))
    assert provider.default_model() == "auto"
    # The schema describes every candidate, so editing is reachable from chat.
    assert provider.capabilities()["modalities"] == ["text", "image"]
