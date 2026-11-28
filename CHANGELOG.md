# Changelog

All notable changes to this project are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.2] - 2026-11-28

### Fixed

- **Loopback hygiene from the security audit.** A prompt carrying an unpaired surrogate is now a
  400 before it reaches `str.encode`, instead of an unhandled 500. The four "report, don't 500"
  handlers no longer put the exception's own text in the HTTP body — the class name goes to the
  page, the message goes to the log. A response larger than 8 MB is refused before it is parsed.

### Added

- `scripts/probe_idempotency.py`, a gated live probe for the money path. On 2026-11-28 it proved
  what the offline suite cannot: a lost submit answer raises `outcome_unknown` while the server has
  in fact created the job, and resubmitting with the same `Idempotency-Key` returns that same
  `request_id` — one job, one charge. See [design](docs/design.md).

## [0.3.1] - 2026-11-28

### Fixed

- **Generate no longer stays disabled after a finished job.** After a client timeout the page
  shows the `/status` it re-read, but that snapshot was preferred over every later answer, so
  once the job finished the page still reported it as in flight and left Generate disabled until
  a reload. Every `/status` now carries `served_at`, and the page believes the newer of the
  snapshot and the polled answer; equal or missing stamps fall to the polled answer, the only one
  that keeps refreshing. Found by the second independent review of the 0.3.0 fix round.

## [0.3.0] - 2026-11-28

### Changed

- **One paid generation at a time, and a hard stop when the outcome is unknown.** The desktop
  backend runs one `/generate` per process: a second click gets HTTP 409 `generation_in_progress`,
  naming the model and its start time, until the first finishes. When the server cannot know
  whether a generation ran (a timeout after submit, a lost connection, an unreadable submit
  answer), the next `/generate` is refused with `previous_outcome_unknown` until the request
  carries `confirm_after_unknown: true`: the page shows the request id, says to check the
  Higgsfield dashboard, and only arms Generate after an "I checked" click. A job still `queued`
  at the poll deadline is canceled through the submit answer's own `cancel_url` and reported as
  `canceled` (refunded, nothing charged); a job that already started is `outcome_unknown` with
  its request id. The CLI route never cancels and says the job may still finish and be billed.
  The desktop client's timeout now comes from `/status` (the sum of the backend's own bounded
  phases — one pre-submit budget, the submit retry budget, the poll deadline, its status/cancel
  reads and the result download — plus a margin) instead of a fixed 900 s, and a client timeout
  re-reads `/status` rather than inviting a second Generate. The pre-submit phase is bounded by
  one deadline: if a price check or an upload overruns it, the request is a plain `timeout`
  ("nothing was submitted and nothing was charged"), never an unknown outcome.
- **The desktop half is a page, not a pane.** `Higgsfield` sits in the sidebar at `/higgsfield`:
  four stat cards (route, cap per generation, and the image and video model counts with their
  `auto` picks), then the generate form, which shows only the model select for the kind being
  made. The palette command navigates to the page; the status-bar chip and the duplicate route
  line are gone, so readiness shows once. Layout and type scale are inline styles, because the
  app's Tailwind build does not scan plugin JS. See [`docs/catalog/page.png`](docs/catalog/page.png).
