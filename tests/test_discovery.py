"""Model discovery: the advertised set, schema-derived specs, the cache and its TTL.

Everything here reads the recorded fixtures (the live ``model list`` output and
the 97 schemas), so the expectations are the CLI's, not the plugin's guesses.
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
commands = PLUGIN.commands
errors = PLUGIN.errors
settings_module = PLUGIN.settings

FIXTURES = Path(__file__).resolve().parent / "fixtures"
LIST = json.loads((FIXTURES / "cli_model_list.json").read_text(encoding="utf-8"))
SCHEMAS = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in sorted((FIXTURES / "cli_models").glob("*.json"))
}
ENTRIES = {entry["job_type"]: entry for entry in LIST}
CURATED_IDS = [*catalog.CLI_IMAGE_MODELS, *catalog.CLI_VIDEO_MODELS]
T0 = 1_800_000_000.0


# -- helpers -----------------------------------------------------------------


def document(fetched_at: float = T0, models=None, schemas=None, version: str = "1.2.2"):
    return {
        "fetched_at": fetched_at,
        "cli_version": version,
        "models": list(models if models is not None else LIST),
        "schemas": dict(schemas or {}),
    }


def write_home_cache(**kwargs) -> Path:
    """The cache the plugin reads on this test's Hermes home (conftest sets HERMES_HOME)."""
    path = discovery.cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document(**kwargs)), encoding="utf-8")
    return path


def fake_binary(tmp_path) -> Path:
    binary = tmp_path / "higgsfield"
    if not binary.exists():
        binary.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    return binary


def cli_settings(tmp_path, **values):
    config = {"auth_mode": "cli", "cli_path": str(fake_binary(tmp_path))}
    config.update(values)
    ctx = FakeCtx(config)
    return ctx, settings_module.Settings.load(ctx.get_config)


def run(argv, ctx):
    return commands.dispatch(argv, ctx=ctx, get=ctx.get_config, interactive=False)


def spec_for(model_id: str) -> discovery.DiscoveredSpec:
    return discovery.derive_spec(model_id, ENTRIES[model_id], SCHEMAS[model_id])


class ScriptedCLI:
    """A stand-in for ``HiggsfieldCLI``: canned discovery answers, no subprocess."""

    def __init__(
        self,
        models=None,
        version: str = "1.2.2",
        schema=None,
        list_error: Exception | None = None,
        version_error: Exception | None = None,
        schema_error: Exception | None = None,
    ) -> None:
        self.models = list(models if models is not None else LIST)
        self.version_text = version
        self.schema = schema
        self.list_error = list_error
        self.version_error = version_error
        self.schema_error = schema_error
        self.calls: list[str] = []

    def list_models(self, *, timeout_s: float = 25.0):
        self.calls.append("list")
        if self.list_error is not None:
            raise self.list_error
        return list(self.models)

    def version(self, *, timeout_s: float = 10.0) -> str:
        self.calls.append("version")
        if self.version_error is not None:
            raise self.version_error
        return self.version_text

    def model_schema(self, model_id: str, *, timeout_s: float = 25.0):
        self.calls.append(f"get {model_id}")
        if self.schema_error is not None:
            raise self.schema_error
        return dict(self.schema or {})


# -- the advertised set ------------------------------------------------------


def test_the_advertised_set_is_listed_usable_and_not_curated():
    advertised = discovery.advertised(LIST, SCHEMAS, CURATED_IDS)
    ids = [item["id"] for item in advertised]
    assert len(ids) == len(set(ids))
    assert not set(ids) & set(CURATED_IDS)
    # nano_banana_2's CLI id is nano_banana_pro: curated already covers it.
    assert "nano_banana_pro" not in ids
    for item in advertised:
        schema = SCHEMAS[item["id"]]
        assert item["kind"] in (catalog.IMAGE, catalog.VIDEO)
        assert discovery.unusable_reason(ENTRIES[item["id"]], schema) == ""


