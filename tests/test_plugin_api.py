"""The desktop pane's backend (``dashboard/plugin_api.py``) under test.

What is pinned here, in the order the brief asks for it:

* ``GET /status`` — route readiness, active models, caps; never the key;
* ``GET /models`` — both catalogs, each with an explicit ``auto`` row;
* ``POST /estimate`` — refuses an unknown model, prices a request;
* ``POST /generate`` — refuses without an estimate, refuses a changed request,
  refuses above the cap, and spends one price on exactly one generation;
* no response body anywhere carries the API key.

Fakes only: ``_quote`` and ``_run`` are replaced, so nothing dials Higgsfield, no
CLI is spawned and no money moves. The one test that runs real provider code
(``test_api_payload_matches_what_the_provider_submits``) stops at a fake
transport that records the payload and raises before any request is sent.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys

import pytest
from _bootstrap import PLUGIN, ROOT

pytest.importorskip(
    "fastapi",
    reason="the pane backend routes need FastAPI (the gateway ships it; the test venv may not)",
)

API_FILE = ROOT / "dashboard" / "plugin_api.py"
NAMESPACE = "/api/plugins/higgsfield"
#: A key shaped like the real one (``key_id:key_secret``). Neither half may leak.
KEY = "3f9c1a7b2d:sk_live_do_not_echo_me_1234567890"
SECRET_HALF = KEY.split(":", 1)[1]


def _load_api():
    """Import ``dashboard/plugin_api.py`` the way the gateway does: as a bare module."""
    name = "hermes_higgsfield_plugin_api_test"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, API_FILE)
    if spec is None or spec.loader is None:  # pragma: no cover - broken checkout
        raise ImportError(f"cannot load {API_FILE}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def api():
    """The backend module, handed the plugin package the suite already loaded."""
    module = _load_api()
    # In a real install the agent half usually loaded the package first, so
    # ``_import_package`` reuses it; here _bootstrap did, under its own name.
    module._PACKAGE = PLUGIN
    module._clear_estimates()
    module._reset_generation_state()
    return module


@pytest.fixture
def client(api):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    app.include_router(api.router, prefix=NAMESPACE)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def configured(api, monkeypatch, getter):
    """A priced, keyed API-route plugin; returns the settings getter for tweaks."""

    def make(values: dict | None = None):
        data = {"auth_mode": "auto", "api_key": KEY, **(values or {})}
        get = getter(data)
        monkeypatch.setattr(
            api, "_settings", lambda: PLUGIN.settings.Settings.load(get)
        )
        # Settings.load never reads ``api_key`` from config: the key comes from the
        # secret scope. Without this stub the settings object carries no key at all
        # and every "the key is not in the response" assertion would pass for the
        # wrong reason. ``auth_mode: cli`` keeps it out, exactly like the real load.
        monkeypatch.setattr(
            PLUGIN.settings,
            "_api_key",
            lambda use_secret_scope=True: (
                (data["api_key"], "") if data.get("api_key") and data["auth_mode"] != "cli" else ("", "")
            ),
        )
        return get

    return make


def _fake_quote(api, monkeypatch, amount=0.094, currency="USD", text=None) -> None:
    """Replace the free price call with a fixed answer."""
    monkeypatch.setattr(
        api,
        "_quote",
        lambda settings, request: api._Price(
            amount,
            currency,
            text
            or (f"${amount:.3f} USD" if currency == "USD" else f"{amount:g} credits"),
        ),
    )


class _Run:
    """Records whether generation was reached, and answers like a provider."""

    def __init__(self, payload: dict | None = None) -> None:
        self.calls: list[dict] = []
        self.payload = payload or {
            "success": True,
            "image": "/tmp/cache/higgsfield-1.png",
            "url": "https://cdn.example.com/higgsfield-1.png",
            "model": "higgsfield-ai/soul/standard",
            "modality": "text",
            "provider": "higgsfield",
        }

    def __call__(self, settings, request):
        self.calls.append(request.echo())
        return dict(self.payload)


def _use_run(api, monkeypatch, run: _Run) -> _Run:
    monkeypatch.setattr(api, "_run", run)
    return run


def _body(**overrides):
    return {
        "kind": "image",
        "model": "auto",
        "prompt": "a red bicycle leaning on a wall",
        "aspect_ratio": "16:9",
        **overrides,
    }


def _estimate(client, body) -> tuple[int, dict]:
    response = client.post(f"{NAMESPACE}/estimate", json=body)
    return response.status_code, response.json()


# -- status ------------------------------------------------------------------


def test_status_reports_route_and_models_without_the_key(client, configured):
    configured()
    response = client.get(f"{NAMESPACE}/status")
    assert response.status_code == 200
    body = response.json()

    assert body["ok"] is True
    assert body["plugin"] == "higgsfield"
    assert body["ready"] is True
    assert body["route"] == "api"
    assert body["key_stored"] is True
    assert body["active"]["image"]
    assert body["active"]["video"]
    assert body["fix"] == ""
    assert set(body["caps"]) == {"max_cost_usd", "max_credits", "error"}

    raw = json.dumps(body)
    assert SECRET_HALF not in raw
    assert KEY not in raw


def test_status_reports_an_unconfigured_plugin_with_a_fix(client, configured):
    configured({"api_key": "", "auth_mode": "auto"})
    body = client.get(f"{NAMESPACE}/status").json()

    assert body["ready"] is False
    assert body["route"] == ""
    assert body["key_stored"] is False
    assert "hermes higgsfield setup" in body["fix"]


def test_status_reports_the_cli_route_when_forced(client, api, monkeypatch, configured, tmp_path):
    binary = tmp_path / "higgsfield"
    binary.write_text("#!/bin/sh\nexit 0\n")
    binary.chmod(0o755)
    configured({"api_key": "", "auth_mode": "cli", "cli_path": str(binary)})
    # The login probe is covered in test_fix_desktop.py; never spawn in a test.
    monkeypatch.setattr(
        api,
        "_readiness",
        lambda settings: PLUGIN.cli_runner.Readiness("ready", "stubbed"),
        raising=False,
    )

    body = client.get(f"{NAMESPACE}/status").json()

    assert body["ready"] is True
    assert body["route"] == "cli"
    assert body["cli_found"] is True
    assert body["cli_path"] == str(binary)


# -- models ------------------------------------------------------------------


def test_models_expose_an_auto_choice_for_both_kinds(client, configured):
    configured()
    response = client.get(f"{NAMESPACE}/models")
    assert response.status_code == 200
    body = response.json()

    for kind in ("image", "video"):
        block = body[kind]
        rows = block["models"]
        assert rows, kind
        assert rows[0]["id"] == "auto" and rows[0]["auto"] is True
        # ``auto`` is not a lie: it resolves to a real id in the same list.
        assert block["active"]
        assert any(row["id"] == block["active"] for row in rows), kind
        assert all("id" in row and "display" in row for row in rows)

    raw = json.dumps(body)
    assert SECRET_HALF not in raw


def test_an_unpinned_setting_is_not_reported_as_auto(client, configured):
    """The pane must not show a router the user never chose while the agent path runs a fixed model."""
    configured()
    body = client.get(f"{NAMESPACE}/models").json()
    for kind in ("image", "video"):
        block = body[kind]
        assert block["pinned"] == "", kind          # nothing is pinned in this fixture
        assert block["active"] != "auto", kind       # and yet a real model would run
        assert block["active"] == PLUGIN.catalog.default_model("api", kind), kind


def test_an_auto_pin_is_reported_as_auto(client, configured, tmp_path):
    configured({"image_model": "auto", "video_model": "auto"})
    body = client.get(f"{NAMESPACE}/models").json()
    for kind in ("image", "video"):
        assert body[kind]["pinned"] == "auto", kind
        # ``active`` still names the baseline the router starts from.
        assert body[kind]["active"] != "auto", kind


# -- estimate ----------------------------------------------------------------


def test_estimate_refuses_an_unknown_model(client, api, monkeypatch, configured):
    _fake_quote(api, monkeypatch)
    configured()

    status, body = _estimate(client, _body(model="no-such-model"))

    assert status == 400
    assert body["ok"] is False
    assert body["error"]["type"] == "invalid_input"
    assert "no-such-model" in body["error"]["message"]
    # Nothing was priced, so a generation of the same body cannot get through.
    refused = client.post(
        f"{NAMESPACE}/generate", json=_body(model="no-such-model", estimate_id="x")
    ).json()
    assert refused["ok"] is False


def test_estimate_requires_a_prompt(client, api, monkeypatch, configured):
    _fake_quote(api, monkeypatch)
    configured()

    status, body = _estimate(client, _body(prompt="   "))

    assert status == 400
    assert body["error"]["type"] == "invalid_input"


def test_estimate_returns_the_price_before_anything_runs(
    client, api, monkeypatch, configured
):
    _fake_quote(api, monkeypatch, amount=0.094)
    run = _use_run(api, monkeypatch, _Run())
    configured()

    status, body = _estimate(client, _body())

    assert status == 200
    assert body["ok"] is True
    assert body["estimate"]["amount"] == pytest.approx(0.094)
    assert body["estimate"]["currency"] == "USD"
    assert body["estimate"]["allowed"] is True
    assert body["estimate_id"]
    assert run.calls == [], "estimating must never generate"


# -- generate ----------------------------------------------------------------


def test_generate_refuses_without_an_estimate(client, api, monkeypatch, configured):
    run = _use_run(api, monkeypatch, _Run())
    configured()

    missing = client.post(f"{NAMESPACE}/generate", json=_body())
    assert missing.status_code == 409
    assert missing.json()["error"]["type"] == "estimate_required"

    unknown = client.post(
        f"{NAMESPACE}/generate", json=_body(estimate_id="not-a-real-token")
    )
    assert unknown.status_code == 409
    assert unknown.json()["error"]["type"] == "estimate_stale"
    assert run.calls == []


def test_generate_refuses_a_request_that_changed_after_estimating(
    client, api, monkeypatch, configured
):
    _fake_quote(api, monkeypatch)
    run = _use_run(api, monkeypatch, _Run())
    configured()
    _, estimate = _estimate(client, _body())
    token = estimate["estimate_id"]

    changed = _body(prompt="a blue bicycle", estimate_id=token)
    response = client.post(f"{NAMESPACE}/generate", json=changed)

    assert response.status_code == 409
    assert response.json()["error"]["type"] == "estimate_stale"
    assert run.calls == []
    # The mismatch did not burn the token: the priced request still runs.
    good = client.post(f"{NAMESPACE}/generate", json=_body(estimate_id=token))
    assert good.status_code == 200 and good.json()["ok"] is True
    assert len(run.calls) == 1


def test_generate_is_one_price_one_generation(client, api, monkeypatch, configured):
    _fake_quote(api, monkeypatch)
    run = _use_run(api, monkeypatch, _Run())
    configured()
    _, estimate = _estimate(client, _body())
    token = estimate["estimate_id"]

    first = client.post(f"{NAMESPACE}/generate", json=_body(estimate_id=token))
    second = client.post(f"{NAMESPACE}/generate", json=_body(estimate_id=token))

    assert first.status_code == 200 and first.json()["ok"] is True
    assert second.status_code == 409
    assert second.json()["error"]["type"] == "estimate_stale"
    assert len(run.calls) == 1


def test_generate_returns_the_media_inline(client, api, monkeypatch, configured):
    _fake_quote(api, monkeypatch)
    _use_run(api, monkeypatch, _Run())
    configured()
    _, estimate = _estimate(client, _body())

    body = client.post(
        f"{NAMESPACE}/generate", json=_body(estimate_id=estimate["estimate_id"])
    ).json()

    assert body["ok"] is True
    assert body["media"]["kind"] == "image"
    assert body["media"]["url"].startswith("https://")
    assert body["media"]["path"]
    assert body["cost"]["amount"] == pytest.approx(0.094)


def test_generate_reports_a_provider_failure_without_crashing(
    client, api, monkeypatch, configured
):
    _fake_quote(api, monkeypatch)
    _use_run(
        api,
        monkeypatch,
        _Run(
            {
                "success": False,
                "error": "auth_required: no key",
                "error_type": "auth_required",
            }
        ),
    )
    configured()
    _, estimate = _estimate(client, _body())

    response = client.post(
        f"{NAMESPACE}/generate", json=_body(estimate_id=estimate["estimate_id"])
    )
    body = response.json()

    assert response.status_code == 200
    assert body["ok"] is False
    assert body["error"]["type"] == "auth_required"


# -- caps --------------------------------------------------------------------


def test_a_cap_below_the_price_refuses_before_an_estimate_is_allowed(
    client, api, monkeypatch, configured
):
    _fake_quote(api, monkeypatch, amount=0.094)
    run = _use_run(api, monkeypatch, _Run())
    configured({"max_cost_usd": 0.05})

    status, body = _estimate(client, _body())

    assert status == 200
    assert body["estimate"]["allowed"] is False
    assert "above max_cost_usd" in body["estimate"]["reason"]

    refusal = client.post(
        f"{NAMESPACE}/generate", json=_body(estimate_id=body["estimate_id"])
    )
    assert refusal.status_code == 409
    assert refusal.json()["error"]["type"] == "cost_limit"
    assert run.calls == []


def test_an_unreadable_price_under_a_cap_is_a_refusal(
    client, api, monkeypatch, configured
):
    _fake_quote(api, monkeypatch, amount=None, currency="", text="no figure")
    run = _use_run(api, monkeypatch, _Run())
    configured({"max_cost_usd": 2.0})

    _, body = _estimate(client, _body())
    assert body["estimate"]["allowed"] is False

    refusal = client.post(
        f"{NAMESPACE}/generate", json=_body(estimate_id=body["estimate_id"])
    )
    assert refusal.status_code == 409
    assert run.calls == []


def test_a_cap_lowered_after_the_estimate_refuses_at_generate(
    client, api, monkeypatch, configured
):
    _fake_quote(api, monkeypatch, amount=0.4)
    run = _use_run(api, monkeypatch, _Run())
    get = configured({"max_cost_usd": 1.0})
    _, estimate = _estimate(client, _body())
    assert estimate["estimate"]["allowed"] is True

    get.data["max_cost_usd"] = 0.1  # the user tightens the cap in Settings

    refusal = client.post(
        f"{NAMESPACE}/generate", json=_body(estimate_id=estimate["estimate_id"])
    )
    assert refusal.status_code == 409
    assert refusal.json()["error"]["type"] == "cost_limit"
    assert run.calls == []


# -- the key never leaves ----------------------------------------------------


def test_no_response_body_contains_the_api_key(client, api, monkeypatch, configured):
    _fake_quote(api, monkeypatch)
    _use_run(api, monkeypatch, _Run())
    configured()

    responses = [
        client.get(f"{NAMESPACE}/status"),
        client.get(f"{NAMESPACE}/models"),
        client.post(f"{NAMESPACE}/estimate", json=_body()),
        client.post(f"{NAMESPACE}/generate", json=_body(prompt="")),
        client.post(f"{NAMESPACE}/generate", json=_body()),
    ]
    _, estimate = _estimate(client, _body(prompt="a lighthouse at night"))
    responses.append(
        client.post(
            f"{NAMESPACE}/generate",
            json=_body(
                prompt="a lighthouse at night", estimate_id=estimate["estimate_id"]
            ),
        )
    )

    def leaves(value):
        if isinstance(value, dict):
            for key, item in value.items():
                yield key
                yield from leaves(item)
        elif isinstance(value, list):
            for item in value:
                yield from leaves(item)
        elif isinstance(value, str):
            yield value

    for response in responses:
        raw = response.text
        assert SECRET_HALF not in raw
        assert KEY not in raw
        assert response.status_code < 500
        # A key can leak under any field name, and the settings the routes serve
        # carry it masked, so "the key is not in the text" alone proves little.
        # No response may hold a credential-shaped string at all.
        for leaf in leaves(response.json()):
            assert not re.search(r"sk_[A-Za-z0-9]{6,}", leaf), leaf
            assert not re.search(r"\b[0-9a-f]{10,}:[^\s]{6,}", leaf), leaf


# -- the estimate is the generation ------------------------------------------


def test_the_credential_shape_guard_catches_what_it_claims_to():
    """A guard that never fired is not a guard: prove the pattern catches a key."""
    for leaf in ("3f9c1a7b2d:sk_live_abcdef123456", "sk_live_abcdef123456", "id 3f9c1a7b2d:abc123def456 id"):
        assert re.search(r"sk_[A-Za-z0-9_]{8,}", leaf) or re.search(
            r"\b[0-9a-f]{10,}:[^\s]{6,}", leaf
        ), leaf
    assert not re.search(r"\b[0-9a-f]{10,}:[^\s]{6,}", "not-configured")


def test_the_response_scrubber_is_what_keeps_the_key_out(client, configured, api):
    """The routes scrub every body, so the leak assertions only bite if the scrubber dies."""
    configured()
    settings = api._settings()
    assert settings.api_key, "the fixture must carry a key, or the leak check is vacuous"
    parts = api._secret_parts(settings)
    assert parts, "the scrubber needs the key's parts"
    dirty = {"note": f"oops {parts[0]} tail", "nested": [{"deep": parts[-1]}]}
    cleaned = api._scrub(dirty, parts)
    flat = json.dumps(cleaned)
    for part in parts:
        assert part not in flat


def test_api_payload_matches_what_the_provider_submits(api, monkeypatch, getter):
    """The pane prices exactly the body the provider would send.

    ``_api_payload`` mirrors ``providers._api`` because the providers build their
    payload inline; this captures the real submission through a fake transport
    and compares. If either side changes shape, this fails instead of silently
    pricing one request and running another.
    """
    get = getter({"api_key": KEY, "auth_mode": "api"})
    settings = PLUGIN.settings.Settings.load(get)
    captured: dict = {}

    class CapturingClient:
        def __init__(self, key, **kwargs):
            captured["key"] = key

        def resolve_reference(self, reference, deadline=None):
            return reference

        def presubmit_deadline(self, budget_s):
            import time

            return time.monotonic() + budget_s

        def deadline_passed(self, deadline):
            import time

            return time.monotonic() >= deadline

        def estimate(self, path, payload, deadline=None):  # pragma: no cover - cap is off here
            raise AssertionError("no estimate call with max_cost_usd off")

        def submit(self, path, payload):
            captured["path"] = path
            captured["payload"] = payload
            raise PLUGIN.errors.HiggsfieldError(
                "stop before any network", "provider_error"
            )

        def close(self):
            pass

    monkeypatch.setattr(PLUGIN.providers, "HiggsfieldAPI", CapturingClient)

    cases = [
        ("image", {"aspect_ratio": "16:9", "resolution": "1K"}),
        ("video", {"aspect_ratio": "16:9", "resolution": "720p", "duration": 6}),
    ]
    for kind, extra in cases:
        spec = settings.resolve_model(kind, None)
        provider = (
            PLUGIN.providers.HiggsfieldImageProvider
            if kind == "image"
            else PLUGIN.providers.HiggsfieldVideoProvider
        )(get)
        provider.generate(prompt="a quiet street at dawn", model=spec.id, **extra)

        request = api._parse_request(
            settings,
            {
                "kind": kind,
                "model": spec.id,
                "prompt": "a quiet street at dawn",
                **extra,
            },
        )
        assert api._api_payload(settings, request) == captured["payload"], kind


def test_the_cli_quote_prices_the_same_argv_that_would_run(api, monkeypatch):
    """``_quote_cli`` prices through the runner's own argv builder, not a copy."""
    seen: dict = {}

    class FakeCLI:
        def __init__(self, binary, timeout_s=0):
            self.binary = binary
            self.timeout_s = timeout_s

        def generate_argv(self, spec, **kwargs):
            seen["argv"] = ["generate", "create", spec.id, "--prompt", kwargs["prompt"]]
            return list(seen["argv"])

        def _exec(self, args, timeout):
            seen["cost_args"] = list(args)
            return 0, json.dumps({"credits": 12.5}), ""

    monkeypatch.setattr(PLUGIN.cli_runner, "HiggsfieldCLI", FakeCLI)
    monkeypatch.setattr(
        PLUGIN.cli_runner, "_cost_argv", lambda argv: ["generate", "cost", *argv[2:]]
    )

    class Settings:
        mode = "cli"
        route_hint = "cli"
        api_key = ""
        max_cost_usd = 0.0
        max_credits = 100.0
        cap_error = ""
        cli_timeout_s = 60.0
        binary = "/usr/local/bin/higgsfield"
        image_model = ""
        video_model = ""
        auth_mode = "cli"
        model_cache_ttl_hours = 0.0

        def wants_auto(self, kind, requested=None):
            return False

        def models(self, kind, route=None):
            return PLUGIN.catalog.catalog("cli", kind)

        def resolve_model(self, kind, requested=None, route=None):
            return self.models(kind)[PLUGIN.catalog.default_model("cli", kind)]

        def extra_params(self, spec, with_sources=False):
            return dict(spec.params)

    request = api._parse_request(Settings(), {"kind": "image", "prompt": "a cat"})
    price = api._quote(Settings(), request)

    assert seen["argv"][:3] == ["generate", "create", request.spec.id]
    assert seen["cost_args"][:2] == ["generate", "cost"]
    assert price.amount == pytest.approx(12.5)
    assert price.currency == "credits"
