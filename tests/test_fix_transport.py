"""Transport fixes (T2): submit retry policy (C6), CLI process group (C7), key secrecy (F6, F14)."""

from __future__ import annotations

import os
import shlex
import shutil
import signal
import time
from pathlib import Path

import pytest
import requests
from _bootstrap import PLUGIN
from fakes import FakeResponse, FakeSession
from urllib3.exceptions import MaxRetryError, NewConnectionError

api_mod = PLUGIN.api_client
errors_mod = PLUGIN.errors
cli_mod = PLUGIN.cli_runner

URL = "https://api.higgsfield.ai/higgsfield-ai/soul/standard"
RECEIPT = {"request_id": "r1", "status_url": "https://api.higgsfield.ai/requests/r1/status"}
KEY = "kidtest:Zq9-secret-key-31"


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_api(session, clock=None):
    clock = clock or Clock()
    return api_mod.HiggsfieldAPI(
        KEY,
        session=session,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        jitter=lambda: 0.0,
    )


def refused_before_send():
    """What requests raises when the TCP connect is refused: the request never left."""
    return requests.ConnectionError(
        MaxRetryError(None, URL, reason=NewConnectionError(None, "connection refused"))
    )


# -- C6: a submit is never re-POSTed after an ambiguous failure (D-NET-1) ----


@pytest.mark.parametrize(
    "outcome",
    [
        requests.ReadTimeout("read timed out"),
        FakeResponse(500, {"detail": "boom"}),
        FakeResponse(502, {"detail": "bad gateway"}),
        FakeResponse(504, {"detail": "gateway timeout"}),
        FakeResponse(408, {"detail": "request timeout"}),
        requests.ConnectionError("Connection aborted.", ConnectionResetError("reset")),
    ],
    ids=["read_timeout", "500", "502", "504", "408", "reset_after_send"],
)
def test_submit_is_posted_once_after_an_ambiguous_failure(outcome):
    session = FakeSession([outcome, FakeResponse(200, RECEIPT)])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).submit("m", {"prompt": "x"})
    assert len(session.calls) == 1
    assert "dashboard" in str(caught.value)
    assert "may have been accepted" in str(caught.value)


@pytest.mark.parametrize("status", [429, 503])
def test_submit_retries_queue_admission_statuses(status):
    session = FakeSession(
        [FakeResponse(status, {"detail": "later"}, {"Retry-After": "2"}), FakeResponse(200, RECEIPT)]
    )
    clock = Clock()
    job = make_api(session, clock).submit("m", {"prompt": "x"})
    assert job["request_id"] == "r1"
    assert len(session.calls) == 2
    assert clock.sleeps == [2.0]


@pytest.mark.parametrize(
    "outcome",
    [refused_before_send(), requests.ConnectTimeout("connect timed out")],
    ids=["connection_refused", "connect_timeout"],
)
def test_submit_retries_when_the_request_never_left(outcome):
    session = FakeSession([outcome, FakeResponse(200, RECEIPT)])
    job = make_api(session, Clock()).submit("m", {"prompt": "x"})
    assert job["request_id"] == "r1"
    assert len(session.calls) == 2


def test_a_definitive_4xx_on_submit_is_still_one_post_with_no_dashboard_advice():
    session = FakeSession([FakeResponse(400, {"detail": "bad prompt"})])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).submit("m", {"prompt": "x"})
    assert len(session.calls) == 1
    assert "dashboard" not in str(caught.value)


def test_poll_still_retries_a_read_timeout():
    """Guard: only the submit POST changed; a GET poll keeps its bounded retry."""
    session = FakeSession(
        [requests.ReadTimeout("slow"), FakeResponse(200, {"status": "completed", "images": []})]
    )
    body = make_api(session, Clock()).poll(
        "https://api.higgsfield.ai/requests/r1/status", timeout_s=60, kind="image"
    )
    assert body["status"] == "completed"
    assert len(session.calls) == 2


# -- F6: the key never reaches an error message ------------------------------


def test_a_transport_error_that_echoes_the_key_does_not_leak_it():
    session = FakeSession([requests.ConnectionError(f"proxy echoed Authorization: Key {KEY}")])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).submit("m", {"prompt": "x"})
    text = f"{caught.value.message} {caught.value.hint} {caught.value}"
    assert KEY not in text
    assert "Zq9-secret-key-31" not in text


