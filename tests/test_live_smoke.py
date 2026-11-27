"""scripts/live_smoke.py: only the paths that can never spend, plus the gates themselves.

The paid path is exercised against a fake CLI binary (a shell script) and a
scripted HTTP layer, never the real services.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import stat
import subprocess
import sys

import pytest
from _bootstrap import HERMES_SRC as _HERMES_SRC
from _bootstrap import PLUGIN, ROOT
from fakes import FakeResponse

SCRIPT = ROOT / "scripts" / "live_smoke.py"
#: The Hermes tree the suite found (``$HERMES_SRC`` or the installed package).
HERMES_SRC = str(_HERMES_SRC)


def load_script():
    spec = importlib.util.spec_from_file_location("live_smoke_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["live_smoke_under_test"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def smoke(monkeypatch):
    """The script module, with every global it patches restored after the test."""
    module = load_script()
    api = PLUGIN.api_client.HiggsfieldAPI
    for name in ("_send", "estimate", "submit", "upload_file"):
        monkeypatch.setattr(api, name, getattr(api, name))
    monkeypatch.setattr(PLUGIN.cli_runner.HiggsfieldCLI, "_exec", PLUGIN.cli_runner.HiggsfieldCLI._exec)
    # The plugin's real lookup (agent.secret_scope.get_secret_str): with no profile
    # scope active it falls through to os.environ, which each test controls.
    from agent.secret_scope import get_secret_str

    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", get_secret_str)
    monkeypatch.delenv("HIGGSFIELD_API_KEY", raising=False)
    return module


def fake_cli(tmp_path, *, credits=3, url="https://cdn.example/out.png"):
    """A stand-in `higgsfield` that logs every call and never touches a network."""
    log = tmp_path / "cli-calls.log"
    binary = tmp_path / "higgsfield"
    binary.write_text(
        "#!/bin/sh\n"
        f'echo "$@" >> {log}\n'
        'if [ "$1 $2" = "generate cost" ]; then\n'
        f'  echo \'{{"credits": {credits}}}\'; exit 0\n'
        "fi\n"
        'if [ "$1 $2" = "generate create" ]; then\n'
        f'  echo \'{{"id": "job-123", "status": "completed", "results": [{{"url": "{url}"}}]}}\'\n'
        "  exit 0\n"
        "fi\n"
        "exit 1\n"
    )
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    return binary, log


def hermes_home(tmp_path, **settings):
    home = tmp_path / "hermes-home"
    home.mkdir(exist_ok=True)
    lines = ["plugins:", "  entries:", "    higgsfield:", "      settings:"]
    lines += [f"        {key}: {json.dumps(value)}" for key, value in settings.items()] or [
        "        auth_mode: auto"
    ]
    (home / "config.yaml").write_text("\n".join(lines) + "\n")
    return home


def run_script(*args, env_extra=None, hermes_src=None):
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("TMPDIR", "/tmp"), **(env_extra or {})}
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--hermes-src", hermes_src or HERMES_SRC, *args],
        capture_output=True, text=True, env=env, timeout=60,
    )


# -- refusal and dry run (separate process: nothing the script patches leaks) --


@pytest.mark.parametrize("route", ["cli", "api"])
def test_refuses_to_spend_without_the_acceptance_flag(tmp_path, route):
    binary, calls = fake_cli(tmp_path)
    home = hermes_home(tmp_path, cli_path=str(binary))
    done = run_script("--hermes-home", str(home), "--route", route, "--kind", "both",
                      env_extra={"HIGGSFIELD_API_KEY": "id:secret"})
    assert done.returncode == 2
    assert "--i-accept-spend" in done.stderr
    assert not calls.exists()  # the binary was never started
    assert not (home / "higgsfield-live-smoke.jsonl").exists()
    assert "id:secret" not in done.stdout + done.stderr


def test_exits_2_when_hermes_cannot_be_found(tmp_path):
    """No hard-coded Hermes path: a missing checkout is a clear exit 2 (review #2 SF7)."""
    home = hermes_home(tmp_path)
    done = run_script("--hermes-home", str(home), "--route", "api", "--dry-run",
                      hermes_src=str(tmp_path / "no-hermes-here"))
    assert done.returncode == 2, done.stdout + done.stderr
    assert "cannot find Hermes Agent" in done.stderr
    assert "is not a Hermes Agent checkout" in done.stderr


def test_cli_dry_run_prints_the_argv_and_starts_nothing(tmp_path):
    binary, calls = fake_cli(tmp_path)
    home = hermes_home(tmp_path, cli_path=str(binary))
    done = run_script("--hermes-home", str(home), "--route", "cli", "--kind", "both", "--dry-run")
    assert done.returncode == 0, done.stderr
    assert not calls.exists()
    out = done.stdout
    assert "WOULD SEND" in out
    assert f"{binary} generate create nano_banana_flash --prompt" in out
    assert f"{binary} generate create veo3_1_lite --prompt" in out
    assert "--wait-timeout 1200s --json" in out
    assert not (home / "higgsfield-live-smoke.jsonl").exists()


def test_api_dry_run_prints_the_requests_and_sends_none(tmp_path):
    home = hermes_home(tmp_path)
    sitecustomize = tmp_path / "sitecustomize.py"
    # Any real HTTP attempt in the child fails loudly.
    sitecustomize.write_text(
        "import requests\n"
        "def _no(*a, **k):\n    raise SystemExit('real HTTP attempted in a dry run')\n"
        "requests.Session.request = _no\nrequests.Session.put = _no\n"
    )
    done = run_script("--hermes-home", str(home), "--route", "api", "--kind", "both", "--dry-run",
                      env_extra={"PYTHONPATH": str(tmp_path)})
    assert done.returncode == 0, done.stdout + done.stderr
    assert "api POST https://api.higgsfield.ai/estimate/higgsfield-ai/soul/standard" in done.stdout
    assert "api POST https://api.higgsfield.ai/higgsfield-ai/soul/standard" in done.stdout
    assert "hailuo-2.3/standard/text-to-video" in done.stdout
    assert "dry-run:dry-run" not in done.stdout  # the placeholder key never shows


def test_prompt_and_aspect_ratio_flags_override_the_defaults(tmp_path):
    binary, calls = fake_cli(tmp_path)
    home = hermes_home(tmp_path, cli_path=str(binary))
    done = run_script("--hermes-home", str(home), "--route", "cli", "--kind", "image", "--dry-run",
                      "--prompt", "A banner for the README", "--aspect-ratio", "16:9")
    assert done.returncode == 0, done.stderr
    assert not calls.exists()
    assert '"A banner for the README"' in done.stdout
    assert "paper boat" not in done.stdout
    assert '"aspect_ratio": "16:9"' in done.stdout


def test_auto_is_routed_by_the_router_and_the_pick_is_printed(tmp_path):
    """`--model auto` must go through auto.choose, not fail the catalog check."""
    home = hermes_home(tmp_path)
    sitecustomize = tmp_path / "sitecustomize.py"
    sitecustomize.write_text(
        "import requests\n"
        "def _no(*a, **k):\n    raise SystemExit('real HTTP attempted in a dry run')\n"
        "requests.Session.request = _no\nrequests.Session.put = _no\n"
    )
    done = run_script("--hermes-home", str(home), "--route", "api", "--kind", "image",
                      "--model", "auto", "--aspect-ratio", "16:9", "--dry-run",
                      env_extra={"PYTHONPATH": str(tmp_path)})
    assert done.returncode == 0, done.stdout + done.stderr
    assert "auto -> higgsfield-ai/soul/v2/standard" in done.stdout
    assert "why: " in done.stdout
    # The routed id is the one that actually gets priced and sent.
    assert "estimate/higgsfield-ai/soul/v2/standard" in done.stdout


def test_auto_never_sends_the_word_auto_to_the_api(tmp_path):
    home = hermes_home(tmp_path)
    done = run_script("--hermes-home", str(home), "--route", "api", "--kind", "image",
                      "--model", "auto", "--dry-run")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "estimate/auto" not in done.stdout
    assert "api.higgsfield.ai/auto" not in done.stdout


def test_model_must_be_in_the_route_catalog(tmp_path):
    home = hermes_home(tmp_path)
    done = run_script("--hermes-home", str(home), "--route", "cli", "--kind", "image",
                      "--model", "higgsfield-ai/soul/standard", "--dry-run")
    assert done.returncode != 0
    assert "not in the cli image catalog" in done.stderr + done.stdout


# -- the paid path against fakes ------------------------------------------------


def test_cli_paid_run_probes_cost_first_and_logs_the_raw_response(smoke, tmp_path, monkeypatch, capsys):
    binary, calls = fake_cli(tmp_path, credits=3)
    home = hermes_home(tmp_path, cli_path=str(binary))
    monkeypatch.setattr(PLUGIN.providers, "_save", lambda kind, url: f"/saved/{url.rsplit('/', 1)[-1]}")
    log = tmp_path / "smoke.jsonl"
    code = smoke.main(["--hermes-home", str(home), "--hermes-src", HERMES_SRC, "--route", "cli",
                       "--kind", "image", "--i-accept-spend", "--max-credits", "5", "--log", str(log)])
    assert code == 0, capsys.readouterr().out
    lines = calls.read_text().splitlines()
    assert lines[0].startswith("generate cost nano_banana_flash")  # priced first
    assert "--wait" not in lines[0] and "--wait-timeout" not in lines[0]
    assert lines[1].startswith("generate create nano_banana_flash")
    entry = json.loads(log.read_text())
    assert (entry["route"], entry["kind"], entry["model"]) == ("cli", "image", "nano_banana_flash")
    assert entry["request_id"] == "job-123"
    assert entry["estimate"]["credits"] == 3.0
    assert entry["result_url"] == "https://cdn.example/out.png"
    assert entry["raw"]["cli"][-1]["stdout"].strip().startswith('{"id": "job-123"')
    assert "RAW TRAFFIC" in capsys.readouterr().out


def test_cli_cost_above_the_cap_never_creates(smoke, tmp_path, capsys):
    binary, calls = fake_cli(tmp_path, credits=50)
    home = hermes_home(tmp_path, cli_path=str(binary))
    log = tmp_path / "smoke.jsonl"
    code = smoke.main(["--hermes-home", str(home), "--hermes-src", HERMES_SRC, "--route", "cli",
                       "--kind", "image", "--i-accept-spend", "--max-credits", "5", "--log", str(log)])
    assert code == 1
    assert [line.split()[:2] for line in calls.read_text().splitlines()] == [["generate", "cost"]]
    assert "aborted_before_spend" in capsys.readouterr().out
    assert not log.exists()  # nothing was paid for


def test_cli_estimate_only_prices_without_generating(smoke, tmp_path):
    binary, calls = fake_cli(tmp_path)
    home = hermes_home(tmp_path, cli_path=str(binary))
    smoke.main(["--hermes-home", str(home), "--hermes-src", HERMES_SRC, "--route", "cli",
                "--kind", "video", "--estimate-only"])
    assert [line.split()[:2] for line in calls.read_text().splitlines()] == [["generate", "cost"]]


class Net:
    """Scripted requests.Session.request: records every call."""

    def __init__(self, estimate_body, final_url="https://cdn.example/out.mp4"):
        self.estimate_body = estimate_body
        self.final_url = final_url
        self.calls = []

    def install(self):
        return lambda session, method, url, **kwargs: self(method, url)

    def __call__(self, method, url):
        self.calls.append((method, url))
        if "/estimate/" in url:
            return FakeResponse(200, self.estimate_body)
        if method == "POST":
            return FakeResponse(200, {"request_id": "req-9", "status": "queued",
                                      "status_url": "https://api.higgsfield.ai/requests/req-9/status"})
        return FakeResponse(200, {"request_id": "req-9", "status": "completed",
                                  "video": {"url": self.final_url}})


def api_args(tmp_path, *extra):
    home = hermes_home(tmp_path, auth_mode="auto")
    return ["--hermes-home", str(home), "--hermes-src", HERMES_SRC, "--route", "api",
            "--kind", "video", "--i-accept-spend", *extra]


def test_api_estimate_above_max_usd_aborts_before_the_paid_post(smoke, tmp_path, monkeypatch, capsys):
    net = Net({"cost_usd": 0.60})
    monkeypatch.setattr("requests.Session.request", net.install())
    monkeypatch.setenv("HIGGSFIELD_API_KEY", "id:secret")
    log = tmp_path / "smoke.jsonl"
    code = smoke.main(api_args(tmp_path, "--max-usd", "0.25", "--log", str(log)))
    assert code == 1
    assert [method for method, _ in net.calls] == ["POST"]  # the estimate only
    assert "/estimate/" in net.calls[0][1]
    assert not log.exists()
    assert "id:secret" not in capsys.readouterr().out


def test_api_unknown_estimate_aborts_unless_allowed(smoke, tmp_path, monkeypatch):
    net = Net({"note": "no price"})
    monkeypatch.setattr("requests.Session.request", net.install())
    monkeypatch.setenv("HIGGSFIELD_API_KEY", "id:secret")
    assert smoke.main(api_args(tmp_path)) == 1
    assert all("/estimate/" in url for _, url in net.calls)


def test_api_paid_run_logs_estimate_request_id_and_url(smoke, tmp_path, monkeypatch):
    net = Net({"cost_usd": 0.12})
    monkeypatch.setattr("requests.Session.request", net.install())
    monkeypatch.setenv("HIGGSFIELD_API_KEY", "id:secret")
    monkeypatch.setattr(PLUGIN.providers, "_save", lambda kind, url: "/saved/out.mp4")
    log = tmp_path / "smoke.jsonl"
    assert smoke.main(api_args(tmp_path, "--log", str(log))) == 0
    entry = json.loads(log.read_text())
    assert entry["route"] == "api"
    assert entry["model"] == "minimax/hailuo-2.3/standard/text-to-video"
    assert entry["estimate"]["usd"] == 0.12
    assert entry["request_id"] == "req-9"
    assert entry["result_url"] == "https://cdn.example/out.mp4"
    assert entry["raw"]["api_status_polls"] >= 1
    assert "id:secret" not in log.read_text()
    methods = [method for method, _ in net.calls]
    assert methods.index("POST") == 0 and "/estimate/" in net.calls[0][1]  # price before pay


# -- the key is the plugin's business (review #2 SF8) ---------------------------


def test_the_script_never_reads_the_api_key_itself():
    """No ``os.environ[...]`` / ``getenv`` of HIGGSFIELD_API_KEY anywhere in the script."""
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    exact = [node.lineno for node in ast.walk(tree)
             if isinstance(node, ast.Constant) and node.value == "HIGGSFIELD_API_KEY"]
    assert exact == []


def test_a_real_run_goes_through_the_plugins_secret_lookup(smoke, tmp_path, monkeypatch):
    """The script does not rebind get_secret_str for a real run; the plugin's lookup finds the key."""
    asked = []

    def lookup(name, default=""):
        asked.append(name)
        return "id:secret" if name == "HIGGSFIELD_API_KEY" else default

    monkeypatch.setattr(PLUGIN.settings, "get_secret_str", lookup)
    net = Net({"cost_usd": 0.12})
    monkeypatch.setattr("requests.Session.request", net.install())
    smoke.main(api_args(tmp_path, "--estimate-only"))
    assert PLUGIN.settings.get_secret_str is lookup  # not rebound by the script
    assert "HIGGSFIELD_API_KEY" in asked
    assert [method for method, _ in net.calls] == ["POST"] and "/estimate/" in net.calls[0][1]


def test_without_a_key_the_plugins_preflight_refuses(smoke, tmp_path, monkeypatch, capsys):
    net = Net({"cost_usd": 0.12})
    monkeypatch.setattr("requests.Session.request", net.install())
    assert smoke.main(api_args(tmp_path, "--estimate-only")) == 1
    out = capsys.readouterr().out
    assert "route is not usable here" in out
    assert "export HIGGSFIELD_API_KEY in this shell" in out
    assert net.calls == []
