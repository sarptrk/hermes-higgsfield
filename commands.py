"""The user-facing surfaces: ``hermes higgsfield ...`` and ``/higgsfield ...``.

Both share :func:`dispatch`, so a verb behaves the same from a terminal and from
a chat. The wizard is the only thing that stays terminal-only: it prompts, and a
gateway or cron session has no one to answer (``/higgsfield setup`` therefore
points at the terminal command instead of blocking a bot).

Nothing here reads a secret: the key is written through Hermes' own env writer
and afterwards only ever reported as stored or not set.
"""

from __future__ import annotations

import json
import re
import sys
import textwrap
import time
from collections.abc import Callable, Mapping, Sequence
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
    doctor = subs.add_parser("doctor", help="Preflight: key, CLI, login, cache, caps, models")
    doctor.add_argument(
        "--refresh",
        action="store_true",
        help="CLI route: also re-read the free `higgsfield model list --json`",
    )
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
        "--quality", choices=list(QUALITY_LEVELS), default=None,
        help="standard walks the ladder from the cheap end; high from the best end "
             "(default: the auto_quality setting)",
    )
    mode = subs.add_parser("mode", help="Force the api or cli route")
    mode.add_argument("name", choices=list(MODES))


def _cli_handler(ctx: Any, get: Getter) -> Callable[[Any], int]:
    def handler(args: Any) -> int:
        verb = getattr(args, "action", None) or "status"
        argv = _argv_from_args(verb, args)
        text = dispatch(argv, ctx=ctx, get=get, interactive=True)
        print(text)
        if verb == "doctor":
            return 0 if _doctor_passed(text) else 1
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
    if verb == "doctor":
        return _doctor_text(settings, rest, get)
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
    lines.append(f"API key: {_key_state(settings)}")
    lines.append(f"CLI binary: {settings.binary or '(not found on PATH)'}")
    for kind in (IMAGE, VIDEO):
        if settings.wants_auto(kind):
            # The empty-request pick, computed exactly as `generate()` would: no
            # `default_model()` here, because that answers "auto" once the router
            # owns the default (A9/S3). Each route caps only its own currency.
            route = settings.route_hint
            pick = auto.choose(
                kind,
                auto.Requirements(),
                settings.models(kind),
                cap_credits=settings.max_credits if route == "cli" else None,
                cap_usd=settings.max_cost_usd if route == "api" else None,
                quality=settings.auto_quality,
            )
            lines.append(
                f"{kind.title()} model: auto (picked per request) — "
                f"`hermes higgsfield auto explain {kind}` for the reasoning"
            )
            if pick.model_id:
                lines.append(f"{kind.title()} pick (empty request): {pick.model_id}")
            else:
                lines.append(f"{kind.title()} pick (empty request): none — {pick.reason}")
        else:
            spec = settings.resolve_model(kind)
            lines.append(f"{kind.title()} model: {spec.id} — {spec.display}")
    usd = f"${settings.max_cost_usd:.2f}" if settings.max_cost_usd else "off"
    credits = (
        f"{settings.max_credits:g} credits" if settings.max_credits else "off"
    )
    if settings.cap_error:
        # C8: a cap that cannot be read blocks every paid path; calling it
        # "ignored" would describe a guard that has stopped protecting.
        lines.append(
            f"Cost cap: BROKEN — {settings.cap_error}; "
            "every paid generation is refused until fixed"
        )
    else:
        lines.append(f"Cost cap: {usd} (API), {credits} (CLI) per generation")
    lines.append(
        f"Timeouts: image {int(settings.image_timeout_s)}s, "
        f"video {int(settings.video_timeout_s)}s, CLI {int(settings.cli_timeout_s)}s"
    )
    # Only on the CLI route: a probe spawns a process, and the API route never
    # uses that login (SF4). A box with no CLI at all already reads
    # ``CLI binary: (not found on PATH)`` above, so a second "not found" line
    # would be noise on a route that cannot reach it anyway.
    readiness = _cli_readiness(settings) if mode == "cli" else None
    if mode == "cli":
        lines.append(_login_line(readiness))
        lines += ["", DISCLAIMER, CLI_LOGIN_SCOPE]
    configured = _configured_providers()
    if configured:
        lines += [
            "",
            f"image_gen.provider: {configured.get('image') or '(unset)'}",
            f"video_gen.provider: {configured.get('video') or '(unset)'}",
        ]
    lines += ["", _next_line(settings, mode, readiness)]
    return "\n".join(_wrap(line) for line in lines)


