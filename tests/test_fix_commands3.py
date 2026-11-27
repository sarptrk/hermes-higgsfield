"""C15: the readiness probe keeps the ``model list`` it already paid for.

``status`` and ``doctor`` both probe the CLI with ``model list --json``; that is
the same free call ``models --refresh`` makes. The probe's answer is written into
the model cache, so doctor's cache line stops saying "empty" and no second spawn
is needed. A failed or unparsable probe must leave an existing cache alone.

``no_real_cli_probe`` (autouse in ``conftest.py``) replaces
``commands._cli_readiness``; the module-level capture below is the real one and
each test puts it back.
"""

from __future__ import annotations

import json

import pytest
from _bootstrap import PLUGIN
from fakes import FakeCompleted, FakeCtx

cli_mod = PLUGIN.cli_runner
commands = PLUGIN.commands
discovery = PLUGIN.discovery

REAL_CLI = cli_mod.HiggsfieldCLI
REAL_CLI_READINESS = commands._cli_readiness

PROBED = [
    {"display_name": "GPT Image 2.5", "job_type": "gpt_image_2_5", "type": "image"},
    {"display_name": "Seedance 2.5", "job_type": "seedance_2_5", "type": "video"},
]
CACHED = [{"display_name": "Old Model", "job_type": "old_model", "type": "image"}]


class Recorder:
    """Captures each spawn and returns one scripted result."""

    def __init__(self, result: FakeCompleted) -> None:
        self.result = result
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        return self.result


def model_list_calls(recorder: Recorder) -> list[tuple[list[str], dict]]:
    return [call for call in recorder.calls if call[0][1:] == ["model", "list", "--json"]]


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


# -- 1: a successful probe fills the cache and doctor stops saying "empty" ----


def test_a_ready_probe_fills_the_model_cache(probe, cli_binary):
    probe(FakeCompleted(0, json.dumps(PROBED)))
    ctx = ctx_for(cli_binary)

    run(["status"], ctx)
    assert discovery.ModelCache().models() == PROBED

    doctor = flat(run(["doctor"], ctx))
    assert "Model cache: empty" not in doctor
    assert "Model cache: 2 models" in doctor


# -- 2: filling the cache costs no second `model list` spawn -----------------


def test_status_and_doctor_ask_for_the_model_list_once(probe, cli_binary):
    recorder = probe(FakeCompleted(0, json.dumps(PROBED)))
    ctx = ctx_for(cli_binary)

    run(["status"], ctx)
    run(["doctor"], ctx)

    assert len(model_list_calls(recorder)) == 1
    cache = discovery.ModelCache()
    assert cache.models() == PROBED
    assert cache.fetched_at() is not None


# -- 3: a failed or unparsable probe never overwrites a good cache -----------


def test_a_failed_probe_keeps_the_cached_list(probe, cli_binary):
    probe(FakeCompleted(3, "", "Error: not logged in. Run `higgsfield auth login`."))
    cache = seed_cache()

    doctor = flat(run(["doctor"], ctx_for(cli_binary)))

    assert cache.models() == CACHED
    assert cache.fetched_at() == 1000.0
    assert "not logged in" in doctor.lower()


def test_an_unparsable_probe_keeps_the_cached_list(probe, cli_binary):
    probe(FakeCompleted(0, "this is not json"))
    cache = seed_cache()

    run(["status"], ctx_for(cli_binary))

    assert cache.models() == CACHED
    assert cache.fetched_at() == 1000.0
