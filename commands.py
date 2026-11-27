"""The user-facing surfaces: ``hermes higgsfield ...`` and ``/higgsfield ...``.

Both share :func:`dispatch`, so a verb behaves the same from a terminal and from
a chat. The wizard is the only thing that stays terminal-only: it prompts, and a
gateway or cron session has no one to answer (``/higgsfield setup`` therefore
points at the terminal command instead of blocking a bot).

Nothing here reads a secret: the key is written through Hermes' own env writer
and afterwards only ever shown masked.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from . import auto, discovery
from .auto import AUTO, AUTO_SUMMARY, QUALITY_LEVELS
from .catalog import IMAGE, VIDEO, ModelSpec, catalog
from .cli_runner import HiggsfieldCLI, Readiness
from .settings import API_KEY_ENV, CLI_LOGIN_SCOPE, MODES, Getter, Settings, mask_key

PLUGIN_KEY = "higgsfield"
DISCLAIMER = (
    "Every CLI/agent generation deducts plan credits at standard rates. "
    "Unlimited and free generations apply only on higgsfield.ai web. "
    "Higgsfield Developer Terms apply; you are responsible for what the agent generates."
)
_CONSOLE_URL = "https://console.higgsfield.ai"


def register(ctx: Any, get: Getter) -> None:
    """Wire the CLI subcommand and the slash command."""
    ctx.register_cli_command(
        PLUGIN_KEY,
        "Higgsfield image/video setup, status and model switching",
        _cli_setup,
        _cli_handler(ctx, get),
        description="Higgsfield providers: auth route, models, cost cap.",
    )
    ctx.register_command(
        PLUGIN_KEY,
        _slash_handler(ctx, get),
        description="Higgsfield: status, models, model <kind> <id>, mode <api|cli>",
        args_hint="<status|models|model|mode>",
        argument_mode="text",
    )


# -- entry points -----------------------------------------------------------


def _cli_setup(parser: Any) -> None:
    """``hermes higgsfield <verb>`` argument surface."""
    subs = parser.add_subparsers(dest="action")
    subs.add_parser("setup", help="Interactive wizard: route, key, models, provider")
    subs.add_parser("status", help="Show route, models, cap and provider selection")
    models = subs.add_parser("models", help="List the active route's models")
    models.add_argument("kind", nargs="?", choices=[IMAGE, VIDEO], default="")
    models.add_argument(
        "--refresh",
        action="store_true",
        help="CLI route: re-read `higgsfield model list --json` for discovered models",
    )
    model = subs.add_parser("model", help="Pin an image or video model, or auto")
    model.add_argument("kind", choices=[IMAGE, VIDEO])
    model.add_argument("model_id", help="A catalog id, or `auto` to let the router pick")
    auto_parser = subs.add_parser("auto", help="Explain what `auto` would pick")
    auto_subs = auto_parser.add_subparsers(dest="auto_action")
    explain = auto_subs.add_parser("explain", help="Show the filter, ladder order and pick")
    explain.add_argument("kind", choices=[IMAGE, VIDEO])
    explain.add_argument(
        "--reference", action="store_true", help="the request carries a source image"
    )
    explain.add_argument(
        "--audio", action="store_true", help="the video needs sound (ignored for images)"
    )
    explain.add_argument("--aspect", default="", help="a ratio such as 16:9, or landscape/square/portrait")
    explain.add_argument("--duration", type=int, default=None, help="clip length in seconds")
    explain.add_argument(
        "--quality", choices=list(QUALITY_LEVELS), default="standard",
        help="standard walks the ladder from the cheap end; high from the best end",
    )
    mode = subs.add_parser("mode", help="Force the api or cli route")
    mode.add_argument("name", choices=list(MODES))


def _cli_handler(ctx: Any, get: Getter) -> Callable[[Any], int]:
    def handler(args: Any) -> int:
        verb = getattr(args, "action", None) or "status"
        argv = _argv_from_args(verb, args)
        text = dispatch(argv, ctx=ctx, get=get, interactive=True)
        print(text)
        return 0 if not _failed(text) else 1

    return handler


def _slash_handler(ctx: Any, get: Getter) -> Callable[[str], str]:
    def handler(raw_args: str) -> str:
        argv = _split(raw_args) or ["status"]
        return dispatch(argv, ctx=ctx, get=get, interactive=False)

    return handler


def dispatch(
    argv: Sequence[str], *, ctx: Any, get: Getter, interactive: bool
) -> str:
    """Run one verb and return the text to show (never prints, never raises)."""
    verb = (argv[0] if argv else "status").strip().lower()
    rest = [part for part in argv[1:] if part]
    if verb in ("help", "-h", "--help"):
        return _help_text()  # needs no settings, so it works even when they cannot load
    settings = Settings.load(get)
    if verb == "status":
        return _status_text(settings)
    if verb == "models":
        return _models_text(settings, rest)
    if verb == "model":
        return _model_text(settings, rest, ctx)
    if verb == "auto":
        return _auto_text(settings, rest)
    if verb == "mode":
        return _mode_text(settings, rest, ctx)
    if verb == "setup":
        if not interactive:
            return (
                "The setup wizard needs a terminal: run `hermes higgsfield setup`.\n"
                "From chat you can use `/higgsfield mode api|cli` and "
                "`/higgsfield model image|video <id>`."
            )
        return _setup_text(ctx, get)
    return f"Unknown verb {verb!r}.\n\n{_help_text()}"


# -- read-only verbs --------------------------------------------------------


def _status_text(settings: Settings) -> str:
    mode, reason = settings.availability()
    lines = ["Higgsfield", ""]
    lines.append(f"Route: {mode or 'unavailable'} — {reason}")
    lines.append(f"Mode setting: {settings.auth_mode}")
    lines.append(f"API key: {settings.masked_key()}")
    lines.append(f"CLI binary: {settings.binary or '(not found on PATH)'}")
    for kind in (IMAGE, VIDEO):
        spec = settings.resolve_model(kind)
        lines.append(f"{kind.title()} model: {spec.id} — {spec.display}")
    usd = f"${settings.max_cost_usd:.2f}" if settings.max_cost_usd else "off"
    credits = (
        f"{settings.max_credits:g} credits" if settings.max_credits else "off"
    )
    lines.append(f"Cost cap: {usd} (API), {credits} (CLI) per generation")
    if settings.cap_error:
        lines.append(f"Cost cap ignored: {settings.cap_error}")
    lines.append(
        f"Timeouts: image {int(settings.image_timeout_s)}s, "
        f"video {int(settings.video_timeout_s)}s, CLI {int(settings.cli_timeout_s)}s"
    )
    if mode == "cli":
        lines.append(f"CLI login: {_cli_readiness_line(settings)}")
        lines += ["", DISCLAIMER, CLI_LOGIN_SCOPE]
    configured = _configured_providers()
    if configured:
        lines += [
            "",
            f"image_gen.provider: {configured.get('image') or '(unset)'}",
            f"video_gen.provider: {configured.get('video') or '(unset)'}",
        ]
    return "\n".join(lines)


def _models_text(settings: Settings, args: Sequence[str]) -> str:
    """``models [image|video] [--refresh]``: the catalog, with where each id came from."""
    refresh = "--refresh" in args
    words = [part for part in args if part != "--refresh"]
    bad = [word for word in words if word not in (IMAGE, VIDEO)]
    if bad:
        return f"Unknown kind {bad[0]!r}; use `image` or `video`."
    kind = words[0] if words else ""
    mode = settings.route_hint
    lines = [f"{kind or 'all'} models for the {mode} route", ""]
    if refresh:
        lines += [_refresh_line(settings), ""]
    cache = discovery.cache_for(settings) if mode == "cli" else None
    for one in [kind] if kind else [IMAGE, VIDEO]:
        lines.append(f"{one.title()}:")
        lines.append(f"  {_auto_line(settings, one)}")
        for spec in settings.models(one).values():
            star = not settings.wants_auto(one)
            lines.append(
                f"  {_model_line(spec, settings, star=star)}  "
                f"[{discovery.source_label(spec, cache)}]"
            )
        lines.append("")
    if mode == "cli":
        lines += _discovery_lines(cache)
        lines.append(DISCLAIMER)
    else:
        lines.append("API ids are model paths; CLI ids are job_set_type values.")
    return "\n".join(lines).rstrip()


def _refresh_line(settings: Settings) -> str:
    """Re-read the CLI model list once, reported as a line. Never raises."""
    if settings.model_cache_ttl_hours <= 0:
        return "• model discovery is off (model_cache_ttl_hours = 0); nothing was fetched"
    if settings.route_hint != "cli":
        return "• the API catalog is fixed; model discovery applies to the CLI route only"
    if not settings.binary:
        return "✗ not refreshed: the `higgsfield` binary was not found"
    cache = discovery.cache_for(settings)
    if not cache.refresh(discovery.cli_for(settings)):
        return "✗ the CLI did not answer `model list --json`; the cached list is unchanged"
    data = cache.read() or {}
    version = data.get("cli_version") or "version unknown"
    return (
        f"✓ model list refreshed: {len(cache.models())} models (CLI {version}),"
        f" cached {discovery.cache_date(cache.fetched_at())}"
    )


def _discovery_lines(cache: discovery.ModelCache | None) -> list[str]:
    """Where the CLI catalog came from, and what makes it grow."""
    if cache is None or not cache.enabled:
        return ["Model discovery is off (model_cache_ttl_hours = 0): the curated models above only."]
    data = cache.read()
    if data is None:
        return [
            "No CLI model list cached yet: `hermes higgsfield models --refresh` reads it "
            "(one free `model list --json`). Until then only the curated models are offered."
        ]
    curated = [*catalog("cli", IMAGE), *catalog("cli", VIDEO)]
    listed = cache.specs(IMAGE, curated=catalog("cli", IMAGE))
    listed.update(cache.specs(VIDEO, curated=catalog("cli", VIDEO)))
    pending = [model_id for model_id in listed if cache.schema(model_id) is None]
    lines = [
        f"CLI model list cached {discovery.cache_date(cache.fetched_at())} "
        f"(CLI {data.get('cli_version') or 'version unknown'}): {len(cache.models())} models,"
        f" {len(listed)} discovered ids offered here."
    ]
    if pending:
        lines.append(
            f"{len(pending)} of them have no schema cached yet, so only a prompt is "
            "offered until one is read: " + ", ".join(sorted(pending)[:6])
            + (" …" if len(pending) > 6 else "")
        )
    if not cache.is_fresh():
        lines.append(
            f"The cache is older than {cache.ttl_hours:g} h; `--refresh` re-reads it."
        )
    missing = cache.not_listed(curated)
    if missing:
        lines.append(
            f"Not listed by Higgsfield on {discovery.cache_date(cache.fetched_at())}: "
            f"{', '.join(missing)} (kept; still selectable)."
        )
    lines.append(
        "A discovered model's `model get` schema is read once, when it is selected or first used."
    )
    return lines


def _auto_line(settings: Settings, kind: str) -> str:
    """The ``auto`` row: first in the list, always present, marked when it is active."""
    chosen = "*" if settings.wants_auto(kind) else " "
    return f"{chosen} {AUTO}  —  {AUTO_SUMMARY[kind]}"


def _model_line(spec: ModelSpec, settings: Settings, *, star: bool = True) -> str:
    chosen = "*" if star and settings.resolve_model(spec.kind).id == spec.id else " "
    bits = [spec.display]
    if spec.speed:
        bits.append(spec.speed)
    features = []
    if "image" in spec.modalities:
        # Hermes' tool schema counts references on top of ``image_url``.
        extra = spec.extra_references
        features.append(f"image_url + {extra} refs" if extra else "image_url only")
    if spec.supports_audio:
        features.append("audio")
    if spec.supports_negative_prompt:
        features.append("negative prompt")
    if spec.verify_live:
        features.append("verify live")
    if features:
        bits.append(", ".join(features))
    return f"{chosen} {spec.id}  —  {' · '.join(bits)}"


# -- mutating verbs ---------------------------------------------------------


def _model_text(settings: Settings, rest: Sequence[str], ctx: Any) -> str:
    if len(rest) < 2:
        return "✗ Usage: `/higgsfield model image|video <id|auto>` (see `models`)."
    kind, model_id = rest[0].lower(), rest[1]
    if kind not in (IMAGE, VIDEO):
        return f"✗ Unknown kind {kind!r}; use `image` or `video`."
    mode = settings.route_hint
    if model_id.strip().lower() == AUTO:
        # `auto` is an entry beside the ids, not a catalog id: it never goes
        # through the model lookup (which would refuse it as unknown).
        ctx.set_config(f"{kind}_model", AUTO)
        text = (
            f"✓ {kind.title()} model set to {AUTO} — {AUTO_SUMMARY[kind]}.\n"
            "Takes effect on the next generation; no restart needed."
        )
        host = _host_model_note(settings, kind, AUTO, mode)
        return f"{text}\n{host}" if host else text
    models = settings.models(kind)
    if model_id not in models:
        known = ", ".join(sorted(models))
        note = _refusal_note(settings, model_id)
        return f"✗ {model_id!r} is not a {mode} {kind} model.{note} Known ids: {known}."
    spec = models[model_id]
    note = ""
    if getattr(spec, "discovered", False):
        # One `model get`, so the picker's controls match what will be sent.
        spec, note = _learn_model(settings, kind, model_id)
        if spec is None:
            return f"✗ {model_id!r} cannot be used through this plugin: {note} Nothing was set."
    ctx.set_config(f"{kind}_model", model_id)
    discovery_note = (
        " (discovered from the CLI list; not verified)" if getattr(spec, "discovered", False) else ""
    )
    text = (
        f"✓ {kind.title()} model set to {spec.id} — {spec.display}"
        f" ({mode} route{discovery_note}).\n"
        "Takes effect on the next generation; no restart needed."
    )
    host = _host_model_note(settings, kind, model_id, mode)
    tail = "\n".join(part for part in (note, host) if part)
    return f"{text}\n{tail}" if tail else text


_USAGE_AUTO = (
    "✗ Usage: `hermes higgsfield auto explain image|video [--reference] [--audio] "
    "[--aspect 16:9] [--duration 8] [--quality high]`."
)


def _auto_text(settings: Settings, rest: Sequence[str]) -> str:
    """``auto explain <kind> [flags]``: filter result, ladder order and pick.

    Pure like the router it explains: it reads the route's catalog and calls
    :func:`auto.choose`, the same function the providers use. No network, no
    spawn, no config write — so the output is a forecast, not a generation.
    """
    if not rest or rest[0].lower() != "explain":
        return _USAGE_AUTO
    words = list(rest[1:])
    kind = ""
    reference = audio = False
    aspect, quality = "", "standard"
    duration: int | None = None
    index = 0
    while index < len(words):
        word = words[index]
        option, separator, inline = word.partition("=")
        if separator and option in ("--aspect", "--duration", "--quality"):
            words[index : index + 1] = [option, inline]
            continue
        if word == "--reference":
            reference = True
        elif word == "--audio":
            audio = True
        elif word in ("--aspect", "--duration", "--quality"):
            if index + 1 >= len(words):
                return f"✗ {word} needs a value.\n{_USAGE_AUTO}"
            value = words[index + 1]
            index += 1
            if word == "--aspect":
                aspect = value
            elif word == "--duration":
                try:
                    duration = int(value)
                except ValueError:
                    return f"✗ --duration must be a whole number of seconds (got {value!r})."
            elif value not in QUALITY_LEVELS:
                return f"✗ --quality must be one of {', '.join(QUALITY_LEVELS)}."
            else:
                quality = value
        elif word in (IMAGE, VIDEO) and not kind:
            kind = word
        else:
            return f"✗ Unknown argument {word!r}.\n{_USAGE_AUTO}"
        index += 1
    if not kind:
        return _USAGE_AUTO

    requirements = auto.Requirements(
        needs_reference=reference, wants_audio=audio, aspect=aspect, duration_s=duration
    )
    candidates = settings.models(kind)
    choice = auto.choose(
        kind,
        requirements,
        candidates,
        cap_credits=settings.max_credits,
        cap_usd=settings.max_cost_usd,
        quality=quality,
    )
    ladder = auto.LADDERS[kind]
    caps = []
    if settings.max_credits:
        caps.append(f"max_credits {settings.max_credits:g}")
    if settings.max_cost_usd:
        caps.append(f"max_cost_usd ${settings.max_cost_usd:g}")
    end = "best end first" if quality == "high" else "cheap/fast end first"
    lines = [
        f"Auto router — {kind}, quality {quality} ({end})",
        f"Route: {settings.route_hint} — {len(candidates)} models in this catalog",
        f"Caps: {', '.join(caps) if caps else 'none (0 = off)'}",
        f"Request: {requirements.summary(kind)}",
    ]
    if kind == IMAGE and audio:
        lines.append("Note: audio is a video requirement; --audio changes nothing for images.")
    lines += ["", "Ladder (cheap/fast → best, this catalog only):"]
    for position, candidate in enumerate(choice.candidates, start=1):
        mark = "✓" if candidate.kept else "✗"
        detail = candidate.price if candidate.kept else candidate.dropped
        note = "" if candidate.rank < len(ladder) else "  (unranked: not on the ladder)"
        lines.append(f" {mark} {position:>3}. {candidate.model_id}  —  {detail}{note}")
    kept = sum(1 for candidate in choice.candidates if candidate.kept)
    lines += [
        "",
        f"{len(candidates)} models, {kept} kept, {len(choice.candidates) - kept} dropped.",
    ]
    if choice.refused:
        lines.append(f"Pick: none — {choice.refused}")
    else:
        lines.append(f"Pick: {choice.model_id} — {choice.reason}")
    return "\n".join(lines)


def _learn_model(settings: Settings, kind: str, model_id: str) -> tuple[ModelSpec | None, str]:
    """``(spec, note)`` after reading a discovered model's schema once, if it is missing.

    ``spec`` is ``None`` when the schema shows the plugin cannot drive the model
    (no string prompt, a required param it cannot fill); ``note`` then carries
    the reason and is an informational line otherwise.
    """
    cache = discovery.cache_for(settings)
    if not cache.enabled or cache.schema(model_id) is not None or not settings.binary:
        return settings.models(kind).get(model_id), ""
    schema = cache.ensure_schema(discovery.cli_for(settings), model_id)
    if schema is None:
        return (
            settings.models(kind).get(model_id),
            "Note: its parameter schema could not be read yet; it is read on the first generation.",
        )
    entry = cache.entry(model_id) or {
        "job_type": model_id, "type": kind, "display_name": model_id,
    }
    reason = discovery.unusable_reason(entry, schema)
    if reason:
        return None, reason + "."
    return discovery.derive_spec(model_id, entry, schema), ""


def _refusal_note(settings: Settings, model_id: str) -> str:
    """Why a listed id is not selectable, when the cache can say."""
    if settings.route_hint != "cli" or settings.model_cache_ttl_hours <= 0:
        return ""
    cache = discovery.cache_for(settings)
    entry = cache.entry(model_id)
    if entry is None:
        return ""
    excluded = discovery.EXCLUDED.get(model_id)
    if excluded:
        return (
            f" It needs {excluded}, which this plugin never sends, so the CLI would refuse it."
        )
    schema = cache.schema(model_id)
    if schema is not None:
        reason = discovery.unusable_reason(entry, schema)
        if reason:
            return f" Its schema says: {reason}."
    return ""


def _host_model_note(settings: Settings, kind: str, chosen: str, route: str) -> str:
    """One line when Hermes' ``<kind>_gen.model`` names another model of ours.

    That id wins over the plugin's ``<kind>_model`` (Hermes passes it to
    ``generate()``), so the user must hear that their pick will not run. The
    plugin never writes ``<kind>_gen.model`` itself.
    """
    host = settings.host_override(kind, route=route)
    if not host or host == chosen:
        return ""
    return (
        f"Note: Hermes' {kind}_gen.model is {host} (set via `hermes tools`) and takes "
        f"precedence over this setting. To run {chosen}, pick it in `hermes tools` → "
        f"{kind.title()} Generation, or run `hermes config set {kind}_gen.model {chosen}`."
    )


def _mode_text(settings: Settings, rest: Sequence[str], ctx: Any) -> str:
    if not rest:
        mode, reason = settings.availability()
        return f"Current route: {mode or 'unavailable'} — {reason}"
    name = rest[0].lower()
    if name not in MODES:
        return f"Unknown mode {name!r}; use one of: {', '.join(MODES)}."
    ctx.set_config("auth_mode", name)
    settings = Settings.load(ctx.get_config)
    mode, reason = settings.availability()
    lines = [f"✓ auth_mode set to {name}.", f"Route now: {mode or 'unavailable'} — {reason}"]
    if name == "cli":
        lines += ["", DISCLAIMER, CLI_LOGIN_SCOPE]
    if mode is None:
        lines.append("Fix: `hermes higgsfield setup`.")
    return "\n".join(lines)


# -- wizard -----------------------------------------------------------------


def _setup_text(ctx: Any, get: Getter) -> str:
    """Interactive wizard. Terminal only; every step is skippable."""
    if not _is_interactive():
        return (
            "The setup wizard needs an interactive terminal (stdin is not a TTY).\n"
            "Run `hermes higgsfield setup` from a shell, or use "
            "`hermes higgsfield mode api|cli` and `hermes higgsfield model ...`."
        )
    from hermes_cli.setup import prompt_choice

    settings = Settings.load(get)
    mode, reason = settings.availability()
    out = [
        "Higgsfield setup",
        f"Current route: {mode or 'unavailable'} — {reason}",
        "",
        "Routes:",
        "  1. Cloud API — prepaid USD credit on your Higgsfield account",
        "  2. Higgsfield CLI — plan credits, billed per generation, through the",
        "     CLI's own login",
        "  3. Auto — the API key when one is stored; never the CLI login",
        "",
        DISCLAIMER,
        CLI_LOGIN_SCOPE,
        "",
    ]
    # The picker order (api, cli, auto) is not MODES order (auto, api, cli).
    choices = ("api", "cli", "auto")
    default = choices.index(settings.auth_mode) if settings.auth_mode in choices else 2
    choice = prompt_choice(
        "Which route should Hermes use?",
        ["Cloud API (prepaid USD)", "Higgsfield CLI (plan credits)", "Auto"],
        default=default,
    )
    selected = choices[choice]
    ctx.set_config("auth_mode", selected)
    out.append(f"✓ auth_mode = {selected}")

    stored = False
    if selected in ("api", "auto"):
        line, stored = _maybe_store_key(settings)
        out.append(line)
    if selected == "cli":
        # Stored as `cli` above, explicitly: auto never uses the CLI login.
        out.append(_cli_check(settings))
        out.append(f"  {CLI_LOGIN_SCOPE}")

    had_key = settings.has_key
    settings = Settings.load(get)
    # `auto` only ever runs the API route, so it gets the API catalog whether or
    # not the freshly stored key is visible to the secret scope yet.
    route = "cli" if selected == "cli" else "api"
    if selected == "auto" and not (stored or had_key or settings.has_key):
        out.append(
            "• auto without a key: nothing runs until a key is stored. To use the "
            "Higgsfield CLI login instead, run `hermes higgsfield mode cli`."
        )
    if route == "cli":
        # One free `model list --json`, so the model list is not empty after setup.
        out.append(_refresh_line(settings))
    for kind in (IMAGE, VIDEO):
        out.append(_pick_model(ctx, settings, kind, route))
    out.append(_offer_provider_switch())
    out += ["", "Done. `hermes higgsfield status` shows the result."]
    return "\n".join(out)


def _maybe_store_key(settings: Settings) -> tuple[str, bool]:
    """``(report line, whether a new key was stored)``."""
    from hermes_cli.gateway_setup_wizard import save_env_values
    from hermes_cli.setup import prompt, prompt_yes_no

    if settings.has_key and not prompt_yes_no("An API key is already stored. Replace it?", default=False):
        return "• kept the stored API key", False
    if not prompt_yes_no(f"Store an API key now? (create one at {_CONSOLE_URL})", default=True):
        return "• skipped the API key; `hermes higgsfield mode cli` uses the CLI login (plan credits) instead", False
    value = prompt("Higgsfield API key (key_id:key_secret)", password=True).strip()
    if not value:
        return "• no key entered", False
    if ":" not in value:
        return "✗ that does not look like key_id:key_secret; nothing was saved", False
    save_env_values(**{API_KEY_ENV: value})
    return f"✓ stored {API_KEY_ENV} (masked as {mask_key(value)})", True


def _cli_check(settings: Settings) -> str:
    binary = settings.binary  # honours the cli_path setting, else PATH
    if not binary:
        where = (
            f"cli_path ({settings.cli_path}) is not an executable file"
            if settings.cli_path
            else "the `higgsfield` binary is not on PATH"
        )
        return (
            f"✗ {where}. Install it:\n"
            "  npm install -g @higgsfield/cli\n"
            "  higgsfield auth login"
        )
    cli = HiggsfieldCLI(binary)
    state = cli.readiness()
    if state.state == "ready":
        return f"✓ CLI found at {binary}, logged in with a workspace selected"
    if state.state == "not_ready":
        return f"✓ CLI found at {binary}; not ready — {state.detail}"
    return (
        f"✓ CLI found at {binary}; could not verify login ({state.detail}). "
        "Run `higgsfield auth login` if jobs fail."
    )


#: How long a readiness answer is reused. Status can be asked every turn (chat,
#: cron, gateway) while a probe spawns the CLI with a 25 s bound, so one free
#: ``model list --json`` per home per window is enough. A failed probe is cached
#: as "unknown" for the same window and never raised.
READINESS_TTL_S = 300.0
_READINESS_CACHE_NAME = "cli-readiness.json"


def _readiness_cache_path() -> Path:
    return discovery.cache_path().parent / _READINESS_CACHE_NAME


def _read_readiness_cache(path: Path, binary: str) -> Readiness | None:
    """A cached answer for this exact binary, or ``None`` when stale/unreadable."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(document, dict) or document.get("binary") != binary:
        return None
    checked_at = document.get("checked_at")
    if not isinstance(checked_at, (int, float)) or isinstance(checked_at, bool):
        return None
    if not 0 <= time.time() - checked_at < READINESS_TTL_S:
        return None
    state, detail = document.get("state"), document.get("detail")
    if state not in ("ready", "not_ready", "unknown"):
        return None
    return Readiness(str(state), str(detail or "")[:300])


