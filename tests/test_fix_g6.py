"""G6: the client timeout is derived from bounds the backend really enforces.

The old `_API_IO_SLACK_S = 180` was a guess: one pre-submit budget, the submit's
own retry budget and the result download can each take their full time, so the
desktop client could give up while the backend was still working. The fixes:

* the pre-submit phase (price check, upload ticket, upload PUT) runs under one
  deadline, and overrunning it is a *known* failure — nothing was submitted, so
  nothing was charged, and no lock is held;
* `providers.api_generation_worst_case_s` sums the phases, and the dashboard
  derives `generate_timeout_ms` from it.
"""

from __future__ import annotations

import pytest
from _bootstrap import PLUGIN
from fakes import FakeResponse, FakeSession
from test_api_client import Clock
from test_plugin_api import _load_api

api_mod = PLUGIN.api_client
providers = PLUGIN.providers
errors_mod = PLUGIN.errors

BASE = "https://api.higgsfield.ai"
MODEL = "xai/grok-imagine-image-2.0"
UPLOAD = "https://bucket.s3.eu-central-1.amazonaws.com"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


class SlowSession(FakeSession):
    """A session whose every request burns ``delay`` seconds of the fake clock."""

    def __init__(self, script, clock, delay):
        super().__init__(script)
        self.clock = clock
        self.delay = delay

    def request(self, method, url, **kwargs):
        self.clock.sleep(self.delay)
        return super().request(method, url, **kwargs)


class SlowClient(api_mod.HiggsfieldAPI):
    """A real client on the fake clock (the production class is not patched)."""


def _broken_after_upload(clock, delay=200.0):
    """The upload ticket answers, then the clock is past the pre-submit budget."""
    script = [
        FakeResponse(
            200,
            {
                "public_url": f"{UPLOAD}/ref.png",
                "upload_url": f"{UPLOAD}/ref.png?sig=1",
                "content_type": "image/png",
                "upload_headers": {"Content-Type": "image/png"},
            },
        ),
    ]
    session = SlowSession(script, clock, delay)
    client = api_mod.HiggsfieldAPI(
        "kid:secret", session=session, sleep=clock.sleep, monotonic=clock.monotonic,
        jitter=lambda: 0.0,
    )
    return client, session


def _provider(monkeypatch, client, getter):
    monkeypatch.setattr(providers, "HiggsfieldAPI", lambda key, **kwargs: client)
    settings = getter({"auth_mode": "api", "api_key": "kid:secret"})
    return providers.HiggsfieldImageProvider(settings)


def test_a_slow_upload_never_submits_and_is_not_unknown(tmp_path, monkeypatch, getter):
    reference = tmp_path / "ref.png"
    reference.write_bytes(PNG)
    clock = Clock()
    client, session = _broken_after_upload(clock)
    monkeypatch.setattr(providers, "prepare_reference", providers.prepare_reference)
    result = _provider(monkeypatch, client, getter).generate(
        "a boat", model=MODEL, image_url=str(reference)
    )
    assert result["success"] is False, result
    assert result["error_type"] == "timeout"
    # Nothing was submitted, so nothing can be billed and nothing stays unknown.
    assert not result.get("outcome_unknown"), result
    assert "not submitted" in result["error"]
    assert "nothing was charged" in result["error"]
    assert not any(call["url"].endswith(MODEL) for call in session.calls)
    # Only the upload ticket was sent: the PUT never left.
    assert [call["method"] for call in session.calls] == ["POST"]


def test_the_presubmit_deadline_is_checked_even_without_a_failed_call(
    monkeypatch, getter
):
    """A phase that finishes just over the deadline is still not submitted."""
    clock = Clock()
    client, session = _broken_after_upload(clock, delay=0.0)
    # The clock has not advanced, but the deadline was taken 180 s ago.
    real = client.presubmit_deadline

    def stale(budget_s):
        return real(budget_s) - 181.0

    monkeypatch.setattr(client, "presubmit_deadline", stale)
    result = _provider(monkeypatch, client, getter).generate("a boat", model=MODEL)
    assert result["success"] is False
    assert result["error_type"] == "timeout"
    assert not result.get("outcome_unknown")
    assert session.calls == []


def test_the_bound_sums_the_phases_the_plugin_enforces():
    api = api_mod
    submit = api.submit_worst_case_s()
    poll = api.poll_overhead_s()
    assert submit == pytest.approx(
        api._SUBMIT_ATTEMPTS * (api._CONNECT_TIMEOUT + api._READ_TIMEOUT)
        + (api._SUBMIT_ATTEMPTS - 1) * api.MAX_BACKOFF_S
    )
    assert poll == pytest.approx(2 * (api._CONNECT_TIMEOUT + api._READ_TIMEOUT))
    worst = providers.api_generation_worst_case_s(900.0)
    assert worst == pytest.approx(
        providers._API_PRESUBMIT_BUDGET_S
        + submit
        + 900.0
        + poll
        + providers._RESULT_DOWNLOAD_TIMEOUT_S
    )
    # Strictly larger than the old 900 + 180 guess: the phases are all real.
    assert worst > 900.0 + 180.0


def test_the_backend_deadline_is_the_sum_and_the_margin_is_added_once(getter):
    module = _load_api()
    settings = PLUGIN.settings.Settings.load(
        getter(
            {
                "auth_mode": "api",
                "api_key": "kid:secret",
                "image_timeout_s": 300,
                "video_timeout_s": 900,
            }
        )
    )
    expected = providers.api_generation_worst_case_s(900.0)
    assert module._backend_deadline_s(settings) == pytest.approx(expected)
    assert module._generate_timeout_ms(settings) == round(
        (expected + module._CLIENT_MARGIN_S) * 1000
    )
    assert not hasattr(module, "_API_IO_SLACK_S")


def test_the_client_timeout_covers_every_default_phase(getter):
    """The fallback in the pane must not be smaller than the backend bound."""
    module = _load_api()
    settings = PLUGIN.settings.Settings.load(
        getter({"auth_mode": "api", "api_key": "kid:secret"})
    )
    ms = module._generate_timeout_ms(settings)
    assert ms >= providers.api_generation_worst_case_s(
        max(settings.image_timeout_s, settings.video_timeout_s)
    ) * 1000

    import pathlib
    import re

    pane = (pathlib.Path(module.PKG_DIR) / "desktop" / "plugin.js").read_text()
    fallback = int(
        re.search(r"GENERATE_TIMEOUT_FALLBACK_MS = (\d+)", pane).group(1)
    )
    assert fallback >= ms
