"""The plan-credits route: the official ``higgsfield`` CLI as a subprocess.

``higgsfield generate create <job_set_type> --prompt ... [flags] --wait
--wait-timeout <s> --json`` submits and blocks until the job ends, so the plugin
never polls and never reads the CLI's token file (catalog rule 11). Login stays
the user's job: :class:`HiggsfieldError` with ``kind='auth_required'`` carries
the exact ``higgsfield auth login`` fix when the CLI says it has no session.

Two hard limits: ``shutil.which`` is the only binary discovery, and every spawn
gets a timeout and ``HIGGSFIELD_DISABLE_TELEMETRY=1``.
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from .catalog import IMAGE, ModelSpec
from .errors import HiggsfieldError

#: What the CLI prints when it has no usable session (exit 2 or 4).
_AUTH_MARKERS = (
    "not authenticated",
    "session expired",
    "unauthorized",
    "hf auth login",
    "higgsfield auth login",
)
#: Logged in, but no billing workspace selected — a different fix, so a different kind.
_WORKSPACE_MARKERS = ("no workspace selected", "workspace not selected")
_QUEUE_MARKERS = ("queue is full", "account_queue_full", "too many concurrent")
_BALANCE_MARKERS = ("insufficient", "balance", "out of credits", "payment required")
_TIMEOUT_MARKERS = ("timed out", "timeout", "deadline exceeded")

#: The only environment a child process needs; everything else (including every
#: ``*_KEY``/``*_TOKEN``/``*_SECRET``) is withheld from a third-party binary.
_CHILD_ENV_KEYS = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TERM", "USER")
_REMOTE_PREFIXES = ("data:", "http://", "https://")

Runner = Callable[..., subprocess.CompletedProcess]


class HiggsfieldCLI:
    """Wraps one binary; all calls are bounded and JSON-parsed."""

    def __init__(
        self,
        binary: str,
        *,
        timeout_s: float = 1200.0,
        runner: Runner | None = None,
        temp_dir: str | None = None,
    ) -> None:
        self.binary = binary
        self.timeout_s = timeout_s
        self._run = runner or subprocess.run
        self._temp_dir = temp_dir

    # -- basic --------------------------------------------------------------

    @staticmethod
    def find(binary_path: str = "") -> str | None:
        """``cli_path`` setting when executable, else ``higgsfield`` on ``PATH``."""
        if binary_path:
            candidate = Path(binary_path).expanduser()
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
            return None
        return shutil.which("higgsfield")

    def _exec(self, args: Sequence[str], timeout: float) -> tuple[int, str, str]:
        argv = [self.binary, *args]
        try:
            completed = self._run(
                argv,
                capture_output=True,
                text=True,
                timeout=max(5.0, float(timeout)),
                env=self._env(),
                stdin=subprocess.DEVNULL,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise HiggsfieldError(
                f"`higgsfield {' '.join(args[:3])}` did not finish within "
                f"{int(timeout)}s.",
                "timeout",
                hint="Raise cli_timeout_s, or run the job in the Higgsfield web app.",
            ) from exc
        except (OSError, ValueError) as exc:
            raise HiggsfieldError(
                f"Could not run {self.binary}: {exc}",
                "missing_dependency",
                hint="Install the CLI with `npm install -g @higgsfield/cli`.",
            ) from exc
        return completed.returncode, completed.stdout or "", completed.stderr or ""

    @staticmethod
    def _env() -> dict[str, str]:
        """A minimal child environment plus the telemetry opt-out.

        The child gets the handful of variables any CLI needs to find its own
        config, and nothing else: no Hermes secret, no ``HIGGSFIELD_API_KEY``,
        no provider tokens. The CLI authenticates through its own login, which
        this plugin never reads or copies (catalog rule 11).
        """
        env = {name: os.environ[name] for name in _CHILD_ENV_KEYS if name in os.environ}
        env["HIGGSFIELD_DISABLE_TELEMETRY"] = "1"
        env.setdefault("NO_COLOR", "1")
        return env

    # -- generation ---------------------------------------------------------

    def generate(
        self,
        spec: ModelSpec,
        *,
        prompt: str,
        aspect_ratio: str,
        resolution: str | None = None,
        duration: int | None = None,
        image_url: str | None = None,
        reference_image_urls: list[str] | None = None,
        negative_prompt: str | None = None,
        audio: bool | None = None,
        seed: int | None = None,
        params: dict[str, Any] | None = None,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """Run one ``generate create ... --wait --json`` and return the parsed job."""
        timeout = float(timeout_s or self.timeout_s)
        staging = _Staging(self._temp_dir)
        try:
            argv = ["generate", "create", spec.id, "--prompt", prompt]
            argv += self._media_flags(spec, staging, image_url, reference_image_urls)
            if aspect_ratio:
                argv += ["--aspect_ratio", aspect_ratio]
            if resolution:
                argv += ["--resolution", resolution]
            if duration and spec.kind != IMAGE:
                argv += ["--duration", str(int(duration))]
            if seed is not None and spec.supports_seed:
                argv += ["--seed", str(int(seed))]
            if negative_prompt and spec.supports_negative_prompt:
                argv += ["--negative_prompt", negative_prompt]
            if audio is not None and spec.supports_audio:
                argv += ["--sound", "on" if audio else "off"]
            argv += _param_flags(params or {})
            # The CLI parses this as a Go duration: a bare integer is rejected.
            argv += ["--wait", "--wait-timeout", f"{max(5, int(timeout))}s", "--json"]
            code, out, err = self._exec(argv, timeout + 30.0)
        finally:
            staging.cleanup()
        if code != 0:
            raise _failure_from_output(code, out, err)
        return _parse_job(out, err)

    def logged_in(self) -> bool | None:
        """``True``/``False`` from ``model list``; ``None`` when the check itself failed."""
        try:
            code, out, err = self._exec(["model", "list", "--json"], 60.0)
        except HiggsfieldError:
            return None
        if code == 0:
            return True
        text = f"{out}\n{err}"
        if _looks_workspace_missing(text):
            return None
        return False if _looks_unauthenticated(text) else None

    # -- argv helpers -------------------------------------------------------

    def _media_flags(
        self,
        spec: ModelSpec,
        staging: _Staging,
        image_url: str | None,
        reference_image_urls: list[str] | None,
    ) -> list[str]:
        sources = [value for value in (image_url, *(reference_image_urls or [])) if value]
        if not sources:
            return []
        for source in sources:
            _guard_local_source(source)
        limit = max(1, spec.max_reference_images)
        flags: list[str] = []
        for index, source in enumerate(sources[:limit]):
            local = staging.materialise(source, index)
            if spec.kind == IMAGE:
                flags += ["--image", local]
            elif index == 0:
                flags += ["--start-image", local]
            else:
                flags += ["--image-references", local]
        return flags


class _Staging:
    """Materialises ``data:`` URIs into files the CLI can upload, then cleans up."""

    def __init__(self, base_dir: str | None) -> None:
        self._base = base_dir
        self._root: str | None = None

    def materialise(self, value: str, index: int) -> str:
        if not value.startswith("data:"):
            return value
        header, _, encoded = value.partition(",")
        media = header[5:].split(";", 1)[0] or "image/png"
        suffix = mimetypes.guess_extension(media) or ".png"
        root = self._ensure_root()
        target = Path(root) / f"reference-{index}{suffix}"
        try:
            target.write_bytes(base64.b64decode(encoded, validate=False))
        except (ValueError, OSError) as exc:
            raise HiggsfieldError(
                "Could not write an inline image reference to disk.", "invalid_input"
            ) from exc
        return str(target)

    def _ensure_root(self) -> str:
        if self._root is None:
            self._root = tempfile.mkdtemp(prefix="higgsfield-", dir=self._base)
        return self._root

    def cleanup(self) -> None:
        if self._root:
            shutil.rmtree(self._root, ignore_errors=True)
            self._root = None


def _param_flags(params: dict[str, Any]) -> list[str]:
    """``{"mode": "pro"}`` → ``--mode pro``; booleans become ``true``/``false``."""
    flags: list[str] = []
    reserved = {"prompt", "aspect_ratio", "resolution", "duration", "seed", "sound"}
    for key, value in params.items():
        name = str(key).strip().lstrip("-").replace("-", "_")
        if not name or name in reserved or value is None:
            continue
        if isinstance(value, bool):
            flags += [f"--{name}", "true" if value else "false"]
        elif isinstance(value, (list, tuple)):
            for item in value:
                flags += [f"--{name}", str(item)]
        else:
            flags += [f"--{name}", str(value)]
    return flags


def _looks_unauthenticated(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _AUTH_MARKERS)


def _looks_workspace_missing(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _WORKSPACE_MARKERS)


def _guard_local_source(value: str) -> None:
    """Refuse a local reference path Hermes denies before it reaches disk or the CLI.

    URLs and inline ``data:`` URIs pass through. A local path is checked with the
    same guard the bundled providers use, so a prompt-injected
    ``image_url="/root/.hermes/.env"`` cannot be read or uploaded.
    """
    if value.lower().startswith(_REMOTE_PREFIXES):
        return
    from agent.file_safety import raise_if_read_blocked

    try:
        raise_if_read_blocked(str(Path(value).expanduser()))
    except ValueError as exc:
        raise HiggsfieldError(
            f"Cannot use that reference image: {exc}",
            "invalid_input",
            hint="Pass an http(s) URL or an inline data: URI instead.",
        ) from exc


def _failure_from_output(code: int, stdout: str, stderr: str) -> HiggsfieldError:
    """Map a non-zero exit to ``auth_required`` / queue / balance / generic."""
    text = f"{stdout}\n{stderr}".strip()
    detail = _clean_detail(text)
    if _looks_workspace_missing(text):
        return HiggsfieldError(
            detail or "The Higgsfield CLI is logged in but has no workspace selected.",
            "workspace_missing",
            hint="Run `higgsfield workspace set <id>` (list them with "
            "`higgsfield workspace list`), or `higgsfield workspace unset`",
        )
    if _looks_unauthenticated(text):
        return HiggsfieldError(
            detail or "The Higgsfield CLI is not logged in.",
            "auth_required",
            hint="Run `higgsfield auth login` in a terminal, then retry.",
        )
    lowered = text.lower()
    if any(marker in lowered for marker in _QUEUE_MARKERS):
        return HiggsfieldError(
            detail or "Higgsfield's queue is full; nothing was charged.",
            "account_queue_full",
            hint="Wait a moment, then submit again.",
        )
    if any(marker in lowered for marker in _BALANCE_MARKERS):
        return HiggsfieldError(
            detail or "The Higgsfield account is out of credits.",
            "insufficient_balance",
            hint="Top up your plan in higgsfield.ai, then retry.",
        )
    if any(marker in lowered for marker in _TIMEOUT_MARKERS):
        return HiggsfieldError(
            detail or "The CLI job timed out.", "timeout",
            hint="Raise cli_timeout_s, or check the job in the dashboard.",
        )
    return HiggsfieldError(
        detail or f"`higgsfield` exited with code {code}.",
        "api_error",
        hint="Run the same command in a terminal to see the CLI's full output.",
    )


def _clean_detail(text: str, limit: int = 400) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    useful = [line for line in lines if not line.lower().startswith("hint:")]
    return " ".join(useful)[:limit]


def _loads(text: str) -> Any:
    """Parse the CLI's JSON, tolerating a banner line before the object."""
    stripped = (text or "").strip()
    if not stripped:
        return None
    try:
        return json.loads(stripped)
    except ValueError:
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start, end = stripped.find(opener), stripped.rfind(closer)
        if start != -1 and end > start:
            try:
                return json.loads(stripped[start : end + 1])
            except ValueError:
                continue
    return None


def _parse_job(stdout: str, stderr: str) -> dict[str, Any]:
    body = _loads(stdout)
    if body is None:
        raise HiggsfieldError(
            "The Higgsfield CLI returned no parseable JSON.",
            "invalid_response",
            hint="Run the same command without --json to see what it printed: "
            + _clean_detail(stderr or stdout, 200),
        )
    if isinstance(body, list):
        body = {"results": body}
    if not isinstance(body, dict):
        raise HiggsfieldError(
            "The Higgsfield CLI returned an unexpected JSON shape.", "invalid_response"
        )
    job = body.get("job") or body.get("data") or body
    if isinstance(job, dict):
        return {**body, **job} if job is not body else body
    return body
