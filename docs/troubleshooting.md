# Troubleshooting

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
| `invalid_response` | The job completed without a file URL, the CLI printed no parseable JSON, or a submit was answered without a job to follow | Check the job in the dashboard before retrying: an unreadable submit answer may still have created a job |
| `provider_error` / `canceled` | The job ended `failed` / `canceled` on Higgsfield's side | Retry, or try another model |
| `missing_dependency` | The CLI binary could not be run | `npm install -g @higgsfield/cli`, or set `cli_path` to the absolute path |
| Plugin installed but nothing changes | Not enabled, or Hermes not restarted | `hermes plugins enable higgsfield`, restart; `hermes plugins list` shows the state |
| The wrong model runs | Hermes' `image_gen.model` / `video_gen.model` names another Higgsfield model, which beats the plugin setting (a model from another backend is ignored) | Pick the model in `hermes tools`, or `hermes config set video_gen.model <id>` |
| A prompt that worked now fails with `invalid_input` | You switched model and the new one takes fewer parameters | `hermes higgsfield models` |

`hermes plugins list`, `hermes higgsfield status` and `hermes logs --level WARNING | grep -i higgsfield` cover most of the rest.
