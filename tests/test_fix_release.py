"""Release 0.3.0 review fixes: redirects (F7), price parsing (F3), reserved
model_params (F4), CLI download redaction (F5), live-smoke caps (F6), auto cap
reasons (M1)."""

from __future__ import annotations

import http.server
import threading

import pytest
import requests
from _bootstrap import PLUGIN

api_mod = PLUGIN.api_client
errors_mod = PLUGIN.errors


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