- **`auto`'s `quality: high` ladder is ranked by public benchmarks.** Artificial Analysis Elo
  (image text-to-image and editing, video text-to-video and image-to-video, v2.1, read
  2026-11-28), with Arena as the second opinion where AA has no entry, and ties within 12 Elo
  going to the faster model. Models no board scores — the Higgsfield Soul family, Kling 2.5 Turbo
  Standard, the unmeasured Kling 3.0 Standard/Turbo tiers and Wan 2.7 image-to-video — sit below
  the benchmarked ones, and a pick of one says `no public benchmark`; a benchmarked pick names
  its basis. `standard` is unchanged: it still sorts by price. See
  [How the `high` ladder is ranked](docs/auto.md#how-the-high-ladder-is-ranked).

### Security

- **The CLI cost check cannot be talked past.** `generate cost` now drops only the trailing
  `--wait` block, so a prompt or negative prompt that is literally `--wait-timeout` can no longer
  make the price call omit the next flag (for example `--duration`) while `generate create`
  submits it.
- **A 2xx submit whose answer cannot be read or carries no job to follow** is reported as "may
  have been accepted, check the dashboard" instead of a plain error, so it is not retried into a
  second charge.
- **A failed status read after a submit is an unknown outcome, not a known error.** A 401, 403,
  404, 405, a 3xx or a 5xx on the `status_url` used to be re-raised as a plain error: the lock was
  released and a retry allowed while the job could still finish and bill. Now every poll failure
  that is not a terminal job body carries `outcome_unknown` and the request id, and the dashboard
  refuses the next `/generate` until it is confirmed. The error keeps its own kind and message, so
  a 404 still reads as "Higgsfield does not know this request".
- **An unrecognized CLI `generate create` failure is unknown too.** Only the kinds that prove no
  billable job exists (not logged in, no workspace, invalid input, a plan or balance refusal, a
  full queue, a terminal failed/NSFW/canceled job) are reported as known; any other non-zero exit
  says the job may have been created and may still be billed, and tells you to check the dashboard
  before resubmitting.
- **A URL's query string never reaches an error or a log line.** Presigned upload URLs and result
  CDN links carry their credentials in the query (`X-Amz-Signature`, `token=`), and transport
  exceptions echo the URL they failed on. One scrubber now strips the query and fragment from
  every `http(s)` URL in an error message, the result cache's debug log and the CLI's own error
  text, keeping only scheme, host and path, and still masks the API key.
- **Uploads:** a rejected presigned upload is a normal `api_error` (it raised `TypeError` on an
  unsupported `status=` argument); uploads refuse a non-`https` URL and no longer follow
  redirects.
- **No redirects from the API host.** A 3xx from `api.higgsfield.ai` is an `api_error` naming the
  status, and on submit it says the job may have been accepted.
- **Cost caps fail closed on a malformed price.** A NaN, infinite, negative, boolean, list or
  object figure from `generate cost` or `/estimate`, or an answer with more than one credit
  figure, is an unreadable price and is refused under a cap — never read as "fits".

### Fixed

- **A dict at a named price field is unreadable, not skippable.** `{"usd": {}, "price": "0.01"}`
  used to price as $0.01 because the empty object at `usd` was skipped; a present named price key
  whose value cannot be read now makes the whole answer unreadable, so a cap refuses it.
- **Only the documented `202` proves a queued job was canceled and refunded.** Any 2xx used to be
  read as a cancel, including a 200 whose body said `in_progress`; now a 200, a 204, a 400
  ("already started") or a failed cancel call leaves the outcome unknown and says the cancel could
  not be confirmed, with the request id.
- **A client timeout in the desktop page re-reads `/status` and shows what it finds.** The
  reconciled status was fetched and then dropped, so a generation still running on the backend
  looked like a plain error and left Generate enabled; the page now shows the live lock (and says
  the job is still running), keeps Generate and Estimate disabled while it is in flight or
  unknown, and only offers the "I checked" confirmation for a real unknown outcome.
- **`auto` names the models a cap skipped.** Under a cap the pick's reason lists every over-cap
  model with its price in the route's own unit (for example
  `skipped over your $0.10 cap: recraft/v4.1/pro/text-to-image ($0.21)`), and `auto` refuses only
  when nothing fits. A catalog price spelled `not documented` is treated exactly like a missing
  price.
- **`auto explain` counts all three live PixVerse V6 failures**, including the 2026-11-28 5 s run
  with `generate_audio` off.
- **A failed reference download names the URL's origin and the exception type**, never
  `str(exc)`, so a signed CDN URL's query string cannot reach an error or a log.
- **A `model_params` key that names a flag the runner builds itself** (`wait`, `wait-timeout`,
  `json`, ...) is refused at settings parse and before any spawn instead of adding a duplicate
  flag, and a value literally named `--wait-timeout` no longer breaks the price/generate argv
  equality.
- **`hermes tools` shows `not documented`** instead of a blank price for
  `alibaba/qwen-image-3/edit`; every row the plugin lists now carries a price string.
