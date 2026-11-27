"""R2: final-review findings S3, N2, N3 and N5.

S3: the readiness probe must not renew a populated model cache (which kept
stale schemas alive) and doctor's cache age must stay the real age.
N2: the timeout path must bound the reap after ``killpg``, and a cancelled call
must still kill the process group.
N3: the timeout hint must not invite a second paid run.
N5: the presigned upload URL must not leak into the PUT error.
"""

from __future__ import annotations

import json
import subprocess

import pytest
import requests
from _bootstrap import PLUGIN
from fakes import FakeCompleted, FakeCtx, FakeResponse, FakeSession

cli_mod = PLUGIN.cli_runner
commands = PLUGIN.commands
discovery = PLUGIN.discovery
errors_mod = PLUGIN.errors

REAL_CLI = cli_mod.HiggsfieldCLI
REAL_CLI_READINESS = commands._cli_readiness

PROBED = [
    {"display_name": "GPT Image 2.5", "job_type": "gpt_image_2_5", "type": "image"},
    {"display_name": "Seedance 2.5", "job_type": "seedance_2_5", "type": "video"},
]
CACHED = [{"display_name": "Old Model", "job_type": "old_model", "type": "image"}]


# -- S3 helpers (same doubles as tests/test_fix_commands3.py) -----------------


class Recorder:
    """Captures each spawn and returns one scripted result."""

    def __init__(self, result: FakeCompleted) -> None:
        self.result = result
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        return self.result


@pytest.fixture
def cli_binary(tmp_path):
    path = tmp_path / "higgsfield"
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


@pytest.fixture
def probe(monkeypatch):
    """Put the real readiness probe back and route it to a scripted spawn."""
    monkeypatch.setattr(commands, "_cli_readiness", REAL_CLI_READINESS)

    def install(result: FakeCompleted) -> Recorder:
        recorder = Recorder(result)

        def factory(binary, **kwargs):
            return REAL_CLI(binary, runner=recorder, **kwargs)

        monkeypatch.setattr(cli_mod, "HiggsfieldCLI", factory)
        monkeypatch.setattr(commands, "HiggsfieldCLI", factory)
        return recorder

    return install


def ctx_for(binary: str):
    return FakeCtx({"auth_mode": "cli", "cli_path": binary})


def run(argv, ctx):
    return commands.dispatch(argv, ctx=ctx, get=ctx.get_config, interactive=False)


def flat(text: str) -> str:
    return " ".join(text.split())


def seed_cache(fetched_at: float = 1000.0) -> discovery.ModelCache:
    cache = discovery.ModelCache()
    assert cache.save(
        {
            "fetched_at": fetched_at,
            "cli_version": "0.9.0",
            "models": CACHED,
            "schemas": {"old_model": {"params": []}},
        }
    )
    return cache


# -- S3 ----------------------------------------------------------------------


def test_probe_does_not_renew_or_rewrite_a_populated_cache(probe, cli_binary):
    """A status/doctor probe must leave a populated cache exactly as it was.

    The current probe renews ``fetched_at`` every run, so a schema recorded by
    an older CLI never gets dropped by ``refresh()``; and doctor then reports a
    fresh cache that nobody refreshed.
    """
    cache = seed_cache()
    probe(FakeCompleted(0, json.dumps(PROBED)))
    ctx = ctx_for(cli_binary)

    run(["status"], ctx)
    doctor = flat(run(["doctor"], ctx))

    assert cache.models() == CACHED
    assert cache.fetched_at() == 1000.0
    assert cache.schema("old_model") == {"params": []}
    assert "past the 24 h TTL" in doctor


# -- N2 ----------------------------------------------------------------------


class HangingPipes:
    """A Popen whose group is killed, but whose pipes a ``setsid`` child holds."""

    def __init__(self, *args, **kwargs) -> None:
        self.pid = 999_999
        self.stdout = None
        self.stderr = None
        self.timeouts: list[float | None] = []
        self.waited: list[float | None] = []

    def communicate(self, timeout=None):
        self.timeouts.append(timeout)
        raise subprocess.TimeoutExpired("higgsfield", timeout)

    def wait(self, timeout=None):
        self.waited.append(timeout)
        return 0


def test_a_stuck_grandchild_cannot_hang_the_timeout_path(monkeypatch):
    fake = HangingPipes()
    monkeypatch.setattr(cli_mod.subprocess, "Popen", lambda *a, **k: fake)
    cli = cli_mod.HiggsfieldCLI("/usr/local/bin/higgsfield")

    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        cli._exec(["--version"], 10.0)

    assert caught.value.kind == "timeout"
    assert len(fake.timeouts) == 2
    assert fake.timeouts[1] is not None and fake.timeouts[1] <= 10
    assert fake.waited and fake.waited[-1] is not None


def test_a_cancelled_call_still_kills_the_process_group(monkeypatch):
    killed: list[object] = []
    monkeypatch.setattr(cli_mod, "_kill_process_group", lambda proc: killed.append(proc))

    class Interrupted(HangingPipes):
        def communicate(self, timeout=None):
            raise KeyboardInterrupt

    fake = Interrupted()
    monkeypatch.setattr(cli_mod.subprocess, "Popen", lambda *a, **k: fake)
    cli = cli_mod.HiggsfieldCLI("/usr/local/bin/higgsfield")

    with pytest.raises(KeyboardInterrupt):
        cli._exec(["--version"], 10.0)

    assert killed == [fake]


# -- N3 ----------------------------------------------------------------------


def test_the_timeout_hint_does_not_invite_a_second_run():
    def boom(*args, **kwargs):
        raise subprocess.TimeoutExpired("higgsfield", 5)

    cli = cli_mod.HiggsfieldCLI("/usr/local/bin/higgsfield", runner=boom)

    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        cli._exec(["--version"], 5.0)

    hint = (caught.value.hint or "").lower()
    assert "dashboard" in hint
    assert "bill" in hint
    assert "web app" not in hint


# -- N5 ----------------------------------------------------------------------


def make_api(session):
    return PLUGIN.api_client.HiggsfieldAPI(
        "kid:secret",
        session=session,
        sleep=lambda seconds: None,
        monotonic=lambda: 0.0,
        jitter=lambda: 0.0,
    )


def test_the_upload_put_error_does_not_leak_the_presigned_url():
    upload_url = "https://bucket.s3.amazonaws.com/ref.png?X-Amz-Signature=deadbeef"
    failure = requests.RequestException(
        f"PUT {upload_url} failed with kid:secret and X-Amz-Signature=deadbeef"
    )
    session = FakeSession(
        [
            FakeResponse(200, {"upload_url": upload_url, "public_url": "https://cdn/ref.png"}),
            failure,
        ]
    )

    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).upload_file(b"x", "ref.png", "image/png")

    message = caught.value.message
    assert "deadbeef" not in message
    assert "X-Amz-Signature" not in message
    assert "kid:secret" not in message
    assert "ref.png" in message
    assert "https://bucket.s3.amazonaws.com" in message