def _write_readiness_cache(path: Path, binary: str, state: Readiness) -> None:
    """Best effort: an unwritable cache changes what status prints, nothing else."""
    document = {
        "checked_at": time.time(),
        "binary": binary,
        "state": state.state,
        "detail": state.detail[:300],
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(document) + "\n", encoding="utf-8")
    except OSError:
        pass


def _cli_readiness_line(settings: Settings) -> str:
    """One status line from a free, cached ``model list`` probe; never a trace, never a spend."""
    if not settings.binary:
        return "unknown — binary not found"
    path = _readiness_cache_path()
    state = _read_readiness_cache(path, settings.binary)
    if state is None:
        try:
            state = HiggsfieldCLI(settings.binary).readiness()
        except Exception as exc:  # noqa: BLE001 - a status read must never fail the turn
            state = Readiness("unknown", f"probe failed: {exc}")
        _write_readiness_cache(path, settings.binary, state)
    if state.state == "ready":
        return f"ready — {state.detail}"
    if state.state == "not_ready":
        return f"not ready: log in / pick a workspace — {state.detail}"
    return f"unknown — {state.detail}"


def _pick_model(ctx: Any, settings: Settings, kind: str, route: str | None = None) -> str:
    from hermes_cli.setup import prompt_choice

    mode = route or settings.route_hint
    specs = list(catalog(mode, kind).values())
    current = settings.resolve_model(kind, route=mode)
    labels = [f"{spec.id} — {spec.display}" for spec in specs]
    index = prompt_choice(
        f"Default {kind} model?",
        labels,
        default=next((i for i, s in enumerate(specs) if s.id == current.id), 0),
        description=f"Route: {mode}. Change later with `/higgsfield model {kind} <id>`.",
    )
    chosen = specs[index]
    ctx.set_config(f"{kind}_model", chosen.id)
    line = f"✓ {kind} model = {chosen.id} ({chosen.display})"
    note = _host_model_note(settings, kind, chosen.id, mode)
    return f"{line}\n  {note}" if note else line


