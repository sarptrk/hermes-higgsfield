"""Final-review round 1: S1 (audio switch), S2 (auto reason), S5 (cap before spawn), N1.

Every test here is written against the reviewed behaviour, so each one fails on
the reviewed commit and passes once the fix lands. No network, no subprocess: the
transport is ``FakeSession`` and discovery is a counting in-process CLI.
"""

from __future__ import annotations

import json
import stat
import time
from pathlib import Path

import pytest
from _bootstrap import PLUGIN
from fakes import FakeResponse, FakeSession

providers = PLUGIN.providers
api_mod = PLUGIN.api_client
catalog = PLUGIN.catalog
settings_mod = PLUGIN.settings
discovery = PLUGIN.discovery
errors = PLUGIN.errors

AUDIO_KEYS = frozenset({"sound", "generate_audio"})

#: Every API video model that documents an audio switch, so sends audio by
#: default: the 12 the review found unflagged (S1 probe3) plus Wan 3.0.
AUDIO_ON_API_VIDEO = {
    "alibaba/wan-3.0/text-to-video",
    "alibaba/wan-3.0/image-to-video",
    "kling-video/v3.0/std/text-to-video",
    "kling-video/v3.0/std/image-to-video",
    "kling-video/v3.0/pro/text-to-video",
    "kling-video/v3.0/pro/image-to-video",
    "bytedance/seedance-2.5/text-to-video",
    "bytedance/seedance-2.5/image-to-video",
    "bytedance/seedance-2.0/text-to-video",
    "bytedance/seedance-2.0/image-to-video",
    "pixverse/v6/text-to-video",
    "pixverse/v6/image-to-video",
    "lightricks/ltx-2.5/text-to-video/fast",
    "lightricks/ltx-2.5/image-to-video/fast",
}

FIXTURES = Path(__file__).resolve().parent / "fixtures"
LIST = json.loads((FIXTURES / "cli_model_list.json").read_text(encoding="utf-8"))
SCHEMAS = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in sorted((FIXTURES / "cli_models").glob("*.json"))
}
CURATED_CLI = {*catalog.CLI_IMAGE_MODELS, *catalog.CLI_VIDEO_MODELS}


# -- helpers -----------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def patch_api(monkeypatch, script):
    session = FakeSession(script)
    session.built = 0
    clock = Clock()

    def factory(api_key, **kwargs):
        session.built += 1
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


def submit_ok():
    return FakeResponse(200, {"request_id": "r1", "status_url": "https://api/status"})


def image_job():
    return FakeResponse(200, {"status": "completed", "images": [{"url": "https://cdn/out.png"}]})


def video_job():
    return FakeResponse(200, {"status": "completed", "video": {"url": "https://cdn/out.mp4"}})


def discovered_id(kind: str) -> str:
    """An advertised CLI model of ``kind`` that the curated catalog does not hold."""
    for entry in LIST:
        model_id = str(entry.get("job_type") or "")
        if (
            str(entry.get("type") or "") == kind
            and model_id not in CURATED_CLI
            and model_id in SCHEMAS
        ):
            return model_id
    raise AssertionError(f"no discovered {kind} model in the fixtures")


class CountingCLI:
    """Discovery stand-in that records every spawn instead of running the binary."""

    def __init__(self) -> None:
        self.spawns: list[str] = []

    def list_models(self, **kwargs):
        self.spawns.append("list")
        raise errors.HiggsfieldError("tests never spawn", "missing_dependency")

    def version(self, **kwargs):
        self.spawns.append("version")
        return "1.2.2"

    def model_schema(self, model_id, **kwargs):
        self.spawns.append(model_id)
        return SCHEMAS[model_id]


def seed_cache(*, schemas: dict | None = None) -> None:
    """A fresh cache listing every fixture model, with no schemas read yet."""
    path = discovery.cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "fetched_at": time.time(),
                "cli_version": "1.2.2",
                "models": LIST,
                "schemas": dict(schemas or {}),
            }
        ),
        encoding="utf-8",
    )