def _key_state(settings: Settings) -> str:
    """``stored`` or ``not set``: never the key, not even a mask (first-run clarity)."""
    if settings.has_key:
        return "stored"
    if settings.secret_error:
        return f"unavailable — {settings.secret_error}"
    return "not set"


def _login_line(readiness: Readiness | None) -> str:
    """``CLI login: ready`` / ``not logged in`` / ``not found``, then the why.

    One of three words always comes first, so the state is readable at a glance;
    a probe that could not answer counts as not logged in, because nothing can
    generate through that CLI either way, and its detail follows the dash.
    """
    if readiness is None:
        return "CLI login: not found"
    detail = readiness.detail.strip()
    if readiness.state == "ready":
        return "CLI login: ready"
    if readiness.state == "not_ready":
        return f"CLI login: not logged in — {detail}" if detail else "CLI login: not logged in"
    note = f"could not verify: {detail}" if detail else "could not verify"
    return f"CLI login: not logged in — {note}"


def _next_line(settings: Settings, mode: str | None, readiness: Readiness | None) -> str:
    """The one line that tells a new install what to run: exactly one command."""
    return f"Next: {_next_step(settings, mode, readiness)}"


def _next_step(settings: Settings, mode: str | None, readiness: Readiness | None) -> str:
    """The single command that moves this install forward, by what is missing."""
    if mode == "cli":
        if readiness is not None and readiness.state == "not_ready":
            return "higgsfield auth login"
        return "hermes higgsfield models"
    if mode == "api":
        return "hermes higgsfield models"
    if settings.auth_mode == "cli":
        # Forced CLI route with no binary: nothing else can work before this.
        return "npm install -g @higgsfield/cli"
    # Nothing configured (no key, no binary), or auto with a CLI but no key.
    return "hermes higgsfield setup"


#: Room for a terminal and a chat bubble alike; a status line stays one glance.
WRAP_COLUMNS = 96
#: Stands in for a space inside a backticked command while a line is folded, so a
#: command is never split across two lines.
_COMMAND_SPACE = "\x00"


def _wrap(line: str, *, indent: str = "  ") -> str:
    """Fold one status/doctor line to :data:`WRAP_COLUMNS`, keeping commands whole."""
    if len(line) <= WRAP_COLUMNS:
        return line
    atoms = re.sub(r"`[^`]*`", lambda m: m.group(0).replace(" ", _COMMAND_SPACE), line)
    # Keep `— fix:` glued to the command that follows it, never dangling at a break.
    atoms = atoms.replace(" — fix: ", f" —{_COMMAND_SPACE}fix:{_COMMAND_SPACE}")
    folded = textwrap.wrap(
        atoms,
        width=WRAP_COLUMNS,
        subsequent_indent=indent,
        break_long_words=False,
        break_on_hyphens=False,
    )
    return "\n".join(part.replace(_COMMAND_SPACE, " ") for part in folded)


# -- doctor -----------------------------------------------------------------

#: Marks: a broken check, a warning, a pass. Only ``CROSS`` sets the exit code.
CROSS, WARN, TICK = "✗", "!", "✓"


def _doctor_text(settings: Settings, args: Sequence[str], get: Getter) -> str:
    """A preflight: one independent line per check, with its verdict and its fix.

    Free by construction. The only subprocesses it can start are the CLI's own
    free reads — ``model list --json`` (the readiness probe, cached five minutes)
    and ``higgsfield --version``, plus one more ``model list`` with ``--refresh``.
    Nothing is generated, no credit is spent, and no check depends on another.
    """
    cache = discovery.cache_for(settings)
    refreshed = _doctor_refresh(settings) if "--refresh" in args else ""
    lines = [
        "Higgsfield doctor",
        "",
        *([refreshed, ""] if refreshed else []),
        _check_key(Settings.load(_api_route(get)), settings.route_hint),
        _check_binary(settings, cache),
        _check_login(settings, _cli_readiness(settings)),
        _check_cache(settings, cache),
        _check_caps(settings),
        _check_model(settings, IMAGE),
        _check_model(settings, VIDEO),
    ]
    broken = sum(1 for line in lines if line.startswith(CROSS))
    warnings = sum(1 for line in lines if line.startswith(WARN))
    lines += ["", _doctor_summary(broken, warnings)]
    return "\n".join(_wrap(line) for line in lines)


