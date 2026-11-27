"""Higgsfield Cloud API client: submit, poll, estimate, upload, download.

Shape of the protocol (docs.higgsfield.ai; openapi at
``https://docs.higgsfield.ai/docs/openapi.json``; the official ``higgsfield-client``
SDK agrees):

* ``Authorization: Key <key_id>:<key_secret>`` on every call to api.higgsfield.ai;
* ``POST /<model path>`` with the payload and an ``Idempotency-Key`` →
  ``{status: queued, request_id, status_url, cancel_url}``;
* poll ``status_url`` until a terminal state (``completed``, ``failed``,
  ``nsfw``, ``canceled``), backing off 2s → 10s against a wall-clock deadline;
* images arrive under ``images[].url``, video under ``video.url``;
* pay per call in prepaid USD, so ``POST /estimate/<path>`` (→ ``{"usd": "0.094"}``,
  a string) runs first when the user set ``max_cost_usd``;
* errors are ``{"detail": ...}`` where ``detail`` is a string, a list (validation) or
  an object with ``code``/``message``/``retry_after_seconds``;
* requests above the account's concurrency limit are accepted and queued; once the
  queue is full a submit gets ``429`` with ``Retry-After`` and
  ``detail.code == "account_queue_full"`` (nothing created or charged), and the
  documented answer is to wait and resubmit with the same ``Idempotency-Key``.

Every request has an explicit timeout, retries are bounded, and data/local
references are uploaded first because the API only fetches public URLs.
"""

from __future__ import annotations

import base64
import mimetypes
import random
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import requests

from . import errors
from .errors import HiggsfieldError

BASE_URL = "https://api.higgsfield.ai"
USER_AGENT = "Hermes-Agent/1.0 (higgsfield-plugin)"

_CONNECT_TIMEOUT = 10.0
_READ_TIMEOUT = 90.0
_SUBMIT_ATTEMPTS = 3
_POLL_ATTEMPTS = 3
# 429/500/503 are the documented retryable statuses; 408/502/504 are retried by the
# official SDK too. 423 (model blocked) is "later", not "now".
_RETRY_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
# Retrying these cannot help: the account is out of money or the prompt was
# refused. ``account_queue_full`` is *not* here: the docs say to wait for
# Retry-After and resubmit (same Idempotency-Key), and nothing was created.
_NO_RETRY_KINDS = frozenset({"insufficient_balance", "content_policy"})
_POLL_INITIAL_S = 2.0
_POLL_MAX_S = 10.0
_POLL_GROWTH = 1.4
_MAX_REFERENCE_BYTES = 64 * 1024 * 1024

_COMPLETED = frozenset({"completed", "succeeded", "success", "done"})
_FAILED = frozenset({"failed", "error"})
_CANCELED = frozenset({"canceled", "cancelled"})
_NSFW = frozenset({"nsfw", "content_policy"})

# Error codes the API puts in a body's ``code`` alongside the HTTP status.
_CODE_KINDS = {
    "nsfw": ("content_policy", "Rephrase the prompt: Higgsfield's safety filter refused it."),
    "content_policy": ("content_policy", "Rephrase the prompt: Higgsfield's safety filter refused it."),
    "insufficient_balance": ("insufficient_balance", "Add funds in console.higgsfield.ai."),
    "account_queue_full": ("account_queue_full", "Wait for Retry-After, then submit again."),
    "admission_control_unavailable": (
        "api_error",
        "Higgsfield's queue admission is briefly unavailable; retry with backoff.",
    ),
}

# Content types the upload endpoint accepts (docs: File uploads).
_UPLOAD_CONTENT_TYPES = frozenset(
    {
        "image/jpeg", "image/jpg", "image/png", "image/webp", "image/gif",
        "audio/wav", "audio/x-wav", "video/mp4",
    }
)


