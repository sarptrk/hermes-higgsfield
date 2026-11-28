# Setup

The [README](../README.md) is the three-minute version. This page has the whole of it: requirements, install, the readiness check and both routes.

## Before you start

| | Requirement | Notes |
|---|---|---|
| Hermes | **0.23.4 or newer** | `requires_hermes` in `plugin.yaml`. |
| Python | **3.14** (tested) | `pyproject.toml` declares Hermes' own range (`>=3.11,<3.15`) and the code stays 3.11-compatible (ruff `target-version`), but CI tests 3.14 only: at Hermes v0.23.4, `ruamel.yaml` is declared only for 3.14, so Hermes itself does not start on a fresh 3.11 install. The plugin imports `requests` and `httpx`; `pyproject.toml` declares them with ranges that include Hermes' own pins, so installing the plugin does not move them. |
| Higgsfield account | One of the two routes | Cloud API key, or the CLI logged into a plan. |
| Higgsfield CLI | **Only for CLI mode** | `npm install -g @higgsfield/cli`; binary `higgsfield`. The argv was checked against 1.2.2. |
| Network | Outbound HTTPS | `api.higgsfield.ai` in API mode; the CLI's own endpoints in CLI mode. |

Install the CLI where Hermes runs. A container or a remote server needs its own copy and its own login.

## Install

```sh
hermes plugins install sarptrk/hermes-higgsfield
```

That clones the default branch into `~/.hermes/plugins/hermes-higgsfield/` and asks two questions: whether to install the plugin's Python dependencies, and whether to enable it. Answer yes to both. On a headless box, `--yes-deps --enable` answers them for you.

The name to enable is `higgsfield` (the manifest name), and the loader accepts the directory name too.

Once the plugin is listed in the Hermes catalog, `hermes plugins install higgsfield` does the same thing against the catalog's own pin, and `hermes plugins update higgsfield` re-reads it. Then select the backends and restart Hermes:

```sh
hermes config set image_gen.provider higgsfield
hermes config set video_gen.provider higgsfield
```

`hermes tools` lists the same choice as a **Higgsfield** row under Image Generation and Video Generation, with the API console link beside the key field. A running session keeps the providers it loaded at startup.

Without a key (on `auto` or `api`), or without the binary (on `cli`), the plugin still loads, shows up in the pickers and reports itself unavailable.

## Check readiness

```sh
hermes higgsfield status      # or /higgsfield status in a chat
```

It prints, one line each:

- **Route** the plugin would use (`api`, `cli` or `unavailable`) and why, plus the `auth_mode` setting.
- **API key:** `stored`, `not set`, or `unavailable — <secret_error>` when Hermes' secret scope cannot be read. The value is never printed, not even a mask — a mask over a partial key was how a broken credential used to look authenticated.
- **CLI binary:** the resolved path (from `cli_path` or `PATH`), or `(not found on PATH)`.
- **Image model** and **video model** that would run (under `auto`: `auto (picked per request)` plus a separate `pick (empty request): <id>` line), **both cost caps** (`$N.NN (API), N credits (CLI) per generation`) or `Cost cap: BROKEN — <reason>; every paid generation is refused until fixed` when a cap cannot be read, and the three timeouts.
- **CLI login**, only when the active route is `cli`: one free `higgsfield model list --json` probe, reported as `ready` or `not logged in` (with `could not verify: ...` when the probe could not answer), plus the probe's own detail after a dash. It never generates and never spends. An API-only box is not told about a login it cannot use.
- The configured `image_gen.provider` and `video_gen.provider`.
- Exactly one `Next: <command>` line last, chosen by what is actually missing: `hermes higgsfield setup` when nothing is configured, `npm install -g @higgsfield/cli` when `auth_mode: cli` is forced but the binary is missing, `higgsfield auth login` when the binary is there but logged out, `hermes higgsfield models` when the install is ready. Never more than one.

The API route is not probed on the network by `status`; a bad key shows up on the first generation as `auth_required`.

## Auth modes

