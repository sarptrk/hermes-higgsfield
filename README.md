![hermes-higgsfield: Higgsfield image and video generation for Hermes Agent](assets/banner.jpg)

# hermes-higgsfield

Higgsfield image and video generation as a native Hermes backend, through the Cloud API on prepaid USD or through the official Higgsfield CLI on your plan credits.

[![License: MIT](assets/badges/license.svg)](LICENSE) [![Python 3.14](assets/badges/python.svg)](#before-you-start) [![Hermes >=0.23.4](assets/badges/hermes.svg)](https://github.com/NousResearch/hermes-agent) [![Version 0.2.0](assets/badges/version.svg)](CHANGELOG.md) [![Status: beta](assets/badges/status.svg)](#limits-and-status)

## At a glance

- **What it is:** an image provider and a video provider named `higgsfield` for Hermes's own `image_generate` and `video_generate` tools. It adds no tools.
- **Two routes:** the **API** (`HIGGSFIELD_API_KEY`, prepaid USD) and the **CLI** (the official `higgsfield` binary, your plan credits). `auth_mode` picks one; the default `auto` uses the API key only and never the CLI.
- **Model catalogs:** 14 hand-checked CLI ids and 35 hand-checked API paths (10 image, 25 video), plus — beside them — `auto`, a router entry that picks per request. On the CLI route the ids the CLI itself lists: 76 of the 125 listed on 2026-11-27, narrowing to the 49 whose own schemas the plugin can drive once every schema has been read. Both numbers follow the live list; the cache lasts 24 hours. See [Model discovery (CLI route)](#model-discovery-cli-route).
- **Billing:** every generation is billed immediately, with no approval prompt from Hermes. `max_cost_usd` is a per-generation guard on the API route, `max_credits` the same in plan credits on the CLI route; both are off by default.
- **Switching models:** the agent does not choose models per request. You set one in `hermes tools` (Hermes' `image_gen.model` / `video_gen.model`, which wins) or with `/higgsfield model image|video <id>`, or you set it to `auto` and the plugin picks per request — by need, then price, refusing rather than downgrading — and says why: an `auto` result carries `auto_reason`. See [precedence](#switching-models-in-chat) and [`auto`](#auto-the-model-that-picks-itself).
- **Desktop app:** the same package carries a pane (readiness, models, estimate-then-generate, media inline) that ships disabled by default. See [Desktop app](#desktop-app).
- **Disclosure:** network, subprocess, file and credential behaviour is listed under [Disclosure](#disclosure).

## Contents

- [At a glance](#at-a-glance) · [What it makes](#what-it-makes)
- [Quickstart](#quickstart)
- [Auth modes](#auth-modes) · [Usage](#usage)
- [Models](#models)
- [Desktop app](#desktop-app) · [Configuration](#configuration)
- [Costs](#costs) · [Troubleshooting](#troubleshooting)
- [Limits and status](#limits-and-status)
- [Design notes](#design-notes) · [Disclosure](#disclosure)
- [Scripts](#scripts) · [Roadmap](#roadmap)
- [Contributing](#contributing) · [License](#license)

## What it makes

![Hailuo 2.3 image-to-video, 6 s, boomerang loop](assets/demo.gif)

*A still made with `higgsfield-ai/soul/standard` ($0.094), animated with `minimax/hailuo-2.3/standard/image-to-video` for 6 s ($0.28), shown as a 400 px boomerang loop. Both made by this plugin.*

Text-to-image, image editing with a source image, text-to-video and image-to-video, on both routes. Output is downloaded into the Hermes media cache and returned in the usual result dict (`success`, `image` or `video`, `modality`, `model`, `extra`), so switching providers does not change how the agent handles a result.

## Quickstart

### Before you start

| | Requirement | Notes |
|---|---|---|
| Hermes | **0.23.4 or newer** | `requires_hermes` in `plugin.yaml`. |
| Python | **3.14** (tested) | `pyproject.toml` declares Hermes' own range (`>=3.11,<3.15`) and the code stays 3.11-compatible (ruff `target-version`), but CI tests 3.14 only: at Hermes v0.23.4, `ruamel.yaml` is declared only for 3.14, so Hermes itself does not start on a fresh 3.11 install. The plugin imports `requests` and `httpx`; `pyproject.toml` declares them with ranges that include Hermes' own pins, so installing the plugin does not move them. |
| Higgsfield account | One of the two routes | Cloud API key, or the CLI logged into a plan. |
| Higgsfield CLI | **Only for CLI mode** | `npm install -g @higgsfield/cli`; binary `higgsfield`. The argv was checked against 1.2.2. |
| Network | Outbound HTTPS | `api.higgsfield.ai` in API mode; the CLI's own endpoints in CLI mode. |

Install the CLI where Hermes runs. A container or a remote server needs its own copy and its own login.

### Install

```sh
hermes plugins install sarptrk/hermes-higgsfield
```

That clones the default branch into `~/.hermes/plugins/hermes-higgsfield/` and asks two questions: whether to install the plugin's Python dependencies, and whether to enable it. Answer yes to both. On a headless box, `--yes-deps --enable` answers them for you.

The name to enable is `higgsfield` (the manifest name), and the loader accepts the directory name too. To install a frozen commit instead of the branch tip, pin it — `--ref` takes a full 40-character SHA and refuses branches, tags and short SHAs. The pin below is a frozen release commit — the one the catalog entry points at:

```sh
hermes plugins install sarptrk/hermes-higgsfield --ref 76ac73c52548f2a7a7a6650119c4812f847e654b --enable
```

Once the plugin is listed in the Hermes catalog, `hermes plugins install higgsfield` does the same thing against the catalog's own pin, and `hermes plugins update higgsfield` re-reads it. Then select the backends and restart Hermes:

```sh
hermes config set image_gen.provider higgsfield
hermes config set video_gen.provider higgsfield
```

`hermes tools` lists the same choice as a **Higgsfield** row under Image Generation and Video Generation, with the API console link beside the key field. A running session keeps the providers it loaded at startup.

Without a key (on `auto` or `api`), or without the binary (on `cli`), the plugin still loads, shows up in the pickers and reports itself unavailable.

### Check readiness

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
| How the plugin talks | HTTPS to `api.higgsfield.ai`, `Authorization: Key <key_id:key_secret>` header | `higgsfield generate create ... --wait --json` as a subprocess |
| Cost control | `POST /estimate/<model-path>` before submitting; `max_cost_usd` | `higgsfield generate cost` before creating; `max_credits`, off by default |
| Unlimited / free generations | Not applicable; every call is billed | **No.** Unlimited and free generations are web-only |
| Needs a browser | No | Yes, once, for `higgsfield auth login` |
| Models | 35, listed below | 14 hand-checked ids (plus up to 76 discovered): 13 CLI `job_set_type` values and one alias |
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

## Usage

Ask Hermes for an image or a video the way you always do. The examples are the tool calls the agent makes.

### Images

```python
image_generate(prompt="A ceramic mug on a concrete bench, morning light", aspect_ratio="portrait")
image_generate(prompt="Same scene at night, single warm lamp", image_url="~/shots/mug.png")
image_generate(prompt="Product shot, three variants", aspect_ratio="square", reference_image_urls=["~/shots/a.png", "~/shots/b.png"])
```

- `landscape`, `square` and `portrait` become 16:9, 1:1 and 9:16, or the nearest ratio the model offers.
- A source image may be a public `https` URL, a `data:` URI or a local file path. On the API route local files and `data:` URIs are uploaded through a presigned URL first; on the CLI route `data:` URIs and `http(s)` URLs become temporary files for the subprocess, while a local path is handed over as a resolved absolute path.
- A text-only model refuses a source image with `invalid_input` naming an image-capable alternative. A source-only model (edit, image-to-video) called **without** a source image also returns `invalid_input`. Both checks run on both routes before any upload, spawn or HTTP call, so nothing is billed.
- **Reference count:** the catalog's "up to N" is the total number of source images, `image_url` included. Hermes is told `N - 1` for `reference_image_urls`. A call with more than N images returns `invalid_input`; nothing is silently dropped.
- Resolution, seed and negative prompt are sent only where the model documents them.
- Hermes' `resolution` control (`1K` / `2K`) is offered only for models that list `1k` or `2k`; the value is matched case-insensitively, and a value the model lacks falls back to the model's default (Soul V2 on the CLI turns `1K` into its default `2k`). `higgsfield-ai/soul/standard` (no resolution field) and `higgsfield-ai/soul/v2/standard` (`720p` / `1080p`) do not offer the control; set their resolution through `model_params` if needed.

### Editing

![Source image on the left, Grok Imagine edit on the right](assets/edit-before-after.jpg)

*Left: `higgsfield-ai/soul/standard` ($0.094). Right: the same image edited by `xai/grok-imagine-image-2.0` through `image_urls` ($0.070), prompt "Redraw this as a minimalist flat vector illustration, same composition, gold sandal and teal field lines on navy".*

On the API route, editing works with `xai/grok-imagine-image-2.0` (text or edit, up to 10 images) and `alibaba/qwen-image-3/edit` (1-3 images, source required). On the CLI route every image model takes source images.

Local reference paths are checked against Hermes' file-safety guard after resolving `~` and symlinks. That guard blocks Hermes' own credential stores and `.env` files; it does not block every secret on disk (for example `~/.ssh/id_*`), the same as Hermes' bundled image providers. Do not hand the agent paths you do not want uploaded.

### Video

```python
video_generate(prompt="Waves breaking on a pier at dusk", duration=6, aspect_ratio="16:9", resolution="1080p")
video_generate(prompt="Slow push in on the lighthouse", image_url="https://example.com/frame.jpg", duration=6)
video_generate(prompt="A street at night, rain", duration=10, audio=True, negative_prompt="text, watermark")
```

- A duration the model does not offer snaps to the nearest one it does (`7` becomes `6` on Hailuo and Veo), and one outside a model's range is clamped into it (`1` becomes `4` on Seedance 2.5). A model with no documented durations advertises no duration bounds.
- Aspect ratio and resolution are sent only to models that have them; the CLI refuses unknown parameters.
- `audio=True` or `False` is sent only to models with an audio switch — every API video model that documents `sound` or `generate_audio` (Wan 3.0, Kling 3.0, Seedance 2.0/2.5, PixVerse V6, LTX-2.5 Fast) and several CLI models — set on that model's own field (`sound` on/off, `generate_audio` true/false). `audio=None` sends nothing. On a model with no switch `audio=True` is refused before any call, because it always produces a silent video; `audio=False` is a no-op there.
- Kling 2.5 Turbo and Hailuo 2.3 have no `aspect_ratio` or sound field on the API; Hailuo is fixed at 768p. The plugin does not send those fields.
- Image-to-video on the API route needs a model whose path ends in `image-to-video`. On the CLI route the first source image goes out as `--start-image`.

The finished file is downloaded into the Hermes media cache and that path is returned. If the download fails the URL Higgsfield returned is returned instead. `extra` carries the job id, route (`api` or `cli`) and model id, plus `cost_usd` on the API route when Higgsfield reported a USD cost. The CLI route never reports `cost_usd`: the CLI prices in plan credits, and a credit figure is not passed off as dollars.

## Models

### Switching models in chat

The agent does not pick models: Hermes removed per-request model choice from `video_generate`, and `image_generate` never had one ([hermes-agent#83080](https://github.com/NousResearch/hermes-agent/issues/83080)). A model is a setting that you change from a chat or a shell:

```
/higgsfield status
/higgsfield models image
/higgsfield model video minimax/hailuo-2.3/standard/image-to-video
/higgsfield mode api
```

```sh
hermes higgsfield status
hermes higgsfield models video
hermes higgsfield model image xai/grok-imagine-image-2.0
hermes higgsfield mode cli
hermes higgsfield setup
hermes higgsfield doctor
```

| Command | What it does |
|---|---|
| `status` | See [Check readiness](#check-readiness) |
| `doctor [--refresh]` | Preflight, one independent line per check with its fix: API key stored, CLI binary and version, CLI login, model-cache age, both cost caps, and whether each configured model exists in the active route's catalog. Exit 0 when no line is broken, 1 otherwise. Free by construction: the only subprocesses are the CLI's own `--version` and its cached `model list`; `--refresh` adds one more list call on the CLI route, and says so when there is nothing to refresh (API route, discovery off, no binary) |
| `models [image\|video] [--refresh]` | The ids the active route exposes, with name, speed and what each accepts. On the CLI route the source of each id is shown: `[curated]`, `[discovered (unverified)]`, or `[not listed by Higgsfield on <date>]`. `--refresh` asks the CLI for the current list once (see [Model discovery (CLI route)](#model-discovery-cli-route)) |
| `model <image\|video> <id>` | Sets `image_model` / `video_model`. Rejects an id that is not in the active route's catalog. A discovered id is accepted once its schema is read (`higgsfield model get`), and an id whose schema cannot be driven is refused with the reason |
| `mode <api\|cli\|auto>` | Sets `auth_mode` and prints the route it resolves to |
| `auto explain <image\|video> [--reference] [--audio] [--aspect] [--duration] [--quality high]` | Prints how `auto` would choose for that request: the filter result, the order it walks, the pick and its reason. `--quality` defaults to the configured `auto_quality`. Sends nothing |
| `setup` | The wizard: route, credential, models, provider selection. Terminal only; `/higgsfield setup` points you to it |

Precedence for a generation, first hit wins, and each candidate counts only if it is in the active route's catalog: (1) the model Hermes passes to the provider, (2) Hermes' `image_gen.model` / `video_gen.model` (what `hermes tools` writes), (3) the plugin's `image_model` / `video_model`, (4) the route default. Hermes itself calls the provider with `<kind>_gen.model` and builds the tool schema from it, so the plugin follows the same order: the capabilities and default model it reports, and the model that runs, always agree, and a selected image-to-video model gets an `image_url` parameter in the tool schema. `/higgsfield model` and the setup wizard say so when `<kind>_gen.model` names a different Higgsfield model; the plugin never writes `<kind>_gen.model` itself. A foreign id (an OpenRouter slug in `image_gen.model`, say) is skipped rather than sent to Higgsfield, and it does not turn `auto` off; an explicit id this route can run beats a plugin setting of `auto`. A model set for one route is not carried to the other, because the ids differ.

### `auto`: the model that picks itself

Most people do not want to memorise 35 model ids to find out which one takes a source image and
sound. Set `image_model: auto` (or `video_model: auto`, `/higgsfield model image auto`) and the
plugin picks per request — visibly, and by rules you can read. Every result it produces carries
`auto_reason`: the router's one-line explanation of the pick, the same sentence `auto explain`
prints.

1. **Filter by what the request needs.** Reference images (and how many), sound, aspect ratio,
   duration. A model that cannot serve the request is dropped with a named reason, never
   silently; a model that takes fewer source images than the call carries is dropped with
   `takes at most N source images; M were given`, and when nothing fits the refusal names the
   route's limit.
2. **Order by price, or by the ladder.** `auto_quality: standard` (the default) picks the
   cheapest qualifying model on the same price basis the cap check uses: the price for the
   requested duration when it is known, else the model's documented default, else its shortest
   listed duration, else its lower bound; an undocumented price ranks last, and the curated
   ladder only breaks ties. For a price *range* that basis is the range's floor — its
   lowest-resolution rate — while the payload goes out at the model's default resolution, so a
   range-priced model can cost more than its rank suggests (Wan 3.0 ranks at its 480p rate but is
   sent at 720p); with a cap, the live estimate still decides what is submitted. `high` walks the
   curated ladder in `auto.py` from the best end down, one price-and-speed comment per rung. A
   discovered (unverified) id never outranks a curated rung.
3. **Check the route's own cap.** The API route checks `max_cost_usd`, the CLI route checks
   `max_credits`, and neither reads the other's cap. On the CLI route a candidate whose credit
   price for this request is unknown or above `max_credits` is dropped. On the API route only a
   candidate whose lowest documented USD price is above `max_cost_usd` is dropped; unknown and
   range-spanning prices stay, and the live `/estimate` before submitting decides. A pick over
   the cap is **refused** and the refusal names the cheapest qualifying alternative — it never
   silently downgrades to fit.

The choice is made offline from the catalog already in hand: no extra network call, no model
round-trip, and the same request always picks the same model. Under `auto` the host is told the
model is `auto`: `default_model()` returns `auto`, and `capabilities()` describes the union of
the route's candidates — editing and image-to-video included, the largest reference count, audio
if any candidate has it — so Hermes' tool schema can express a request any candidate could serve.
An explicit model id this route can run still wins over `auto`; a foreign id is ignored and does
not turn the router off.

```sh
hermes higgsfield auto explain image --reference --aspect 16:9
hermes higgsfield auto explain video --audio --duration 8 --quality high
```

`auto explain` prints the filter result, the order it walks and the pick with its reason, and
sends nothing; `--quality` defaults to the configured `auto_quality`. `status` shows `auto` as
`auto (picked per request)` plus a separate `pick (empty request): <id>` line, never as if a
model were pinned. Explicit ids keep exactly the behaviour they had before; `auto` is opt-in and
changes no default.

On the API route, Wan 3.0 is the one video model with an audio switch: `audio=True` or `False`
is sent as `generate_audio`. The other API video models have no switch in the catalog — some
produce sound by their own default, others are silent — so `video_model: auto` with audio picks
Wan 3.0 when it fits and refuses otherwise instead of pretending.

### Model discovery (CLI route)

The 14 models the plugin ships by hand are in the CLI catalog below. On 2026-11-27 the CLI's `higgsfield model list --json` listed 125 models, and the plugin offers the image and video ones on the CLI route, added to the curated 14 and never replacing them. How many depends on how much of the list has been read: a discovered id's schema is fetched only when it is first selected, so a **fresh refresh advertises 76 ids (44 image, 32 video)** as prompt-only stubs, while **once every schema has been read 49 remain driveable (29 image, 20 video)** and the other 27 are refused at selection with the schema's own reason. Both figures are snapshots of the same 125-model list, taken on 2026-11-27, not a fixed number: the plugin offers whatever the live list yields. The two tables below itemise the 49. A curated id always wins: its hand-verified quirks (mode switches, digit-only enums, size parameters) stay as documented above, and the defaults are unchanged.

Two free CLI calls feed it, both cached at `<hermes home>/cache/higgsfield/cli-models.json`: `model list --json` (plus one `--version`) and, for an id that is picked, `model get <id> --json`. When they run:

- never from import, `is_available()`, the capability report, the setup schema or the default model — those read the cache, or ship only the curated 14 when there is none;
- one list call in `hermes higgsfield models --refresh`, in the setup wizard when the CLI route is chosen, and on the first generation of a **discovered** model once the cache is older than `model_cache_ttl_hours` (24 by default; `0` turns discovery off and leaves the curated 14; a curated model never triggers a refresh);
- the free readiness probe behind `status` and `doctor` runs the same `model list --json`; when there is no model cache yet it writes that answer to `cli-models.json`, and it never renews or rewrites a populated cache (that stays the refresh's job);
- one `model get` for a discovered id when you select it with `hermes higgsfield model`, or the first time it runs.

A refresh that fails — no binary, not logged in, `No workspace selected.`, a timeout, unreadable JSON — keeps whatever is cached (stale is fine), logs at debug level and never raises into Hermes; a corrupt cache file is ignored, so the worst case is the curated 14. A curated id that a successful refresh no longer lists is marked `[not listed by Higgsfield on <date>]`, never hidden and never blocked.

**What a discovered model's spec is built from, and from nothing else.** The schema is the whole source, so the plugin advertises only what it can prove:

- aspect ratios: the `aspect_ratio` enum, minus `auto` (the service refuses it without a reference image, so it is never offered);
- resolution: the `resolution` enum, unless every value is digits — a numeric-looking flag value is parsed as a number by the CLI, so those are neither advertised nor sent;
- duration: an integer `duration` enum only. Without one the server's bounds are unknown, so no duration control is offered and no `--duration` is sent; the model's own default duration applies;
- audio: a `generate_audio` / `sound` boolean is sent as `false`, and a `sound` enum of `on` / `off` as `off`, the same way the curated Veo 3.1 Lite is handled;
- source images: `start_image` means one image, sent as `--start-image`; `image_references` means references, sent as `--image-references`, up to the cap the schema's own rule names, or 1 when the schema is silent about it;
- source images and the mode: when the schema names a reference-capable `mode` (`omni_reference`, else `image-to-video`), it is sent only with the source images, because the text-only default refuses reference media;
- nothing else: no seed, negative prompt or other parameter is sent unless the schema names it and you asked for it, and no schema default is sent on your behalf (audio `false` excepted). A field the schema does not name is never sent.

The consequence is the conservatism above and one caveat: the schema's CEL rules are not evaluated. Against the 2026-11-27 list, seven listed ids are excluded because a rule demands a video or audio input the plugin never sends, so they could only ever fail: `ad_multiplier_v2`, `hf_mult_motion_control`, `hf_mult_motion_control_flash`, `hf_mult_replace_object`, `hf_mult_replace_object_flash`, `sam_3_video` and `intone`. Another 27 image and video ids were not offered because they have no string `prompt` (17, upscales and paint/outpaint tools) or a required parameter the plugin cannot fill (10: source media, a style, a mode, an aspect ratio, output dimensions). Of the 125 listed then, 28 are not image or video (13 3D, 11 audio, 3 data, 1 text) and never offered; 13 of the curated 14 are listed. That leaves the 49 below — a snapshot of that day's list. The 76 quoted above is the same list read without schemas: 97 of the 125 listed ids are image or video, 76 of those are offered as stubs until their schema is fetched.

**Image, 29 discovered (2026-11-27 snapshot)**

| id | Name | Source images | Aspect ratios | Resolution |
|---|---|---|---|---|
| `3d_jutsu_angles` | 3D Jutsu Angles | up to 10 | 1:1, 4:3, 3:4, 16:9, 9:16, 3:2, 2:3, 21:9 | 1k, 1.5k, 2k |
| `flux_3_image` | FLUX 3 Image | up to 1 | 21:9, 2:1, 16:9, 3:2, 7:5, 4:3, 5:4, 1:1, 4:5, 3:4, 5:7, 2:3, 9:16, 1:2 | 768sq, 1k, 1.5k, 2k, 4k |
| `flux_kontext` | Flux Kontext | up to 4 | 1:1, 4:3, 3:4, 16:9, 9:16 | — |
| `gpt_image_2` | GPT Image 2 | up to 1 | 1:1, 4:3, 3:4, 16:9, 21:9, 9:16, 3:2, 2:3, 4:5, 5:4 | 1k, 2k, 4k |
| `gpt_image_2_6` | GPT Image 2.6 | up to 1 | 1:1, 3:2, 2:3, 4:3, 3:4, 16:9, 9:16, 21:9, 27:16, 16:27, 9:8, 8:9, 4:5, 5:4 | 1k, 2k, 4k |
| `gpt_image_2_6_flare` | GPT Image 2.6 Flare | up to 1 | 1:1, 3:2, 2:3, 4:3, 3:4, 16:9, 9:16, 21:9, 27:16, 16:27, 9:8, 8:9, 4:5, 5:4 | 1k, 2k, 4k |
| `grok_image` | Grok Image | up to 1 | 1:1, 1:2, 2:1, 3:2, 2:3, 4:3, 3:4, 16:9, 9:16 | 1k, 2k |
| `grok_image_2_0` | Grok Image 2.0 | up to 1 | 1:1, 1:2, 2:1, 3:2, 2:3, 4:3, 3:4, 16:9, 9:16 | 1k, 2k |
| `ideogram_4_5` | Ideogram 4.5 | up to 1 | 1:1, 1:2, 2:1, 2:3, 3:2, 4:5, 5:4, 9:16, 16:9, 5:8, 8:5, 3:4, 4:3, 9:22, 22:9, 9:23, 23:9, 3:8, 8:3, 5:12, 12:5, 1:3, 3:1 | 1k, 2k |
| `ideogram_4_6` | Ideogram 4.6 | up to 1 | 1:1, 1:2, 2:1, 2:3, 3:2, 4:5, 5:4, 9:16, 16:9, 5:8, 8:5, 3:4, 4:3, 9:21, 21:9, 9:22, 22:9, 9:23, 23:9, 3:8, 8:3, 5:12, 12:5, 1:3, 3:1 | 2k, 4k |
| `image_auto` | Image Auto | up to 14 | 1:1, 4:3, 3:4, 16:9, 9:16 | — |
| `kling_image_4_0` | Kling Image 4.0 | up to 1 | 16:9, 9:16, 1:1, 4:3, 3:4, 3:2, 2:3, 21:9 | 2k, 4k, 8k |
| `kling_omni_image` | Kling O1 Image | up to 10 | 1:1, 16:9, 9:16, 4:3, 3:4, 3:2, 2:3, 21:9 | 1k, 2k |
| `minimax_h3_image` | MiniMax H3 Image | up to 1 | — | 1k, 2k, 4k |
| `nano_banana` | Nano Banana | up to 8 | 1:1, 3:2, 2:3, 4:3, 3:4, 4:5, 5:4, 9:16, 16:9, 21:9 | — |
| `nano_banana_2_lite` | Nano Banana 2 Lite | up to 14 | 1:1, 3:2, 2:3, 4:3, 3:4, 4:5, 5:4, 9:16, 16:9, 21:9 | 1k |
| `nano_banana_2_1` | Nano Banana 2.1 | up to 1 | 1:1, 3:2, 2:3, 4:3, 3:4, 4:5, 5:4, 9:16, 16:9, 21:9, 4:1, 1:4, 8:1, 1:8 | 1k, 2k, 4k |
| `openai_hazel` | OpenAI Hazel | up to 16 | 1:1, 3:2, 2:3 | — |
| `realtor_studio_render_still` | Property Studio room picture | up to 1 | 1:1, 3:2, 2:3, 4:3, 3:4, 16:9, 9:16, 21:9, 27:16, 16:27, 9:8, 8:9, 4:5, 5:4 | 1k, 2k, 4k |
| `realtor_studio_still` | Property Studio still | up to 10 | 1:1, 4:3, 3:4, 16:9, 9:16, 3:2, 2:3, 21:9 | 1k, 1.5k, 2k |
| `realtor_studio_still_5_5` | Property Studio still | up to 10 | 1:1, 4:3, 3:4, 16:9, 9:16, 3:2, 2:3, 21:9 | 1k, 1.5k, 2k, 4k |
| `recraft_v4_1` | Recraft V4.1 | — | 1:1, 3:4, 4:3, 4:5, 5:4, 3:2, 2:3, 16:9, 9:16 | 1k, 2k |
| `seedream_5_0_flash` | Seedream 5.0 Flash | up to 10 | 1:1, 4:3, 3:4, 16:9, 9:16, 3:2, 2:3, 21:9 | 1k, 1.5k, 2k |
| `seedream_v5_lite` | Seedream 5.0 Lite | up to 1 | 1:1, 4:3, 3:4, 16:9, 9:16, 21:9 | — |
| `seedream_v5_pro` | Seedream 5.0 Pro | up to 10 | 1:1, 4:3, 3:4, 16:9, 9:16, 3:2, 2:3, 21:9 | 1k, 1.5k, 2k |
| `seedream_5_5` | Seedream 5.5 | up to 10 | 1:1, 4:3, 3:4, 16:9, 9:16, 3:2, 2:3, 21:9 | 1k, 1.5k, 2k, 4k |
| `soul_cinematic` | Soul Cinematic | up to 1 | 1:1, 16:9, 9:16, 4:3, 3:4, 3:2, 2:3, 21:9 | — |
| `soul_location` | Soul Location | — | 1:1, 16:9, 9:16, 4:3, 3:4, 3:2, 2:3, 21:9, 9:21 | — |
| `z_image` | Z Image | — | 1:1, 4:3, 3:4, 16:9, 9:16 | — |

**Video, 20 discovered (2026-11-27 snapshot)**

| id | Name | Source images | Duration | Aspect ratios | Resolution | Audio |
|---|---|---|---|---|---|---|
| `ad_multiplier` | Ad Multiplier | 1 start image | — | 21:9, 16:9, 4:3, 1:1, 3:4, 9:16 | 480p, 720p, 1080p | `generate_audio` → off |
| `flux_3_video` | FLUX 3 Video | 1 start image | — | 21:9, 2:1, 16:9, 4:3, 1:1, 3:4, 9:16 | 720p, 1080p, 2k, 4k | `generate_audio` → off |
| `gemini_omni` | Gemini Omni Flash | up to 1 | — | 16:9, 9:16 | 720p | — |
| `grok_video_v15_lite` | Grok Imagine Video 1.5 Lite | 1 start image | — | 16:9, 9:16, 4:3, 3:4, 1:1, 3:2, 2:3 | 480p, 720p, 1080p | — |
| `grok_video` | Grok Video | 1 start image | — | 16:9, 9:16, 1:1 | — | — |
| `grok_video_v15` | Grok Video 1.5 | 1 start image | — | — | 480p, 720p, 1080p | — |
| `happy_horse_video` | Happy Horse Video | 1 start image | — | 16:9, 9:16, 1:1, 4:3, 3:4 | 720p, 1080p | — |
| `kling2_6` | Kling 2.6 Video | 1 start image | 5 s, 10 s | 16:9, 9:16, 1:1 | — | `sound` → off |
| `kling_o3_image_reference` | Kling 3.0 Omni | up to 1 | — | 16:9, 9:16, 1:1 | — | `sound` → off |
| `kling_o3_flf` | Kling 3.0 Omni (Frames) | 1 start image | — | 16:9, 9:16, 1:1 | — | `sound` → off |
| `kling4_0` | Kling 4.0 | 1 start image | — | 21:9, 16:9, 9:16, 1:1 | 720p, 1080p, 4k | — |
| `kling_4_0_flash` | Kling 4.0 Flash | 1 start image | — | 21:9, 16:9, 9:16, 1:1 | 720p | — |
| `magi_2` | MAGI-2 | 1 start image | — | 21:9, 16:9, 4:3, 1:1, 3:4, 9:16 | 1080p | `generate_audio` → off |
| `minimax_h3` | MiniMax H3 | 1 start image | — | 21:9, 16:9, 4:3, 1:1, 3:4, 9:16 | 2K | — |
| `minimax_h3_max` | MiniMax H3 Max | 1 start image | — | 21:9, 16:9, 4:3, 1:1, 3:4, 9:16 | 480p, 768p | — |
| `realtor_studio_video` | Property Studio video | 1 start image | — | 21:9, 16:9, 4:3, 1:1, 3:4, 9:16 | 480p, 720p, 1080p, 4k | `generate_audio` → off |
| `seedance_2_0_mini` | Seedance 2.0 Mini | 1 start image | — | 16:9, 9:16, 4:3, 3:4, 1:1, 21:9 | 480p, 720p | `generate_audio` → off |
| `wan2_6` | Wan 2.6 Video | up to 1 | 5 s, 10 s, 15 s | 16:9, 9:16, 1:1 | — | — |
| `wan3_0` | Wan 3.0 | 1 start image | — | 16:9, 9:16, 1:1, 4:3, 3:4 | 480p, 720p, 1080p | `generate_audio` → off |
| `wan3_0_prime` | Wan 3.0 Prime | 1 start image | — | 16:9, 9:16, 1:1, 4:3, 3:4 | 480p, 720p, 1080p | `generate_audio` → off |

`—` means the plugin sends no such parameter. Source images are what the plugin accepts, not the service's limit: `1 start image` is one `--start-image`, `up to N` is `--image-references` (N from the schema's own rule, or 1 when the schema is silent — the plugin's assumption, see [Known limitations](#known-limitations)). Duration is advertised only where the schema has an integer enum, so most discovered video models run at their own default length. Prices for these ids are not in the tables above: `higgsfield generate cost` prices any of them for free, and `max_credits` makes the plugin do that before it spends.

<details><summary>All API route models (35)</summary>

These are model **paths**, not interchangeable with the CLI ids. All 35 entries were checked against their page in Higgsfield's per-model docs on 2026-11-27; the published `openapi.json` is not the full list, and the console offers paths this plugin still leaves out. Prices are the live free `POST /estimate` answers from the same day.

**Image**

| Path | Name | In | Resolution | Price | Notes |
|---|---|---|---|---|---|
| `higgsfield-ai/soul/v2/standard` | Soul V2 Standard | text | 720p, 1080p | $0.004 | Absent from the published openapi; works live. Live-tested |
| `higgsfield-ai/soul/standard` | Soul Standard | text | — | $0.094 | **Default.** Seven aspect ratios; no resolution is sent. Live-tested |
| `xai/grok-imagine-image-2.0` | Grok Imagine Image 2.0 | text, image (up to 10) | 1k, 2k | $0.080 text / $0.070 edit | Text-to-image, or edit via `image_urls`. Live-tested |
| `alibaba/qwen-image-3/edit` | Qwen Image 3 (edit) | image only (1-3) | 1k, 2k | — | Instruction-based edit; source required; negative prompt and seed |
| `alibaba/qwen-image-3/text-to-image` | Qwen Image 3 (t2i) | text | 1k, 2k | $0.040 | Prompt enhancement on by default |
| `recraft/v4.1/text-to-image` | Recraft V4.1 (t2i) | text | 1k | $0.035 | Design and brand illustration; 1k only |
| `recraft/v4.1/pro/text-to-image` | Recraft V4.1 Pro (t2i) | text | 2k | $0.21 | Higher-detail tier; 2k only |
| `ideogram/v4.0` | Ideogram 4.0 | text | — | $0.060 | Typography and posters; 23 aspect ratios; text-to-image only here |
| `z-image/turbo` | Z-Image Turbo | text | 1k, 2k | $0.015 | Cheapest image tier |
| `higgsfield-ai/soul/cinema` | SOUL Cinema | text | 720p, 1080p | $0.004 | Fixed cinematic style; batch 1 or 4 |

**Video**

| Path | Name | In | Duration | Price | Notes |
|---|---|---|---|---|---|
| `minimax/hailuo-2.3/standard/text-to-video` | Hailuo 2.3 (t2v) | text | 6 s, 10 s | $0.28 (6 s) | **Default.** Fixed 768p; prompt optimizer on |
| `minimax/hailuo-2.3/standard/image-to-video` | Hailuo 2.3 (i2v) | image only (1) | 6 s, 10 s | $0.28 (6 s) | Source required; fixed 768p. Live-tested |
| `kling-video/v2.5-turbo/pro/text-to-video` | Kling 2.5 Turbo Pro (t2v) | text | 5 s, 10 s | $0.0525/s at 1080p | Negative prompt |
| `kling-video/v2.5-turbo/pro/image-to-video` | Kling 2.5 Turbo Pro (i2v) | image only (1) | 5 s, 10 s | $0.0525/s at 1080p | Source required; negative prompt |
| `kling-video/v2.5-turbo/standard/image-to-video` | Kling 2.5 Turbo Standard (i2v) | image only (1) | 5 s, 10 s | $0.0315/s at 720p | Source required; negative prompt |
| `kling-video/v3.0/std/text-to-video` | Kling 3.0 Standard (t2v) | text | 3-15 s | $0.0714/s at 720p | Native sound on by default |
| `kling-video/v3.0/std/image-to-video` | Kling 3.0 Standard (i2v) | image only (1) | 3-15 s | $0.0714/s at 720p | Source required; native sound on |
| `kling-video/v3.0/pro/text-to-video` | Kling 3.0 Pro (t2v) | text | 3-15 s | $0.0962/s at 1080p | Kling's top 3.0 tier; native sound on |
| `kling-video/v3.0/pro/image-to-video` | Kling 3.0 Pro (i2v) | image only (1) | 3-15 s | $0.0962/s at 1080p | Source required; native sound on |
| `kling-video/v3.0-turbo/text-to-video` | Kling 3.0 Turbo (t2v) | text | 3-15 s | $0.0839/s at 720p; $0.1049/s at 1080p | Faster tier; no sound field |
| `kling-video/v3.0-turbo/image-to-video` | Kling 3.0 Turbo (i2v) | image only (1) | 3-15 s | $0.0839/s at 720p; $0.1049/s at 1080p | Source required |
| `bytedance/seedance-2.5/text-to-video` | Seedance 2.5 (t2v) | text | 4-30 s | $0.1177/s at 480p; $0.2647/s at 720p; $0.6518/s at 1080p | Native audio on by default |
| `bytedance/seedance-2.5/image-to-video` | Seedance 2.5 (i2v) | image only (1) | 4-30 s | $0.1177/s at 480p; $0.2647/s at 720p; $0.6518/s at 1080p | Source required; native audio on |
| `bytedance/seedance-2.0/text-to-video` | Seedance 2.0 (t2v) | text | 4-15 s | $0.0804/s at 480p; $0.1735/s at 720p; $0.4293/s at 1080p; $0.8907/s at 4K | Native audio; 4K tier |
| `bytedance/seedance-2.0/image-to-video` | Seedance 2.0 (i2v) | image only (1) | 4-15 s | $0.0804/s at 480p; $0.1735/s at 720p; $0.4293/s at 1080p; $0.8907/s at 4K | Source required; native audio |
| `minimax/h3/text-to-video` | MiniMax H3 (t2v) | text | 5-15 s | $0.65 (5 s) | Fixed 2K output |
| `minimax/h3/image-to-video` | MiniMax H3 (i2v) | image only (1) | 5-15 s | $0.65 (5 s) | Source required; framing follows the image |
| `pixverse/v6/text-to-video` | PixVerse V6 (t2v) | text | 1-15 s | $0.30 (5 s) | Negative prompt, seed; native audio |
| `pixverse/v6/image-to-video` | PixVerse V6 (i2v) | image only (1) | 1-15 s | $0.30 (5 s) | Source required; negative prompt, seed |
| `lightricks/ltx-2.5/text-to-video/fast` | LTX-2.5 Fast (t2v) | text | 6 s, 8 s, 10 s | $0.54 (6 s) | `duration` is required; 6 s sent by default |
| `lightricks/ltx-2.5/image-to-video/fast` | LTX-2.5 Fast (i2v) | image only (1) | 6 s, 8 s, 10 s | $0.54 (6 s) | Source required; 6 s sent by default |
| `alibaba/wan-3.0/text-to-video` | Wan 3.0 (t2v) | text | 2-30 s | $0.0375/s at 480p; $0.0750/s at 720p; $0.1500/s at 1080p | Seed; native audio; default 1080p |
| `alibaba/wan-3.0/image-to-video` | Wan 3.0 (i2v) | image only (1) | 2-30 s | $0.0375/s at 480p; $0.0750/s at 720p; $0.1500/s at 1080p | Source required; default 1080p |
| `wan/v2.7/text-to-video` | Wan 2.7 (t2v) | text | 2-15 s | $0.0750/s at 720p; $0.1125/s at 1080p | Negative prompt, seed |
| `wan/v2.7/image-to-video` | Wan 2.7 (i2v) | image only (1) | 2-15 s | $0.0750/s at 720p; $0.1125/s at 1080p | Source required; negative prompt, seed |

`—` means no live price was recorded for that row. Flat prices are for the shortest duration (Hailuo) or the documented default duration used by the free estimate (H3, PixVerse 5 s; LTX 6 s); per-second rows multiply the tier rate by the length. The full rate table, including tiers this plugin does not send, comes with every `type: description` estimate.

Veo is CLI-only: Higgsfield's API docs list no Veo model, and the estimate endpoint answered `model_not_found` for `google/veo-3.1/text-to-video` and similar paths on 2026-11-27.

Some API video models generate native audio by default: Kling 3.0 Standard and Pro, Seedance 2.0 and 2.5, PixVerse V6, LTX-2.5 Fast and Wan 3.0. Each has an audio switch in the catalog, and the tool's `audio` maps onto it: `generate_audio` (true or false) on Wan 3.0, Seedance, PixVerse and LTX-2.5 Fast, `sound` (on or off) on Kling 3.0. `audio=None` keeps the documented default (audio on), and `model_params` can override that field. A model with no such field is silent, and `audio=True` on it is refused before any call. Aspect ratio and resolution are sent only where the page documents them, so image-to-video usually takes its framing from the source image. LTX-2.5 is the exception that always needs a duration.

</details>

<details><summary>All CLI route models (14)</summary>

These are the 14 hand-checked ids (the CLI route also offers up to 76 discovered ones, above). Thirteen are the CLI's own `job_set_type` values; `nano_banana_2` is the plugin's alias for the CLI's `nano_banana_pro` (so `higgsfield model get nano_banana_pro --json` is its schema). "up to N" is the total number of source images per call. Parameters and enums follow `higgsfield model get <id> --json` (CLI 1.2.2, 2026-11-27). Credits are the **live estimate 2026-11-27** from `higgsfield generate cost` for the plugin's own call with its default parameters and the shortest duration (no generation was run); prices change, and the CLI's own `generate cost` is authoritative.

**Image**

| id | Name | In | Aspect ratios | Resolution | Credits | Notes |
|---|---|---|---|---|---|---|
| `gpt_image_2_5` | GPT Image 2.5 | text, image (up to 16) | auto, 1:1, 3:2, 2:3, 4:3, 3:4, 4:5, 5:4, 9:16, 16:9, 21:9, 27:16, 16:27, 9:8, 8:9 | 1k, 2k, 4k | 0.25 | **Default.** Design, infographics, on-image text. ~30-60 s |
| `nano_banana_2` | Nano Banana Pro | text, image (up to 14) | 1:1, 3:2, 2:3, 4:3, 3:4, 4:5, 5:4, 9:16, 16:9, 21:9 | 1k, 2k, 4k | 2 | Photoreal, reference-guided edits. ~20-40 s |
| `nano_banana_flash` | Nano Banana 2 | text, image (up to 8) | 1:1, 3:2, 2:3, 4:3, 3:4, 4:5, 5:4, 9:16, 16:9, 21:9 | 1k, 2k, 4k | 1.5 | Fast iteration. ~8-15 s |
| `seedream_v4_5` | Seedream 4.5 | text, image (up to 14) | 1:1, 4:3, 16:9, 3:2, 21:9, 3:4, 9:16, 2:3 | — | 1 | Styled illustration, posters. ~15-30 s |
| `text2image_soul_v2` | Higgsfield Soul V2 | text, image (up to 1) | 1:1, 16:9, 9:16, 4:3, 3:4, 3:2, 2:3 | — (see below) | 0.12 | Higgsfield's own character / portrait model |
| `flux_2` | FLUX.2 | text, image (up to 8) | 1:1, 4:3, 3:4, 16:9, 9:16 | 1k, 2k | 1 | Texture-heavy renders, little typography |

**Video**

| id | Name | In | Duration | Aspect ratios | Resolution | Audio | Credits | Notes |
|---|---|---|---|---|---|---|---|---|
| `seedance_2_5` | Seedance 2.5 | text, image (up to 9) | 4-30 s | auto, 16:9, 9:16, 4:3, 3:4, 1:1, 21:9 | 480p, 720p, 1080p | yes | 28 (4 s) | General-purpose video, the priciest per clip. Mode switch, see below |
| `kling3_0` | Kling v3.0 | text, image (up to 1) | 3-15 s | 16:9, 9:16, 1:1 | — | yes | 6 (3 s) | Cinematic motion, native sound |
| `kling3_0_turbo` | Kling 3.0 Turbo | text, image (up to 1) | 3-15 s | 16:9, 9:16, 1:1 | 720p, 1080p | — | 4.5 (3 s) | Faster Kling |
| `veo3_1` | Google Veo 3.1 | text, image (up to 1) | 4 s, 6 s, 8 s | 16:9, 9:16 | — | — | 16 (4 s) | Google's flagship video model; no audio switch on the CLI |
| `veo3_1_lite` | Google Veo 3.1 Lite | text, image (up to 1) | 4 s, 6 s, 8 s | auto, 16:9, 9:16 | — | yes, off by default | 6 (4 s) | **Default.** Cheapest Veo tier |
| `minimax_hailuo` | Minimax Hailuo | text, image (up to 1) | 6 s, 10 s | — | — (CLI default 768) | — | 6 (6 s) | Expressive character motion. No resolution control, see below |
| `seedance_2_0` | Seedance 2.0 | text, image (up to 9) | 4-15 s | auto, 16:9, 9:16, 4:3, 3:4, 1:1, 21:9 | 480p, 720p, 1080p, 4k | yes | 18 (4 s) | Multi-reference video with sound |
| `wan2_7` | Wan 2.7 | text, image (up to 1) | 2-15 s | 16:9, 9:16, 1:1, 4:3, 3:4 | 720p, 1080p | — | 3 (2 s) | Start frame only |

`—` means the plugin sends no such parameter for that model. Video credits are for the shortest duration and were the same for text-to-video and image-to-video. All 14 models were re-priced with the fixed argvs on 2026-11-27 (22 of 22 text and image-to-video calls accepted).

- **Durations.** The schemas list only "integer" for most video models; the ranges above are the server's bounds, found by pricing 1 s and 99 s on 2026-11-27. Veo 3.1, Veo 3.1 Lite and Minimax Hailuo have fixed choices.
- **Seedance 2.5 mode.** Its `mode` defaults to `t2v`, which refuses any reference media, and `omni_reference` requires at least one. The plugin sends `--mode t2v` for text-only calls and `--mode omni_reference` as soon as a source image is given (first as `--start-image`, the rest as `--image-references`). A `mode` in `model_params` still wins. Seedance 2.0's `mode` is the speed tier (`std` / `fast`) and takes references in either.
- **Soul V2 size.** `text2image_soul_v2` has no `resolution` parameter; its size is `quality` (`1.5k` or `2k`, default `2k`). Hermes' `1K` / `2K` control is not offered for it, since there is no 1K; set `{"text2image_soul_v2": {"quality": "1.5k"}}` in `model_params` to change it.
- **Minimax Hailuo resolution.** Cannot be sent through the CLI at all (digit-only string enum, see [Known limitations](#known-limitations)); the CLI default 768 applies. It has no `aspect_ratio` parameter either.

</details>

## Desktop app

The same package carries a desktop half, so the Hermes desktop app can install it in one go and
drive it without a terminal. It ships **disabled by default** — the agent-side plugin works on its
own, and the pane only appears once you enable it in the app's Plugins settings.

What the pane does:

- **Shows readiness first.** Route, whether a key is stored, whether the CLI's login probe says
  `ready` (installed but not logged in is not ready), and which model each kind resolves to,
  `auto` included.
- **Prices before it spends.** *Estimate* calls the same free pricing path the agent uses
  (`POST /estimate/<model>` on the API route, `higgsfield generate cost` on the CLI route) and
  shows the number. *Generate* stays disabled until an estimate is on screen.
- **Refuses to run on a stale promise.** The estimate is tied to the exact request and is
  single-use: change the prompt, model, aspect or duration and it must be priced again. A cap
  lowered after the estimate still refuses at generate time, because the caps are enforced in
  Python at the moment of the call, not in the pane.
- **Never sees the key.** The backend reads it through the plugin's own secret scope; it is not
  returned to the renderer, not logged, and not present in the JavaScript.
- **Takes a full prompt.** The pane accepts up to 4000 characters; longer is a 400 refusal. (The
  CLI's short text fields keep the 400-character limit.)
- **Reachable from the palette.** The `Higgsfield: generate image` palette command focuses the
  pane and reveals it through the desktop's `host.revealPane`; on a desktop without that API it
  logs a warning and changes nothing.

The pane's backend (`dashboard/plugin_api.py`) is served by the plugin host under the plugin's own
namespace and reuses the same modules as the agent side — one implementation of the HTTP client,
one of the caps, one of the model catalog. It contacts nothing new: the same
`api.higgsfield.ai` requests, or the same local CLI, that a chat-triggered generation makes.

## Configuration

Every key lives under `plugins.entries.higgsfield.settings.` in `config.yaml` and in the plugin's settings screen under `hermes tools`.

| Key | Type | Default | Effect |
|---|---|---|---|
| `auth_mode` | `auto` \| `api` \| `cli` | `auto` | Which route to use. `auto` = the API when a key is stored, else unavailable; it never uses the CLI. Only `cli` uses the (host-wide) CLI login. |
| `api_key` | secret (`HIGGSFIELD_API_KEY`) | — | Cloud API credential, `key_id:key_secret`. Read through Hermes' secret scope on every settings load. |
| `image_model` | string | `""` | Image model id from the active route, or `auto` (see [`auto`](#auto-the-model-that-picks-itself)). Used when Hermes' `image_gen.model` is empty or not a Higgsfield model of this route; empty = the route default. |
| `video_model` | string | `""` | Video model id from the active route, or `auto`. Used when Hermes' `video_gen.model` is empty or not a Higgsfield model of this route; empty = the route default. |
| `max_cost_usd` | float | `0.0` | API route only. Refuse a generation whose estimate is above this, cannot be priced, or could not be fetched. `0` disables the check and the estimate call. |
| `image_timeout_s` | float | `300.0` | API: how long to poll one image, a hard limit (every status request and retry pause is capped by the time left). Minimum 30. |
| `video_timeout_s` | float | `900.0` | API: how long to poll one video, a hard limit like `image_timeout_s`. Minimum 30. |
| `cli_timeout_s` | float | `1200.0` | Hard limit for one `higgsfield generate create ... --wait` subprocess. Minimum 60. |
| `model_cache_ttl_hours` | float | `24.0` | CLI route: how long the cached `model list` counts as fresh. A generation of a **discovered** model past it refreshes the list once before running; a curated model never triggers a refresh. `0` turns discovery off: only the curated 14 ids, and no list call. Never read from a spawn-free surface. See [Model discovery (CLI route)](#model-discovery-cli-route). |
| `auto_quality` | string | `"standard"` | Only read when a model is `auto`: `standard` picks the cheapest qualifying model on the same price basis the cap check uses, `high` walks the curated ladder from the best down. Caps still refuse an over-cap pick; a typo reads as `standard` rather than inverting the ladder |
| `max_credits` | float | `0.0` | CLI route only. Refuse a generation priced above this in plan credits, or whose price cannot be read, or when the price call fails. `0` disables the check and the `generate cost` call. See [`max_credits`](#cli-credit-cap). |
| `cli_path` | string | `""` | Path to the `higgsfield` binary. `~` and relative paths are expanded and resolved to an absolute path (relative to Hermes' working directory, so prefer an absolute path). Empty = look it up on `PATH`. Honoured by generation, `status` and the wizard. |
| `model_params` | dict | `{}` | Extra flags per model id, e.g. `{"kling3_0": {"mode": "pro"}}`. Sent as given, not validated. |

A cap that cannot be read — `ten`, `true`, a negative or infinite number — is not treated as off. Both routes refuse every paid generation with `cost_limit` before any HTTP call or subprocess — on the CLI route before it even refreshes the model list or reads a discovered model's schema; `status` prints `Cost cap: BROKEN — <reason>; every paid generation is refused until fixed`, and `doctor` names the key to fix.

```sh
hermes config set plugins.entries.higgsfield.settings.video_model minimax/hailuo-2.3/standard/image-to-video
hermes config set plugins.entries.higgsfield.settings.image_timeout_s 420
hermes config set plugins.entries.higgsfield.settings.max_cost_usd 0.75
```

Secrets are not set with `hermes config set`; use `hermes higgsfield setup` or `hermes tools`.

## Costs

Every generation is billed: to the API wallet in API mode, to your plan credits in CLI mode. Hermes asks for no approval, and a run that times out locally may still finish and be billed. The plugin never re-sends a submit whose answer it did not see (a read timeout, HTTP 408, 500/502/504, or a connection lost after the request was sent): it says so and sends you to the dashboard first. Whether a failed or rejected job is refunded is Higgsfield's policy, not the plugin's; check your wallet.

**CLI route, live estimates (2026-11-27).** `higgsfield generate cost` priced the plugin's own CLI calls in plan credits, free of charge: see the Credits column in the [CLI catalog](#models). The cheapest image is `text2image_soul_v2` at 0.12 credits (`gpt_image_2_5`, the default, 0.25), the cheapest video `wan2_7` at 3 credits for 2 s. The default video, `veo3_1_lite`, costs 6 credits for 4 s; `seedance_2_5` is the most expensive at 28.

Higgsfield's blog post of 2026-09-16 lists per-unit rates for Soul 2 ($0.0032 per image), Seedance 2.5 ($0.0738 per second), Kling 3.0 ($0.112 per second) and others; those are not re-checked by the plugin. Prices change, `console.higgsfield.ai` is authoritative, and the CLI's own `higgsfield generate cost <job_type>` returns the credit cost the CLI will charge. Do not assume a cheaper tier because a model is smaller.

### `max_cost_usd`

API route only. With a cap above `0`, before every submit the plugin sends `POST /estimate/<model-path>` with the request it is about to send. It **refuses the generation, with nothing uploaded, submitted or billed**, when:

- the estimate is above the cap (`cost_limit`);
- the estimate cannot be priced: token pricing, a resolution the rate table does not list, no duration to multiply by, or a multi-shot payload (the error quotes the pricing text); or
- the estimate call itself fails. This fails closed: the message says to try again, or to set `max_cost_usd` to `0` to skip the price check.

A `401` or `403` on the estimate (`auth_required`, `insufficient_balance`) stops the job with that error. With the cap at `0` no estimate call is made. The price check runs before any upload: a local or `data:` reference image is priced as the fixed stand-in URL `https://example.com/hermes-higgsfield-estimate.png` (remote URLs are priced as given) and is uploaded only once the job has passed the cap. The estimate needs some URL in `image_url` / `image_urls` but does not fetch it; on 2026-11-27 a placeholder and an unresolvable URL got the same price as a real image. The cap applies to one generation, not a session: five generations each under the cap still add up.

The default API video model is `minimax/hailuo-2.3/standard/text-to-video`, a flat USD estimate for a 6 s clip. Kling 3.0, Seedance and Wan are per-second models, and they are cap-checked too: their estimate text is parsed into USD, with the derivation kept in `last_estimate`. (Kling 2.5's rate table parses the same way once a duration is sent: 5 s at 1080p priced at $0.2625.)

### CLI credit cap

CLI route only. With a cap above `0`, before `higgsfield generate create` the plugin runs `higgsfield generate cost` with the same arguments (the waiting flags dropped, since nothing is created) and reads the credit figure. It **refuses the generation with `cost_limit`, before anything is created**, when:

- the price is above the cap;
- the answer carries no readable credit figure; or
- the cost call fails at all: no binary, not logged in, no workspace, a timeout, a non-zero exit. This fails closed, like `max_cost_usd`.

One exception: exit 3 is the CLI rejecting the arguments themselves (`Error: duration: Input should be greater than or equal to 2`), not a pricing failure, so it surfaces as `invalid_input` with that message instead.

With the cap at `0` no cost call is made and the argv is exactly what it would have been. The cap is per generation, not a session, and it checks the CLI's own figure for the same call, so the price that was checked and the price that is charged are the same number. It is worth setting for discovered models: their prices are not in this README, and `generate cost` is free.

## Troubleshooting

Every error the plugin raises carries a stable `error_type`; the one-line fix follows the message in parentheses.

| What you see | Cause | Fix |
|---|---|---|
| `auth_required` (HTTP 401) | API key missing, malformed or revoked | `hermes higgsfield setup`, paste a fresh `key_id:key_secret` (it contains a colon) |
| `auth_required` (HTTP 403, key rejected) | A 403 with `Cache-Control: no-store` means the key is disabled or expired, not a low balance | Create a new key in `console.higgsfield.ai` |
| `auth_required` with "Secret scope unavailable" or "Nothing configured" | No route is usable: no secret scope, or no key on `auto` / `api` (`auto` never uses the CLI), or no binary on `cli` | Read the reason in the message; `hermes higgsfield status`; `hermes higgsfield mode cli` if you meant the CLI |
| `auth_required` in CLI mode | CLI not logged in | `higgsfield auth login`, then `higgsfield account status` |
| `workspace_missing` / `No workspace selected.` | The CLI prints this both when it is **not logged in at all** and when it is logged in without a workspace | `higgsfield auth login` first if you never did; then `higgsfield workspace list` and `higgsfield workspace set <id>`, or `higgsfield workspace unset` for your personal account |
| `plan_required` (CLI) | The Higgsfield account is on a free trial: the CLI prices jobs (`generate cost`) but refuses `generate create` with `only_mcp_usage_on_trial_is_available`, because the trial only covers Higgsfield's own MCP server. Nothing is charged | A paid Higgsfield plan for the CLI route, or the API route (`hermes higgsfield mode api` with an API key) |
| `cost_limit` | A cap refused the job: `max_cost_usd` (estimate above the cap, no USD estimate, or the price check failed) or `max_credits` on the CLI route (the price is above the cap, unreadable, or the price call failed) | Raise the cap, pick a cheaper model, retry, or set the cap to `0`. Nothing was uploaded, created or submitted |
| `invalid_input` (400, 422, or raised by the plugin) | Bad argument; a blank or whitespace-only prompt; a source image sent to a text-only model; no source image for an edit / image-to-video model; more images than the model takes; an unreadable or blocked reference path | Read the message: it names a model that can do the job or the limit that was exceeded |
| `insufficient_balance` (HTTP 403) | API wallet empty | Top up in `console.higgsfield.ai`. Plan credits do not pay API calls |
| `account_queue_full` (429) | Higgsfield's generation queue for your account is full | Wait for the `Retry-After` the error names. Nothing was created or charged |
| `rate_limited` (429) | Too many requests | Wait out `Retry-After`; the plugin retries 429 itself, three attempts, and 503 on a submit; GET polls retry 408, 429 and 5xx |
| `content_policy` | The safety filter rejected the prompt or the result | Rephrase; drop the source image if that triggered it |
| `timeout` | A deadline passed, including a read timeout on a submit, or a stuck CLI | Raise `image_timeout_s` / `video_timeout_s` / `cli_timeout_s`. A submit that timed out is never re-sent: check the job in the Higgsfield dashboard before retrying, because it may have been accepted and a second submit may charge twice |
| `model_unavailable` (423, 503) | The model is temporarily blocked or disabled | Retry later or switch model |
| `model_not_found` (404 on a submit or estimate) | The service has no model at that path (`{"detail":"model_not_found"}`) | `hermes higgsfield models` for the ids this plugin knows; check the exact path in the console |
| `request_not_found` (404 on a status poll) | The request id or status URL is unknown or no longer kept | Check the job in the Higgsfield dashboard before submitting again |
| `api_error` (405) | The plugin called an endpoint that does not take that method. This is a wrong endpoint, not a missing model | Update the plugin; report the model id and route |
| `api_error` (other) | 409, 5xx, network failure, failed upload, or an unrecognised CLI failure. Non-JSON error bodies are shown as a text slice (300 characters) | Retry; for the CLI, run the same command in a terminal. A submit that answered 408, 500, 502 or 504, timed out while reading the answer, or lost the connection after sending is never re-sent: check the dashboard first |
| `invalid_response` | The job completed without a file URL, or the CLI printed no parseable JSON | Check the job in the dashboard |
| `provider_error` / `canceled` | The job ended `failed` / `canceled` on Higgsfield's side | Retry, or try another model |
| `missing_dependency` | The CLI binary could not be run | `npm install -g @higgsfield/cli`, or set `cli_path` to the absolute path |
| Plugin installed but nothing changes | Not enabled, or Hermes not restarted | `hermes plugins enable higgsfield`, restart; `hermes plugins list` shows the state |
| The wrong model runs | Hermes' `image_gen.model` / `video_gen.model` names another Higgsfield model, which beats the plugin setting (a model from another backend is ignored) | Pick the model in `hermes tools`, or `hermes config set video_gen.model <id>` |
| A prompt that worked now fails with `invalid_input` | You switched model and the new one takes fewer parameters | `hermes higgsfield models` |

`hermes plugins list`, `hermes higgsfield status` and `hermes logs --level WARNING | grep -i higgsfield` cover most of the rest.

## Limits and status

### Status

v0.2.0, beta. The **API route** was run against the live service on 2026-11-27. The **CLI route** has had free live checks only, no paid generation: on 2026-11-27 a logged-in CLI 1.2.2 returned every catalog model's parameter schema (`higgsfield model get <id> --json`, recorded in `tests/fixtures/cli_models/`), the full model list (`higgsfield model list --json`, 125 entries at that moment, recorded in `tests/fixtures/cli_model_list.json`) and priced the plugin's own calls (`higgsfield generate cost`). Every argv the plugin builds is checked against those schemas offline (`tests/test_cli_schema_conformance.py` for the curated models, `tests/test_discovery_conformance.py` for every discovered one), and the argv shape against the real binary (`tests/test_cli_contract.py`, which can never log in or spend). No discovered model has been generated, so their parameters are the schema's word, not a run. A paid CLI generation was attempted on 2026-11-27 and refused before any charge: the account was on a Higgsfield free trial, which only allows Higgsfield's own MCP server (`only_mcp_usage_on_trial_is_available`, now reported as `plan_required`). So the `--json` result of a finished CLI job is still unverified; treat the first CLI generation on a paid plan as the real test and watch the credits.

### Tested against the live service

Real API key, real money, 2026-11-27, four generations, **$0.448** in total; every call succeeded. One API credit was $0.0625 in these estimates. Response shapes (`images[].url`, `video.url`) and polling (`GET /requests/<id>/status`: `queued`, `in_progress`, `completed`) matched what the plugin parses.

| # | Model | Request | Estimate | Time | Result |
|---|---|---|---|---|---|
| 1 | `higgsfield-ai/soul/standard` | 16:9 image | $0.094 (1.5 credits) | 15 s | 1696x960 PNG |
| 2 | `minimax/hailuo-2.3/standard/image-to-video` | 6 s, from image 1 (local file, uploaded) | $0.280 (4.48 credits) | 114 s | 1356x768 h264, 24 fps |
| 3 | `higgsfield-ai/soul/v2/standard` | 16:9 image | $0.004 (0.05 credits) | 23 s | 1696x960 (works live although absent from the published openapi) |
| 4 | `xai/grok-imagine-image-2.0` | reference edit of image 1 (`image_urls`) | $0.070 (1.12 credits) | 33 s | 1280x720 JPG, followed the source composition |

- The local source file in run 2 went through `POST /files/generate-upload-url`, a presigned S3 `PUT`, and the returned `public_url`.
- A `max_cost_usd` of `0.25` refused run 2 before anything was submitted, so the cap works against the real estimate endpoint.
- Free probes: the estimate for Kling 2.5 Turbo Pro text-to-video is `{type: description}` with the text `$0.0525 per video second at 1080p` and no USD figure; the text-only estimate for `xai/grok-imagine-image-2.0` is $0.080.

### Known limitations

- **CLI route: no paid generation yet, and none on a free trial.** Schemas and prices were checked live for free (Status above); a free-trial account cannot generate from the CLI at all (`plan_required`), so use a paid plan or the API route.
- **Minimax Hailuo on the CLI has no resolution control.** Its `resolution` is a string enum of digits (`"512"`, `"768"`, `"1080"`) and the CLI parses a numeric-looking flag value as a number, so `--resolution 768` fails with "should be string, got number" and a quoted value is refused too. The plugin sends no resolution and the CLI default, 768, applies. The same holds for any string parameter whose value is all digits, including in `model_params`.
- **`hermes higgsfield ...` depends on how Hermes loads plugins.** With `plugins.isolation: host` a plugin cannot add `hermes <name>` subcommands; use `/higgsfield ...` in a chat, or `hermes plugins config higgsfield` for the settings screen.
- **One model (or `auto`) per modality, chosen by you.** The agent cannot pick a model per request; `auto` makes the plugin pick per request.
- **`max_cost_usd` is API-only and fails closed.** It refuses what it cannot price, for example a token-priced description, a resolution the rate table does not list or a missing duration. Per-second descriptions (Kling, Seedance, Wan) are now priced from their rate table. See [Costs](#costs). The CLI route has its own cap in credits, [`max_credits`](#cli-credit-cap), off by default.
- **A discovered model is unverified.** Its parameters are read from the CLI's own schema, never from a generation this plugin ran, and the schema's CEL rules are not evaluated: a call can still be refused by the service. That surfaces as `invalid_input` with the CLI's message, and nothing is charged. Seven ids that could only ever be refused for that reason are excluded outright, listed under [Model discovery (CLI route)](#model-discovery-cli-route).
- **A discovered video model usually has no duration control.** The schema has no duration enum and does not state the server's bounds, so the plugin advertises no duration and sends no `--duration`; the model runs at its own default length. A duration in `model_params` is still sent as given.
- **The source-image cap of a discovered model can be an assumption.** Where the schema has `image_references` but no rule for how many, the plugin offers one image and sends at most one, rather than guess the service's limit.
- **Discovery is a snapshot, refreshed on a TTL.** 24 hours by default; `hermes higgsfield models --refresh` asks the CLI immediately, and `model_cache_ttl_hours: 0` turns discovery off (curated 14 only). A curated id that a refresh no longer lists is marked, not hidden.
- **No MCP-only features.** Presets, Soul ID training, Marketing Studio, workflows, audio and 3D are not part of this plugin.
- **Route-dependent capabilities.** Duration, resolution and audio support differ between the two catalogs. 4K is offered by Seedance 2.0 and LTX-2.5 Fast on the API and by several CLI models.
- **`model_params` is not validated.** Entries are sent as given. A flag the model does not accept is rejected by the service or the CLI.
- **The API catalog is a checked subset.** 35 models, each checked against its page on Higgsfield's docs; the docs list more paths than this plugin exposes.

## Design notes

### Why a plugin, and not MCP

Higgsfield ships an MCP server. This plugin takes a different path on purpose.

- **Native tool, no MCP hop.** `image_generate` and `video_generate` call the provider in-process: no MCP server process, no extra `mcp__higgsfield__*` tool names, no second schema to keep in sync.
- **Capabilities are declared per model.** The plugin tells Hermes the selected model's modalities, aspect ratios, durations, resolutions, audio support and reference-image limit, so the tool schema describes the model that will run. Under `auto` it reports the union of the route's candidates instead, so the schema still offers editing and image-to-video.
- **The MCP route is not usable here.** Direct Higgsfield MCP auth fails in Hermes ([hermes-agent#82416](https://github.com/NousResearch/hermes-agent/issues/82416)), and the working connector goes through Nous Portal, which a third-party plugin cannot borrow. MCP mode is on the [roadmap](#roadmap).

### Why the CLI route is allowed (catalog rule 11)

Catalog rule 11 says a plugin never reads another tool's login, such as a vendor CLI's token file. This plugin does not do that:

- The CLI route is opt-in. It runs only with `auth_mode: cli`, set by you (`hermes higgsfield mode cli`, `/higgsfield mode cli`, or CLI in the wizard). `auto` uses the API key or nothing, so installing the CLI never makes the plugin spend from it on its own.
- The CLI login is **host-wide**, not profile-scoped: it lives in the CLI's own config under the user's home, so every Hermes profile on the machine that sets `auth_mode: cli` bills the same Higgsfield account or workspace. The wizard, `mode cli` and `status` say this when the CLI route is chosen or active.
- It never opens, copies, parses or stores the CLI's credentials. It runs Higgsfield's own official, open-source CLI as a subprocess, and the CLI uses its own login for its own user, exactly as if you ran it in a shell. The plugin only passes through `HIGGSFIELD_CONFIG_PATH`, `HIGGSFIELD_CREDENTIALS_PATH` and `HIGGSFIELD_WORKSPACE_ID` to the CLI child, and only when you set them, as pointers so the CLI can find its own config; the plugin never reads them or opens the files they point to.
- No Higgsfield secret is passed to it; a proxy URL can carry its own credentials, which the allowlist in Disclosure names. The child environment is an allowlist, not a copy of yours.
- The plugin never runs `higgsfield auth login`. There is no browser flow from the agent: an unattended run (cron, gateway) fails cleanly with the login hint instead of waiting on a person (catalog rule 12). Every CLI subprocess the plugin runs is listed under [Disclosure](#disclosure) → Subprocess, and nothing else is spawned.
- The API route reads `HIGGSFIELD_API_KEY` only through `agent.secret_scope.get_secret_str`.

## Disclosure

What a user should know before installing, in the terms of the plugin catalog rules.

- **`auto` costs nothing extra.** The choice is made offline from the catalog already in hand — no model round-trip, no extra request, and the same request always picks the same model.
- **Network, API mode.** HTTPS to `api.higgsfield.ai`: submit, status poll, cost estimate and the presigned upload request for local or `data:` reference images. The upload itself goes to the URL Higgsfield returns from `POST /files/generate-upload-url`, without Higgsfield credentials. A public `https` reference URL is passed to Higgsfield as given, and Higgsfield fetches it. The result is downloaded from the URL Higgsfield returns, on whichever host that URL names, without the key. The key itself is sent only over `https` to `api.higgsfield.ai`: a `status_url` on another host or over plain `http` is not followed, and the job is polled at `https://api.higgsfield.ai/requests/<id>/status` instead. No other hosts.
- **Network, CLI mode.** The plugin runs the `higgsfield` binary; the CLI talks to Higgsfield's own endpoints, and the plugin only reads its JSON result. `http(s)` reference images are fetched by Hermes' SSRF-safe downloader into a temporary file, because the CLI takes only paths and upload ids.
- **Desktop.** The optional pane (disabled by default) talks only to the plugin's local dashboard route, which reuses the same client, catalog and cap checks as the agent side and never returns the API key to the renderer. On the CLI route it runs the same free `model list --json` login probe, cached in memory for 60 s.
- **Subprocess.** One `higgsfield` process per CLI generation, plus one short `model list --json` probe for `status`, `doctor`, the setup wizard and the pane's readiness check, plus the discovery calls: `model list --json` and `--version` in `models --refresh`, in the wizard on the CLI route and on the first generation of a discovered model past the cache TTL, and one `model get <id> --json` when a discovered id is selected or first runs (and `generate cost` first when `max_credits` is set). Each with a hard timeout and stdin closed. Nothing runs after a call returns, and nothing spawns from import, the capability report or the default model.
- **Child environment.** An allowlist, never a copy of yours: `PATH`, `HOME`, `TMPDIR`, locale (`LANG`, `LC_ALL`, `LC_CTYPE`), `TZ`, `TERM`, `USER`, `XDG_CONFIG_HOME`, the CLI's own config pointers (`HIGGSFIELD_CONFIG_PATH`, `HIGGSFIELD_CREDENTIALS_PATH`, `HIGGSFIELD_WORKSPACE_ID`; locations and an id, not secrets, passed only when you set them and never read by the plugin), `HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY` (both cases) and `SSL_CERT_FILE` / `SSL_CERT_DIR`. A proxy URL can carry proxy credentials; it is passed because the network needs it. `HIGGSFIELD_API_KEY` and every other `*_KEY` or token variable are withheld. The plugin sets `HIGGSFIELD_DISABLE_TELEMETRY=1`, `HIGGSFIELD_NO_UPDATE_CHECK=1` and `NO_COLOR=1`.
- **What is sent.** The prompt, the parameters you set (aspect ratio, duration, resolution, negative prompt, audio, seed), the model's own catalog defaults where its spec fixes them (`quality`, `variant`, `mode`, `sound`, `generate_audio`, `cfg_scale`, `bitrate_mode`, `prompt_optimizer`) and any source images. Nothing goes to the plugin author, and the plugin has no telemetry.
- **Spend.** Every generation is billed immediately, with no approval prompt from Hermes. `max_cost_usd` refuses an over-cap generation before submitting, on the API route; `max_credits` does the same in plan credits on the CLI route with a free `generate cost` call first. Both are off by default.
- **Credentials.** `HIGGSFIELD_API_KEY` is read through `agent.secret_scope.get_secret_str()`, which honours the active profile, and is never logged, cached to disk or written into the repository. Setup writes it to the profile's `.env` through Hermes' own helper. The CLI's credential stays with the CLI; the plugin never reads or writes the CLI's config or token file.
- **Files.** Results land in the Hermes media cache. A local reference path is resolved (`~` and symlinks) and checked against Hermes' file-safety guard, then read and uploaded (API) or handed to the CLI (CLI). That guard blocks Hermes credential stores and `.env` files, not every secret on disk. On the CLI route, `data:` and `http(s)` references become temporary files under `TMPDIR`, removed after the call. On the API route nothing is staged on disk.
- **Local state.** Two files under `<hermes home>/cache/higgsfield/`: `cli-models.json` (the CLI's model list and parameter schemas, the CLI version, when they were fetched; written by a refresh, or by the `status`/`doctor` probe when the cache is still empty) and `cli-readiness.json` (the last readiness probe: binary path, state, detail, timestamp, good for 300 s). The pane's probe keeps its answer in memory for 60 s and writes neither file. No prompt, image or credential goes into either, and deleting them costs one free refresh.
- **Nothing else.** No shell commands beyond the CLI subprocess, no background processes, no file reads beyond the two caches above, Hermes' own config and profile secret (through its helpers) and the reference images you pass, no core overrides, and **no self-update**: updates arrive by installing a new pinned commit.

## Scripts

Two scripts in `scripts/` are maintainer tooling for checking the plugin; the plugin never imports them, and they are not part of its runtime. Both find Hermes through `--hermes-src`, else `$HERMES_SRC`, else the installed `hermes_cli` package (`scripts/_hermes_src.py`), and exit with status 2 when none is found.

**`scripts/offline_e2e.py`** runs Hermes' real `image_generate` and `video_generate` tools against the real CLI binary with no network and no way to spend. It uses public Hermes surfaces only: `tools.registry.discover_builtin_tools()` and `registry.dispatch(...)`, the same handlers the agent's tool calls reach, and `hermes_cli.config.load_config()`. It refuses to run against the real Hermes home, points `HOME` and `XDG_CONFIG_HOME` at an empty directory so the CLI cannot be logged in, and expects a structured `workspace_missing` error from each of four calls (text and reference image, text and image-to-video) and no staging leftovers. It needs a throwaway Hermes home with the plugin enabled, `auth_mode` set to `cli` and the `higgsfield` binary on `PATH`:

```sh
HERMES_HOME=/path/to/throwaway-home python3 scripts/offline_e2e.py
```

**`scripts/live_smoke.py`** is a gated live test that drives the plugin's real providers with settings from a Hermes home's `config.yaml`. `--model auto` routes the run through `auto.choose` and prints the pick and its reason before pricing it, so the router can be exercised against the live catalog. Nothing runs unless you say so. The script never reads the API key itself: the plugin's own lookup (`agent.secret_scope.get_secret_str`) finds it, and with no profile scope active that falls through to the process environment, so for a single-profile run you export `HIGGSFIELD_API_KEY` in the shell. Whether a key is there is the plugin's own availability check; without one the API route is refused before any HTTP call. Only `--dry-run` uses a placeholder key, because it sends nothing. The key is never printed or logged. Flags: `--route api|cli`, `--kind image|video|both`, `--model`, `--prompt`, `--aspect-ratio`, `--start-image` (local image for edit or image-to-video), `--hermes-home`, `--dry-run`, `--estimate-only`, `--i-accept-spend` (required to generate), `--max-usd` (API, default 0.25, checked against the estimate before submitting), `--max-credits` (CLI, checked against `higgsfield generate cost`), `--allow-unknown-cost`, `--no-cost-probe`, `--log` (JSONL, one line per paid call, default `<HERMES_HOME>/higgsfield-live-smoke.jsonl`). The API runs recorded under "Tested against the live service" follow this pattern:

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

## Roadmap

- **MCP mode as a third route.** Blocked upstream: direct Higgsfield MCP auth fails in Hermes ([#82416](https://github.com/NousResearch/hermes-agent/issues/82416)).
- **A paid CLI run.** The CLI login is done and its schemas, model list and prices were read live on 2026-11-27; the remaining blocker is a paid plan, because the Higgsfield free trial refuses CLI generation with `plan_required`. So the `--json` payload of a finished CLI job is still unverified.
- **Marketing Studio, presets and Soul ID.** Need surfaces Hermes' tools do not have.
- **Audio and 3D.** The CLI exposes these job types; Hermes' tools do not.
- **An API audio switch for more models.** Wan 3.0 takes `audio`; the others generate sound by default with no toggle.

## Contributing

Issues and pull requests are welcome at [sarptrk/hermes-higgsfield](https://github.com/sarptrk/hermes-higgsfield). Useful: a model path or CLI id that is wrong, a parameter a model accepts that the plugin drops, a pricing change.

```sh
hermes plugins validate . --install-deps
pytest tests
```

Tests run offline against a mocked API and a stubbed CLI; nothing in the suite spends money or needs a key. They need Hermes Agent importable: installed in the same Python, or a checkout named by `HERMES_SRC=/path/to/hermes-agent`. Without either, every test module is skipped with that reason instead of erroring. Conventional Commits, one logical change per PR.

## License

MIT, see [LICENSE](LICENSE). © 2026 Sarp Turker.

Not affiliated with, endorsed by, or supported by Higgsfield. Higgsfield, Soul and the model names used above are the property of their respective owners. This is an independent plugin that talks to Higgsfield's public API and its official CLI.