class HiggsfieldAPI:
    """One authenticated session. Cheap to construct; reuse per generation."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = BASE_URL,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        jitter: Callable[[], float] | None = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self.base_url = (base_url or BASE_URL).rstrip("/")
        self.session = session or requests.Session()
        self._sleep = sleep
        self._mono = monotonic
        self._jitter = jitter or (lambda: random.uniform(0.0, 0.4))
        self._owned = session is None
        self.timeout = (_CONNECT_TIMEOUT, _READ_TIMEOUT)

    # -- plumbing -----------------------------------------------------------

    def close(self) -> None:
        if self._owned:
            self.session.close()

    def _headers(self, idempotency_key: str | None) -> dict[str, str]:
        headers = {
            "Authorization": f"Key {self._api_key}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    def _url(self, path: str) -> str:
        if path.startswith(("http://", "https://")):
            return path
        return f"{self.base_url}/{path.lstrip('/')}"

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None and retry_after > 0:
            return min(retry_after, 60.0) + self._jitter()
        return min(2.0 * (2**attempt), 30.0) + self._jitter()

    def _send(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        attempts: int = _SUBMIT_ATTEMPTS,
    ) -> dict[str, Any]:
        """One call with bounded retries on 408/429/5xx and transport errors."""
        url = self._url(path)
        last: HiggsfieldError | None = None
        for attempt in range(max(1, attempts)):
            try:
                response = self.session.request(
                    method,
                    url,
                    json=body,
                    headers=self._headers(idempotency_key),
                    timeout=self.timeout,
                )
            except requests.Timeout as exc:
                last = HiggsfieldError(
                    f"Higgsfield timed out after {_READ_TIMEOUT:.0f}s ({exc.__class__.__name__}).",
                    "timeout",
                    hint="Retry: the job may still be running.",
                )
            except requests.RequestException as exc:
                last = HiggsfieldError(
                    f"Could not reach api.higgsfield.ai: {exc}", "api_error",
                    hint="Check the network, then retry.",
                )
            else:
                if response.status_code < 400:
                    return _payload(response)
                failure = _error_from_response(response)
                if failure.kind in _NO_RETRY_KINDS:
                    raise failure
                if response.status_code not in _RETRY_STATUSES or attempt == attempts - 1:
                    raise failure
                last = failure
            if attempt < attempts - 1:
                self._sleep(self._backoff(attempt, last.retry_after if last else None))
        raise last or HiggsfieldError("Higgsfield request failed.", "api_error")

    # -- generation ---------------------------------------------------------

    def submit(
        self,
        model_path: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """``POST /<model_path>`` → the job envelope (``request_id``, ``status_url``)."""
        key = idempotency_key or str(uuid.uuid4())
        job = self._send("POST", model_path, body=payload, idempotency_key=key)
        if not isinstance(job, dict):
            raise HiggsfieldError(
                "Higgsfield returned an unexpected submit response.", "invalid_response"
            )
        return job

    def poll(self, status_url: str, *, timeout_s: float, kind: str) -> dict[str, Any]:
        """Poll to a terminal state within ``timeout_s``; return the final body."""
        if not status_url:
            raise HiggsfieldError(
                "Higgsfield did not return a status_url to poll.", "invalid_response"
            )
        deadline = self._mono() + max(1.0, timeout_s)
        interval = _POLL_INITIAL_S
        last_status = ""
        while True:
            body = self._send("GET", status_url, attempts=_POLL_ATTEMPTS)
            status = str(body.get("status") or "").strip().lower()
            last_status = status or last_status
            if status in _COMPLETED:
                return body
            if status in _NSFW:
                raise HiggsfieldError(
                    f"Higgsfield's safety filter refused this {kind}.",
                    "content_policy",
                    hint="Rephrase the prompt and try again.",
                )
            if status in _FAILED or status in _CANCELED or status == "timeout":
                detail = _job_detail(body) or f"status={status or 'unknown'}"
                kind_hint = "The job was canceled; submit it again."
                if status in _FAILED:
                    kind_hint = "Higgsfield's side failed; retry, or try another model."
                raise HiggsfieldError(
                    f"Higgsfield {kind} job {_job_id(body) or '?'} {status}: {detail}",
                    "provider_error" if status in _FAILED else "canceled",
                    hint=kind_hint,
                )
            remaining = deadline - self._mono()
            if remaining <= 0:
                raise HiggsfieldError(
                    f"Higgsfield {kind} job {_job_id(body) or '?'} did not finish within "
                    f"{int(timeout_s)}s (last status: {last_status or 'unknown'}).",
                    "timeout",
                    hint="Raise the timeout in settings, or check the job in the dashboard.",
                )
            self._sleep(min(interval, remaining))
            interval = min(interval * _POLL_GROWTH, _POLL_MAX_S)

    def estimate(self, model_path: str, payload: dict[str, Any]) -> float | None:
        """Preflight cost in USD, or ``None`` when the endpoint does not price it."""
        try:
            body = self._send(
                "POST", f"estimate/{model_path.lstrip('/')}", body=payload, attempts=1
            )
        except HiggsfieldError as exc:
            # A preflight is a courtesy, never a reason to lose a valid job:
            # only an auth/balance problem stops the call, everything else
            # (unpriced endpoint, transient 429/5xx) means "cost unknown".
            if exc.kind in ("auth_required", "insufficient_balance"):
                raise
            return None
        return cost_of(body)

    # -- files --------------------------------------------------------------

    def upload_file(self, raw: bytes, filename: str, content_type: str) -> str:
        """Presigned upload: ask for a URL, ``PUT`` the bytes, return ``public_url``.

        Contract (docs: File uploads; ``higgsfield-client``): ``POST
        /files/generate-upload-url`` with ``{"content_type": ...}`` returns
        ``{public_url, upload_url, content_type, upload_headers}``; the file goes to
        ``upload_url`` with every header in ``upload_headers`` and *without* the
        Higgsfield credentials.
        """
        if not raw:
            raise HiggsfieldError(f"{filename} is empty.", "invalid_input")
        if len(raw) > _MAX_REFERENCE_BYTES:
            raise HiggsfieldError(
                f"{filename} is larger than {_MAX_REFERENCE_BYTES // (1024 * 1024)} MB.",
                "invalid_input",
            )
        content_type = (content_type or "").split(";", 1)[0].strip().lower()
        if content_type not in _UPLOAD_CONTENT_TYPES:
            raise HiggsfieldError(
                f"{filename} has content type {content_type or 'unknown'!r}, which Higgsfield "
                "does not accept for uploads.",
                "invalid_input",
                hint="Use a JPEG, PNG, WebP or GIF image.",
            )
        ticket = self._send(
            "POST", "files/generate-upload-url", body={"content_type": content_type}
        )
        upload_url = str(ticket.get("upload_url") or "")
        public_url = str(ticket.get("public_url") or "")
        if not upload_url:
            raise HiggsfieldError(
                "Higgsfield did not return an upload URL.", "invalid_response"
            )
        headers = ticket.get("upload_headers")
        upload_headers = (
            {str(k): str(v) for k, v in headers.items()}
            if isinstance(headers, dict) and headers
            else {"Content-Type": content_type}
        )
        try:
            put = self.session.put(
                upload_url,
                data=raw,
                headers=upload_headers,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise HiggsfieldError(
                f"Uploading {filename} failed: {exc}", "api_error",
                hint="Retry the generation.",
            ) from exc
        if put.status_code >= 400:
            raise HiggsfieldError(
                f"Uploading {filename} failed (HTTP {put.status_code}).", "api_error",
                status=put.status_code, hint="Retry the generation.",
            )
        if not public_url:
            raise HiggsfieldError(
                "Higgsfield accepted the upload but returned no public URL.",
                "invalid_response",
            )
        return public_url

    def reference_url(self, value: str) -> str:
        """Pass a public URL through; upload ``data:`` URIs and local paths."""
        raw = (value or "").strip()
        if not raw:
            raise HiggsfieldError("Empty image reference.", "invalid_input")
        if raw.startswith(("http://", "https://")):
            return raw
        if raw.startswith("data:"):
            header, _, encoded = raw.partition(",")
            media = header[5:].split(";", 1)[0] or "image/png"
            extension = mimetypes.guess_extension(media) or ".png"
            try:
                blob = base64.b64decode(encoded, validate=False)
            except (ValueError, TypeError) as exc:
                raise HiggsfieldError(
                    "Could not decode the inline image reference.", "invalid_input"
                ) from exc
            return self.upload_file(blob, f"reference{extension}", media)
        path = Path(raw).expanduser()
        from agent.file_safety import raise_if_read_blocked

        try:
            raise_if_read_blocked(str(path))
        except ValueError as exc:
            raise HiggsfieldError(
                f"Cannot use that reference image: {exc}",
                "invalid_input",
                hint="Pass a public https URL or an inline data: URI instead.",
            ) from exc
        if path.is_file():
            media = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            try:
                blob = path.read_bytes()
            except OSError as exc:
                raise HiggsfieldError(
                    f"Could not read {path}: {exc}", "invalid_input"
                ) from exc
            return self.upload_file(blob, path.name, media)
        raise HiggsfieldError(
            f"Image reference {raw!r} is not a URL, a local file or a data URI.",
            "invalid_input",
            hint="Pass a public https URL, an absolute path, or an image the tool attached.",
        )


# -- response parsing -------------------------------------------------------


def _payload(response: requests.Response) -> dict[str, Any]:
    """JSON body, ``{}`` for an empty 2xx, or an ``invalid_response`` error."""
    if not response.content:
        return {}
    try:
        body = response.json()
    except ValueError as exc:
        text = response.text[:300]
        if response.status_code < 400:
            raise HiggsfieldError(
                f"Higgsfield returned non-JSON ({text!r}).", "invalid_response"
            ) from exc
        raise _error_from_text(response.status_code, text) from exc
    if isinstance(body, dict):
        return body
    return {"result": body}


def _validation_line(item: Any) -> str:
    """One entry of a validation ``detail`` list (FastAPI: ``{loc, msg, type}``)."""
    if isinstance(item, dict):
        message = str(item.get("msg") or item.get("message") or "").strip()
        loc = item.get("loc")
        where = ".".join(str(part) for part in loc if part != "body") if isinstance(loc, list) else ""
        if message and where:
            return f"{where}: {message}"
        return message or str(item)
    return str(item)


def _error_fields(body: Any) -> tuple[str, str, float | None]:
    """``(message, code, retry_after_seconds)`` from an error body.

    The docs show three shapes of ``detail``: a string (``Invalid credentials``), a
    list of validation errors, and an object for the queue-full / admission errors
    (``{"code", "message", "retryable", "limit", "retry_after_seconds"}``).
    """
    if not isinstance(body, dict):
        return "", "", None
    detail, code, retry_after = "", "", None
    raw = body.get("detail")
    if isinstance(raw, dict):
        detail = str(raw.get("message") or "")
        code = str(raw.get("code") or "")
        seconds = raw.get("retry_after_seconds")
        if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds > 0:
            retry_after = float(seconds)
    elif isinstance(raw, list):
        detail = "; ".join(line for line in map(_validation_line, raw) if line)
    elif raw:
        detail = str(raw)
    if not detail:
        detail = str(body.get("message") or body.get("error") or "")
        if not detail and isinstance(body.get("error"), dict):
            detail = str(body["error"].get("message") or "")
    code = code or str(body.get("code") or body.get("error_code") or "")
    return detail, code, retry_after


def _error_from_response(response: requests.Response) -> HiggsfieldError:
    """Map a 4xx/5xx to our error vocabulary, keeping ``Retry-After``."""
    try:
        body = response.json()
    except ValueError:
        body = None
    detail, code, body_retry = _error_fields(body)
    failure = _error_from_text(response.status_code, detail, code=code)
    # A 403 with ``Cache-Control: no-store`` is a disabled or expired API key, not a
    # low balance (docs: Headers → Response headers).
    cache_control = str(response.headers.get("Cache-Control") or "").lower()
    if response.status_code == 403 and "no-store" in cache_control:
        failure = HiggsfieldError(
            detail.strip() or "Higgsfield rejected the API key (disabled or expired).",
            "auth_required",
            status=403,
            hint="The API key is disabled or expired: create a new one in console.higgsfield.ai.",
        )
    from agent.retry_utils import parse_retry_after_seconds

    failure.retry_after = parse_retry_after_seconds(response.headers) or body_retry
    return failure


def _error_from_text(status: int, detail: str, *, code: str = "") -> HiggsfieldError:
    if code in _CODE_KINDS:
        kind, hint = _CODE_KINDS[code]
        return HiggsfieldError(
            detail.strip() or f"Higgsfield returned HTTP {status}.",
            kind,
            status=status,
            hint=hint,
        )
    return errors.from_status(status, detail, code=code)


def _job_id(body: dict[str, Any]) -> str:
    for key in ("request_id", "id", "job_id", "job_set_id"):
        value = body.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _job_detail(body: dict[str, Any]) -> str:
    for key in ("error", "message", "detail", "failure_reason"):
        value = body.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict):
            text = value.get("message") or value.get("detail")
            if isinstance(text, str) and text.strip():
                return text.strip()
    return ""


def _usd(value: Any) -> float | None:
    """A USD amount as a float. The estimate endpoint returns it as a string."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def cost_of(body: dict[str, Any]) -> float | None:
    """The USD amount in an estimate (documented: ``{"usd": "0.094"}``) or job body."""
    for key in ("usd", "cost_usd", "total_cost_usd", "cost", "total_cost", "price_usd", "price"):
        found = _usd(body.get(key))
        if found is not None:
            return found
    for key in ("estimate", "data", "result", "pricing"):
        nested = body.get(key)
        if isinstance(nested, dict):
            found = cost_of(nested)
            if found is not None:
                return found
    return None


