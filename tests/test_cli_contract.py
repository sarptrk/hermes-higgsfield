"""The plugin's argv against the real `higgsfield` binary, with no login and no spend.

Every run gets a throwaway ``HOME``/``XDG_CONFIG_HOME`` (and the CLI's own
config/credentials/API-URL overrides) inside ``tmp_path``, and an environment
built from scratch: no inherited ``HIGGSFIELD_*`` variable, so no token, no
workspace id and no way to reach the real API. The CLI therefore always stops
at its workspace/auth wall. The test asserts the plugin's argv gets *past*
flag parsing and stops exactly there, never at "unknown flag", "Invalid
--wait-timeout" or a usage error.

Skipped when the binary is not on PATH. It cannot spend: nothing here can be
logged in, and ``test_the_sandbox_has_no_login`` fails the run before any
``generate`` if the sandbox ever were.
"""

from __future__ import annotations

import base64
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from _bootstrap import PLUGIN
from test_cli_runner import PNG

BINARY = shutil.which("higgsfield")
pytestmark = pytest.mark.skipif(BINARY is None, reason="higgsfield CLI is not on PATH")

cli_mod = PLUGIN.cli_runner
catalog = PLUGIN.catalog
errors_mod = PLUGIN.errors

#: What the CLI says when it has accepted the argv and wants a login/workspace.
WALL_MARKERS = ("no workspace selected", "not authenticated")
#: What it says when the argv itself is wrong.
PARSE_FAILURES = (
    "unknown flag",
    "unknown command",
    "invalid --wait-timeout",
    "invalid --wait-interval",
    "needs a value",
    "too many positional",
    "usage:",
    "do not combine",
    "accepts only",
)


def sandbox_env(home: Path) -> dict[str, str]:
    """An environment with nothing in it that could authenticate or reach the API."""
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "APPDATA": str(home),
        "TMPDIR": str(home),
        "HIGGSFIELD_CONFIG_PATH": str(home / "config.json"),
        "HIGGSFIELD_CREDENTIALS_PATH": str(home / "credentials.json"),
        # Nothing listens on the discard port: even a stray credential could not be used.
        "HIGGSFIELD_API_URL": "http://127.0.0.1:9",
        "HIGGSFIELD_APP_URL": "http://127.0.0.1:9",
        "HIGGSFIELD_DISABLE_TELEMETRY": "1",
        "NO_COLOR": "1",
    }


def verdict(text: str) -> str:
    """``wall`` when the CLI stopped at login/workspace, else the parse failure seen."""
    lowered = text.lower()
    for marker in PARSE_FAILURES:
        if marker in lowered:
            return f"parse failure: {marker!r} in {text.strip()[:200]!r}"
    if any(marker in lowered for marker in WALL_MARKERS):
        return "wall"
    return f"unrecognised output: {text.strip()[:200]!r}"


