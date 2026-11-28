# Design, status and limits

## Why a plugin, and not MCP

Higgsfield ships an MCP server. This plugin takes a different path on purpose.

- **Native tool, no MCP hop.** `image_generate` and `video_generate` call the provider in-process: no MCP server process, no extra `mcp__higgsfield__*` tool names, no second schema to keep in sync.
- **Capabilities are declared per model.** The plugin tells Hermes the selected model's modalities, aspect ratios, durations, resolutions, audio support and reference-image limit, so the tool schema describes the model that will run. Under `auto` it reports the union of the route's candidates instead, so the schema still offers editing and image-to-video.
- **The MCP route is not usable here.** Direct Higgsfield MCP auth fails in Hermes ([hermes-agent#82416](https://github.com/NousResearch/hermes-agent/issues/82416)), and the working connector goes through Nous Portal, which a third-party plugin cannot borrow. MCP mode is on the [roadmap](#roadmap).

## Why the CLI route is allowed (catalog rule 11)

Catalog rule 11 says a plugin never reads another tool's login, such as a vendor CLI's token file. This plugin does not do that:

- The CLI route is opt-in. It runs only with `auth_mode: cli`, set by you (`hermes higgsfield mode cli`, `/higgsfield mode cli`, or CLI in the wizard). `auto` uses the API key or nothing, so installing the CLI never makes the plugin spend from it on its own.
- The CLI login is **host-wide**, not profile-scoped: it lives in the CLI's own config under the user's home, so every Hermes profile on the machine that sets `auth_mode: cli` bills the same Higgsfield account or workspace. The wizard, `mode cli` and `status` say this when the CLI route is chosen or active.
- It never opens, copies, parses or stores the CLI's credentials. It runs Higgsfield's own official, open-source CLI as a subprocess, and the CLI uses its own login for its own user, exactly as if you ran it in a shell. The plugin only passes through `HIGGSFIELD_CONFIG_PATH`, `HIGGSFIELD_CREDENTIALS_PATH` and `HIGGSFIELD_WORKSPACE_ID` to the CLI child, and only when you set them, as pointers so the CLI can find its own config; the plugin never reads them or opens the files they point to.
- No Higgsfield secret is passed to it; a proxy URL can carry its own credentials, which the allowlist in [Disclosure](../README.md#disclosure) names. The child environment is an allowlist, not a copy of yours.
- The plugin never runs `higgsfield auth login`. There is no browser flow from the agent: an unattended run (cron, gateway) fails cleanly with the login hint instead of waiting on a person (catalog rule 12). Every CLI subprocess the plugin runs is listed under [Disclosure](../README.md#disclosure) → Subprocess, and nothing else is spawned.
- The API route reads `HIGGSFIELD_API_KEY` only through `agent.secret_scope.get_secret_str`.

## Status

v0.3.2, beta. The **API route** was run against the live service on 2026-11-27 and again on 2026-11-28 (the idempotency probe, below). The **CLI route** has had free live checks only, no paid generation: on 2026-11-27 a logged-in CLI 1.2.2 returned every catalog model's parameter schema (`higgsfield model get <id> --json`, recorded in `tests/fixtures/cli_models/`), the full model list (`higgsfield model list --json`, 125 entries at that moment, recorded in `tests/fixtures/cli_model_list.json`) and priced the plugin's own calls (`higgsfield generate cost`). Every argv the plugin builds is checked against those schemas offline (`tests/test_cli_schema_conformance.py` for the curated models, `tests/test_discovery_conformance.py` for every discovered one), and the argv shape against the real binary (`tests/test_cli_contract.py`, which can never log in or spend). No discovered model has been generated, so their parameters are the schema's word, not a run. A paid CLI generation was attempted on 2026-11-27 and refused before any charge: the account was on a Higgsfield free trial, which only allows Higgsfield's own MCP server (`only_mcp_usage_on_trial_is_available`, now reported as `plan_required`). So the `--json` result of a finished CLI job is still unverified; treat the first CLI generation on a paid plan as the real test and watch the credits.

## Tested against the live service

Real API key, real money, 2026-11-27, five generations, **$0.542** in total; every call succeeded. One API credit was $0.0625 in these estimates. Response shapes (`images[].url`, `video.url`) and polling (`GET /requests/<id>/status`: `queued`, `in_progress`, `completed`) matched what the plugin parses.

| # | Model | Request | Estimate | Time | Result |
|---|---|---|---|---|---|
| 1 | `higgsfield-ai/soul/standard` | 16:9 image | $0.094 (1.5 credits) | 15 s | 1696x960 PNG |
| 2 | `minimax/hailuo-2.3/standard/image-to-video` | 6 s, from image 1 (local file, uploaded) | $0.280 (4.48 credits) | 114 s | 1356x768 h264, 24 fps |
| 3 | `higgsfield-ai/soul/v2/standard` | 16:9 image | $0.004 (0.05 credits) | 23 s | 1696x960 (works live although absent from the published openapi) |
| 4 | `xai/grok-imagine-image-2.0` | reference edit of image 1 (`image_urls`) | $0.070 (1.12 credits) | 33 s | 1280x720 JPG, followed the source composition |
| 5 | `higgsfield-ai/soul/standard` | 1:1 image | $0.094 (1.5 credits) | not recorded | 1536x1536 PNG |

- The local source file in run 2 went through `POST /files/generate-upload-url`, a presigned S3 `PUT`, and the returned `public_url`.
- A `max_cost_usd` of `0.25` refused run 2 before anything was submitted, so the cap works against the real estimate endpoint.
- Free probes: the estimate for Kling 2.5 Turbo Pro text-to-video is `{type: description}` with the text `$0.0525 per video second at 1080p` and no USD figure; the text-only estimate for `xai/grok-imagine-image-2.0` is $0.080.

### Full end-to-end run (2026-11-27)

A second run drove every feature against the live service from a throwaway Hermes home: 64 checks, **49 pass, 1 fail, 7 untestable, 7 not run**, $0.712 spent (total for both runs: $1.254).

- Passed live: pinned, `auto` and true `model: auto` images (`higgsfield-ai/soul/v2/standard`, $0.004 each); a reference edit (`alibaba/qwen-image-3/edit`, $0.040); pinned and `auto` text-to-video (`wan/v2.7`, `alibaba/wan-3.0`, $0.150 each); `audio=True` on Wan 3.0 (sent as `generate_audio: true`); refusal of audio on a silent model; both caps and the unreadable-cap refusal; every `status`, `doctor`, `models`, `model` and `mode` command; CLI readiness and `generate cost`; the desktop pane's four backend endpoints, including a paid `/generate`.
- Failed: `pixverse/v6/image-to-video` at 1 s. Higgsfield accepted and priced the job ($0.060), then failed it on its side (`provider_error`). The plugin reported the failure and did not resubmit. See Known limitations.
- A second pass the next night covered what the first left open: 8 pass, 1 fail, $0.46. Passed: an edit with two reference images, with an HTTPS reference, and with a `data:` URI; `negative_prompt` and `seed` through `model_params`; duration snapping (7 s became 6 s on Hailuo and LTX, 5 s on Kling 2.5); the pane's readiness on the CLI route; the setup wizard in a real terminal on both routes; and one chat turn in `hermes chat` on a live install (the CLI's own chat loop). Failed: PixVerse V6 image-to-video again, now at 5 s. A third run with `generate_audio: false` also failed; see Known limitations.
- Untested: a generation started from the desktop page in the real app (the page itself was rendered in the Hermes Desktop app on macOS on 2026-11-28 — sidebar row, route, cap, image and video model counts with their auto picks, and the generate form all load — but Generate was not run from it), a chat turn through the messaging gateway (a different entry point from `hermes chat`, and not driven), and a paid CLI generation (free-trial account).
- Two cosmetic bugs it found are fixed in 0.2.1: `auto explain video` said "text-to-image", and sub-cent amounts in a cap refusal read "$0.00".

## Desktop half: the one-generation lock

`dashboard/plugin_api.py` holds one paid `/generate` at a time and keeps an unclear outcome sticky
until the user confirms it on the Higgsfield dashboard. Both records live in module-level state
guarded by a `threading.Lock`, so the lock is **per process, not across processes**: two Hermes
gateways pointed at the same config would each allow one paid generation. That is the correct
scope for this plugin, because Hermes serves plugin routes from a single process: the CLI starts
one in-process `uvicorn.Server` (`hermes_cli/web_server.py`) that imports plugin routes into its
own process, so every `/higgsfield/*` request — status, estimate, and both the plain and
`confirm_after_unknown` generate — lands on the same `_IN_FLIGHT` / `_UNKNOWN` pair. Nothing is
shared through a file or a database, so a restart forgets both records: a generation still running
when Hermes restarts leaves no unknown state behind, and the pane's post-timeout `/status` re-read
cannot recover it. Check the Higgsfield dashboard if the app restarted mid-generation.

## Desktop half: styling rule

The desktop app ships a Tailwind build that scans its own sources, not installed plugins. Utility
classes that the app itself does not use (`md:grid-cols-4`, `max-w-[720px]`, `text-[0.8rem]`)
compile to nothing, so a plugin that leans on them renders unstyled in the real app while looking
fine in a dev harness that loads Tailwind Play. Layout, widths and the type scale in
`desktop/plugin.js` are therefore inline styles; only classes the app already uses (`flex`,
`gap-3`, `text-sm`) are kept. A harness render caught both this and a temporal-dead-zone shadowing
bug (`modelRows`) that blanked the page.

## Known limitations

- **PixVerse V6 image-to-video fails live.** Three jobs (1 s, 5 s, and 5 s with `generate_audio: false`) were accepted and priced, then failed on
  Higgsfield's side with a bare `"Generation failed"`; the status body carries no `failure_reason`, and re-reading it days later gives the same
  answer. The submitted payload matches the endpoint's documented schema field for field (`prompt`, `duration`, `resolution`, `generate_audio`,
  `image_url`; the endpoint takes no `aspect_ratio` and none is sent), so this is not a request-shape bug: the account may not have the model
  enabled, or the vendor's path is broken. `auto` skips it and says so in `auto explain`; pinning it by id still sends the job. PixVerse V6
  text-to-video is unaffected as far as tested.
- **CLI route: no paid generation yet, and none on a free trial.** Schemas and prices were checked live for free (Status above); a free-trial account cannot generate from the CLI at all (`plan_required`), so use a paid plan or the API route.
- **Minimax Hailuo on the CLI has no resolution control.** Its `resolution` is a string enum of digits (`"512"`, `"768"`, `"1080"`) and the CLI parses a numeric-looking flag value as a number, so `--resolution 768` fails with "should be string, got number" and a quoted value is refused too. The plugin sends no resolution and the CLI default, 768, applies. The same holds for any string parameter whose value is all digits, including in `model_params`.
- **`hermes higgsfield ...` depends on how Hermes loads plugins.** With `plugins.isolation: host` a plugin cannot add `hermes <name>` subcommands; use `/higgsfield ...` in a chat, or `hermes plugins config higgsfield` for the settings screen.
- **One model (or `auto`) per modality, chosen by you.** The agent cannot pick a model per request; `auto` makes the plugin pick per request.
- **`max_cost_usd` is API-only and fails closed.** It refuses what it cannot price, for example a token-priced description, a resolution the rate table does not list or a missing duration. Per-second descriptions (Kling, Seedance, Wan) are now priced from their rate table. See [Costs](configuration.md#costs). The CLI route has its own cap in credits, [`max_credits`](configuration.md#cli-credit-cap), off by default.
- **A discovered model is unverified.** Its parameters are read from the CLI's own schema, never from a generation this plugin ran, and the schema's CEL rules are not evaluated: a call can still be refused by the service. That surfaces as `invalid_input` with the CLI's message, and nothing is charged. Seven ids that could only ever be refused for that reason are excluded outright, listed under [Model discovery (CLI route)](discovery.md#model-discovery-cli-route).
- **A discovered video model usually has no duration control.** The schema has no duration enum and does not state the server's bounds, so the plugin advertises no duration and sends no `--duration`; the model runs at its own default length. A duration in `model_params` is still sent as given.
- **The source-image cap of a discovered model can be an assumption.** Where the schema has `image_references` but no rule for how many, the plugin offers one image and sends at most one, rather than guess the service's limit.
- **Discovery is a snapshot, refreshed on a TTL.** 24 hours by default; `hermes higgsfield models --refresh` asks the CLI immediately, and `model_cache_ttl_hours: 0` turns discovery off (curated 14 only). A curated id that a refresh no longer lists is marked, not hidden.
- **No MCP-only features.** Presets, Soul ID training, Marketing Studio, workflows, audio and 3D are not part of this plugin.
- **Route-dependent capabilities.** Duration, resolution and audio support differ between the two catalogs. 4K is offered by Seedance 2.0 and LTX-2.5 Fast on the API and by several CLI models.
- **`model_params` is not validated.** Entries are sent as given. A flag the model does not accept is rejected by the service or the CLI.
- **The API catalog is a checked subset.** 35 models, each checked against its page on Higgsfield's docs; the docs list more paths than this plugin exposes.

## Verified live on 2026-11-28

`scripts/probe_idempotency.py` settled the two money-path claims the offline suite
cannot: a submit whose answer is lost (the real POST sent, the body never read)
raised `outcome_unknown` as designed, the server really had created the job
(`request_id 01a220f1-…`, `queued`), and resubmitting the same payload with the
same `Idempotency-Key` returned that same `request_id` rather than a second job.
The job was then canceled from the trusted `cancel_url` while still queued. One
job, one charge: the retry that the pane asks the user to confirm cannot bill
twice.

## Roadmap

- **MCP mode as a third route.** Blocked upstream: direct Higgsfield MCP auth fails in Hermes ([#82416](https://github.com/NousResearch/hermes-agent/issues/82416)).
- **A paid CLI run.** The CLI login is done and its schemas, model list and prices were read live on 2026-11-27; the remaining blocker is a paid plan, because the Higgsfield free trial refuses CLI generation with `plan_required`. So the `--json` payload of a finished CLI job is still unverified.
- **Marketing Studio, presets and Soul ID.** Need surfaces Hermes' tools do not have.
- **Audio and 3D.** The CLI exposes these job types; Hermes' tools do not.
- **An API audio switch for more models.** Wan 3.0 takes `audio`; the others generate sound by default with no toggle.
