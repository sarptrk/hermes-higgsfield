# Changelog

All notable changes to this project are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] — Unreleased

First cut. Built and tested against Higgsfield's published documentation, the Cloud API's `openapi.json`, the CLI's own help output and mocked HTTP. No generation has been run against a live account yet.

### Added

**Providers**
- `image_gen` provider `higgsfield`, usable by Hermes's `image_generate` tool: text-to-image, and source-image editing on models that accept a reference image.
- `video_gen` provider `higgsfield`, usable by `video_generate`: text-to-video and image-to-video, with duration, aspect ratio, resolution, negative prompt, audio and seed mapped per model.
- Capabilities declared per model and filtered through the tool schema, so a parameter the selected model does not support is never offered.
- Aspect mapping (`landscape` / `square` / `portrait` → 16:9 / 1:1 / 9:16 or the model's nearest ratio), duration snapping to the model's enum or bounds, case-insensitive resolution mapping.
- Results downloaded into the Hermes media cache, with the remote URL as fallback; job id, route, model and cost reported in `extra`.

**Two auth routes, one setting**
- `auth_mode: api` — Higgsfield Cloud on prepaid USD, key `key_id:key_secret` from `console.higgsfield.ai`, `Authorization: Key …` against `api.higgsfield.ai`, read only through `agent.secret_scope.get_secret()`.
- `auth_mode: cli` — plan credits through the official `higgsfield` CLI as a subprocess (`generate create … --wait --json`), with `HIGGSFIELD_DISABLE_TELEMETRY=1`; the CLI owns its login and the plugin never reads its token file or starts a login.
- `auth_mode: auto` — offline resolution (API key first, then the CLI binary), decided without network access or a subprocess spawn beyond `shutil.which`.
- `is_available()` stays offline, so a plugin with no credential loads and reports unavailable instead of breaking the plugin list.

**Per-route model catalogs**
- CLI catalog: 6 image ids (`gpt_image_2_5`, `nano_banana_2`, `nano_banana_flash`, `seedream_v4_5`, `text2image_soul_v2`, `flux_2`) and 8 video ids (`seedance_2_5`, `kling3_0`, `kling3_0_turbo`, `veo3_1`, `veo3_1_lite`, `minimax_hailuo`, `seedance_2_0`, `wan2_7`).
- API catalog: 2 image paths and 5 video paths, from the published `openapi.json`.
- Route-scoped lookup: a model id from the other route, or another backend's id sitting in `image_gen.model`, is ignored rather than sent to Higgsfield.
- Route defaults: `gpt_image_2_5` / `seedance_2_5` (CLI), `higgsfield-ai/soul/v2/standard` / `kling-video/v2.5-turbo/pro/text-to-video` (API).
- Per-model extra flags through `model_params`, limited to flags the model documents.

**Cost control**
- `max_cost_usd` estimate-first in API mode: `POST /estimate/<path>` runs before submitting, and an over-cap request is refused without being created.
- CLI mode preflight through `higgsfield generate cost <job_type>` when a dollar/credit ratio is available.
- Reported cost and job id returned in the result's `extra`.

**Commands and setup**
- `hermes higgsfield setup` — wizard: route (with the plan-credits warning), credential, image and video model, and an offer to set `image_gen.provider` / `video_gen.provider`.
- `hermes higgsfield status | models [image|video] | model <image|video> <id> | mode <api|cli>`.
- `/higgsfield status | models | model | mode` in chat and through the gateway, same verbs as the CLI command, text output only.
- Row in `hermes tools` under Image Generation and Video Generation, with the API console link beside the key field.
- No agent-facing model selection: the model is configuration, changed by the user ([hermes-agent#83080](https://github.com/NousResearch/hermes-agent/issues/83080)).

**Errors**
- One exception type carrying a stable `error_type` plus a one-line fix, mapped from HTTP status and Higgsfield's own `code`, so callers see `auth_required`, `insufficient_balance`, `rate_limited`, `model_unavailable`, `model_not_found`, `invalid_input`, `timeout`, `api_error` instead of a raw status code.
- `account_queue_full` handled separately: nothing was created or charged.
- NSFW and rejected terminal states surface as `content_policy`.

**Transport**
- `Idempotency-Key` on every API submission; poll backoff from 2 s to 10 s against a per-media deadline; retry on 408, 429 (honouring `Retry-After`) and 5xx up to three attempts; fail fast on other 4xx.
- Presigned upload (`POST /files/generate-upload-url`, then `PUT`) for local paths and data-URI reference images.
- Hard timeout on every request and on the CLI subprocess.

**Tests**
- Offline suite covering the API happy path, poll backoff and deadline, NSFW, 401 fail-fast, 429 with `Retry-After`, the upload flow, CLI JSON parsing, CLI not logged in, missing binary, model precedence and foreign ids, the capability contract, and the command handlers.
- No test spends money or needs a key.

**Docs**
- README with both routes, model tables, configuration reference, costs, troubleshooting and the disclosure section.
- MIT license.

### Known limitations

- **Not live-verified.** Every path that needs an account — real generations, the estimate endpoint, the upload flow, the exact API model paths — is exercised against mocks only. API paths and the two route defaults are marked † in the README.
- The API catalog is small on purpose: the published `openapi.json` lists nine paths, and the console's full list needs an account to map.
- MCP mode is not implemented. Direct Higgsfield MCP auth fails in Hermes ([hermes-agent#82416](https://github.com/NousResearch/hermes-agent/issues/82416)).
- Marketing Studio, Soul ID, presets, Genjutsu workflows, audio and 3D are out of scope for v1.
- The CLI catalog's live model list (`higgsfield model list --json`) is not read yet; the ids are static.
- CLI-mode cost comparison needs a dollar/credit ratio; without one, `max_cost_usd` does not block a CLI generation.

[0.1.0]: https://github.com/sarptrk/hermes-higgsfield/commits/main
