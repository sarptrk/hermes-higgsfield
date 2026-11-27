"""Test doubles: a scripted HTTP session, a subprocess stand-in and a fake ctx."""

from __future__ import annotations

import json
from typing import Any


class FakeResponse:
    """The slice of ``requests.Response`` the API client touches."""

    def __init__(
        self,
        status_code: int = 200,
        body: Any = None,
        headers: dict[str, str] | None = None,
        text: str | None = None,
    ) -> None:
        self.status_code = status_code
        self._body = body
        self.headers = headers or {}
        if text is not None:
            self.text = text
            self.content = text.encode()
        else:
            self.text = json.dumps(body) if body is not None else ""
            self.content = self.text.encode()

    def json(self) -> Any:
        if self._body is None:
            raise ValueError("no JSON body")
        return self._body


class FakeSession:
    """Scripted transport: one response (or exception) per request, in order."""

    def __init__(self, script: list[Any] | None = None) -> None:
        self.script = list(script or [])
        self.calls: list[dict[str, Any]] = []
        self.puts: list[dict[str, Any]] = []
        self.closed = False

    def _next(self, label: str) -> Any:
        if not self.script:
            raise AssertionError(f"unexpected {label}: script exhausted")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        return self._next(f"{method} {url}")

    def put(self, url: str, **kwargs: Any) -> FakeResponse:
        self.puts.append({"url": url, **kwargs})
        return self._next(f"PUT {url}")

    def close(self) -> None:
        self.closed = True


class FakeCompleted:
    """Stand-in for ``subprocess.CompletedProcess``."""

    def __init__(self, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class FakeCtx:
    """Captures ``set_config`` writes and the registrations a plugin makes."""

    def __init__(self, values: dict[str, Any] | None = None) -> None:
        self.values = dict(values or {})
        self.writes: dict[str, Any] = {}
        self.registered: dict[str, Any] = {}

    def get_config(self, key: str, default: Any = None) -> Any:
        if key in self.writes:
            return self.writes[key]
        return self.values.get(key, default)

    def set_config(self, key: str, value: Any) -> None:
        self.writes[key] = value

    def register_image_gen_provider(self, provider: Any) -> None:
        self.registered["image"] = provider

    def register_video_gen_provider(self, provider: Any) -> None:
        self.registered["video"] = provider

    def register_cli_command(self, name, help, setup_fn, handler_fn=None, description=""):
        self.registered["cli"] = {
            "name": name,
            "help": help,
            "setup_fn": setup_fn,
            "handler_fn": handler_fn,
            "description": description,
        }

    def register_command(self, name, handler, description="", args_hint="", argument_mode=None):
        self.registered["command"] = {
            "name": name,
            "handler": handler,
            "description": description,
            "args_hint": args_hint,
        }
