"""JavaScript regression tests for the pane fixes (desktop audit D4/D5/D6/D8).

The plugin ships as plain ESM with no build step, so the tests run the real
``desktop/plugin.js`` in Node against tiny shims for ``@hermes/plugin-sdk`` and
``react``. A temporary copy of the module gains one ``export { ... }`` line so
the module-private helpers can be called directly; the shipped file is never
rewritten.

Every test here fails on 7b511c8 for the bug it names.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from _bootstrap import ROOT

PLUGIN = ROOT / "desktop" / "plugin.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(
    NODE is None, reason="these tests exercise desktop/plugin.js in node"
)

SDK = """
export const host = globalThis.__host
export const atom = value => ({
  get: () => value,
  set: next => {
    value = next
  },
})
export const useQuery = options =>
  typeof globalThis.__query === 'function' ? globalThis.__query(options) : globalThis.__query
export const useValue = value =>
  value && typeof value.get === 'function' ? value.get() : value
export const PANES_AREA = 'panes'
export const ROUTES_AREA = 'routes'
export const SIDEBAR_NAV_AREA = 'sidebarNav'
export const PALETTE_AREA = 'palette'
"""

REACT = """
export const useEffect = () => {}
export const useRef = value => ({ current: value })
// A test can start a state somewhere else by its initial value
// (`kind` is the only state that starts as 'image').
export const useState = initial => {
  const overrides = globalThis.__stateByInitial || {}
  if (typeof initial === 'string' && Object.hasOwn(overrides, initial)) {
    return [overrides[initial], () => {}]
  }
  return [typeof initial === 'function' ? initial() : initial, () => {}]
}
"""

JSX_RUNTIME = """
function withKey(props, key) {
  return key === undefined ? props : { ...props, key }
}
export function jsx(type, props, key) {
  return { type, props: withKey(props || {}, key) }
}
export const jsxs = jsx
"""

RUNNER = """
const args = JSON.parse(process.env.ARGS || '{}')
const which = process.env.CASE

if (which === 'error') {
  globalThis.__host = {}
  const mod = await import('./plugin.mjs')
  const out = args.messages.map(message => mod.errorText(new Error(message)))
  console.log(JSON.stringify(out))
}

if (which === 'readiness') {
  globalThis.__host = {}
  const mod = await import('./plugin.mjs')
  const out = args.statuses.map(status => {
    const info = mod.readinessInfo(status)
    return { label: info.label, detail: info.detail, ready: info.ready }
  })
  console.log(JSON.stringify(out))
}

if (which === 'open') {
  const calls = []
  globalThis.__host = { navigate: path => calls.push(path) }
  const mod = await import('./plugin.mjs')
  mod.openPlugin()
  console.log(JSON.stringify({ calls }))
}

if (which === 'register') {
  const seen = []
  globalThis.__host = {}
  const mod = await import('./plugin.mjs')
  mod.default.register({ register: contribution => seen.push(contribution) })
  console.log(JSON.stringify(seen.map(c => ({ id: c.id, area: c.area, data: c.data }))))
}

if (which === 'render') {
  globalThis.__host = {}
  globalThis.__stateByInitial = { image: args.kind }
  globalThis.__query = options => ({
    data: options.queryKey[1] === 'status' ? args.status : args.models,
    isLoading: false,
    isError: false,
  })
  const mod = await import('./plugin.mjs')
  mod.default.register({ register: () => {}, rest: () => Promise.resolve({}) })
  const selects = []
  const walk = node => {
    if (Array.isArray(node)) return node.forEach(walk)
    if (!node || typeof node !== 'object') return
    if (typeof node.type === 'function') return walk(node.type(node.props))
    if (node.type === 'select') selects.push(node.props.id)
    walk(node.props && node.props.children)
  }
  walk(mod.HiggsfieldPane({ page: true }))
  console.log(JSON.stringify(selects))
}


if (which === 'generate-state') {
  globalThis.__host = {}
  const mod = await import('./plugin.mjs')
  const out = args.statuses.map(status => ({
    in_flight: mod.generationInFlight(status),
    unknown: mod.unknownFromStatus(status),
    timeout_ms: mod.generateTimeoutMs(status),
  }))
  console.log(JSON.stringify(out))
}

