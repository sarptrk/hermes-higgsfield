# hermes-higgsfield

Higgsfield image and video generation as a native Hermes backend — through the Cloud API on prepaid USD, or through the official Higgsfield CLI on your plan credits.

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![Hermes >= 0.23.4](https://img.shields.io/badge/hermes-%3E%3D0.23.4-6f42c1.svg)](https://github.com/NousResearch/hermes-agent)
[![Status: private beta](https://img.shields.io/badge/status-private%20beta-orange.svg)](#status)


---

## What it does

The plugin registers one image provider and one video provider under the provider id `higgsfield`. Once selected, Hermes's own `image_generate` and `video_generate` tools run on your Higgsfield account — text-to-image, image editing with a source image, text-to-video and image-to-video. It adds no tools of its own; the tool surface you already use stays the same.

Two routes to the same models:

- **API** — Higgsfield Cloud, prepaid USD, a `key_id:key_secret` pair. Independent of any subscription.
- **CLI** — your Higgsfield plan credits, through the official `higgsfield` CLI that the plugin calls as a subprocess.

Per-route model catalogs, a setup wizard, and switching between models with a slash command. Nothing is chosen by the agent: the model is configuration, and you change it.

## Why a plugin, and not MCP

Higgsfield ships an MCP server, and Hermes can already talk to it through Nous Portal. This plugin takes a different path on purpose.

- **Native tool, no MCP hop.** `image_generate` / `video_generate` call the provider in-process. No MCP server process, no extra `mcp__higgsfield__*` tool names competing for the model's attention, no second schema to keep in sync with Hermes's own.
- **Same result shape as every other backend.** Output is downloaded into the Hermes media cache and returned as the usual `{"success", "image" | "video", "modality", "model", ...}` dict, so switching providers does not change how the agent handles a result.
- **Capabilities are declared, not guessed.** Aspect ratios, durations, resolutions, audio and reference-image limits come from the selected model's spec, so `video_generate`'s schema only offers what the model actually accepts.
- **The MCP route is not usable here.** Direct Higgsfield MCP auth fails in Hermes ([hermes-agent#82416](https://github.com/NousResearch/hermes-agent/issues/82416)); the working MCP connector goes through Nous Portal, which a third-party plugin cannot borrow. MCP mode is on the [roadmap](#roadmap).

## Status

v1, private beta. The code, the manifest and the tests were built against Higgsfield's published docs, the Cloud API's `openapi.json`, the CLI's own help output and mocked HTTP — **no generation has been run against a live account yet**. Model ids, prices and API paths are the documented ones; anything that could not be confirmed is marked † below. Treat the first live run as the real test, and check the cost before you start.

## Known limitations (v1)

- **No live run yet.** Everything above is documented behaviour verified against mocks; see Status.
- **`hermes higgsfield …` depends on how Hermes loads plugins.** When Hermes runs plugins in its own process (`plugins.isolation: host`) a plugin cannot add `hermes <name>` subcommands, so use `/higgsfield …` in a chat, or `hermes plugins config higgsfield` for the settings screen. In a plugin-process setup the subcommand exists.
- **One model per modality, chosen by you.** The agent cannot pick a model per request — a deliberate upstream rule, so switching is a command.
- **No MCP-only features.** Presets, Soul ID training, Marketing Studio, Genjutsu/workflows, audio and 3D are not part of this plugin; the Higgsfield MCP connector still covers those.
- **Route-dependent capabilities.** Video length, resolution and audio support differ between the API and CLI catalogs; the tools' schemas follow the active route and the selected model.
- **API image models are text-only.** Reference editing works on the CLI route; on the API route the two Soul models accept text only.
- **4K needs the CLI route.** `image_generate`'s own `resolution` control offers 1K and 2K; 4K is reachable through the CLI route or `model_params`.
- **`max_cost_usd` is API-only.** The CLI prices in credits, so the cap is not applied there.

## Requirements

| | Requirement | Notes |
|---|---|---|
| Hermes | **0.23.4 or newer** | `requires_hermes` in `plugin.yaml`; the version this was built and tested against. |
| Python | **3.11+** | Same floor as Hermes. Beyond the `requests` and `httpx` Hermes already pins, the plugin adds no Python dependencies. |
| Higgsfield account | One of the two routes | Cloud API key, or the CLI logged into a plan. |
| Higgsfield CLI | **Only for CLI mode** | `npm install -g @higgsfield/cli`; binary `higgsfield`. The argv here was checked against 1.2.2 (`generate`, `workspace`, `--json`, `--wait-timeout`). |
| Network | Outbound HTTPS | `api.higgsfield.ai` in API mode; the CLI's own endpoints in CLI mode. See [Disclosure](#disclosure). |

Install the CLI where Hermes runs, not on your laptop, unless Hermes runs there too. A container or a remote server needs its own copy and its own login.

## Install

```sh
hermes plugins install sarptrk/hermes-higgsfield --ref <40-char-commit-sha> --enable
```

`--ref` takes a full 40-character commit SHA. Branches, tags and short SHAs are refused by the loader, which is the point: you run the commit you reviewed. Drop `--enable` if you would rather answer the enable prompt yourself.

A plugin installed from git is not active until it is enabled, so if you skipped the prompt:

```sh
hermes plugins enable higgsfield
```

The name to enable is `higgsfield` (the manifest name). The install directory is `~/.hermes/plugins/hermes-higgsfield/`, and the loader accepts that name too.

Then select the backends:

```sh
hermes config set image_gen.provider higgsfield
hermes config set video_gen.provider higgsfield
```

`hermes tools` lists the same choice as a **Higgsfield** row under Image Generation and under Video Generation, with the API console link beside the key field. Restart Hermes after installing; a running session keeps the providers it loaded at startup.

If you install without a key and without the CLI, the plugin loads, shows up in the pickers, and reports itself unavailable — it does not fail the whole plugin list.

## Auth modes

One setting, `auth_mode`, picks the route: `auto` (default), `api` or `cli`. `auto` takes the API key if one is present, otherwise the CLI if the binary is on `PATH`, otherwise reports the plugin unavailable. It decides offline, from a secret lookup and `shutil.which` — no network call, no subprocess.

| | **API** (`auth_mode: api`) | **CLI** (`auth_mode: cli`) |
|---|---|---|
| Billing | Prepaid USD wallet on Higgsfield Cloud | Your Higgsfield plan credits |
| Independent of a plan | Yes | No — it is the plan |
| Credential | `key_id:key_secret` from [console.higgsfield.ai](https://console.higgsfield.ai) | None given to the plugin; the CLI owns its own login |
| Stored as | `HIGGSFIELD_API_KEY`, read per request through Hermes secret scope | Nothing stored by the plugin |
| How the plugin talks | HTTPS to `api.higgsfield.ai`, the key in an `Authorization` header (`Key` scheme) | `higgsfield generate create … --wait --json` as a subprocess |
| Cost control | `POST /estimate/<model-path>` before submitting; `max_cost_usd` refuses above the cap | Plan credits at standard rates; `max_cost_usd` does not apply (the CLI prices in credits) |
| Unlimited / free generations | Not applicable — every call is billed per generation | **No.** Unlimited and free generations are web-only |
| Needs a browser | No | Yes, once, for `higgsfield auth login` |
| Works on a headless server | Yes, straight away | Yes, with an SSH tunnel for the one-time login |
| Model catalog | Smaller; the published `openapi.json` lists a subset | Larger; the CLI's own model list |
| Best for | Servers, cron, unattended agents, a hard USD budget | People already paying for a Higgsfield plan |

### API mode — prepaid USD

1. Open [console.higgsfield.ai](https://console.higgsfield.ai), create an API key, and copy it in the form `key_id:key_secret`. The wallet behind it is separate from any plan and is topped up in USD.
2. Run the wizard and choose API:

   ```sh
   hermes higgsfield setup
   ```

   Or enter the key in `hermes tools` → Image Generation → Higgsfield. Either way it lands in the profile's `.env` as `HIGGSFIELD_API_KEY` and is read per request through `agent.secret_scope.get_secret()`, so a second profile can hold a different key.
3. Pick an image model and a video model in the wizard. Say yes when it offers to set `image_gen.provider` and `video_gen.provider` to `higgsfield`.
4. Optional, and worth it: cap the spend.

   ```sh
   hermes config set plugins.entries.higgsfield.settings.max_cost_usd 0.50
   ```

5. Check it: `hermes higgsfield status`.

API keys are not OAuth. There is no `hermes auth` flow for Higgsfield: a plugin can only register an OAuth client against a vendor's own authorization server, and Higgsfield has none for third parties. The key is the whole credential. `hermes setup` does not offer it either — plugins cannot hook into the setup wizard — which is why this ships `hermes higgsfield setup`.

### CLI mode — plan credits

1. Install the official CLI where Hermes runs:

   ```sh
   npm install -g @higgsfield/cli
   higgsfield --version
   ```

2. Log in. This opens a browser and stores the session where the CLI keeps it:

   ```sh
   higgsfield auth login
   ```

   On a server without a browser, use the [tunnel recipe](#login-from-a-headless-server).

3. Select a workspace, if the CLI says it has none:

   ```sh
   higgsfield workspace list
   higgsfield workspace set <workspace_id>
   ```

   `higgsfield account status` should then print your plan and credit balance. `higgsfield workspace unset` bills your personal account instead of a team workspace.

4. Run the wizard and choose CLI. It checks the binary, checks that the CLI is logged in, and asks for the image and video models:

   ```sh
   hermes higgsfield setup
   ```

The plugin never runs `higgsfield auth login` itself and never reads the CLI's token file. If the CLI is not logged in, a generation fails with `auth_required` and the fix command in the message.

> [!WARNING]
> **Plan credits are spent by the CLI, at standard rates.**
> Every generation the plugin runs through the CLI — including one the agent starts on its own — deducts plan credits at Higgsfield's standard rates. Unlimited and free generations apply only on the higgsfield.ai website; they do not apply to the CLI, to MCP, or to anything an agent does. The Higgsfield Developer Terms apply to what you generate, and you are responsible for it. The CLI login is yours: the plugin does not read, copy or store it, so anything the agent generates is billed to the account that CLI is logged into. `max_cost_usd` covers API mode only: the CLI prices in credits with no verified USD ratio, so watch the first few CLI runs yourself.

### Login from a headless server

`higgsfield auth login` is a browser OAuth flow that redirects to `http://localhost:<port>/callback`. On a machine with no browser it writes a local `sign-in.html` and waits for that callback, which never arrives unless you carry it back. An SSH tunnel does that.

```sh
# on your laptop — the local port must match --port below
ssh -L 8790:127.0.0.1:8790 user@server

# in that session, on the server
higgsfield auth login --port 8790
```

The CLI prints a URL (and writes it into `sign-in.html`). Open that URL in your **local** browser, approve on Higgsfield, and keep the SSH session open until the CLI reports success — the callback travels back through the tunnel. Then confirm with:

```sh
higgsfield account status
```

The same tunnel is enough for the plugin afterwards; nothing about generation needs a browser or an open port.

## Usage

Ask Hermes for an image or a video the way you always do. The examples below are the tool calls the agent makes; in chat, plain language is enough.

### Images

```python
image_generate(prompt="A ceramic mug on a concrete bench, morning light", aspect_ratio="portrait")
image_generate(prompt="Same scene at night, single warm lamp", image_url="/root/shots/mug.png")
image_generate(prompt="Product shot, three variants", aspect_ratio="square", reference_image_urls=["/root/shots/a.png", "/root/shots/b.png"])
```

- `landscape` / `square` / `portrait` become 16:9 / 1:1 / 9:16, or the nearest ratio the model offers.
- A local file in `image_url` or `reference_image_urls` is inlined as a data URI by Hermes; the plugin uploads it through a presigned URL before submitting, so local paths work.
- A model marked text-only refuses a source image with `invalid_input` naming an image-capable alternative — nothing is uploaded and nothing is billed. Check the **In** column below before asking for an edit.
- On the API route both image models are text-only today, so reference editing needs the CLI route.
- Seed, negative prompt and resolution are passed only where the model documents them.

### Video

```python
video_generate(prompt="Waves breaking on a pier at dusk", duration=5, aspect_ratio="16:9", resolution="1080p")
video_generate(prompt="Slow push in on the lighthouse", image_url="https://example.com/frame.jpg", duration=5)
video_generate(prompt="A street at night, rain", duration=10, audio=True, negative_prompt="text, watermark")
```

- A duration the model does not offer snaps to the nearest one it does (for example `7` becomes `5` or `10` on Kling, whichever is closer).
- `audio=True` is only sent to models with native sound; on the others it is dropped.
- Image-to-video on the API route needs a model whose path ends in `image-to-video`. On the CLI route the same `job_set_type` takes `--start-image`.

The finished file is downloaded into the Hermes media cache and that path is returned. If the download fails, the URL Higgsfield returned is returned instead. The result's `extra` carries the job id, the route (`api` / `cli`), the model id and the cost when Higgsfield reported one.

### Models — CLI route

These ids are the CLI's `job_set_type` values. In CLI mode they are what `image_model` / `video_model` accept.

**Image**

| id | Name | In | Aspect ratios | Resolution | Notes |
|---|---|---|---|---|---|
| `gpt_image_2_5` | GPT Image 2.5 | text, image (16 refs) | 1:1 … 21:9, `auto` | 1k, 2k, 4k | **Default.** Design, infographics, on-image text. ~30–60 s |
| `nano_banana_2` | Nano Banana Pro | text, image (14) | 1:1 … 21:9 | 1k, 2k, 4k | Photoreal, reference-guided edits. ~20–40 s |
| `nano_banana_flash` | Nano Banana 2 | text, image (8) | 1:1 … 21:9 | 1k, 2k, 4k | Fast iteration. ~8–15 s |
| `seedream_v4_5` | Seedream 4.5 | text, image (14) | 1:1 … 21:9 | — | Styled illustration, posters. ~15–30 s |
| `text2image_soul_v2` | Higgsfield Soul V2 | text, image (1) | 1:1, 4:3, 3:4, 3:2, 2:3, 16:9, 9:16 | 1.5k, 2k | Higgsfield's own portrait/character model |
| `flux_2` | FLUX.2 | text, image (8) | 1:1, 4:3, 3:4, 16:9, 9:16 | 1k, 2k | Texture-heavy renders, little typography |

**Video**

| id | Name | In | Duration | Resolution | Audio | Notes |
|---|---|---|---|---|---|---|
| `seedance_2_5` | Seedance 2.5 | text, image (9) | 1–12 s | 480p, 720p, 1080p | yes | **Default.** General-purpose video. † |
| `kling3_0` | Kling v3.0 | text, image (1) | 5 s, 10 s | — | yes | Cinematic motion, native sound |
| `kling3_0_turbo` | Kling 3.0 Turbo | text, image (1) | 5 s, 10 s | 720p, 1080p | — | Faster, cheaper Kling |
| `veo3_1` | Google Veo 3.1 | text, image (1) | 4 s, 6 s, 8 s | — | yes | Google's model with audio |
| `veo3_1_lite` | Google Veo 3.1 Lite | text, image (1) | 4 s, 6 s, 8 s | — | off by default | Cheapest Veo tier |
| `minimax_hailuo` | Minimax Hailuo | text, image (1) | 6 s, 10 s | 512, 768, 1080 | — | Expressive character motion |
| `seedance_2_0` | Seedance 2.0 | text, image (9) | 1–12 s | 480p … 4k | yes | Multi-reference video with sound |
| `wan2_7` | Wan 2.7 | text, image (1) | 1–10 s | 720p, 1080p | — | Start and end frames |

### Models — API route

These are model **paths**, and they are not interchangeable with the CLI ids. The published `openapi.json` lists only a subset of what the console offers; coverage here is deliberately small rather than guessed.

**Image**

| Path | Name | In | Resolution | Notes |
|---|---|---|---|---|
| `higgsfield-ai/soul/standard` | Soul Standard | text | 2K, 4K | **Default.** The path the published openapi lists. † |
| `higgsfield-ai/soul/v2/standard` | Soul V2 Standard | text | 2K, 4K | Opt-in: documented at docs.higgsfield.ai, absent from the published openapi. † |

**Video**

| Path | Name | In | Duration | Notes |
|---|---|---|---|---|
| `kling-video/v2.5-turbo/pro/text-to-video` | Kling 2.5 Turbo Pro (t2v) | text | 5 s, 10 s | **Default.** Kling quality tier |
| `kling-video/v2.5-turbo/pro/image-to-video` | Kling 2.5 Turbo Pro (i2v) | image (1) | 5 s, 10 s | Animate a still |
| `kling-video/v2.5-turbo/standard/image-to-video` | Kling 2.5 Turbo Standard (i2v) | image (1) | 5 s, 10 s | Cheaper image-to-video |
| `minimax/hailuo-2.3/standard/text-to-video` | Hailuo 2.3 (t2v) | text | 6 s, 10 s | Prompt optimizer on by default |
| `minimax/hailuo-2.3/standard/image-to-video` | Hailuo 2.3 (i2v) | image (1) | 6 s, 10 s | Animate a still with Hailuo |

† Not exercised against a live account. If a path is wrong the service answers `404` and the plugin reports `model_not_found` with the id it tried — check the exact path in `console.higgsfield.ai` and set it with `/higgsfield model`.

### Switching models in chat

The agent does not pick models, and neither tool accepts a `model` argument you can rely on: Hermes removed per-request model choice from `video_generate`, and `image_generate` never had one ([hermes-agent#83080](https://github.com/NousResearch/hermes-agent/issues/83080)). A model is a setting. You change it, from the chat or from a shell:

```
/higgsfield status
/higgsfield models image
/higgsfield model video kling3_0
/higgsfield mode api
```

```sh
hermes higgsfield status
hermes higgsfield models video
hermes higgsfield model image higgsfield-ai/soul/standard
hermes higgsfield mode cli
hermes higgsfield setup
```

If `hermes higgsfield` is not a known command on your machine, the plugin is running with `plugins.isolation: host`; use the same verbs as `/higgsfield status`, `/higgsfield models video`, `/higgsfield model image …`, `/higgsfield mode cli` in a chat, and `hermes plugins config higgsfield` for the settings screen.

| Command | What it does |
|---|---|
| `status` | Active route, resolved image and video model, credential state, deadlines |
| `models` | The ids the active route exposes, with what each one accepts. Add `image` or `video` to narrow it |
| `model` | Sets `image_model` / `video_model`: `model video kling3_0`. Rejects an id that is not in the active route's catalog |
| `mode` | Sets `auth_mode`: `mode api` or `mode cli`. `auto` is only settable in config |
| `setup` | The wizard: route, credential, models, provider selection |

Precedence for a generation: `image_model` / `video_model` if set and valid for the active route → `image_gen.model` / `video_gen.model` if that id is in the route's catalog → the route default. A foreign id (an OpenRouter slug sitting in `image_gen.model`, say) is ignored rather than sent to Higgsfield, where it could only fail or bill the wrong model. A model set for the API route is not carried over to the CLI route, because the ids differ.

## Configuration

Every key below lives under `plugins.entries.higgsfield.settings.` in `config.yaml`, and is also settable from `hermes tools` → the plugin's settings screen.

| Key | Type | Default | Effect |
|---|---|---|---|
| `auth_mode` | `auto` \| `api` \| `cli` | `auto` | Which route to use. `auto` prefers the API key, then the CLI binary. Force one to pin it. |
| `api_key` | secret (`HIGGSFIELD_API_KEY`) | — | Cloud API credential, `key_id:key_secret`. Only read in API mode. |
| `image_model` | string | `""` | Image model id from the active route. Empty = route default. |
| `video_model` | string | `""` | Video model id from the active route. Empty = route default. |
| `max_cost_usd` | float | `0.0` | Refuse a generation whose API estimate exceeds this. `0` disables the check; the CLI route is not capped. |
| `image_timeout_s` | float | `300.0` | Deadline for one image, submission to result. |
| `video_timeout_s` | float | `900.0` | Deadline for one video, submission to result. |
| `cli_timeout_s` | float | `1200.0` | Hard limit for one `higgsfield generate create … --wait` subprocess. |
| `cli_path` | string | `""` | Path to the `higgsfield` binary. Empty = look it up on `PATH`. |
| `model_params` | dict | `{}` | Extra flags per model id, e.g. `{"kling3_0": {"mode": "pro"}}`. Only flags the model documents are passed through. |

```sh
hermes config set plugins.entries.higgsfield.settings.video_model kling3_0
hermes config set plugins.entries.higgsfield.settings.image_timeout_s 420
hermes config set plugins.entries.higgsfield.settings.max_cost_usd 0.75
```

Secrets are not set with `hermes config set`; use `hermes higgsfield setup` or `hermes tools`.

## Costs

Every generation is billed — to the API wallet in API mode, to your plan credits in CLI mode. Hermes does not ask for approval before a generation, and a run that times out may still finish and be billed.

Published rates, as of Higgsfield's September 2026 rate card. Prices change; `console.higgsfield.ai` is authoritative, and `higgsfield generate cost <job_type>` returns the credit cost the CLI will charge.

| Model | Published rate | In this plugin's catalogs |
|---|---|---|
| Soul 2 | **$0.0032 / image** | `higgsfield-ai/soul/standard` (API) |
| Marketing Studio Image | $0.0059 / image | not in v1 |
| Kling 2.6 | **$0.07 / second** | not listed — the API catalog carries Kling 2.5 Turbo, the CLI catalog Kling 3.0 |
| Seedance 2.5 | **$0.0738 / second** | `seedance_2_5` (CLI) |
| Kling 3.0 | **$0.112 / second** | `kling3_0`, `kling3_0_turbo` (CLI) |
| MiniMax H3 | **$0.13 / second** | not listed — the catalog carries Hailuo 2.3 |
| Wan 3.0 | **$0.20 / second** | not listed — the catalog carries Wan 2.7 |
| DoP | $0.125 / generation | not in v1 |

At those rates: a 5-second Kling 3.0 clip is about **$0.56**, a 10-second Seedance 2.5 clip about **$0.74**, and 100 Soul 2 images about **$0.32**. Anything not in the table — every other model in either catalog — is *see console.higgsfield.ai*; do not assume a cheaper tier because a model is smaller.

**`max_cost_usd` is estimate-first.** In API mode the plugin calls `POST /estimate/<model-path>` with the request it is about to send, and refuses the generation if the returned amount is above the cap — nothing is submitted, nothing is billed, and the error says what the estimate was. On the CLI route there is no cap: the CLI prices in credits and no verified USD-per-credit ratio exists, so the plugin does not pretend to compare. With `0` (the default) the check is off either way. The cap is a guard rail for the model you selected, not a budget across a session: five generations each under the cap still add up.

Failed and rejected generations are not charged by the Cloud API. A generation that times out locally may still complete and be charged server-side.

## Troubleshooting

| What you see | Cause | Fix |
|---|---|---|
| `auth_required` (HTTP 401) | API key missing, malformed, or revoked | `hermes higgsfield setup`, paste a fresh `key_id:key_secret`. The key must contain the colon |
| `auth_required` in CLI mode | CLI not logged in, or logged into an expired session | `higgsfield auth login`, then `higgsfield account status` |
| `workspace_missing` | CLI is logged in but no billing workspace is selected | `higgsfield workspace list`, then `higgsfield workspace set <id>` |
| `invalid_input` | Bad argument, or a source image a text-only model cannot take | Read the message: it names a model that can do the job |
| `insufficient_balance` (HTTP 403) | API wallet empty | Top up in `console.higgsfield.ai`. Plan credits do not pay API calls |
| `account_queue_full` | Your account already has the maximum 20 generations running | Wait for the `Retry-After` the error names, then submit again. Nothing was created or charged |
| `rate_limited` (HTTP 429) | Too many requests | Wait out `Retry-After`; the plugin already retries 408, 429 and 5xx itself before giving up |
| `content_policy` | The model rejected the prompt or the result as NSFW | Rephrase; drop the source image if that is what triggered it. Rejected generations are not charged |
| `timeout` | The deadline passed | Raise `image_timeout_s` / `video_timeout_s` / `cli_timeout_s`. The job may still finish and bill — check before resubmitting |
| `model_unavailable` (423, 503) | The model is temporarily blocked or disabled | Retry later, or switch model with `/higgsfield model` |
| `model_not_found` (404) | The id is not a path this API serves | `hermes higgsfield models` for the ids this plugin knows; check the exact path in the console |
| `invalid_input` (400, 422) | A parameter the model does not accept | Check the aspect ratio, duration and resolution columns above; the plugin clamps, it does not invent |
| `higgsfield: command not found` | CLI mode with no binary on `PATH` | Install `@higgsfield/cli`, or set `cli_path` to the absolute path |
| `Error: No workspace selected.` | The CLI is logged in but no workspace is chosen | `higgsfield workspace list`, then `higgsfield workspace set <id>` — or `higgsfield workspace unset` to bill your personal account |
| Plugin is installed but nothing changes | It is not enabled, or Hermes was not restarted | `hermes plugins enable higgsfield`, then restart. `hermes plugins list` shows the state |
| The wrong model runs | `image_gen.model` / `video_gen.model` holds a model from another backend; a foreign id is ignored | Set the model with `/higgsfield model …`, or clear the shared `image_gen.model` |
| `400` on a prompt that worked before | The model was switched and the new one has a narrower parameter set | `hermes higgsfield models` for what the current model accepts |

`hermes plugins list`, `hermes higgsfield status` and `hermes logs --level WARNING | grep -i higgsfield` cover most of the rest. Every error the plugin raises carries a stable `error_type` from this table plus a one-line fix in `hint`, so the fix is usually in the message itself.

## Disclosure

What a user should know before installing, in the terms of the plugin catalog rules.

- **Network (API mode).** HTTPS to `api.higgsfield.ai` — the submit call, the status poll, the cost estimate, and the presigned upload request for any local or data-URI reference image. The upload itself goes to the URL Higgsfield returns from `POST /files/generate-upload-url`, on Higgsfield's file store. The finished file is downloaded from the URL Higgsfield returns in the job result, on whichever host that URL names. No other hosts.
- **Network (CLI mode).** The plugin runs the `higgsfield` binary as a subprocess with `HIGGSFIELD_DISABLE_TELEMETRY=1` in its environment. The CLI talks to Higgsfield's own endpoints; the plugin neither proxies nor inspects those requests beyond reading the JSON result.
- **What is sent.** The prompt, the parameters you set (aspect ratio, duration, resolution, negative prompt, audio, seed) and any reference images. Nothing is sent to the plugin author, and there is no telemetry of any kind.
- **Spend.** Every generation is billed, immediately, with no approval prompt from Hermes. API mode bills the prepaid USD wallet; CLI mode deducts plan credits at standard rates. `max_cost_usd` refuses an over-cap generation before submitting, on the API route. It is a per-generation cap, not a session budget.
- **Subprocess.** One `higgsfield` process per generation in CLI mode, with a hard timeout (`cli_timeout_s`). The plugin never starts `higgsfield auth login`, never reads or copies the CLI's token file, and never writes to the CLI's config.
- **Credentials.** `HIGGSFIELD_API_KEY` is read per request through `agent.secret_scope.get_secret()`, which honours the active profile, and is never logged, cached to disk or written into the repository. Setup writes it to the profile's `.env` through Hermes's own helper. The CLI's credential stays with the CLI.
- **Files.** Results land in the Hermes media cache. Temporary files for data-URI references go to the system temp directory (`TMPDIR`) and are removed after the upload.
- **Nothing else.** No shell commands beyond the CLI subprocess above, no background processes once a call returns, no local file reads except the reference images you pass (each checked against Hermes's own file-safety guard before it is opened) and the plugin's own temp files, no core overrides, and **no self-update** — updates arrive by installing a new pinned commit.

## Roadmap

- **MCP mode as a third route.** Blocked upstream: direct Higgsfield MCP auth fails in Hermes ([#82416](https://github.com/NousResearch/hermes-agent/issues/82416)). Would go through `ctx.call_mcp` with an explicit allowlist.
- **Live model discovery.** `higgsfield model list --json` cached with a TTL, so the CLI catalog tracks the service instead of this file; the same for the API catalog once the console's full path list is mapped.
- **Marketing Studio and presets.** Product-photo flows and saved presets — the intent routing an MCP server does and a plugin does not.
- **Soul ID.** Character training and reuse, which needs a persistent identity object the current provider ABC has no place for.
- **Audio and 3D.** The CLI already exposes audio and 3D job types; Hermes's tools do not, so these wait on the tool surface.
- **More API models.** Every path verified against a live account before it is listed.

## Contributing

Issues and pull requests are welcome at [sarptrk/hermes-higgsfield](https://github.com/sarptrk/hermes-higgsfield). Useful things to send: a model path or CLI id that is wrong, a parameter a model accepts that the plugin drops, a pricing change.

Run the checks before opening a PR:

```sh
hermes plugins validate . --install-deps
pytest tests
```

Tests run offline against a mocked API and a stubbed CLI; nothing in the suite spends money or needs a key. Conventional Commits, one logical change per PR.

## License

MIT — see [LICENSE](LICENSE). © 2026 Sarp Turker.

Not affiliated with, endorsed by, or supported by Higgsfield. Higgsfield, Soul, and the model names used above are the property of their respective owners. This is an independent plugin that talks to Higgsfield's public API and its official CLI.
