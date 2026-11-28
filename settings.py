"""Plugin settings, read live from ``plugins.entries.<plugin_id>.settings``.

Two rules shape this module:

* the resolved *route* (``api`` or ``cli``) is decided offline, so
  ``is_available()`` never dials out: ``auto`` is the API route when a key is
  present and unavailable otherwise; the CLI route (a host-wide login) runs only
  when ``auth_mode`` is ``cli`` (catalog rule 11);
* a model id is only meaningful inside the route it came from, so every lookup
  goes through :mod:`catalog` and an unknown id (an OpenRouter slug under
  ``image_gen.model``) falls back to the route default instead of being sent.

The key is read through Hermes' secret scope, never from a file or
``os.environ`` directly, and the CLI binary is only located with ``shutil.which``.
"""

from __future__ import annotations

import math
import os
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agent.secret_scope import UnscopedSecretError, get_secret_str

from .auto import AUTO
from .catalog import IMAGE, VIDEO, ModelSpec, catalog, default_model
from .cli_runner import RESERVED_MODEL_PARAMS

API_KEY_ENV = "HIGGSFIELD_API_KEY"
DEFAULT_BINARY = "higgsfield"
MODES = ("auto", "api", "cli")
PROVIDER_NAME = "higgsfield"

#: ``get(key, default)``. The plugin passes ``ctx.get_config``; tests pass a dict.
Getter = Callable[[str, Any], Any]


def _as_quality(raw: Any) -> str:
    """``standard`` or ``high``; anything else falls back to ``standard``.

    A typo must not silently invert a spending ladder, so an unknown value is
    read as the cheap-first walk rather than raising at request time.
    """
    value = str(raw or "").strip().lower()
    return "high" if value in {"high", "best", "quality"} else "standard"


