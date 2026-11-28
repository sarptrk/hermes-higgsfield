"""Every advertised discovered model, exercised through the real provider path.

The only thing stubbed is the CLI boundary (``HiggsfieldCLI._exec``): the
provider, settings resolution, spec derivation and argv construction all run for
real. For each advertised model the test drives every control the plugin
advertises — each aspect ratio, each resolution, each duration, a source image,
and a second source where the schema allows one — and checks the argv against
the model's own schema:

* every flag names a param the schema declares (the plugin never invents one);
* only first-class controls and the model's audio switch are used, so no schema
  default is smuggled in;
* an enum value is one of the schema's values, and a digit-only value is never
  sent (the CLI would read it as a number);
* a model without a duration enum gets no ``--duration``, and a video model gets
  ``--start-image`` only when the schema names ``start_image``;
* the audio switch, when the schema has one, is sent off.
"""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest
from _bootstrap import PLUGIN
from fakes import FakeCtx

discovery = PLUGIN.discovery
catalog = PLUGIN.catalog
cli_runner = PLUGIN.cli_runner
providers = PLUGIN.providers
settings_module = PLUGIN.settings

FIXTURES = Path(__file__).resolve().parent / "fixtures"
LIST = json.loads((FIXTURES / "cli_model_list.json").read_text(encoding="utf-8"))
SCHEMAS = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in sorted((FIXTURES / "cli_models").glob("*.json"))
}
ENTRIES = {entry["job_type"]: entry for entry in LIST}
CURATED_IDS = [*catalog.CLI_IMAGE_MODELS, *catalog.CLI_VIDEO_MODELS]
ADVERTISED = discovery.advertised(LIST, SCHEMAS, CURATED_IDS)

#: Controls the plugin fills from the Hermes call itself.
FIRST_CLASS = {"prompt", "aspect_ratio", "resolution", "duration", "seed", "negative_prompt"}
AUDIO_PARAMS = ("generate_audio", "sound")
MEDIA_PARAMS = {"start_image", "image_references"}
#: Flags that are not model params (the CLI's own trailer).
TRAILER = {"--wait", "--wait-timeout", "--json"}
#: Flag spelling the plugin uses for each param it sends.
FLAG_PARAM = {
    "--prompt": "prompt",
    "--aspect_ratio": "aspect_ratio",
    "--resolution": "resolution",
    "--duration": "duration",
    "--seed": "seed",
    "--negative_prompt": "negative_prompt",
    "--image": "image_references",
    "--image-references": "image_references",
    "--start-image": "start_image",
}
T0 = 1_800_000_000.0