def test_the_advertised_count_is_pinned_per_kind():
    advertised = discovery.advertised(LIST, SCHEMAS, CURATED_IDS)
    counts = {catalog.IMAGE: 0, catalog.VIDEO: 0}
    for item in advertised:
        counts[item["kind"]] += 1
    assert counts == {catalog.IMAGE: 29, catalog.VIDEO: 20}
    assert len(advertised) == 49


@pytest.mark.parametrize("model_id", sorted(discovery.EXCLUDED))
def test_models_needing_video_or_audio_input_are_never_offered(model_id):
    assert model_id in ENTRIES, "the exclusion map names a model the CLI no longer lists"
    assert model_id in SCHEMAS
    assert model_id not in {item["id"] for item in discovery.advertised(LIST, SCHEMAS, CURATED_IDS)}


def test_the_exclusion_map_blocks_a_model_even_when_its_schema_looks_usable(tmp_path):
    # sam_3_video's real schema needs a video reference, which also makes it
    # unusable; with defaults it would look usable, and the map alone must win.
    model_id = "sam_3_video"
    schema = {
        "type": "video",
        "params": [
            {"name": "prompt", "type": "string"},
            {"name": "video_references", "type": "array", "required": True, "default": []},
        ],
        "rules": [],
    }
    assert discovery.unusable_reason(ENTRIES[model_id], schema) == ""
    cache = discovery.ModelCache(tmp_path / "c.json", clock=lambda: T0)
    cache.save(document(schemas={model_id: schema}))
    assert model_id not in cache.specs(catalog.VIDEO, curated=CURATED_IDS)


def test_a_model_without_a_string_prompt_is_not_advertised():
    schema = {
        "type": "image",
        "params": [{"name": "image_references", "type": "array", "required": True}],
        "rules": [],
    }
    assert "no string prompt" in discovery.unusable_reason({"type": "image"}, schema)


def test_a_required_parameter_harmes_cannot_fill_is_not_advertised():
    schema = {
        "type": "video",
        "params": [
            {"name": "prompt", "type": "string"},
            {"name": "video_references", "type": "array", "required": True},
        ],
        "rules": [],
    }
    reason = discovery.unusable_reason({"type": "video"}, schema)
    assert "video_references" in reason


def test_a_required_parameter_with_a_default_is_fine():
    schema = {
        "type": "image",
        "params": [
            {"name": "prompt", "type": "string"},
            {"name": "quality", "type": "string", "required": True, "default": "high"},
        ],
        "rules": [],
    }
    assert discovery.unusable_reason({"type": "image"}, schema) == ""


# -- schema -> spec ----------------------------------------------------------


def test_aspect_and_resolution_come_from_the_schema_enums():
    spec = spec_for("gpt_image_2_6")
    params = {param["name"]: param for param in SCHEMAS["gpt_image_2_6"]["params"]}
    # ``auto`` is dropped from every discovered spec (needs a reference image).
    assert spec.aspect_ratios == tuple(
        value for value in params["aspect_ratio"]["enum"] if value != "auto"
    )
    assert spec.resolutions == tuple(params["resolution"]["enum"])


def test_auto_aspect_is_not_advertised_for_a_discovered_model():
    # Live 2026-11-27: ``aspect_ratio 'auto' requires at least one image
    # reference`` — a text-only call with ``auto`` is refused, so it is never
    # offered. A hand-checked curated spec keeps its own list.
    schema = {
        "type": "image",
        "params": [
            {"name": "prompt", "type": "string"},
            {"name": "aspect_ratio", "type": "string", "enum": ["auto", "1:1", "16:9"]},
        ],
        "rules": [],
    }
    spec = discovery.derive_spec("x", {"type": "image"}, schema)
    assert spec.aspect_ratios == ("1:1", "16:9")
    offered = discovery.advertised(LIST, SCHEMAS, CURATED_IDS)
    assert all(
        "auto" not in discovery.derive_spec(item["id"], ENTRIES[item["id"]], SCHEMAS[item["id"]]).aspect_ratios
        for item in offered
    )


