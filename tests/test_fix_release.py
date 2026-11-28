"""Release 0.3.0 review fixes: redirects (F7), price parsing (F3), reserved
model_params (F4), CLI download redaction (F5), live-smoke caps (F6), auto cap
reasons (M1)."""

from __future__ import annotations

import http.server
import json
import threading

import pytest
import requests
from _bootstrap import PLUGIN
from fakes import FakeCompleted, FakeResponse
from test_cli_credits import make_cli, run_generate
from test_providers import api_settings, patch_api

api_mod = PLUGIN.api_client
cli_mod = PLUGIN.cli_runner
errors_mod = PLUGIN.errors
providers = PLUGIN.providers


# -- F7: the API client never follows a redirect -------------------------------


class _RedirectServer:
    """A local HTTP server: every path but ``/landed`` answers ``status`` → ``/landed``."""

    def __init__(self, status: int) -> None:
        hits: list[str] = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def _answer(self) -> None:
                hits.append(f"{self.command} {self.path}")
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                if self.path == "/landed":
                    body = b'{"request_id": "r1", "status": "completed", "usd": 0.01}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                else:
                    body = b"{}"
                    self.send_response(status)
                    self.send_header("Location", "/landed")
                    self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = _answer

            def log_message(self, *args) -> None:  # keep pytest output clean
                pass

        self.hits = hits
        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> _RedirectServer:
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.server.shutdown()
        self.server.server_close()


def _api(base_url: str):
    return api_mod.HiggsfieldAPI(
        "kid:secret", base_url=base_url, session=requests.Session(), sleep=lambda s: None
    )


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_a_redirect_on_a_read_is_an_api_error_and_is_not_followed(status):
    with _RedirectServer(status) as server:
        api = _api(server.url)
        with pytest.raises(errors_mod.HiggsfieldError) as caught:
            api.poll("requests/r1/status", timeout_s=5, kind="image")
    assert caught.value.kind == "api_error"
    assert f"HTTP {status}" in str(caught.value)
    assert "GET /landed" not in server.hits
    assert server.hits == ["GET /requests/r1/status"]


@pytest.mark.parametrize("status", [302, 307])
def test_a_redirect_on_submit_is_not_followed_and_points_at_the_dashboard(status):
    with _RedirectServer(status) as server:
        api = _api(server.url)
        with pytest.raises(errors_mod.HiggsfieldError) as caught:
            api.submit("higgsfield-ai/soul/standard", {"prompt": "x"})
    assert f"HTTP {status}" in str(caught.value)
    assert "dashboard" in str(caught.value)
    assert server.hits == ["POST /higgsfield-ai/soul/standard"]


# -- F3: a malformed price is a refusal under a cap, never "fits" ---------------

MALFORMED_CREDITS = {
    "nan": '{"credits": NaN}',
    "negative": '{"credits": -5}',
    "minus_infinity": '{"credits": -Infinity}',
    "two_figures_in_a_list": '[{"credits": 1}, {"credits": 99}]',
    "list_value": '{"credits": [1, 99]}',
    "boolean_value": '{"credits": true, "total_credits": 1}',
    "dict_value": '{"credits": {"amount": 1}}',
}


@pytest.mark.parametrize("answer", list(MALFORMED_CREDITS.values()), ids=list(MALFORMED_CREDITS))
def test_a_malformed_credit_figure_is_refused_under_a_cap(answer):
    cli, scripted = make_cli(FakeCompleted(0, answer), FakeCompleted(0, json.dumps({"status": "completed"})))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        run_generate(cli, max_credits=10)
    assert caught.value.kind == "cost_limit"
    assert scripted.creates() == []


def test_a_single_credit_figure_in_a_list_still_prices():
    assert cli_mod._credits('[{"credits": 4}]') == 4.0
    assert cli_mod._credits('{"data": {"credits": 0}}') == 0.0


MALFORMED_USD = {
    "negative_string": {"usd": "-1"},
    "negative_number": {"usd": -0.5},
    "nan_string": {"usd": "nan"},
    "infinity": {"usd": "inf"},
    "list_value": {"usd": [0.01, 9]},
    "boolean_value": {"usd": True, "price": 0.01},
    "list_then_cheap": {"usd": [9], "price": "0.01"},
}