def extract_media(body: dict[str, Any], kind: str) -> str:
    """First result URL from a completed job body, or raise ``invalid_response``."""
    candidates: list[Any] = []
    if kind == "video":
        candidates += [body.get("video"), body.get("output"), body.get("result")]
        candidates += [body.get("videos"), body.get("results"), body.get("outputs")]
        candidates += [body.get("jobs"), body.get("job_set"), body.get("job")]
    else:
        candidates += [body.get("images"), body.get("results"), body.get("outputs")]
        candidates += [body.get("jobs"), body.get("job_set"), body.get("job")]
        candidates += [body.get("image"), body.get("output"), body.get("result")]
    url = _first_url(candidates)
    if not url:
        raise HiggsfieldError(
            f"Higgsfield reported the {kind} as completed but returned no file URL.",
            "invalid_response",
            hint="Check the job in the Higgsfield dashboard.",
        )
    return url


def _first_url(values: Any) -> str:
    if isinstance(values, str):
        return values if values.startswith(("http://", "https://")) else ""
    if isinstance(values, dict):
        for key in ("url", "public_url", "file_url", "raw_url", "video_url", "result_url"):
            value = values.get(key)
            if isinstance(value, str) and value.startswith(("http://", "https://")):
                return value
        for key in ("images", "results", "outputs", "video", "output", "jobs", "job_set", "job"):
            value = values.get(key)
            if value is not None:
                found = _first_url(value)
                if found:
                    return found
        return ""
    if isinstance(values, (list, tuple)):
        for item in values:
            found = _first_url(item)
            if found:
                return found
    return ""


def job_summary(body: dict[str, Any]) -> dict[str, Any]:
    """The bits of a final job body worth keeping in ``extra``."""
    summary: dict[str, Any] = {}
    job_id = _job_id(body)
    if job_id:
        summary["job_id"] = job_id
    cost = cost_of(body)
    if cost is not None:
        summary["cost_usd"] = cost
    return summary
