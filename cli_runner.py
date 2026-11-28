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
import math
import mimetypes
import os
import re
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from .api_client import _scrub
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
#: Same ceiling as the API route's uploads (`api_client._MAX_REFERENCE_BYTES`);
#: duplicated so the CLI route never imports the HTTP client.
MAX_REFERENCE_BYTES = 64 * 1024 * 1024

#: A free-trial account: `generate cost` works, `generate create` is refused
#: before any charge (CLI 1.2.2, seen live 2026-11-27).
_TRIAL_MARKERS = ("only_mcp_usage_on_trial",)
_TIMEOUT_MARKERS = ("timed out", "timeout", "deadline exceeded")

#: The only ``generate create`` failure kinds that prove no billable job exists.
#: Everything else — an unrecognized nonzero exit, a lost connection, the CLI's
#: own ``--wait`` giving up — may have submitted before it died, so it is an
#: unknown outcome (the dashboard's hard stop). Two groups:
#: * refused before admission, so nothing was created: no login/workspace
#:   (``auth_required``, ``workspace_missing``), a locally refused argument
#:   (``invalid_input``), a cap the plugin applied itself (``cost_limit``), a
#:   full queue or a free trial/plan restriction that answered instead of
#:   accepting (``account_queue_full``, ``plan_required``), no credits
#:   (``insufficient_balance``);
#: * a terminal state Higgsfield does not charge for: a refused prompt
#:   (``content_policy`` / ``nsfw``) or a canceled job (``canceled``).
_CLI_NO_JOB_KINDS = frozenset(
    {
        "auth_required",
        "workspace_missing",
        "invalid_input",
        "cost_limit",
        "account_queue_full",
        "plan_required",
        "insufficient_balance",
        "content_policy",
        "nsfw",
        "canceled",
    }
)

#: The only environment a child process needs; everything else (including every
#: ``*_KEY``/``*_TOKEN``/``*_SECRET`` and ``HIGGSFIELD_API_KEY``) is withheld from
#: a third-party binary.
#: * ``XDG_CONFIG_HOME`` and the ``HIGGSFIELD_*`` pointers tell the CLI *where*
#:   its own login and workspace live (names found in the 1.2.2 binary;
#:   ``HIGGSFIELD_WORKSPACE_ID`` was confirmed to skip the workspace check).
#:   They are locations and ids, not secrets, and they are passed through only
#:   when the user set them; the plugin itself never reads them or opens the
#:   files they point to (catalog rule 11). Without them a user who relocated
#:   their config would look logged out.
#: * Proxy and CA-bundle variables (read by Go's net/http and crypto/x509):
#:   behind a corporate proxy or TLS inspection the CLI cannot reach Higgsfield
#:   without them. A proxy URL may embed proxy credentials; it is passed only
#:   because the network needs it, exactly as every other process gets it.
_CHILD_ENV_KEYS = (
    "PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TERM", "USER",
    "XDG_CONFIG_HOME", "HIGGSFIELD_CONFIG_PATH", "HIGGSFIELD_CREDENTIALS_PATH",
    "HIGGSFIELD_WORKSPACE_ID",
    "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR",
)
#: Always set for the child: no telemetry, no self-update probe.
_CHILD_ENV_FORCED = {
    "HIGGSFIELD_DISABLE_TELEMETRY": "1",
    "HIGGSFIELD_NO_UPDATE_CHECK": "1",
}
_REMOTE_PREFIXES = ("data:", "http://", "https://")
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)
_VERSION_RE = re.compile(r"\bv?(\d+\.\d+\.\d+)\b")
#: ``generate cost`` prices a job without running it; it is one short free call.
COST_TIMEOUT_S = 120.0

Runner = Callable[..., subprocess.CompletedProcess]

#: Params the plugin sets from first-class arguments; a ``model_params`` entry
#: with the same name must not produce a second, conflicting flag.
_FIRST_CLASS_PARAMS = frozenset(
    {"prompt", "aspect_ratio", "resolution", "duration", "seed", "negative_prompt"}
)

