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
