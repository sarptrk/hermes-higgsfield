"""Every CLI-route argv the plugin builds, checked against the live model schemas.

The schemas in ``fixtures/cli_models/`` are ``higgsfield model get <id> --json``
from CLI 1.2.2 (2026-11-27, see the README there). Each case below goes through
the real path, ``Higgsfield{Image,Video}Provider.generate`` on the CLI route, with
only the subprocess replaced by a recorder. The recorded argv is then checked
the way the CLI checks it:

* every flag is a param of the model, or a media flag for one;
* enum membership and the param's type (integer, boolean, string);
* a string param never gets a digit-only value: the CLI parses a flag value
  that looks numeric as a number, so ``--resolution 768`` arrives as ``768``
  and fails "should be string, got number" (live, minimax_hailuo);
* ``duration`` inside the server-side bounds in :data:`DURATION_BOUNDS`;
* every CEL rule in the schema, as a Python predicate in :data:`RULES`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from _bootstrap import PLUGIN
from fakes import FakeCompleted
from test_cli_runner import PNG, Recorder

catalog = PLUGIN.catalog
providers = PLUGIN.providers

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "cli_models"
SCHEMAS: dict[str, dict[str, Any]] = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in sorted(FIXTURES.glob("*.json"))
}
CLI_MODELS = {**catalog.CLI_IMAGE_MODELS, **catalog.CLI_VIDEO_MODELS}

#: Duration bounds the server enforces but ``model get`` does not list (the
#: schema says only ``integer``). Source: ``generate cost`` with duration 1 and
#: 99 per model, CLI 1.2.2, 2026-11-27 ("Input should be greater than or equal
#: to 4" / "less than or equal to 30"). Veo 3.1 and Veo 3.1 Lite answered with
#: their schema enum (4, 6, 8); Minimax Hailuo's enum (6, 10) is in its schema.
DURATION_BOUNDS: dict[str, tuple[int, int]] = {
    "seedance_2_5": (4, 30),
    "seedance_2_0": (4, 15),
    "wan2_7": (2, 15),
    "kling3_0": (3, 15),
    "kling3_0_turbo": (3, 15),
}

#: ``generate create --help``: media flags and their short alias.
MEDIA_FLAGS = {
    "--image": "image_references",
    "--image-references": "image_references",
    "--start-image": "start_image",
    "--end-image": "end_image",
    "--video": "video_references",
    "--video-references": "video_references",
    "--audio": "audio_references",
    "--audio-references": "audio_references",
}
#: The CLI's own flags after the params.
TRAILER = "--wait"
#: What the CLI's flag parser turns into a number.
NUMERIC = re.compile(r"^[+-]?\d+(\.\d+)?$")


def _size(value: Any) -> int:
    """CEL ``size()`` over an unset (``null``) list is 0 here."""
    return len(value or [])


def _images(p: dict[str, Any]) -> int:
    return (
        _size(p["image_references"])
        + (p["start_image"] is not None)
        + (p["end_image"] is not None)
    )


def _media(p: dict[str, Any]) -> int:
    return _images(p) + _size(p.get("video_references")) + _size(p.get("audio_references"))


#: Each schema rule, keyed by the message the CLI prints, as a predicate over the
#: params the argv sets (schema defaults for the rest). True means "passes".
RULES: dict[str, dict[str, Any]] = {
    "minimax_hailuo": {
        "resolution '512' is incompatible with end_image":
            lambda p: p["resolution"] != "512" or p["end_image"] is None,
        "resolution '512' is not supported for 'minimax-2.3' or 'minimax-2.3-fast'":
            lambda p: p["variant"] not in ("minimax-2.3", "minimax-2.3-fast")
            or p["resolution"] != "512",
        "resolution '1080' is not available for 10 second duration":
            lambda p: p["duration"] != 10 or p["resolution"] != "1080",
        "start_image or end_image is required unless variant is 'minimax-2.3'":
            lambda p: p["variant"] == "minimax-2.3"
            or p["start_image"] is not None or p["end_image"] is not None,
        "end_image is not supported for 'minimax-2.3' or 'minimax-2.3-fast'":
            lambda p: p["variant"] not in ("minimax-2.3", "minimax-2.3-fast")
            or p["end_image"] is None,
    },
    "nano_banana_2": {
        "a non-empty prompt or at least one image reference is required":
            lambda p: p["prompt"] != "" or _size(p["image_references"]) > 0,
        "at most 14 image references are allowed":
            lambda p: _size(p["image_references"]) <= 14,
    },
    "seedance_2_0": {
        "at most 9 image references are allowed (counting start_image and end_image)":
            lambda p: _images(p) <= 9,
        "at most 3 video_references are allowed":
            lambda p: _size(p["video_references"]) <= 3,
        "at most 3 audio_references are allowed":
            lambda p: _size(p["audio_references"]) <= 3,
        "at most 12 reference files are allowed in total across images, videos, "
        "and audios (including start_image and end_image)":
            lambda p: _media(p) <= 12,
        "audio_references require at least one image, video, start_image, or end_image":
            lambda p: _size(p["audio_references"]) == 0
            or _images(p) + _size(p["video_references"]) > 0,
        "mode 'fast' supports only 480p/720p; use mode 'std' for 1080p/4k":
            lambda p: p["mode"] != "fast" or p["resolution"] not in ("1080p", "4k"),
    },
    "seedance_2_5": {
        "mode 't2v' does not accept reference media":
            lambda p: p["mode"] != "t2v" or _media(p) == 0,
        "mode 'omni_reference' requires at least one reference media item":
            lambda p: p["mode"] != "omni_reference" or _media(p) > 0,
        "at most 50 reference media items are allowed in total":
            lambda p: _media(p) <= 50,
        "mode 'video_edit' requires exactly one video reference":
            lambda p: p["mode"] != "video_edit" or _size(p["video_references"]) == 1,
        "mode 'video_extension' requires at least one video reference":
            lambda p: p["mode"] != "video_extension" or _size(p["video_references"]) >= 1,
        "'extension_mode' is required for mode 'video_extension'":
            lambda p: p["mode"] != "video_extension" or p["extension_mode"] is not None,
        "'extension_mode' is only allowed for mode 'video_extension'":
            lambda p: p["mode"] == "video_extension" or p["extension_mode"] is None,
        "at most 30 images are allowed (counting start_image and end_image)":
            lambda p: _images(p) <= 30,
        "start_image and end_image are only allowed for mode 'omni_reference'":
            lambda p: p["mode"] == "omni_reference"
            or (p["start_image"] is None and p["end_image"] is None),
        "draft and draft_job_id are mutually exclusive":
            lambda p: not p["draft"] or p["draft_job_id"] is None,
    },
    "seedream_v4_5": {
        "at most 14 image_references are allowed":
            lambda p: _size(p["image_references"]) <= 14,
    },
    "text2image_soul_v2": {
        "at most one image reference is allowed":
            lambda p: _size(p["image_references"]) <= 1,
        "style_id cannot be combined with image_references":
            lambda p: p["style_id"] is None or _size(p["image_references"]) == 0,
    },
    "veo3_1_lite": {
        "duration must be 8 when both start_image and end_image are set":
            lambda p: p["start_image"] is None or p["end_image"] is None
            or p["duration"] == 8,
    },
    "wan2_7": {
        "end_image requires start_image":
            lambda p: p["end_image"] is None or p["start_image"] is not None,
        "at most 1 audio reference is allowed":
            lambda p: _size(p["audio_references"]) <= 1,
    },
}


# -- argv -> params ------------------------------------------------------------


def parse_argv(argv: list[str]) -> tuple[str, list[tuple[str, str, str]]]:
    """``(model id, [(flag, param name, value), ...])`` for one ``generate create``."""
    assert argv[1:3] == ["generate", "create"], argv
    model = argv[3]
    rest = argv[4:]
    end = rest.index(TRAILER)
    assert rest[end:] == ["--wait", "--wait-timeout", rest[end + 2], "--json"], rest[end:]
    pairs = rest[:end]
    assert len(pairs) % 2 == 0, f"odd flag/value list: {pairs}"
    out = []
    for flag, value in zip(pairs[::2], pairs[1::2], strict=True):
        assert flag.startswith("--"), f"value where a flag belongs: {flag!r}"
        name = MEDIA_FLAGS.get(flag) or flag[2:].replace("-", "_")
        out.append((flag, name, value))
    return model, out


def _base_types(declared: str) -> set[str]:
    return {part for part in str(declared).split("|") if part and part != "null"}


def problems(argv: list[str]) -> list[str]:
    """Everything the live CLI would refuse in ``argv`` (empty when it is clean)."""
    model, flags = parse_argv(argv)
    schema = SCHEMAS[model]
    params = {param["name"]: param for param in schema["params"]}
    found: list[str] = []
    values: dict[str, Any] = {name: param.get("default") for name, param in params.items()}
    seen: set[str] = set()
    for flag, name, value in flags:
        param = params.get(name)
        if param is None:
            found.append(f"unknown param {flag} (not in `model get {model}`)")
            continue
        types = _base_types(param["type"])
        media = flag in MEDIA_FLAGS
        if media:
            if not types & {"array", "object"}:
                found.append(f"{flag} is a media flag but {name} is {param['type']}")
            if "array" in types:
                values[name] = [*(values[name] or []), value]
            else:
                if name in seen:
                    found.append(f"{flag} given twice; {name} takes one item")
                values[name] = value
            seen.add(name)
            continue
        if name in seen:
            found.append(f"{flag} given twice")
        seen.add(name)
        if types & {"array", "object"}:
            found.append(f"{flag} needs a media flag, not a plain value")
            continue
        if "integer" in types:
            if not re.fullmatch(r"[+-]?\d+", value):
                found.append(f"{flag} {value!r}: {name} is an integer")
                continue
            values[name] = int(value)
        elif "boolean" in types:
            if value not in ("true", "false"):
                found.append(f"{flag} {value!r}: {name} is a boolean (true/false)")
                continue
            values[name] = value == "true"
        elif "string" in types:
            if NUMERIC.match(value):
                found.append(
                    f"{flag} {value!r}: {name} is a string, but the CLI parses a "
                    "numeric-looking flag value as a number (unsendable)"
                )
                continue
            values[name] = value
        else:
            values[name] = value
        enum = param.get("enum")
        if enum and value not in [str(item) for item in enum]:
            found.append(f"{flag} {value!r} is not one of {enum}")
    for name, param in params.items():
        if param.get("required") and name not in seen:
            found.append(f"required param {name} missing")
    if "duration" in seen and isinstance(values.get("duration"), int):
        bounds = DURATION_BOUNDS.get(model)
        if bounds and not bounds[0] <= values["duration"] <= bounds[1]:
            found.append(f"--duration {values['duration']} outside the server bounds {bounds}")
    if not found:
        rules = RULES.get(model, {})
        for rule in schema.get("rules") or []:
            check = rules.get(rule["message"])
            if check is not None and not check(values):
                found.append(f"rule fails: {rule['message']}")
    return found


# -- the real provider path ------------------------------------------------------


@pytest.fixture
def run(monkeypatch, getter, tmp_path):
    """``run(model_id, **generate_kwargs) -> (result, argv | None)`` on the CLI route."""
    recorder = Recorder(
        FakeCompleted(0, json.dumps({"status": "completed", "results": [{"url": "https://cdn/o"}]}))
    )
    real = PLUGIN.cli_runner.HiggsfieldCLI
    monkeypatch.setattr(
        providers, "HiggsfieldCLI",
        lambda binary, timeout_s=1200: real(binary, runner=recorder, timeout_s=timeout_s),
    )
    monkeypatch.setattr(PLUGIN.settings.shutil, "which", lambda name: "/usr/bin/higgsfield")
    monkeypatch.setattr(providers, "save_url_image", lambda url, **_: "/cache/o.png")
    monkeypatch.setattr(providers, "save_url_video", lambda url, **_: "/cache/o.mp4")

    def go(model_id: str, **kwargs: Any) -> tuple[dict[str, Any], list[str] | None]:
        spec = CLI_MODELS[model_id]
        sources = kwargs.pop("sources", 0)
        if sources:
            files = []
            for index in range(sources):
                path = tmp_path / f"src{index}.png"
                path.write_bytes(PNG)
                files.append(str(path))
            kwargs["image_url"] = files[0]
            if len(files) > 1:
                kwargs["reference_image_urls"] = files[1:]
        before = len(recorder.calls)
        if spec.kind == catalog.IMAGE:
            provider = providers.HiggsfieldImageProvider(
                getter({"auth_mode": "cli", "image_model": model_id})
            )
            result = provider.generate("a red paper boat", model=model_id, **kwargs)
        else:
            provider = providers.HiggsfieldVideoProvider(
                getter({"auth_mode": "cli", "video_model": model_id})
            )
            result = provider.generate("a red paper boat", model=model_id, **kwargs)
        argv = recorder.calls[-1][0] if len(recorder.calls) > before else None
        return result, argv

    return go


#: Hermes' own vocabularies: the image tool's abstract ratios and 1K/2K, the video
#: tool's common ratios/resolutions (sent when a model advertises none).
HERMES_IMAGE_ASPECTS = ("landscape", "square", "portrait")
HERMES_IMAGE_RESOLUTIONS = ("1K", "2K")
HERMES_VIDEO_ASPECTS = ("16:9", "9:16", "1:1", "4:3", "3:4", "21:9")
HERMES_VIDEO_RESOLUTIONS = ("480p", "540p", "720p", "768p", "1080p")


def _video_durations(spec) -> list[int]:
    caps_low = spec.min_duration or (min(spec.durations) if spec.durations else 0)
    caps_high = max([spec.max_duration, *spec.durations, caps_low])
    wanted = {1, 99, *spec.durations}
    if caps_low:
        wanted |= {caps_low, caps_high}
    return sorted(wanted)


def cases() -> list[tuple[str, str, dict[str, Any]]]:
    """(model, label, generate kwargs): representative calls a Hermes agent can make."""
    out: list[tuple[str, str, dict[str, Any]]] = []
    for model_id, spec in CLI_MODELS.items():
        takes_images = "image" in spec.modalities
        out.append((model_id, "default", {}))
        if spec.kind == catalog.IMAGE:
            for aspect in (*HERMES_IMAGE_ASPECTS, *spec.aspect_ratios):
                out.append((model_id, f"aspect={aspect}", {"aspect_ratio": aspect}))
            for res in (*HERMES_IMAGE_RESOLUTIONS, *spec.resolutions):
                out.append((model_id, f"resolution={res}", {"resolution": res}))
        else:
            for aspect in spec.aspect_ratios or HERMES_VIDEO_ASPECTS:
                out.append((model_id, f"aspect={aspect}", {"aspect_ratio": aspect}))
            for res in dict.fromkeys((*HERMES_VIDEO_RESOLUTIONS, *spec.resolutions)):
                out.append((model_id, f"resolution={res}", {"resolution": res}))
            for seconds in _video_durations(spec):
                out.append((model_id, f"duration={seconds}", {"duration": seconds}))
            for audio in (True, False):
                out.append((model_id, f"audio={audio}", {"audio": audio}))
            out.append((model_id, "seed+negative", {"seed": 7, "negative_prompt": "blur"}))
        if takes_images:
            out.append((model_id, "start-image", {"sources": 1}))
            if spec.max_sources > 1:
                out.append((model_id, f"max-sources={spec.max_sources}",
                            {"sources": spec.max_sources}))
            if spec.kind == catalog.VIDEO:
                for seconds in _video_durations(spec):
                    out.append((model_id, f"start-image+duration={seconds}",
                                {"sources": 1, "duration": seconds}))
                out.append((model_id, "start-image+audio", {"sources": 1, "audio": True}))
    return out


CASES = cases()


def test_every_cli_catalog_model_has_a_recorded_schema():
    assert set(CLI_MODELS) <= set(SCHEMAS)


def test_the_recorded_list_has_a_schema_for_every_image_and_video_model():
    listed = json.loads((FIXTURES.parent / "cli_model_list.json").read_text(encoding="utf-8"))
    wanted = {entry["job_type"] for entry in listed if entry["type"] in ("image", "video")}
    assert len(wanted) == 97
    assert wanted <= set(SCHEMAS)
    assert set(SCHEMAS) == wanted | set(CLI_MODELS)


@pytest.mark.parametrize("model_id", sorted(CLI_MODELS))
def test_every_schema_rule_has_a_predicate(model_id):
    """A new rule in a refreshed fixture must be encoded, not silently skipped."""
    messages = {rule["message"] for rule in SCHEMAS[model_id].get("rules") or []}
    assert messages == set(RULES.get(model_id, {}))


@pytest.mark.parametrize(
    ("model_id", "kwargs"),
    [(model, kwargs) for model, _, kwargs in CASES],
    ids=[f"{model}-{label}" for model, label, _ in CASES],
)
def test_the_cli_argv_conforms_to_the_live_schema(run, model_id, kwargs):
    result, argv = run(model_id, **dict(kwargs))
    assert result["success"] is True, result.get("error")
    assert argv is not None
    assert problems(argv) == []


# -- what the catalog advertises ----------------------------------------------------


def _enum(model_id: str, name: str) -> list[str] | None:
    for param in SCHEMAS[model_id]["params"]:
        if param["name"] == name:
            return [str(item) for item in param.get("enum") or []]
    return None


@pytest.mark.parametrize("model_id", sorted(CLI_MODELS))
def test_advertised_aspect_ratios_and_resolutions_are_sendable(model_id):
    spec = CLI_MODELS[model_id]
    aspects = _enum(model_id, "aspect_ratio")
    if aspects is None:
        assert spec.aspect_ratios == ()  # no aspect_ratio param: nothing to offer or send
    else:
        assert set(spec.aspect_ratios) <= set(aspects)
        assert spec.aspect_ratios, "the schema has aspect ratios; advertise them"
    resolutions = _enum(model_id, "resolution")
    sendable = [value for value in resolutions or [] if not NUMERIC.match(value)]
    assert set(spec.resolutions) <= set(sendable)
    if spec.default_resolution:
        assert spec.default_resolution in spec.resolutions


@pytest.mark.parametrize("model_id", sorted(catalog.CLI_VIDEO_MODELS))
def test_advertised_durations_match_the_live_bounds(getter, model_id):
    spec = catalog.CLI_VIDEO_MODELS[model_id]
    caps = providers.HiggsfieldVideoProvider(
        getter({"auth_mode": "cli", "video_model": model_id})
    ).capabilities()
    enum = _enum(model_id, "duration")
    if enum:
        assert sorted(spec.durations) == sorted(int(value) for value in enum)
        assert (caps["min_duration"], caps["max_duration"]) == (min(spec.durations),
                                                                max(spec.durations))
    else:
        assert spec.durations == ()
        assert (caps["min_duration"], caps["max_duration"]) == DURATION_BOUNDS[model_id]


@pytest.mark.parametrize("model_id", sorted(catalog.CLI_VIDEO_MODELS))
def test_audio_is_advertised_only_where_the_model_has_a_switch(model_id):
    spec = catalog.CLI_VIDEO_MODELS[model_id]
    names = {param["name"] for param in SCHEMAS[model_id]["params"]}
    assert spec.supports_audio == bool(names & {"sound", "generate_audio"})


@pytest.mark.parametrize("model_id", sorted(CLI_MODELS))
def test_catalog_default_params_are_known_and_valid(model_id):
    spec = CLI_MODELS[model_id]
    params = {param["name"]: param for param in SCHEMAS[model_id]["params"]}
    for name, value in {**spec.params, **getattr(spec, "reference_params", {})}.items():
        assert name in params, f"{model_id}: catalog param {name} is not in the schema"
        enum = params[name].get("enum")
        if enum and not isinstance(value, bool):
            assert str(value) in [str(item) for item in enum]


# -- focused: the Seedance 2.5 mode switch ----------------------------------------


def _flag(argv: list[str], name: str) -> list[str]:
    return [argv[i + 1] for i, part in enumerate(argv) if part == name]


def test_seedance_2_5_text_only_stays_t2v(run):
    _, argv = run("seedance_2_5")
    assert _flag(argv, "--mode") == ["t2v"]
    assert "--start-image" not in argv


@pytest.mark.parametrize("sources", [1, 3])
def test_seedance_2_5_with_source_images_switches_to_omni_reference(run, sources):
    """Live: "mode 't2v' does not accept reference media" (generate cost, 2026-11-27)."""
    _, argv = run("seedance_2_5", sources=sources)
    assert _flag(argv, "--mode") == ["omni_reference"]
    assert len(_flag(argv, "--start-image")) == 1
    assert len(_flag(argv, "--image-references")) == sources - 1


def test_the_reference_mode_sits_under_the_users_model_params(getter):
    spec = catalog.CLI_VIDEO_MODELS["seedance_2_5"]
    plain = PLUGIN.settings.Settings.load(getter({"auth_mode": "cli"}), use_secret_scope=False)
    assert plain.extra_params(spec)["mode"] == "t2v"
    assert plain.extra_params(spec, with_sources=True) == {
        "mode": "omni_reference", "bitrate_mode": "high",
    }
    user = PLUGIN.settings.Settings.load(
        getter({"auth_mode": "cli", "model_params": {"seedance_2_5": {"mode": "video_edit"}}}),
        use_secret_scope=False,
    )
    assert user.extra_params(spec, with_sources=True)["mode"] == "video_edit"


def test_only_seedance_2_5_has_a_reference_mode():
    assert {
        model_id for model_id, spec in CLI_MODELS.items() if spec.reference_params
    } == {"seedance_2_5"}