def _doctor_refresh(settings: Settings) -> str:
    """``--refresh``: at most one free ``model list --json``, reported as a line.

    C14: off the CLI route, with discovery off or with no binary this is a
    no-op, and the line says so instead of leaving the flag silently ignored.
    """
    return _refresh_line(settings)


def _api_route(get: Getter) -> Getter:
    """``get`` with ``auth_mode`` read as ``api``, so the key is read on any route.

    ``Settings.load`` skips the secret scope on the CLI route (the CLI bills the
    plan, not the key); doctor still has to say whether a key is stored, and that
    is a read of Hermes' own secret, not a paid call.
    """

    def forced(key: str, default: Any = None) -> Any:
        return "api" if key == "auth_mode" else get(key, default)

    return forced


def _check(mark: str, label: str, detail: str = "", fix: str = "") -> str:
    """One doctor line: the mark, what was checked, what was found, and the fix.

    The fix is backticked so :func:`_wrap` keeps the command on one line.
    """
    line = f"{mark} {label}: {detail}" if detail else f"{mark} {label}"
    return f"{line} — fix: `{fix}`" if fix else line


def _check_key(settings: Settings, route: str) -> str:
    """A key is required on the api route and merely useful on the cli route."""
    if settings.has_key:
        return _check(TICK, "API key", "stored")
    key_in_use = route != "cli"
    if settings.secret_error:
        return _check(
            CROSS if key_in_use else WARN, "API key",
            f"unreadable ({settings.secret_error})", "hermes higgsfield setup",
        )
    if key_in_use:
        return _check(CROSS, "API key", "not set", "hermes higgsfield setup")
    return _check(WARN, "API key", "not set (the cli route does not use it)",
                  "hermes higgsfield setup")


def _check_binary(settings: Settings, cache: discovery.ModelCache) -> str:
    binary = settings.binary
    if not binary:
        where = (
            f"cli_path ({settings.cli_path}) is not an executable file"
            if settings.cli_path
            else "not on PATH"
        )
        # The API route does not need the CLI: a missing binary only warns there.
        mark = WARN if settings.availability()[0] == "api" else CROSS
        return _check(mark, "CLI", where, "npm install -g @higgsfield/cli")
    version = _cached_version(cache) or _cli_version(binary)
    shown = f"higgsfield {version} at {binary}" if version else f"found at {binary}"
    return _check(TICK, "CLI", shown)


def _cached_version(cache: discovery.ModelCache) -> str:
    """The version the last ``model list`` recorded: no spawn, may be ``""``."""
    return str((cache.read() or {}).get("cli_version") or "")


def _cli_version(binary: str) -> str:
    """One bounded, free ``higgsfield --version``; ``""`` when it cannot be read."""
    try:
        return HiggsfieldCLI(binary).version() or ""
    except Exception:  # noqa: BLE001 - a doctor line must never raise
        return ""


def _check_login(settings: Settings, readiness: Readiness | None) -> str:
    """The CLI login, at the severity the active route gives it."""
    in_use = settings.route_hint == "cli"
    if readiness is None:
        return _check(WARN, "CLI login", "not checked (no CLI)",
                      "npm install -g @higgsfield/cli")
    if readiness.state == "ready":
        return _check(TICK, "CLI login", "ready")
    if readiness.state == "not_ready":
        detail = "not logged in" if in_use else "not logged in (unused on the api route)"
        return _check(CROSS if in_use else WARN, "CLI login", detail, "higgsfield auth login")
    return _check(WARN, "CLI login", f"could not verify: {readiness.detail}",
                  "higgsfield auth login")