def test_a_mode_param_switches_to_the_reference_mode_when_sources_are_sent():
    # Live 2026-11-27: ``mode 't2v' does not accept reference media`` and
    # ``Text-to-video does not accept reference inputs``. The schema names the
    # mode that does take references; it is sent only when sources go with it.
    assert discovery.derive_spec("x", {"type": "video"}, SCHEMAS["ad_multiplier"]).reference_params == {
        "mode": "omni_reference"
    }
    assert discovery.derive_spec("x", {"type": "video"}, SCHEMAS["kling4_0"]).reference_params == {
        "mode": "image-to-video"
    }
    text_only = {
        "type": "video",
        "params": [{"name": "prompt", "type": "string"}],
        "rules": [],
    }
    assert discovery.derive_spec("x", {"type": "video"}, text_only).reference_params == {}


def test_a_digit_only_resolution_is_never_advertised():
    schema = {
        "type": "image",
        "params": [
            {"name": "prompt", "type": "string"},
            {"name": "resolution", "type": "string", "enum": ["768", "1080p", "2k"]},
        ],
        "rules": [],
    }
    spec = discovery.derive_spec("x", {"type": "image"}, schema)
    assert spec.resolutions == ("1080p", "2k")


def test_no_advertised_model_offers_a_digit_only_resolution():
    for item in discovery.advertised(LIST, SCHEMAS, CURATED_IDS):
        spec = discovery.derive_spec(item["id"], ENTRIES[item["id"]], SCHEMAS[item["id"]])
        assert not [value for value in spec.resolutions if value.isdigit()]


def test_duration_is_advertised_only_from_an_integer_enum():
    assert spec_for("kling2_6").durations == (5, 10)
    assert spec_for("wan2_6").durations == (5, 10, 15)
    assert spec_for("kling4_0").durations == ()
    schema = {
        "type": "video",
        "params": [
            {"name": "prompt", "type": "string"},
            {"name": "duration", "type": "string", "enum": ["short", "long"]},
        ],
        "rules": [],
    }
    assert discovery.derive_spec("x", {"type": "video"}, schema).durations == ()


def test_the_audio_switch_is_the_schemas_own_param_and_is_sent_off():
    assert spec_for("wan3_0").params == {"generate_audio": "false"}
    assert spec_for("wan3_0").supports_audio is True
    assert spec_for("kling_o3_flf").params == {"sound": "off"}
    bare = spec_for("recraft_v4_1")
    assert bare.supports_audio is False and bare.params == {}


def test_a_boolean_sound_param_is_sent_false_not_off():
    schema = {
        "type": "video",
        "params": [
            {"name": "prompt", "type": "string"},
            {"name": "sound", "type": "boolean"},
        ],
        "rules": [],
    }
    spec = discovery.derive_spec("x", {"type": "video"}, schema)
    assert spec.params == {"sound": "false"}


def test_source_images_go_to_start_image_only_when_the_schema_names_it():
    assert spec_for("kling4_0").cli_video_start is True
    assert spec_for("gemini_omni").cli_video_start is False
    assert "image" in spec_for("gemini_omni").modalities


def test_a_text_only_model_offers_no_source_image():
    spec = spec_for("z_image")
    assert spec.modalities == ("text",)
    assert spec.max_sources == 0
    assert spec.reference_key and spec.extra_references == 0


def test_the_reference_cap_is_the_smallest_cap_a_rule_states():
    assert discovery._reference_cap(SCHEMAS["nano_banana"]) == 8
    assert discovery._reference_cap(SCHEMAS["flux_kontext"]) == 4
    assert discovery._reference_cap(SCHEMAS["nano_banana_2_lite"]) == 14
    double = {
        "rules": [
            {"cel": "size(params.image_references) <= 6", "message": "a"},
            {"cel": "size(params.image_references) <= 3", "message": "b"},
        ]
    }
    assert discovery._reference_cap(double) == 3