def fake_binary(tmp_path) -> Path:
    binary = tmp_path / "higgsfield"
    binary.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    return binary


# -- S1: a documented audio switch makes a model audio-capable ----------------


def test_s1_every_api_video_model_with_an_audio_switch_is_audio_capable():
    flagged = {
        spec.id
        for spec in catalog.API_VIDEO_MODELS.values()
        if AUDIO_KEYS & set(spec.params)
    }
    assert flagged == AUDIO_ON_API_VIDEO
    for spec in catalog.API_VIDEO_MODELS.values():
        has_switch = bool(AUDIO_KEYS & set(spec.params))
        assert spec.supports_audio is has_switch, spec.id


@pytest.mark.parametrize("audio,expected", [(True, True), (False, False)])
def test_s1_seedance_audio_reaches_generate_audio(monkeypatch, getter, audio, expected):
    session = patch_api(monkeypatch, [submit_ok(), video_job()])
    provider = providers.HiggsfieldVideoProvider(api_settings(getter))
    result = provider.generate(
        "waves",
        model="bytedance/seedance-2.5/text-to-video",
        aspect_ratio="16:9",
        audio=audio,
    )
    assert result["success"] is True, result
    assert session.calls[0]["json"]["generate_audio"] is expected


@pytest.mark.parametrize("audio,expected", [(True, "on"), (False, "off")])
def test_s1_kling_v3_audio_maps_onto_sound(monkeypatch, getter, audio, expected):
    session = patch_api(monkeypatch, [submit_ok(), video_job()])
    provider = providers.HiggsfieldVideoProvider(api_settings(getter))
    result = provider.generate(
        "waves",
        model="kling-video/v3.0/pro/text-to-video",
        aspect_ratio="16:9",
        audio=audio,
    )
    assert result["success"] is True, result
    payload = session.calls[0]["json"]
    assert payload["sound"] == expected
    # Never send a field the model does not take: Kling's switch is ``sound``.
    assert "generate_audio" not in payload


def test_s1_audio_none_leaves_the_kling_sound_switch_alone(monkeypatch, getter):
    session = patch_api(monkeypatch, [submit_ok(), video_job()])
    provider = providers.HiggsfieldVideoProvider(api_settings(getter))
    result = provider.generate(
        "waves", model="kling-video/v3.0/pro/text-to-video", aspect_ratio="16:9"
    )
    assert result["success"] is True, result
    assert session.calls[0]["json"]["sound"] == "on"  # the catalog default


@pytest.mark.parametrize(
    "model",
    [
        "pixverse/v6/text-to-video",
        "lightricks/ltx-2.5/text-to-video/fast",
        "bytedance/seedance-2.0/text-to-video",
    ],
)
def test_s1_more_audio_on_models_accept_audio_true(monkeypatch, getter, model):
    session = patch_api(monkeypatch, [submit_ok(), video_job()])
    provider = providers.HiggsfieldVideoProvider(api_settings(getter))
    result = provider.generate("waves", model=model, aspect_ratio="16:9", audio=True)
    assert result["success"] is True, result
    assert session.calls[0]["json"]["generate_audio"] is True


def test_s1_a_truly_silent_model_still_refuses_audio(monkeypatch, getter):
    session = patch_api(monkeypatch, [])
    provider = providers.HiggsfieldVideoProvider(api_settings(getter))
    result = provider.generate(
        "waves",
        model="kling-video/v3.0-turbo/text-to-video",
        aspect_ratio="16:9",
        audio=True,
    )
    assert result["success"] is False
    assert result["error_type"] == "invalid_input"
    assert session.calls == [] and session.built == 0


# -- S2 / A10: an auto pick carries its reason --------------------------------


