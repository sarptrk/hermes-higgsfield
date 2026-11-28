"""Seam: the price quoted is the model and the parameters that are submitted.

The matrix is model setting (pinned id / empty / ``auto``) x route (``api`` /
``cli``) x surface (chat provider ``generate`` / desktop pane ``/estimate`` then
``/generate``) x kind (image / video). In every cell the price call is captured
at the transport it really uses --

* API: ``HiggsfieldAPI.estimate`` vs ``HiggsfieldAPI.submit`` (model path and
  body),
* CLI: the ``generate cost`` argv vs the ``generate create`` argv through
  ``HiggsfieldCLI._exec`` --

and the model id plus every billed field (resolution, duration, aspect, audio,
reference count, quality and the catalog's own params) must be identical.

Nothing is dialled or spawned: the API client's four methods and the CLI's
``_exec`` are replaced, the same way ``test_plugin_api.py`` and
``test_providers.py`` already do it. The pane tests replace only ``_settings``
and ``_get_config``; the real ``estimate_payload`` / ``generate_payload`` and the
real provider then run.

The pane deliberately has no source-image, audio or seed control in its request
body, so those fields are only billed on the chat surface; the last two tests
record that as explicit skips rather than pretending to cover it.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys

import pytest
from _bootstrap import PLUGIN, ROOT

pytest.importorskip(
    "fastapi",
    reason="the pane backend routes need FastAPI (the gateway ships it; the test venv may not)",
)

API_FILE = ROOT / "dashboard" / "plugin_api.py"
NAMESPACE = "/api/plugins/higgsfield"
KEY = "3f9c1a7b2d:sk_seam_0001"
PROMPT = "a red bicycle leaning on a wall"
OUT_URL = "https://cdn.example/seam.png"

#: One reference-capable, text-capable pinned model per route and kind.
PINNED = {
    ("api", "image"): "xai/grok-imagine-image-2.0",
    ("api", "video"): "alibaba/wan-3.0/text-to-video",
    ("cli", "image"): "gpt_image_2_5",
    ("cli", "video"): "seedance_2_5",
}
REFERENCE_PINNED = {
    ("api", "image"): "xai/grok-imagine-image-2.0",
    ("api", "video"): "alibaba/wan-3.0/image-to-video",
    ("cli", "image"): "gpt_image_2_5",
    ("cli", "video"): "seedance_2_5",
}
AUDIO_PINNED = {
    "api": "alibaba/wan-3.0/text-to-video",
    "cli": "seedance_2_5",
}


def _load_api():
    """Import ``dashboard/plugin_api.py`` the way the gateway does: as a bare module."""
    name = "hermes_higgsfield_plugin_api_seams_test"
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
    """The pane backend, handed the plugin package the suite already loaded."""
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
def pane(api, monkeypatch, getter):
    """Point the pane backend at one settings dict for both pricing and running."""

    def make(values):
        get = getter(values)
        monkeypatch.setattr(api, "_settings", lambda: PLUGIN.settings.Settings.load(get))
        # ``_run`` builds the provider with ``_get_config``: same snapshot, same key.
        monkeypatch.setattr(api, "_get_config", get)
        return get

    return make


def _binary(tmp_path):
    path = tmp_path / "higgsfield"
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return path


def _values(route, setting, kind, tmp_path):
    """Settings for one matrix cell: the route, the cap that forces pricing, the model setting."""
    values = {"auth_mode": route, "model_cache_ttl_hours": 0}
    if route == "api":
        values.update({"api_key": KEY, "max_cost_usd": 10.0})
    else:
        values.update(
            {"api_key": "", "max_credits": 1000.0, "cli_path": str(_binary(tmp_path))}
        )
    if setting == "pinned":
        values[f"{kind}_model"] = PINNED[(route, kind)]
    elif setting == "auto":
        values[f"{kind}_model"] = "auto"
    return values


class _APICapture:
    """The API client, stopped at ``estimate``/``submit``; everything else answered locally."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def install(self, monkeypatch) -> _APICapture:
        capture = self

        def init(self, key, **kwargs):
            self.key = key
            self.base_url = "https://api.higgsfield.ai"
            self.last_estimate = None

        def estimate(self, model_path, payload, deadline=None):
            capture.calls.append(("estimate", model_path, copy.deepcopy(payload)))
            self.last_estimate = {"type": "estimate", "usd": "0.01"}
            return 0.01

        def submit(self, model_path, payload, *, idempotency_key=None):
            capture.calls.append(("submit", model_path, copy.deepcopy(payload)))
            return {
                "request_id": "r1",
                "status_url": "https://api.higgsfield.ai/requests/r1/status",
            }

        def poll(self, status_url, *, timeout_s, kind, job=None):
            return {
                "status": "completed",
                "images": [{"url": OUT_URL}],
                "video": {"url": OUT_URL},
                "results": [{"url": OUT_URL}],
                "duration": 6,
            }

        def close(self):
            pass

        def resolve_reference(self, reference, deadline=None):
            return reference

        def presubmit_deadline(self, budget_s):
            # The real method reads the client's clock; this double has none, so
            # the provider's own budget simply never expires here.
            return float("inf")

        def deadline_passed(self, deadline):
            return False

        cls = PLUGIN.api_client.HiggsfieldAPI
        monkeypatch.setattr(cls, "__init__", init)
        monkeypatch.setattr(cls, "estimate", estimate)
        monkeypatch.setattr(cls, "submit", submit)
        monkeypatch.setattr(cls, "poll", poll)
        monkeypatch.setattr(cls, "close", close)
        monkeypatch.setattr(cls, "resolve_reference", resolve_reference)
        monkeypatch.setattr(cls, "presubmit_deadline", presubmit_deadline)
        monkeypatch.setattr(cls, "deadline_passed", deadline_passed)
        return capture


