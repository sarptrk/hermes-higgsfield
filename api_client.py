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
references are uploaded (after any price check) because the API only fetches
public URLs.
"""

from __future__ import annotations

import base64
import math
import mimetypes
import random
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlsplit

import requests
from urllib3.exceptions import NewConnectionError

from . import errors
from .catalog import API_VIDEO_MODELS, ModelSpec
from .errors import HiggsfieldError

BASE_URL = "https://api.higgsfield.ai"
#: Used only when the running Hermes predates ``hermes_cli.version_info``.
_FALLBACK_USER_AGENT = "Hermes-Agent (higgsfield-plugin)"

_CONNECT_TIMEOUT = 10.0
_READ_TIMEOUT = 90.0
_SUBMIT_ATTEMPTS = 3
_POLL_ATTEMPTS = 3
# 429/500/503 are the documented retryable statuses; 408/502/504 are retried by the
# official SDK too. 423 (model blocked) is "later", not "now". GET polls keep all
# of them; a submit POST is narrower (D-NET-1, see _SUBMIT_RETRY_STATUSES).
_RETRY_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
#: The only submit failures that prove nothing was created or charged: the queue
#: refused admission (429, same Idempotency-Key is documented) and the model was
#: unavailable (503). Retrying anything else risks a second charge.
_SUBMIT_RETRY_STATUSES = frozenset({429, 503})
#: Submit answers that may mean the job WAS accepted: never re-POSTed.
_AMBIGUOUS_SUBMIT_STATUSES = frozenset({408, 500, 502, 504})
# Retrying these cannot help: the account is out of money or the prompt was
# refused. ``account_queue_full`` is *not* here: the docs say to wait for
# Retry-After and resubmit (same Idempotency-Key), and nothing was created.
_NO_RETRY_KINDS = frozenset({"insufficient_balance", "content_policy"})
_POLL_INITIAL_S = 2.0
_POLL_MAX_S = 10.0
_POLL_GROWTH = 1.4
#: Within this much of a poll deadline there is no time left for one more read;
#: a monotonic value built from summed timeouts can land a hair under the target.
_DEADLINE_EPSILON_S = 0.001
#: The longest one request attempt can take: a full connect plus a full read.
_ATTEMPT_TIMEOUT_S = _CONNECT_TIMEOUT + _READ_TIMEOUT
#: ``_backoff`` never waits longer than this between two attempts: a
#: ``Retry-After`` is capped at 60 s, the exponential grows to 30 s, and the
#: jitter added on top is at most 0.4 s.
MAX_BACKOFF_S = 60.4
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


_URL_RE = re.compile(r"https?://[^\s'\"<>()\[\]]+", re.IGNORECASE)


def _strip_url_secrets(text: str) -> str:
    """Every http(s) URL in ``text``, minus its query string and fragment.

    Presigned upload URLs and result CDN links carry their credentials in the
    query (``X-Amz-Signature``, ``X-Amz-Credential``, ``token=``), and a
    transport exception echoes the URL it failed on. Scheme, host, port and path
    are enough to say what was unreachable, so the rest is dropped (G7).
    """

    def clean(match: re.Match[str]) -> str:
        url = match.group(0)
        cut = len(url)
        for mark in ("?", "#"):
            at = url.find(mark)
            if at != -1:
                cut = min(cut, at)
        return url[:cut]

    return _URL_RE.sub(clean, text)


def _scrub(text: str, api_key: str = "") -> str:
    """``text`` with every URL query stripped and the API key masked.

    Transport exceptions and error bodies sometimes echo request headers, the
    key itself or a signed URL. Neither may reach a tool result or a log line
    (F6, G7). The key is optional so callers with no key (the CLI's own output,
    which never carries one) get the URL scrub alone.
    """
    if not text:
        return text
    text = _strip_url_secrets(text)
    if not api_key:
        return text
    for secret in {api_key, *api_key.split(":")}:
        if len(secret) >= 8:
            text = text.replace(secret, "***")
    return text


def _never_sent(exc: BaseException) -> bool:
    """True when a connection failure happened before the request was written.

    ``requests`` wraps urllib3, whose ``NewConnectionError`` (DNS failure,
    refused TCP connect) only happens before a request is sent, and
    ``ConnectTimeout`` is a connect-phase timeout. A reset or a read timeout
    arrives after the request may have reached Higgsfield.
    """
    if isinstance(exc, requests.ConnectTimeout):
        return True
    pending: list[BaseException] = [exc]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, NewConnectionError):
            return True
        for nested in (*getattr(current, "args", ()), getattr(current, "reason", None)):
            if isinstance(nested, BaseException):
                pending.append(nested)
    return False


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
        #: The body of the last successful ``estimate()`` call, ``None`` when it
        #: failed or never ran. ``estimate()`` keeps returning a bare USD float
        #: (scripts/live_smoke.py wraps it), so the rest of the answer, such as
        #: ``{"type": "description", "pricing_description": ...}``, lives here.
        self.last_estimate: dict[str, Any] | None = None

    # -- plumbing -----------------------------------------------------------

    def close(self) -> None:
        if self._owned:
            self.session.close()

    def _headers(self, url: str, idempotency_key: str | None) -> dict[str, str]:
        headers = {"Accept": "application/json", "User-Agent": _user_agent()}
        # Defence in depth: _url() already refuses anything else, but the key is
        # attached only to https on the base host, never to a URL a response named.
        if self.is_trusted(url):
            headers["Authorization"] = f"Key {self._api_key}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    def presubmit_deadline(self, budget_s: float) -> float:
        """A ``monotonic()`` deadline ``budget_s`` from now, for the pre-submit calls.

        The provider passes it to every request it makes before the submit
        (price check, upload ticket, upload) and checks it once more before the
        submit itself, so the whole phase is bounded by one number.
        """
        return self._mono() + max(0.0, float(budget_s))

    def deadline_passed(self, deadline: float) -> bool:
        """True when ``deadline`` (a ``monotonic()`` value) has passed."""
        return self._mono() >= deadline

    def is_trusted(self, url: str) -> bool:
        """True for an ``https`` URL on ``base_url``'s host and port: the only place the key goes."""
        try:
            target, base = urlsplit(url), urlsplit(self.base_url)
            return (
                target.scheme.lower() == "https"
                and base.scheme.lower() == "https"
                and bool(target.hostname)
                and target.hostname == base.hostname
                and (target.port or 443) == (base.port or 443)
            )
        except ValueError:  # e.g. a malformed port
            return False

    def _url(self, path: str) -> str:
        """A path on ``base_url``, or an absolute URL that passes :meth:`is_trusted`.

        Every request carries the key, so an absolute URL from a response (a
        ``status_url``) is only followed when it is https on the API host; plain
        ``http`` or another host is refused before anything is sent.
        """
        if "://" in path[:12]:
            if not self.is_trusted(path):
                raise HiggsfieldError(
                    f"Refusing to send the Higgsfield key to {_origin(path)}: only https "
                    f"on {_origin(self.base_url)} is trusted.",
                    "invalid_response",
                    hint="Retry; if it repeats, report the job to Higgsfield.",
                )
            return path
        return f"{self.base_url}/{path.lstrip('/')}"

    def status_target(self, job: dict[str, Any]) -> str:
        """Where to poll a submitted job, without ever leaving the API host.

        The server's ``status_url`` is used when it is relative or https on the
        base host; otherwise (another host, plain http) the documented
        ``requests/<id>/status`` on ``base_url`` is polled instead.
        """
        for key in ("status_url", "statusUrl", "poll_url"):
            value = job.get(key)
            if isinstance(value, str) and value:
                if "://" not in value[:12] or self.is_trusted(value):
                    return value
                break
        request_id = job.get("request_id") or job.get("id")
        if isinstance(request_id, str) and request_id:
            return f"requests/{request_id}/status"
        raise HiggsfieldError(
            "Higgsfield accepted the job but returned no way to poll it on "
            f"{_origin(self.base_url)}.",
            "invalid_response",
        )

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
        deadline: float | None = None,
        submit: bool = False,
    ) -> dict[str, Any]:
        """One call with bounded retries on 408/429/5xx and transport errors.

        With a ``deadline`` (a ``monotonic()`` value) the call is hard-bounded by
        it: each request timeout and each backoff sleep is capped by the time
        left, and no new attempt starts once it has passed.

        ``submit`` is the POST that creates (and may charge for) a job. It is
        retried only when nothing can have been created: a connection error
        raised before the request was sent, 429 (queue full, nothing created) or
        503. A read timeout, 408 or 500/502/504 may mean Higgsfield accepted the
        job, so the error says to check the dashboard instead of risking a
        second charge (D-NET-1).
        """
        return self._send_with_status(
            method,
            path,
            body=body,
            idempotency_key=idempotency_key,
            attempts=attempts,
            deadline=deadline,
            submit=submit,
        )[0]

    def _send_with_status(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        attempts: int = _SUBMIT_ATTEMPTS,
        deadline: float | None = None,
        submit: bool = False,
    ) -> tuple[dict[str, Any], int]:
        """:meth:`_send`, plus the HTTP status of the answer it accepted.

        Only the cancel call needs the status: the documented proof that a
        queued request was canceled is ``202``, never "any 2xx" (G4).
        """
        url = self._url(path)
        last: HiggsfieldError | None = None
        for attempt in range(max(1, attempts)):
            timeout = self.timeout
            if deadline is not None:
                remaining = deadline - self._mono()
                if remaining <= 0:
                    raise last or _deadline_error()
                timeout = (min(timeout[0], remaining), min(timeout[1], remaining))
            try:
                response = self.session.request(
                    method,
                    url,
                    json=body,
                    headers=self._headers(url, idempotency_key),
                    timeout=timeout,
                    # Never leave the API host: a 3xx is an error, not a hop.
                    allow_redirects=False,
                )
            except requests.Timeout as exc:
                if submit and not _never_sent(exc):
                    raise self._uncertain_submit(
                        f"the request timed out ({exc.__class__.__name__})", "timeout"
                    ) from exc
                last = self._redact(
                    HiggsfieldError(
                        f"Higgsfield timed out after {timeout[1]:.0f}s ({exc.__class__.__name__}).",
                        "timeout",
                        hint="Retry: the job may still be running.",
                    )
                )
                last.transport = True
            except requests.RequestException as exc:
                if submit and not _never_sent(exc):
                    raise self._uncertain_submit(
                        f"the connection failed after the request was sent ({exc})",
                        "api_error",
                    ) from exc
                last = self._redact(
                    HiggsfieldError(
                        f"Could not reach api.higgsfield.ai: {exc}", "api_error",
                        hint="Check the network, then retry.",
                    )
                )
                last.transport = True
            else:
                if 300 <= response.status_code < 400:
                    reason = (
                        f"Higgsfield answered HTTP {response.status_code} "
                        "(a redirect, which is never followed)"
                    )
                    if submit:
                        raise self._uncertain_submit(reason, "api_error")
                    raise self._redact(
                        HiggsfieldError(
                            f"{reason}.",
                            "api_error",
                            hint="Retry later; if it repeats, report it to Higgsfield.",
                        )
                    )
                if response.status_code < 400:
                    try:
                        return _payload(response, method), response.status_code
                    except HiggsfieldError as exc:
                        if submit:
                            raise self._uncertain_submit(
                                "its answer could not be read", "invalid_response"
                            ) from exc
                        raise
                failure = self._redact(_error_from_response(response, method))
                if failure.kind in _NO_RETRY_KINDS:
                    raise failure
                if submit:
                    if response.status_code in _AMBIGUOUS_SUBMIT_STATUSES:
                        raise self._uncertain_submit(
                            f"Higgsfield answered HTTP {response.status_code} "
                            f"({failure.message})",
                            failure.kind,
                        )
                    if (
                        response.status_code not in _SUBMIT_RETRY_STATUSES
                        or attempt == attempts - 1
                    ):
                        raise failure
                elif response.status_code not in _RETRY_STATUSES or attempt == attempts - 1:
                    raise failure
                last = failure
            if attempt < attempts - 1:
                pause = self._backoff(attempt, last.retry_after if last else None)
                if deadline is not None:
                    pause = min(pause, max(0.0, deadline - self._mono()))
                self._sleep(pause)
        raise last or HiggsfieldError("Higgsfield request failed.", "api_error")

    def _redact(self, error: HiggsfieldError) -> HiggsfieldError:
        """Strip the API key from an error before it can reach a tool result."""
        error.message = _scrub(error.message, self._api_key)
        if error.hint:
            error.hint = _scrub(error.hint, self._api_key)
        return error

    def _uncertain_submit(self, reason: str, kind: str) -> HiggsfieldError:
        """A submit whose outcome is unknown: never retried, check the dashboard."""
        error = self._redact(
            HiggsfieldError(
                "The submit may have been accepted by Higgsfield, but "
                f"{reason}. Check the job in the Higgsfield dashboard before "
                "retrying: a second submit may charge twice.",
                kind,
                hint="Do not resubmit until you have checked the Higgsfield dashboard.",
            )
        )
        error.outcome_unknown = True
        return error

    def cancel_target(self, job: dict[str, Any]) -> str:
        """The submit answer's ``cancel_url``, only when it is https on the API host.

        A cancel is the one extra POST this client makes from a response-supplied
        URL. Everything else about it stays as strict as every other call: the
        exact URL the submit named, https on ``base_url``'s host, no redirects,
        the same key handling. Anything else returns ``""`` and the job is
        reported as an unknown outcome instead.
        """
        if not isinstance(job, dict):
            return ""
        for key in ("cancel_url", "cancelUrl"):
            value = job.get(key)
            if isinstance(value, str) and value and self.is_trusted(value):
                return value
        return ""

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
        job = self._send("POST", model_path, body=payload, idempotency_key=key, submit=True)
        # A 2xx we cannot turn into a pollable job may still have created (and
        # billed) one: say so, like the other ambiguous outcomes, never "retry".
        if not isinstance(job, dict) or not job:
            raise self._uncertain_submit(
                "its answer carried no job to follow", "invalid_response"
            )
        try:
            self.status_target(job)
        except HiggsfieldError as exc:
            raise self._uncertain_submit(
                "its answer gave no way to follow the job", "invalid_response"
            ) from exc
        return job

    def poll(
        self,
        status_url: str,
        *,
        timeout_s: float,
        kind: str,
        job: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Poll to a terminal state within ``timeout_s``; return the final body.

        With the submit answer as ``job``, a job still ``queued`` at the deadline
        is canceled through the answer's own ``cancel_url`` (a queued cancel is
        refunded, so nothing is charged). A job that already started has no
        cancel: the error is ``outcome_unknown`` and says the job may still run.
        Either way a deadline never reads as "nothing happened"; a blind retry
        could pay twice.
        """
        if not status_url:
            raise HiggsfieldError(
                "Higgsfield did not return a status_url to poll.", "invalid_response"
            )
        cancel_url = self.cancel_target(job) if isinstance(job, dict) else ""
        known_id = _job_id(job) if isinstance(job, dict) else ""
        deadline = self._mono() + max(1.0, timeout_s)
        interval = _POLL_INITIAL_S
        last_status = ""
        last_body: dict[str, Any] = {}
        while True:
            try:
                body = self._send("GET", status_url, attempts=_POLL_ATTEMPTS, deadline=deadline)
            except HiggsfieldError as exc:
                # "No time left for one more read". A clock built from summed
                # timeouts lands a hair under the target, so allow a millisecond.
                at_deadline = self._mono() >= deadline - _DEADLINE_EPSILON_S
                # The submit already succeeded, so no status read proves that
                # nothing ran: an HTTP answer (401, 404, 405, a redirect, a 5xx
                # after retries) is a diagnostic, never a known outcome. Every
                # failure carries the unknown flag and the request id, so the
                # dashboard's lock stays until the user confirms (G1).
                exc.outcome_unknown = True
                exc.request_id = _job_id(last_body) or known_id or exc.request_id
                if not at_deadline and not getattr(exc, "transport", False):
                    # An HTTP answer keeps its informative kind and message.
                    if "may still be running" not in exc.message:
                        exc.message += (
                            " The job was already submitted, so it may still be "
                            "running and billed."
                        )
                    raise
                # No answer at all (or no time left): end the poll the way the
                # deadline does. Cancel only at the real deadline, since a
                # transient read failure is not a reason to stop a job that may
                # still be queued.
                raise self._deadline_outcome(
                    kind=kind,
                    timeout_s=timeout_s,
                    status=last_status,
                    body=last_body,
                    cancel_url=cancel_url if at_deadline else "",
                    known_id=known_id,
                    last_error="" if at_deadline else exc.message,
                ) from exc
            last_body = body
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
                raise self._deadline_outcome(
                    kind=kind,
                    timeout_s=timeout_s,
                    status=last_status,
                    body=body,
                    cancel_url=cancel_url,
                    known_id=known_id,
                )
            self._sleep(min(interval, remaining))
            interval = min(interval * _POLL_GROWTH, _POLL_MAX_S)

    def _deadline_outcome(
        self,
        *,
        kind: str,
        timeout_s: float,
        status: str,
        body: dict[str, Any],
        cancel_url: str,
        known_id: str,
        last_error: str = "",
    ) -> NoReturn:
        """What the deadline means: cancel a queued job, else report the unknown.

        Only HTTP ``202`` — the documented answer of ``POST /requests/{id}/cancel``
        — proves the queued request was canceled and refunded. Any other 2xx, a
        400 ("already started, can no longer be canceled") or a failed call
        proves nothing, so the outcome stays unknown (G4).
        """
        request_id = _job_id(body) or known_id
        cancel_note = ""
        if status == "queued" and cancel_url:
            try:
                _, canceled_status = self._send_with_status(
                    "POST", cancel_url, attempts=1
                )
            except HiggsfieldError as exc:
                # The request may have started, so the cancel was refused; a
                # failed cancel proves nothing about the job's state.
                cancel_note = f"the cancel call failed: {exc.message}"
            else:
                if canceled_status == 202:
                    error = HiggsfieldError(
                        f"Higgsfield {kind} job {request_id or '?'} was canceled while "
                        "still queued: it was refunded, nothing was charged.",
                        "canceled",
                        hint="Nothing was billed. Submit again when you are ready.",
                    )
                    error.request_id = request_id
                    raise error
                cancel_note = (
                    f"the cancel answered HTTP {canceled_status}, which does not "
                    "prove the job stopped"
                )
        detail = f"last status: {status or 'unknown'}"
        if cancel_note:
            message = (
                f"Higgsfield {kind} job {request_id or '?'} was still queued at the "
                f"deadline, but the cancel could not be confirmed ({detail}): "
                f"{cancel_note}."
            )
        elif last_error:
            message = (
                f"Higgsfield {kind} job {request_id or '?'} could not be confirmed "
                f"finished ({detail}). Last status check failed: {last_error}."
            )
        else:
            message = (
                f"Higgsfield {kind} job {request_id or '?'} did not finish within "
                f"{int(timeout_s)}s ({detail})."
            )
        error = HiggsfieldError(
            message
            + " It may still be running, and a generation is billed only if it "
            "succeeds.",
            "outcome_unknown",
            hint=(
                "Check the job in the Higgsfield dashboard before generating again; "
                "a second submit may charge twice."
            ),
        )
        error.outcome_unknown = True
        error.request_id = request_id
        raise error

    def estimate(
        self,
        model_path: str,
        payload: dict[str, Any],
        *,
        deadline: float | None = None,
    ) -> float | None:
        """Preflight cost in USD, or ``None`` when it is not known.

        Two answer shapes are live (2026-11): ``{"type": "estimate", "credits":
        "1.500", "usd": "0.094", ...}`` and, for per-second video pricing,
        ``{"type": "description", "pricing_description": "..."}`` with no
        ``usd``. A description is priced from its own rate table and the payload
        when it can be read unambiguously (see :func:`per_second_cost`); every
        other shape, and every ambiguity, stays ``None`` so a cap refuses it.
        The full body is kept in ``last_estimate`` either way, plus a
        ``derivation`` when the per-second parse produced the figure; when the
        call itself fails it stays ``None``. With a ``deadline`` the call is
        bounded by it like every other pre-submit request.
        """
        self.last_estimate = None
        try:
            body = self._send(
                "POST",
                f"estimate/{model_path.lstrip('/')}",
                body=payload,
                attempts=1,
                deadline=deadline,
            )
        except HiggsfieldError as exc:
            # A failed preflight is not a price: only an auth/balance problem
            # stops the call here; everything else (transient 429/5xx, network)
            # leaves last_estimate None and the caller decides.
            if exc.kind in ("auth_required", "insufficient_balance"):
                raise
            return None
        self.last_estimate = body if isinstance(body, dict) else {}
        found = cost_of(self.last_estimate)
        if found is None and isinstance(self.last_estimate, dict):
            found, derivation = _per_second_price(
                self.last_estimate,
                payload if isinstance(payload, dict) else {},
                _documented_spec(model_path),
            )
            if derivation is not None:
                self.last_estimate = {**self.last_estimate, "derivation": derivation}
        return found

    # -- files --------------------------------------------------------------

    def upload_file(
        self,
        raw: bytes,
        filename: str,
        content_type: str,
        *,
        deadline: float | None = None,
    ) -> str:
        """Presigned upload: ask for a URL, ``PUT`` the bytes, return ``public_url``.

        Contract (docs: File uploads; ``higgsfield-client``): ``POST
        /files/generate-upload-url`` with ``{"content_type": ...}`` returns
        ``{public_url, upload_url, content_type, upload_headers}``; the file goes to
        ``upload_url`` with every header in ``upload_headers`` and *without* the
        Higgsfield credentials. Both requests are bounded by ``deadline`` when
        one is given (nothing is uploaded after it passes).
        """
        content_type = _checked_upload(raw, filename, content_type)
        ticket = self._send(
            "POST",
            "files/generate-upload-url",
            body={"content_type": content_type},
            deadline=deadline,
        )
        upload_url = str(ticket.get("upload_url") or "")
        public_url = str(ticket.get("public_url") or "")
        if not upload_url:
            raise HiggsfieldError(
                "Higgsfield did not return an upload URL.", "invalid_response"
            )
        if urlsplit(upload_url).scheme.lower() != "https":
            # Presigned hosts differ from the API host by design, so only the
            # scheme is pinned: the file never travels in cleartext.
            raise HiggsfieldError(
                f"Higgsfield named a non-https upload URL ({_origin(upload_url)}); "
                "the file was not sent.",
                "invalid_response",
            )
        headers = ticket.get("upload_headers")
        upload_headers = (
            {str(k): str(v) for k, v in headers.items()}
            if isinstance(headers, dict) and headers
            else {"Content-Type": content_type}
        )
        put_timeout = self.timeout
        if deadline is not None:
            remaining = deadline - self._mono()
            if remaining <= 0:
                raise _deadline_error()
            put_timeout = (min(put_timeout[0], remaining), min(put_timeout[1], remaining))
        try:
            put = self.session.put(
                upload_url,
                data=raw,
                headers=upload_headers,
                timeout=put_timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            # The presigned URL carries a signature in its query string; use its
            # origin and the exception class, never str(exc), and redact anyway.
            raise self._redact(
                HiggsfieldError(
                    f"Uploading {filename} to {_origin(upload_url)} failed "
                    f"({type(exc).__name__}).",
                    "api_error",
                    hint="Retry the generation.",
                )
            ) from exc
        if put.status_code >= 300:  # redirects are not followed: a 3xx did not store it
            raise HiggsfieldError(
                f"Uploading {filename} failed (HTTP {put.status_code}).", "api_error",
                hint="Retry the generation.",
            )
        if not public_url:
            raise HiggsfieldError(
                "Higgsfield accepted the upload but returned no public URL.",
                "invalid_response",
            )
        return public_url

    def reference_url(self, value: str, *, deadline: float | None = None) -> str:
        """Pass a public URL through; upload ``data:`` URIs and local paths."""
        return self.resolve_reference(prepare_reference(value), deadline=deadline)

    def resolve_reference(
        self, reference: str | PendingUpload, *, deadline: float | None = None
    ) -> str:
        """A URL as is; a :class:`PendingUpload` uploaded now (network, after pricing)."""
        if isinstance(reference, PendingUpload):
            return self.upload_file(
                reference.blob,
                reference.filename,
                reference.content_type,
                deadline=deadline,
            )
        return reference


def _user_agent() -> str:
    """The canonical Hermes identity, read where the request is built.

    ``hermes_user_agent`` resolves the running release (a git walk on an
    unstamped checkout), so it must not run at import time. A Hermes without
    the helper still gets a truthful, non-versioned User-Agent.
    """
    try:
        from hermes_cli.version_info import hermes_user_agent
    except ImportError:
        return _FALLBACK_USER_AGENT
    return hermes_user_agent("higgsfield")


#: What a local or ``data:`` reference is priced as. ``POST /estimate/<path>`` only
#: needs a syntactically valid URL in ``image_url`` / ``image_urls``; without one the
#: image-to-video estimate is ``400 'image_url' is a required property``. Checked
#: live on 2026-11-27 with free estimate calls: Hailuo 2.3 Standard image-to-video
#: priced ``https://example.com/placeholder.png`` and
#: ``https://does-not-exist.invalid/x.png`` the same as a real image (``usd 0.280``),
#: and ``xai/grok-imagine-image-2.0`` priced ``image_urls: [placeholder]`` at
#: ``usd 0.070``. So the price check runs on this stand-in, and nothing is uploaded
#: until the job has passed ``max_cost_usd``.
ESTIMATE_PLACEHOLDER_URL = "https://example.com/hermes-higgsfield-estimate.png"


@dataclass(frozen=True)
class PendingUpload:
    """A checked local/inline reference that still has to be uploaded."""

    blob: bytes
    filename: str
    content_type: str


def estimate_stand_in(reference: str | PendingUpload) -> str:
    """The URL a reference is priced as: remote URLs as given, uploads as the placeholder."""
    return ESTIMATE_PLACEHOLDER_URL if isinstance(reference, PendingUpload) else reference


def prepare_reference(value: str) -> str | PendingUpload:
    """Check a reference offline: a public URL as is, else the bytes to upload.

    Everything that can be wrong with a local file or ``data:`` URI (missing,
    blocked by Hermes' file-safety guard, empty, too large, wrong type) is
    reported here, before any network call: the price check and the upload come
    later.
    """
    raw = (value or "").strip()
    if not raw:
        raise HiggsfieldError("Empty image reference.", "invalid_input")
    if raw.lower().startswith(("http://", "https://")):
        return raw
    if raw[:5].lower() == "data:":
        header, _, encoded = raw.partition(",")
        media = header[5:].split(";", 1)[0] or "image/png"
        extension = mimetypes.guess_extension(media) or ".png"
        # Base64 is ~4/3 of the payload: refuse before decoding, not after.
        if len(encoded) * 3 // 4 > _MAX_REFERENCE_BYTES:
            raise HiggsfieldError(
                "The inline reference is larger than "
                f"{_MAX_REFERENCE_BYTES // (1024 * 1024)} MB once decoded.",
                "invalid_input",
                hint="Pass a public https URL or a smaller file.",
            )
        try:
            blob = base64.b64decode(encoded, validate=False)
        except (ValueError, TypeError) as exc:
            raise HiggsfieldError(
                "Could not decode the inline image reference.", "invalid_input"
            ) from exc
        name = f"reference{extension}"
        return PendingUpload(blob, name, _checked_upload(blob, name, media))
    # Check and read the same absolute, symlink-free path.
    path = Path(raw).expanduser().resolve()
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
        # Stat first: a multi-gigabyte file must not be loaded just to be refused.
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise HiggsfieldError(
                f"Could not read {path}: {exc}", "invalid_input"
            ) from exc
        if size > _MAX_REFERENCE_BYTES:
            raise HiggsfieldError(
                f"{path.name} is larger than {_MAX_REFERENCE_BYTES // (1024 * 1024)} MB.",
                "invalid_input",
                hint="Downscale the reference image or pass a public https URL.",
            )
        try:
            blob = path.read_bytes()
        except OSError as exc:
            raise HiggsfieldError(
                f"Could not read {path}: {exc}", "invalid_input"
            ) from exc
        return PendingUpload(blob, path.name, _checked_upload(blob, path.name, media))
    raise HiggsfieldError(
        f"Image reference {raw!r} is not a URL, a local file or a data URI.",
        "invalid_input",
        hint="Pass a public https URL, an absolute path, or an image the tool attached.",
    )


def _checked_upload(raw: bytes, filename: str, content_type: str) -> str:
    """Refuse what Higgsfield's upload would refuse; return the bare content type."""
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
            hint="Use a supported image, audio or video type.",
        )
    return content_type