def test_an_error_body_that_echoes_the_key_does_not_leak_it():
    session = FakeSession([FakeResponse(401, {"detail": f"Invalid key {KEY}"})])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).submit("m", {"prompt": "x"})
    text = f"{caught.value.message} {caught.value.hint} {caught.value}"
    assert KEY not in text
    assert "Zq9-secret-key-31" not in text
    assert caught.value.kind == "auth_required"


def test_a_non_json_error_page_that_echoes_the_key_does_not_leak_it():
    session = FakeSession([FakeResponse(502, None, text=f"<html>upstream {KEY}</html>")])
    with pytest.raises(errors_mod.HiggsfieldError) as caught:
        make_api(session).submit("m", {"prompt": "x"})
    assert "Zq9-secret-key-31" not in f"{caught.value.message} {caught.value}"


# -- F14: credentials only ever go to the trusted base URL --------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/steal",
        "http://api.higgsfield.ai/requests/r1/status",
        "https://cdn.higgsfield.ai/x.png",
    ],
)
def test_headers_never_carry_the_key_to_an_untrusted_url(url):
    headers = make_api(FakeSession())._headers(url, "idem-1")
    assert "Authorization" not in headers
    assert KEY not in " ".join(headers.values())


def test_headers_carry_the_key_on_the_trusted_base():
    headers = make_api(FakeSession())._headers(URL, None)
    assert headers["Authorization"] == f"Key {KEY}"


# -- C7: a CLI timeout kills the whole process group -------------------------


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        # kill(0) passed a moment ago, /proc is gone now: it exited and was
        # reaped in between. Under load this window is wide enough to hit.
        return False
    except IndexError:
        return True
    return state != "Z"  # a zombie has exited; only its parent has not reaped it


@pytest.mark.skipif(os.name != "posix", reason="process groups are POSIX-only")
def test_cli_timeout_kills_the_grandchild_too(tmp_path):
    pidfile = tmp_path / "grandchild.pid"
    # sh starts a background grandchild (inherits our stdio), records its pid, waits.
    script = f"sleep 30 & echo $! > {shlex.quote(str(pidfile))}; wait"
    cli = cli_mod.HiggsfieldCLI(shutil.which("sh") or "/bin/sh")
    grandchild = None
    try:
        with pytest.raises(errors_mod.HiggsfieldError) as caught:
            cli._exec(["-c", script], 1.0)  # _exec floors the timeout at 5 s
        assert caught.value.kind == "timeout"
        grandchild = int(pidfile.read_text().strip())
        deadline = time.monotonic() + 3.0
        while _alive(grandchild) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _alive(grandchild), "the grandchild survived the CLI timeout"
    finally:
        if grandchild is not None and _alive(grandchild):
            os.kill(grandchild, signal.SIGKILL)


def test_alive_helper_treats_a_vanished_proc_entry_as_gone(monkeypatch):
    """The pid was ours a moment ago (kill(0) passed) but /proc is gone: that is a
    process that exited and was reaped between the two calls, not a live one.
    Reading it as alive made test_cli_timeout_kills_the_grandchild_too fail
    spuriously under load."""
    real_read_text = Path.read_text

    def gone(self, *args, **kwargs):
        if str(self).startswith("/proc/"):
            raise FileNotFoundError(2, "No such file or directory", str(self))
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", gone)
    assert _alive(os.getpid()) is False


def test_cli_runner_default_spawns_into_its_own_session(monkeypatch):
    """The default runner starts the child with start_new_session (a group of its own)."""
    seen: dict = {}

    class Done:
        returncode = 0

        def __init__(self, *args, **kwargs):
            seen["kwargs"] = kwargs

        def communicate(self, timeout=None):
            return ("{}", "")

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        pid = 4242

    if os.name != "posix":
        pytest.skip("process groups are POSIX-only")
    monkeypatch.setattr(cli_mod.subprocess, "Popen", Done)
    cli = cli_mod.HiggsfieldCLI("/usr/local/bin/higgsfield")
    code, out, _ = cli._exec(["--version"], 10.0)
    assert code == 0 and out == "{}"
    assert seen["kwargs"]["start_new_session"] is True