def test_a_silent_reference_cap_is_the_documented_assumption_of_one():
    schema = {
        "type": "image",
        "params": [
            {"name": "prompt", "type": "string"},
            {"name": "image_references", "type": "array"},
        ],
        "rules": [],
    }
    spec = discovery.derive_spec("x", {"type": "image"}, schema)
    assert discovery.ASSUMED_MAX_SOURCES == 1
    assert spec.max_reference_images == 1
    assert spec.extra_references == 0


def test_a_spec_before_its_schema_is_read_offers_only_a_prompt():
    spec = discovery.conservative_spec("brand_new", {"display_name": "Brand New", "type": "image"})
    assert spec.modalities == ("text",)
    assert spec.aspect_ratios == () and spec.resolutions == () and spec.durations == ()
    assert spec.supports_audio is False and spec.params == {}
    assert "schema is not cached" in spec.strengths


def test_a_cached_schema_turns_a_listed_id_into_a_full_spec(tmp_path):
    cache = discovery.ModelCache(tmp_path / "c.json", clock=lambda: T0)
    cache.save(document(schemas={"kling4_0": SCHEMAS["kling4_0"]}))
    specs = cache.specs(catalog.VIDEO, curated=CURATED_IDS)
    spec = specs["kling4_0"]
    assert spec.discovered is True
    assert spec.resolutions == ("720p", "1080p", "4k")
    assert "start_image" in {param["name"] for param in SCHEMAS["kling4_0"]["params"]}


# -- the cache ---------------------------------------------------------------


def test_the_cache_round_trips_the_list_and_the_schemas(tmp_path):
    cache = discovery.ModelCache(tmp_path / "c.json", clock=lambda: T0)
    assert cache.save(document(schemas={"nano_banana": SCHEMAS["nano_banana"]})) is True
    assert len(cache.models()) == len(LIST)
    assert cache.fetched_at() == T0
    assert cache.schema("nano_banana")["params"]
    assert cache.entry("kling4_0")["type"] == catalog.VIDEO


def test_the_cache_file_holds_only_the_fields_the_plugin_uses(tmp_path):
    cache = discovery.ModelCache(tmp_path / "c.json", clock=lambda: T0)
    cache.save(document(schemas={"kling4_0": SCHEMAS["kling4_0"]}))
    raw = json.loads((tmp_path / "c.json").read_text(encoding="utf-8"))
    assert set(raw) == {"fetched_at", "cli_version", "models", "schemas"}
    assert set(raw["models"][0]) == {"display_name", "job_type", "type"}
    assert set(raw["schemas"]["kling4_0"]) == {
        "display_name", "job_type", "type", "params", "rules"
    }


@pytest.mark.parametrize(
    "payload",
    [
        "not json at all",
        "[]",
        '{"models": []}',
        '{"fetched_at": "soon", "models": []}',
        '{"fetched_at": 1, "models": [{"type": "image"}]}',
        '{"fetched_at": 1, "models": [], "schemas": []}',
    ],
)
def test_a_corrupt_cache_is_ignored_rather_than_raised(tmp_path, payload):
    path = tmp_path / "c.json"
    path.write_text(payload, encoding="utf-8")
    cache = discovery.ModelCache(path, clock=lambda: T0)
    assert cache.read() is None
    assert cache.specs(catalog.IMAGE, curated=CURATED_IDS) == {}
    assert cache.is_fresh() is False


