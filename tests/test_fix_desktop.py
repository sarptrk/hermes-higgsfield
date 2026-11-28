"""Regression tests for the pane backend fixes (desktop audit D1-D11, F3/F4/F7).

Each test here fails on 586067c for the bug it names, except the two coverage
guards marked ``mutation guard`` (F4, F7), which pin behaviour that is already
correct so a future change cannot silently break it.
"""

from __future__ import annotations

import importlib.util
import sys
from types import SimpleNamespace

import pytest
from _bootstrap import PLUGIN, ROOT

pytest.importorskip(
    "fastapi",
    reason="the pane backend routes need FastAPI (the gateway ships it; the test venv may not)",
)

API_FILE = ROOT / "dashboard" / "plugin_api.py"
NAMESPACE = "/api/plugins/higgsfield"
KEY = "3f9c1a7b2d:sk_liv...7890"
SECRET_HALF = KEY.split(":", 1)[1]


def _load_api():
    name = "hermes_higgsfield_plugin_api_fix_test"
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
    module = _load_api()
    module._PACKAGE = PLUGIN
    module._clear_estimates()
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
    def make(values: dict | None = None):
        data = {"auth_mode": "auto", "api_key": KEY, **(values or {})}
        get = getter(data)
        monkeypatch.setattr(
            api, "_settings", lambda: PLUGIN.settings.Settings.load(get)
        )
        monkeypatch.setattr(
            PLUGIN.settings,
            "_api_key",
            lambda use_secret_scope=True: (
                (data["api_key"], "")
                if data.get("api_key") and data["auth_mode"] != "cli"
                else ("", "")
            ),
        )
        return get

    return make


def _fake_quote(api, monkeypatch, amount=0.02, currency="USD") -> list[str]:
    """Replace the free price call; returns the ids it was asked to price."""
    priced: list[str] = []

    def quote(settings, request):
        priced.append(request.spec.id)
        return api._Price(
            amount,
            currency,
            f"${amount:.3f} USD" if currency == "USD" else f"{amount:g} credits",
        )

    monkeypatch.setattr(api, "_quote", quote)
    return priced


class _Run:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def __call__(self, settings, request):
        self.calls.append(request.echo())
        return {
            "success": True,
            "image": "/tmp/cache/higgsfield-1.png",
            "url": "https://cdn.example.com/higgsfield-1.png",
            "model": request.spec.id,
            "modality": "text",
            "provider": "higgsfield",
        }


def _use_run(api, monkeypatch) -> _Run:
    run = _Run()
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


def _generate(client, body) -> tuple[int, dict]:
    response = client.post(f"{NAMESPACE}/generate", json=body)
    return response.status_code, response.json()


def _binary(tmp_path):
    path = tmp_path / "higgsfield"
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return path


# -- D2: the prompt is not silently truncated ---------------------------------


def test_a_long_prompt_reaches_the_provider_intact(client, api, monkeypatch, configured):
    _fake_quote(api, monkeypatch)
    run = _use_run(api, monkeypatch)
    configured()
    prompt = "x" * 1200
    assert len(prompt) == 1200

    status, estimate = _estimate(client, _body(prompt=prompt))
    assert status == 200
    assert estimate["request"]["prompt"] == prompt
    assert len(estimate["request"]["prompt"]) == 1200

    status, _ = _generate(client, _body(prompt=prompt, estimate_id=estimate["estimate_id"]))
    assert status == 200
    assert run.calls[0]["prompt"] == prompt
    assert len(run.calls[0]["prompt"]) == 1200


def test_a_prompt_over_the_limit_is_refused(client, api, monkeypatch, configured):
    _fake_quote(api, monkeypatch)
    configured()

    status, body = _estimate(client, _body(prompt="x" * 5000))

    assert status == 400
    assert body["error"]["type"] == "invalid_input"
    assert str(api.MAX_PROMPT_CHARS) in body["error"]["message"]


# -- F3: a broken cap refuses before any price call ---------------------------


