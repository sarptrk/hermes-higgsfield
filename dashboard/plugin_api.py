"""The Higgsfield plugin's own backend: ``/api/plugins/higgsfield/*``.

The desktop pane is deliberately thin. Everything that can spend money, or that
needs the plugin's configuration, happens here, inside the gateway process,
where the plugin's own ``Settings``, model catalog and providers already live:

* ``GET  /status``   — route readiness (key stored / CLI found), active models,
  the configured caps, and the generation state: whether a paid generation is
  in flight, whether a previous outcome is unknown, and the client timeout the
  backend's own longest deadline needs. No secret. On the CLI route the login
  check runs one cached, free ``higgsfield model list --json``; nothing else in
  this file spawns a subprocess except the free price probe below.
* ``GET  /models``   — the active route's image and video catalogs, each with an
  explicit ``auto`` row and the id ``auto`` currently resolves to.
* ``POST /estimate`` — price one exact request before anything runs. Free on
  both routes (``POST /estimate/<model>`` / ``higgsfield generate cost``).
* ``POST /generate`` — run that exact request, but only when an estimate for it
  is still on file and the current caps allow it.

Money safety rules live in this file, never in JavaScript:

1. ``/generate`` refuses (HTTP 409) unless a live estimate was computed for the
   *same* request: same route, same resolved model, same prompt, aspect ratio,
   resolution and duration. The estimate is single-use and expires.
2. The estimate is what the user sees before confirming; the pane's Generate
   button stays disabled until there is one.
3. Caps are re-read from settings at generate time, so a cap lowered (or a cap
   that became unreadable) between estimate and generate refuses too. An
   unreadable price under a real cap is a refusal, not a free pass.

The HTTP client itself is never rebuilt here: pricing goes through
``HiggsfieldAPI.estimate`` / the CLI's ``generate cost``, and generation goes
through the same provider objects the agent tools use, so the pane cannot drift
into a second, differently-shaped request. The one piece that *is* mirrored is
the API payload shape (``_api_payload``), because the providers build theirs
inline; ``tests/test_plugin_api.py`` pins the two together.

Import note: the gateway loads this file as a bare module, so ``from .x import
y`` is unavailable and neither the host cwd nor the plugins root is on
``sys.path``. The package is located from ``__file__`` only.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import secrets
import sys
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

from fastapi import APIRouter
from fastapi.responses import JSONResponse

log = logging.getLogger(__name__)

PLUGIN_ID = "higgsfield"
#: ``<plugins root>/higgsfield/dashboard/plugin_api.py`` -> the plugin package.
PKG_DIR = Path(__file__).resolve().parents[1]

#: How long a price stays valid, and how many may be pending. Both bound the
#: server-side memory an unauthenticated-ish UI could grow.
ESTIMATE_TTL_S = 600.0
MAX_ESTIMATES = 64
MAX_PROMPT_CHARS = 4000
#: A login probe spawns one free ``model list``, so ``/status`` caches it.
READINESS_TTL_S = 60.0
MAX_TEXT_CHARS = 400

#: One paid generation at a time, and the outcome of the last one if it is not
#: knowable. Both are process memory, like the estimate store: the handler keeps
#: running when the desktop client disconnects, and the next click must see that.
_GENERATION_LOCK = threading.Lock()
_GENERATION_STATE_LOCK = threading.Lock()
_IN_FLIGHT: dict[str, Any] | None = None
_UNKNOWN: dict[str, Any] | None = None

#: The backend's own longest paid path, so the client timeout is derived, not
#: guessed: the CLI kills its child at ``cli_timeout_s + 30`` (and may add one
#: free 120 s ``generate cost``). The API path is not a slack guess: the plugin
#: sums the bounds it actually enforces — one pre-submit budget (price check,
#: upload ticket, upload), the client's submit retry budget, the poll deadline,
#: one in-flight status read plus the cancel, and the result download — in
#: ``providers.api_generation_worst_case_s`` (G6).
_CLI_EXEC_SLACK_S = 30.0
_CLI_COST_SLACK_S = 120.0
#: How long past the backend deadline the client waits before giving up.
_CLIENT_MARGIN_S = 60.0

router = APIRouter()


# -- the plugin package -------------------------------------------------------


_PACKAGE: Any = None
_PACKAGE_LOCK = threading.Lock()


def _package_name() -> str:
    """A module name for the package folder (``higgsfield``, or a sanitized folder name)."""
    candidate = PKG_DIR.name.replace("-", "_").replace(".", "_")
    return candidate if candidate.isidentifier() else PLUGIN_ID


def _import_package() -> Any:
    """Import the plugin package this file sits inside, from ``__file__``.

    Two paths, both cwd-free: reuse an already-imported copy of *this* folder
    (the agent side usually loaded it first), else load it from disk under its
    own name. A name already taken by a different checkout is left alone and
    this copy gets a suffixed name, so the wrong plugin can never be reused.
    """
    global _PACKAGE
    with _PACKAGE_LOCK:
        if _PACKAGE is not None:
            return _PACKAGE
        name = _package_name()
        existing = sys.modules.get(name)
        if existing is not None:
            loaded_dir = Path(getattr(existing, "__file__", "") or "").resolve().parent
            if loaded_dir == PKG_DIR:
                _PACKAGE = existing
                return _PACKAGE
            name = f"{name}_pluginapi_{abs(hash(str(PKG_DIR))) & 0xFFFF:x}"
        spec = importlib.util.spec_from_file_location(
            name, PKG_DIR / "__init__.py", submodule_search_locations=[str(PKG_DIR)]
        )
        if spec is None or spec.loader is None:  # pragma: no cover - broken install
            raise ImportError(f"cannot load the Higgsfield plugin from {PKG_DIR}")
        module = importlib.util.module_from_spec(spec)
        module.__package__ = name
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
            for sub in (
                "catalog",
                "errors",
                "settings",
                "api_client",
                "cli_runner",
                "auto",
                "discovery",
                "providers",
            ):
                importlib.import_module(f"{name}.{sub}")
        except Exception:
            sys.modules.pop(name, None)
            raise
        _PACKAGE = module
        return _PACKAGE


# -- settings ----------------------------------------------------------------


def _get_config(key: str, default: Any = None) -> Any:
    """``plugins.entries.higgsfield.settings.<key>``, the same subtree ``ctx.get_config`` reads.

    Read-only and fail-soft: an unreadable config must make the pane say "not
    configured", never 500. Only the public config reader is used (no private
    core helpers), and the API key is not read here at all — ``Settings``
    fetches it through Hermes' secret scope.
    """
    try:
        from hermes_cli.config import load_config_readonly

        config = load_config_readonly() or {}
        plugins = config.get("plugins") if isinstance(config, dict) else None
        entries = plugins.get("entries") if isinstance(plugins, dict) else None
        entry = entries.get(PLUGIN_ID) if isinstance(entries, dict) else None
        if isinstance(entry, dict):
            for key_name in (
                "settings",
                "config",
            ):  # config = the legacy migration fallback
                raw = entry.get(key_name)
                if isinstance(raw, dict) and key in raw:
                    return raw[key]
        return default
    except Exception as exc:  # noqa: BLE001 - a settings read must never break the pane
        log.debug("higgsfield: settings read failed: %s", exc)
        return default


def _settings() -> Any:
    """The plugin's settings snapshot. Tests replace this function."""
    return _import_package().settings.Settings.load(_get_config)