class CliRecorder:
    """The CLI boundary: answers like the real binary, records every argv."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, args, timeout):
        argv = [str(part) for part in args]
        self.calls.append(argv)
        if argv[:2] == ["model", "list"]:
            return 0, json.dumps(LIST), ""
        if argv[:2] == ["model", "get"]:
            return 0, json.dumps(SCHEMAS[argv[2]]), ""
        if argv[:2] == ["generate", "cost"]:
            return 0, json.dumps({"credits": 1}), ""
        if argv[:2] == ["generate", "create"]:
            if argv[2] in catalog.CLI_IMAGE_MODELS or _kind_of(argv[2]) == catalog.IMAGE:
                body = {"status": "completed", "images": [{"url": "https://cdn.test/o.png"}]}
            else:
                body = {"status": "completed", "video": {"url": "https://cdn.test/o.mp4"}}
            return 0, json.dumps(body), ""
        return 1, "", f"unexpected argv {argv}"

    def generates(self) -> list[list[str]]:
        return [call for call in self.calls if call[:2] == ["generate", "create"]]


def _kind_of(model_id: str) -> str:
    return str(ENTRIES.get(model_id, {}).get("type") or catalog.IMAGE)


def _flags(argv: list[str]) -> dict[str, list[str]]:
    """``["--a", "1", "--b", "2", "--flag"]`` -> ``{"--a": ["1"], "--b": ["2"]}``."""
    out: dict[str, list[str]] = {}
    index = 3  # skip generate create <id>
    while index < len(argv):
        word = argv[index]
        if not word.startswith("--"):
            index += 1
            continue
        values = []
        index += 1
        while index < len(argv) and not argv[index].startswith("--"):
            values.append(argv[index])
            index += 1
        out.setdefault(word, []).extend(values)
    return out


def _schema_params(model_id: str) -> dict[str, dict]:
    return {param["name"]: param for param in SCHEMAS[model_id]["params"]}


@pytest.fixture
def harness(monkeypatch, tmp_path):
    """A CLI-route settings snapshot over the full cached fixture list."""
    binary = tmp_path / "higgsfield"
    binary.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)

    home = discovery.cache_path().parent
    home.mkdir(parents=True, exist_ok=True)
    (home / "cli-models.json").write_text(
        json.dumps(
            {
                "fetched_at": 1_800_000_000.0,
                "cli_version": "1.2.2",
                "models": LIST,
                "schemas": SCHEMAS,
            }
        ),
        encoding="utf-8",
    )
    ctx = FakeCtx({"auth_mode": "cli", "cli_path": str(binary)})
    recorder = CliRecorder()
    monkeypatch.setattr(
        cli_runner.HiggsfieldCLI, "_exec", lambda cli, args, timeout: recorder(args, timeout)
    )
    monkeypatch.setattr(providers, "save_url_image", lambda url, prefix="", **_: tmp_path / "o.png")
    monkeypatch.setattr(providers, "save_url_video", lambda url, prefix="", **_: tmp_path / "o.mp4")

    source = tmp_path / "source.png"
    source.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    second = tmp_path / "second.png"
    second.write_bytes(b"\x89PNG\r\n\x1a\n" + b"1" * 64)

    return {
        "get": ctx.get_config,
        "ctx": ctx,
        "recorder": recorder,
        "source": source,
        "second": second,
        "tmp": tmp_path,
    }


def _settings_for(harness, kind: str, model_id: str):
    key = "image_model" if kind == catalog.IMAGE else "video_model"
    values = {"auth_mode": "cli", "cli_path": harness["ctx"].values["cli_path"], key: model_id}
    ctx = FakeCtx(values)
    return settings_module.Settings.load(ctx.get_config), ctx.get_config


def _cases(spec, harness) -> list[tuple[str, dict]]:
    """Every control the plugin advertises for this model, one case each."""
    cases: list[tuple[str, dict]] = [("text only", {})]
    cases += [(f"aspect {value}", {"aspect_ratio": value}) for value in spec.aspect_ratios]
    cases += [(f"resolution {value}", {"resolution": value}) for value in spec.resolutions]
    if spec.kind == catalog.VIDEO:
        cases += [(f"duration {value}", {"duration": value}) for value in spec.durations]
        if not spec.durations:
            # A caller (Hermes passes a duration) asking a model whose schema has
            # no duration enum: nothing may be sent.
            cases.append(("duration requested but not advertised", {"duration": 10}))
    if spec.max_sources:
        cases.append(("one source image", {"image_url": str(harness["source"])}))
        if spec.max_sources > 1:
            cases.append(
                (
                    "two source images",
                    {
                        "image_url": str(harness["source"]),
                        "reference_image_urls": [str(harness["second"])],
                    },
                )
            )
    return cases


def _check_argv(argv: list[str], spec, params: dict[str, dict]) -> None:
    assert argv[:3] == ["generate", "create", spec.id], argv[:3]
    flags = _flags(argv)
    sent = {name: values for name, values in flags.items() if name not in TRAILER}
    # 1. Every flag names a param the schema declares, and only a control the
    #    plugin actually offers (so no schema default is sent silently).
    schema_names = set(params)
    for flag in sent:
        assert flag in FLAG_PARAM or flag.lstrip("-") in schema_names, (
            f"{spec.id}: argv uses {flag}, which the schema does not declare"
        )
        name = FLAG_PARAM.get(flag, flag.lstrip("-"))
        assert name in schema_names, f"{spec.id}: {flag} is not a schema param"
        assert name in FIRST_CLASS | MEDIA_PARAMS | set(AUDIO_PARAMS) | set(
            getattr(spec, "reference_params", {})
        ), f"{spec.id}: {flag} is not a control the plugin fills"
    # 2. Enum values are the schema's, and a digit-only one is never sent.
    for flag, name in (("--aspect_ratio", "aspect_ratio"), ("--resolution", "resolution")):
        for value in sent.get(flag, []):
            enum = [str(item) for item in params.get(name, {}).get("enum") or []]
            assert enum, f"{spec.id}: {flag} sent but the schema has no {name} enum"
            assert value.lower() in {item.lower() for item in enum}, f"{spec.id}: {value}"
            assert not value.replace("+", "").replace("-", "").replace(".", "").isdigit(), (
                f"{spec.id}: digit-only {name} {value!r} must never be sent"
            )
    # 3. A duration is only sent from an integer enum.
    if "duration" not in params:
        assert "--duration" not in sent, f"{spec.id}: --duration without the param"
    for value in sent.get("--duration", []):
        duration = params.get("duration") or {}
        assert "integer" in str(duration.get("type") or ""), f"{spec.id}: no integer duration"
        assert int(value) in {int(item) for item in duration.get("enum") or []}, value
    # 4. Media flags follow start_image vs image_references.
    if sent.get("--start-image"):
        assert "start_image" in params, f"{spec.id}: --start-image without the param"
    if sent.get("--image-references"):
        assert "image_references" in params, f"{spec.id}: --image-references without the param"
    if sent.get("--image"):
        assert spec.kind == catalog.IMAGE
        assert "image_references" in params, f"{spec.id}: --image without image_references"
    # 5. The audio switch, when the schema has one, is sent off.
    switch = [name for name in AUDIO_PARAMS if name in params]
    for name in switch:
        values = sent.get(f"--{name}")
        assert values, f"{spec.id}: the schema has {name} but it was not sent off"
        assert values == ["off"] or values == ["false"], f"{spec.id}: {name}={values}"
    if not switch:
        assert not any(f"--{name}" in sent for name in AUDIO_PARAMS), spec.id


@pytest.mark.parametrize("item", ADVERTISED, ids=[item["id"] for item in ADVERTISED])
def test_an_advertised_model_only_sends_what_its_schema_names(harness, item):
    kind, model_id = item["kind"], item["id"]
    settings, get = _settings_for(harness, kind, model_id)
    assert settings.route_hint == "cli"
    spec = settings.models(kind)[model_id]
    assert spec.discovered is True

    if kind == catalog.IMAGE:
        provider = providers.HiggsfieldImageProvider(get)
    else:
        provider = providers.HiggsfieldVideoProvider(get)

    params = _schema_params(model_id)
    recorder = harness["recorder"]
    for label, kwargs in _cases(spec, harness):
        before = len(recorder.calls)
        result = provider.generate("A lighthouse at dusk", **kwargs)
        assert result.get("success") is True, f"{model_id} / {label}: {result}"
        produced = recorder.calls[before:]
        creates = [argv for argv in produced if argv[:2] == ["generate", "create"]]
        assert len(creates) == 1, f"{model_id} / {label}: {produced}"
        _check_argv(creates[0], spec, params)


def test_every_advertised_model_is_covered(harness):
    assert len(ADVERTISED) == 49
    kinds = {item["kind"] for item in ADVERTISED}
    assert kinds == {catalog.IMAGE, catalog.VIDEO}
