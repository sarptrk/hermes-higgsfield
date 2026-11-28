"""The argv the CLI route builds, checked against what `higgsfield ... --help` documents.

`generate create --help`: "Media flags: --image-references, --video-references,
--audio-references, --start-image, --end-image. Short aliases: --image, --video,
--audio. Media flags accept a UUID (upload id or job id) or a local file path".
The binary also carries "use repeated --image-references (or --image)", so one
repeated flag per file is the multi-input form (no comma lists).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from _bootstrap import PLUGIN
from fakes import FakeCompleted
from test_cli_runner import PNG, Recorder, make_cli

errors_mod = PLUGIN.errors
catalog = PLUGIN.catalog
cli_mod = PLUGIN.cli_runner
HiggsfieldError = errors_mod.HiggsfieldError

UUID = "3f2a9c1e-5b7d-4e8a-9c0f-1a2b3c4d5e6f"


def argv_of(spec_id, kind="image", **kwargs):
    spec = (catalog.CLI_IMAGE_MODELS if kind == "image" else catalog.CLI_VIDEO_MODELS)[spec_id]
    recorder = Recorder(FakeCompleted(0, json.dumps({"status": "completed"})))
    kwargs.setdefault("prompt", "x")
    kwargs.setdefault("aspect_ratio", "1:1")
    make_cli(recorder).generate(spec, **kwargs)
    return recorder.calls[0][0]


def values_after(argv, flag):
    return [argv[i + 1] for i, part in enumerate(argv) if part == flag]


@pytest.fixture
def pngs(tmp_path):
    paths = []
    for index in range(4):
        path = tmp_path / f"ref{index}.png"
        path.write_bytes(PNG)
        paths.append(str(path))
    return paths


def test_image_references_use_one_repeated_image_flag_each(pngs):
    argv = argv_of("nano_banana_2", image_url=pngs[0], reference_image_urls=pngs[1:3])
    assert values_after(argv, "--image") == pngs[:3]
    assert not any("," in value for value in values_after(argv, "--image"))
    assert "--start-image" not in argv


def test_video_i2v_is_start_image_and_extra_references_repeat_image_references(pngs):
    argv = argv_of("seedance_2_0", "video", image_url=pngs[0], reference_image_urls=pngs[1:3])
    assert values_after(argv, "--start-image") == [pngs[0]]
    assert values_after(argv, "--image-references") == pngs[1:3]
    assert "--image" not in argv  # the CLI refuses --image combined with a specific media flag


def test_single_reference_video_model_gets_only_a_start_image(pngs):
    argv = argv_of("kling3_0", "video", image_url=pngs[0])
    assert values_after(argv, "--start-image") == [pngs[0]]
    assert "--image-references" not in argv


@pytest.mark.parametrize(("model", "kind"), [("kling3_0", "video"), ("text2image_soul_v2", "image")])
def test_references_beyond_the_model_limit_are_refused_not_dropped(pngs, model, kind):
    with pytest.raises(HiggsfieldError) as caught:
        argv_of(model, kind, image_url=pngs[0], reference_image_urls=pngs[1:])
    assert caught.value.kind == "invalid_input"
    assert "at most 1 source image" in str(caught.value)


def test_an_upload_or_job_uuid_passes_through_untouched():
    argv = argv_of("kling3_0", "video", image_url=UUID)
    assert values_after(argv, "--start-image") == [UUID]


def test_a_missing_local_file_is_refused_before_any_spawn(tmp_path):
    recorder = Recorder(FakeCompleted(0, "{}"))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_cli(recorder).generate(
            catalog.CLI_IMAGE_MODELS["nano_banana_2"],
            prompt="x",
            aspect_ratio="1:1",
            image_url=str(tmp_path / "nope.png"),
        )
    assert caught.value.kind == "invalid_input"
    assert recorder.calls == []


def test_a_tilde_path_is_expanded_because_the_cli_is_not_a_shell(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "pic.png").write_bytes(PNG)
    argv = argv_of("nano_banana_2", image_url="~/pic.png")
    assert values_after(argv, "--image") == [str(tmp_path / "pic.png")]


def test_a_url_becomes_a_staged_file_because_the_cli_takes_no_urls(tmp_path, monkeypatch):
    seen = {}

    def fake_save(url, *, prefix="image", **_):
        seen["url"] = url
        cached = tmp_path / "cached.jpg"
        cached.write_bytes(PNG)
        return cached

    monkeypatch.setattr("agent.image_gen_provider.save_url_image", fake_save)
    staged = []

    def inspect(argv):
        path = Path(values_after(argv, "--start-image")[0])
        staged.append(path)
        assert path.is_file() and path.read_bytes() == PNG

    recorder = Recorder(FakeCompleted(0, "{}"), on_call=inspect)
    make_cli(recorder, temp_dir=str(tmp_path)).generate(
        catalog.CLI_VIDEO_MODELS["kling3_0"],
        prompt="x",
        aspect_ratio="16:9",
        image_url="https://example.com/start.jpg",
    )
    argv = recorder.calls[0][0]
    assert seen["url"] == "https://example.com/start.jpg"
    assert "https://example.com/start.jpg" not in argv
    assert staged[0].suffix == ".jpg"
    assert not staged[0].exists()  # staging is cleaned up after the run
    assert not (tmp_path / "cached.jpg").exists()  # and so is the cache copy


def test_an_unfetchable_url_is_an_invalid_input_not_a_spawn(monkeypatch):
    def refuse(url, **_):
        raise ValueError("Image URL failed the SSRF safety check")

    monkeypatch.setattr("agent.image_gen_provider.save_url_image", refuse)
    recorder = Recorder(FakeCompleted(0, "{}"))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_cli(recorder).generate(
            catalog.CLI_IMAGE_MODELS["nano_banana_2"],
            prompt="x",
            aspect_ratio="1:1",
            image_url="http://169.254.169.254/latest",
        )
    assert caught.value.kind == "invalid_input"
    # F5: the message names the origin and the exception type, never str(exc)
    # (which can quote a signed URL's query string).
    assert "http://169.254.169.254" in caught.value.message
    assert "ValueError" in caught.value.message
    assert recorder.calls == []


def test_wait_timeout_is_a_go_duration_not_a_bare_integer():
    argv = argv_of("nano_banana_2")
    assert argv[-4:-1] == ["--wait", "--wait-timeout", "1200s"]
    assert argv[-1] == "--json"


def test_a_prompt_that_looks_like_a_flag_stays_one_value():
    argv = argv_of("nano_banana_2", prompt="--wait-timeout 1")
    assert argv[argv.index("--prompt") + 1] == "--wait-timeout 1"


@pytest.mark.parametrize(
    "model,audio,expected",
    [
        ("kling3_0", True, ("--sound", "on")),
        ("kling3_0", False, ("--sound", "off")),
        ("seedance_2_0", False, ("--generate_audio", "false")),
        ("seedance_2_0", True, ("--generate_audio", "true")),
        ("veo3_1_lite", False, ("--generate_audio", "false")),
        # No default recorded for the audio switch: the generic name.
        ("seedance_2_5", False, ("--generate_audio", "false")),
    ],
)
def test_the_audio_switch_uses_the_name_the_catalog_records_for_the_model(
    model, audio, expected
):
    spec = catalog.CLI_VIDEO_MODELS[model]
    argv = argv_of(model, "video", audio=audio, params=dict(spec.params))
    name, value = expected
    assert values_after(argv, name) == [value]  # exactly once: a request beats the default
    other = "--sound" if name == "--generate_audio" else "--generate_audio"
    assert other not in argv


def test_catalog_defaults_still_reach_the_cli_when_audio_is_not_asked_for():
    # The providers pass `settings.extra_params(spec)`: the catalog params plus overrides.
    for model, flag, value in (("kling3_0", "--sound", "on"), ("seedance_2_0", "--generate_audio", "true")):
        spec = catalog.CLI_VIDEO_MODELS[model]
        assert values_after(argv_of(model, "video", params=dict(spec.params)), flag) == [value]


def test_catalog_params_become_flags_and_user_overrides_win():
    argv = argv_of("gpt_image_2_5", params={"quality": "high", "variant": "flare", "extra": True})
    assert values_after(argv, "--quality") == ["high"]
    assert values_after(argv, "--extra") == ["true"]


def test_generate_argv_is_the_same_list_generate_sends(tmp_path):
    spec = catalog.CLI_IMAGE_MODELS["nano_banana_2"]
    cli = make_cli(Recorder(FakeCompleted(0, "{}")))
    staging = cli_mod._Staging(str(tmp_path))
    try:
        built = cli.generate_argv(spec, staging=staging, prompt="x", aspect_ratio="1:1")
    finally:
        staging.cleanup()
    recorder = Recorder(FakeCompleted(0, "{}"))
    make_cli(recorder).generate(spec, prompt="x", aspect_ratio="1:1")
    assert recorder.calls[0][0] == [cli.binary, *built]


@pytest.mark.parametrize("audio", [True, False])
def test_a_model_without_an_audio_switch_gets_no_audio_flag(audio):
    """Veo 3.1's schema has neither ``sound`` nor ``generate_audio`` (CLI 1.2.2)."""
    spec = catalog.CLI_VIDEO_MODELS["veo3_1"]
    assert spec.supports_audio is False
    argv = argv_of("veo3_1", "video", audio=audio, params=dict(spec.params))
    assert "--generate_audio" not in argv and "--sound" not in argv


