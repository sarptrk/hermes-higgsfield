# Configuration and costs

## Configuration

Every key lives under `plugins.entries.higgsfield.settings.` in `config.yaml` and in the plugin's settings screen under `hermes tools`.

| Key | Type | Default | Effect |
|---|---|---|---|
| `auth_mode` | `auto` \| `api` \| `cli` | `auto` | Which route to use. `auto` = the API when a key is stored, else unavailable; it never uses the CLI. Only `cli` uses the (host-wide) CLI login. |
| `api_key` | secret (`HIGGSFIELD_API_KEY`) | — | Cloud API credential, `key_id:key_secret`. Read through Hermes' secret scope on every settings load. |
| `image_model` | string | `""` | Image model id from the active route, or `auto` (see [`auto`](auto.md#auto-the-model-that-picks-itself)). Used when Hermes' `image_gen.model` is empty or not a Higgsfield model of this route; empty = the route default. |
| `video_model` | string | `""` | Video model id from the active route, or `auto`. Used when Hermes' `video_gen.model` is empty or not a Higgsfield model of this route; empty = the route default. |
| `max_cost_usd` | float | `0.0` | API route only. Refuse a generation whose estimate is above this, cannot be priced, or could not be fetched. `0` disables the check and the estimate call. |
| `image_timeout_s` | float | `300.0` | API: how long to poll one image, a hard limit (every status request and retry pause is capped by the time left). Minimum 30. |
| `video_timeout_s` | float | `900.0` | API: how long to poll one video, a hard limit like `image_timeout_s`. Minimum 30. |
| `cli_timeout_s` | float | `1200.0` | Hard limit for one `higgsfield generate create ... --wait` subprocess. Minimum 60. |
| `model_cache_ttl_hours` | float | `24.0` | CLI route: how long the cached `model list` counts as fresh. A generation of a **discovered** model past it refreshes the list once before running; a curated model never triggers a refresh. `0` turns discovery off: only the curated 14 ids, and no list call. Never read from a spawn-free surface. See [Model discovery (CLI route)](discovery.md#model-discovery-cli-route). |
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

What Higgsfield's docs say (2026-11-28), and what this plugin does about it: a generation is charged **once, at its fixed estimated price, only if it succeeds** (failed or NSFW-refused jobs are not charged). A request can be **canceled only while it is still `queued`**, through the `cancel_url` from its submit answer; a canceled queued request is refunded, and once processing starts it cannot be stopped. The CLI has no cancel command at all. So a second paid generation after an unclear first one is the real danger. The desktop pane therefore runs **one paid `/generate` at a time per gateway process** (a second click gets `generation_in_progress`), and when a generation ends with an outcome the server cannot know (a timeout after submit, a lost connection, an unreadable submit answer) it records that state and the next Generate is refused with `previous_outcome_unknown` until you check the Higgsfield dashboard and confirm (`confirm_after_unknown: true`, or the pane's "I checked — allow a new generation" button; the button only arms the next Generate, it does not start one). On the API route, a job still `queued` at the poll deadline is canceled through its own `cancel_url` and reported as `canceled` with nothing charged; a job that already started is reported as `outcome_unknown` with its request id. The CLI route never cancels: its timeout message says the job may still finish and be billed. A client-side timeout in the pane is not proof that nothing happened, so the pane re-reads `/status` and shows the same unknown/request-id state instead of inviting a blind retry.

**CLI route, live estimates (2026-11-27).** `higgsfield generate cost` priced the plugin's own CLI calls in plan credits, free of charge: see the Credits column in the [CLI catalog](models.md#all-models). The cheapest image is `text2image_soul_v2` at 0.12 credits (`gpt_image_2_5`, the default, 0.25), the cheapest video `wan2_7` at 3 credits for 2 s. The default video, `veo3_1_lite`, costs 6 credits for 4 s; `seedance_2_5` is the most expensive at 28.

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

With the cap at `0` no cost call is made and the argv is exactly what it would have been. The cap is per generation, not a session, and it checks the CLI's own figure for the same call, so the price that was checked and the price that is charged are the same number. It is worth setting for discovered models: their prices are not in the tables, and `generate cost` is free.