if (which === 'display-status') {
  globalThis.__host = {}
  const mod = await import('./plugin.mjs')
  const shown = mod.statusForDisplay(args.live || null, args.status || null)
  console.log(
    JSON.stringify({
      in_flight: mod.generationInFlight(shown),
      same_as_status: shown === (args.status || null),
    }),
  )
}

if (which === 'guard') {
  globalThis.__host = {}
  const mod = await import('./plugin.mjs')
  console.log(JSON.stringify(args.cases.map(values => mod.generateGuard(values))))
}

if (which === 'reconcile') {
  globalThis.__host = {}
  const mod = await import('./plugin.mjs')
  const calls = []
  const rest = path => {
    calls.push(path)
    return Promise.resolve(args.status)
  }
  const out = await mod.reconcileGenerateFailure(new Error(args.error), rest)
  const inFlight =
    typeof mod.generationInFlight === 'function' ? mod.generationInFlight(out.status) : ''
  console.log(
    JSON.stringify({
      unknown: out.unknown,
      message: out.message,
      calls,
      status: out.status,
      in_flight: inFlight,
    }),
  )
}

if (which === 'render-generate') {
  globalThis.__host = {}
  globalThis.__stateByInitial = { image: 'image' }
  globalThis.__query = options => ({
    data: options.queryKey[1] === 'status' ? args.status : args.models,
    isLoading: false,
    isError: false,
  })
  const mod = await import('./plugin.mjs')
  mod.default.register({ register: () => {}, rest: () => Promise.resolve({}) })
  const buttons = []
  const strings = []
  const textOf = node => {
    if (typeof node === 'string' || typeof node === 'number') return String(node)
    if (Array.isArray(node)) return node.map(textOf).join('')
    if (!node || typeof node !== 'object') return ''
    return textOf(node.props && node.props.children)
  }
  const walk = node => {
    if (Array.isArray(node)) return node.forEach(walk)
    if (typeof node === 'string' || typeof node === 'number') {
      strings.push(String(node))
      return
    }
    if (!node || typeof node !== 'object') return
    if (typeof node.type === 'function') return walk(node.type(node.props))
    if (node.type === 'button') {
      buttons.push({
        text: textOf(node.props && node.props.children),
        disabled: Boolean(node.props && node.props.disabled),
        title: (node.props && node.props.title) || '',
      })
    }
    if (node.props) walk(node.props.children)
  }
  walk(mod.HiggsfieldPane({ page: true }))
  console.log(JSON.stringify({ buttons, strings, text: strings.join(' ') }))
}