One setting, `auth_mode`, picks the route: `auto` (default), `api` or `cli`. `auto` uses the API if a key is present and otherwise reports the plugin unavailable. It **never** falls back to the CLI, even when the binary is installed: the CLI's login is host-wide (shared by every Hermes profile on the machine, not profile-scoped), so using and billing it takes an explicit `auth_mode: cli` (`hermes higgsfield mode cli`, `/higgsfield mode cli`, or CLI in the setup wizard). When `auto` finds no key but a CLI, `status` says so and names that command. The choice is made offline, from a secret lookup and `shutil.which`; no network call and no subprocess.

If Hermes' secret scope is unavailable (a multiplexed session without a profile scope, `UnscopedSecretError`), `auto` and `api` report the route unavailable, again without falling back to the CLI. Forced `cli` still works.

| | **API** (`auth_mode: api`) | **CLI** (`auth_mode: cli`) |
|---|---|---|
| Billing | Prepaid USD wallet on Higgsfield Cloud | Your Higgsfield plan credits, at standard rates |
| Credential | `key_id:key_secret` from [console.higgsfield.ai](https://console.higgsfield.ai) | None given to the plugin; the CLI owns its own login |
| Stored as | `HIGGSFIELD_API_KEY`, read per request through Hermes' secret scope | Nothing stored by the plugin |
| How the plugin talks | HTTPS to `api.higgsfield.ai`, `Authorization: Key <key_i...et>` header | `higgsfield generate create ... --wait --json` as a subprocess |
| Cost control | `POST /estimate/<model-path>` before submitting; `max_cost_usd` | `higgsfield generate cost` before creating; `max_credits`, off by default |
| Unlimited / free generations | Not applicable; every call is billed | **No.** Unlimited and free generations are web-only |
| Needs a browser | No | Yes, once, for `higgsfield auth login` |
| Models | 35, listed in [Models](models.md) | 14 hand-checked ids (plus up to 76 discovered): 13 CLI `job_set_type` values and one alias |
| Best for | Servers, cron, unattended agents, a hard USD budget | People already paying for a Higgsfield plan |

### API mode, prepaid USD

1. Create an API key at [console.higgsfield.ai](https://console.higgsfield.ai) and copy it as `key_id:key_secret`. The wallet behind it is separate from any plan.
2. Run the wizard and choose API (`hermes higgsfield setup`), or enter the key in `hermes tools` under Image Generation, Higgsfield. The key lands in the profile's `.env` as `HIGGSFIELD_API_KEY` and is read per request through `agent.secret_scope.get_secret_str()`.
3. Pick an image model and a video model in the wizard, and say yes when it offers to set `image_gen.provider` and `video_gen.provider`.
4. Optional: cap the spend per generation.

   ```sh
   hermes config set plugins.entries.higgsfield.settings.max_cost_usd 0.50
   ```

5. Check it: `hermes higgsfield status`.

There is no `hermes auth` flow for Higgsfield: a plugin can only register an OAuth client against a vendor's own authorization server, and API keys are not OAuth. `hermes setup` does not offer the key either, which is why this ships `hermes higgsfield setup`.

### CLI mode, plan credits

1. Install the official CLI where Hermes runs: `npm install -g @higgsfield/cli`, then `higgsfield --version`.
2. Log in. This opens a browser and stores the session where the CLI keeps it: `higgsfield auth login`. On a server without a browser use the [tunnel recipe](#login-from-a-headless-server).
3. Select a workspace if the CLI says it has none:

   ```sh
   higgsfield workspace list
   higgsfield workspace set <workspace_id>
   ```

   `higgsfield workspace unset` bills your personal account instead of a team workspace. `higgsfield account status` should then show your plan and credit balance.
4. Run `hermes higgsfield setup` and choose CLI, or run `hermes higgsfield mode cli`. Either stores `auth_mode: cli`; `auto` never uses the CLI. The wizard checks the binary (honouring `cli_path`), probes whether the CLI is ready, and asks for the models.

The plugin never runs `higgsfield auth login` itself. If the CLI is not logged in, a generation fails with `workspace_missing` or `auth_required` and the fix in the message.

**Plan credits are spent by the CLI, at standard rates.** Every generation the plugin runs through the CLI, including one the agent starts on its own, deducts plan credits at Higgsfield's standard rates. Unlimited and free generations apply only on the higgsfield.ai website; they do not apply to the CLI, to MCP, or to anything an agent does. The Higgsfield Developer Terms apply to what you generate, and you are responsible for it. The CLI login is yours and host-wide: anything the agent generates is billed to the account (or the workspace from `higgsfield workspace set` / `HIGGSFIELD_WORKSPACE_ID`) that CLI is logged into, and every Hermes profile on the machine that sets `auth_mode: cli` uses that same login. It is not profile-scoped. `max_cost_usd` covers the API route only, so watch the first CLI runs yourself.

### Login from a headless server

`higgsfield auth login` is a browser OAuth flow that redirects to `http://localhost:8765/callback`. On a machine with no browser it writes a local `sign-in.html` (its meta-refresh holds the sign-in URL) and waits for a callback that never arrives unless you carry it back. An SSH tunnel does that.

```sh
# on your laptop
ssh -L 8765:localhost:8765 user@server

# in that session, on the server (no --port: see below)
higgsfield auth login
```

Open the URL from the printed `sign-in.html` in your **local** browser, approve on Higgsfield, and keep the SSH session open until the CLI reports success.

- Use the default port. Higgsfield's OAuth client only accepts the redirect `http://localhost:8765/callback`; with `--port <other>` the sign-in page fails with "The 'redirect_uri' parameter does not match any of the OAuth 2.0 Client's pre-registered redirect urls". Port 8765 must be free on both machines, or the CLI falls back to another port and fails the same way.
- Use `localhost` as the tunnel target, not `127.0.0.1`: the CLI listens on whatever `localhost` resolves to on the server, which is not always 127.0.0.1 (some Debian/Ubuntu images map it to 127.0.1.1). Then confirm with `higgsfield account status`. Generation afterwards needs no browser and no open port.

## Desktop app

The same package carries a desktop half, so the Hermes desktop app can install it in one go and
drive it without a terminal. It ships **disabled by default** — the agent-side plugin works on its
own, and the page only appears once you enable it in the app's Plugins settings. Enabled, it adds
a **Higgsfield** row to the sidebar (route `/higgsfield`) with a full page, not a right-pane tab:
the page opens on stats, and the generate form sits under them for the times you want to try
something by hand while the agent keeps doing the generation.

What the page does:

- **Shows readiness first.** Route, whether a key is stored, whether the CLI's login probe says
  `ready` (installed but not logged in is not ready), and which model each kind resolves to,
  `auto` included — all above the form, on the page itself.
- **Prices before it spends.** *Estimate* calls the same free pricing path the agent uses
  (`POST /estimate/<model>` on the API route, `higgsfield generate cost` on the CLI route) and
  shows the number. *Generate* stays disabled until an estimate is on screen.
- **Refuses to run on a stale promise.** The estimate is tied to the exact request and is
  single-use: change the prompt, model, aspect or duration and it must be priced again. A cap
  lowered after the estimate still refuses at generate time, because the caps are enforced in
  Python at the moment of the call, not in the renderer.
- **Never sees the key.** The backend reads it through the plugin's own secret scope; it is not
  returned to the renderer, not logged, and not present in the JavaScript.
- **Takes a full prompt.** The page accepts up to 4000 characters; longer is a 400 refusal. (The
  CLI's short text fields keep the 400-character limit.)
- **Reachable from the palette.** The `Higgsfield: generate image` palette command opens the page
  through the desktop's `host.navigate` and focuses the prompt; on a desktop without that API it
  logs a warning and changes nothing.

The page's backend (`dashboard/plugin_api.py`) is served by the plugin host under the plugin's own
namespace and reuses the same modules as the agent side — one implementation of the HTTP client,
one of the caps, one of the model catalog. It contacts nothing new: the same
`api.higgsfield.ai` requests, or the same local CLI, that a chat-triggered generation makes.