class _CLICapture:
    """Every CLI spawn, stopped at ``HiggsfieldCLI._exec``: cost and create alike."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []

    def install(self, monkeypatch) -> _CLICapture:
        capture = self

        def exec_(self, args, timeout):
            argv = [str(part) for part in args]
            phase = "cost" if len(argv) > 1 and argv[1] == "cost" else "generate"
            capture.calls.append((phase, argv))
            if phase == "cost":
                return 0, json.dumps({"credits": 1.0}), ""
            return 0, json.dumps(
                {
                    "job": {
                        "status": "completed",
                        "results": [{"url": OUT_URL}],
                        "images": [{"url": OUT_URL}],
                        "video": {"url": OUT_URL},
                        "duration": 6,
                    }
                }
            ), ""

        monkeypatch.setattr(PLUGIN.cli_runner.HiggsfieldCLI, "_exec", exec_)
        return capture


def _patch_saves(monkeypatch):
    monkeypatch.setattr(
        PLUGIN.providers,
        "save_url_image",
        lambda url, prefix="higgsfield", **_: f"/cache/{prefix}.png",
    )
    monkeypatch.setattr(
        PLUGIN.providers,
        "save_url_video",
        lambda url, prefix="higgsfield", **_: f"/cache/{prefix}.mp4",
    )


def _argv_map(argv: list[str]) -> tuple[str, dict[str, list[str]]]:
    """``(model, flags)`` for a ``generate cost/create`` argv; wait flags dropped.

    ``generate cost`` is the same call as ``generate create`` with the verb
    swapped, so comparing these maps compares the model and every billed flag
    (repeated media flags keep their order and count).
    """
    assert argv[0] == "generate" and argv[1] in ("cost", "create"), argv
    model = argv[2]
    flags: dict[str, list[str]] = {}
    index = 3
    while index < len(argv):
        token = argv[index]
        if token == "--wait":
            index += 1
            continue
        if token in ("--wait-timeout", "--wait-interval"):
            index += 2
            continue
        if token.startswith("--"):
            value = argv[index + 1] if index + 1 < len(argv) else ""
            flags.setdefault(token, []).append(value)
            index += 2
        else:  # pragma: no cover - the runner never emits a bare word
            index += 1
    return model, flags


def _assert_api_seam(capture: _APICapture) -> tuple[str, dict]:
    estimates = [(m, p) for phase, m, p in capture.calls if phase == "estimate"]
    submits = [(m, p) for phase, m, p in capture.calls if phase == "submit"]
    assert len(submits) == 1, capture.calls
    model, payload = submits[0]
    assert estimates, "the quote never reached the estimate endpoint"
    for quoted_model, quoted in estimates:
        assert quoted_model == model, (quoted_model, model)
        assert quoted == payload, (quoted, payload)
    return model, payload


def _assert_cli_seam(capture: _CLICapture) -> tuple[str, dict]:
    creates = [_argv_map(argv) for phase, argv in capture.calls if phase == "generate"]
    costs = [_argv_map(argv) for phase, argv in capture.calls if phase == "cost"]
    assert len(creates) == 1, capture.calls
    model, flags = creates[0]
    assert costs, "the quote never ran `generate cost`"
    for quoted_model, quoted in costs:
        assert quoted_model == model, (quoted_model, model)
        assert quoted == flags, (quoted, flags)
    return model, flags


def _chat_kwargs(kind: str) -> dict:
    if kind == "image":
        return {"aspect_ratio": "landscape", "resolution": "1K"}
    return {
        "aspect_ratio": "16:9",
        "resolution": "720p",
        "duration": 5,
        "audio": False,
        "seed": 7,
        "negative_prompt": "no text overlay",
    }


def _pane_body(kind: str, **extra) -> dict:
    body = {"kind": kind, "model": "", "prompt": PROMPT}
    if kind == "image":
        body.update({"aspect_ratio": "16:9", "resolution": "1K"})
    else:
        body.update({"aspect_ratio": "16:9", "resolution": "720p", "duration": 5})
    body.update(extra)
    return body


def _provider(kind: str, get):
    cls = (
        PLUGIN.providers.HiggsfieldImageProvider
        if kind == "image"
        else PLUGIN.providers.HiggsfieldVideoProvider
    )
    return cls(get)


def _run_chat(kind, route, setting, tmp_path, monkeypatch, getter):
    _patch_saves(monkeypatch)
    capture = (_APICapture() if route == "api" else _CLICapture()).install(monkeypatch)
    get = getter(_values(route, setting, kind, tmp_path))
    result = _provider(kind, get).generate(PROMPT, **_chat_kwargs(kind))
    assert result.get("success") is True, result
    model, billed = (_assert_api_seam if route == "api" else _assert_cli_seam)(capture)
    assert result.get("model") == model
    return model, billed


def _run_pane(api, kind, route, setting, tmp_path, pane):
    pane(_values(route, setting, kind, tmp_path))
    status, estimate = api.estimate_payload(_pane_body(kind))
    assert status == 200 and estimate.get("ok"), estimate
    assert estimate["request"]["model"] == estimate["estimate"]["model"]
    code, reply = api.generate_payload(
        {**_pane_body(kind), "estimate_id": estimate["estimate_id"]}
    )
    assert code == 200, reply
    assert reply.get("ok") is True, reply
    assert reply["request"]["model"] == estimate["estimate"]["model"]
    assert reply["media"]["model"] == estimate["estimate"]["model"]
    return estimate["request"]["model"]


SETTINGS = ("pinned", "empty", "auto")
ROUTES = ("api", "cli")
SURFACES = ("chat", "pane")
KINDS = ("image", "video")


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("setting", SETTINGS)
def test_price_and_submit_agree(
    kind, surface, route, setting, tmp_path, monkeypatch, getter, api, pane
):
    """The matrix: every cell prices one model and submits that same model and params."""
    if surface == "chat":
        _run_chat(kind, route, setting, tmp_path, monkeypatch, getter)
        return

    # The pane's real price/submit path, with the same transport captures.
    _patch_saves(monkeypatch)
    capture = (_APICapture() if route == "api" else _CLICapture()).install(monkeypatch)
    model = _run_pane(api, kind, route, setting, tmp_path, pane)
    priced_model, _ = (_assert_api_seam if route == "api" else _assert_cli_seam)(capture)
    assert priced_model == model


# -- fields the pane cannot carry -------------------------------------------
#
# The pane body is prompt/model/aspect/resolution/duration only; it has no
# image_url, audio or seed. The chat surface still has to prove those fields are
# priced exactly as they are billed.


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("route", ROUTES)
def test_chat_reference_count_is_priced_and_submitted(kind, route, tmp_path, monkeypatch, getter):
    _patch_saves(monkeypatch)
    capture = (_APICapture() if route == "api" else _CLICapture()).install(monkeypatch)
    data = _values(route, "pinned", kind, tmp_path)
    data[f"{kind}_model"] = REFERENCE_PINNED[(route, kind)]
    get = getter(data)
    first = "https://cdn.example/in.png" if route == "api" else "1b4e28ba-2fa1-11d2-883f-0016d3cca427"
    second = "https://cdn.example/in2.png" if route == "api" else "6fa459ea-ee8a-3ca4-894e-db77e160355e"
    references = [second] if kind == "image" else []
    expected = 1 + len(references)
    kwargs = _chat_kwargs(kind)
    kwargs.pop("audio", None)
    kwargs.pop("seed", None)
    kwargs.pop("negative_prompt", None)
    result = _provider(kind, get).generate(
        PROMPT, image_url=first, reference_image_urls=references, **kwargs
    )
    assert result.get("success") is True, result

    if route == "api":
        model, billed = _assert_api_seam(capture)
        assert len(billed.get("image_urls") or [billed.get("image_url")]) == expected
    else:
        model, billed = _assert_cli_seam(capture)
        media = billed.get("--image") or billed.get("--start-image") or []
        media += billed.get("--image-references") or []
        assert len(media) == expected
    assert result.get("model") == model


@pytest.mark.parametrize("route", ROUTES)
def test_chat_audio_is_priced_and_submitted(route, tmp_path, monkeypatch, getter):
    _patch_saves(monkeypatch)
    capture = (_APICapture() if route == "api" else _CLICapture()).install(monkeypatch)
    data = _values(route, "pinned", "video", tmp_path)
    data["video_model"] = AUDIO_PINNED[route]
    get = getter(data)
    result = _provider("video", get).generate(
        PROMPT, aspect_ratio="16:9", resolution="720p", duration=5, audio=True
    )
    assert result.get("success") is True, result

    if route == "api":
        model, billed = _assert_api_seam(capture)
        assert billed.get("generate_audio") is True
    else:
        model, billed = _assert_cli_seam(capture)
        assert billed.get("--generate_audio") == ["true"]
    assert result.get("model") == model


@pytest.mark.skip(reason="the pane request body has no image_url / audio / seed fields")
def test_pane_cannot_send_references_or_audio():
    """Documented gap: reference count and audio are chat-surface fields only."""