def _models(settings: Any, kind: str) -> dict[str, Any]:
    return settings.models(kind, route=settings.route_hint)


# -- request parsing ---------------------------------------------------------


@dataclass(frozen=True)
class _Request:
    """One generation request, exactly as it will be sent (clamped to the model)."""

    kind: str
    spec: Any
    prompt: str
    aspect_ratio: str
    resolution: str
    duration: int
    #: The aspect the caller asked for, before it was clamped to the model.
    #: ``_run`` hands this (not the clamped value) to ``generate``, so the
    #: provider's own requirement matches the one used to resolve and price.
    aspect_requested: str = ""

    def echo(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "model": self.spec.id,
            "prompt": self.prompt,
            "aspect_ratio": self.aspect_ratio,
            "resolution": self.resolution,
            "duration": self.duration,
        }


class _Refusal(Exception):
    """A 4xx refusal that stopped before anything was uploaded, submitted or billed."""

    def __init__(self, status: int, kind: str, message: str, *, hint: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.kind = kind
        self.message = message
        self.hint = hint


def _exc_kind(exc: BaseException) -> str:
    """The exception's class only: a message can carry our own paths."""
    return type(exc).__name__


def _text(value: Any, limit: int = MAX_TEXT_CHARS) -> str:
    return str(value or "").strip()[:limit]


def _provider(settings: Any, kind: str) -> Any:
    """The provider object ``_run`` will use, so resolution goes through it."""
    pkg = _import_package()
    cls = (
        pkg.providers.HiggsfieldImageProvider
        if kind == pkg.catalog.IMAGE
        else pkg.providers.HiggsfieldVideoProvider
    )
    return cls(_get_config)


def _parse_request(settings: Any, body: Any) -> _Request:
    """Validate one request body and clamp it to the model, or refuse with a 400.

    The model is resolved by the provider's own ``_resolve_choice`` with the
    same requirements ``generate`` uses, so the id that is priced is the id that
    runs (D1). ``generate`` resolves again; a different id changes the
    fingerprint and refuses there instead of billing a surprise.
    """
    pkg = _import_package()
    image, video = pkg.catalog.IMAGE, pkg.catalog.VIDEO
    if not isinstance(body, dict):
        raise _Refusal(400, "invalid_input", "Expected a JSON object.")
    if getattr(settings, "model_params_error", ""):
        # F4: a duplicate flag makes the free price and the paid call disagree.
        raise _Refusal(
            409,
            "invalid_input",
            f"This plugin's model_params cannot be used: {settings.model_params_error}",
        )
    kind = _text(body.get("kind") or image, 16).lower()
    if kind not in (image, video):
        raise _Refusal(400, "invalid_input", "kind must be 'image' or 'video'.")
    # The whole prompt, not ``_text``'s 400-character display limit (D2).
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        raise _Refusal(
            400, "invalid_input", f"A prompt is required for {kind} generation."
        )
    if len(prompt) > MAX_PROMPT_CHARS:
        raise _Refusal(
            400,
            "invalid_input",
            f"The prompt is longer than {MAX_PROMPT_CHARS} characters.",
        )
    try:
        prompt.encode("utf-8")
    except UnicodeEncodeError:
        # A lone surrogate can never be uploaded, fingerprinted or sent: it is a
        # client-side encoding bug, so it is bad input (400), never a 500.
        raise _Refusal(
            400,
            "invalid_input",
            "The prompt contains an unpaired surrogate character.",
        ) from None
    models = _models(settings, kind)
    wanted = _text(body.get("model"), 200)
    if wanted and wanted.lower() != "auto" and wanted not in models:
        raise _Refusal(
            400,
            "invalid_input",
            f"Unknown {kind} model {wanted!r}. Pick one from the model list (or 'auto').",
        )
    requested = "" if not wanted or wanted.lower() == "auto" else wanted
    raw_aspect = _text(body.get("aspect_ratio"), 40)
    seconds = None
    if kind == video:
        raw = body.get("duration")
        if raw not in (None, ""):
            try:
                seconds = int(float(raw))
            except (TypeError, ValueError):
                raise _Refusal(
                    400, "invalid_input", "duration must be a number of seconds."
                ) from None
    provider = _provider(settings, kind)
    spec, refusal, refusal_kind = provider._resolve_choice(
        settings,
        requested or None,
        pkg.providers.auto.Requirements(aspect=raw_aspect, duration_s=seconds),
    )
    if refusal:
        raise _Refusal(
            400 if refusal_kind == "invalid_input" else 409, refusal_kind, refusal
        )
    # A discovered CLI model is prepared here too, so the price uses the argv it
    # will run with (S5). With a broken cap nothing is spawned: it fails closed.
    if settings.mode == "cli" and not settings.cap_error:
        try:
            spec = pkg.discovery.prepare(spec, settings)
        except pkg.errors.HiggsfieldError as exc:
            raise _Refusal(400, exc.kind, exc.message, hint=exc.hint) from exc
    aspect = spec.pick_aspect(raw_aspect or None)
    # The provider falls back to a ``model_params.<id>.resolution`` override when
    # the caller sends none; price that same value so the two cannot diverge.
    resolution = (
        spec.pick_resolution(
            _text(body.get("resolution"), 40)
            or settings.extra_params(spec).get("resolution")
        )
        or ""
    )
    duration = int(spec.clamp_duration(seconds) or 0) if kind == video else 0
    return _Request(
        kind=kind,
        spec=spec,
        prompt=prompt,
        aspect_ratio=aspect or "",
        resolution=resolution,
        duration=duration,
        aspect_requested=raw_aspect,
    )


# -- payload shaping (mirrors providers._api) --------------------------------


def _api_payload(settings: Any, request: _Request) -> dict[str, Any]:
    """The body ``POST /<model-path>`` receives, shaped exactly like ``providers._api``.

    Duplicated on purpose: the providers build their payload inline inside
    ``_api`` and this module may not edit them. ``tests/test_plugin_api.py``
    captures what ``HiggsfieldImageProvider`` / ``HiggsfieldVideoProvider``
    actually submit and asserts this function returns the same dict, so the
    two cannot drift apart unnoticed.
    """
    spec = request.spec
    if request.kind == _import_package().catalog.IMAGE:
        payload: dict[str, Any] = {"prompt": request.prompt}
        if spec.aspect_ratios:
            payload["aspect_ratio"] = request.aspect_ratio
        if request.resolution:
            payload["resolution"] = request.resolution
    else:
        payload = {"prompt": request.prompt}
        if request.aspect_ratio and spec.aspect_ratios:
            payload["aspect_ratio"] = request.aspect_ratio
        if request.duration:
            payload["duration"] = request.duration
        if request.resolution and spec.resolutions:
            payload["resolution"] = request.resolution
    payload.update(settings.extra_params(spec))
    return payload


# -- pricing -----------------------------------------------------------------


class _Price(NamedTuple):
    """What one request costs, as the active route reports it."""

    #: The amount in ``currency`` units, or ``None`` when the route gave no figure.
    amount: float | None
    #: ``"USD"`` on the API route, ``"credits"`` on the CLI route, ``""`` when unknown.
    currency: str
    #: One short human line: the price, or why there is none.
    text: str


def _price_text(amount: float | None, currency: str, body: Any) -> str:
    if amount is not None:
        return f"${amount:.4g} USD" if currency == "USD" else f"{amount:g} credits"
    description = ""
    if isinstance(body, dict):
        description = _text(body.get("pricing_description"), MAX_TEXT_CHARS)
    if description:
        return f"No single figure from the price endpoint: {description}"
    return "The price endpoint returned no figure for this request."


def _quote(settings: Any, request: _Request) -> _Price:
    """Price ``request`` on the active route. Free on both routes; never submits."""
    pkg = _import_package()
    mode = settings.mode
    if mode == "api":
        client = pkg.api_client.HiggsfieldAPI(settings.api_key)
        try:
            amount = client.estimate(request.spec.id, _api_payload(settings, request))
            body = client.last_estimate or {}
        finally:
            client.close()
        return _Price(
            amount,
            "USD" if amount is not None else "",
            _price_text(amount, "USD", body),
        )
    if mode == "cli":
        return _quote_cli(settings, request)
    raise _Refusal(
        409,
        "auth_required",
        settings.availability()[1] or "Higgsfield is not configured.",
    )


def _cli_argv(settings: Any, request: _Request) -> list[str]:
    """The argv the CLI runner builds for this request, without running it."""
    pkg = _import_package()
    cli_mod = pkg.cli_runner
    cli = cli_mod.HiggsfieldCLI(settings.binary or "", timeout_s=settings.cli_timeout_s)
    return cli.generate_argv(
        request.spec,
        staging=cli_mod._Staging(None),
        prompt=request.prompt,
        aspect_ratio=request.aspect_ratio,
        resolution=request.resolution or None,
        duration=request.duration or None,
        params=settings.extra_params(request.spec),
        timeout_s=settings.cli_timeout_s,
    )


def _quote_cli(settings: Any, request: _Request) -> _Price:
    """``higgsfield generate cost`` for the exact call ``generate`` would make.

    Uses the CLI runner's own argv builder and answer parser, so the priced call
    and the billed call cannot disagree. ``generate cost`` generates nothing.
    """
    pkg = _import_package()
    cli_mod = pkg.cli_runner
    cli = cli_mod.HiggsfieldCLI(settings.binary or "", timeout_s=settings.cli_timeout_s)
    argv = _cli_argv(settings, request)
    try:
        code, out, err = cli._exec(cli_mod._cost_argv(argv), cli_mod.COST_TIMEOUT_S)
    except pkg.errors.HiggsfieldError as exc:
        raise _Refusal(
            502, exc.kind, f"The price check could not run: {exc.message}"
        ) from exc
    text = f"{out}\n{err}".strip()
    if code == 3:
        raise _Refusal(
            400,
            "invalid_input",
            f"The Higgsfield CLI rejected this call: {_text(text, 300) or 'exit code 3'}.",
        )
    if code != 0:
        raise _Refusal(
            502,
            "cost_limit",
            f"`higgsfield generate cost` failed (exit {code}): {_text(text, 300) or 'no output'}.",
        )
    credits = cli_mod._credits(text)
    if credits is None:
        return _Price(
            None, "", "`higgsfield generate cost` returned no readable credit figure."
        )
    return _Price(credits, "credits", _price_text(credits, "credits", None))


# -- estimates on file -------------------------------------------------------


class _Estimate(NamedTuple):
    fingerprint: str
    amount: float | None
    currency: str
    allowed: bool
    reason: str
    created_at: float


_ESTIMATES: dict[str, _Estimate] = {}
_ESTIMATES_LOCK = threading.Lock()


def _fingerprint(settings: Any, route: str, request: _Request) -> str:
    """A digest of everything that defines "this exact request".

    Covers what is actually submitted — the API payload or the CLI argv — so a
    settings change between estimate and generate (``model_params``, a pin, the
    auto quality) makes the old price stale instead of billing a new shape (D3).
    """
    submitted: dict[str, Any]
    if settings.mode == "cli":
        submitted = {"argv": _cli_argv(settings, request)}
    elif settings.mode == "api":
        submitted = {"payload": _api_payload(settings, request)}
    else:  # unconfigured: nothing can run, but the digest stays deterministic
        submitted = {}
    material = json.dumps(
        {"route": route, "mode": settings.mode, **request.echo(), **submitted},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _remember(fingerprint: str, price: _Price, allowed: bool, reason: str) -> str:
    token = secrets.token_urlsafe(16)
    now = time.time()
    with _ESTIMATES_LOCK:
        for stale in [
            key
            for key, value in _ESTIMATES.items()
            if now - value.created_at > ESTIMATE_TTL_S
        ]:
            _ESTIMATES.pop(stale, None)
        while len(_ESTIMATES) >= MAX_ESTIMATES:
            _ESTIMATES.pop(next(iter(_ESTIMATES)))
        _ESTIMATES[token] = _Estimate(
            fingerprint=fingerprint,
            amount=price.amount,
            currency=price.currency,
            allowed=allowed,
            reason=reason,
            created_at=now,
        )
    return token


def _peek(token: str) -> _Estimate | None:
    """Look up a live estimate without consuming it (expired ones are dropped)."""
    now = time.time()
    with _ESTIMATES_LOCK:
        record = _ESTIMATES.get(token)
        if record is not None and now - record.created_at > ESTIMATE_TTL_S:
            _ESTIMATES.pop(token, None)
            return None
    return record


def _take(token: str) -> _Estimate | None:
    """Pop one estimate: a price authorises one generation, never two."""
    now = time.time()
    with _ESTIMATES_LOCK:
        record = _ESTIMATES.pop(token, None)
    if record is None or now - record.created_at > ESTIMATE_TTL_S:
        return None
    return record


def _clear_estimates() -> None:
    with _ESTIMATES_LOCK:
        _ESTIMATES.clear()


# -- caps --------------------------------------------------------------------


def _cap(settings: Any) -> tuple[float, str]:
    """``(cap, field)`` for the active route: USD on API, plan credits on the CLI."""
    if settings.route_hint == "cli" or settings.mode == "cli":
        return float(settings.max_credits or 0.0), "max_credits"
    return float(settings.max_cost_usd or 0.0), "max_cost_usd"


def _check_cap(settings: Any, amount: float | None) -> tuple[bool, str]:
    """``(allowed, reason)`` for a price under the current caps.

    ``0`` disables the cap, exactly as the providers treat it. With a cap set,
    an unreadable price is a refusal: the cap cannot be applied, and nothing has
    been uploaded, submitted or billed.
    """
    if settings.cap_error:
        return False, f"{settings.cap_error}. Fix the cap in Settings, or set it to 0."
    cap, field = _cap(settings)
    if not cap:
        return True, ""
    if amount is None:
        return False, (
            f"{field} is {cap:g}, but this route gave no figure to compare it with, "
            "so the cap cannot be applied."
        )
    if amount > cap:
        unit = "USD" if field == "max_cost_usd" else "credits"
        return False, (
            f"This request costs {amount:g} {unit}, above {field} {cap:g}. "
            f"Raise {field} in Settings, or pick something cheaper."
        )
    return True, ""


# -- responses ---------------------------------------------------------------


def _secret_parts(settings: Any) -> tuple[str, ...]:
    key = str(getattr(settings, "api_key", "") or "")
    if not key:
        return ()
    parts = [key]
    if ":" in key:
        secret = key.split(":", 1)[1]
        if len(secret) >= 8:
            parts.append(secret)
    return tuple(part for part in parts if len(part) >= 8)


def _scrub(value: Any, parts: tuple[str, ...]) -> Any:
    """Replace any copy of the API key in an outgoing body. Defence in depth."""
    if not parts:
        return value
    if isinstance(value, str):
        for part in parts:
            if part in value:
                value = value.replace(part, "***")
        return value
    if isinstance(value, dict):
        return {key: _scrub(item, parts) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub(item, parts) for item in value]
    return value


def _json(status: int, body: dict[str, Any], settings: Any = None) -> JSONResponse:
    return JSONResponse(
        status_code=status, content=_scrub(body, _secret_parts(settings))
    )


def _error(
    status: int,
    kind: str,
    message: str,
    *,
    hint: str = "",
    extra: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    error: dict[str, Any] = {"type": kind, "message": message, "hint": hint}
    if extra:
        error.update(extra)
    return status, {"ok": False, "error": error}


# -- paid-generation state ----------------------------------------------------


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _reset_generation_state() -> None:
    """Forget the in-flight marker and the sticky unknown outcome (tests only)."""
    global _IN_FLIGHT, _UNKNOWN
    with _GENERATION_STATE_LOCK:
        _IN_FLIGHT = None
        _UNKNOWN = None
    if _GENERATION_LOCK.locked():
        try:  # a test that failed mid-generation must not wedge the next one
            _GENERATION_LOCK.release()
        except RuntimeError:  # pragma: no cover - not held after all
            pass


def _in_flight_info() -> dict[str, Any] | None:
    with _GENERATION_STATE_LOCK:
        return dict(_IN_FLIGHT) if _IN_FLIGHT else None


def _unknown_info() -> dict[str, Any] | None:
    with _GENERATION_STATE_LOCK:
        return dict(_UNKNOWN) if _UNKNOWN else None


def _set_in_flight(model: str) -> None:
    global _IN_FLIGHT
    with _GENERATION_STATE_LOCK:
        _IN_FLIGHT = {"model": model, "started_at": _now_iso()}


def _clear_in_flight() -> None:
    global _IN_FLIGHT
    with _GENERATION_STATE_LOCK:
        _IN_FLIGHT = None


def _remember_unknown(unknown: dict[str, Any]) -> None:
    global _UNKNOWN
    with _GENERATION_STATE_LOCK:
        _UNKNOWN = dict(unknown)


def _clear_unknown() -> None:
    global _UNKNOWN
    with _GENERATION_STATE_LOCK:
        _UNKNOWN = None


def _backend_deadline_s(settings: Any) -> float:
    """The longest a paid call can run on the configured route, in seconds."""
    route = str(getattr(settings, "mode", "") or getattr(settings, "route_hint", ""))

    def cli_deadline() -> float:
        seconds = float(settings.cli_timeout_s) + _CLI_EXEC_SLACK_S
        if settings.max_credits:
            seconds += _CLI_COST_SLACK_S
        return seconds

    def api_deadline() -> float:
        # The provider's own arithmetic, not a second guess maintained here.
        providers = _import_package().providers
        longest = max(float(settings.image_timeout_s), float(settings.video_timeout_s))
        return providers.api_generation_worst_case_s(longest)

    if route == "cli":
        return cli_deadline()
    if route == "api":
        return api_deadline()
    return max(cli_deadline(), api_deadline())


def _generate_timeout_ms(settings: Any) -> int:
    """The client's Generate timeout: the backend deadline plus a margin."""
    return int(
        round((_backend_deadline_s(settings) + _CLIENT_MARGIN_S) * 1000.0)
    )


def _unknown_body(
    request: Any, record: Any, request_id: str
) -> tuple[int, dict[str, Any]]:
    """Record the unknown outcome and build the error that makes it sticky."""
    unknown = {
        "model": request.spec.id,
        "price": _price_text(record.amount, record.currency, None),
        "request_id": request_id,
        "at": _now_iso(),
    }
    _remember_unknown(unknown)
    message = (
        f"The {request.kind} generation for {request.spec.id} may still be running, "
        "and it is billed only if it succeeds. Check the Higgsfield dashboard "
        "before generating again. Request id: "
        f"{request_id or 'not returned'}."
    )
    return _error(
        200,
        "outcome_unknown",
        message,
        hint=(
            "Check the job in the Higgsfield dashboard. When you have, confirm "
            "here to allow a new paid generation (confirm_after_unknown: true)."
        ),
        extra={"unknown": unknown},
    )


def _previous_unknown_body(unknown: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """Refuse the next Generate until the user says they checked the dashboard."""
    message = (
        f"A previous generation may still be running and billed: "
        f"{unknown.get('model') or 'unknown model'} "
        f"({unknown.get('price') or 'price unknown'}), started "
        f"{unknown.get('at') or 'unknown time'}, request id "
        f"{unknown.get('request_id') or 'not returned'}. Check the Higgsfield "
        "dashboard before generating again."
    )
    return _error(
        409,
        "previous_outcome_unknown",
        message,
        hint=(
            "Check the dashboard. Then click 'I checked \u2014 allow a new generation' "
            "(or send confirm_after_unknown: true) to allow the next Generate."
        ),
        extra={"unknown": dict(unknown)},
    )


def _in_progress_body(in_flight: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
    info = in_flight or {}
    model = str(info.get("model") or "unknown model")
    started = str(info.get("started_at") or "unknown time")
    return _error(
        409,
        "generation_in_progress",
        f"A paid generation is already running: {model}, started {started}. "
        "Wait for it to finish; do not start a second paid job.",
        hint="The pane disables Generate until the running job ends.",
        extra={"in_flight": info} if info else None,
    )


# -- handlers ----------------------------------------------------------------


_READINESS: dict[str, tuple[float, Any]] = {}
_READINESS_LOCK = threading.Lock()


def _readiness(settings: Any) -> Any:
    """The CLI's own login probe, cached for a minute; never raises.

    ``HiggsfieldCLI.readiness()`` runs one free ``model list`` and returns a
    ``Readiness(state, detail)``. A probe failure is reported as ``None``, which
    ``status_payload`` treats as "not ready" rather than inventing a login.
    """
    binary = settings.binary or ""
    if not binary:
        return None
    now = time.time()
    with _READINESS_LOCK:
        cached = _READINESS.get(binary)
        if cached is not None and now - cached[0] < READINESS_TTL_S:
            return cached[1]
    pkg = _import_package()
    try:
        probe = pkg.cli_runner.HiggsfieldCLI(
            binary, timeout_s=min(30.0, settings.cli_timeout_s)
        ).readiness()
    except Exception:  # noqa: BLE001 - a failed probe is "unknown", never a 500
        probe = None
    with _READINESS_LOCK:
        _READINESS[binary] = (now, probe)
    return probe


def status_payload() -> tuple[int, dict[str, Any]]:
    """Readiness for the pane. Files, config, and one cached CLI login probe."""
    settings = _settings()
    mode, reason = settings.availability()
    active: dict[str, str] = {}
    for kind in (_import_package().catalog.IMAGE, _import_package().catalog.VIDEO):
        try:
            active[kind] = settings.resolve_model(kind, None).id
        except Exception:  # noqa: BLE001 - a missing catalog entry means "unknown", not a 500
            active[kind] = ""
    fix = ""
    ready = mode is not None
    cli_logged_in: bool | None = None
    cli_detail = ""
    cli_state = ""
    if mode == "cli":
        # Installed is not logged in: only the probe's "ready" means usable (D4).
        probe = _readiness(settings)
        state = str(getattr(probe, "state", "unknown") or "unknown")
        cli_state = state
        cli_logged_in = state == "ready"
        cli_detail = str(getattr(probe, "detail", "") or "")
        ready = cli_logged_in
        if not ready:
            fix = (
                "The Higgsfield CLI is installed but not logged in. "
                "Run `higgsfield auth login`."
                if state == "not_ready"
                else "The Higgsfield CLI did not answer its login check. "
                "Run `higgsfield auth login` and try again."
            )
    if mode is None:
        fix = (
            "Run `hermes higgsfield setup` to store an API key, or "
            "`hermes higgsfield mode cli` to use the Higgsfield CLI's own login."
        )
    return 200, {
        "ok": True,
        "plugin": PLUGIN_ID,
        "ready": ready,
        "route": mode or "",
        "route_hint": settings.route_hint,
        "auth_mode": settings.auth_mode,
        "detail": reason,
        "fix": fix,
        # Booleans only: the key itself never leaves this process.
        "key_stored": bool(settings.has_key),
        "cli_found": bool(settings.binary),
        "cli_path": settings.binary or "",
        "cli_logged_in": cli_logged_in,
        "cli_state": cli_state,
        "cli_detail": cli_detail,
        "active": active,
        "pins": {"image": settings.image_model, "video": settings.video_model},
        "caps": {
            "max_cost_usd": settings.max_cost_usd,
            "max_credits": settings.max_credits,
            "error": settings.cap_error,
        },
        # A model_params key the runner owns is a refusal, not a warning; the
        # pane shows it instead of pricing a request that could never be paid.
        "model_params_error": settings.model_params_error,
        # One paid generation at a time, plus the last outcome that cannot be
        # known. No secrets, no signed URLs: the request id and the price only.
        # When this answer was produced. The pane compares it with a snapshot
        # taken after a client timeout, so an older snapshot can never keep
        # Generate locked once a newer answer says the job is over (0.3.1).
        "served_at": _now_iso(),
        "in_flight": _in_flight_info(),
        "unknown": _unknown_info(),
        # The client must wait longer than this backend ever runs; it is
        # derived from the route's own deadlines plus its price/I/O slack.
        "generate_timeout_ms": _generate_timeout_ms(settings),
    }


def models_payload() -> tuple[int, dict[str, Any]]:
    settings = _settings()
    pkg = _import_package()
    blocks: dict[str, Any] = {}
    for kind in (pkg.catalog.IMAGE, pkg.catalog.VIDEO):
        try:
            catalog = _models(settings, kind)
        except Exception as exc:  # noqa: BLE001 - report, don't 500
            log.warning("higgsfield: %s model list failed (%s)", kind, exc)
            return _error(
                500, "provider_error", f"Could not read the {kind} model list ({_exc_kind(exc)}). See the plugin log."
            )
        # The id ``auto`` would run for this settings snapshot, from the same
        # provider resolution generation uses (S4). ``resolve_model`` answers
        # the route default here, which is what the pane used to label "Auto"
        # while another model actually ran.
        try:
            resolved = (
                _provider(settings, kind)
                ._resolve_choice(settings, None, pkg.providers.auto.Requirements())[0]
                .id
            )
        except Exception:  # noqa: BLE001 - a broken pick still leaves a usable pane
            resolved = settings.resolve_model(kind, None).id
        rows = [
            {
                "id": "auto",
                "display": "Auto (the plugin's own choice)",
                "auto": True,
                "resolved": resolved,
            }
        ]
        for spec in catalog.values():
            rows.append(
                {
                    "id": spec.id,
                    "display": spec.display,
                    "auto": False,
                    "price": spec.price,
                    "speed": spec.speed,
                    "strengths": spec.strengths,
                    "modalities": list(spec.modalities),
                    "aspect_ratios": list(spec.aspect_ratios),
                    "resolutions": list(spec.resolutions),
                    "durations": [value for value in spec.durations if value > 0],
                    "max_duration": max(
                        [spec.max_duration, *[d for d in spec.durations if d > 0], 0]
                    ),
                    "supports_audio": spec.supports_audio,
                }
            )
        pinned = (
            settings.image_model if kind == pkg.catalog.IMAGE else settings.video_model
        )
        blocks[kind] = {
            "models": rows,
            # What a generation would run right now, and what is actually pinned.
            # ``pinned`` is never invented: an empty setting means "the route
            # default", not "auto", or the pane would show a router the user
            # never chose while the agent path ran a fixed model.
            "active": settings.resolve_model(kind, None).id,
            "pinned": pinned,
        }
    return 200, {
        "ok": True,
        "route": settings.route_hint,
        "ready": settings.mode is not None,
        **blocks,
    }


def estimate_payload(body: Any) -> tuple[int, dict[str, Any]]:
    settings = _settings()
    try:
        request = _parse_request(settings, body)
        if settings.cap_error:
            # D-CAP-2: fail closed before any HTTP call or subprocess.
            allowed, reason = _check_cap(settings, None)
            price = _Price(None, "", reason)
        else:
            price = _quote(settings, request)
            allowed, reason = _check_cap(settings, price.amount)
        token = _remember(
            _fingerprint(settings, settings.route_hint, request),
            price,
            allowed,
            reason,
        )
    except _Refusal as refusal:
        log.info("higgsfield: estimate refused (%s)", refusal.kind)
        return _error(refusal.status, refusal.kind, refusal.message, hint=refusal.hint)
    except _import_package().errors.HiggsfieldError as exc:
        log.info("higgsfield: estimate failed (%s)", exc.kind)
        return _error(502, exc.kind, exc.message, hint=exc.hint)
    except Exception as exc:  # noqa: BLE001 - the pane must show a message, not a 500 page
        log.warning("higgsfield: estimate crashed (%s)", type(exc).__name__)
        log.warning("higgsfield: price check failed (%s)", exc)
        return _error(502, "provider_error", f"The price check failed ({_exc_kind(exc)}). See the plugin log.")
    log.info(
        "higgsfield: estimate %s %s priced=%s",
        request.kind,
        request.spec.id,
        price.amount is not None,
    )
    cap, cap_field = _cap(settings)
    return 200, {
        "ok": True,
        "estimate_id": token,
        "request": request.echo(),
        "estimate": {
            "kind": request.kind,
            "model": request.spec.id,
            "route": settings.route_hint,
            "amount": price.amount,
            "currency": price.currency,
            "text": price.text,
            "allowed": allowed,
            "reason": reason,
            "cap": cap,
            "cap_field": cap_field,
        },
    }


def generate_payload(body: Any) -> tuple[int, dict[str, Any]]:
    settings = _settings()
    pkg = _import_package()
    try:
        request = _parse_request(settings, body)
    except _Refusal as refusal:
        return _error(refusal.status, refusal.kind, refusal.message, hint=refusal.hint)
    except Exception as exc:  # noqa: BLE001 - a bad body must not 500 the pane
        log.warning("higgsfield: generate request rejected (%s)", exc)
        return _error(400, "invalid_input", f"That request could not be read ({_exc_kind(exc)}).")
    token = _text(body.get("estimate_id"), 200) if isinstance(body, dict) else ""
    if not token:
        return _error(
            409,
            "estimate_required",
            "Price this request first: click Estimate, check the price, then Generate.",
        )
    record = _peek(token)
    if record is None:
        return _error(
            409,
            "estimate_stale",
            "That estimate has expired or was already used. Price the request again.",
        )
    if record.fingerprint != _fingerprint(settings, settings.route_hint, request):
        return _error(
            409,
            "estimate_stale",
            "The request changed after it was priced. Click Estimate again for the new one.",
        )
    allowed, reason = _check_cap(settings, record.amount)
    if not record.allowed or not allowed:
        return _error(
            409,
            "cost_limit",
            record.reason or reason or "This request is above the configured cap.",
        )
    confirm = isinstance(body, dict) and body.get("confirm_after_unknown") is True
    previous = _unknown_info()
    if previous is not None and not confirm:
        # The last generation's outcome is not knowable. A second paid submit
        # needs an explicit "I checked the dashboard", never a plain retry.
        log.info("higgsfield: generate refused until the unknown outcome is confirmed")
        return _previous_unknown_body(previous)
    if not _GENERATION_LOCK.acquire(blocking=False):
        # One paid generation per process. The first handler keeps running even
        # if its client disconnected, so its lock is the hard stop.
        log.info("higgsfield: generate refused, another generation is in flight")
        return _in_progress_body(_in_flight_info())
    try:
        if _take(token) is None:
            # Another click claimed it between the checks; never run twice on one price.
            return _error(
                409,
                "estimate_stale",
                "That estimate has expired or was already used. Price the request again.",
            )
        if confirm:
            _clear_unknown()
        log.info("higgsfield: generate %s %s", request.kind, request.spec.id)
        _set_in_flight(request.spec.id)
        try:
            response = _run(settings, request)
        except pkg.errors.HiggsfieldError as exc:
            if getattr(exc, "outcome_unknown", False):
                return _unknown_body(
                    request, record, str(getattr(exc, "request_id", "") or "")
                )
            return _error(502, exc.kind, exc.message, hint=exc.hint)
        except Exception as exc:  # noqa: BLE001 - a provider crash must not kill the pane
            if getattr(exc, "outcome_unknown", False):
                # The provider failed after the submit point: the job may be
                # running, so the error must not invite a blind retry.
                return _unknown_body(
                    request, record, str(getattr(exc, "request_id", "") or "")
                )
            log.warning("higgsfield: generate crashed (%s)", exc)
            return _error(502, "provider_error", f"Generation failed ({_exc_kind(exc)}). See the plugin log.")
    finally:
        _clear_in_flight()
        _GENERATION_LOCK.release()
    if not isinstance(response, dict) or not response.get("success"):
        if isinstance(response, dict) and response.get("outcome_unknown"):
            return _unknown_body(
                request, record, str(response.get("request_id") or "")
            )
        message = (response or {}).get("error") if isinstance(response, dict) else ""
        kind = (response or {}).get("error_type") if isinstance(response, dict) else ""
        return 200, {
            "ok": False,
            "error": {
                "type": kind or "provider_error",
                "message": message or "Higgsfield reported no result.",
                "hint": "",
            },
        }
    media_path = response.get("image") or response.get("video") or ""
    return 200, {
        "ok": True,
        "media": {
            "kind": request.kind,
            # The remote URL renders in the app; the path is the backend's own cache.
            "url": response.get("url") or "",
            "path": media_path,
            "model": response.get("model") or request.spec.id,
            "modality": response.get("modality") or "",
        },
        "cost": {
            "amount": record.amount,
            "currency": record.currency,
            "text": _price_text(record.amount, record.currency, None),
        },
        "request": request.echo(),
    }


def _run(settings: Any, request: _Request) -> dict[str, Any]:
    """Run the request through the plugin's own provider. Tests replace this."""
    pkg = _import_package()
    image = request.kind == pkg.catalog.IMAGE
    provider = (
        pkg.providers.HiggsfieldImageProvider
        if image
        else pkg.providers.HiggsfieldVideoProvider
    )(_get_config)
    aspect = request.aspect_requested or request.aspect_ratio
    if image:
        return provider.generate(
            prompt=request.prompt,
            aspect_ratio=aspect or "landscape",
            model=request.spec.id,
            resolution=request.resolution or None,
        )
    return provider.generate(
        prompt=request.prompt,
        model=request.spec.id,
        aspect_ratio=aspect or "16:9",
        resolution=request.resolution or None,
        duration=request.duration or None,
    )


# -- routes ------------------------------------------------------------------


@router.get("/status")
def status() -> JSONResponse:
    code, body = status_payload()
    return _json(code, body, _safe_settings())


@router.get("/models")
def models() -> JSONResponse:
    code, body = models_payload()
    return _json(code, body, _safe_settings())


@router.post("/estimate")
def estimate(body: dict[str, Any]) -> JSONResponse:
    code, payload = estimate_payload(body)
    return _json(code, payload, _safe_settings())


@router.post("/generate")
def generate(body: dict[str, Any]) -> JSONResponse:
    code, payload = generate_payload(body)
    return _json(code, payload, _safe_settings())


def _safe_settings() -> Any:
    """Settings for response scrubbing; never raises."""
    try:
        return _settings()
    except Exception:  # noqa: BLE001 - scrubbing is best effort
        return None
