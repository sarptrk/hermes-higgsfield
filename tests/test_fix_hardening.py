"""The last low-severity findings from the security audit.

None of these has a remote attack path: the dashboard is bound to localhost and
the only HTTP peer is Higgsfield itself. They are the three a reviewer still
reads off a scan, so they are fixed here rather than argued about:

* an unpaired surrogate in a prompt reached ``str.encode`` and became a 500,
* four "report, don't 500" handlers echoed the exception's own text into the
  browser, which can carry our paths,
* a response had no size cap before it was parsed.
"""

from __future__ import annotations

import json

import pytest
from _bootstrap import PLUGIN
from fakes import FakeResponse
from test_plugin_api import KEY, _body, _load_api

api_mod = PLUGIN.api_client
errors_mod = PLUGIN.errors


@pytest.fixture
def api(monkeypatch, getter):
    module = _load_api()
    module._PACKAGE = PLUGIN
    module._clear_estimates()
    module._reset_generation_state()

    data = {"auth_mode": "auto", "api_key": KEY}
    get = getter(data)
    monkeypatch.setattr(module, "_settings", lambda: PLUGIN.settings.Settings.load(get))
    monkeypatch.setattr(
        PLUGIN.settings, "_api_key", lambda use_secret_scope=True: (data["api_key"], "")
    )
    monkeypatch.setattr(
        module,
        "_quote",
        lambda settings, request: module._Price(0.094, "USD", "$0.094 USD"),
    )
    yield module
    module._reset_generation_state()


def test_a_lone_surrogate_prompt_is_refused_as_bad_input(api):
    """A prompt pasted from a broken encoder must not reach ``encode('utf-8')``."""
    status, body = api.estimate_payload(_body(prompt="a red bicycle \ud800"))
    assert status == 400, body
    assert body["error"]["type"] == "invalid_input"
    assert "surrogate" in body["error"]["message"].lower()


def test_a_normal_prompt_still_prices(api):
    status, body = api.estimate_payload(_body())
    assert status == 200, body
    assert body["estimate_id"]


def test_our_exception_text_never_reaches_the_browser(api, monkeypatch):
    """``report, don't 500`` must not become ``report our filesystem to the page``."""
    def explode(settings, request):
        raise RuntimeError("failed reading /root/secret/higgsfield.json")

    monkeypatch.setattr(api, "_quote", explode)
    status, body = api.estimate_payload(_body())
    assert status == 502, body
    assert body["error"]["type"] == "provider_error"
    assert "/root/secret" not in json.dumps(body)
    assert "higgsfield.json" not in json.dumps(body)


def test_an_oversized_response_is_refused_before_it_is_parsed():
    huge = FakeResponse(headers={"Content-Length": str(64 * 1024 * 1024)})
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        api_mod._payload(huge)
    assert caught.value.kind == "invalid_response"


def test_an_oversized_body_without_a_content_length_is_refused(monkeypatch):
    monkeypatch.setattr(api_mod, "_MAX_RESPONSE_BYTES", 8)
    small = FakeResponse(body={"ok": True})
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        api_mod._payload(small)
    assert caught.value.kind == "invalid_response"


def test_a_normal_response_is_untouched():
    assert api_mod._payload(FakeResponse(body={"ok": True})) == {"ok": True}