#: Every flag name this runner (or the CLI's own blocking mode) owns. A
#: ``model_params`` entry with one of these names would add a second, conflicting
#: flag next to the one built here, or break the cost/generate argv equality, so
#: ``Settings`` refuses such a config instead of sending it.
RESERVED_MODEL_PARAMS = frozenset(
    {
        "model",
        "prompt",
        "aspect_ratio",
        "resolution",
        "duration",
        "seed",
        "negative_prompt",
        "image",
        "start_image",
        "image_references",
        "sound",
        "generate_audio",
        "wait",
        "wait_timeout",
        "wait_interval",
        "json",
    }
)

#: The CLI's flag parser turns a value that looks like a number into one, so a
#: string param whose value is all digits ("768") arrives as a number and fails
#: "should be string, got number". Such a value is never sent as a resolution.
_NUMERIC = re.compile(r"^[+-]?\d+(\.\d+)?$")

LOGIN_FIX = "log in with `higgsfield auth login`, then retry"
#: A CLI that was never logged in prints the same "No workspace selected." as
#: one that is logged in without a workspace, so the fix has to name both steps.
WORKSPACE_FIX = (
    "not logged in yet? run `higgsfield auth login` first (on a headless server "
    "use the SSH-tunnel recipe in docs/setup.md); then run "
    "`higgsfield workspace list` and `higgsfield workspace set <id>`"
)


class Readiness(NamedTuple):
    """``state`` is ``ready``, ``not_ready`` (log in / pick a workspace) or ``unknown``.

    ``models`` is the parsed answer of the probe's own ``model list --json`` when
    it was one, so the caller can keep it without spawning the CLI again (C15).
    ``None`` means "nothing usable" — a failed or unparsable probe.
    """

    state: str
    detail: str
    models: tuple[dict[str, Any], ...] | None = None


def _timed_out(args: Sequence[str], timeout: float) -> HiggsfieldError:
    creating = list(args[:2]) == ["generate", "create"]
    error = HiggsfieldError(
        f"`higgsfield {' '.join(args[:3])}` did not finish within {int(timeout)}s.",
        "timeout",
        hint=(
            "The Higgsfield CLI has no cancel command: the job may still finish "
            "and be billed. Check the Higgsfield dashboard/history before retrying."
        ),
    )
    # Only `generate create` may have submitted before the deadline. A free
    # `generate cost` / `model list` timeout proves nothing is running, so it
    # must not make the next generation wait for a dashboard check.
    if creating:
        error.outcome_unknown = True
    return error


def _cannot_run(binary: str, exc: BaseException) -> HiggsfieldError:
    return HiggsfieldError(
        f"Could not run {binary}: {exc}",
        "missing_dependency",
        hint="Install the CLI with `npm install -g @higgsfield/cli`.",
    )