def test_s2_image_auto_carries_auto_reason(monkeypatch, getter):
    patch_api(monkeypatch, [submit_ok(), image_job()])
    provider = providers.HiggsfieldImageProvider(api_settings(getter, image_model="auto"))
    result = provider.generate("a poster", "landscape")
    assert result["success"] is True, result
    reason = result.get("auto_reason")
    assert isinstance(reason, str) and reason, result
    assert result["model"] in reason
    assert "cheapest" in reason


def test_s2_video_auto_carries_auto_reason(monkeypatch, getter):
    patch_api(monkeypatch, [submit_ok(), video_job()])
    provider = providers.HiggsfieldVideoProvider(api_settings(getter, video_model="auto"))
    result = provider.generate("waves", aspect_ratio="16:9")
    assert result["success"] is True, result
    reason = result.get("auto_reason")
    assert isinstance(reason, str) and reason, result
    assert result["model"] in reason


def test_s2_a_pinned_model_carries_no_auto_reason(monkeypatch, getter):
    patch_api(monkeypatch, [submit_ok(), image_job()])
    provider = providers.HiggsfieldImageProvider(
        api_settings(getter, image_model="higgsfield-ai/soul/standard")
    )
    result = provider.generate("a poster", "landscape")
    assert result["success"] is True, result
    assert "auto_reason" not in result


# -- S5 / D-CAP-2: the cap refuses before discovery spawns --------------------


@pytest.mark.parametrize("kind", ["image", "video"])
@pytest.mark.parametrize("cap_key,bad", [("max_cost_usd", "ten"), ("max_credits", True)])
def test_s5_a_broken_cap_refuses_before_any_discovery_spawn(
    monkeypatch, tmp_path, getter, kind, cap_key, bad
):
    seed_cache()
    cli = CountingCLI()
    monkeypatch.setattr(discovery, "cli_for", lambda settings: cli)
    settings = getter(
        {
            "auth_mode": "cli",
            "cli_path": str(fake_binary(tmp_path)),
            cap_key: bad,
        }
    )
    provider = (
        providers.HiggsfieldImageProvider(settings)
        if kind == "image"
        else providers.HiggsfieldVideoProvider(settings)
    )
    model_id = discovered_id(kind)
    result = provider.generate("a poster" if kind == "image" else "waves", model=model_id)

    assert result["success"] is False, result
    assert result["error_type"] == "cost_limit"
    assert result["error"].startswith("Refusing to generate:")
    assert cli.spawns == []


# -- N1: ``_cli`` calls the shared helper --------------------------------------


@pytest.mark.parametrize("kind", ["image", "video"])
def test_n1_cli_refusal_goes_through_the_shared_helper(monkeypatch, getter, kind):
    provider = (
        providers.HiggsfieldImageProvider(getter({"auth_mode": "cli", "max_credits": "lots"}))
        if kind == "image"
        else providers.HiggsfieldVideoProvider(
            getter({"auth_mode": "cli", "max_credits": "lots"})
        )
    )
    calls: list[object] = []
    real = providers._refuse_unreadable_cap

    def spy(settings):
        calls.append(settings)
        return real(settings)

    monkeypatch.setattr(providers, "_refuse_unreadable_cap", spy)
    default_id = catalog.CLI_DEFAULT_IMAGE if kind == "image" else catalog.CLI_DEFAULT_VIDEO
    spec = catalog.catalog("cli", kind)[default_id]
    settings = settings_mod.Settings.load(provider._get)
    with pytest.raises(errors.HiggsfieldError):
        if kind == "image":
            provider._cli(settings, spec, "a poster", "1:1", None, [])
        else:
            provider._cli(
                settings,
                spec,
                {
                    "prompt": "waves",
                    "aspect_ratio": "16:9",
                    "resolution": None,
                    "duration": None,
                    "negative_prompt": None,
                    "audio": None,
                    "seed": None,
                    "image_url": None,
                    "reference_image_urls": None,
                },
            )
    assert calls, "_cli must call _refuse_unreadable_cap, not copy its body"