def _check_cache(settings: Settings, cache: discovery.ModelCache) -> str:
    """The CLI model cache: present, fresh, and how old. A file read, never a spawn."""
    if settings.route_hint != "cli":
        return _check(TICK, "Model cache", "n/a: the api route uses the curated catalog")
    if not cache.enabled:
        return _check(TICK, "Model cache",
                      "off (model_cache_ttl_hours = 0): curated models only")
    if cache.read() is None:
        return _check(WARN, "Model cache", "empty: nothing fetched yet",
                      "hermes higgsfield models --refresh")
    count, age = len(cache.models()), _age(cache.fetched_at())
    models = f"{count} model{'s' if count != 1 else ''}"
    if cache.is_fresh():
        return _check(TICK, "Model cache", f"{models}, fetched {age}")
    return _check(WARN, "Model cache",
                  f"{models}, fetched {age}, past the {cache.ttl_hours:g} h TTL",
                  "hermes higgsfield models --refresh")


def _age(stamp: float | None) -> str:
    """How long ago ``stamp`` was, in the largest unit that still reads as a day."""
    if stamp is None:
        return "at an unknown time"
    seconds = max(0.0, time.time() - stamp)
    if seconds < 90:
        return "just now"
    if seconds < 5400:
        return f"{int(seconds // 60)} min ago"
    if seconds < 172800:
        return f"{seconds / 3600:.1f} h ago"
    return f"{int(seconds // 86400)} days ago"


def _check_caps(settings: Settings) -> str:
    if settings.cap_error:
        return _check(CROSS, "Cost cap", settings.cap_error, _cap_fix(settings.cap_error))
    usd = f"${settings.max_cost_usd:.2f} API" if settings.max_cost_usd else ""
    credits = f"{settings.max_credits:g} credits CLI" if settings.max_credits else ""
    if not usd and not credits:
        return _check(
            WARN, "Cost cap", "off on both routes: a runaway job has no ceiling",
            "hermes config set plugins.entries.higgsfield.settings.max_cost_usd 0.50",
        )
    return _check(TICK, "Cost cap",
                  ", ".join(part for part in (usd, credits) if part) + " per generation")


def _cap_fix(error: str) -> str:
    """The config command for each cap the error names, never the wrong one (C10)."""
    prefix = "hermes config set plugins.entries.higgsfield.settings."
    fixes = []
    if "max_cost_usd" in error:
        fixes.append(prefix + "max_cost_usd 0.50")
    if "max_credits" in error:
        fixes.append(prefix + "max_credits 10")
    return "; ".join(fixes) or prefix + "max_cost_usd 0.50"


def _check_model(settings: Settings, kind: str) -> str:
    """The id configured for ``kind`` must exist in the active route's catalog."""
    route = settings.route_hint
    models = settings.models(kind, route=route)
    chosen = settings.resolve_model(kind, route=route)
    pinned = settings.image_model if kind == IMAGE else settings.video_model
    host = settings.host_model(kind).strip()
    label = f"{kind.title()} model"
    if host and host.lower() != auto.AUTO and host not in models:
        return _check(
            WARN, label,
            f"Hermes' {kind}_gen.model {host!r} is not in the {route} catalog, "
            f"so {chosen.id} runs",
            f"hermes config set {kind}_gen.model {chosen.id}",
        )
    if settings.wants_auto(kind):
        return _check(TICK, label, f"auto (picked per request; fallback {chosen.id})")
    if pinned and pinned not in models:
        return _check(
            CROSS, label,
            f"{pinned!r} is not in the {route} catalog, so {chosen.id} runs",
            f"hermes higgsfield model {kind} {chosen.id}",
        )
    return _check(TICK, label, f"{chosen.id} (in the {route} catalog)")


def _doctor_summary(broken: int, warnings: int) -> str:
    if broken:
        plural = "s" if broken != 1 else ""
        return (f"{broken} check{plural} failed: fix the ✗ lines above, then run "
                "`hermes higgsfield doctor` again.")
    if warnings:
        plural = "s" if warnings != 1 else ""
        return f"No broken checks; {warnings} warning{plural} above are worth a look."
    return "All checks passed: nothing to fix."


def _doctor_passed(text: str) -> bool:
    """A doctor run is healthy when no line starts with :data:`CROSS`."""
    return not any(line.lstrip().startswith(CROSS) for line in text.splitlines())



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
    aspect = ""
    # C4: no --quality means the router's configured ladder, exactly as generate() reads it.
    quality, quality_from = settings.auto_quality, "auto_quality setting"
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
                quality, quality_from = value, "--quality"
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
        f"Auto router — {kind}, quality {quality} ({end}; from {quality_from})",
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