class Sandbox:
    """Runs the real binary and records every argv and raw result."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.runs: list[tuple[list[str], subprocess.CompletedProcess]] = []

    def raw(self, *args: str) -> subprocess.CompletedProcess:
        return self.run([BINARY, *args], capture_output=True, text=True)

    def run(self, argv: list[str], **kwargs) -> subprocess.CompletedProcess:
        """Runner handed to the plugin: whatever env it built is replaced."""
        env = sandbox_env(self.home)
        assert env["HOME"].startswith(str(self.home)), "sandbox HOME escaped"
        kwargs.pop("env", None)
        kwargs.pop("cwd", None)
        kwargs.pop("timeout", None)
        done = subprocess.run(argv, env=env, cwd=self.home, timeout=60, **kwargs)
        self.runs.append((argv, done))
        return done

    def cli(self):
        return cli_mod.HiggsfieldCLI(BINARY, runner=self.run, temp_dir=str(self.home))

    def last_text(self) -> str:
        done = self.runs[-1][1]
        return f"{done.stdout}\n{done.stderr}"


@pytest.fixture
def sandbox(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    return Sandbox(home)


@pytest.fixture
def pngs(tmp_path):
    paths = []
    for index in range(3):
        path = tmp_path / f"ref{index}.png"
        path.write_bytes(PNG)
        paths.append(str(path))
    return paths


def generate_hits_the_wall(sandbox, spec, **kwargs):
    kwargs.setdefault("prompt", "contract test, never sent")
    kwargs.setdefault("aspect_ratio", "16:9")
    kwargs.setdefault("params", dict(spec.params))
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        sandbox.cli().generate(spec, **kwargs)
    argv, done = sandbox.runs[-1]
    assert argv[1:4] == ["generate", "create", spec.id]
    assert verdict(sandbox.last_text()) == "wall", f"argv: {argv}"
    assert caught.value.kind == "workspace_missing", sandbox.last_text()
    assert done.returncode != 0
    return argv


def test_the_sandbox_has_no_login(sandbox):
    """Guard: fails before any `generate` if a login or workspace could exist here."""
    done = sandbox.raw("workspace", "status")
    assert "no workspace selected" in done.stdout.lower(), done.stdout + done.stderr
    done = sandbox.raw("model", "list", "--json")
    assert verdict(f"{done.stdout}\n{done.stderr}") == "wall"
    assert list(sandbox.home.iterdir()) == []  # nothing was written: no session exists


def test_the_classifier_catches_a_bad_argv(sandbox):
    """Controls: the same check must fail for argv the CLI really rejects."""
    bare = sandbox.raw(
        "generate", "create", "nano_banana_2", "--prompt", "x", "--wait", "--wait-timeout", "600"
    )
    assert verdict(f"{bare.stdout}\n{bare.stderr}").startswith("parse failure: 'invalid --wait-timeout'")
    missing = sandbox.raw("generate", "create", "nano_banana_2", "--prompt", "x", "--start-image")
    assert verdict(f"{missing.stdout}\n{missing.stderr}").startswith("parse failure: 'needs a value'")
    unknown = sandbox.raw("--bogus")
    assert verdict(f"{unknown.stdout}\n{unknown.stderr}").startswith("parse failure: 'unknown flag'")


def test_image_text_to_image(sandbox):
    argv = generate_hits_the_wall(sandbox, catalog.CLI_IMAGE_MODELS["gpt_image_2_5"], resolution="2k")
    assert "--image" not in argv


def test_image_with_a_local_reference_png(sandbox, pngs):
    spec = catalog.CLI_IMAGE_MODELS["nano_banana_2"]
    argv = generate_hits_the_wall(sandbox, spec, image_url=pngs[0])
    assert argv[argv.index("--image") + 1] == pngs[0]


def test_image_with_several_references(sandbox, pngs):
    spec = catalog.CLI_IMAGE_MODELS["nano_banana_2"]
    argv = generate_hits_the_wall(
        sandbox, spec, image_url=pngs[0], reference_image_urls=pngs[1:]
    )
    assert [argv[i + 1] for i, part in enumerate(argv) if part == "--image"] == pngs


def test_video_text_to_video(sandbox):
    argv = generate_hits_the_wall(
        sandbox,
        catalog.CLI_VIDEO_MODELS["seedance_2_5"],
        resolution="720p",
        duration=5,
        audio=False,
    )
    assert "--start-image" not in argv


def test_video_image_to_video_with_a_start_image(sandbox, pngs):
    spec = catalog.CLI_VIDEO_MODELS["kling3_0"]
    argv = generate_hits_the_wall(
        sandbox, spec, aspect_ratio="9:16", duration=5, audio=True, image_url=pngs[0]
    )
    assert argv[argv.index("--start-image") + 1] == pngs[0]


def test_video_with_a_start_image_and_extra_references(sandbox, pngs):
    spec = catalog.CLI_VIDEO_MODELS["seedance_2_0"]
    argv = generate_hits_the_wall(
        sandbox, spec, image_url=pngs[0], reference_image_urls=pngs[1:], duration=4
    )
    assert argv.count("--start-image") == 1
    assert argv.count("--image-references") == 2


def test_inline_data_uri_reference(sandbox):
    uri = "data:image/png;base64," + base64.b64encode(PNG).decode()
    spec = catalog.CLI_VIDEO_MODELS["kling3_0"]
    generate_hits_the_wall(sandbox, spec, image_url=uri)


def test_a_prompt_starting_with_dashes_is_taken_as_the_prompt(sandbox):
    spec = catalog.CLI_IMAGE_MODELS["nano_banana_2"]
    generate_hits_the_wall(sandbox, spec, prompt="--wait-timeout 600")


@pytest.mark.parametrize(
    "spec",
    [*catalog.CLI_IMAGE_MODELS.values(), *catalog.CLI_VIDEO_MODELS.values()],
    ids=lambda spec: spec.id,
)
def test_every_catalog_model_gets_a_parseable_argv(sandbox, spec):
    """Flag *shapes* only: whether a model accepts a param needs `model get` (a login)."""
    kwargs = {"duration": 5, "audio": True} if spec.kind == "video" else {}
    generate_hits_the_wall(sandbox, spec, **kwargs)


def test_the_readiness_probe_reports_not_ready_without_a_login(sandbox):
    result = sandbox.cli().readiness()
    assert result.state == "not_ready"
    assert "higgsfield auth login" in result.detail
    assert "higgsfield workspace set <id>" in result.detail
    assert sandbox.runs[-1][0][1:] == ["model", "list", "--json"]


def test_the_real_no_login_text_maps_to_the_two_step_hint(sandbox):
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        sandbox.cli().generate(
            catalog.CLI_IMAGE_MODELS["nano_banana_2"], prompt="x", aspect_ratio="1:1"
        )
    err = caught.value
    assert err.kind == "workspace_missing"
    assert err.message == "Error: No workspace selected."
    assert "higgsfield auth login" in err.hint
    assert "higgsfield workspace list" in err.hint
