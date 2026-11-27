# Scripts

Two scripts in `scripts/` are maintainer tooling for checking the plugin; the plugin never imports them, and they are not part of its runtime. Both find Hermes through `--hermes-src`, else `$HERMES_SRC`, else the installed `hermes_cli` package (`scripts/_hermes_src.py`), and exit with status 2 when none is found.

**`scripts/offline_e2e.py`** runs Hermes' real `image_generate` and `video_generate` tools against the real CLI binary with no network and no way to spend. It uses public Hermes surfaces only: `tools.registry.discover_builtin_tools()` and `registry.dispatch(...)`, the same handlers the agent's tool calls reach, and `hermes_cli.config.load_config()`. It refuses to run against the real Hermes home, points `HOME` and `XDG_CONFIG_HOME` at an empty directory so the CLI cannot be logged in, and expects a structured `workspace_missing` error from each of four calls (text and reference image, text and image-to-video) and no staging leftovers. It needs a throwaway Hermes home with the plugin enabled, `auth_mode` set to `cli` and the `higgsfield` binary on `PATH`:

```sh
HERMES_HOME=/path/to/throwaway-home python3 scripts/offline_e2e.py
```

**`scripts/live_smoke.py`** is a gated live test that drives the plugin's real providers with settings from a Hermes home's `config.yaml`. `--model auto` routes the run through `auto.choose` and prints the pick and its reason before pricing it, so the router can be exercised against the live catalog. Nothing runs unless you say so. The script never reads the API key itself: the plugin's own lookup (`agent.secret_scope.get_secret_str`) finds it, and with no profile scope active that falls through to the process environment, so for a single-profile run you export `HIGGSFIELD_API_KEY` in the shell. Whether a key is there is the plugin's own availability check; without one the API route is refused before any HTTP call. Only `--dry-run` uses a placeholder key, because it sends nothing. The key is never printed or logged. Flags: `--route api|cli`, `--kind image|video|both`, `--model`, `--prompt`, `--aspect-ratio`, `--start-image` (local image for edit or image-to-video), `--hermes-home`, `--dry-run`, `--estimate-only`, `--i-accept-spend` (required to generate), `--max-usd` (API, default 0.25, checked against the estimate before submitting), `--max-credits` (CLI, checked against `higgsfield generate cost`), `--allow-unknown-cost`, `--no-cost-probe`, `--log` (JSONL, one line per paid call, default `<HERMES_HOME>/higgsfield-live-smoke.jsonl`). The API runs recorded under [Tested against the live service](design.md#tested-against-the-live-service) follow this pattern:

```sh
# free: show exactly what would be sent, no HTTP, no subprocess
python3 scripts/live_smoke.py --route api --kind image --hermes-home "$HERMES_HOME" --dry-run

# free: price the call only
HIGGSFIELD_API_KEY=<key_id:key_secret> python3 scripts/live_smoke.py --route api --kind video \
  --model minimax/hailuo-2.3/standard/image-to-video --start-image ./source.png \
  --hermes-home "$HERMES_HOME" --estimate-only

# paid: one real generation, capped
HIGGSFIELD_API_KEY=<key_id:key_secret> python3 scripts/live_smoke.py --route api --kind video \
  --model minimax/hailuo-2.3/standard/image-to-video --start-image ./source.png \
  --prompt "Slow camera drift" --max-usd 0.35 --hermes-home "$HERMES_HOME" --i-accept-spend
```

The CLI route of the script has been tested only against a fake binary, never against a real login.