def test_aspect_ratio_is_omitted_for_a_model_without_one():
    """Minimax Hailuo has no aspect_ratio param: the CLI said "Unknown params"."""
    argv = argv_of("minimax_hailuo", "video", aspect_ratio="16:9")
    assert "--aspect_ratio" not in argv
    assert values_after(argv_of("kling3_0", "video", aspect_ratio="9:16"), "--aspect_ratio") == [
        "9:16"
    ]


def test_aspect_ratio_is_omitted_on_the_image_path_too():
    spec = catalog.ModelSpec(id="no_ratio_image", display="x", kind=catalog.IMAGE)
    recorder = Recorder(FakeCompleted(0, json.dumps({"status": "completed"})))
    make_cli(recorder).generate(spec, prompt="x", aspect_ratio="16:9")
    assert "--aspect_ratio" not in recorder.calls[0][0]


def test_resolution_is_omitted_for_a_model_without_one():
    """Even a well-formed value: Minimax Hailuo advertises no resolution."""
    argv = argv_of("minimax_hailuo", "video", resolution="720p")
    assert "--resolution" not in argv


def test_a_digit_only_resolution_is_never_sent():
    """The CLI parses ``--resolution 768`` as the number 768 ("should be string")."""
    spec = catalog.ModelSpec(
        id="digits", display="x", kind=catalog.VIDEO, resolutions=("512", "768"),
        default_resolution="768",
    )
    recorder = Recorder(FakeCompleted(0, json.dumps({"status": "completed"})))
    make_cli(recorder).generate(spec, prompt="x", aspect_ratio="", resolution="768")
    assert "--resolution" not in recorder.calls[0][0]