def _as_float(value: Any, default: float) -> float:
    """``value`` as a finite float, else ``default``: ``inf``/``nan`` never become a deadline."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _as_cap(value: Any, name: str) -> tuple[float, str]:
    """Parse a spending cap: ``0`` turns it off, anything unreadable is an error.

    A typo must never look like "off" -- that would silently stop the guard
    from protecting spending. The value becomes ``0.0`` *and* an error the
    paid paths refuse on, so the misconfiguration is visible instead of
    quietly free.
    """
    if isinstance(value, bool):
        # ``true`` is an int to Python and would silently become a $1 cap.
        return 0.0, (
            f"{name} must be a number, not {value!r}; use a plain number, "
            "or 0 to turn the cap off"
        )
    if value is None or value == "" or value == 0:
        return 0.0, ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0, (
            f"{name} is not a number ({value!r}); use a plain number, "
            "or 0 to turn the cap off"
        )
    if not math.isfinite(number) or number < 0:
        return 0.0, (
            f"{name} must be a finite, non-negative number (got {value!r}); "
            "use 0 to turn the cap off"
        )
    return number, ""


def _as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _as_model_params(value: Any) -> tuple[dict[str, Any], str]:
    """``model_params`` with a clear error for keys the CLI runner itself builds.

    ``wait``, ``wait-timeout``, ``prompt``, ``image`` and friends already have a
    first-class source; a ``model_params`` entry with the same name appends a
    second flag, and a value that reads ``--wait-timeout`` can even unbalance the
    free ``generate cost`` call against the paid one (F4). Refusing the config is
    safer than sending a request nobody can predict, so the error names every
    offending key and the paid paths refuse while it is set.
    """
    params = _as_dict(value)
    problems: list[str] = []
    for model_id, override in params.items():
        if not isinstance(override, Mapping):
            continue
        for key in override:
            name = str(key).strip().lstrip("-").replace("-", "_")
            if name in RESERVED_MODEL_PARAMS:
                problems.append(
                    f"model_params.{model_id}.{key} sets `--{name.replace('_', '-')}`, "
                    "which the plugin builds from the request itself"
                )
    if not problems:
        return params, ""
    return params, (
        "; ".join(problems) + ". Remove those keys (use the prompt, model, aspect "
        "ratio, resolution, duration, seed, negative_prompt and audio controls), "
        "or the paid calls stay refused."
    )


#: Said wherever the CLI route is offered or chosen (catalog rule 11).
CLI_LOGIN_SCOPE = (
    "The CLI login is host-wide: every Hermes profile on this machine shares it, "
    "and it is not profile-scoped."
)


@dataclass(frozen=True)
class Settings:
    """One snapshot of the plugin's settings. Cheap to rebuild; never cached."""

    auth_mode: str = "auto"
    api_key: str = ""
    image_model: str = ""
    video_model: str = ""
    max_cost_usd: float = 0.0
    max_credits: float = 0.0
    image_timeout_s: float = 300.0
    video_timeout_s: float = 900.0
    cli_timeout_s: float = 1200.0
    cli_path: str = ""
    #: Hours a cached ``higgsfield model list`` stays fresh; 0 turns CLI model
    #: discovery off (the curated catalog only).
    model_cache_ttl_hours: float = 24.0
    #: Which way ``auto`` walks its quality ladder: ``standard`` from the cheap
    #: end, ``high`` from the best end. Only read when a model is ``auto``.
    auto_quality: str = "standard"
    model_params: Mapping[str, Any] = field(default_factory=dict)
    #: Set when the secret scope refused the key read (multiplexed gateway with no
    #: profile scope). The route is then unknown, never silently the CLI.
    secret_error: str = ""
    #: Set when a spending cap exists but cannot be read (``"ten"``, ``inf``,
    #: a negative number). The paid paths refuse while it is set: a cap that
    #: cannot be enforced is not the same as no cap.
    cap_error: str = ""
    #: Set when ``model_params`` tries to set a flag the runner builds itself
    #: (``wait``, ``prompt``, ...). The paid paths refuse while it is set.
    model_params_error: str = ""
    #: Hermes' own ``image_gen.model`` / ``video_gen.model``. When the id belongs to
    #: the active route's catalog it beats the plugin setting (see resolve_model).
    host_image_model: str = ""
    host_video_model: str = ""

    # -- construction -------------------------------------------------------

    @classmethod
    def load(cls, get: Getter, *, use_secret_scope: bool = True) -> Settings:
        """Build from ``get``; the key also comes from the secret scope by default."""
        mode = str(get("auth_mode", "auto") or "auto").strip().lower()
        raw_params, params_error = _as_model_params(get("model_params", {}))
        # A forced CLI route never reads the key: the CLI bills the plan, and an
        # unexpected secret-scope failure must not break a route that needs none.
        if mode == "cli":
            api_key, secret_error = "", ""
        else:
            api_key, secret_error = _api_key(use_secret_scope)
        max_cost_usd, cost_error = _as_cap(get("max_cost_usd", 0.0), "max_cost_usd")
        max_credits, credit_error = _as_cap(get("max_credits", 0.0), "max_credits")
        return cls(
            auth_mode=mode if mode in MODES else "auto",
            api_key=api_key,
            secret_error=secret_error,
            image_model=str(get("image_model", "") or "").strip(),
            video_model=str(get("video_model", "") or "").strip(),
            max_cost_usd=max_cost_usd,
            max_credits=max_credits,
            cap_error="; ".join(error for error in (cost_error, credit_error) if error),
            model_params_error=params_error,
            image_timeout_s=max(30.0, _as_float(get("image_timeout_s", 300.0), 300.0)),
            video_timeout_s=max(30.0, _as_float(get("video_timeout_s", 900.0), 900.0)),
            cli_timeout_s=max(60.0, _as_float(get("cli_timeout_s", 1200.0), 1200.0)),
            cli_path=str(get("cli_path", "") or "").strip(),
            model_cache_ttl_hours=max(
                0.0, _as_float(get("model_cache_ttl_hours", 24.0), 24.0)
            ),
            auto_quality=_as_quality(get("auto_quality", "standard")),
            model_params=raw_params,
            host_image_model=_host_model(IMAGE),
            host_video_model=_host_model(VIDEO),
        )

    # -- route --------------------------------------------------------------

    @property
    def has_key(self) -> bool:
        return bool(self.api_key)

    @property
    def binary(self) -> str | None:
        """Absolute path to the CLI, or ``None``. ``shutil.which`` only: no spawn.

        ``cli_path`` comes back expanded and resolved (``~``, relative to the
        working directory, symlinks): the CLI is spawned without a shell, so the
        path that passed the check has to be the one that runs.
        """
        if self.cli_path:
            return _executable_path(self.cli_path)
        return shutil.which(DEFAULT_BINARY)

    @property
    def mode(self) -> str | None:
        """The route to use, or ``None`` when nothing is configured."""
        return self.availability()[0]

    def availability(self) -> tuple[str | None, str]:
        """``(mode, reason)`` — the reason is the fix line shown by ``status``."""
        if self.secret_error and self.auth_mode != "cli":
            # Falling back to the CLI here would bill a host-wide CLI login that may
            # belong to another profile; only an explicit `cli` choice may use it.
            return None, (
                f"Secret scope unavailable: {self.secret_error} Not falling back to "
                "the CLI route; set auth_mode to cli to use the CLI login on purpose."
            )
        if self.auth_mode == "api":
            if self.has_key:
                return "api", "API mode (forced): key present."
            return None, (
                "API mode is forced but no key is stored. Run "
                "`hermes higgsfield setup`, or set auth_mode to auto/cli."
            )
        if self.auth_mode == "cli":
            if self.binary:
                return "cli", f"CLI mode (forced): {self.binary}."
            return None, (
                "CLI mode is forced but the `higgsfield` binary is missing. "
                "Install it with `npm install -g @higgsfield/cli`, then log in "
                "with `higgsfield auth login`."
            )
        if self.has_key:
            return "api", "Auto: API key present."
        # Catalog rule 11: auto never falls back to the CLI. Its login is not this
        # profile's credential, so using (and billing) it is an explicit choice.
        if self.binary:
            return None, (
                f"Auto: no API key stored, so nothing runs. A Higgsfield CLI was found at "
                f"{self.binary}; `hermes higgsfield mode cli` (or `/higgsfield mode cli`) "
                f"uses that CLI's login. {CLI_LOGIN_SCOPE} Or store a key with "
                "`hermes higgsfield setup`."
            )
        return None, (
            "Nothing configured: no API key and no `higgsfield` binary. Run "
            "`hermes higgsfield setup`."
        )

    @property
    def route_hint(self) -> str:
        """The route whose catalog applies: the active one, else the one configured.

        ``auto`` only ever runs the API route, so an unavailable ``auto`` (no key
        yet) shows the API catalog; only ``auth_mode: cli`` means the CLI catalog.
        """
        return self.mode or ("cli" if self.auth_mode == "cli" else "api")

    # -- models -------------------------------------------------------------

    def models(self, kind: str, *, route: str | None = None) -> dict[str, ModelSpec]:
        """The route's catalog for one media kind: curated, plus discovered CLI ids.

        The curated catalog always wins and is always present. On the CLI route,
        with discovery on (``model_cache_ttl_hours > 0``), the cached
        ``higgsfield model list`` adds every listed image/video model that is not
        curated. Reading the cache is a file read: no subprocess, no network, so
        this is safe in ``capabilities()``, ``list_models()`` and
        ``default_model()``.
        """
        mode = route or self.route_hint
        curated = catalog(mode, kind)
        if mode != "cli" or self.model_cache_ttl_hours <= 0:
            return curated
        from .discovery import cache_for, merged

        return merged(curated, cache_for(self).specs(kind, curated=curated))

    def resolve_model(
        self, kind: str, requested: str | None = None, *, route: str | None = None
    ) -> ModelSpec:
        """The model a call runs. First hit wins, each only if it is in this route's catalog:

        1. ``requested``: the model Hermes passed to ``generate()``;
        2. the host's ``<kind>_gen.model`` (what ``hermes tools`` writes);
        3. the plugin setting ``<kind>_model``;
        4. the route default.

        Hermes calls ``generate(model=<kind>_gen.model or default_model())`` and
        builds the tool schema from that same id, so the host's choice has to win
        here too, or the schema would describe one model while another one runs.
        Without ``requested`` (``capabilities()``, ``default_model()``, ``status``)
        the same order applies from step 2, so all three agree. A foreign id (an
        OpenRouter or FAL slug) is skipped, never sent. On the CLI route with
        discovery on, the catalog also holds the ids the cached CLI list names
        (see :meth:`models`).
        """
        mode = route or self.route_hint
        models = self.models(kind, route=mode)
        for candidate in (requested, self.host_model(kind), self._configured(kind)):
            name = (candidate or "").strip()
            if name and name in models:
                return models[name]
        return models[default_model(mode, kind)]

    def host_model(self, kind: str) -> str:
        """Hermes' ``<kind>_gen.model`` as read at load time (may be a foreign id)."""
        return self.host_image_model if kind == IMAGE else self.host_video_model

    def wants_auto(self, kind: str, requested: str | None = None) -> bool:
        """True when ``auto`` is the effective model choice for ``kind``.

        ``auto`` is opt-in and follows today's precedence: an explicit host
        ``<kind>_gen.model`` that names a model of this route still wins over
        the plugin's ``<kind>_model`` setting, so setting the plugin to ``auto``
        never overrides a model the host pinned. A *foreign* host id (an
        OpenRouter or FAL slug) is ignored here, exactly as ``resolve_model``
        ignores it — otherwise another provider's choice would silently disable
        the router. A caller passing ``model="auto"`` asks for the router
        directly; the comparison is case-insensitive.
        """
        requested_id = (requested or "").strip()
        if requested_id.lower() == AUTO:
            return True
        if requested_id and requested_id in self.models(kind):
            # An explicit id this route can actually run beats the plugin's
            # ``auto``: the caller asked for that model, so honour it. A
            # *foreign* id (another route's, or another provider's) falls
            # through, so it can never silently disable the router.
            return False
        host = self.host_model(kind).strip().lower()
        if host == AUTO:
            return True
        if host and self.host_override(kind):
            return False
        return self._configured(kind).strip().lower() == AUTO

    def host_override(self, kind: str, *, route: str | None = None) -> str:
        """The host's ``<kind>_gen.model`` when it is in this route's catalog, else ``""``.

        Such an id takes precedence over the plugin's ``<kind>_model`` setting.
        """
        mode = route or self.route_hint
        name = self.host_model(kind).strip()
        return name if name and name in self.models(kind, route=mode) else ""

    def _configured(self, kind: str) -> str:
        return self.image_model if kind == IMAGE else self.video_model

    def extra_params(self, spec: ModelSpec, *, with_sources: bool = False) -> dict[str, Any]:
        """Per-model overrides from ``model_params.<id>``, on top of the catalog.

        ``with_sources``: the call carries source images, so the catalog's
        ``reference_params`` replace its defaults (Seedance 2.5 ``mode``). The
        user's own ``model_params`` still win.
        """
        merged = dict(spec.params)
        if with_sources:
            merged.update(spec.reference_params)
        override = self.model_params.get(spec.id)
        if isinstance(override, Mapping):
            merged.update({str(k): v for k, v in override.items()})
        return merged

    def masked_key(self) -> str:
        """``abcd…wxyz`` for status output. Never the full key."""
        return mask_key(self.api_key) if self.api_key else "(none)"