def _offer_provider_switch() -> str:
    from hermes_cli.config import set_config_value
    from hermes_cli.setup import prompt_yes_no

    lines = []
    if prompt_yes_no(
        "Make Higgsfield the active image and video provider?", default=True,
        description="Sets image_gen.provider and video_gen.provider.",
    ):
        set_config_value("image_gen.provider", PLUGIN_KEY)
        set_config_value("video_gen.provider", PLUGIN_KEY)
        lines.append("✓ image_gen.provider and video_gen.provider = higgsfield")
    else:
        lines.append("• kept the current provider selection")
    return "\n".join(lines)


# -- helpers ----------------------------------------------------------------


def _help_text() -> str:
    return "\n".join(
        [
            "Higgsfield commands:",
            "  `hermes higgsfield setup`      wizard: route, key, models, provider",
            "  `hermes higgsfield status`     route, models, cap, provider selection",
            "  `hermes higgsfield models [image|video] [--refresh]`",
            "  `hermes higgsfield model image|video <id|auto>`",
            "  `hermes higgsfield auto explain image|video [--reference] [--audio]`",
            "  `hermes higgsfield mode api|cli|auto`",
            "",
            "The same verbs work in chat: `/higgsfield status`, `/higgsfield models video`,",
            "`/higgsfield model image gpt_image_2_5`, `/higgsfield model image auto`,",
            "`/higgsfield auto explain video --audio --duration 8`, `/higgsfield mode cli`.",
        ]
    )