@pytest.mark.parametrize("body", list(MALFORMED_USD.values()), ids=list(MALFORMED_USD))
def test_a_malformed_usd_estimate_is_refused_under_a_cap(monkeypatch, getter, body):
    session = patch_api(
        monkeypatch,
        [
            FakeResponse(200, body),
            FakeResponse(200, {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}),
            FakeResponse(200, {"status": "completed", "images": ["https://cdn/o.png"]}),
        ],
    )
    provider = providers.HiggsfieldImageProvider(api_settings(getter, max_cost_usd=0.25))
    result = provider.generate("x")
    assert result["success"] is False
    assert result["error_type"] == "cost_limit"
    assert len(session.calls) == 1  # the estimate only; nothing was submitted


def test_a_plain_usd_estimate_still_prices():
    assert api_mod.cost_of({"usd": "0.094"}) == pytest.approx(0.094)
    assert api_mod.cost_of({"estimate": {"usd": 0}}) == 0.0


# -- F4: model_params never duplicates a flag the runner owns ----------------

WAIT_PAIRS = (
    "--wait",
    "--wait-timeout",
    "--wait-interval",
    "--json",
)


@pytest.mark.parametrize("flag", WAIT_PAIRS)
def test_a_reserved_model_params_key_is_refused_at_settings_parse(flag, getter):
    settings = PLUGIN.settings.Settings.load(
        getter(
            {
                "auth_mode": "cli",
                "model_params": {"gpt_image_2_5": {flag.lstrip("-"): "x"}},
            }
        ),
        use_secret_scope=False,
    )
    assert flag in settings.model_params_error
    assert "the plugin builds" in settings.model_params_error
    assert "gpt_image_2_5" in settings.model_params_error


def test_an_ordinary_model_params_key_is_still_allowed(getter):
    settings = PLUGIN.settings.Settings.load(
        getter(
            {
                "auth_mode": "cli",
                "model_params": {"gpt_image_2_5": {"quality": "high", "mode": "pro"}},
            }
        ),
        use_secret_scope=False,
    )
    assert settings.model_params_error == ""
    assert settings.model_params["gpt_image_2_5"]["quality"] == "high"