@pytest.mark.parametrize(
    "field,route",
    [("max_cost_usd", "api"), ("max_credits", "cli")],
)
def test_a_broken_cap_refuses_the_estimate_without_pricing(
    client, api, monkeypatch, configured, field, route
):
    priced = _fake_quote(api, monkeypatch)
    run = _use_run(api, monkeypatch)
    configured({field: "ten", "auth_mode": route})

    status, body = _estimate(client, _body())

    assert status == 200
    assert body["estimate"]["allowed"] is False
    assert field in body["estimate"]["reason"]
    assert priced == [], "a broken cap must refuse before any HTTP call or subprocess"

    refusal, _ = _generate(client, _body(estimate_id=body["estimate_id"]))
    assert refusal == 409
    assert run.calls == []


# -- D1/S1: the estimate prices the id that runs ------------------------------


@pytest.mark.parametrize(
    "values,pane_model",
    [
        ({"image_model": "auto"}, "auto"),
        ({"image_model": "auto"}, PLUGIN.catalog.default_model("api", "image")),
        ({}, ""),
        ({"image_model": PLUGIN.catalog.default_model("api", "image")}, "auto"),
    ],
)
def test_the_estimate_prices_the_id_that_runs(api, monkeypatch, getter, values, pane_model):
    """Price and submit must name the same model, whether auto or pinned."""
    data = {"auth_mode": "api", "api_key": KEY, **values}
    get = getter(data)
    monkeypatch.setattr(PLUGIN.settings, "_api_key", lambda use_secret_scope=True: (KEY, ""))
    monkeypatch.setattr(api, "_settings", lambda: PLUGIN.settings.Settings.load(get))
    monkeypatch.setattr(api, "_get_config", get)
    priced: dict[str, str] = {}

    def quote(settings, request):
        priced["id"] = request.spec.id
        return api._Price(0.01, "USD", "$0.0100 USD")

    monkeypatch.setattr(api, "_quote", quote)
    submitted: dict[str, str] = {}

    class CapturingClient:
        def __init__(self, key, **kwargs):
            pass

        def resolve_reference(self, reference, deadline=None):
            return reference

        def presubmit_deadline(self, budget_s):
            import time

            return time.monotonic() + budget_s

        def deadline_passed(self, deadline):
            import time

            return time.monotonic() >= deadline

        def estimate(self, path, payload, deadline=None):  # pragma: no cover - cap is off
            raise AssertionError("no estimate call with max_cost_usd off")

        def submit(self, path, payload):
            submitted["id"] = path
            raise PLUGIN.errors.HiggsfieldError("stop before any network", "provider_error")

        def close(self):
            pass

    monkeypatch.setattr(PLUGIN.providers, "HiggsfieldAPI", CapturingClient)

    status, estimate = api.estimate_payload(_body(model=pane_model))
    assert status == 200, estimate
    code, reply = api.generate_payload(
        {**_body(model=pane_model), "estimate_id": estimate["estimate_id"]}
    )
    # The fake submit stops before any network; the provider reports it as an error.
    assert code == 200 and reply["ok"] is False
    assert submitted.get("id"), "generation never reached submit"
    assert submitted["id"] == priced["id"]


# -- S5: a discovered CLI model is prepared before pricing --------------------


def test_a_cli_request_is_prepared_before_it_is_priced(api, monkeypatch, getter, tmp_path):
    data = {
        "auth_mode": "cli",
        "api_key": "",
        "cli_path": str(_binary(tmp_path)),
        "model_cache_ttl_hours": 24.0,
    }
    get = getter(data)
    settings = PLUGIN.settings.Settings.load(get)
    cli_models = PLUGIN.catalog.catalog("cli", "image")
    other = next(iter(cli_models.values()))
    seen: dict[str, str] = {}

    def fake_prepare(spec, given_settings):
        seen["prepared"] = spec.id
        return other

    monkeypatch.setattr(PLUGIN.discovery, "prepare", fake_prepare)

    request = api._parse_request(settings, {"kind": "image", "prompt": "a cat"})

    assert seen.get("prepared"), "the pricing path must prepare a CLI model as the provider does"
    assert request.spec.id == other.id


# -- D3: settings that shape the bill are in the fingerprint ------------------


