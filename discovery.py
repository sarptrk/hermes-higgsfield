"""Live CLI model discovery: the CLI's model list and schemas, cached on disk.

The curated catalog is hand-checked and always wins, but the CLI lists many more
models than the plugin ships specs for. This module reads ``higgsfield model
list --json`` (one entry per ``job_type``) and, on demand, ``higgsfield model get
<id> --json`` (the model's params and its CEL ``rules``), keeps both in one JSON
file under the Hermes home, and derives a :class:`ModelSpec` from the schema
alone.

Three rules keep this predictable:

* **The cache, never a spawn, answers the cheap questions.** ``is_available()``,
  ``list_models()``, ``capabilities()``, ``get_setup_schema()`` and
  ``default_model()`` only ever read the file (fresh or stale). A spawn happens
  in ``hermes higgsfield models --refresh``, in ``hermes higgsfield setup`` on
  the CLI route, and lazily inside a CLI-route ``generate()`` when the cache is
  stale or missing.
* **A derived spec sends only what the schema names.** ``aspect_ratio`` /
  ``resolution`` / ``duration`` are advertised only as enums (a digit-only
  ``resolution`` cannot be sent: the CLI parses it as a number), the audio
  switch is ``generate_audio``/``sound``, source images map to ``start_image``
  or ``image_references`` when the schema has them, and no schema default is
  sent (the CLI applies its own) except the audio switch, which is sent off.
* **A refresh never raises into the host.** A missing binary, a logged-out CLI,
  a timeout or bad JSON keeps the stale cache (or the curated catalog only) and
  logs at debug.

CEL ``rules`` are not evaluated: the CLI is the authority on them, and when it
rejects a call its message surfaces as ``invalid_input``.
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .catalog import IMAGE, VIDEO, ModelSpec
from .cli_runner import HiggsfieldCLI
from .errors import HiggsfieldError

logger = logging.getLogger(__name__)

#: Cache file under the Hermes home; the directory is created on first write.
CACHE_RELPATH = ("cache", "higgsfield", "cli-models.json")
#: ``model list --json`` is one free call; ``model get`` is another.
LIST_TIMEOUT_S = 25.0
SCHEMA_TIMEOUT_S = 25.0
VERSION_TIMEOUT_S = 10.0
#: A schema that names ``image_references`` but states no cap on it: the plugin
#: offers one reference image and says so in the README (its own assumption).
ASSUMED_MAX_SOURCES = 1
#: Model types that can become a Hermes image/video model at all.
KINDS = (IMAGE, VIDEO)
#: Curated ids the CLI answers under another ``job_type``: ``model get
#: nano_banana_2`` returns ``nano_banana_pro``'s schema, and only the latter is in
#: the list. Without this the curated Nano Banana Pro row would read "not listed"
#: and ``nano_banana_pro`` would be offered a second time as discovered.
ALIASES: dict[str, str] = {"nano_banana_2": "nano_banana_pro"}
#: Listed models whose schema rules demand video or audio input the plugin never
#: sends. They could only ever fail at the CLI, so they are never offered.
EXCLUDED: dict[str, str] = {
    "ad_multiplier_v2": "exactly one video reference",
    "hf_mult_motion_control": "a video reference and a reference image",
    "hf_mult_motion_control_flash": "a video reference and a reference image",
    "hf_mult_replace_object": "a video reference and a reference image",
    "hf_mult_replace_object_flash": "a video reference and a reference image",
    "sam_3_video": "exactly one video reference",
    "intone": "audio references and a character image",
}
#: A CLI flag value that looks like a number is parsed as one, so a string param
#: whose enum is all digits cannot be sent (``--resolution 768`` fails live).
_NUMERIC = re.compile(r"^[+-]?\d+(\.\d+)?$")
#: The simple, unconditional ``size(params.image_references) <= N`` rule form.
_REFERENCE_CAP = re.compile(r"\s*size\(params\.image_references\)\s*<=\s*(\d+)\s*")


def _now() -> float:
    """Wall clock, in one place so tests can move it."""
    return time.time()


# -- cache location ----------------------------------------------------------


def cache_path(home: str | Path | None = None) -> Path:
    """``<hermes home>/cache/higgsfield/cli-models.json``.

    The home is the one Hermes itself resolves (``get_hermes_home``: the active
    profile, ``HERMES_HOME``, or the platform default), so the cache follows the
    profile like every other Hermes cache.
    """
    if home is not None:
        base = Path(home).expanduser()
    else:
        from hermes_constants import get_hermes_home

        base = Path(get_hermes_home())
    return base.joinpath(*CACHE_RELPATH)


def cli_for(settings: Any) -> HiggsfieldCLI:
    """The CLI discovery spawns, and the only one it ever spawns.

    One indirection so the tests can hand it a scripted binary: nothing else in
    this module builds a subprocess.
    """
    return HiggsfieldCLI(getattr(settings, "binary", None) or "")


# -- schema -> ModelSpec -----------------------------------------------------


def _types(param: Mapping[str, Any]) -> set[str]:
    """``"object|null"`` -> ``{"object"}``: the non-null half of a declared type."""
    return {part for part in str(param.get("type") or "").split("|") if part and part != "null"}


def _params(schema: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    params = schema.get("params")
    if not isinstance(params, list):
        return {}
    return {
        str(param["name"]): dict(param)
        for param in params
        if isinstance(param, Mapping) and param.get("name")
    }


def _enum(param: Mapping[str, Any] | None) -> tuple[str, ...]:
    if not param:
        return ()
    values = param.get("enum")
    if not isinstance(values, list):
        return ()
    return tuple(str(value) for value in values)


def _required_unfilled(params: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Required params with no default that are not ``prompt`` (Hermes fills that)."""
    return [
        name
        for name, param in params.items()
        if name != "prompt"
        and param.get("required")
        and param.get("default") is None
    ]


