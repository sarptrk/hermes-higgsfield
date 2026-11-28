![hermes-higgsfield: Higgsfield image and video generation for Hermes Agent](assets/banner.jpg)

# hermes-higgsfield

[![License: MIT](assets/badges/license.svg)](LICENSE) [![Python 3.14](assets/badges/python.svg)](docs/setup.md#before-you-start) [![Hermes >=0.23.4](assets/badges/hermes.svg)](https://github.com/NousResearch/hermes-agent) [![Version 0.3.0](assets/badges/version.svg)](CHANGELOG.md) [![Status: beta](assets/badges/status.svg)](docs/design.md#status)

A Higgsfield backend for Hermes' native `image_generate` and `video_generate` tools. It adds no new tools: the agent calls the tools it already has, and Higgsfield runs the generation. Two routes: the Cloud API (prepaid USD, API key) or the official `higgsfield` CLI (plan credits). `auto` picks a model per request, and cost caps bound every generation: an over-cap model is skipped for a cheaper one that fits, and nothing is billed unless the priced request fits under the cap.

What you get:

- Text-to-image, image editing with a source image, text-to-video and image-to-video, on both routes.
- 35 API model paths and 14 hand-checked CLI ids, plus up to 76 discovered from the CLI's own list.
- `auto`: a model chosen per request by what it needs, then by price, with `auto_reason` on every result.
- Cost caps on both routes: `max_cost_usd` in USD, `max_credits` in plan credits.
- Models set once in `hermes tools` or with `/higgsfield model`.
- An optional desktop page (**Higgsfield** in the sidebar), disabled by default.

Everything else is in [docs/](docs/README.md): setup, both model catalogs, `auto`, discovery, configuration, troubleshooting, design and scripts.

![Hailuo 2.3 image-to-video, 6 s, boomerang loop](assets/demo.gif)

*A still made with `higgsfield-ai/soul/standard` ($0.094), animated with `minimax/hailuo-2.3/standard/image-to-video` for 6 s ($0.28), shown as a 400 px boomerang loop. Both made by this plugin.*

## Install

```sh
hermes plugins install sarptrk/hermes-higgsfield
```

That clones the default branch into `~/.hermes/plugins/hermes-higgsfield/` and asks two questions: whether to install the plugin's Python dependencies, and whether to enable it. Answer yes to both; on a headless box, `--yes-deps --enable` answers them for you. The name to enable is `higgsfield`.

Once the plugin is in the Hermes catalog, `hermes plugins install higgsfield` does the same thing against the catalog's own pin, and `hermes plugins update higgsfield` re-reads it. Then select the backends and restart Hermes:

```sh
hermes config set image_gen.provider higgsfield
hermes config set video_gen.provider higgsfield
```

Without a key (on `auto` or `api`), or without the binary (on `cli`), the plugin still loads, shows up in the pickers and reports itself unavailable.

Requirements: Hermes 0.23.4 or newer and Python 3.14 (tested); the full table is under [Before you start](docs/setup.md#before-you-start). A container or a remote server needs its own copy of the CLI and its own login.

## Setup

Pick a route.

### API route (prepaid USD)

Create a key at [console.higgsfield.ai](https://console.higgsfield.ai) and copy it as `key_id:key_secret`. Run `hermes higgsfield setup` and choose API, or enter the key in `hermes tools` under Image Generation, Higgsfield. The key lands in the profile's `.env` as `HIGGSFIELD_API_KEY` and is read per request through Hermes' secret scope. Secrets are not set with `hermes config set`; use `hermes higgsfield setup` or `hermes tools`.

### CLI route (plan credits)

Install the official CLI where Hermes runs (`npm install -g @higgsfield/cli`), then `higgsfield auth login`. On a server without a browser use the [SSH tunnel recipe](docs/setup.md#login-from-a-headless-server). The plugin never runs the login itself. Then `hermes higgsfield mode cli` (or choose CLI in the wizard); `auto` never uses the CLI.

### Check it

`hermes higgsfield setup` walks route, credential, models and provider selection. `hermes higgsfield doctor` is a free preflight: one line per check with its fix. `hermes higgsfield status` prints the route it would use and why.

## Usage

Ask Hermes for an image or a video the way you always do.

```python
image_generate(prompt="A ceramic mug on a concrete bench, morning light", aspect_ratio="portrait")
image_generate(prompt="Same scene at night, single warm lamp", image_url="~/shots/mug.png")
video_generate(prompt="Waves breaking on a pier at dusk", duration=6, aspect_ratio="16:9", resolution="1080p")
```

- The first call makes a still. The second edits the file at `~/shots/mug.png`, which is uploaded first on the API route. Aspect ratios the model lacks snap to the nearest one it offers.
- The video call downloads the finished file into the Hermes media cache and returns the path in the usual result dict, with `success`, `video`, `modality`, `model` and `extra`. Images are downloaded the same way.
- A source image may be a public `http(s)` URL, a `data:` URI or a local file path.

A model is a setting, not a per-request argument. `hermes higgsfield model image <id>` (or `/higgsfield model image <id>`) sets it; `image_gen.model` / `video_gen.model` in `hermes tools` wins over it. Set `auto` (`/higgsfield model image auto`) and the plugin picks per request by need, then price, and says why in `auto_reason`. Details: [Models](docs/models.md), [`auto`](docs/auto.md).

## Costs and caps

Every generation is billed: to the API wallet in USD in API mode, to your plan credits in CLI mode. Hermes asks for no approval, and a run that times out locally may still finish and be billed. The plugin never re-sends a submit whose answer it did not see.

`max_cost_usd` (API) and `max_credits` (CLI) never let a generation be submitted above the cap: an over-cap model is skipped under `auto`, and otherwise the generation is refused before anything is uploaded, submitted or created. Both fail closed when a price cannot be read, and both are off by default.

```sh
hermes config set plugins.entries.higgsfield.settings.max_cost_usd 0.50
```

### CLI credit cap

On the CLI route the cap is checked with a free `higgsfield generate cost` call for the same arguments, so the price checked and the price charged are the same number. A cap at `0` makes no price call. Full rules: [Costs](docs/configuration.md#costs).

## Commands

| Command | What it does |
|---|---|
| `hermes higgsfield status` | Route, credential state, models, caps and timeouts, plus one `Next:` line |
| `hermes higgsfield doctor [--refresh]` | Free preflight, one line per check with its fix; exit 1 when a line is broken |
| `hermes higgsfield models [image\|video] [--refresh]` | The ids the active route exposes, with what each accepts |
| `hermes higgsfield model <image\|video> <id>` | Set the model for that kind, or `auto` |
| `hermes higgsfield mode <api\|cli\|auto>` | Set `auth_mode` and print the route it resolves to |
| `hermes higgsfield auto explain <image\|video> [...]` | Show how `auto` would choose; sends nothing |
| `hermes higgsfield setup` | The wizard: route, credential, models, providers |

Every `/higgsfield ...` command works in a chat too. Full descriptions: [Commands](docs/models.md#commands).

## Desktop app

The same package carries a desktop page that ships disabled by default; enable it in the app's Plugins settings and it appears in the sidebar. It leads with readiness and the active models, prices a call with the same free estimate path before it generates, ties that estimate to the exact request, and never sees the API key. Details: [Desktop app](docs/setup.md#desktop-app).

## Troubleshooting

| What you see | Cause | Fix |
|---|---|---|
| `auth_required` | Key missing, malformed or revoked, or the CLI not logged in | `hermes higgsfield setup` for the key; `higgsfield auth login` for the CLI |
| `workspace_missing` / `No workspace selected.` | Not logged in, or logged in with no workspace | `higgsfield auth login`, then `higgsfield workspace list` and `workspace set <id>` |
| `plan_required` | Free trial: it covers only Higgsfield's MCP server, not CLI generation | A paid plan, or the API route |
| `cost_limit` | A cap refused the job | Raise the cap, pick a cheaper model, or set it to `0`; nothing was submitted |
| `insufficient_balance` | API wallet empty | Top up in `console.higgsfield.ai` |
| `invalid_input` | Bad argument, a blank prompt, a source image sent to a text-only model, or too many images | Read the message: it names a model that can do the job or the limit exceeded |
| `rate_limited` | Too many requests | Wait out `Retry-After`; the plugin retries 429 itself, three attempts, and 503 on a submit |
| `timeout` | A deadline passed; a timed-out submit is never re-sent | Raise the timeouts, and check the dashboard before retrying |
| `model_not_found` | The service has no model at that path | `hermes higgsfield models` for the ids this plugin knows |

The full table, with every error type: [Troubleshooting](docs/troubleshooting.md).

## Disclosure

- **Network, API mode.** HTTPS to `api.higgsfield.ai`, never following a redirect: submit, status poll, cost estimate and the presigned upload request. Uploads go to the URL Higgsfield returns, without credentials, over `https` only and without following redirects. A public `http(s)` reference is fetched by Higgsfield. The result is downloaded from the returned URL, on whichever host it names, without the key. The key itself is sent only over `https` to `api.higgsfield.ai`, and a `status_url` on another host or over plain `http` is not followed, so polling stays on `api.higgsfield.ai`. No other hosts are contacted: the upload and result hosts are chosen by Higgsfield and reached without the key.
- **Network, CLI mode.** The plugin runs the `higgsfield` binary; the CLI talks to Higgsfield's own endpoints. `http(s)` references are fetched by Hermes' SSRF-safe downloader into a temporary file.
- **Desktop.** The page talks only to the plugin's local dashboard route, reuses the same client, catalog and cap checks as the agent side, never returns the API key to the renderer, and caches its login probe in memory for 60 s.
- **Subprocess.** One `higgsfield` process per CLI generation, plus the free `model list --json` readiness probe (also run by the desktop page's `/status` on the CLI route), the discovery calls (`model list`, `--version`, `model get <id>`), `generate cost` when `max_credits` is set, and one `generate cost` for every desktop Estimate on the CLI route, with or without `max_credits`. Each has a hard timeout and stdin closed. Nothing spawns from import, the capability report or the default model.
- **Child environment.** An allowlist, not a copy of yours: `PATH`, `HOME`, `TMPDIR`, locale, `TZ`, `TERM`, `USER`, `XDG_CONFIG_HOME`, the CLI's own config pointers when you set them, proxies, and `SSL_CERT_FILE` / `SSL_CERT_DIR`. `HIGGSFIELD_API_KEY` and every other key or token variable are withheld. The plugin sets `HIGGSFIELD_DISABLE_TELEMETRY=1`, `HIGGSFIELD_NO_UPDATE_CHECK=1` and `NO_COLOR=1`.
- **What is sent.** The prompt, the parameters you set, the model's own catalog defaults where its spec fixes them, and any source images. Nothing goes to the plugin author, and the plugin has no telemetry.
- **Spend.** Every generation is billed immediately, with no approval prompt. `max_cost_usd` and `max_credits` refuse an over-cap generation before it is submitted; both are off by default. `auto` costs nothing extra: it chooses offline from the catalog in hand. The desktop pane runs one paid generation at a time and makes an unclear outcome sticky until you check the Higgsfield dashboard (see [Costs](docs/configuration.md#costs)).
- **Credentials.** `HIGGSFIELD_API_KEY` is read through `agent.secret_scope.get_secret_str()`, never logged, cached to disk or written into the repository. Setup writes it to the profile's `.env` through Hermes' own helper. The CLI's credential stays with the CLI.
- **Files.** Results land in the Hermes media cache. A local reference path is resolved and checked against Hermes' file-safety guard, then read and uploaded (API) or handed to the CLI. On the CLI route, `data:` and `http(s)` references become temporary files under `TMPDIR`, removed after the call. On the API route nothing is staged on disk.
- **Local state.** Two files under `<hermes home>/cache/higgsfield/`: `cli-models.json` (the model list and schemas, CLI version, fetch time) and `cli-readiness.json` (the last probe, good for 300 s). No prompt, image or credential goes into either, and deleting them costs one free refresh.
- **Nothing else.** No shell commands beyond the CLI subprocess, no background processes, no file reads beyond those two caches, Hermes' own config and profile secret (through its helpers) and the reference images you pass, no core overrides, and **no self-update**.

## Links

- [Documentation index](docs/README.md)
- [Changelog](CHANGELOG.md)
- [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)
- [License](LICENSE), MIT

Not affiliated with, endorsed by, or supported by Higgsfield. Higgsfield, Soul and the model names used above are the property of their respective owners.