def _kill_process_group(proc: subprocess.Popen) -> None:
    """SIGKILL the child's whole session, so the shim's grandchild dies too."""
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:  # it exited between the timeout and the kill
            pass
    else:  # pragma: no cover - Windows has no process groups
        proc.kill()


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
        self._run = runner
        self._temp_dir = temp_dir

    # -- basic --------------------------------------------------------------

    def _exec(self, args: Sequence[str], timeout: float) -> tuple[int, str, str]:
        """Run the binary bounded; on timeout kill the whole process group.

        The real ``higgsfield`` on PATH is an npm shim (``bin/run.js``) that
        spawns the vendor binary as a child, so killing only the shim would
        leave the job running. The default path therefore starts a new session
        and kills the group; an injected test ``runner`` keeps its
        ``subprocess.run``-shaped contract.
        """
        argv = [self.binary, *args]
        limit = max(5.0, float(timeout))
        if self._run is not None:
            try:
                completed = self._run(
                    argv,
                    capture_output=True,
                    text=True,
                    timeout=limit,
                    env=self._env(),
                    stdin=subprocess.DEVNULL,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise _timed_out(args, timeout) from exc
            except (OSError, ValueError) as exc:
                raise _cannot_run(self.binary, exc) from exc
            return completed.returncode, completed.stdout or "", completed.stderr or ""
        try:
            proc = subprocess.Popen(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=self._env(),
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
        except (OSError, ValueError) as exc:
            raise _cannot_run(self.binary, exc) from exc
        try:
            out, err = proc.communicate(timeout=limit)
        except subprocess.TimeoutExpired as exc:
            _kill_process_group(proc)
            try:
                proc.communicate(timeout=5)  # reap the killed group
            except subprocess.TimeoutExpired:
                # A grandchild that called setsid can hold the pipes open even
                # after killpg; close our ends and reap with a bound, not forever.
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except OSError:
                            pass
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            raise _timed_out(args, timeout) from exc
        except BaseException:
            # A KeyboardInterrupt or cancellation must not leave the job running.
            _kill_process_group(proc)
            raise
        return proc.returncode, out or "", err or ""

    @staticmethod
    def _env() -> dict[str, str]:
        """A minimal child environment plus the telemetry and update-check opt-outs.

        The child gets the handful of variables any CLI needs to find its own
        config, and nothing else: no Hermes secret, no ``HIGGSFIELD_API_KEY``,
        no provider tokens. The CLI authenticates through its own login, which
        this plugin never reads or copies (catalog rule 11).
        """
        env = {name: os.environ[name] for name in _CHILD_ENV_KEYS if name in os.environ}
        env.update(_CHILD_ENV_FORCED)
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
        max_credits: float = 0.0,
    ) -> dict[str, Any]:
        """Run one ``generate create ... --wait --json`` and return the parsed job.

        Bounded by ``self.timeout_s`` (the ``cli_timeout_s`` setting): it is the
        CLI's ``--wait-timeout`` and, plus 30 s, the subprocess kill deadline.
        With ``max_credits`` set, the same call is priced first (see
        :meth:`check_cost`) and nothing is generated when the price is above it
        or cannot be read.
        """
        timeout = float(self.timeout_s)
        staging = _Staging(self._temp_dir)
        try:
            argv = self.generate_argv(
                spec,
                staging=staging,
                prompt=prompt,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                duration=duration,
                image_url=image_url,
                reference_image_urls=reference_image_urls,
                negative_prompt=negative_prompt,
                audio=audio,
                seed=seed,
                params=params,
                timeout_s=timeout,
            )
            if max_credits:
                self.check_cost(argv, max_credits)
            try:
                code, out, err = self._exec(argv, timeout + 30.0)
            except HiggsfieldError:
                # `_timed_out` marks itself unknown; a spawn failure does not.
                raise
            except Exception as exc:  # noqa: BLE001 - the child may have submitted
                try:
                    exc.outcome_unknown = True  # type: ignore[attr-defined]
                except (AttributeError, TypeError):  # pragma: no cover - exotic exception
                    pass
                raise
        finally:
            staging.cleanup()
        if code != 0:
            error = _failure_from_output(code, out, err)
            if error.kind not in _CLI_NO_JOB_KINDS:
                # The child may have submitted before it died: the CLI's own
                # --wait timing out, a lost connection, a crash with output we
                # do not recognize. Never "nothing happened" (G2).
                error.outcome_unknown = True
                error.message += (
                    " The job may have been created before the CLI failed, so it "
                    "may still finish and be billed."
                )
                error.hint = (
                    "Do not resubmit until you have checked the job in the "
                    "Higgsfield dashboard."
                )
            raise error
        try:
            return _parse_job(out, err)
        except HiggsfieldError as exc:
            # exit 0 means the job was created; an answer we cannot read leaves
            # it running (and billable), never "nothing happened".
            exc.outcome_unknown = True
            raise

    def generate_argv(
        self,
        spec: ModelSpec,
        *,
        staging: _Staging,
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
    ) -> list[str]:
        """The exact argument list (without the binary) for one generation.

        Public so the contract test and ``scripts/live_smoke.py`` can show or
        run precisely what :meth:`generate` would send. Local files for media
        flags live in ``staging`` and vanish with ``staging.cleanup()``.
        """
        timeout = float(timeout_s or self.timeout_s)
        argv = ["generate", "create", spec.id, "--prompt", prompt]
        argv += self._media_flags(spec, staging, image_url, reference_image_urls)
        taken = set(_FIRST_CLASS_PARAMS)
        # Only params the model has: a spec without aspect ratios / resolutions has
        # no such param (Minimax Hailuo), and the CLI refuses unknown params.
        if aspect_ratio and spec.aspect_ratios:
            argv += ["--aspect_ratio", aspect_ratio]
        if resolution and spec.resolutions and not _NUMERIC.match(resolution):
            argv += ["--resolution", resolution]
        if duration and spec.kind != IMAGE and (spec.durations or spec.min_duration):
            argv += ["--duration", str(int(duration))]
        if seed is not None and spec.supports_seed:
            argv += ["--seed", str(int(seed))]
        if negative_prompt and spec.supports_negative_prompt:
            argv += ["--negative_prompt", negative_prompt]
        if audio is not None and spec.supports_audio:
            name, value = _audio_param(spec, audio)
            argv += [f"--{name}", value]
            taken.add(name)  # an explicit request beats the catalog default
        argv += _param_flags(params or {}, taken)
        # The CLI parses this as a Go duration: a bare integer is rejected.
        argv += ["--wait", "--wait-timeout", f"{max(5, int(timeout))}s", "--json"]
        return argv

    def readiness(self) -> Readiness:
        """Can this CLI generate? One free ``model list`` call; never spends.

        The answer to that call is returned as ``models`` when it parses, so the
        caller can fill the model cache with the list it already paid for (C15).
        """
        try:
            code, out, err = self._exec(["model", "list", "--json"], 25.0)
        except HiggsfieldError as exc:
            return Readiness("unknown", exc.message)
        if code == 0:
            try:
                models = tuple(_parse_model_list(out))
            except HiggsfieldError:
                models = None
            return Readiness("ready", "logged in, workspace selected", models)
        text = f"{out}\n{err}"
        if _looks_workspace_missing(text):
            return Readiness("not_ready", WORKSPACE_FIX)
        if _looks_unauthenticated(text):
            return Readiness("not_ready", LOGIN_FIX)
        return Readiness("unknown", _clean_detail(text, 200) or f"exit code {code}")

    # -- model discovery ----------------------------------------------------

    def list_models(self, *, timeout_s: float = 25.0) -> list[dict[str, Any]]:
        """``higgsfield model list --json`` as ``[{display_name, job_type, type}]``.

        Free and never spends; a logged-out CLI raises (``workspace_missing`` /
        ``auth_required``) and the caller keeps its cached list.
        """
        code, out, err = self._exec(["model", "list", "--json"], timeout_s)
        if code != 0:
            raise _failure_from_output(code, out, err)
        return _parse_model_list(out)

    def version(self, *, timeout_s: float = 10.0) -> str:
        """The CLI's own version (``1.2.2``), for the cache's provenance."""
        code, out, err = self._exec(["--version"], timeout_s)
        if code != 0:
            raise _failure_from_output(code, out, err)
        match = _VERSION_RE.search(f"{out}\n{err}")
        return match.group(1) if match else _clean_detail(out or err, 80)

    def model_schema(self, model_id: str, *, timeout_s: float = 25.0) -> dict[str, Any]:
        """``higgsfield model get <id> --json``: the model's params and CEL rules."""
        code, out, err = self._exec(["model", "get", model_id, "--json"], timeout_s)
        if code != 0:
            raise _failure_from_output(code, out, err)
        body = _loads(out)
        if not isinstance(body, dict):
            raise HiggsfieldError(
                f"The Higgsfield CLI returned no parseable schema for {model_id}.",
                "invalid_response",
                hint="Run `higgsfield model get " + model_id + " --json` in a terminal.",
            )
        return body

    def check_cost(self, argv: Sequence[str], max_credits: float) -> float:
        """Price the generation ``argv`` describes; raise ``cost_limit`` above the cap.

        ``higgsfield generate cost`` takes the same arguments as ``generate
        create`` and answers ``{"credits": N}``; nothing is generated, so it is
        free. A cap means an unreadable price is a refusal too (fail closed):
        exit 3 is the CLI rejecting the arguments (``invalid_input``), and any
        other failure is ``cost_limit``, with nothing submitted either way.
        """
        cap = float(max_credits)
        cost_args = _cost_argv(argv)
        try:
            code, out, err = self._exec(cost_args, COST_TIMEOUT_S)
        except HiggsfieldError as exc:
            raise HiggsfieldError(
                f"max_credits is {cap:g}, but the price check could not run "
                f"({exc.message}). Nothing was generated or charged.",
                "cost_limit",
                hint="Set max_credits to 0 to skip the price check.",
            ) from exc
        text = f"{out}\n{err}".strip()
        if code == 3:
            raise HiggsfieldError(
                f"The Higgsfield CLI rejected this call's arguments: "
                f"{_clean_detail(text, 300) or 'exit code 3'}. Nothing was generated or charged.",
                "invalid_input",
                hint="Adjust the model, duration or parameters, or set max_credits to 0.",
            )
        if code != 0:
            raise HiggsfieldError(
                f"max_credits is {cap:g}, but `higgsfield generate cost` failed "
                f"(exit {code}): {_clean_detail(text, 300) or 'no output'}. "
                "Nothing was generated or charged.",
                "cost_limit",
                hint="Check the call with `higgsfield generate cost` in a terminal, "
                "or set max_credits to 0.",
            )
        credits = _credits(text)
        if credits is None:
            raise HiggsfieldError(
                f"max_credits is {cap:g}, but `higgsfield generate cost` returned no "
                "readable credit figure, so the cap cannot be applied. "
                "Nothing was generated or charged.",
                "cost_limit",
                hint="Set max_credits to 0 to skip the price check.",
            )
        if credits > cap:
            raise HiggsfieldError(
                f"This generation costs {credits:g} credits, above max_credits "
                f"{cap:g}. Nothing was generated or charged.",
                "cost_limit",
                hint="Raise max_credits, or pick a cheaper model or a shorter duration.",
            )
        return credits

    # -- argv helpers -------------------------------------------------------

    def _media_flags(
        self,
        spec: ModelSpec,
        staging: _Staging,
        image_url: str | None,
        reference_image_urls: list[str] | None,
    ) -> list[str]:
        """Media flags, one repeated flag per source (the CLI's multi-input form).

        Image models get ``--image <x>`` per reference (the documented alias of
        ``--image-references``). Video models get the first source as
        ``--start-image`` when the model has that param, and the rest as repeated
        ``--image-references``; a discovered video model whose schema names only
        ``image_references`` gets every source as ``--image-references``. The
        CLI takes a UUID or a local file path, never a URL, so URLs and ``data:``
        URIs are turned into files first.
        """
        sources = [value for value in (image_url, *(reference_image_urls or [])) if value]
        if not sources:
            return []
        too_many = spec.source_count_problem(len(sources))
        if too_many:
            raise HiggsfieldError(too_many, "invalid_input")
        takes_start = bool(getattr(spec, "cli_video_start", True))
        for source in sources:
            _guard_local_source(source)
        flags: list[str] = []
        for index, source in enumerate(sources):
            local = staging.materialise(source, index)
            if spec.kind == IMAGE:
                flags += ["--image", local]
            elif index == 0 and takes_start:
                flags += ["--start-image", local]
            else:
                flags += ["--image-references", local]
        return flags


def _origin(url: str) -> str:
    """``scheme://host[:port]`` of ``url`` for messages; never the path or query.

    Duplicated from :mod:`api_client` on purpose: this route never imports the
    HTTP client (and with it ``requests``), and an error message that quotes a
    signed URL's query string would leak the signature.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return "an unparseable URL"
    return f"{parts.scheme}://{parts.netloc}" if parts.netloc else "an unknown host"


class _Staging:
    """Turns every reference into something ``generate create`` accepts, then cleans up.

    ``higgsfield generate create --help``: media flags take "a UUID (upload id
    or job id) or a local file path". So a UUID passes through, a ``data:`` URI
    or an http(s) URL is written to a temp file, and a local path is expanded
    (the CLI is not a shell, so ``~`` would stay literal) and must exist.
    """

    def __init__(self, base_dir: str | None) -> None:
        self._base = base_dir
        self._root: str | None = None

    def materialise(self, value: str, index: int) -> str:
        if _UUID_RE.match(value):
            return value
        if value[:5].lower() == "data:":
            return self._write_data_uri(value, index)
        if value.lower().startswith(("http://", "https://")):
            return self._download(value, index)
        # The CLI is not a shell (``~`` would stay literal) and runs in its own
        # cwd: hand it the absolute, symlink-free path _guard_local_source checked.
        path = Path(value).expanduser().resolve()
        if not path.is_file():
            raise HiggsfieldError(
                f"Reference image not found: {value}",
                "invalid_input",
                hint="Pass an existing file, an http(s) URL, a data: URI or a "
                "Higgsfield upload id.",
            )
        return str(path)

    def _write_data_uri(self, value: str, index: int) -> str:
        header, _, encoded = value.partition(",")
        if len(encoded) * 3 // 4 > MAX_REFERENCE_BYTES:
            raise HiggsfieldError(
                "The inline reference is larger than "
                f"{MAX_REFERENCE_BYTES // (1024 * 1024)} MB once decoded.",
                "invalid_input",
                hint="Pass a public https URL or a smaller file.",
            )
        media = header[5:].split(";", 1)[0] or "image/png"
        suffix = mimetypes.guess_extension(media) or ".png"
        target = Path(self._ensure_root()) / f"reference-{index}{suffix}"
        try:
            target.write_bytes(base64.b64decode(encoded, validate=False))
        except (ValueError, OSError) as exc:
            raise HiggsfieldError(
                "Could not write an inline image reference to disk.", "invalid_input"
            ) from exc
        return str(target)

    def _download(self, url: str, index: int) -> str:
        """Fetch a URL through Hermes' SSRF-safe downloader into the staging dir."""
        from agent.image_gen_provider import save_url_image

        try:
            cached = Path(save_url_image(url, prefix="higgsfield-ref"))
            target = Path(self._ensure_root()) / f"reference-{index}{cached.suffix or '.png'}"
            shutil.copyfile(cached, target)
            cached.unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001 - SSRF block, HTTP, size and disk errors alike
            # The URL may be a signed CDN link: its query string is a credential.
            # Report only the origin and the exception type, never str(exc).
            raise HiggsfieldError(
                f"Could not download the reference image from {_origin(url)} "
                f"({type(exc).__name__}).",
                "invalid_input",
                hint="The CLI cannot read URLs itself; use a reachable public image "
                "URL, a local file or a data: URI.",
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


def _audio_param(spec: ModelSpec, audio: bool) -> tuple[str, str]:
    """The audio switch's flag name and value for this model.

    The catalog records which name a model uses as a default param: ``sound``
    takes ``on``/``off`` (Kling), ``generate_audio`` takes ``true``/``false``
    (Seedance, Veo Lite). A model that records neither uses ``generate_audio``.
    Only models whose schema has one of the two set ``supports_audio`` (checked
    against ``tests/fixtures/cli_models/``); Veo 3.1 has neither.
    """
    if "sound" in spec.params:
        return "sound", "on" if audio else "off"
    return "generate_audio", "true" if audio else "false"


def _param_flags(params: dict[str, Any], reserved: frozenset[str] | set[str]) -> list[str]:
    """``{"mode": "pro"}`` → ``--mode pro``; booleans become ``true``/``false``.

    Names in ``reserved`` are set elsewhere and skipped here, so one flag never
    appears twice with different values.
    """
    flags: list[str] = []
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
    ``image_url="~/.hermes/.env"`` cannot be read or uploaded.
    """
    if value.lower().startswith(_REMOTE_PREFIXES):
        return
    from agent.file_safety import raise_if_read_blocked

    try:
        raise_if_read_blocked(str(Path(value).expanduser().resolve()))
    except ValueError as exc:
        raise HiggsfieldError(
            f"Cannot use that reference image: {exc}",
            "invalid_input",
            hint="Pass an http(s) URL or an inline data: URI instead.",
        ) from exc


def _failure_from_output(code: int, stdout: str, stderr: str) -> HiggsfieldError:
    """Map a non-zero exit to ``auth_required`` / trial / queue / balance / generic."""
    text = f"{stdout}\n{stderr}".strip()
    detail = _clean_detail(text)
    if _looks_workspace_missing(text):
        return HiggsfieldError(
            detail or "The Higgsfield CLI has no workspace selected.",
            "workspace_missing",
            hint=WORKSPACE_FIX[:1].upper() + WORKSPACE_FIX[1:] + ".",
        )
    if _looks_unauthenticated(text):
        return HiggsfieldError(
            detail or "The Higgsfield CLI is not logged in.",
            "auth_required",
            hint="Run `higgsfield auth login` in a terminal, then retry.",
        )
    lowered = text.lower()
    if any(marker in lowered for marker in _TRIAL_MARKERS):
        return HiggsfieldError(
            "Higgsfield free-trial accounts cannot generate from the CLI (the trial "
            "only covers Higgsfield's own MCP server). Nothing was charged.",
            "plan_required",
            hint="CLI generation needs a paid Higgsfield plan; or switch to the API "
            "route (`auth_mode: api` with a HIGGSFIELD_API_KEY, billed in USD).",
        )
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
    """The CLI's own words, minus hints and any URL query (a signed link)."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    useful = [line for line in lines if not line.lower().startswith("hint:")]
    return _scrub(" ".join(useful))[:limit]


def _parse_model_list(text: str) -> list[dict[str, Any]]:
    """``model list --json`` -> ``[{display_name, job_type, type}]``."""
    body = _loads(text)
    if isinstance(body, Mapping):
        for key in ("models", "data", "items", "results"):
            if isinstance(body.get(key), list):
                body = body[key]
                break
    if not isinstance(body, list):
        raise HiggsfieldError(
            "The Higgsfield CLI returned no parseable model list.",
            "invalid_response",
            hint="Run `higgsfield model list --json` in a terminal to see what it printed.",
        )
    entries: list[dict[str, Any]] = []
    for item in body:
        if not isinstance(item, Mapping):
            continue
        job_type = str(item.get("job_type") or item.get("id") or "").strip()
        if not job_type:
            continue
        entries.append(
            {
                "display_name": str(item.get("display_name") or item.get("name") or job_type),
                "job_type": job_type,
                "type": str(item.get("type") or ""),
            }
        )
    return entries


def _cost_argv(argv: Sequence[str]) -> list[str]:
    """``generate create <id> ...`` -> the same call priced: ``generate cost ...``.

    ``generate cost`` takes the create arguments but must not wait for a job, so
    the exact waiting tail :meth:`HiggsfieldCLI.generate_argv` appends
    (``--wait --wait-timeout <s> --json``) is dropped; ``--json`` stays. Only
    that literal four-element tail is touched: matching on a *value* that happens
    to read ``--wait-timeout`` would price a different request than the one
    submitted (F4). If the tail is not the one this runner builds, the argv is
    priced unchanged rather than guessed at.
    """
    words = [str(part) for part in argv]
    if len(words) > 1 and words[0] == "generate" and words[1] == "create":
        words[1] = "cost"
    if words[-1:] == ["--json"]:
        # The waiting tail this runner builds: --wait --wait-timeout <s> --json.
        if (
            len(words) >= 5
            and words[-4] == "--wait"
            and words[-3] == "--wait-timeout"
        ):
            return words[:-4] + ["--json"]
        # The CLI also accepts --wait-interval, so tolerate that exact tail.
        if (
            len(words) >= 7
            and words[-6] == "--wait"
            and words[-5] == "--wait-timeout"
            and words[-3] == "--wait-interval"
        ):
            return words[:-6] + ["--json"]
    return words


#: Keys a ``generate cost`` answer may carry its credit figure under.
_CREDIT_KEYS = ("credits", "estimated_credits", "total_credits")


def _credits(text: str) -> float | None:
    """The credit figure in a ``generate cost --json`` answer, or ``None``.

    ``None`` (unreadable, so refused under a cap) also covers a figure that is
    not a finite, non-negative number (NaN, infinity, negative, boolean, list,
    object) and an answer that carries more than one figure: fail closed.
    """
    body = _loads(text)
    bad = object()

    def figure(value: Any) -> Any:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            number = float(value)
            if math.isfinite(number) and number >= 0:
                return number
        return bad

    def walk(node: Any, depth: int = 0) -> Any:
        if depth > 4:
            return None
        if isinstance(node, bool):
            return None
        if isinstance(node, (int, float)):
            return figure(node)
        if isinstance(node, Mapping):
            for key in _CREDIT_KEYS:
                if key in node:
                    return figure(node[key])
            for key in ("data", "cost", "job", "estimate"):
                found = walk(node.get(key), depth + 1)
                if found is not None:
                    return found
        if isinstance(node, list):
            found = [item for item in (walk(entry, depth + 1) for entry in node) if item is not None]
            if len(found) == 1:
                return found[0]
            return bad if found else None
        return None

    result = walk(body)
    return None if result is bad else result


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