- **`scripts/live_smoke.py`** gives the CLI route a default 2-credit cap (like the API's $0.25)
  and prices with the runner's own argv helper instead of a private copy.

### Added

- **CI fails when the suite did not really run.** A zero-test guard reads the JUnit report and
  fails when no test passed, or when the whole suite skipped because Hermes was unavailable; the
  job is bounded at 15 minutes and every action is pinned to a commit SHA.
- **`pytest tests` without Hermes skips every test with one reason and exits 0**, instead of
  failing module by module.
- **Docs.** The README's subprocess disclosure lists the desktop Estimate's `generate cost` and
  the `/status` readiness probe, and the network section says a reference may be a public
  `http(s)` URL; `docs/design.md` records the corrected live-run totals and what is still
  untested; CONTRIBUTING's install command matches what CI runs.

## [0.2.1] - 2026-11-28

### Fixed

- `auto explain video` labelled a text-only video request "text-to-image"; it now says "text-to-video".
- `auto` no longer picks `pixverse/v6/image-to-video`: it failed live on Higgsfield's side at 1 s, 5 s and 5 s with audio off, with a payload that matches the endpoint's documented schema. It stays in the catalog, so pinning it still works, and `auto explain` gives the reason.
- A cap refusal printed sub-cent amounts as "$0.00" (for example a $0.004 estimate against a $0.001 cap); amounts under one cent now keep three decimals.

### Documented

- Results of both live end-to-end passes (57 pass, 2 fail, both the same PixVerse model).

### Added

- Repository: SECURITY.md, CONTRIBUTING.md, issue and PR templates, dependabot.

## [0.2.0] - 2026-11-27

### Changed

- **`auto` tells Hermes it is `auto`.** With `auto`, `default_model()` returns `auto` and the
  capability report describes the union of the route's candidates — editing and image-to-video
  included, the largest reference count, audio if any candidate has it — so the tool schema can
  express any request the router can serve. An explicit model id this route can run still wins;
  a foreign id is ignored and does not turn the router off.
- **`auto` ranks and cap-checks on one price basis.** `standard` picks the cheapest qualifying
  model by the price for the requested duration (else the documented default, then the shortest
  listed duration); an undocumented price ranks last. Each route checks only its own cap: the
  CLI drops a candidate whose credit price is unknown or over `max_credits`, while the API
  drops only a known USD floor over `max_cost_usd` and lets the live estimate decide the rest.
  The refusal names the cheapest alternative and never downgrades.
- **The router sees the reference count.** A model that takes fewer source images than the call
  carries is dropped with the limit in the reason; when nothing fits, the refusal names the
  route's limit.
- **`status` and `doctor` say when a cap is broken.** An unreadable or boolean cap (`ten`,
  `true`, a negative) refuses every paid generation on both routes and the desktop half before
  any HTTP call or subprocess; `status` prints `Cost cap: BROKEN — ...` and `doctor` names the
  key to fix.
- **`auto` says why.** An `auto` result carries `auto_reason`, the router's own one-line
  explanation of the pick (the sentence `auto explain` prints); a pinned model carries none.
- **`status` and `auto explain` reflect the configured router.** `auto` reads
  `auto (picked per request)` plus the empty-request pick; `auto explain` uses the configured
  `auto_quality` unless `--quality` is given; a forced `cli` route with no binary gets
  `Next: npm install -g @higgsfield/cli`.

### Fixed

- **A broken cap refuses before discovery.** The CLI route checks the cap first, before it
  refreshes the model list or reads a discovered model's schema, so a broken cap spawns nothing.
- **An ambiguous submit is never re-sent.** A read timeout or HTTP 500/502/504 on a submit now
  raises an error that says the job may have been accepted and to check the Higgsfield dashboard
  before retrying, so a second charge is not risked. 429, 503 and connection errors raised
  before the request was sent still retry.
- **Audio follows each model's own switch.** Every API video model that documents `sound` or
  `generate_audio` is audio-capable and the tool's `audio` sets that field — `generate_audio`
  true/false (Wan 3.0, Seedance 2.0/2.5, PixVerse V6, LTX-2.5 Fast), `sound` on/off (Kling 3.0).
  Asking Seedance, Kling 3.0 or PixVerse for audio is submitted again; `audio=True` is refused
  only on a model that documents no audio field.
- **Desktop half.** Prompts up to 4000 characters reach the provider instead of 400; "CLI ready"
  means the login probe says logged in, not merely installed; the palette command reveals the
  pane through `host.revealPane` instead of closing the sidebar; the estimate prices the model
  that will actually run.
- **Docs and packaging.** The README and `docs/` match the behaviour above; CI runs Python 3.14 (Hermes v0.23.4 declares `ruamel.yaml` only for 3.14, so a 3.11 job cannot start Hermes)
  and installs the plugin's own dependency ranges; `AGENTS.md`, `STATUS.md`, `SPEC.md` and
  `catalog-entry-draft.yaml` are ignored.

## [0.1.0] - 2026-11-27

First cut. The API route was run against the live Higgsfield service on 2026-11-27; the CLI route was checked against the real CLI 1.2.2 binary, and against the model schemas and prices a logged-in CLI returned for free on 2026-11-27, with no paid CLI generation yet.

### Added

**Providers**
- `image_gen` provider `higgsfield` for Hermes's `image_generate`: text-to-image and source-image editing.
- `video_gen` provider `higgsfield` for `video_generate`: text-to-video and image-to-video, with duration, aspect ratio, resolution, negative prompt, audio and seed mapped per model.
- Model precedence matches Hermes: the model Hermes passes to `generate()`, then Hermes' `image_gen.model` / `video_gen.model`, then the plugin's `image_model` / `video_model`, then the route default, each only if it is in the active route's catalog. Capabilities, the default model and the model that runs come from the same order, so the tool schema describes the model that runs; a selected image-to-video model gets an `image_url` parameter. `/higgsfield model` and the setup wizard say when `<kind>_gen.model` names another Higgsfield model and therefore takes precedence.
- Source images: `max_reference_images` is told to Hermes as the total minus one (references on top of `image_url`); more images than the model takes return `invalid_input` instead of being dropped.
- A blank or whitespace-only prompt returns `invalid_input` before any upload, spawn or HTTP call (Hermes' image tool rejects only an empty string).
- An image-only model (edit, image-to-video) called without a source image returns `invalid_input` on both routes, before any upload, spawn or HTTP call. A text-only model given a source image does the same.
- Aspect mapping (`landscape` / `square` / `portrait` to 16:9 / 1:1 / 9:16 or the model's nearest ratio), duration snapping to the model's enum or bounds, case-insensitive resolution mapping. Hermes' image `resolution` control (`1K` / `2K`) is advertised only for models that list `1k` or `2k`. A video model without documented durations advertises no duration bounds.
- Results downloaded into the Hermes media cache, with the remote URL as fallback; job id, route and model in `extra`, plus `cost_usd` on the API route only (CLI credit figures are never reported as USD).

**Two routes, one setting**
- `auth_mode: api`: Higgsfield Cloud on prepaid USD, key `key_id:key_secret`, `Authorization: Key <key_id:key_secret>` against `api.higgsfield.ai`, read only through `agent.secret_scope.get_secret_str()`. The key goes only to `https` on `api.higgsfield.ai`: a `status_url` on another host or over plain `http` is not followed, and the job is polled at `requests/<id>/status` on the API host instead.
- `auth_mode: cli`: plan credits through the official `higgsfield` CLI as a subprocess (`generate create ... --wait --json`). The CLI owns its login; the plugin never reads its token file and never runs `higgsfield auth login`.
- `auth_mode: auto`: offline resolution, the API route when a key is present, else unavailable. `auto` never falls back to the CLI: its login is host-wide (shared by every Hermes profile on the machine, not profile-scoped), so the CLI route needs an explicit `auth_mode: cli`, and `status` names `hermes higgsfield mode cli` when it finds a CLI. The wizard stores `cli` explicitly when you choose the CLI. If Hermes' secret scope is unavailable (`UnscopedSecretError`), `auto` and `api` report the route unavailable; forced `cli` still works.
- `is_available()` stays offline, so a plugin with no credential loads and reports unavailable.
- CLI child environment is an allowlist: `PATH`, `HOME`, `TMPDIR`, locale, `TZ`, `TERM`, `USER`, `XDG_CONFIG_HOME`, the CLI's own `HIGGSFIELD_CONFIG_PATH` / `HIGGSFIELD_CREDENTIALS_PATH` / `HIGGSFIELD_WORKSPACE_ID` pointers (passed through only when set, never read by the plugin), `HTTP(S)_PROXY` / `NO_PROXY` (both cases) and `SSL_CERT_FILE` / `SSL_CERT_DIR`. `HIGGSFIELD_API_KEY` and other `*_KEY` secrets are never passed. `HIGGSFIELD_DISABLE_TELEMETRY=1` and `HIGGSFIELD_NO_UPDATE_CHECK=1` are always set; stdin is closed. A proxy URL can carry proxy credentials.
- Local reference paths are resolved (`~`, symlinks) and checked against Hermes' file-safety guard before being read or uploaded, on both routes. That guard covers Hermes credential stores and `.env` files, not every secret on disk.

**Per-route model catalogs**
- CLI: 6 image ids (`gpt_image_2_5`, `nano_banana_2`, `nano_banana_flash`, `seedream_v4_5`, `text2image_soul_v2`, `flux_2`) and 8 video ids (`seedance_2_5`, `kling3_0`, `kling3_0_turbo`, `veo3_1`, `veo3_1_lite`, `minimax_hailuo`, `seedance_2_0`, `wan2_7`).
- API: 10 image paths and 25 video paths. The original nine are Soul Standard and Soul V2, Grok Imagine Image 2.0, Qwen Image 3 edit, Kling 2.5 Turbo Pro (text and image) and Standard (image), and Hailuo 2.3 (text and image). Added: Qwen Image 3 text-to-image, Recraft V4.1 and V4.1 Pro, Ideogram 4.0, Z-Image Turbo, SOUL Cinema; and text-to-video plus image-to-video for Kling 3.0 Standard, Pro and Turbo, Seedance 2.5 and 2.0, MiniMax H3, PixVerse V6, LTX-2.5 Fast, Wan 3.0 and Wan 2.7. Every entry carries only the aspect, resolution, duration and source-image fields its own page documents; Kling 2.5 Turbo and Hailuo 2.3 have no `aspect_ratio` or sound field, and Hailuo is fixed at 768p.
- Route defaults: `gpt_image_2_5` / `veo3_1_lite` (CLI; 6 credits for 4 s, where Seedance 2.5 costs 28); `higgsfield-ai/soul/standard` / `minimax/hailuo-2.3/standard/text-to-video` (API). The API video default is Hailuo, a flat USD estimate for 6 s; Kling 3.0, Seedance and Wan are per-second models and are cap-checked through the same parse; Kling 2.5's table parses too when a duration is sent. Veo is not on the API (no docs, `model_not_found`), so the API default stays Hailuo.
- Route-scoped lookup: a model id from the other route, or another backend's id in `image_gen.model`, is ignored rather than sent to Higgsfield.
- Per-model extra flags through `model_params`, sent as given and not validated.
- A free-trial account's CLI refusal (`only_mcp_usage_on_trial_is_available`) is its own error, `plan_required`, naming a paid plan or the API route, instead of a raw `api_error`.
- CLI entries match the live schemas (`higgsfield model get <id> --json`, CLI 1.2.2, 2026-11-27) and the server's duration bounds: Seedance 2.5 4-30 s, Seedance 2.0 4-15 s, Wan 2.7 2-15 s, Kling 3.0 and Kling 3.0 Turbo 3-15 s (were 1-12, 1-12, 1-10 and 5/10 s); Veo 3.1 has no audio switch, so none is sent; Soul V2 has no `resolution` (its size is `quality`), so Hermes' 1K/2K control is not offered; Minimax Hailuo has no `aspect_ratio`, and its digit-only `resolution` enum cannot pass the CLI's flag parser, so neither is advertised or sent (CLI default 768).
- Seedance 2.5 switches `mode` from `t2v` to `omni_reference` when a source image is given (the CLI refuses reference media in `t2v`); text-only calls stay `t2v`, and a `mode` in `model_params` still wins.
- The CLI argv carries `--aspect_ratio` / `--resolution` only for models that list them, and never a numeric-looking `--resolution` (the CLI would parse it as a number).

**Model discovery (CLI route)**
- The CLI route's catalog is the 14 curated ids plus the ids `higgsfield model list --json` lists and its own schemas can drive: 49 on 2026-11-27 (29 image, 20 video) of the 125 listed that day — a dated snapshot: the same list cached without schemas offers 76 stubs, and 49 stay driveable once every schema is read — with the curated 14 always winning. Discovery only adds ids; the defaults stay `gpt_image_2_5` / `veo3_1_lite`.
- The list and the per-model schemas are cached at `<hermes home>/cache/higgsfield/cli-models.json` (`{fetched_at, cli_version, models, schemas}`, atomic write, a corrupt file ignored) and refreshed by `hermes higgsfield models --refresh`, by the setup wizard on the CLI route, and lazily by a generation of a discovered model whose cache is older than `model_cache_ttl_hours` (default 24; `0` = discovery off, curated 14 only). `model get <id> --json` fills in a schema when a discovered id is selected or first runs.
- A spec comes from the schema and nothing else: `aspect_ratio` / `resolution` enums (a digit-only resolution is never advertised or sent), an integer `duration` enum only (no enum = no duration control and no `--duration`), `generate_audio` / `sound` boolean sent as `false` (a `sound` `on`/`off` enum as `off`), `start_image` as `--start-image` / `image_references` as `--image-references` up to the schema's own rule (1 when silent). No seed, negative prompt, mode or other parameter is sent unless the schema names it, and no schema default is sent unasked.
- Nothing spawns while importing, in `is_available()`, `list_models()`, the capability report, `get_setup_schema()` or the default model: those read the cache (fresh or stale) or the curated ids. Any refresh failure (no binary, not logged in, `No workspace selected.`, timeout, unreadable JSON) keeps the cached answer, logs at debug level and never raises into Hermes.
- Seven listed ids are excluded because a schema rule needs a video or audio input the plugin never sends (`ad_multiplier_v2`, `hf_mult_motion_control`, `hf_mult_motion_control_flash`, `hf_mult_replace_object`, `hf_mult_replace_object_flash`, `sam_3_video`, `intone`); 27 more have no string `prompt` or a required parameter the plugin cannot fill. `nano_banana_2` is aliased to the CLI's `nano_banana_pro`, so neither is advertised twice and the curated row is not marked missing.
- A curated id a successful refresh no longer lists is marked `[not listed by Higgsfield on <date>]` in `models`, never hidden or blocked. `models` gains a source column (`curated`, `discovered (unverified)`, `not listed`) and `--refresh`; `model <kind> <id>` accepts a discovered id once its schema is read, and refuses one that cannot be driven with the reason.

**Cost control**
- `max_cost_usd`, API route only and per generation. With a cap set, `POST /estimate/<path>` runs before submitting. The price check runs before any upload (local and `data:` references are priced as a fixed placeholder URL, which the estimate endpoint prices the same as a real image), so a refusal leaves nothing uploaded, submitted or billed (`cost_limit`). `type: estimate` answers are used as before. `type: description` per-second answers (Kling, Seedance, Wan) are priced from their own rate table: the payload's resolution picks the rate (case-insensitive), a resolution the table does not list is refused, while a missing resolution or duration falls back to the catalog's documented default or, for the rate, to the highest tier, and the derivation is kept in `last_estimate`. The plugin refuses when the estimate is above the cap, when it cannot be priced (token pricing, unparseable text, an unlisted resolution, no duration, a multi-shot payload; the pricing text is quoted), or when the estimate call itself fails (fail closed). A `401` or `403` on the estimate stops the job. With the cap at `0` no estimate call is made.
- `max_credits`, CLI route only and per generation. With a cap set, `higgsfield generate cost` prices the same arguments (wait flags dropped) before `generate create`. The plugin refuses (`cost_limit`, nothing created or charged) when the price is above the cap, carries no readable figure, or the price call fails at all (fail closed). Exit 3 is the CLI rejecting the arguments and surfaces as `invalid_input`. With the cap at `0` no cost call is made and the argv is unchanged. Recommended for discovered models, whose prices are not documented.

**Commands and setup**
- `hermes higgsfield setup`: wizard for route (with the plan-credits warning), key, models and provider selection. Its CLI check honours `cli_path`, which is expanded (`~`) and resolved to the absolute path that is then spawned.
- `hermes higgsfield status | models [image|video] [--refresh] | model <image|video> <id> | mode <api|cli|auto>`. `status` reports route, key state (`stored` / `not set` / `unavailable`), CLI binary, models, both caps (or `Cost cap: BROKEN` when one cannot be read), timeouts and, on the CLI route, a free readiness probe (`model list --json`).
- `/higgsfield status | models | model | mode` in chat and through the gateway, same verbs, text output only.
- A row in `hermes tools` under Image Generation and Video Generation, with the API console link beside the key field.
- No agent-facing model selection: the model is configuration ([hermes-agent#83080](https://github.com/NousResearch/hermes-agent/issues/83080)).

**Errors**
- One exception type with a stable `error_type` and a one-line fix, mapped from HTTP status, Higgsfield's own `code` and CLI output: `auth_required`, `workspace_missing`, `insufficient_balance`, `cost_limit`, `account_queue_full`, `rate_limited`, `model_unavailable`, `model_not_found`, `request_not_found`, `invalid_input`, `timeout`, `content_policy`, `provider_error`, `canceled`, `invalid_response`, `missing_dependency`, `api_error`.
- `404` is `model_not_found` only on a submit or estimate (`{"detail":"model_not_found"}`) and `request_not_found` on a status poll. `405` is `api_error` (a wrong endpoint, not a missing model). A `403` with `Cache-Control: no-store` is `auth_required` (disabled or expired key). Non-JSON error bodies are reported as a 300-character text slice.
- `workspace_missing` / "No workspace selected." is printed by the CLI both when it is not logged in at all and when it is logged in without a workspace; the fix names `higgsfield auth login`, `higgsfield workspace set <id>` and `workspace unset` (personal account).

**Transport**
- `Idempotency-Key` on every API submission; poll backoff from 2 s to 10 s against a hard per-media deadline (each status request's timeout and each retry pause is capped by the time left); GET polls retry 408, 429 (honouring `Retry-After`) and 5xx up to three attempts; a submit retries only 429 and 503, plus connection errors raised before the request was sent, and never re-POSTs a read timeout or 500/502/504; fail fast on other 4xx. The estimate call is a single attempt.
- Presigned upload (`POST /files/generate-upload-url`, then `PUT`) for local paths and `data:` references on the API route; `data:` and `http(s)` references become temporary files, removed after the call, on the CLI route; a local path is passed as a resolved absolute path.
- Hard timeout on every request and on the CLI subprocess.

**Scripts and tests**
- `scripts/offline_e2e.py`: Hermes' real image and video tools, dispatched through the public `tools.registry`, against the real CLI binary with an empty HOME; no network, cannot spend. Maintainer tooling; the plugin never imports it.
- The scripts and the test suite find Hermes through `$HERMES_SRC` or the installed `hermes_cli` package, never a hard-coded path; without Hermes the suite skips with the reason and the scripts exit 2.
- `pyproject.toml` `[project]` table: `requires-python` `>=3.11,<3.15` (Hermes' range) and the two direct imports, `requests>=2.28,<3` and `httpx>=0.28,<0.30`, ranges that include Hermes' own pins.
- `scripts/live_smoke.py`: gated live test with `--dry-run`, `--estimate-only`, `--i-accept-spend`, `--max-usd`, `--max-credits` and a JSONL log; the script never reads the key: the plugin's own `agent.secret_scope.get_secret_str` lookup finds it (an exported `HIGGSFIELD_API_KEY` for a single-profile run), only `--dry-run` uses a placeholder, and the key is never printed.
- `tests/test_cli_schema_conformance.py`: every CLI catalog model's argv, built through the real provider path for text-only, start-image and max-reference calls and every advertised aspect ratio, resolution and duration bound, is checked against the recorded schemas in `tests/fixtures/cli_models/`: known flags, enums, types (a digit-only value for a string parameter is unsendable), the server's duration bounds and every schema rule.
- `tests/test_api_models_docs.py` and `tests/fixtures/api_models.json`: every one of the 35 API specs is checked against its model page's schema (only documented fields sent, enums and bounds, required fields including LTX 2.5's `duration`, every advertised aspect/resolution/duration sendable), with payloads built through the real provider and a recording client. `tests/test_api_pricing.py` covers the per-second parse and the cap.
- Offline test suite covering the API route, polling, error mapping, uploads, the CLI argv contract against the real 1.2.2 binary (`tests/test_cli_contract.py`, which can never log in or spend), the readiness probe, model precedence, the capability contract, cost refusal and the command handlers. No test spends money or needs a key.

**Docs**
- README with both routes, model tables generated from the catalog, readiness check, costs, troubleshooting, the rule-11 explanation for the CLI route, disclosure and the scripts; banner, demo GIF and edit example made by this plugin. MIT license.

**Desktop, `auto`, doctor and status**
- **Desktop half.** The same package ships `desktop/plugin.js` and a `dashboard/plugin_api.py` backend, so the Hermes desktop app can install the plugin and drive it from a pane: readiness, both model settings (`auto` included), an estimate shown before anything runs, and the resulting image or video inline. Generate is refused unless an estimate was computed for the exact same request (hashed, single-use, expiring), and the caps are enforced at generate time in Python — including a cap lowered after the estimate. The pane ships disabled by default and the API key never reaches the renderer.
- **`auto`, a model that picks itself.** `image_model: auto` / `video_model: auto` (and `hermes higgsfield model image|video auto`, and an `auto` entry first in the setup wizard's picker, beside the explicit ids) route each request: filter the active route's catalog by what the request needs (reference images, sound, aspect, duration), rank the survivors, then check the price against the route's cap. A pick over the cap is refused and the refusal names the cheapest qualifying alternative. `auto_quality: standard` picks the cheapest qualifying model, `high` walks the curated ladder from the best end. Explicit ids are untouched, and `auto` changes no default.
- **`hermes higgsfield auto explain image|video`** prints the filter result, the order it walks and the pick with its reason, and sends nothing; `--quality` defaults to the configured `auto_quality`.
- **`hermes higgsfield doctor [--refresh]`**, a preflight with one independent line per check and its fix: API key, CLI binary and version, CLI login, model-cache age, both cost caps, and whether each configured model exists in the active route's catalog. Exit 0 when no line is broken, 1 otherwise. Free by construction: the only subprocesses are `higgsfield --version` and the cached `model list`; `--refresh` adds one more list call on the CLI route and says so when there is nothing to refresh.
- **`status` tells the truth about credentials and next steps.** The API key reads `stored`, `not set`, or `unavailable — <secret_error>`; the CLI login reads `ready` or `not logged in` (with `could not verify` when the probe cannot answer); a model set to `auto` reads `auto (picked per request)` with its empty-request pick; and the last line is exactly one `Next: <command>`, chosen by what is missing.
- `status` and the caps agree: both caps are printed, or `Cost cap: BROKEN — ...` when a cap cannot be read and every paid generation is refused.

### Verified live (API route, 2026-11-27)

Real key, four generations, $0.448 in total, all succeeded:
- `higgsfield-ai/soul/standard`, 16:9 image: estimate $0.094 (1.5 credits), 15 s, 1696x960 PNG; response shape `images[].url`.
- `minimax/hailuo-2.3/standard/image-to-video`, 6 s from a local image (upload via `POST /files/generate-upload-url`, presigned S3 `PUT`, `public_url`): estimate $0.280 (4.48 credits), 114 s, 1356x768 h264 at 24 fps; response shape `video.url`. A `max_cost_usd` of 0.25 refused it before submitting.
- `higgsfield-ai/soul/v2/standard`, 16:9 image: estimate $0.004 (0.05 credits), 23 s, 1696x960; the path works although it is absent from the published openapi.
- `xai/grok-imagine-image-2.0`, reference edit of the first image through `image_urls`: estimate $0.070 (1.12 credits), 33 s, 1280x720 JPG.
- Status polling is `GET /requests/<id>/status` (`queued`, `in_progress`, `completed`). One API credit was $0.0625 in these estimates. Free probes: the Kling 2.5 Turbo Pro text-to-video estimate is a pricing description with no USD figure; the text-only Grok estimate is $0.080.

### Known limitations

- **No paid CLI generation yet.** Parameter names and enums are checked against the live `model get` schemas, and `generate cost` priced all 14 models with the fixed argvs (2026-11-27, live estimates in the docs). The one paid attempt was refused before any charge because the account was on a free trial, so the `--json` output shape of a completed CLI job is still unverified.
- Minimax Hailuo on the CLI has no resolution control: its string enum of digits cannot be passed through CLI flags.
- Not run live: `alibaba/qwen-image-3/edit`, the Kling 2.5 Turbo entries, Hailuo 2.3 text-to-video, the 26 models added in this branch (free estimate probes only, no paid generation) and every CLI model.
- `max_cost_usd` is API-only and still refuses what it cannot price: token-priced descriptions, an unlisted resolution, no duration and multi-shot payloads.
- The API catalog is a checked subset of 35 models; the console offers more paths than this plugin exposes.
- `model_params` entries are not validated.
- MCP mode is not implemented. Direct Higgsfield MCP auth fails in Hermes ([hermes-agent#82416](https://github.com/NousResearch/hermes-agent/issues/82416)).
- Marketing Studio, Soul ID, presets, workflows, audio and 3D are out of scope.
- Discovered CLI models are unverified: their parameters come from the CLI's schema, the schema's CEL rules are not evaluated, and no discovered model has been generated. A refused call surfaces as `invalid_input`, nothing charged.
- A discovered video model usually has no duration control (no duration enum in the schema, and the schema does not state the server's bounds), and a reference count with no rule in the schema is the plugin's assumption of 1.
- Discovery is a 24-hour snapshot by default; `models --refresh` forces a new one and `model_cache_ttl_hours: 0` turns it off.

[Unreleased]: https://github.com/sarptrk/hermes-higgsfield/compare/v0.3.2...HEAD
[0.3.2]: https://github.com/sarptrk/hermes-higgsfield/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/sarptrk/hermes-higgsfield/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/sarptrk/hermes-higgsfield/compare/v0.2.1...v0.3.0
[0.2.1]: https://github.com/sarptrk/hermes-higgsfield/releases/tag/v0.2.1
[0.2.0]: https://github.com/sarptrk/hermes-higgsfield/releases/tag/v0.2.0
[0.1.0]: https://github.com/sarptrk/hermes-higgsfield/releases/tag/v0.1.0