def unusable_reason(entry: Mapping[str, Any], schema: Mapping[str, Any] | None) -> str:
    """Why a listed model cannot be offered (``""`` when it can).

    Only the schema decides what the plugin can send: a model needs a string
    ``prompt`` and no required param (other than ``prompt``) that has no default,
    because the plugin never invents values the schema does not name.
    """
    if str(entry.get("type") or "") not in KINDS:
        return f"type {entry.get('type') or '?'} is not image or video"
    params = _params(schema or {})
    prompt = params.get("prompt")
    if prompt is None or "string" not in _types(prompt):
        return "no string prompt parameter"
    missing = _required_unfilled(params)
    if missing:
        return "required parameter(s) with no default: " + ", ".join(sorted(missing))
    return ""


def _reference_cap(schema: Mapping[str, Any]) -> int:
    """The smallest plain ``size(params.image_references) <= N`` a rule states.

    Only the simple unconditional form is read; a conditional or combined rule
    is ignored, and a model that states none gets :data:`ASSUMED_MAX_SOURCES`.
    """
    found = 0
    for rule in schema.get("rules") or []:
        cel = str((rule or {}).get("cel") or "") if isinstance(rule, Mapping) else ""
        match = _REFERENCE_CAP.fullmatch(cel)
        if match:
            value = int(match.group(1))
            found = min(found, value) if found else value
    return found


def _audio_switch(params: Mapping[str, Mapping[str, Any]]) -> tuple[str, str, str]:
    """``(flag, on, off)`` for the model's audio switch; ``("", "", "")`` if it has none."""
    for name in ("generate_audio", "sound"):
        param = params.get(name)
        if not param:
            continue
        types = _types(param)
        if "boolean" in types:
            return name, "true", "false"
        if "string" in types:
            enum = _enum(param)
            if all(value in enum for value in ("on", "off")):
                return name, "on", "off"
    return "", "", ""


#: ``aspect_ratio: auto`` is refused unless the call carries a reference, so a
#: discovered model never offers it (live check, 2026-11-27).
_AUTO_ASPECT = "auto"
#: The ``mode`` values that let a model take reference media, most specific
#: first. Only the schema's own enum decides which one a model gets.
_REFERENCE_MODES = ("omni_reference", "image-to-video")


def _reference_mode(params: Mapping[str, Any]) -> dict[str, Any]:
    """``{"mode": <value>}`` when the schema names a reference-capable mode.

    Sent only when the call carries source images (``ModelSpec.reference_params``),
    because the text-only default refuses them: ``mode 't2v' does not accept
    reference media``.
    """
    values = [str(value) for value in _enum(params.get("mode"))]
    for candidate in _REFERENCE_MODES:
        if candidate in values:
            return {"mode": candidate}
    return {}


