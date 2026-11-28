"""G7: a signed URL never reaches an error, a result or a log line.

Presigned upload URLs and result CDN links carry their credentials in the query
string (``X-Amz-Signature``, ``token=``), and exceptions echo the URL they
failed on. One scrubber strips the query and fragment from every http(s) URL
(keeping scheme, host and path) and still masks the API key.
"""

from __future__ import annotations

import logging

import pytest
import requests
from _bootstrap import PLUGIN
from fakes import FakeResponse, FakeSession

api_mod = PLUGIN.api_client
providers = PLUGIN.providers
cli_mod = PLUGIN.cli_runner

SIGNED = (
    "https://bucket.s3.eu-central-1.amazonaws.com/ref.png"
    "?X-Amz-Signature=abc123&X-Amz-Credential=def456&X-Amz-Expires=900"
)
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


class ExplodingSession(FakeSession):
    """Raises ``error`` for every request: a transport failure, not an answer."""

    def __init__(self, error):
        super().__init__([])
        self.error = error

    def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        raise self.error


def test_a_transport_error_never_carries_a_signed_url():
    """The exception text is interpolated into the error: its query must not be."""
    session = ExplodingSession(
        requests.ConnectionError(f"Max retries exceeded with url: {SIGNED}")
    )
    api = api_mod.HiggsfieldAPI("kid:secret", session=session)
    with pytest.raises(PLUGIN.errors.HiggsfieldError) as caught:
        api._send("GET", "requests/r1", attempts=1)
    message = caught.value.message
    for secret in ("X-Amz-Signature", "X-Amz-Credential", "abc123", "def456"):
        assert secret not in message
    # The host and path survive: enough to see what was unreachable.
    assert "https://bucket.s3.eu-central-1.amazonaws.com/ref.png" in message


def test_a_failed_upload_names_only_the_origin():
    session = FakeSession(
        [
            FakeResponse(
                200,
                {
                    "public_url": f"{SIGNED.split('?')[0]}",
                    "upload_url": SIGNED,
                    "content_type": "image/png",
                    "upload_headers": {"Content-Type": "image/png"},
                },
            ),
            requests.ConnectionError(f"broken pipe while sending to {SIGNED}"),
        ]
    )
    api = api_mod.HiggsfieldAPI("kid:secret", session=session)
    with pytest.raises(PLUGIN.errors.HiggsfieldError) as caught:
        api.upload_file(PNG, "ref.png", "image/png")
    message = caught.value.message
    assert "X-Amz-Signature" not in message and "abc123" not in message
    assert "https://bucket.s3.eu-central-1.amazonaws.com" in message


def test_the_save_log_names_the_exception_and_the_host_only(monkeypatch, caplog):
    def broken(url, prefix="x", **kwargs):
        raise ValueError(f"HTTP 403 for {url}")

    monkeypatch.setattr(providers, "save_url_image", broken)
    with caplog.at_level(logging.DEBUG, logger=providers.logger.name):
        assert providers._save(PLUGIN.catalog.IMAGE, SIGNED) == SIGNED
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "X-Amz-Signature" not in text and "abc123" not in text
    assert "https://bucket.s3.eu-central-1.amazonaws.com" in text
    assert "ValueError" in text


def test_a_cli_error_drops_a_signed_url_from_its_output():
    error = cli_mod._failure_from_output(
        1, "", f"error: could not fetch {SIGNED}: HTTP 403"
    )
    assert "X-Amz-Signature" not in error.message
    assert "abc123" not in error.message
    assert "https://bucket.s3.eu-central-1.amazonaws.com/ref.png" in error.message


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("see https://h/p.png?a=1#frag now", "see https://h/p.png now"),
        ("https://h:8443/a/b?x=1", "https://h:8443/a/b"),
        ("no url here", "no url here"),
        ("http://h/p", "http://h/p"),
    ],
)
def test_the_scrubber_keeps_scheme_host_and_path(text, expected):
    assert api_mod._scrub(text) == expected


def test_the_scrubber_still_masks_the_key():
    key = "kid-123456:secret-abcdef"
    scrubbed = api_mod._scrub(f"sent {key} to https://api.higgsfield.ai/x?k={key}", key)
    assert "kid-123456" not in scrubbed and "secret-abcdef" not in scrubbed
    # Set order decides whether the whole key or its two parts are masked first.
    assert scrubbed.startswith("sent ***")
    assert scrubbed.endswith("to https://api.higgsfield.ai/x")