def mask_key(value: str) -> str:
    """Show only a few characters of the key id; never the secret half."""
    key_id = (value or "").split(":", 1)[0]
    if len(key_id) <= 6:
        return f"{key_id[:2]}…"
    return f"{key_id[:4]}…{key_id[-2:]}"


def _api_key(use_secret_scope: bool) -> tuple[str, str]:
    """``(key, error)``: the API key, read only through the secret scope.

    ``config_schema`` declares the key as a ``secret``, which Hermes stores in the
    profile's ``.env`` and exposes through ``get_secret``; reading it any other way
    would put a credential in plaintext config (catalog rule 11). Only Hermes'
    ``UnscopedSecretError`` (a multiplexed session with no profile scope) is
    caught, and it is reported instead of being read as "no key"; any other
    failure is a real bug and propagates.
    """
    if not use_secret_scope:
        return "", ""
    try:
        return (get_secret_str(API_KEY_ENV) or "").strip(), ""
    except UnscopedSecretError as exc:
        return "", str(exc) or "no profile secret scope is active"


def _host_model(kind: str) -> str:
    """Hermes' ``<kind>_gen.model`` (read-only, cached by Hermes), or ``""``.

    The same public helpers the bundled image/video plugins use. A missing or
    unreadable config only means "no host preference", never a failed load.
    """
    try:
        from hermes_cli.config import cfg_get, load_config_readonly

        value = cfg_get(load_config_readonly(), f"{kind}_gen", "model")
    except Exception:  # noqa: BLE001 - optional context; any config error = no preference
        return ""
    return value.strip() if isinstance(value, str) else ""


def _executable_path(path: str) -> str | None:
    """``path`` expanded and resolved when it is an executable file, else ``None``.

    Windows has no POSIX execute bits: a normal ``.exe`` carries none and is still
    runnable, so the bit test applies only where the platform defines it.
    """
    from pathlib import Path

    try:
        candidate = Path(path).expanduser().resolve()
        if candidate.is_file() and (
            os.name == "nt" or candidate.stat().st_mode & 0o111 != 0
        ):
            return str(candidate)
    except (OSError, RuntimeError):  # unreadable, or a symlink loop
        return None
    return None