def _argv_from_args(verb: str, args: Any) -> list[str]:
    if verb == "models":
        kind = getattr(args, "kind", "") or ""
        argv = [verb, kind] if kind else [verb]
        if getattr(args, "refresh", False):
            argv.append("--refresh")
        return argv
    if verb == "model":
        return [verb, getattr(args, "kind", ""), getattr(args, "model_id", "")]
    if verb == "auto":
        argv = [verb, getattr(args, "auto_action", "") or "", getattr(args, "kind", "") or ""]
        if getattr(args, "reference", False):
            argv.append("--reference")
        if getattr(args, "audio", False):
            argv.append("--audio")
        if getattr(args, "aspect", ""):
            argv += ["--aspect", args.aspect]
        if getattr(args, "duration", None) is not None:
            argv += ["--duration", str(args.duration)]
        if getattr(args, "quality", "standard") != "standard":
            argv += ["--quality", args.quality]
        return [part for part in argv if part]
    if verb == "mode":
        return [verb, getattr(args, "name", "")]
    return [verb]


def _split(raw: str) -> list[str]:
    return [part for part in (raw or "").replace("\n", " ").split(" ") if part.strip()]


def _failed(text: str) -> bool:
    return text.lstrip().startswith(("✗", "Unknown verb"))


def _configured_providers() -> dict[str, str]:
    """Current provider selection, read-only; ``{}`` when config is unavailable."""
    try:
        from hermes_cli.config import load_config_readonly

        config = load_config_readonly() or {}
    except (ImportError, OSError, ValueError):
        return {}
    image = config.get("image_gen") or {}
    video = config.get("video_gen") or {}
    return {
        "image": str((image or {}).get("provider") or ""),
        "video": str((video or {}).get("provider") or ""),
    }


def _is_interactive() -> bool:
    """A wizard needs a human: stdin must be a TTY (gateway/cron sessions are not)."""
    try:
        return bool(sys.stdin and sys.stdin.isatty())
    except (AttributeError, ValueError):
        return False
