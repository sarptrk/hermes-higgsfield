"""Probe (run in a subprocess): the cheap questions must never start a process.

Every way to start a subprocess or exec is replaced with a raise *before* the
plugin is imported, so a spawn attempt fails the probe instead of quietly
succeeding. The fake ``higgsfield`` binary on ``PATH`` additionally writes a
marker if anything reaches it by a route the guards do not cover.
"""

import importlib
import os
import subprocess
import sys

MARKER = os.environ["PROBE_MARKER"]
TESTS = os.environ["PROBE_TESTS_DIR"]
BINARY = os.environ["PROBE_BINARY"]


def _blocked(*args, **kwargs):
    raise AssertionError(f"spawn attempted: {args[:2]!r}")


for _name in (
    "run",
    "call",
    "check_output",
    "check_call",
    "Popen",
    "getstatusoutput",
    "getoutput",
):
    setattr(subprocess, _name, _blocked)
for _name in (
    "system",
    "fork",
    "forkpty",
    "posix_spawn",
    "posix_spawnp",
    "execv",
    "execvp",
    "execve",
    "spawnv",
    "spawnve",
):
    if hasattr(os, _name):
        setattr(os, _name, _blocked)

sys.path.insert(0, TESTS)
import _bootstrap  # noqa: E402 - the guards above must be in place first
from fakes import FakeCtx  # noqa: E402

plugin = _bootstrap.PLUGIN
ctx = FakeCtx({"auth_mode": "cli", "cli_path": BINARY})
get = ctx.get_config

image = plugin.providers.HiggsfieldImageProvider(get)
video = plugin.providers.HiggsfieldVideoProvider(get)

assert image.is_available() is True, "a configured cli_path means the CLI route is available"
assert video.is_available() is True
assert image.list_models(), "the curated image catalog must be listed"
assert video.list_models(), "the curated video catalog must be listed"
assert image.capabilities()["modalities"], "capabilities must not need a subprocess"
assert video.capabilities()["modalities"]
assert image.get_setup_schema() and video.get_setup_schema()
assert image.default_model() and video.default_model()

# A second, independent import (as a fresh registration would do) and register().
importlib.import_module("hermes_higgsfield").register(FakeCtx())

if os.path.exists(MARKER):
    raise AssertionError("the higgsfield binary was executed")
print("no-spawn-ok")
