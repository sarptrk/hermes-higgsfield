# Models

Both routes' catalogs, how a model is chosen, and what each model accepts.

## Switching models in chat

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

## Commands

| Command | What it does |
|---|---|
| `status` | See [Check readiness](setup.md#check-readiness) |
| `doctor [--refresh]` | Preflight, one independent line per check with its fix: API key stored, CLI binary and version, CLI login, model-cache age, both cost caps, and whether each configured model exists in the active route's catalog. Exit 0 when no line is broken, 1 otherwise. Free by construction: the only subprocesses are the CLI's own `--version` and its cached `model list`; `--refresh` adds one more list call on the CLI route, and says so when there is nothing to refresh (API route, discovery off, no binary) |
| `models [image\|video] [--refresh]` | The ids the active route exposes, with name, speed and what each accepts. On the CLI route the source of each id is shown: `[curated]`, `[discovered (unverified)]`, or `[not listed by Higgsfield on <date>]`. `--refresh` asks the CLI for the current list once (see [Model discovery (CLI route)](discovery.md#model-discovery-cli-route)) |
| `model <image\|video> <id>` | Sets `image_model` / `video_model`. Rejects an id that is not in the active route's catalog. A discovered id is accepted once its schema is read (`higgsfield model get`), and an id whose schema cannot be driven is refused with the reason |
| `mode <api\|cli\|auto>` | Sets `auth_mode` and prints the route it resolves to |
| `auto explain <image\|video> [--reference] [--audio] [--aspect] [--duration] [--quality high]` | Prints how `auto` would choose for that request: the filter result, the order it walks, the pick and its reason. `--quality` defaults to the configured `auto_quality`. Sends nothing |
| `setup` | The wizard: route, credential, models, provider selection. Terminal only; `/higgsfield setup` points you to it |

Precedence for a generation, first hit wins, and each candidate counts only if it is in the active route's catalog: (1) the model Hermes passes to the provider, (2) Hermes' `image_gen.model` / `video_gen.model` (what `hermes tools` writes), (3) the plugin's `image_model` / `video_model`, (4) the route default. Hermes itself calls the provider with `<kind>_gen.model` and builds the tool schema from it, so the plugin follows the same order: the capabilities and default model it reports, and the model that runs, always agree, and a selected image-to-video model gets an `image_url` parameter in the tool schema. `/higgsfield model` and the setup wizard say so when `<kind>_gen.model` names a different Higgsfield model; the plugin never writes `<kind>_gen.model` itself. A foreign id (an OpenRouter slug in `image_gen.model`, say) is skipped rather than sent to Higgsfield, and it does not turn `auto` off; an explicit id this route can run beats a plugin setting of `auto`. A model set for one route is not carried to the other, because the ids differ.

## How a request maps to a model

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

![Source image on the left, Grok Imagine edit on the right](../assets/edit-before-after.jpg)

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

## All models

The 14 models the plugin ships by hand are in the CLI catalog below. On 2026-11-27 the CLI's `higgsfield model list --json` listed 125 models, and the plugin offers the image and video ones on the CLI route, added to the curated 14 and never replacing them. How many depends on how much of the list has been read: a discovered id's schema is fetched only when it is first selected, so a **fresh refresh advertises 76 ids (44 image, 32 video)** as prompt-only stubs, while **once every schema has been read 49 remain driveable (29 image, 20 video)** and the other 27 are refused at selection with the schema's own reason. Both figures are snapshots of the same 125-model list, taken on 2026-11-27, not a fixed number: the plugin offers whatever the live list yields. The two tables below itemise the 49. A curated id always wins: its hand-verified quirks (mode switches, digit-only enums, size parameters) stay as documented here, and the defaults are unchanged. How the list is fetched, cached and turned into a spec is on [Model discovery (CLI route)](discovery.md#model-discovery-cli-route).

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

`—` means the plugin sends no such parameter. Source images are what the plugin accepts, not the service's limit: `1 start image` is one `--start-image`, `up to N` is `--image-references` (N from the schema's own rule, or 1 when the schema is silent — the plugin's assumption, see [Known limitations](design.md#known-limitations)). Duration is advertised only where the schema has an integer enum, so most discovered video models run at their own default length. Prices for these ids are not in the tables above: `higgsfield generate cost` prices any of them for free, and `max_credits` makes the plugin do that before it spends.

<details><summary>All API route models (35)</summary>

These are model **paths**, not interchangeable with the CLI ids. All 35 entries were checked against their page in Higgsfield's per-model docs on 2026-11-27; the published `openapi.json` is not the full list, and the console offers paths this plugin still leaves out. Prices are the live free `POST /estimate` answers from the same day.

**Image**

| Path | Name | In | Resolution | Price | Notes |
|---|---|---|---|---|---|
| `higgsfield-ai/soul/v2/standard` | Soul V2 Standard | text | 720p, 1080p | $0.004 | Absent from the published openapi; works live. Live-tested |
| `higgsfield-ai/soul/standard` | Soul Standard | text | — | $0.094 | **Default.** Seven aspect ratios; no resolution is sent. Live-tested |
| `xai/grok-imagine-image-2.0` | Grok Imagine Image 2.0 | text, image (up to 10) | 1k, 2k | $0.080 text / $0.070 edit | Text-to-image, or edit via `image_urls`. Live-tested |
| `alibaba/qwen-image-3/edit` | Qwen Image 3 (edit) | image only (1-3) | 1k, 2k | not documented | Instruction-based edit; source required; negative prompt and seed |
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
| `pixverse/v6/image-to-video` | PixVerse V6 (i2v) | image only (1) | 1-15 s | $0.30 (5 s) | Source required; negative prompt, seed. Failed live; `auto` skips it ([why](design.md#known-limitations)) |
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
- **Minimax Hailuo resolution.** Cannot be sent through the CLI at all (digit-only string enum, see [Known limitations](design.md#known-limitations)); the CLI default 768 applies. It has no `aspect_ratio` parameter either.

</details>
