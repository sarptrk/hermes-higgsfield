"""The expanded API catalog checked against Higgsfield's per-model docs.

``tests/fixtures/api_models.json`` is trimmed from the full docs extraction
(``hf-api-candidates.json``, parsed from the per-model pages of
``https://docs.higgsfield.ai/llms-full.txt`` on 2026-11-27): field names, enums,
required markers, defaults and bounds are verbatim from each page's Complete
JSON schema, cross-checked against its prose Input schema.

Every payload here is built through the real provider with a recording client,
so what is asserted is what ``POST /<model path>`` would receive. Nothing
touches the network.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _bootstrap import PLUGIN
from fakes import FakeResponse
from test_api_contract import DOCUMENTED, api_settings, patch_api

catalog = PLUGIN.catalog
providers = PLUGIN.providers

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "api_models.json").read_text(encoding="utf-8")
)
RECORDS: dict[str, dict] = FIXTURE["records"]
PATHS = sorted(RECORDS)
NEW_IDS = {path.lstrip("/") for path in PATHS}

PROMPT = "a lighthouse at dusk, long exposure"
SOURCE = "https://cdn.example.com/hermes-source.png"
RECEIPT = {
    "request_id": "r1",
    "status_url": "https://api.higgsfield.ai/requests/r1/status",
}
OLD_IDS = set(DOCUMENTED)


def _done(kind: str) -> FakeResponse:
    if kind == "image":
        return FakeResponse(200, {"status": "completed", "images": [{"url": "https://cdn/o.png"}]})
    return FakeResponse(200, {"status": "completed", "video": {"url": "https://cdn/o.mp4"}})


def _catalog_entry(path: str):
    kind = "video" if RECORDS[path]["kind"] == "video" else "image"
    return catalog.catalog("api", kind)[path.lstrip("/")]


def _recorded_payload(monkeypatch, getter, path: str, **kwargs):
    """Run one generation through the provider and return the submitted payload.

    ``source`` adds the fixture's image URL; every other keyword goes to
    ``generate()`` (``aspect_ratio``, ``resolution``, ``duration``).
    """
    record = RECORDS[path]
    kind = record["kind"]
    source = kwargs.pop("source", False)
    session = patch_api(monkeypatch, [FakeResponse(200, RECEIPT), _done(kind)])
    setting = "image_model" if kind == "image" else "video_model"
    settings = api_settings(getter, **{setting: path.lstrip("/")})
    if kind == "image":
        provider = providers.HiggsfieldImageProvider(settings)
        result = provider.generate(
            PROMPT,
            kwargs.pop("aspect_ratio", "landscape"),
            image_url=SOURCE if source else None,
            **kwargs,
        )
    else:
        provider = providers.HiggsfieldVideoProvider(settings)
        result = provider.generate(
            PROMPT,
            model=path.lstrip("/"),
            image_url=SOURCE if source else None,
            **kwargs,
        )
    assert result["success"] is True, result
    assert len(session.calls) == 2  # submit, poll: no estimate without a cap
    assert session.calls[0]["url"].endswith("/" + path.lstrip("/"))
    return session.calls[0]["json"]


def _wants_source(path: str) -> bool:
    return "image" in _catalog_entry(path).modalities


# -- catalog against the docs ---------------------------------------------------


def test_the_catalog_is_exactly_the_old_table_plus_the_new_fixture():
    assert set(catalog.API_IMAGE_MODELS) | set(catalog.API_VIDEO_MODELS) == OLD_IDS | NEW_IDS
    assert not (OLD_IDS & NEW_IDS)


@pytest.mark.parametrize("path", PATHS)
def test_new_spec_matches_the_documented_kind_and_modalities(path):
    record, spec = RECORDS[path], _catalog_entry(path)
    assert spec.kind == record["kind"]
    expected = {"image"} if record["input_mode"] == "image-to-video" else {"text"}
    assert set(spec.modalities) == expected
    assert spec.max_reference_images == (1 if "image" in spec.modalities else 0)


@pytest.mark.parametrize("path", PATHS)
def test_new_spec_enums_and_bounds_are_documented(path):
    record, spec = RECORDS[path], _catalog_entry(path)
    fields, aspects = record["fields"], record["aspect_ratios"]
    resolutions, durations = record["resolutions"], record["durations"]
    if aspects:
        assert "aspect_ratio" in fields
        assert set(spec.aspect_ratios) <= set(aspects["allowed_values"])
    else:
        assert spec.aspect_ratios == ()
    if resolutions:
        assert "resolution" in fields
        assert set(spec.resolutions) <= set(resolutions["allowed_values"])
        assert spec.default_resolution == resolutions["default"]
    else:
        assert spec.resolutions == ()
    if durations:
        if durations["allowed_values"]:
            assert "duration" in fields
            assert set(spec.durations) == set(durations["allowed_values"])
        else:
            assert spec.durations == ()
            assert (spec.min_duration, spec.max_duration) == (
                durations["min"],
                durations["max"],
            )
        assert spec.default_duration == durations["default"]


# -- payloads through the real provider ----------------------------------------


@pytest.mark.parametrize("path", PATHS)
def test_payload_uses_only_documented_fields_and_values(monkeypatch, getter, path):
    record = RECORDS[path]
    payload = _recorded_payload(monkeypatch, getter, path, source=_wants_source(path))
    fields = record["fields"]
    assert set(payload) <= set(fields), f"undocumented field(s): {set(payload) - set(fields)}"
    # Every required field is present: prompt everywhere, image_url for i2v,
    # duration for LTX 2.5 (whose schema marks it required).
    assert set(record["required"]) <= set(payload)
    for name, value in payload.items():
        if "enum" in fields[name]:
            assert value in fields[name]["enum"], (name, value)
        if fields[name].get("type") in ("integer", "number") and name != "duration":
            if "min" in fields[name]:
                assert value >= fields[name]["min"]
            if "max" in fields[name]:
                assert value <= fields[name]["max"]
    if "aspect_ratio" in payload:
        assert payload["aspect_ratio"] in record["aspect_ratios"]["allowed_values"]
    if "resolution" in payload:
        assert payload["resolution"] in record["resolutions"]["allowed_values"]
    if "duration" in payload:
        allowed = record["durations"]["allowed_values"]
        if allowed:
            assert payload["duration"] in allowed
        else:
            assert record["durations"]["min"] <= payload["duration"] <= record["durations"]["max"]
    assert "image_urls" not in payload and "reference_image_urls" not in payload


@pytest.mark.parametrize("path", PATHS)
def test_every_advertised_aspect_resolution_and_duration_is_sendable(monkeypatch, getter, path):
    spec = _catalog_entry(path)
    source = _wants_source(path)
    for aspect in spec.aspect_ratios:
        payload = _recorded_payload(
            monkeypatch, getter, path, source=source, aspect_ratio=aspect
        )
        assert payload["aspect_ratio"] == aspect
    for resolution in spec.resolutions:
        payload = _recorded_payload(monkeypatch, getter, path, source=source, resolution=resolution)
        assert payload["resolution"] == resolution
    if spec.kind == "video":
        for seconds in spec.durations or (spec.min_duration, spec.max_duration):
            payload = _recorded_payload(
                monkeypatch, getter, path, source=source, duration=seconds
            )
            assert payload["duration"] == seconds


@pytest.mark.parametrize("path", [p for p in PATHS if _wants_source(p)])
def test_image_to_video_requires_a_source_and_sends_one_image_url(monkeypatch, getter, path):
    session = patch_api(monkeypatch, [])
    setting = "image_model" if RECORDS[path]["kind"] == "image" else "video_model"
    settings = api_settings(getter, **{setting: path.lstrip("/")})
    provider = (
        providers.HiggsfieldImageProvider(settings)
        if RECORDS[path]["kind"] == "image"
        else providers.HiggsfieldVideoProvider(settings)
    )
    result = provider.generate(PROMPT, model=path.lstrip("/")) if RECORDS[path]["kind"] == "video" else provider.generate(PROMPT)
    assert result["error_type"] == "invalid_input"
    assert session.calls == [] and session.puts == []
    payload = _recorded_payload(monkeypatch, getter, path, source=True)
    assert payload["image_url"] == SOURCE


def test_ltx_duration_is_always_sent_because_its_schema_requires_it(monkeypatch, getter):
    spec = catalog.API_VIDEO_MODELS["lightricks/ltx-2.5/text-to-video/fast"]
    assert spec.clamp_duration(None) == 6
    payload = _recorded_payload(
        monkeypatch, getter, "/lightricks/ltx-2.5/text-to-video/fast"
    )
    assert payload["duration"] == 6
    payload = _recorded_payload(
        monkeypatch, getter, "/lightricks/ltx-2.5/text-to-video/fast", duration=8
    )
    assert payload["duration"] == 8


def test_new_image_models_stay_text_only(monkeypatch, getter):
    for path in PATHS:
        if RECORDS[path]["kind"] != "image":
            continue
        session = patch_api(monkeypatch, [])
        result = providers.HiggsfieldImageProvider(
            api_settings(getter, image_model=path.lstrip("/"))
        ).generate(PROMPT, image_url=SOURCE)
        assert result["error_type"] == "invalid_input", path
        assert session.calls == [], path


def test_new_video_models_accept_a_plain_text_prompt(monkeypatch, getter):
    for path in PATHS:
        if RECORDS[path]["kind"] != "video" or "text" not in _catalog_entry(path).modalities:
            continue
        payload = _recorded_payload(monkeypatch, getter, path)
        assert payload["prompt"] == PROMPT
        assert "image_url" not in payload