def test_a_settings_change_after_the_estimate_makes_it_stale(
    client, api, monkeypatch, configured
):
    _fake_quote(api, monkeypatch, amount=0.01)
    run = _use_run(api, monkeypatch)
    get = configured()

    _, estimate = _estimate(client, _body())
    assert estimate["estimate"]["allowed"] is True
    model_id = estimate["request"]["model"]
    get.data["model_params"] = {model_id: {"batch_size": 4}}

    status, body = _generate(client, _body(estimate_id=estimate["estimate_id"]))

    assert status == 409
    assert body["error"]["type"] == "estimate_stale"
    assert run.calls == []


# -- D4: CLI readiness, not mere installation ---------------------------------


def test_status_not_ready_when_the_cli_is_logged_out(
    client, api, monkeypatch, configured, tmp_path
):
    configured({"api_key": "", "auth_mode": "cli", "cli_path": str(_binary(tmp_path))})
    monkeypatch.setattr(
        api,
        "_readiness",
        lambda settings: SimpleNamespace(state="not_ready", detail="run higgsfield auth login"),
        raising=False,
    )

    body = client.get(f"{NAMESPACE}/status").json()

    assert body["ready"] is False
    assert body["cli_logged_in"] is False
    assert "login" in body["fix"].lower()


def test_status_ready_when_the_cli_is_logged_in(
    client, api, monkeypatch, configured, tmp_path
):
    configured({"api_key": "", "auth_mode": "cli", "cli_path": str(_binary(tmp_path))})
    monkeypatch.setattr(
        api,
        "_readiness",
        lambda settings: SimpleNamespace(state="ready", detail="logged in"),
        raising=False,
    )

    body = client.get(f"{NAMESPACE}/status").json()

    assert body["ready"] is True
    assert body["cli_logged_in"] is True


# -- D7: importing the package does not touch sys.path ------------------------


def test_importing_the_package_leaves_sys_path_alone(api, monkeypatch):
    # The test runner already has the plugin roots on sys.path, which would hide
    # an insert behind its own `not in sys.path` guard. Strip them first, so an
    # import that adds them back is caught.
    roots = {str(api.PKG_DIR), str(api.PKG_DIR.parent)}
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p not in roots])
    before = list(sys.path)
    monkeypatch.setattr(api, "_package_name", lambda: "higgsfield_syspath_probe")
    api._PACKAGE = None
    try:
        api._import_package()
        assert sys.path == before
    finally:
        sys.modules.pop("higgsfield_syspath_probe", None)
        api._PACKAGE = PLUGIN


# -- D11: no dead payload field ----------------------------------------------


def test_models_do_not_advertise_a_dead_picker_default(client, configured):
    configured()

    body = client.get(f"{NAMESPACE}/models").json()

    for kind in ("image", "video"):
        assert "picker_default" not in body[kind], kind


# -- F4/F7: coverage guards (pass on base; they stop a silent regression) -----


def test_a_price_exactly_at_the_cap_is_allowed(client, api, monkeypatch, configured):
    _fake_quote(api, monkeypatch, amount=0.05)
    run = _use_run(api, monkeypatch)
    configured({"max_cost_usd": 0.05})

    _, estimate = _estimate(client, _body())
    assert estimate["estimate"]["allowed"] is True
    assert estimate["estimate"]["reason"] == ""

    status, _ = _generate(client, _body(estimate_id=estimate["estimate_id"]))
    assert status == 200
    assert run.calls


def test_an_estimate_expires_after_its_ttl(client, api, monkeypatch, configured):
    clock = {"now": 1000.0}
    monkeypatch.setattr(api, "time", SimpleNamespace(time=lambda: clock["now"]))
    _fake_quote(api, monkeypatch)
    run = _use_run(api, monkeypatch)
    configured()

    _, estimate = _estimate(client, _body())
    clock["now"] += api.ESTIMATE_TTL_S + 1

    status, body = _generate(client, _body(estimate_id=estimate["estimate_id"]))

    assert status == 409
    assert body["error"]["type"] == "estimate_stale"
    assert run.calls == []
