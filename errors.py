"""The one exception type the providers and commands raise.

``kind`` is the ``error_type`` the tool surfaces, so a caller sees the same
vocabulary the in-tree providers use (``auth_required``, ``timeout``, ...)
instead of a raw HTTP status or a Go CLI exit code.
"""

from __future__ import annotations

from typing import Optional


class HiggsfieldError(Exception):
    """A generation failure with a stable ``error_type`` for the tool result."""

    def __init__(
        self,
        message: str,
        kind: str = "provider_error",
        *,
        status: Optional[int] = None,
        retry_after: Optional[float] = None,
        hint: str = "",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.kind = kind
        self.status = status
        self.retry_after = retry_after
        self.hint = hint

    def __str__(self) -> str:
        return f"{self.message} ({self.hint})" if self.hint else self.message


# HTTP status → (error_type, human fix). Anything unmapped is an ``api_error``
# with the response text, so a new server status still reads sensibly.
_STATUS_KINDS: dict[int, tuple[str, str]] = {
    400: ("invalid_input", "Check the prompt and parameters."),
    401: ("auth_required", "Run `hermes higgsfield setup` to store a valid API key."),
    403: ("insufficient_balance", "Add funds in console.higgsfield.ai, then retry."),
    404: ("model_not_found", "Check the model id with `hermes higgsfield models`."),
    409: ("api_error", "The request is still running; wait for it to finish."),
    422: ("invalid_input", "Fix the request parameters."),
    423: ("model_unavailable", "The model is temporarily blocked; try again later."),
    429: ("rate_limited", "Wait for Retry-After, then retry."),
    500: ("api_error", "Higgsfield had a server error; retry."),
    502: ("api_error", "Higgsfield's gateway failed; retry."),
    503: ("model_unavailable", "The model is disabled or not ready; retry later."),
    504: ("timeout", "Higgsfield's gateway timed out; retry."),
}


def from_status(status: int, detail: str, *, code: str = "") -> HiggsfieldError:
    """Map an HTTP status (plus Higgsfield's ``code`` when present) to our kind."""
    if code == "account_queue_full":
        return HiggsfieldError(
            "Higgsfield's generation queue is full; nothing was created or charged.",
            "account_queue_full",
            status=status,
            hint="Wait for Retry-After and submit again.",
        )
    kind, hint = _STATUS_KINDS.get(status, ("api_error", "Retry, or check the Higgsfield status page."))
    message = detail.strip() or f"Higgsfield returned HTTP {status}."
    return HiggsfieldError(message, kind, status=status, hint=hint)