def test_a_reserved_model_params_entry_refuses_before_any_spawn(getter, monkeypatch):
    values = {
        "auth_mode": "cli",
        "model_params": {"gpt_image_2_5": {"wait": "1h"}},
    }

    def no_spawn(*args, **kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("a spawn was attempted")

    monkeypatch.setattr(cli_mod.subprocess, "run", no_spawn)
    provider = providers.HiggsfieldImageProvider(getter(values))
    result = provider.generate("x")
    assert result["success"] is False
    assert result["error_type"] == "invalid_input"
    assert "--wait" in result["error"]


def test_a_wait_flag_as_a_model_param_value_keeps_cost_equal_to_generate(getter):
    """F4: a VALUE named like a flag must not be mistaken for the waiting tail."""
    settings = PLUGIN.settings.Settings.load(
        getter({"auth_mode": "cli", "model_params": {"gpt_image_2_5": {"style": "--wait-timeout"}}}),
        use_secret_scope=False,
    )
    spec = settings.models("image")["gpt_image_2_5"]
    cli = cli_mod.HiggsfieldCLI(binary="/bin/true", timeout_s=600)
    argv = cli.generate_argv(
        spec,
        staging=cli_mod._Staging(None),
        prompt="p",
        aspect_ratio="1:1",
        params=settings.model_params["gpt_image_2_5"],
    )
    cost = cli_mod._cost_argv(argv)
    # Element for element: the cost argv is the generate argv with only the
    # trailing wait block replaced by the JSON switch.
    assert cost == [argv[0], "cost", *argv[2:-4], "--json"]
    assert "--style" in cost and "--wait-timeout" in cost
    assert cost.index("--style") < cost.index("--wait-timeout")


# -- F5: the CLI download error never quotes a signed query ------------------


def test_the_cli_download_error_redacts_a_signed_url(monkeypatch, tmp_path):
    secret = "https://cdn.example.com/ref.png?X-Amz-Signature=TOP-SECRET&X-Amz-Credential=abc"

    def refuse(*args, **kwargs):
        raise ValueError(f"HTTP 403 for {secret}")

    monkeypatch.setattr("agent.image_gen_provider.save_url_image", refuse)
    staging = cli_mod._Staging(str(tmp_path))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        staging.materialise(secret, 0)
    message = caught.value.message
    assert "TOP-SECRET" not in message
    assert "X-Amz" not in message and "?" not in message
    assert "https://cdn.example.com" in message
    assert "ValueError" in message


# -- F6: live_smoke's default CLI credit cap and shared argv helper ----------


def test_live_smoke_defaults_a_cli_credit_cap():
    from test_live_smoke import load_script

    args = load_script().build_parser().parse_args(["--route", "cli"])
    assert args.max_credits == 2.0
    assert "default 2" in load_script().build_parser().format_help()


def test_live_smoke_strips_the_wait_tail_with_the_runner_helper(monkeypatch):
    from test_live_smoke import load_script

    smoke = load_script()
    calls = []

    def fake_exec(self, args, timeout):
        calls.append(list(args))
        if list(args)[:2] == ["generate", "cost"]:
            return 0, '{"credits": 1}', ""
        return 0, '{"request_id": "r1"}', ""

    monkeypatch.setattr(cli_mod.HiggsfieldCLI, "_exec", fake_exec)
    smoke.install_cli_hooks(
        PLUGIN,
        smoke.Recorder(),
        dry=False,
        max_credits=2,
        no_cost_probe=False,
        estimate_only=False,
    )
    argv = [
        "generate", "create", "gpt_image_2_5", "--prompt", "p",
        "--style", "--wait-timeout", "extra",
        "--wait", "--wait-timeout", "600s", "--json",
    ]
    class Dummy:
        binary = "higgsfield"

    cli_mod.HiggsfieldCLI._exec(Dummy(), argv, 600)
    assert calls[0] == [
        "generate", "cost", "gpt_image_2_5", "--prompt", "p",
        "--style", "--wait-timeout", "extra", "--json",
    ]
    assert calls[1] == argv


# -- M1: a cap drops and keeps walking, and says what it skipped -------------

auto_mod = PLUGIN.auto
catalog_mod = PLUGIN.catalog


def test_a_cap_pick_names_every_skipped_model_and_its_price():
    choice = auto_mod.choose(
        catalog_mod.IMAGE, None, catalog_mod.API_IMAGE_MODELS, cap_usd=0.1
    )
    assert choice.model_id
    assert choice.refused_kind == ""
    assert "skipped over your $0.10 cap" in choice.reason
    assert "recraft/v4.1/pro/text-to-image ($0.21)" in choice.reason
    assert choice.model_id != "recraft/v4.1/pro/text-to-image"


def test_a_credit_cap_pick_names_skipped_models_in_credits():
    choice = auto_mod.choose(
        catalog_mod.IMAGE, None, catalog_mod.CLI_IMAGE_MODELS, cap_credits=1.0
    )
    assert choice.model_id
    assert "skipped over your 1-credit cap" in choice.reason
    assert "credits" in choice.reason


def test_auto_explain_prints_the_same_skipped_models():
    from test_auto_commands import explain

    text = explain("image", max_cost_usd=0.1)
    assert "skipped over your $0.10 cap" in text
    assert "recraft/v4.1/pro/text-to-image ($0.21)" in text


@pytest.mark.parametrize("raw", ["", "   ", "not documented", " NOT DOCUMENTED "])
def test_a_spelled_out_absent_price_is_parsed_as_missing(raw):
    import dataclasses

    spec = dataclasses.replace(
        catalog_mod.API_IMAGE_MODELS["alibaba/qwen-image-3/edit"], price=raw
    )
    price = auto_mod.price_of(spec)
    assert price.value is None
    assert price.text == "no documented price"


def test_a_spelled_out_absent_price_is_never_treated_as_free():
    import dataclasses

    spec = dataclasses.replace(
        catalog_mod.API_IMAGE_MODELS["alibaba/qwen-image-3/edit"],
        price="Not Documented",
    )
    choice = auto_mod.choose(
        catalog_mod.IMAGE,
        auto_mod.Requirements(needs_reference=True),
        {spec.id: spec},
        cap_usd=0.5,
    )
    assert choice.model_id == ""
    assert choice.refused_kind == "cost_limit"
    assert "not documented" in choice.refused


# -- D5: the pixverse skip reason counts every live failure ------------------


def test_the_pixverse_skip_reason_records_three_live_failures():
    reason = auto_mod.AUTO_SKIP["pixverse/v6/image-to-video"]
    assert "three times" in reason
    assert "2026-11-27" in reason and "2026-11-28" in reason
    assert "generate_audio off" in reason
    assert "twice" not in reason


# -- D2: the backend header names every network/subprocess call it makes -----


def test_the_plugin_api_header_does_not_claim_no_network_or_subprocess():
    from test_plugin_api import _load_api

    doc = _load_api().__doc__ or ""
    assert "No network, no subprocess" not in doc
    assert "model list --json" in doc
    assert "generate cost" in doc
    assert "generation state" in doc

