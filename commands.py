"""The user-facing surfaces: ``hermes higgsfield ...`` and ``/higgsfield ...``.

Both share :func:`dispatch`, so a verb behaves the same from a terminal and from
a chat. The wizard is the only thing that stays terminal-only: it prompts, and a
gateway or cron session has no one to answer (``/higgsfield setup`` therefore
points at the terminal command instead of blocking a bot).

Nothing here reads a secret: the key is written through Hermes' own env writer
and afterwards only ever shown masked.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from typing import Any

from .catalog import IMAGE, VIDEO, ModelSpec, catalog
from .cli_runner import HiggsfieldCLI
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
    model = subs.add_parser("model", help="Pin an image or video model")
    model.add_argument("kind", choices=[IMAGE, VIDEO])
    model.add_argument("model_id")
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
        return _models_text(settings, rest[0] if rest else "")
    if verb == "model":
        return _model_text(settings, rest, ctx)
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
    cap = f"${settings.max_cost_usd:.2f}" if settings.max_cost_usd else "off"
    lines.append(f"Cost cap: {cap} per generation")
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


def _models_text(settings: Settings, kind: str) -> str:
    if kind and kind not in (IMAGE, VIDEO):
        return f"Unknown kind {kind!r}; use `image` or `video`."
    mode = settings.route_hint
    lines = [f"{kind or 'all'} models for the {mode} route", ""]
    for one in ([kind] if kind else [IMAGE, VIDEO]):
        lines.append(f"{one.title()}:")
        for spec in catalog(mode, one).values():
            lines.append(f"  {_model_line(spec, settings)}")
        lines.append("")
    if mode == "cli":
        lines.append(DISCLAIMER)
    else:
        lines.append("API ids are model paths; CLI ids are job_set_type values.")
    return "\n".join(lines).rstrip()


def _model_line(spec: ModelSpec, settings: Settings) -> str:
    chosen = "*" if settings.resolve_model(spec.kind).id == spec.id else " "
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
        return "✗ Usage: `/higgsfield model image|video <id>` (see `models`)."
    kind, model_id = rest[0].lower(), rest[1]
    if kind not in (IMAGE, VIDEO):
        return f"✗ Unknown kind {kind!r}; use `image` or `video`."
    mode = settings.route_hint
    models = catalog(mode, kind)
    if model_id not in models:
        known = ", ".join(sorted(models))
        return f"✗ {model_id!r} is not a {mode} {kind} model. Known ids: {known}."
    ctx.set_config(f"{kind}_model", model_id)
    spec = models[model_id]
    text = (
        f"✓ {kind.title()} model set to {spec.id} — {spec.display} ({mode} route).\n"
        "Takes effect on the next generation; no restart needed."
    )
    note = _host_model_note(settings, kind, model_id, mode)
    return f"{text}\n{note}" if note else text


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


def _cli_readiness_line(settings: Settings) -> str:
    """One status line from a free ``model list`` probe; never a trace, never a spend."""
    if not settings.binary:
        return "unknown — binary not found"
    state = HiggsfieldCLI(settings.binary).readiness()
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
            "  `hermes higgsfield models [image|video]`",
            "  `hermes higgsfield model image|video <id>`",
            "  `hermes higgsfield mode api|cli|auto`",
            "",
            "The same verbs work in chat: `/higgsfield status`, `/higgsfield models video`,",
            "`/higgsfield model image gpt_image_2_5`, `/higgsfield mode cli`.",
        ]
    )


def _argv_from_args(verb: str, args: Any) -> list[str]:
    if verb == "models":
        kind = getattr(args, "kind", "") or ""
        return [verb, kind] if kind else [verb]
    if verb == "model":
        return [verb, getattr(args, "kind", ""), getattr(args, "model_id", "")]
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