def derive_spec(model_id: str, entry: Mapping[str, Any], schema: Mapping[str, Any]) -> DiscoveredSpec:
    """A :class:`ModelSpec` from one ``model get`` schema, and nothing else.

    Everything advertised is provable from the schema: an enum, a boolean, a
    named media param. Duration is advertised only from an integer ``duration``
    enum; without one its server-side bounds are unknown, so no duration is
    advertised or sent. A source image goes to ``start_image`` when the schema
    names it, else to ``image_references``.
    """
    params = _params(schema)
    kind = str(entry.get("type") or schema.get("type") or "")
    has_start = "start_image" in params
    has_refs = "image_references" in params
    sources = 0
    if has_start:
        sources = 1
    elif has_refs:
        sources = _reference_cap(schema) or ASSUMED_MAX_SOURCES
    durations: tuple[int, ...] = ()
    if kind != IMAGE and "integer" in _types(params.get("duration") or {}):
        values = []
        for value in _enum(params.get("duration")):
            try:
                values.append(int(value))
            except ValueError:
                continue
        durations = tuple(sorted(set(values)))
    flag, _on, off = _audio_switch(params)
    resolutions = tuple(
        value for value in _enum(params.get("resolution")) if not _NUMERIC.match(value)
    )
    return DiscoveredSpec(
        id=model_id,
        display=str(entry.get("display_name") or model_id),
        kind=kind if kind in KINDS else IMAGE,
        aspect_ratios=tuple(
            value for value in _enum(params.get("aspect_ratio")) if value != _AUTO_ASPECT
        ),
        modalities=("text", "image") if sources else ("text",),
        max_reference_images=sources,
        resolutions=resolutions,
        durations=durations,
        supports_audio=bool(flag),
        supports_seed="integer" in _types(params.get("seed") or {}),
        supports_negative_prompt="string" in _types(params.get("negative_prompt") or {}),
        params={flag: off} if flag else {},
        reference_params=_reference_mode(params),
        strengths=(
            "Discovered from the CLI model list; parameters from "
            "`higgsfield model get`, not verified by the plugin."
        ),
        cli_video_start=has_start,
    )


def conservative_spec(model_id: str, entry: Mapping[str, Any]) -> DiscoveredSpec:
    """What a listed model gets before its schema is fetched: text only, no flags.

    ``capabilities()`` reports this for a discovered model whose schema is not
    cached yet, so the host never offers a control the plugin cannot send.
    """
    kind = str(entry.get("type") or "")
    return DiscoveredSpec(
        id=model_id,
        display=str(entry.get("display_name") or model_id),
        kind=kind if kind in KINDS else IMAGE,
        modalities=("text",),
        strengths=(
            "Discovered from the CLI model list; its schema is not cached yet, so "
            "only a prompt is offered until it is (reading it happens when the "
            "model is selected or first used)."
        ),
    )


@dataclass(eq=False)
class DiscoveredSpec(ModelSpec):
    """A model the plugin did not hand-check, plus what its schema says to send.

    ``cli_video_start``: the schema names ``start_image``, so the first source
    image goes out as ``--start-image``; otherwise every source goes out as
    ``--image-references`` (a video model that only takes references).
    """

    discovered: bool = True
    cli_video_start: bool = True


def advertised(
    models: Iterable[Mapping[str, Any]],
    schemas: Mapping[str, Mapping[str, Any]],
    curated: Iterable[str] = (),
) -> list[dict[str, Any]]:
    """``[{id, display, kind}]`` for every advertised discovered model.

    Advertised = listed, image or video, not curated (nor an alias target of a
    curated id), not in :data:`EXCLUDED`, with a schema the plugin can drive.
    """
    skip = _curated_and_targets(curated)
    out: list[dict[str, Any]] = []
    for entry in models:
        model_id = str(entry.get("job_type") or "")
        schema = schemas.get(model_id)
        if not model_id or model_id in skip or schema is None or model_id in EXCLUDED:
            continue
        if unusable_reason(entry, schema):
            continue
        out.append(
            {
                "id": model_id,
                "display": str(entry.get("display_name") or model_id),
                "kind": str(entry.get("type")),
            }
        )
    return out


def _curated_and_targets(curated: Iterable[str]) -> set[str]:
    """Curated ids plus the CLI ids they are answered under (``nano_banana_pro``)."""
    ids = set(curated)
    return ids | {ALIASES[model_id] for model_id in ids if model_id in ALIASES}


# -- the cache ---------------------------------------------------------------