#: ``auto.py`` (route/model auto-selection) is separate work; the wizard offers
#: its choice only when that module is in the checkout, so a tree without it keeps
#: today's explicit list of ids.
_AUTO_MODULE = Path(__file__).with_name("auto.py")
#: What the extra picker entry says, beside the explicit model ids.
AUTO_LABEL = "auto — the plugin picks by need, then price (see `auto explain`)"


def _auto_available() -> bool:
    """``auto.py`` is present, so the model picker may offer ``auto``."""
    return _AUTO_MODULE.is_file()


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


def _store_probed_models(settings: Settings, models: Sequence[Mapping[str, Any]]) -> None:
    """Keep the ``model list`` the readiness probe already paid for (C15).

    The probe runs the same free ``model list --json`` as ``models --refresh``, so
    a parsed answer fills an *empty* cache in the same document shape. A cache
    that already holds models is left alone: only ``prepare()`` and
    ``ModelCache.refresh()`` renew its ``fetched_at`` and drop its schemas when
    the CLI version changes (S3). A probe write here would renew the TTL on every
    status or doctor run, keeping stale schemas alive indefinitely and making
    doctor's "fetched N ago" line describe the probe rather than the refresh.
    ``models`` is empty or ``None`` for a failed or unparsable probe, and then
    nothing is written — a good cache is never replaced by nothing.
    """
    if not models:
        return
    cache = discovery.cache_for(settings)
    if not cache.enabled:
        return
    previous = cache.read() or {}
    if previous.get("models"):
        return
    cache.save(
        {
            "fetched_at": cache.clock(),
            "cli_version": str(previous.get("cli_version") or ""),
            "models": [dict(entry) for entry in models],
            "schemas": {},
        }
    )


def _cli_readiness(settings: Settings) -> Readiness | None:
    """The free, cached ``model list`` probe; ``None`` when no binary is installed.

    Status, doctor and the ``Next`` line share it, so one probe answers all of
    them inside the window and a failed probe stays a value, never an exception.
    A successful probe's model list is kept in the model cache (C15).
    """
    if not settings.binary:
        return None
    path = _readiness_cache_path()
    state = _read_readiness_cache(path, settings.binary)
    if state is None:
        try:
            state = HiggsfieldCLI(settings.binary).readiness()
        except Exception as exc:  # noqa: BLE001 - a status read must never fail the turn
            state = Readiness("unknown", f"probe failed: {exc}")
        _store_probed_models(settings, state.models or ())
        _write_readiness_cache(path, settings.binary, state)
    return state


def _pick_model(ctx: Any, settings: Settings, kind: str, route: str | None = None) -> str:
    from hermes_cli.setup import prompt_choice

    mode = route or settings.route_hint
    specs = list(catalog(mode, kind).values())
    current = settings.resolve_model(kind, route=mode)
    labels = [f"{spec.id} — {spec.display}" for spec in specs]
    default = next((i for i, s in enumerate(specs) if s.id == current.id), 0)
    offers_auto = _auto_available()
    if offers_auto:
        # `auto` sits beside the explicit ids as its own selectable entry, and it
        # means the router picks at request time, not "leave the pin empty".
        labels = [AUTO_LABEL, *labels]
        # C5: Enter must keep the configured router; only a non-auto pin defaults
        # to the model it already resolves to.
        default = 0 if settings.wants_auto(kind) else default + 1
    index = prompt_choice(
        f"Default {kind} model?",
        labels,
        default=default,
        description=f"Route: {mode}. Change later with `/higgsfield model {kind} <id>`.",
    )
    if offers_auto and index == 0:
        ctx.set_config(f"{kind}_model", AUTO)
        return (
            f"• {kind} model = auto (request needs first, then price; "
            f"`hermes higgsfield auto explain {kind}` shows why a pick was made)"
        )
    chosen = specs[index - 1 if offers_auto else index]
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
            "  `hermes higgsfield doctor`     preflight checks, each with its fix",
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
    if verb in ("models", "doctor"):
        refresh = getattr(args, "refresh", False)
        if verb == "doctor":
            return [verb, "--refresh"] if refresh else [verb]
        kind = getattr(args, "kind", "") or ""
        argv = [verb, kind] if kind else [verb]
        if refresh:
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
        if getattr(args, "quality", None):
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