def test_a_schema_entry_of_the_wrong_shape_is_dropped_not_fatal(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(
        json.dumps({
            "fetched_at": 1,
            "models": [{"display_name": "X", "job_type": "x", "type": "image"}],
            "schemas": {"x": 3},
        }),
        encoding="utf-8",
    )
    cache = discovery.ModelCache(path, clock=lambda: T0)
    assert cache.models() == [{"display_name": "X", "job_type": "x", "type": "image"}]
    assert cache.schemas() == {}


def test_a_cache_that_cannot_be_written_is_reported_not_raised(tmp_path):
    blocker = tmp_path / "blocked"
    blocker.write_text("x", encoding="utf-8")
    cache = discovery.ModelCache(blocker / "cli-models.json", clock=lambda: T0)
    assert cache.save(document()) is False
    assert not (blocker / "cli-models.json").exists()


def test_a_schema_is_read_once_and_then_served_from_the_file(tmp_path):
    cache = discovery.ModelCache(tmp_path / "c.json", clock=lambda: T0)
    cache.save(document())
    cli = ScriptedCLI(schema=SCHEMAS["kling4_0"])
    first = cache.ensure_schema(cli, "kling4_0")
    second = cache.ensure_schema(cli, "kling4_0")
    assert first["params"] and second == first
    assert cli.calls == ["get kling4_0"]
    assert cache.schemas() and discovery.ModelCache(tmp_path / "c.json").schema("kling4_0")


def test_a_schema_the_cli_refuses_is_not_cached(tmp_path):
    cache = discovery.ModelCache(tmp_path / "c.json", clock=lambda: T0)
    cache.save(document())
    cli = ScriptedCLI(schema_error=errors.HiggsfieldError("nope", "invalid_input"))
    assert cache.ensure_schema(cli, "kling4_0") is None
    assert cache.schemas() == {}


def test_a_cli_version_change_drops_cached_schemas(tmp_path):
    path = tmp_path / "c.json"
    cache = discovery.ModelCache(path, clock=lambda: T0)
    cache.save(document(version="1.2.2", schemas={"kling4_0": SCHEMAS["kling4_0"]}))
    cli = ScriptedCLI(version="1.3.0")
    assert cache.refresh(cli) is True
    assert cache.schemas() == {}
    assert cache.read()["cli_version"] == "1.3.0"
    assert cli.calls == ["list", "version"]


def test_the_same_cli_version_keeps_cached_schemas(tmp_path):
    cache = discovery.ModelCache(tmp_path / "c.json", clock=lambda: T0)
    cache.save(document(version="1.2.2", schemas={"kling4_0": SCHEMAS["kling4_0"]}))
    assert cache.refresh(ScriptedCLI(version="1.2.2")) is True
    assert "kling4_0" in cache.schemas()


def test_an_unreadable_version_does_not_drop_the_schemas(tmp_path):
    cache = discovery.ModelCache(tmp_path / "c.json", clock=lambda: T0)
    cache.save(document(version="1.2.2", schemas={"kling4_0": SCHEMAS["kling4_0"]}))
    cli = ScriptedCLI(version_error=errors.HiggsfieldError("no version", "invalid_response"))
    assert cache.refresh(cli) is True
    assert "kling4_0" in cache.schemas()
    assert cache.read()["cli_version"] == "1.2.2"


# -- the TTL -----------------------------------------------------------------


def test_freshness_follows_the_injected_clock(tmp_path):
    now = [T0]
    cache = discovery.ModelCache(tmp_path / "c.json", ttl_hours=2.0, clock=lambda: now[0])
    cache.save(document(fetched_at=T0))
    assert cache.is_fresh() is True
    now[0] = T0 + 119 * 60
    assert cache.is_fresh() is True
    now[0] = T0 + 121 * 60
    assert cache.is_fresh() is False


def test_ttl_zero_turns_discovery_off(tmp_path):
    cache = discovery.ModelCache(tmp_path / "c.json", ttl_hours=0, clock=lambda: T0)
    cache.save(document())
    cli = ScriptedCLI()
    assert cache.enabled is False
    assert cache.is_fresh() is False
    assert cache.refresh(cli) is False
    assert cli.calls == []
    assert cache.specs(catalog.IMAGE, curated=CURATED_IDS) == {}


def test_ttl_zero_leaves_the_curated_catalog_in_charge(tmp_path):
    write_home_cache(schemas={"kling4_0": SCHEMAS["kling4_0"]})
    _, settings = cli_settings(tmp_path, model_cache_ttl_hours=0)
    assert set(settings.models(catalog.VIDEO)) == set(catalog.catalog("cli", catalog.VIDEO))


def test_a_cached_list_adds_its_models_to_the_cli_catalog(tmp_path):
    write_home_cache(schemas={"kling4_0": SCHEMAS["kling4_0"]})
    _, settings = cli_settings(tmp_path)
    models = settings.models(catalog.VIDEO)
    assert "kling4_0" in models
    assert models["kling4_0"].resolutions == ("720p", "1080p", "4k")
    assert set(catalog.catalog("cli", catalog.VIDEO)) <= set(models)


def test_the_api_route_never_reads_the_discovered_list(tmp_path):
    write_home_cache(schemas={"kling4_0": SCHEMAS["kling4_0"]})
    ctx, _ = cli_settings(tmp_path)
    ctx.values.update({"auth_mode": "api", "api_key": "abcdef12:secret"})
    settings = settings_module.Settings.load(ctx.get_config)
    assert settings.route_hint == "api"
    assert "kling4_0" not in settings.models(catalog.VIDEO)


# -- refresh failures --------------------------------------------------------


@pytest.mark.parametrize(
    "kind",
    ["missing_dependency", "auth_required", "workspace_missing", "timeout", "invalid_response"],
)
def test_every_refresh_failure_keeps_the_cached_list(tmp_path, kind):
    path = tmp_path / "c.json"
    cache = discovery.ModelCache(path, clock=lambda: T0)
    cache.save(document(fetched_at=0.0, schemas={"kling4_0": SCHEMAS["kling4_0"]}))
    before = path.read_bytes()
    cli = ScriptedCLI(list_error=errors.HiggsfieldError("the CLI said no", kind))
    assert cache.refresh(cli) is False
    assert path.read_bytes() == before
    assert cache.is_fresh() is False


def test_an_empty_list_is_a_failure_not_a_wipe(tmp_path):
    path = tmp_path / "c.json"
    cache = discovery.ModelCache(path, clock=lambda: T0)
    cache.save(document(schemas={"kling4_0": SCHEMAS["kling4_0"]}))
    before = path.read_bytes()
    assert cache.refresh(ScriptedCLI(models=[])) is False
    assert path.read_bytes() == before


# -- curated wins, aliases, not-listed --------------------------------------


def test_curated_wins_over_a_discovered_model_of_the_same_id():
    curated = {"x": catalog.ModelSpec(id="x", display="Hand checked", kind=catalog.IMAGE)}
    discovered = {"x": discovery.conservative_spec("x", {"type": "image"})}
    merged = discovery.merged(curated, discovered)
    assert merged["x"] is curated["x"]
    assert list(merged) == ["x"]


def test_the_alias_keeps_nano_banana_pro_from_being_offered_twice(tmp_path):
    cache = discovery.ModelCache(tmp_path / "c.json", clock=lambda: T0)
    cache.save(document(schemas={"nano_banana_pro": SCHEMAS["nano_banana_pro"]}))
    assert "nano_banana_pro" not in cache.specs(catalog.IMAGE, curated=CURATED_IDS)
    assert cache.curated_listed(["nano_banana_2"]) == {"nano_banana_2": True}
    assert cache.not_listed(["nano_banana_2"]) == []


def test_a_curated_id_the_cli_no_longer_lists_is_marked_not_hidden(tmp_path):
    models = [entry for entry in LIST if entry["job_type"] != "seedance_2_5"]
    write_home_cache(models=models)
    ctx, settings = cli_settings(tmp_path)
    assert "seedance_2_5" in settings.models(catalog.VIDEO)
    text = run(["models", catalog.VIDEO], ctx)
    assert f"Not listed by Higgsfield on {discovery.cache_date(T0)}: seedance_2_5" in text
    # And the row says where its id came from, right next to the curated ones.
    row = next(line for line in text.splitlines() if "seedance_2_5" in line and "[curated]" not in line)
    assert f"[not listed by Higgsfield on {discovery.cache_date(T0)}]" in row


def test_a_model_list_never_refreshed_marks_nothing_as_missing(tmp_path):
    cache = discovery.ModelCache(tmp_path / "c.json", clock=lambda: T0)
    assert cache.not_listed(["seedance_2_5"]) == []
    assert discovery.source_label(catalog.CLI_VIDEO_MODELS["seedance_2_5"], cache) == "curated"


# -- the model verbs ---------------------------------------------------------


def test_models_shows_curated_and_discovered_with_their_source(tmp_path):
    write_home_cache(schemas={"kling4_0": SCHEMAS["kling4_0"]})
    ctx, _ = cli_settings(tmp_path)
    text = run(["models"], ctx)
    assert "[curated]" in text
    assert "[discovered (unverified)]" in text
    assert "kling4_0" in text
    assert "have no schema cached yet" in text


def test_models_counts_every_advertised_id_when_all_schemas_are_cached(tmp_path):
    write_home_cache(schemas=SCHEMAS)
    ctx, _ = cli_settings(tmp_path)
    text = run(["models"], ctx)
    assert "125 models, 49 discovered ids offered here" in text
    assert "have no schema cached yet" not in text


def test_models_without_a_cache_points_at_the_refresh(tmp_path):
    ctx, _ = cli_settings(tmp_path)
    text = run(["models"], ctx)
    assert "No CLI model list cached yet" in text
    assert "--refresh" in text
    assert "kling4_0" not in text


def test_models_refresh_records_the_new_list(monkeypatch, tmp_path):
    monkeypatch.setattr(discovery, "cli_for", lambda settings: ScriptedCLI(version="1.2.2"))
    ctx, _ = cli_settings(tmp_path)
    text = run(["models", "--refresh"], ctx)
    assert "model list refreshed" in text
    assert "CLI 1.2.2" in text
    assert discovery.cache_path().exists()


def test_a_failed_refresh_leaves_the_cached_list_alone(monkeypatch, tmp_path):
    write_home_cache(fetched_at=0.0, schemas={"kling4_0": SCHEMAS["kling4_0"]})
    before = discovery.cache_path().read_bytes()
    failing = ScriptedCLI(
        list_error=errors.HiggsfieldError("No workspace selected", "workspace_missing")
    )
    monkeypatch.setattr(discovery, "cli_for", lambda settings: failing)
    ctx, _ = cli_settings(tmp_path)
    text = run(["models", "--refresh"], ctx)
    assert "did not answer" in text
    assert discovery.cache_path().read_bytes() == before


def test_a_refresh_off_the_cli_route_says_so(tmp_path):
    ctx, _ = cli_settings(tmp_path)
    ctx.values.update({"auth_mode": "api", "api_key": "abcdef12:secret"})
    text = run(["models", "--refresh"], ctx)
    assert "applies to the CLI route only" in text


def test_the_model_verb_accepts_a_discovered_id(tmp_path):
    write_home_cache(schemas={"kling4_0": SCHEMAS["kling4_0"]})
    ctx, _ = cli_settings(tmp_path)
    text = run(["model", catalog.VIDEO, "kling4_0"], ctx)
    assert ctx.writes["video_model"] == "kling4_0"
    assert "✓" in text and "discovered" in text


def test_the_model_verb_reads_a_missing_schema_once(monkeypatch, tmp_path):
    write_home_cache()
    cli = ScriptedCLI(schema=SCHEMAS["kling4_0"])
    monkeypatch.setattr(discovery, "cli_for", lambda settings: cli)
    ctx, _ = cli_settings(tmp_path)
    first = run(["model", catalog.VIDEO, "kling4_0"], ctx)
    second = run(["model", catalog.VIDEO, "kling4_0"], ctx)
    assert ctx.writes["video_model"] == "kling4_0"
    assert cli.calls == ["get kling4_0"]
    assert "discovered" in first and "discovered" in second


def test_the_model_verb_explains_why_an_excluded_id_is_not_selectable(tmp_path):
    write_home_cache()
    ctx, _ = cli_settings(tmp_path)
    text = run(["model", catalog.VIDEO, "sam_3_video"], ctx)
    assert "video_model" not in ctx.writes
    assert "video reference" in text


def test_the_model_verb_keeps_a_curated_id_off_the_discovery_path(monkeypatch, tmp_path):
    write_home_cache()
    cli = ScriptedCLI(schema=SCHEMAS["kling4_0"])
    monkeypatch.setattr(discovery, "cli_for", lambda settings: cli)
    ctx, _ = cli_settings(tmp_path)
    run(["model", catalog.IMAGE, "gpt_image_2_5"], ctx)
    assert ctx.writes["image_model"] == "gpt_image_2_5"
    assert cli.calls == []


# -- prepare(): what a generation reads -------------------------------------


def test_a_curated_generation_never_reads_the_cli(monkeypatch, tmp_path):
    cli = ScriptedCLI()
    monkeypatch.setattr(discovery, "cli_for", lambda settings: cli)
    _, settings = cli_settings(tmp_path)
    spec = settings.models(catalog.IMAGE)["gpt_image_2_5"]
    assert discovery.prepare(spec, settings) is spec
    assert cli.calls == []


def test_a_discovered_model_reads_its_schema_once(monkeypatch, tmp_path):
    write_home_cache()
    cli = ScriptedCLI(schema=SCHEMAS["kling4_0"])
    monkeypatch.setattr(discovery, "cli_for", lambda settings: cli)
    _, settings = cli_settings(tmp_path)
    prepared = discovery.prepare(settings.models(catalog.VIDEO)["kling4_0"], settings)
    assert prepared.resolutions == ("720p", "1080p", "4k")
    again = discovery.prepare(settings.models(catalog.VIDEO)["kling4_0"], settings)
    assert again is not prepared or again.resolutions == prepared.resolutions
    assert cli.calls == ["get kling4_0"]


def test_a_stale_cache_is_refreshed_before_a_discovered_model_runs(monkeypatch, tmp_path):
    write_home_cache(fetched_at=0.0)
    cli = ScriptedCLI(schema=SCHEMAS["kling4_0"])
    monkeypatch.setattr(discovery, "cli_for", lambda settings: cli)
    _, settings = cli_settings(tmp_path)
    discovery.prepare(settings.models(catalog.VIDEO)["kling4_0"], settings)
    assert cli.calls == ["list", "version", "get kling4_0"]


def test_a_fresh_cache_is_not_refreshed_again(monkeypatch, tmp_path):
    write_home_cache(schemas={"kling4_0": SCHEMAS["kling4_0"]})
    cli = ScriptedCLI()
    monkeypatch.setattr(discovery, "cli_for", lambda settings: cli)
    _, settings = cli_settings(tmp_path)
    discovery.prepare(settings.models(catalog.VIDEO)["kling4_0"], settings)
    assert cli.calls == []


def test_prepare_refuses_a_model_whose_schema_cannot_be_driven(monkeypatch, tmp_path):
    write_home_cache(models=[{"display_name": "Weird", "job_type": "weird", "type": catalog.IMAGE}])
    cli = ScriptedCLI(
        schema={"type": "image", "params": [{"name": "image_references", "type": "array"}], "rules": []}
    )
    monkeypatch.setattr(discovery, "cli_for", lambda settings: cli)
    _, settings = cli_settings(tmp_path)
    with pytest.raises(errors.HiggsfieldError) as caught:
        discovery.prepare(settings.models(catalog.IMAGE)["weird"], settings)
    assert caught.value.kind == "invalid_input"
    assert "no string prompt" in str(caught.value)


def test_prepare_is_a_no_op_when_discovery_is_off(tmp_path):
    write_home_cache(schemas={"kling4_0": SCHEMAS["kling4_0"]})
    _, settings = cli_settings(tmp_path, model_cache_ttl_hours=0)
    spec = settings.models(catalog.VIDEO)["seedance_2_5"]
    assert discovery.prepare(spec, settings) is spec