class ModelCache:
    """One JSON file: the model list, per-model schemas, and when they were fetched.

    Reads are tolerant (a missing, corrupt or wrong-shape file is ``None``, never
    an exception); writes are atomic (temp file in the same directory, then
    ``os.replace``) so a crash mid-write cannot leave half a file behind.
    """

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        ttl_hours: float = 24.0,
        clock: Callable[[], float] = _now,
    ) -> None:
        self.path = Path(path) if path is not None else cache_path()
        self.ttl_hours = max(0.0, float(ttl_hours or 0.0))
        self.clock = clock
        self._stamp: tuple[float, int, int] | None = None
        self._data: dict[str, Any] | None = None

    # -- reading ------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        """``model_cache_ttl_hours = 0`` turns discovery off (curated catalog only)."""
        return self.ttl_hours > 0

    def read(self) -> dict[str, Any] | None:
        """The cached document, or ``None`` when it is absent, wrong-shaped or unreadable."""
        try:
            stat = self.path.stat()
        except OSError:
            return None
        stamp = (stat.st_mtime, stat.st_size, stat.st_ino)
        if stamp == self._stamp:
            return self._data
        data = _load(self.path)
        self._stamp, self._data = stamp, data
        return data

    def fetched_at(self) -> float | None:
        data = self.read()
        value = data.get("fetched_at") if data else None
        return float(value) if isinstance(value, (int, float)) else None

    def is_fresh(self) -> bool:
        """A cache younger than ``ttl_hours``; ``False`` when discovery is off."""
        if not self.enabled:
            return False
        fetched = self.fetched_at()
        return fetched is not None and self.clock() - fetched < self.ttl_hours * 3600.0

    def models(self) -> list[dict[str, Any]]:
        """Every listed model (``{display_name, job_type, type}``); ``[]`` without a cache."""
        data = self.read() or {}
        models = data.get("models")
        return [dict(entry) for entry in models or [] if isinstance(entry, Mapping)]

    def entry(self, model_id: str) -> dict[str, Any] | None:
        for entry in self.models():
            if entry.get("job_type") == model_id:
                return entry
        return None

    def schemas(self) -> dict[str, dict[str, Any]]:
        """``{id: schema}`` for every schema fetched so far."""
        data = self.read() or {}
        schemas = data.get("schemas")
        return {
            str(key): dict(value)
            for key, value in (schemas or {}).items()
            if isinstance(value, Mapping)
        }

    def schema(self, model_id: str) -> dict[str, Any] | None:
        return self.schemas().get(model_id)

    # -- the plugin's view ---------------------------------------------------

    def curated_listed(self, curated: Iterable[str]) -> dict[str, bool]:
        """``{curated id: whether the last successful list names it}``.

        An alias counts as listed; with no cache at all nothing is marked, so a
        never-refreshed install shows no "not listed" rows.
        """
        data = self.read()
        if data is None:
            return {model_id: True for model_id in curated}
        listed = {entry.get("job_type") for entry in self.models()}
        return {
            model_id: model_id in listed or ALIASES.get(model_id, "") in listed
            for model_id in curated
        }

    def not_listed(self, curated: Iterable[str]) -> list[str]:
        return [model_id for model_id, ok in self.curated_listed(curated).items() if not ok]

    def specs(self, kind: str, curated: Iterable[str] = ()) -> dict[str, ModelSpec]:
        """Discovered specs for one media kind, from the cached list and schemas."""
        if not self.enabled:
            return {}
        skip = _curated_and_targets(curated)
        out: dict[str, ModelSpec] = {}
        schemas = self.schemas()
        for entry in self.models():
            model_id = str(entry.get("job_type") or "")
            if not model_id or model_id in skip or model_id in out:
                continue
            if str(entry.get("type") or "") != kind or model_id in EXCLUDED:
                continue
            schema = schemas.get(model_id)
            if schema is None:
                out[model_id] = conservative_spec(model_id, entry)
            elif not unusable_reason(entry, schema):
                out[model_id] = derive_spec(model_id, entry, schema)
        return out

    def known(self, model_id: str) -> bool:
        """Is ``model_id`` in the cached list (advertised or not)?"""
        return self.enabled and self.entry(model_id) is not None

    # -- writing ------------------------------------------------------------

    def save(self, data: Mapping[str, Any]) -> bool:
        """Write atomically; ``False`` (and a debug line) when the disk refuses."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle, temp = tempfile.mkstemp(
                prefix="cli-models.", suffix=".json", dir=str(self.path.parent)
            )
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as stream:
                    json.dump(dict(data), stream, ensure_ascii=False, indent=1, sort_keys=True)
                    stream.write("\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp, self.path)
            except BaseException:
                with _quiet_unlink(temp):
                    pass
                raise
        except OSError as exc:
            logger.debug("Higgsfield model cache not written (%s)", exc)
            return False
        self._stamp = None
        return True

    def store_schema(self, model_id: str, schema: Mapping[str, Any]) -> bool:
        """Add or replace one schema, keeping everything else in the file."""
        data = self.read()
        if data is None:
            return False
        schemas = dict(data.get("schemas") or {})
        schemas[model_id] = _trim_schema(schema)
        data["schemas"] = schemas
        return self.save(data)

    # -- spawning -----------------------------------------------------------

    def refresh(self, cli: Any) -> bool:
        """Re-fetch the list (and the CLI version) once; ``False`` on any failure.

        ``cli`` is a :class:`~.cli_runner.HiggsfieldCLI`. Every failure mode — a
        missing binary, a logged-out CLI, exit 4 (no workspace), a timeout, bad
        JSON — keeps whatever the file already holds and is logged at debug.
        """
        if not self.enabled:
            return False
        try:
            models = cli.list_models(timeout_s=LIST_TIMEOUT_S)
        except HiggsfieldError as exc:
            logger.debug("Higgsfield model list not refreshed: %s", exc)
            return False
        if not models:
            logger.debug("Higgsfield model list returned nothing; keeping the cache")
            return False
        version = ""
        try:
            version = cli.version(timeout_s=VERSION_TIMEOUT_S) or ""
        except HiggsfieldError as exc:
            logger.debug("Higgsfield CLI version not read: %s", exc)
        previous = self.read() or {}
        schemas = {
            key: value
            for key, value in (previous.get("schemas") or {}).items()
            if isinstance(value, Mapping)
        }
        if version and previous.get("cli_version") and version != previous["cli_version"]:
            # A schema recorded by another CLI build may describe other params.
            logger.debug("Higgsfield CLI changed to %s; dropping cached schemas", version)
            schemas = {}
        return self.save(
            {
                "fetched_at": self.clock(),
                "cli_version": version or str(previous.get("cli_version") or ""),
                "models": [_trim_entry(entry) for entry in models],
                "schemas": schemas,
            }
        )

    def ensure_schema(self, cli: Any, model_id: str) -> dict[str, Any] | None:
        """Fetch one ``model get`` schema and cache it; ``None`` when the CLI refuses.

        The schema is returned even when it could not be cached, so the caller can
        use it for this call; the next call simply reads it again.
        """
        cached = self.schema(model_id)
        if cached is not None:
            return cached
        try:
            raw = cli.model_schema(model_id, timeout_s=SCHEMA_TIMEOUT_S)
        except HiggsfieldError as exc:
            logger.debug("Higgsfield schema for %s not fetched: %s", model_id, exc)
            return None
        schema = _trim_schema(raw or {})
        if not _schema_ok(schema):
            logger.debug("Higgsfield schema for %s has an unexpected shape", model_id)
            return None
        self.store_schema(model_id, schema)
        return schema


class _quiet_unlink:
    """``with`` block that removes a temp file and ignores a missing one."""

    def __init__(self, path: str) -> None:
        self.path = path

    def __enter__(self) -> None:
        return None

    def __exit__(self, *exc: object) -> bool:
        try:
            os.unlink(self.path)
        except OSError:
            pass
        return False


def _load(path: Path) -> dict[str, Any] | None:
    """Parse and shape-check the cache file; anything unexpected is ``None``."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    fetched = raw.get("fetched_at")
    if not isinstance(fetched, (int, float)) or isinstance(fetched, bool):
        return None
    if not math.isfinite(float(fetched)):
        return None
    models = raw.get("models")
    if not isinstance(models, list):
        return None
    for entry in models:
        if not isinstance(entry, Mapping) or not str(entry.get("job_type") or ""):
            return None
        if not isinstance(entry.get("type"), str):
            return None
    schemas = raw.get("schemas") if raw.get("schemas") is not None else {}
    if not isinstance(schemas, Mapping):
        return None
    return {
        "fetched_at": float(fetched),
        "cli_version": str(raw.get("cli_version") or ""),
        "models": [_trim_entry(entry) for entry in models],
        "schemas": {
            str(key): dict(value) for key, value in schemas.items() if isinstance(value, Mapping)
        },
    }


