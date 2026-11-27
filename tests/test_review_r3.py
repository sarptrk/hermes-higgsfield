"""Regression tests for the final review round 3 (S4, N6).

S4: the pane's auto row must carry the model the router would pick
(``provider._resolve_choice``), not the route default, and the pane's option
label and controls must follow that id.  N6: a login probe that could not
answer is its own state ("CLI status unknown"), never "installed, not logged
in".  Each backend/JS pair fails on the code before this change: ``/models``
reported the route default, ``/status`` had only a boolean, and the pane read
that boolean as "logged out".
"""

from __future__ import annotations

import importlib.util
import sys
from types import SimpleNamespace

import pytest
from _bootstrap import PLUGIN, ROOT

fastapi = pytest.importorskip(
    "fastapi",
    reason="the pane backend routes need FastAPI (the gateway ships it; the test venv may not)",
)
from fastapi.testclient import TestClient  # noqa: E402

API_FILE = ROOT / "dashboard" / "plugin_api.py"
NAMESPACE = "/api/plugins/higgsfield"
KEY = "3f9c1a7b2d:sk_liv...7890"


def _load_api():
    name = "hermes_higgsfield_plugin_api_review_r3"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, API_FILE)
    if spec is None or spec.loader is None:  # pragma: no cover - broken checkout
        raise ImportError(f"cannot load {API_FILE}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _settings(monkeypatch, values: dict):
    """A real ``Settings`` over ``values``; the key goes through the secret scope."""
    data = dict(values)
    key = str(data.pop("api_key", "") or "")
    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lambda name, _key=key: _key)

    def get(name, default=None):
        return data.get(name, default)

    get.data = data  # type: ignore[attr-defined]
    return PLUGIN.settings.Settings.load(get)


def _client(api):
    app = fastapi.FastAPI()
    app.include_router(api.router, prefix=NAMESPACE)
    return TestClient(app)


# -- S4: /models reports the pick, not the route default ----------------------


def test_models_report_the_auto_pick_and_not_the_route_default(monkeypatch):
    api = _load_api()
    api._PACKAGE = PLUGIN
    settings = _settings(
        monkeypatch,
        {
            "auth_mode": "api",
            "api_key": KEY,
            "image_model": "auto",
            "video_model": "auto",
        },
    )
    monkeypatch.setattr(api, "_settings", lambda: settings)

    with _client(api) as client:
        response = client.get(f"{NAMESPACE}/models")
    assert response.status_code == 200, response.text
    body = response.json()

    expected: dict[str, str] = {}
    for kind, provider_cls in (
        ("image", PLUGIN.providers.HiggsfieldImageProvider),
        ("video", PLUGIN.providers.HiggsfieldVideoProvider),
    ):
        provider = provider_cls(lambda *args, **kwargs: None)
        pick = provider._resolve_choice(
            settings, None, PLUGIN.providers.auto.Requirements()
        )[0]
        expected[kind] = pick.id
        rows = body[kind]["models"]
        auto = next(row for row in rows if row["auto"])
        assert auto["resolved"] == pick.id, kind
        # The route default is exactly the wrong answer this test rules out.
        assert pick.id != settings.resolve_model(kind, None).id, kind

    assert expected == {
        "image": "higgsfield-ai/soul/v2/standard",
        "video": "alibaba/wan-3.0/text-to-video",
    }


# -- N6: an unanswered probe is "unknown", not "logged out" -------------------


@pytest.mark.parametrize("answered", ["unknown", "failed"])
def test_status_separates_an_unanswered_cli_probe_from_a_logged_out_one(
    monkeypatch, tmp_path, answered
):
    api = _load_api()
    api._PACKAGE = PLUGIN
    binary = tmp_path / "higgsfield"
    binary.write_text("#!/bin/sh\nexit 0\n")
    binary.chmod(0o755)
    settings = _settings(
        monkeypatch,
        {"auth_mode": "cli", "api_key": "", "cli_path": str(binary)},
    )
    monkeypatch.setattr(api, "_settings", lambda: settings)
    probe = (
        SimpleNamespace(state="unknown", detail="the probe timed out")
        if answered == "unknown"
        else None
    )
    monkeypatch.setattr(api, "_readiness", lambda _settings: probe)

    with _client(api) as client:
        response = client.get(f"{NAMESPACE}/status")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["cli_state"] == "unknown"
    assert body["cli_logged_in"] is False
    assert body["ready"] is False
    assert "not logged in" not in body["fix"]


# -- the pane's option label and controls follow ``resolved`` ----------------


js_harness = pytest.importorskip(
    "test_fix_desktop_js", reason="the pane JS harness needs node"
)

JS_RUNNER_EXTRA = """
if (which === 'model-options') {
  globalThis.__host = {}
  const mod = await import('./plugin.mjs')
  const rows = mod.modelRows(args.catalogue, args.kind)
  const options = mod.modelOptions(rows)
  const row = mod.resolvedRow(rows, args.model)
  console.log(JSON.stringify({
    options,
    picked: row && row.id,
    aspects: row && row.aspect_ratios,
    durations: row && row.durations,
  }))
}
"""


def _run_js(tmp_path, case, args, exports):
    if js_harness.NODE is None:
        pytest.skip("these tests exercise desktop/plugin.js in node")
    if "model-options" not in js_harness.RUNNER:
        js_harness.RUNNER += JS_RUNNER_EXTRA
    return js_harness._run(tmp_path, case, args, exports)


def test_the_auto_option_and_controls_follow_the_reported_pick(tmp_path):
    catalogue = {
        "video": {
            "models": [
                {
                    "id": "auto",
                    "auto": True,
                    "display": "Auto (the plugin's own choice)",
                    "resolved": "alibaba/wan-3.0/text-to-video",
                },
                {
                    "id": "minimax/hailuo-2.3/standard/text-to-video",
                    "display": "Hailuo 2.3",
                    "aspect_ratios": ["9:16"],
                    "durations": [6, 10],
                },
                {
                    "id": "alibaba/wan-3.0/text-to-video",
                    "display": "Wan 3.0",
                    "aspect_ratios": ["16:9", "9:16"],
                    "durations": [2, 5, 10],
                },
            ]
        }
    }
    out = _run_js(
        tmp_path,
        "model-options",
        {"kind": "video", "model": "auto", "catalogue": catalogue},
        ["modelRows", "modelOptions", "resolvedRow"],
    )
    assert out["picked"] == "alibaba/wan-3.0/text-to-video"
    assert out["aspects"] == ["16:9", "9:16"]
    assert out["durations"] == [2, 5, 10]
    labels = {option["value"]: option["label"] for option in out["options"]}
    assert labels["auto"] == "Auto (alibaba/wan-3.0/text-to-video)"


def test_an_unknown_cli_probe_says_status_unknown(tmp_path):
    infos = _run_js(
        tmp_path,
        "readiness",
        {
            "statuses": [
                {
                    "ok": True,
                    "ready": False,
                    "route": "cli",
                    "cli_logged_in": False,
                    "cli_state": "unknown",
                    "cli_detail": "the probe timed out",
                }
            ]
        },
        ["readinessInfo"],
    )
    assert infos[0]["label"] == "CLI status unknown"
    assert infos[0]["ready"] is False
    assert infos[0]["detail"] == "the probe timed out"