def _origin(url: str) -> str:
    """``scheme://host[:port]`` of ``url`` for messages; never the path or query."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "an unparseable URL"
    return f"{parts.scheme}://{parts.netloc}" if parts.netloc else "an unknown host"


# -- response parsing -------------------------------------------------------

#: A generation answer is a few kilobytes; anything near this is not one. The peer
#: is the vendor, so this guards against a broken or hostile proxy in front of it
#: rather than against a user — but an unbounded body is parsed by nobody's leave.
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024


def _check_response_size(response: requests.Response) -> None:
    """Refuse a body that is too large to be an answer, before it is parsed."""
    declared = str(getattr(response, "headers", {}).get("Content-Length") or "").strip()
    if declared.isdigit() and int(declared) > _MAX_RESPONSE_BYTES:
        size = int(declared) // (1024 * 1024)
        raise HiggsfieldError(
            f"Higgsfield returned a {size} MB response, which is not an answer. "
            "Check the endpoint in the plugin settings.",
            "invalid_response",
        )
    content = getattr(response, "content", b"") or b""
    if len(content) > _MAX_RESPONSE_BYTES:
        raise HiggsfieldError(
            f"Higgsfield returned a {len(content) // (1024 * 1024)} MB response, which is not "
            "an answer. Check the endpoint in the plugin settings.",
            "invalid_response",
        )


def _payload(response: requests.Response, method: str = "") -> dict[str, Any]:
    """JSON body, ``{}`` for an empty 2xx, or an ``invalid_response`` error."""
    _check_response_size(response)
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
        raise _error_from_text(response.status_code, text, method=method) from exc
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


def _error_from_response(response: requests.Response, method: str = "") -> HiggsfieldError:
    """Map a 4xx/5xx to our error vocabulary, keeping ``Retry-After``."""
    _check_response_size(response)
    try:
        body = response.json()
    except ValueError:
        body = None
    detail, code, body_retry = _error_fields(body)
    if body is None and not detail:
        # Not JSON (a proxy's HTML page, a truncated body): show a bounded slice.
        detail = " ".join(str(getattr(response, "text", "") or "").split())[:300]
    failure = _error_from_text(response.status_code, detail, code=code, method=method)
    # A 403 with ``Cache-Control: no-store`` is a disabled or expired API key, not a
    # low balance (docs: Headers → Response headers).
    cache_control = str(response.headers.get("Cache-Control") or "").lower()
    if response.status_code == 403 and "no-store" in cache_control:
        failure = HiggsfieldError(
            detail.strip() or "Higgsfield rejected the API key (disabled or expired).",
            "auth_required",
            hint="The API key is disabled or expired: create a new one in console.higgsfield.ai.",
        )
    from agent.retry_utils import parse_retry_after_seconds

    failure.retry_after = parse_retry_after_seconds(response.headers) or body_retry
    return failure


def _error_from_text(
    status: int, detail: str, *, code: str = "", method: str = ""
) -> HiggsfieldError:
    """Status + body → error. 404 and 405 depend on the method (live, 2026-11):

    * ``POST /<model-path>`` or ``POST /estimate/<path>`` for an unknown model →
      ``404 {"detail": "model_not_found"}``;
    * ``GET /requests/<id>/status`` for an unknown id → ``404 {"detail": "Not found"}``
      (the request is unknown, the model is not);
    * ``GET`` on a path that only takes ``POST`` (e.g. a guessed
      ``/<model-path>/requests/<id>``) → ``405 {"detail": "Method Not Allowed"}``:
      a wrong endpoint, never a missing model.
    """
    text = detail.strip()
    if status == 405:
        return HiggsfieldError(
            f"Higgsfield answered HTTP 405 ({text or 'Method Not Allowed'}) to a "
            f"{method or 'request'} call: the plugin used an endpoint that does not "
            "take this method. This is not a missing model.",
            "api_error",
            hint="Update the plugin; if it persists, report the model id and route.",
        )
    if status == 404 and method.upper() == "GET":
        return HiggsfieldError(
            f"Higgsfield does not know this request ({text or 'Not found'}): the "
            "request id or status URL is wrong or no longer kept.",
            "request_not_found",
            hint="Check the job in the Higgsfield dashboard before submitting again.",
        )
    if status == 404 and text == "model_not_found":
        detail = "Higgsfield has no model at this path (model_not_found)."
    if code in _CODE_KINDS:
        kind, hint = _CODE_KINDS[code]
        return HiggsfieldError(
            detail.strip() or f"Higgsfield returned HTTP {status}.",
            kind,
            hint=hint,
        )
    return errors.from_status(status, detail, code=code)


def _deadline_error() -> HiggsfieldError:
    return HiggsfieldError(
        "The deadline passed before Higgsfield answered.",
        "timeout",
        hint="Raise the timeout in settings, or check the job in the dashboard.",
    )


def submit_worst_case_s(attempts: int = _SUBMIT_ATTEMPTS) -> float:
    """The longest one submit POST can take, from this module's retry budget.

    Every attempt may burn a full connect and read timeout, and every gap
    between two attempts is a capped backoff plus jitter. Nothing here knows
    about pricing, uploads or the result download: the provider adds those (see
    ``providers.api_generation_worst_case_s``).
    """
    attempts = max(1, int(attempts))
    return attempts * _ATTEMPT_TIMEOUT_S + (attempts - 1) * MAX_BACKOFF_S


def poll_overhead_s(reads: int = 1, cancel_calls: int = 1) -> float:
    """Seconds a poll can spend outside its ``timeout_s``.

    Each status read is bounded by the poll deadline, but the read already in
    flight when the deadline passes is not, and the one-attempt cancel that
    follows a still-queued job is another full attempt.
    """
    return (max(0, int(reads)) + max(0, int(cancel_calls))) * _ATTEMPT_TIMEOUT_S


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
    # A price is a finite, non-negative number: anything else is unreadable (fail closed).
    return number if math.isfinite(number) and number >= 0 else None


def cost_of(body: dict[str, Any]) -> float | None:
    """The USD amount in an estimate (documented: ``{"usd": "0.094"}``) or job body.

    A named price field that is present but unreadable — a dict, a list, a bool,
    NaN, a negative number — makes the whole answer unreadable (``None``): never
    skip it and read a cheaper field further down, or a cap would pass a job
    whose price was hidden. Only the structural containers are searched.
    """
    for key in ("usd", "cost_usd", "total_cost_usd", "cost", "total_cost", "price_usd", "price"):
        value = body.get(key)
        found = _usd(value)
        if found is not None:
            return found
        if value is not None:
            # Present but unreadable: fail closed.
            return None
    for key in ("estimate", "data", "result", "pricing"):
        nested = body.get(key)
        if isinstance(nested, dict):
            found = cost_of(nested)
            if found is not None:
                return found
    return None


# -- per-second pricing (estimate ``type: description``) ---------------------
#
# Kling, Seedance and Wan answer ``POST /estimate/<path>`` with no ``usd``, only
# a text table: "Standard self-serve rates in USD per video second: 720p:
# $0.0839; 1080p: $0.1049. Total price = selected rate × output duration in
# seconds." That is enough to apply ``max_cost_usd``, but only when the rate and
# duration are unambiguous; anything else stays unknown so the cap refuses it.
_PER_SECOND_RATES = re.compile(
    r"rates? in USD per video second:\s*(?P<rates>.+?)\.\s*"
    r"Total price = selected rate",
    re.IGNORECASE | re.DOTALL,
)
_RATE_ENTRY = re.compile(r"^(?P<label>[A-Za-z0-9]+)\s*:\s*\$(?P<rate>\d+(?:\.\d+)?)$")


def per_second_cost(
    body: dict[str, Any], payload: dict[str, Any], spec: ModelSpec | None = None
) -> float | None:
    """USD for a per-second ``description`` estimate, or ``None`` (fail closed).

    The rate is the one for the payload's ``resolution`` (case-insensitive). With
    no resolution in the payload, the model's documented default is used when
    its label is in the table, else the highest rate (conservative). The duration
    comes from the payload, else the model's documented default. Token pricing,
    unparseable text, an unknown resolution label, no duration and multi-shot
    payloads all return ``None``: the cap then refuses instead of guessing.
    """
    if not isinstance(body, dict) or not isinstance(payload, dict):
        return None
    return _per_second_price(body, payload, spec)[0]


def _per_second_price(
    body: dict[str, Any], payload: dict[str, Any], spec: ModelSpec | None
) -> tuple[float | None, dict[str, Any] | None]:
    """``(usd, derivation)`` for a per-second description, ``(None, None)`` otherwise."""
    if str(body.get("type") or "").strip().lower() != "description":
        return None, None
    # A multi-shot job's price is the sum of its shots; the top-level duration is
    # not what is billed, so refuse to price it from one.
    if payload.get("multi_shots") or payload.get("multi_prompt"):
        return None, None
    text = body.get("pricing_description")
    if not isinstance(text, str) or not text.strip():
        return None, None
    table = _PER_SECOND_RATES.search(text)
    if table is None:  # token pricing, or prose without a per-second rate table
        return None, None
    rates: dict[str, tuple[str, float]] = {}
    for raw in table.group("rates").split(";"):
        entry = _RATE_ENTRY.match(raw.strip())
        if entry is None:
            return None, None
        label, amount = entry.group("label"), entry.group("rate")
        try:
            rate = float(amount)
        except ValueError:  # the regex only admits digits and a dot; defensive
            return None, None
        if rate <= 0:
            return None, None
        rates[label.lower()] = (label, rate)
    if not rates:
        return None, None
    requested = payload.get("resolution")
    if isinstance(requested, str) and requested.strip():
        found = rates.get(requested.strip().lower())
        if found is None:  # the payload names a tier the table does not price
            return None, None
        label, rate = found
        resolution_basis = "payload"
    elif spec is not None and spec.default_resolution.lower() in rates:
        label, rate = rates[spec.default_resolution.lower()]
        resolution_basis = "documented default"
    else:
        label, rate = max(rates.values(), key=lambda pair: pair[1])
        resolution_basis = "highest rate"
    seconds = _payload_duration(payload)
    duration_basis = "payload"
    if seconds is None:
        if spec is None or not spec.default_duration:
            return None, None
        seconds = float(spec.default_duration)
        duration_basis = "documented default"
    usd = round(rate * seconds, 6)
    derivation = {
        "type": "per_second",
        "resolution": label,
        "resolution_basis": resolution_basis,
        "rate_usd": rate,
        "duration_s": int(seconds) if seconds.is_integer() else seconds,
        "duration_basis": duration_basis,
        "usd": usd,
    }
    return usd, derivation


def _payload_duration(payload: dict[str, Any]) -> float | None:
    """A positive, finite ``duration`` from the payload, else ``None``."""
    value = payload.get("duration")
    if isinstance(value, bool) or value is None:
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return seconds if 0 < seconds < float("inf") else None


def _documented_spec(model_path: str) -> ModelSpec | None:
    """The catalog entry a model path names (used for documented pricing defaults)."""
    return API_VIDEO_MODELS.get((model_path or "").strip().lstrip("/"))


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
