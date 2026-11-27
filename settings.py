"""Plugin settings, read live from ``plugins.entries.<plugin_id>.settings``.

Two rules shape this module:

* the resolved *route* (``api`` or ``cli``) is decided offline — a present key
  first, then the binary on ``PATH`` — so ``is_available()`` never dials out;
* a model id is only meaningful inside the route it came from, so every lookup
  goes through :mod:`catalog` and an unknown id (an OpenRouter slug under
  ``image_gen.model``) falls back to the route default instead of being sent.

The key is read through Hermes' secret scope, never from a file or
``os.environ`` directly, and the CLI binary is only located with ``shutil.which``.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

from agent.secret_scope import get_secret_str

from .catalog import IMAGE, ModelSpec, VIDEO, catalog, default_model

API_KEY_ENV = "HIGGSFIELD_API_KEY"
DEFAULT_BINARY = "higgsfield"
MODES = ("auto", "api", "cli")
PROVIDER_NAME = "higgsfield"

#: ``get(key, default)``. The plugin passes ``ctx.get_config``; tests pass a dict.
Getter = Callable[[str, Any], Any]


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


@dataclass(frozen=True)
class Settings:
    """One snapshot of the plugin's settings. Cheap to rebuild; never cached."""

    auth_mode: str = "auto"
    api_key: str = ""
    image_model: str = ""
    video_model: str = ""
    max_cost_usd: float = 0.0
    image_timeout_s: float = 300.0
    video_timeout_s: float = 900.0
    cli_timeout_s: float = 1200.0
    cli_path: str = ""
    model_params: Mapping[str, Any] = field(default_factory=dict)

    # -- construction -------------------------------------------------------

    @classmethod
    def load(cls, get: Getter, *, use_secret_scope: bool = True) -> "Settings":
        """Build from ``get``; the key also comes from the secret scope by default."""
        mode = str(get("auth_mode", "auto") or "auto").strip().lower()
        raw_params = _as_dict(get("model_params", {}))
        return cls(
            auth_mode=mode if mode in MODES else "auto",
            api_key=_api_key(get, use_secret_scope),
            image_model=str(get("image_model", "") or "").strip(),
            video_model=str(get("video_model", "") or "").strip(),
            max_cost_usd=max(0.0, _as_float(get("max_cost_usd", 0.0), 0.0)),
            image_timeout_s=max(30.0, _as_float(get("image_timeout_s", 300.0), 300.0)),
            video_timeout_s=max(30.0, _as_float(get("video_timeout_s", 900.0), 900.0)),
            cli_timeout_s=max(60.0, _as_float(get("cli_timeout_s", 1200.0), 1200.0)),
            cli_path=str(get("cli_path", "") or "").strip(),
            model_params=raw_params,
        )

    # -- route --------------------------------------------------------------

    @property
    def has_key(self) -> bool:
        return bool(self.api_key)

    @property
    def binary(self) -> Optional[str]:
        """Absolute path to the CLI, or ``None``. ``shutil.which`` only: no spawn."""
        if self.cli_path:
            return self.cli_path if _is_executable(self.cli_path) else None
        return shutil.which(DEFAULT_BINARY)

    @property
    def mode(self) -> Optional[str]:
        """The route to use, or ``None`` when nothing is configured."""
        return self.availability()[0]

    def availability(self) -> tuple[Optional[str], str]:
        """``(mode, reason)`` — the reason is the fix line shown by ``status``."""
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
        if self.binary:
            return "cli", f"Auto: no key, using the CLI at {self.binary}."
        return None, (
            "Nothing configured: no API key and no `higgsfield` binary. Run "
            "`hermes higgsfield setup`."
        )

    # -- models -------------------------------------------------------------

    def resolve_model(self, kind: str, requested: Optional[str] = None) -> ModelSpec:
        """Plugin setting > the tool's configured model (when it is ours) > default."""
        mode = self.mode or "cli"
        models = catalog(mode, kind)
        for candidate in (self._configured(kind), requested):
            name = (candidate or "").strip()
            if name and name in models:
                return models[name]
        return models[default_model(mode, kind)]

    def _configured(self, kind: str) -> str:
        return self.image_model if kind == IMAGE else self.video_model

    def extra_params(self, spec: ModelSpec) -> dict[str, Any]:
        """Per-model overrides from ``model_params.<id>``, on top of the catalog."""
        merged = dict(spec.params)
        override = self.model_params.get(spec.id)
        if isinstance(override, Mapping):
            merged.update({str(k): v for k, v in override.items()})
        return merged

    def masked_key(self) -> str:
        """``abcd…wxyz`` for status output. Never the full key."""
        key = self.api_key
        if not key:
            return "(none)"
        key_id = key.split(":", 1)[0]
        if len(key_id) <= 6:
            return f"{key_id[:2]}…"
        return f"{key_id[:4]}…{key_id[-2:]}"


def _api_key(get: Getter, use_secret_scope: bool) -> str:
    """The stored setting first (what config_schema writes), then the secret scope."""
    raw = get("api_key", "")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return get_secret_str(API_KEY_ENV).strip() if use_secret_scope else ""


def _is_executable(path: str) -> bool:
    from pathlib import Path

    candidate = Path(path).expanduser()
    return candidate.is_file() and candidate.stat().st_mode & 0o111 != 0