if (which === 'not-configured') {
  globalThis.__host = {}
  const mod = await import('./plugin.mjs')
  const element = mod.NotConfigured({ commands: args.commands })
  const children = element.props.children
  const strings = children.filter(child => typeof child === 'string')
  const spans = children
    .filter(child => child && child.type === 'span')
    .map(child => child.props.children)
  console.log(JSON.stringify({ strings, spans }))
}
"""


def _harness(tmp_path: Path, exports: list[str]) -> Path:
    root = tmp_path / "js-harness"
    sdk = root / "node_modules" / "@hermes" / "plugin-sdk"
    sdk.mkdir(parents=True)
    (sdk / "package.json").write_text(
        json.dumps({"name": "@hermes/plugin-sdk", "type": "module", "main": "index.js"})
    )
    (sdk / "index.js").write_text(SDK)
    react = root / "node_modules" / "react"
    react.mkdir(parents=True)
    (react / "package.json").write_text(
        json.dumps(
            {
                "name": "react",
                "type": "module",
                "exports": {".": "./index.js", "./jsx-runtime": "./jsx-runtime.js"},
            }
        )
    )
    (react / "index.js").write_text(REACT)
    (react / "jsx-runtime.js").write_text(JSX_RUNTIME)
    source = PLUGIN.read_text()
    source += "\nexport { " + ", ".join(exports) + " }\n"
    (root / "plugin.mjs").write_text(source)
    (root / "runner.mjs").write_text(RUNNER)
    return root


def _run(tmp_path: Path, case: str, args: dict, exports: list[str]):
    assert NODE is not None
    root = _harness(tmp_path, exports)
    env = {**os.environ, "CASE": case, "ARGS": json.dumps(args)}
    result = subprocess.run(
        [NODE, str(root / "runner.mjs")],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        cwd=root,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_a_logged_out_cli_is_never_called_ready(tmp_path):
    infos = _run(
        tmp_path,
        "readiness",
        {
            "statuses": [
                {
                    "ok": True,
                    "ready": True,
                    "route": "cli",
                    "cli_logged_in": True,
                    "cli_detail": "",
                },
                {
                    "ok": True,
                    "ready": False,
                    "route": "cli",
                    "cli_logged_in": False,
                    "cli_detail": "The CLI probe said: not logged in.",
                },
                {"ok": True, "ready": True, "route": "api", "cli_logged_in": None},
            ]
        },
        ["readinessInfo"],
    )
    assert [info["label"] for info in infos] == [
        "CLI ready",
        "CLI installed, not logged in",
        "API key stored",
    ]
    assert infos[1]["detail"] == "The CLI probe said: not logged in."
    assert infos[1]["ready"] is False


def test_a_host_http_error_shows_its_message(tmp_path):
    body = json.dumps(
        {
            "ok": False,
            "error": {
                "type": "cost_limit",
                "message": "This request costs 0.4 USD, above max_cost_usd 0.1.",
                "hint": "Raise the cap or pick a cheaper model.",
            },
        }
    )
    messages = _run(
        tmp_path,
        "error",
        {"messages": [f"409: {body}", f"500: {body}"]},
        ["errorText"],
    )
    expected = (
        "This request costs 0.4 USD, above max_cost_usd 0.1. "
        "Raise the cap or pick a cheaper model."
    )
    assert messages == [expected, expected]


def test_a_renderer_wrapped_host_error_shows_its_message(tmp_path):
    body = json.dumps(
        {
            "ok": False,
            "error": {
                "type": "estimate_stale",
                "message": "The price changed; estimate again.",
                "hint": "",
            },
        }
    )
    wrapped = (
        "Error invoking remote method 'hermes:api': "
        f"Error: 409: {body}"
    )
    messages = _run(tmp_path, "error", {"messages": [wrapped]}, ["errorText"])
    assert messages == ["The price changed; estimate again."]
    assert '{"ok"' not in messages[0]


def test_a_generate_refusal_never_renders_raw_json(tmp_path):
    body = json.dumps(
        {
            "ok": False,
            "error": {
                "type": "invalid_input",
                "message": "prompt is required",
                "hint": "",
            },
        }
    )
    messages = _run(
        tmp_path, "error", {"messages": [f"400: {body}", "connection reset"]},
        ["errorText"],
    )
    assert messages[0] == "prompt is required"
    assert messages[1] == "connection reset"


def test_a_detail_body_still_reads_as_text(tmp_path):
    body = json.dumps({"ok": False, "detail": "the estimate expired"})
    messages = _run(tmp_path, "error", {"messages": [f"409: {body}"]}, ["errorText"])
    assert messages == ["the estimate expired"]


def test_the_palette_command_opens_the_page_and_never_toggles_the_sidebar(tmp_path):
    calls = _run(tmp_path, "open", {}, ["openPlugin"])
    assert calls == {"calls": ["/higgsfield"]}
    assert "view.toggleRightSidebar" not in PLUGIN.read_text()


def test_not_configured_renders_no_literal_key(tmp_path):
    rendered = _run(
        tmp_path,
        "not-configured",
        {"commands": [{"label": "Configure a route:", "command": "hermes x"}]},
        ["NotConfigured"],
    )
    assert not [text for text in rendered["strings"] if text.startswith("label-")]
    assert rendered["spans"] == ["Configure a route:"]


def test_the_desktop_half_registers_a_page_and_a_sidebar_row_not_a_pane(tmp_path):
    seen = _run(tmp_path, "register", {}, [])
    areas = {item["area"]: item for item in seen}
    assert areas["routes"]["data"] == {"path": "/higgsfield"}
    assert areas["sidebarNav"]["data"] == {
        "path": "/higgsfield",
        "label": "Higgsfield",
        "codicon": "sparkle",
    }
    assert "panes" not in areas


def test_the_desktop_half_adds_no_status_bar_item(tmp_path):
    # Readiness lives on the page's Route card; a status-bar chip only
    # duplicated it in the app's bottom bar.
    seen = _run(tmp_path, "register", {}, [])
    assert sorted(item["area"] for item in seen) == ["palette", "routes", "sidebarNav"]


READY_STATUS = {"ok": True, "ready": True, "route": "api", "key_stored": True}
TWO_KIND_CATALOGUE = {
    "image": {
        "models": [{"id": "soul-standard", "display": "Soul Standard", "aspect_ratios": ["1:1"]}],
        "active": "soul-standard",
    },
    "video": {
        "models": [{"id": "hailuo-2.3-t2v", "display": "Hailuo 2.3", "durations": [6]}],
        "active": "hailuo-2.3-t2v",
    },
}


@pytest.mark.parametrize(
    ("kind", "shown", "hidden"),
    [("image", "image-model", "video-model"), ("video", "video-model", "image-model")],
)
def test_the_page_shows_only_the_model_select_for_what_is_being_made(
    tmp_path, kind, shown, hidden
):
    # An image request never reads the video pick (and the reverse), so a
    # second model select only suggested that both apply.
    selects = _run(
        tmp_path,
        "render",
        {"kind": kind, "status": READY_STATUS, "models": TWO_KIND_CATALOGUE},
        ["HiggsfieldPane"],
    )
    assert "kind" in selects
    assert shown in selects
    assert hidden not in selects, f"{hidden} is rendered while making: {kind}"


# -- F2: the pane knows about the server's lock, deadline and unknown state ---


def test_the_client_timeout_comes_from_the_server_with_a_safe_fallback(tmp_path):
    states = _run(
        tmp_path,
        "generate-state",
        {
            "statuses": [
                {"ok": True, "generate_timeout_ms": 1800000},
                {"ok": True, "generate_timeout_ms": 1500000},
                {"ok": True},
                None,
            ]
        },
        ["generationInFlight", "unknownFromStatus", "generateTimeoutMs"],
    )
    # 2_100_000 ms is the fallback: it covers the API path's summed phases
    # (1941 s), which is longer than the old 1_800_000 ms guess (G6).
    assert [state["timeout_ms"] for state in states] == [
        1800000,
        1500000,
        2100000,
        2100000,
    ]


def test_the_pane_reads_the_in_flight_lock_and_the_unknown_record(tmp_path):
    states = _run(
        tmp_path,
        "generate-state",
        {
            "statuses": [
                {},
                {"in_flight": {"model": "soul", "started_at": "2026-11-28T10:00:00Z"}},
                {
                    "unknown": {
                        "model": "recraft/x",
                        "price": "$0.21",
                        "request_id": "rq_9",
                        "at": "2026-11-28T10:00:00Z",
                    }
                },
                {"unknown": None, "in_flight": None},
            ]
        },
        ["generationInFlight", "unknownFromStatus", "generateTimeoutMs"],
    )
    assert states[1]["in_flight"] == "soul (started 2026-11-28T10:00:00Z)"
    assert states[2]["unknown"]["request_id"] == "rq_9"
    assert states[3]["unknown"] is None


def test_generate_is_blocked_while_a_paid_generation_runs_or_is_unconfirmed(tmp_path):
    ready = {"fresh": True, "allowed": True, "prompt": "a cat"}
    cases = [
        {**ready, "inFlight": "soul (started 10:00)"},
        {**ready, "waitingForConfirm": True},
        ready,
        {**ready, "fresh": False},
    ]
    guards = _run(tmp_path, "guard", {"cases": cases}, ["generateGuard"])
    assert guards[0]["canGenerate"] is False
    assert "already running: soul" in guards[0]["reason"]
    assert guards[1]["canGenerate"] is False
    assert "dashboard" in guards[1]["reason"]
    assert guards[2] == {"canGenerate": True, "reason": "Generate this priced request"}
    assert guards[3]["canGenerate"] is False


def test_a_timeout_re_reads_status_instead_of_showing_a_plain_error(tmp_path):
    status = {
        "ok": True,
        "in_flight": {"model": "soul", "started_at": "2026-11-28T10:00:00Z"},
        "unknown": {
            "model": "soul",
            "price": "$0.094 USD",
            "request_id": "rq_9",
            "at": "2026-11-28T10:00:00Z",
        },
    }
    out = _run(
        tmp_path,
        "reconcile",
        {"error": "connection reset by peer", "status": status},
        ["reconcileGenerateFailure"],
    )
    assert out["calls"] == ["/status"]
    assert out["unknown"]["request_id"] == "rq_9"
    assert out["message"] == ""


def test_a_4xx_refusal_is_shown_without_re_reading_status(tmp_path):
    body = json.dumps(
        {
            "ok": False,
            "error": {
                "type": "invalid_input",
                "message": "prompt is required",
                "hint": "",
            },
        }
    )
    out = _run(
        tmp_path,
        "reconcile",
        {"error": f"409: {body}", "status": {"ok": True}},
        ["reconcileGenerateFailure"],
    )
    assert out["calls"] == []
    assert out["message"] == "prompt is required"
    assert out["unknown"] is None


def test_the_pane_shows_the_lock_and_disables_generate(tmp_path):
    rendered = _run(
        tmp_path,
        "render-generate",
        {
            "status": {
                **READY_STATUS,
                "in_flight": {"model": "soul", "started_at": "2026-11-28T10:00:00Z"},
            },
            "models": TWO_KIND_CATALOGUE,
        },
        ["HiggsfieldPane", "generationInFlight", "unknownFromStatus", "generateTimeoutMs", "generateGuard"],
    )
    generate = next(button for button in rendered["buttons"] if button["text"] == "Generate")
    assert generate["disabled"] is True
    assert "A paid generation is already running: soul" in rendered["text"]


def test_the_pane_shows_the_unknown_request_and_a_confirm_control(tmp_path):
    rendered = _run(
        tmp_path,
        "render-generate",
        {
            "status": {
                **READY_STATUS,
                "unknown": {
                    "model": "recraft/x",
                    "price": "$0.21",
                    "request_id": "rq_9",
                    "at": "2026-11-28T10:00:00Z",
                },
            },
            "models": TWO_KIND_CATALOGUE,
        },
        ["HiggsfieldPane", "generationInFlight", "unknownFromStatus", "generateTimeoutMs", "generateGuard"],
    )
    assert "rq_9" in rendered["text"]
    assert "recraft/x" in rendered["text"] and "$0.21" in rendered["text"]
    assert "Higgsfield dashboard" in rendered["text"]
    confirm = [button for button in rendered["buttons"] if "I checked" in button["text"]]
    assert len(confirm) == 1
    assert confirm[0]["disabled"] is False
    generate = next(button for button in rendered["buttons"] if button["text"] == "Generate")
    assert generate["disabled"] is True


# -- G5: the reconciled status reaches the pane ------------------------------


def test_a_timeout_with_a_live_lock_returns_the_status_and_disables_generate(tmp_path):
    """The re-read `/status` must travel back: an in-flight job is not a retry."""
    status = {
        "ok": True,
        "in_flight": {"model": "soul", "started_at": "2026-11-28T10:00:00Z"},
        "unknown": None,
    }
    out = _run(
        tmp_path,
        "reconcile",
        {"error": "timeout of 1500000ms exceeded", "status": status},
        ["reconcileGenerateFailure", "generationInFlight"],
    )
    assert out["calls"] == ["/status"]
    assert out["status"]["in_flight"]["model"] == "soul"
    assert out["in_flight"] == "soul (started 2026-11-28T10:00:00Z)"
    assert out["unknown"] is None
    assert "still running on the backend" in out["message"]
    # Never the client's own error text: that invites a second click.
    assert out["message"] != "timeout of 1500000ms exceeded"


def test_estimate_is_disabled_while_a_paid_generation_runs(tmp_path):
    rendered = _run(
        tmp_path,
        "render-generate",
        {
            "status": {
                **READY_STATUS,
                "in_flight": {"model": "soul", "started_at": "2026-11-28T10:00:00Z"},
            },
            "models": TWO_KIND_CATALOGUE,
        },
        ["HiggsfieldPane", "generationInFlight", "unknownFromStatus", "generateTimeoutMs", "generateGuard"],
    )
    estimate = next(button for button in rendered["buttons"] if button["text"] == "Estimate")
    assert estimate["disabled"] is True
    assert "already running" in estimate["title"]
    generate = next(button for button in rendered["buttons"] if button["text"] == "Generate")
    assert generate["disabled"] is True


# -- 0.3.1: a reconciled snapshot must not lock Generate forever -------------


def _stamped(status, at):
    return {**status, "served_at": at}


def test_a_finished_job_unlocks_once_status_is_newer_than_the_snapshot(tmp_path):
    """The reconciliation snapshot is a photograph; /status keeps moving.

    Preferring the photograph forever left Generate disabled after the job had
    finished, with no way back except a reload.
    """
    live = _stamped(
        {"ok": True, "in_flight": {"model": "soul", "started_at": "2026-11-28T09:59:00Z"}, "unknown": None},
        "2026-11-28T10:00:00Z",
    )
    done = _stamped({**READY_STATUS, "in_flight": None}, "2026-11-28T10:00:05Z")
    out = _run(
        tmp_path,
        "display-status",
        {"live": live, "status": done},
        ["statusForDisplay", "generationInFlight"],
    )
    assert out["in_flight"] == ""
    assert out["same_as_status"] is True


def test_an_older_answer_never_overrides_the_snapshot(tmp_path):
    """The polled answer can be a cache from before the submit: it must not
    unlock a job the reconciliation just saw running."""
    live = _stamped(
        {"ok": True, "in_flight": {"model": "soul", "started_at": "2026-11-28T09:59:00Z"}, "unknown": None},
        "2026-11-28T10:00:05Z",
    )
    stale = _stamped({**READY_STATUS, "in_flight": None}, "2026-11-28T10:00:00Z")
    out = _run(
        tmp_path,
        "display-status",
        {"live": live, "status": stale},
        ["statusForDisplay", "generationInFlight"],
    )
    assert out["in_flight"] == "soul (started 2026-11-28T09:59:00Z)"
    assert out["same_as_status"] is False


def test_a_newer_in_flight_answer_locks_whatever_the_snapshot_says(tmp_path):
    live = _stamped({"ok": True, "in_flight": None, "unknown": None}, "2026-11-28T10:00:00Z")
    running = _stamped(
        {
            **READY_STATUS,
            "in_flight": {"model": "wan-3.0", "started_at": "2026-11-28T10:05:00Z"},
        },
        "2026-11-28T10:00:09Z",
    )
    out = _run(
        tmp_path,
        "display-status",
        {"live": live, "status": running},
        ["statusForDisplay", "generationInFlight"],
    )
    assert out["in_flight"] == "wan-3.0 (started 2026-11-28T10:05:00Z)"


def test_an_unstamped_answer_falls_to_the_polled_status(tmp_path):
    """Same version on both sides, so an unstamped answer only appears in a
    hand-written payload; the lock is the worse failure, so it does not win."""
    live = {"ok": True, "in_flight": {"model": "soul", "started_at": "2026-11-28T09:59:00Z"}, "unknown": None}
    plain = {**READY_STATUS, "in_flight": None}
    out = _run(
        tmp_path,
        "display-status",
        {"live": live, "status": plain},
        ["statusForDisplay", "generationInFlight"],
    )
    assert out["in_flight"] == ""
    assert out["same_as_status"] is True


def test_the_snapshot_is_still_shown_when_status_has_no_answer_yet(tmp_path):
    live = _stamped(
        {"ok": True, "in_flight": {"model": "soul", "started_at": "2026-11-28T09:59:00Z"}, "unknown": None},
        "2026-11-28T10:00:00Z",
    )
    out = _run(
        tmp_path,
        "display-status",
        {"live": live, "status": None},
        ["statusForDisplay", "generationInFlight"],
    )
    assert out["in_flight"] == "soul (started 2026-11-28T09:59:00Z)"


def test_the_pane_actually_uses_the_newer_status_rule():
    """The tests above prove the rule; this proves the pane applies it.

    Without the call site the helper is dead code and the old preference comes
    back silently.
    """
    source = PLUGIN.read_text()
    assert "const currentStatus = statusForDisplay(liveStatus, status)" in source
    assert "const currentStatus = liveStatus || status" not in source