def _trim_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only the three fields the plugin uses: no account data, no surprises."""
    return {
        "display_name": str(entry.get("display_name") or entry.get("job_type") or ""),
        "job_type": str(entry.get("job_type") or ""),
        "type": str(entry.get("type") or ""),
    }


def _trim_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """The schema fields the plugin reads, so the cache stays small and predictable."""
    params: list[dict[str, Any]] = []
    declared = schema.get("params")
    for param in declared if isinstance(declared, list) else []:
        if not isinstance(param, Mapping) or not param.get("name"):
            continue
        kept = {
            key: param[key]
            for key in ("name", "type", "default", "required")
            if key in param
        }
        if isinstance(param.get("enum"), list):
            kept["enum"] = list(param["enum"])
        params.append(kept)
    rules = [
        {"cel": str(rule.get("cel") or ""), "message": str(rule.get("message") or "")}
        for rule in schema.get("rules") or []
        if isinstance(rule, Mapping) and rule.get("cel")
    ]
    return {
        "display_name": str(schema.get("display_name") or ""),
        "job_type": str(schema.get("job_type") or ""),
        "type": str(schema.get("type") or ""),
        "params": params,
        "rules": rules,
    }


def _schema_ok(schema: Mapping[str, Any]) -> bool:
    """A schema the plugin can read: a list of named params, and nothing exotic."""
    params = schema.get("params")
    if not isinstance(params, list):
        return False
    return all(
        isinstance(param, Mapping) and bool(param.get("name")) for param in params
    )


# -- the plugin-facing helpers ----------------------------------------------


def cache_for(settings: Any, *, clock: Callable[[], float] = _now) -> ModelCache:
    """The cache a settings snapshot selects (its TTL, its Hermes home)."""
    return ModelCache(ttl_hours=getattr(settings, "model_cache_ttl_hours", 24.0), clock=clock)


def merged(
    curated: dict[str, ModelSpec], discovered: Mapping[str, ModelSpec]
) -> dict[str, ModelSpec]:
    """Curated first (it always wins), then discovered ids not already there."""
    out = dict(curated)
    for model_id, spec in discovered.items():
        out.setdefault(model_id, spec)
    return out


def cache_date(stamp: float | None) -> str:
    if stamp is None:
        return "an earlier refresh"
    return time.strftime("%Y-%m-%d", time.localtime(stamp))


def source_label(spec: ModelSpec, cache: ModelCache | None) -> str:
    """``curated`` / ``discovered (unverified)`` / ``not listed ... `` for the models table."""
    if getattr(spec, "discovered", False):
        return "discovered (unverified)"
    if cache is None or cache.read() is None:
        return "curated"
    if cache.curated_listed([spec.id]).get(spec.id, True):
        return "curated"
    return f"not listed by Higgsfield on {cache_date(cache.fetched_at())}"


def prepare(spec: ModelSpec, settings: Any) -> ModelSpec:
    """The spec a CLI-route generation should use, reading what it needs first.

    * discovery off (``model_cache_ttl_hours = 0``): the spec is returned as given;
    * a **curated** spec: returned untouched — nothing about it depends on the
      CLI list, so a generation never spends a call on discovery;
    * a **discovered** spec: one ``model list --json`` if the cache is older than
      the TTL, then one ``model get`` if its schema is not cached, so the call is
      built from the schema the CLI reported rather than a guess.

    A refresh failure is only a debug line (the stale cache or the curated
    catalog stands). A discovered model whose schema turns out to be unusable is
    an ``invalid_input``: the plugin cannot build a call the CLI would accept.
    """
    cache = cache_for(settings)
    if not cache.enabled or not getattr(spec, "discovered", False):
        return spec
    if not getattr(settings, "binary", None):
        return spec
    if not cache.is_fresh():
        cache.refresh(cli_for(settings))
    if cache.schema(spec.id) is not None:
        return spec
    schema = cache.ensure_schema(cli_for(settings), spec.id)
    if schema is None:
        return spec
    entry = cache.entry(spec.id) or {
        "job_type": spec.id,
        "type": spec.kind,
        "display_name": spec.display,
    }
    reason = unusable_reason(entry, schema)
    if reason:
        raise HiggsfieldError(
            f"{spec.id} cannot be used through this plugin: {reason}. Nothing was sent.",
            "invalid_input",
            hint="Pick another model with `hermes higgsfield models`.",
        )
    return derive_spec(spec.id, entry, schema)


__all__ = [
    "ALIASES",
    "ASSUMED_MAX_SOURCES",
    "CACHE_RELPATH",
    "DiscoveredSpec",
    "EXCLUDED",
    "ModelCache",
    "advertised",
    "cache_date",
    "cache_for",
    "cache_path",
    "cli_for",
    "conservative_spec",
    "derive_spec",
    "merged",
    "prepare",
    "source_label",
    "unusable_reason",
]
