#!/usr/bin/env python3
"""Gated live smoke test: one real, paid Higgsfield call per route/kind.

Drives the plugin's real provider classes (the code ``image_generate`` and
``video_generate`` end up in) with settings read from a Hermes home, and prints
the full result dict plus the raw CLI/API traffic, so the response shapes the
offline tests can only assume get verified once, cheaply.

NOTHING HERE RUNS UNLESS YOU ASK: use ``--dry-run`` to see exactly what would be
sent (no subprocess, no HTTP), ``--estimate-only`` to price the call without
generating, and ``--i-accept-spend`` for a paid run.

Examples::

    # what would the CLI route send for the cheapest image model? (free)
    python3 scripts/live_smoke.py --route cli --kind image --dry-run

    # price it (needs a login / key, spends nothing)
    python3 scripts/live_smoke.py --route api --kind video --estimate-only

    # the real thing: API route; the plugin finds the exported key itself
    # (agent.secret_scope.get_secret falls through to the process environment
    # when no profile scope is active). The script never reads the key.
    HIGGSFIELD_API_KEY=id:secret python3 scripts/live_smoke.py \\
        --route api --kind both --max-usd 0.25 --i-accept-spend

Default models (``--model`` overrides), and why. The catalog carries no prices,
so "cheapest" is the best signal it offers, not a measured price; the
pre-flight estimate (API) / ``generate cost`` (CLI) is the real guard:

* cli image  ``nano_banana_flash``  the fastest image tier (~8-15s, "fast iteration")
* cli video  ``veo3_1_lite``        the one CLI entry the catalog calls "cheapest"
                                    (audio off by default, 4s = its shortest clip)
* api image  ``higgsfield-ai/soul/standard``  the only API image path the published
                                    openapi lists
* api video  ``minimax/hailuo-2.3/standard/text-to-video``  standard tier, text only
                                    (no upload needed), 6s = its shortest clip

``--max-usd`` (default 0.25) is checked before every paid API call: the script
asks the estimate endpoint first and aborts when it is above the cap or unknown
(``--allow-unknown-cost`` accepts unknown). The CLI prices in credits, not USD,
so its cap is ``--max-credits`` (optional): ``generate cost`` runs first and its
raw output is shown and logged either way.

Log (``--log``, default ``<HERMES_HOME>/higgsfield-live-smoke.jsonl``): one JSON
line per paid call with time, route, model, request id, estimate, result url and
the raw response. The API key is never printed or logged.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

# (route, kind) -> (model id, shortest sensible duration or None)
DEFAULTS: dict[tuple[str, str], tuple[str, int | None]] = {
    ("cli", "image"): ("nano_banana_flash", None),
    ("cli", "video"): ("veo3_1_lite", 4),
    ("api", "image"): ("higgsfield-ai/soul/standard", None),
    ("api", "video"): ("minimax/hailuo-2.3/standard/text-to-video", 6),
}
IMAGE_PROMPT = "A small red paper boat on calm water, soft morning light"
VIDEO_PROMPT = "A small red paper boat drifting on calm water, gentle ripples"


#: Stand-in key for ``--dry-run`` only: nothing is sent, so no real key is needed.
DRY_RUN_KEY = "dry-run:dry-run"


class SpendAbort(Exception):
    """Raised inside a hook to stop before money moves."""


class DryRun(Exception):
    """Raised inside a hook once the would-be request has been recorded."""


# -- plugin loading ---------------------------------------------------------


def find_hermes_src(explicit: str = "") -> tuple[Path | None, str]:
    """``--hermes-src``, else ``$HERMES_SRC``, else the installed ``hermes_cli`` (``_hermes_src.py``)."""
    spec = importlib.util.spec_from_file_location(
        "hermes_higgsfield_src_finder", Path(__file__).resolve().parent / "_hermes_src.py"
    )
    if spec is None or spec.loader is None:
        return None, "scripts/_hermes_src.py is missing"
    finder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(finder)
    environ = {**os.environ, "HERMES_SRC": explicit} if explicit else None
    return finder.find_hermes_src(environ)


def load_plugin(hermes_src: str):
    if hermes_src and Path(hermes_src).is_dir() and hermes_src not in sys.path:
        sys.path.insert(0, hermes_src)
    name = "hermes_higgsfield"
    if name in sys.modules:  # already loaded (the test suite imports main() in-process)
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
    )
    if spec is None or spec.loader is None:
        sys.exit(f"cannot load the plugin from {ROOT}")
    module = importlib.util.module_from_spec(spec)
    module.__package__ = name
    sys.modules[name] = module
    spec.loader.exec_module(module)
    for sub in ("catalog", "settings", "api_client", "cli_runner", "providers", "auto", "errors"):
        importlib.import_module(f"{name}.{sub}")
    return module


def read_plugin_settings(hermes_home: Path) -> dict[str, Any]:
    """``plugins.entries.higgsfield.settings`` from ``<hermes_home>/config.yaml``."""
    path = hermes_home / "config.yaml"
    if not path.is_file():
        return {}
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    node = data
    for key in ("plugins", "entries", "higgsfield", "settings"):
        node = node.get(key) if isinstance(node, dict) else None
    return dict(node) if isinstance(node, dict) else {}


# -- recording ---------------------------------------------------------------


class Recorder:
    """What the hooks saw: the would-be (or real) requests and raw responses."""

    def __init__(self) -> None:
        self.api_calls: list[dict[str, Any]] = []
        self.cli_calls: list[dict[str, Any]] = []
        self.estimate: dict[str, Any] = {}
        self.request_id = ""
        self.attempted = False  # True once a paid request was really sent

    def reset(self) -> None:
        self.__init__()  # type: ignore[misc]


def install_api_hooks(plugin, rec: Recorder, *, dry: bool, max_usd: float, allow_unknown: bool,
                      estimate_only: bool) -> None:
    api = plugin.api_client.HiggsfieldAPI
    needed = ("submit", "estimate", "_send", "upload_file")
    missing = [name for name in needed if not hasattr(api, name)]
    if missing:
        sys.exit(f"api_client.HiggsfieldAPI lost {missing}; update scripts/live_smoke.py")
    original = {name: getattr(api, name) for name in needed}

    def _send(self, method, path, *args, **kwargs):
        entry: dict[str, Any] = {
            "method": method,
            "url": self._url(path),
            "request": kwargs.get("body"),
        }
        rec.api_calls.append(entry)
        if dry and not str(path).startswith("estimate/"):
            entry["dry_run"] = True
            raise DryRun(f"{method} {entry['url']}")
        try:
            body = original["_send"](self, method, path, *args, **kwargs)
        except Exception as exc:
            entry["error"] = f"{type(exc).__name__}: {exc}"
            raise
        entry["response"] = body
        return body

    def estimate(self, model_path, payload):
        """Price the call; remember the raw body and USD figure."""
        if dry:
            rec.estimate = {"dry_run": True, "would_post": f"estimate/{model_path}"}
            rec.api_calls.append(
                {"method": "POST", "url": self._url(f"estimate/{model_path}"), "request": payload,
                 "dry_run": True}
            )
            return 0.0
        usd = original["estimate"](self, model_path, payload)
        raw = next(
            (c.get("response") for c in reversed(rec.api_calls) if "estimate/" in c["url"]), None
        )
        rec.estimate = {"usd": usd, "raw": raw}
        return usd

    def submit(self, model_path, payload, **kwargs):
        if "usd" not in rec.estimate and not dry:
            self.estimate(model_path, payload)
        if dry:
            if not rec.estimate:
                self.estimate(model_path, payload)
            rec.api_calls.append(
                {"method": "POST", "url": self._url(model_path), "request": payload,
                 "dry_run": True}
            )
            raise DryRun(f"POST {self._url(model_path)}")
        usd = rec.estimate.get("usd")
        if usd is None and not allow_unknown:
            raise SpendAbort(
                "the estimate endpoint returned no price for this call; refusing to spend "
                "(pass --allow-unknown-cost to accept)"
            )
        if usd is not None and usd > max_usd:
            raise SpendAbort(f"estimate ${usd:.4f} is above --max-usd ${max_usd:.2f}; not submitting")
        if estimate_only:
            raise SpendAbort(f"--estimate-only: priced at {usd!r}; nothing submitted")
        rec.attempted = True
        job = original["submit"](self, model_path, payload, **kwargs)
        if isinstance(job, dict):
            rec.request_id = str(job.get("request_id") or job.get("id") or "")
        return job

    def upload_file(self, raw, filename, content_type):
        if dry:
            rec.api_calls.append({"method": "UPLOAD", "filename": filename, "bytes": len(raw),
                                  "content_type": content_type, "dry_run": True})
            return "https://dry-run.invalid/upload"
        return original["upload_file"](self, raw, filename, content_type)

    api._send, api.estimate, api.submit, api.upload_file = _send, estimate, submit, upload_file


def install_cli_hooks(plugin, rec: Recorder, *, dry: bool, max_credits: float | None,
                      no_cost_probe: bool, estimate_only: bool) -> None:
    cli = plugin.cli_runner.HiggsfieldCLI
    if not hasattr(cli, "_exec"):
        sys.exit("cli_runner.HiggsfieldCLI lost _exec; update scripts/live_smoke.py")
    original = cli._exec

    def _exec(self, args, timeout):
        args = list(args)
        entry: dict[str, Any] = {"argv": [self.binary, *args]}
        rec.cli_calls.append(entry)
        if dry:
            entry["dry_run"] = True
            raise DryRun(" ".join(entry["argv"]))
        is_create = args[:2] == ["generate", "create"]
        if is_create and not no_cost_probe:
            cost_args = strip_wait_flags(["generate", "cost", *args[2:]])
            code, out, err = original(self, cost_args, 120.0)
            rec.estimate = {"argv": [self.binary, *cost_args], "exit": code, "stdout": out,
                            "stderr": err, "credits": parse_credits(out)}
            if code != 0:
                raise SpendAbort(
                    f"`generate cost` failed (exit {code}): {(err or out).strip()[:300]} "
                    "(pass --no-cost-probe to skip the probe)"
                )
            credits = rec.estimate["credits"]
            if max_credits is not None and (credits is None or credits > max_credits):
                raise SpendAbort(
                    f"cost {credits!r} credits vs --max-credits {max_credits}: "
                    "above the cap or unparsable; not generating. Raw output is in the log."
                )
        if estimate_only:
            raise SpendAbort("--estimate-only: nothing generated")
        rec.attempted = rec.attempted or is_create
        code, out, err = original(self, args, timeout)
        entry.update(exit=code, stdout=out, stderr=err)
        if is_create:
            rec.request_id = find_id(out)
        return code, out, err

    cli._exec = _exec


def strip_wait_flags(args: list[str]) -> list[str]:
    """``generate cost`` prices a job; it must not wait for one."""
    out: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg == "--wait":
            continue
        elif arg in ("--wait-timeout", "--wait-interval"):
            skip = True
        else:
            out.append(arg)
    return out


_CREDIT_KEYS = ("credits", "credit", "estimated_credits", "total_credits", "cost", "total", "price")


def parse_credits(text: str) -> float | None:
    """Best-effort credit figure from ``generate cost --json`` (shape unverified offline)."""
    try:
        data = json.loads(text)
    except ValueError:
        match = re.search(r"(\d+(?:\.\d+)?)\s*credits?", text, re.I)
        return float(match.group(1)) if match else None

    def walk(node: Any) -> float | None:
        if isinstance(node, dict):
            for key in _CREDIT_KEYS:
                value = node.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    return float(value)
            for value in node.values():
                found = walk(value)
                if found is not None:
                    return found
        elif isinstance(node, list):
            for item in node:
                found = walk(item)
                if found is not None:
                    return found
        return None

    return walk(data)


def find_id(text: str) -> str:
    try:
        data = json.loads(text)
    except ValueError:
        return ""

    def walk(node: Any) -> str:
        if isinstance(node, dict):
            for key in ("job_id", "id", "request_id", "job_set_id"):
                value = node.get(key)
                if isinstance(value, str) and value:
                    return value
            for value in node.values():
                found = walk(value)
                if found:
                    return found
        elif isinstance(node, list):
            for item in node:
                found = walk(item)
                if found:
                    return found
        return ""

    return walk(data)


# -- running ----------------------------------------------------------------


def build_getter(file_settings: dict[str, Any], route: str, kind: str, model: str,
                 max_usd: float | None = None):
    forced = dict(file_settings)
    forced["auth_mode"] = route
    forced["image_model" if kind == "image" else "video_model"] = model
    forced.setdefault("cli_timeout_s", 1200)
    if max_usd is not None:
        forced["max_cost_usd"] = max_usd  # the provider's own guard, on top of ours

    def get(key: str, default: Any = None) -> Any:
        return forced.get(key, default)

    return get


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Gated live smoke test for the Higgsfield plugin.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(__doc__ or "").split("Examples::")[-1].split("Default models")[0],
    )
    parser.add_argument("--route", choices=("api", "cli"), required=True)
    parser.add_argument("--kind", choices=("image", "video", "both"), default="image")
    parser.add_argument("--model", help="model id for the chosen route (single --kind only)")
    parser.add_argument("--max-usd", type=float, default=0.25,
                        help="API route: abort when the estimate is above this (default 0.25)")
    parser.add_argument("--max-credits", type=float, default=None,
                        help="CLI route: abort when `generate cost` is above this many credits")
    parser.add_argument("--allow-unknown-cost", action="store_true",
                        help="API route: go ahead when the estimate endpoint returns no price")
    parser.add_argument("--no-cost-probe", action="store_true",
                        help="CLI route: skip the `generate cost` pre-check")
    parser.add_argument("--log", help="JSONL file, one line per paid call")
    parser.add_argument("--start-image", help="local image for image-to-video / edit tests")
    parser.add_argument("--prompt", help="override the built-in test prompt")
    parser.add_argument("--aspect-ratio", help="override the aspect ratio (image default square, video 16:9)")
    parser.add_argument("--dry-run", action="store_true",
                        help="print what would be sent; no subprocess, no HTTP")
    parser.add_argument("--estimate-only", action="store_true",
                        help="price the call (login/key needed) but never generate")
    parser.add_argument("--i-accept-spend", action="store_true",
                        help="required for any run that can generate")
    parser.add_argument("--hermes-home", default=os.environ.get("HERMES_HOME", ""),
                        help="Hermes home whose config.yaml holds the plugin settings")
    parser.add_argument("--hermes-src", default="",
                        help="Hermes Agent checkout (default: $HERMES_SRC, else the installed hermes_cli)")
    return parser


def _smoke_settings(plugin, args, route: str, kind: str):
    """The plugin's own ``Settings`` for the router: config caps and quality.

    Built with ``use_secret_scope=False``: the script never reads the API key.
    """
    file_settings = read_plugin_settings(Path(args.hermes_home)) if args.hermes_home else {}
    get = build_getter(file_settings, route, kind, "auto", args.max_usd)
    return plugin.settings.Settings.load(get, use_secret_scope=False)


def _sent_duration(models, model_id: str, kind: str, fallback: int | None) -> int | None:
    """The duration ``run_one`` will send for ``model_id`` (shortest the model allows)."""
    spec = models.get(model_id) if model_id else None
    if kind != "video" or spec is None:
        return fallback
    if spec.durations:
        return min(spec.durations)
    if spec.min_duration:
        return spec.min_duration
    return fallback


def pick_model(plugin, args, route: str, kind: str) -> tuple[str, int | None]:
    models = plugin.catalog.catalog(route, kind)
    model, duration = DEFAULTS[(route, kind)]
    if args.model == "auto" and args.kind != "both":
        # Route exactly as a chat-triggered generation would: same module, same
        # requirements, same caps and quality. The smoke run then proves the pick
        # works live. C9: `plugin.settings` is the module, so the real `Settings`
        # (config caps + auto_quality) has to be loaded here; no key is read.
        auto = importlib.import_module(f"{plugin.__name__}.auto")
        settings = _smoke_settings(plugin, args, route, kind)
        caps = {
            "cap_credits": settings.max_credits or None,
            "cap_usd": args.max_usd if route == "api" else None,
        }
        # Price the duration the run will send: start from the script's default,
        # then re-choose for the picked model's own shortest clip.
        choice = None
        for _ in range(3):
            choice = auto.choose(
                kind,
                auto.Requirements(
                    needs_reference=bool(args.start_image),
                    aspect=args.aspect_ratio or "",
                    duration_s=duration,
                ),
                models,
                quality=settings.auto_quality,
                **caps,
            )
            next_duration = _sent_duration(models, choice.model_id, kind, duration)
            if next_duration == duration:
                break
            duration = next_duration
        assert choice is not None  # the loop always runs at least once
        print(f"auto -> {choice.model_id}")
        print(f"  why: {choice.reason}")
        spec = models.get(choice.model_id)
        model = choice.model_id
        if kind == "video" and spec is not None:
            if spec.durations:
                duration = min(spec.durations)
            elif spec.min_duration:
                duration = spec.min_duration
        return model, duration
    if args.model and args.kind != "both":
        model = args.model
        duration = DEFAULTS[(route, kind)][1]
        if kind == "video":
            spec = models.get(model)
            if spec is not None and spec.durations:
                duration = min(spec.durations)
            elif spec is not None and spec.min_duration:
                duration = spec.min_duration
    if model not in models:
        sys.exit(
            f"model {model!r} is not in the {route} {kind} catalog "
            f"({', '.join(models)}). The catalog moved; pass --model."
        )
    return model, duration


def run_one(plugin, args, rec: Recorder, route: str, kind: str, log_path: Path | None) -> dict[str, Any]:
    model, duration = pick_model(plugin, args, route, kind)
    rec.reset()
    get = build_getter(read_plugin_settings(Path(args.hermes_home)), route, kind, model, args.max_usd)
    providers = plugin.providers
    provider = (
        providers.HiggsfieldImageProvider(get) if kind == "image" else providers.HiggsfieldVideoProvider(get)
    )
    settings = provider.settings()
    print(f"\n=== {route} {kind}: model={model} route-resolved={settings.mode} "
          f"{'(DRY RUN)' if args.dry_run else ''}")
    if settings.mode != route:
        # The plugin's own preflight: for the API route, "no key" means the
        # plugin's secret lookup found none (the script never reads the key).
        print(f"refusing: the {route} route is not usable here: {settings.availability()[1]}")
        if route == "api":
            print("for a single-profile run, export HIGGSFIELD_API_KEY in this shell; "
                  "the plugin reads it through agent.secret_scope.get_secret")
        return {"success": False, "error_type": "route_unavailable"}

    kwargs: dict[str, Any] = {"model": model}
    if kind == "image":
        kwargs["aspect_ratio"] = args.aspect_ratio or "square"
        prompt = args.prompt or IMAGE_PROMPT
        if args.start_image:
            kwargs["image_url"] = args.start_image
    else:
        prompt = args.prompt or VIDEO_PROMPT
        kwargs.update(aspect_ratio=args.aspect_ratio or "16:9", resolution="720p")
        if duration:
            kwargs["duration"] = duration
        if args.start_image:
            kwargs["image_url"] = args.start_image
    print(f"prompt: {prompt!r}; args: {json.dumps(kwargs, default=str)}")

    started = time.time()
    result: dict[str, Any]
    try:
        result = provider.generate(prompt, **kwargs)
    except DryRun:
        result = {"dry_run": True}
    except SpendAbort as exc:
        result = {"success": False, "error_type": "aborted_before_spend", "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 - a smoke test reports, it does not crash silently
        result = {"success": False, "error_type": type(exc).__name__, "error": str(exc)}

    print_traffic(rec, args.dry_run)
    print("--- result dict")
    print(json.dumps(result, indent=2, default=str))

    if log_path and not args.dry_run and rec.attempted:
        write_log(log_path, route, kind, model, rec, result, started)
    return result


def print_traffic(rec: Recorder, dry: bool) -> None:
    label = "WOULD SEND" if dry else "RAW TRAFFIC"
    print(f"--- {label}")
    for call in rec.cli_calls:
        print("cli argv:", " ".join(json.dumps(part) if " " in part else part for part in call["argv"]))
        if "exit" in call:
            print(f"cli exit={call['exit']}\ncli stdout: {call['stdout'][:4000]}\n"
                  f"cli stderr: {call['stderr'][:2000]}")
    if rec.estimate and not dry:
        print("estimate:", json.dumps(rec.estimate, default=str)[:3000])
    for call in rec.api_calls:
        print(f"api {call['method']} {call.get('url', call.get('filename', ''))}")
        if call.get("request") is not None:
            print("  request:", json.dumps(call["request"], default=str)[:2000])
        if "response" in call:
            print("  response:", json.dumps(call["response"], default=str)[:3000])
        if "error" in call:
            print("  error:", call["error"])


def write_log(path: Path, route: str, kind: str, model: str, rec: Recorder,
              result: dict[str, Any], started: float) -> None:
    polls = [c for c in rec.api_calls if c.get("method") == "GET"]
    api_calls = [c for c in rec.api_calls if c.get("method") != "GET"] + polls[-1:]
    entry = {
        "time": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(started)),
        "seconds": round(time.time() - started, 1),
        "route": route,
        "kind": kind,
        "model": model,
        "request_id": rec.request_id or str(result.get("job_id") or ""),
        "estimate": rec.estimate,
        "success": bool(result.get("success")),
        # success_response flattens ``extra`` into the top level of the dict.
        "result_url": str(result.get("url") or ""),
        "result": result,
        "raw": {"api": api_calls, "api_status_polls": len(polls), "cli": rec.cli_calls},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, default=str) + "\n")
    print(f"logged to {path}")


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.hermes_home:
        print("set --hermes-home (or HERMES_HOME): the plugin settings are read from its config.yaml",
              file=sys.stderr)
        return 2
    can_spend = not args.dry_run and not args.estimate_only
    if can_spend and not args.i_accept_spend:
        print(
            "refusing to run: this would generate (and pay) for real.\n"
            "  --dry-run         show what would be sent\n"
            "  --estimate-only   price it without generating\n"
            "  --i-accept-spend  go ahead and spend",
            file=sys.stderr,
        )
        return 2
    if args.model and args.kind == "both":
        print("--model needs a single --kind (image or video)", file=sys.stderr)
        return 2

    hermes_src, how = find_hermes_src(args.hermes_src)
    if hermes_src is None:
        print(f"cannot find Hermes Agent: {how}; pass --hermes-src", file=sys.stderr)
        return 2
    plugin = load_plugin(str(hermes_src))
    # The script never reads the API key. A real run leaves the plugin's own
    # lookup alone (``Settings`` -> ``agent.secret_scope.get_secret``, which falls
    # through to the process environment when no profile scope is active, so a
    # key exported in this shell works for a single-profile run). Whether a key is
    # there is decided by the plugin's ``availability()`` in ``run_one``. Only a
    # dry run, which sends nothing, swaps in a placeholder so the API route can be
    # shown without any real key.
    if args.dry_run:
        plugin.settings.get_secret_str = (
            lambda name, default="": DRY_RUN_KEY if name == plugin.settings.API_KEY_ENV else default
        )

    rec = Recorder()
    install_api_hooks(plugin, rec, dry=args.dry_run, max_usd=args.max_usd,
                      allow_unknown=args.allow_unknown_cost, estimate_only=args.estimate_only)
    install_cli_hooks(plugin, rec, dry=args.dry_run, max_credits=args.max_credits,
                      no_cost_probe=args.no_cost_probe, estimate_only=args.estimate_only)

    log_path = None
    if can_spend:
        log_path = Path(args.log) if args.log else Path(args.hermes_home) / "higgsfield-live-smoke.jsonl"

    kinds = ("image", "video") if args.kind == "both" else (args.kind,)
    failures = 0
    for kind in kinds:
        with contextlib.suppress(KeyboardInterrupt):
            result = run_one(plugin, args, rec, args.route, kind, log_path)
            if not args.dry_run and not result.get("success"):
                failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
