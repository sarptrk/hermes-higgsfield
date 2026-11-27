"""CLI route: argv shaping, JSON parsing, login/timeout/binary failures."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from _bootstrap import PLUGIN
from fakes import FakeCompleted

cli_mod = PLUGIN.cli_runner
errors_mod = PLUGIN.errors
catalog = PLUGIN.catalog

BINARY = "/usr/local/bin/higgsfield"
#: 1x1 transparent PNG: a real file for the reference flags.
PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05"
    b"\xfe\x02\xfe\xa7\x86\xa7\x13\x00\x00\x00\x00IEND\xaeB`\x82"
)


class Recorder:
    """Captures each spawn and returns a scripted result."""

    def __init__(self, result: FakeCompleted, on_call=None) -> None:
        self.result = result
        self.calls: list[tuple[list[str], dict]] = []
        self.on_call = on_call

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if self.on_call:
            self.on_call(argv)
        return self.result


def make_cli(recorder, **kwargs):
    return cli_mod.HiggsfieldCLI(BINARY, runner=recorder, **kwargs)


def image_spec(model_id="gpt_image_2_5"):
    return catalog.CLI_IMAGE_MODELS[model_id]


def video_spec(model_id="seedance_2_5"):
    return catalog.CLI_VIDEO_MODELS[model_id]


def test_image_argv_is_complete_and_telemetry_is_off():
    payload = {"id": "job-1", "status": "completed", "images": [{"url": "https://cdn/1.png"}]}
    recorder = Recorder(FakeCompleted(0, json.dumps(payload)))
    cli = make_cli(recorder, timeout_s=600)
    job = cli.generate(
        image_spec(),
        prompt="a cat",
        aspect_ratio="16:9",
        resolution="2k",
        params={"quality": "high"},
    )
    argv, kwargs = recorder.calls[0]
    assert argv[:5] == [BINARY, "generate", "create", "gpt_image_2_5", "--prompt"]
    assert "a cat" in argv
    assert argv[argv.index("--aspect_ratio") + 1] == "16:9"
    assert argv[argv.index("--resolution") + 1] == "2k"
    assert argv[argv.index("--quality") + 1] == "high"
    assert argv[-4:] == ["--wait", "--wait-timeout", "600s", "--json"]
    assert kwargs["env"]["HIGGSFIELD_DISABLE_TELEMETRY"] == "1"
    # A third-party binary must not inherit any Hermes secret.
    assert not [key for key in kwargs["env"] if key.endswith(("_KEY", "_TOKEN", "_SECRET"))]
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["timeout"] == 630.0
    assert kwargs["check"] is False
    assert job["images"][0]["url"] == "https://cdn/1.png"


def test_video_argv_uses_start_image_and_sound(tmp_path):
    start = tmp_path / "start.png"
    start.write_bytes(PNG)
    payload = {"status": "completed", "video": {"url": "https://cdn/1.mp4"}}
    recorder = Recorder(FakeCompleted(0, json.dumps(payload)))
    make_cli(recorder).generate(
        video_spec("kling3_0"),
        prompt="a wave",
        aspect_ratio="9:16",
        duration=10,
        image_url=str(start),
        audio=True,
    )
    argv = recorder.calls[0][0]
    assert argv[argv.index("--start-image") + 1] == str(start)
    assert argv[argv.index("--duration") + 1] == "10"
    assert argv[argv.index("--sound") + 1] == "on"


def test_banner_before_json_is_tolerated():
    stdout = 'cue: submitting\n{"status": "completed", "results": [{"url": "https://cdn/a.png"}]}'
    recorder = Recorder(FakeCompleted(0, stdout))
    job = make_cli(recorder).generate(image_spec(), prompt="x", aspect_ratio="1:1")
    assert job["results"][0]["url"] == "https://cdn/a.png"


def test_nested_job_object_is_unwrapped():
    payload = {"job": {"id": "j1", "status": "completed", "video": {"url": "https://v/1.mp4"}}}
    recorder = Recorder(FakeCompleted(0, json.dumps(payload)))
    job = make_cli(recorder).generate(video_spec(), prompt="x", aspect_ratio="16:9")
    assert job["id"] == "j1"
    assert job["video"]["url"] == "https://v/1.mp4"


def test_unparseable_output_is_invalid_response():
    recorder = Recorder(FakeCompleted(0, "all done!"))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_cli(recorder).generate(image_spec(), prompt="x", aspect_ratio="1:1")
    assert caught.value.kind == "invalid_response"


@pytest.mark.parametrize(
    "stdout,stderr",
    [
        ("Not authenticated.", ""),
        ("", "Session expired."),
        ("", "Error: higgsfield: request failed (no response received)\nHint: Run: hf auth login"),
    ],
)
def test_not_logged_in_maps_to_auth_required(stdout, stderr):
    recorder = Recorder(FakeCompleted(2, stdout, stderr))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_cli(recorder).generate(image_spec(), prompt="x", aspect_ratio="1:1")
    assert caught.value.kind == "auth_required"
    assert "higgsfield auth login" in caught.value.hint


def test_a_missing_workspace_is_its_own_kind():
    recorder = Recorder(FakeCompleted(4, "", "Error: No workspace selected."))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_cli(recorder).generate(image_spec(), prompt="x", aspect_ratio="1:1")
    assert caught.value.kind == "workspace_missing"
    assert "higgsfield workspace set" in caught.value.hint


# What the real 1.2.2 binary prints with no login at all (verified offline).
NEVER_LOGGED_IN = "Error: No workspace selected.\nHint: Run: hf workspace set <workspace_id>\n"


def test_workspace_missing_names_both_the_login_and_the_workspace_step():
    recorder = Recorder(FakeCompleted(4, "", NEVER_LOGGED_IN))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_cli(recorder).generate(image_spec(), prompt="x", aspect_ratio="1:1")
    err = caught.value
    assert err.kind == "workspace_missing"
    assert err.message == "Error: No workspace selected."
    for step in (
        "higgsfield auth login",
        "higgsfield workspace list",
        "higgsfield workspace set <id>",
        "SSH-tunnel",
    ):
        assert step in err.hint
    # Login comes before the workspace steps.
    assert err.hint.index("auth login") < err.hint.index("workspace list")


def test_the_cli_is_told_where_its_own_config_lives(monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", "/home/u/.cfg")
    monkeypatch.setenv("HIGGSFIELD_WORKSPACE_ID", "ws-1")
    monkeypatch.setenv("HIGGSFIELD_API_KEY", "key:secret")
    env = cli_mod.HiggsfieldCLI._env()
    assert env["XDG_CONFIG_HOME"] == "/home/u/.cfg"
    assert env["HIGGSFIELD_WORKSPACE_ID"] == "ws-1"
    assert "HIGGSFIELD_API_KEY" not in env


def test_a_credential_path_never_reaches_the_cli():
    recorder = Recorder(FakeCompleted(0, "{}"))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_cli(recorder).generate(
            image_spec(), prompt="x", aspect_ratio="1:1", image_url="~/.hermes/.env"
        )
    assert caught.value.kind == "invalid_input"
    assert recorder.calls == []


def test_queue_full_and_balance_are_mapped():
    queue = Recorder(FakeCompleted(1, "", "Error: account_queue_full"))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_cli(queue).generate(image_spec(), prompt="x", aspect_ratio="1:1")
    assert caught.value.kind == "account_queue_full"

    balance = Recorder(FakeCompleted(1, "", "Error: insufficient balance"))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_cli(balance).generate(image_spec(), prompt="x", aspect_ratio="1:1")
    assert caught.value.kind == "insufficient_balance"


def test_a_trial_account_is_told_cli_generation_needs_a_paid_plan():
    # Verbatim from CLI 1.2.2 on a Higgsfield free-trial account, 2026-11-27:
    # `generate cost` works, `generate create` is refused before any charge.
    stderr = 'Error: {"error_type":"only_mcp_usage_on_trial_is_available"}'
    recorder = Recorder(FakeCompleted(1, "", stderr))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_cli(recorder).generate(image_spec(), prompt="x", aspect_ratio="1:1")
    assert caught.value.kind == "plan_required"
    assert "trial" in caught.value.message.lower()
    assert "auth_mode" in caught.value.hint


def test_other_nonzero_exit_is_an_api_error_with_detail():
    recorder = Recorder(FakeCompleted(1, "", "Error: aspect ratio 7:3 is not supported"))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_cli(recorder).generate(image_spec(), prompt="x", aspect_ratio="7:3")
    assert caught.value.kind == "api_error"
    assert "7:3" in caught.value.message


def test_subprocess_timeout_becomes_timeout():
    def boom(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))

    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_cli(boom, timeout_s=60).generate(image_spec(), prompt="x", aspect_ratio="1:1")
    assert caught.value.kind == "timeout"


def test_missing_binary_is_missing_dependency():
    def boom(argv, **kwargs):
        raise FileNotFoundError("higgsfield")

    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_cli(boom).generate(image_spec(), prompt="x", aspect_ratio="1:1")
    assert caught.value.kind == "missing_dependency"
    assert "npm install -g @higgsfield/cli" in caught.value.hint


def test_data_uri_is_staged_as_a_file_and_cleaned_up(tmp_path):
    import base64

    seen: list[str] = []

    def inspect(argv):
        for index, part in enumerate(argv):
            if part == "--image":
                path = Path(argv[index + 1])
                seen.append(str(path))
                assert path.is_file()
                assert path.read_bytes() == b"png-bytes"

    recorder = Recorder(FakeCompleted(0, '{"status": "completed"}'), on_call=inspect)
    cli = make_cli(recorder, temp_dir=str(tmp_path))
    encoded = base64.b64encode(b"png-bytes").decode()
    cli.generate(
        image_spec(), prompt="x", aspect_ratio="1:1", image_url=f"data:image/png;base64,{encoded}"
    )
    assert seen and not Path(seen[0]).exists()


def test_readiness_probe():
    ok = Recorder(FakeCompleted(0, "[]"))
    assert make_cli(ok).readiness().state == "ready"
    never = Recorder(FakeCompleted(4, "", NEVER_LOGGED_IN))
    result = make_cli(never).readiness()
    assert result.state == "not_ready"
    assert "higgsfield auth login" in result.detail
    assert "higgsfield workspace set <id>" in result.detail
    expired = Recorder(FakeCompleted(2, "", "Error: Not authenticated.\nHint: Run: hf auth login"))
    assert make_cli(expired).readiness().state == "not_ready"
    unknown = Recorder(FakeCompleted(1, "", "network unreachable"))
    result = make_cli(unknown).readiness()
    assert (result.state, result.detail) == ("unknown", "network unreachable")
    # The probe is `model list`, which is free: never a `generate`.
    assert never.calls[0][0][1:] == ["model", "list", "--json"]


def test_params_are_skipped_when_they_collide_with_first_class_flags():
    recorder = Recorder(FakeCompleted(0, '{"status": "completed"}'))
    make_cli(recorder).generate(
        image_spec(),
        prompt="x",
        aspect_ratio="1:1",
        resolution="1k",
        params={"resolution": "4k", "prompt": "ignored", "quality": "high"},
    )
    argv = recorder.calls[0][0]
    assert argv.count("--resolution") == 1
    assert argv[argv.index("--resolution") + 1] == "1k"
    assert "ignored" not in argv


def test_real_looking_secrets_in_the_environment_never_reach_the_child(monkeypatch):
    """Every spawn, not just _env(): a real-shaped key in os.environ stays here."""
    secrets = {
        "HIGGSFIELD_API_KEY": "3f2a9c1e5b7d4e8a:9c0f1a2b3c4d5e6f7a8b9c0d1e2f3a4b",
        "OPENAI_API_KEY": "sk-proj-Ab12Cd34Ef56Gh78Ij90Kl12Mn34Op56",
        "ANTHROPIC_API_KEY": "sk-ant-api03-Zz9Yy8Xx7Ww6Vv5Uu4",
        "FAL_KEY": "fal-0123456789abcdef",
        "GITHUB_TOKEN": "ghp_0123456789abcdefghijklmnopqrstuv",
        "AWS_SECRET_ACCESS_KEY": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    }
    for name, value in secrets.items():
        monkeypatch.setenv(name, value)
    network = {
        "HTTPS_PROXY": "http://proxy.corp:3128",
        "no_proxy": "localhost,127.0.0.1",
        "SSL_CERT_FILE": "/etc/ssl/corp-ca.pem",
        "HIGGSFIELD_CONFIG_PATH": "/home/u/.cfg/higgsfield/config.json",
    }
    for name, value in network.items():
        monkeypatch.setenv(name, value)
    recorder = Recorder(FakeCompleted(0, json.dumps({"status": "completed"})))
    cli = make_cli(recorder)
    cli.generate(image_spec(), prompt="x", aspect_ratio="1:1")
    cli.readiness()
    assert len(recorder.calls) == 2
    for _argv, kwargs in recorder.calls:
        env = kwargs["env"]
        assert not set(secrets) & set(env)
        assert not any(value in " ".join(env.values()) for value in secrets.values())
        for name, value in network.items():
            assert env[name] == value
        assert env["HIGGSFIELD_NO_UPDATE_CHECK"] == "1"
        assert env["HIGGSFIELD_DISABLE_TELEMETRY"] == "1"
