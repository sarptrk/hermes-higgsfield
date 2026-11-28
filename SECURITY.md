# Security Policy

## Supported versions

| Version | Supported |
|---|---|
| 0.2.x | Yes |
| < 0.2.0 | No |

Fixes go into the latest 0.2.x release. Upgrade before reporting if you are behind it.

## Reporting a vulnerability

Use GitHub private vulnerability reporting on `sarptrk/hermes-higgsfield`:
**Security tab → Report a vulnerability**
(<https://github.com/sarptrk/hermes-higgsfield/security/advisories/new>).

Do not open a public issue for a vulnerability. Do not paste an API key, a
`HIGGSFIELD_API_KEY` value or a CLI token into any issue, discussion or attached
log.

Include the plugin version, the Hermes Agent version, the route (`api` or
`cli`), the OS, what you did, what happened, and the smallest reproducer. You do
not need a live paid call to demonstrate anything: the test suite runs against
fakes (see [CONTRIBUTING.md](CONTRIBUTING.md)).

Expect an acknowledgement within a few days. A fix ships in a patch release
with a CHANGELOG entry; credit is given on request.

## Scope

### Credentials

- **API route.** The key has the form `key_id:key_secret`. `plugin.yaml`
  declares it `type: secret`, so Hermes stores it in the profile's `.env` as
  `HIGGSFIELD_API_KEY` and exposes it through the secret scope. The plugin reads
  it per request only through `agent.secret_scope.get_secret_str()`
  (`settings._api_key`); it never writes it to a file and never puts it in a
  URL. Transport errors and API error bodies are masked by
  `api_client._scrub`, which replaces the key and each colon-separated part of
  it with `***`.
- **Where it is sent.** Only as `Authorization: Key <key>` over `https` to the
  configured API host. `api_client.is_trusted()` accepts an absolute URL only
  when it is `https`, on the same host and port as the base URL; anything else
  (another host, plain `http`) is never given the key.
- **CLI route.** The login token belongs to the `higgsfield` CLI. The plugin
  never reads or copies it (`cli_runner` module docstring, catalog rule 11).
  The child process gets an allowlisted environment with no
  `HIGGSFIELD_API_KEY` and no provider tokens.
- **Desktop pane.** `desktop/plugin.js` never receives the key;
  `dashboard/plugin_api.py` returns booleans and prices only.

### Subprocess

The CLI route runs the `higgsfield` binary as an argv list
(`argv = [self.binary, *args]`) through `subprocess.Popen` / `subprocess.run`.
There is no `shell=True` anywhere in the repository. The child gets
`stdin=DEVNULL`, an allowlisted environment plus telemetry and update-check
opt-outs, and `NO_COLOR=1`. Every call is bounded by a timeout; on timeout, or on
`KeyboardInterrupt`/cancellation, the whole process group is killed (the npm
shim spawns the vendor binary as a child, so the group is what has to die).

### Network hosts

- **`api.higgsfield.ai`** — the only host the plugin itself contacts, always
  over HTTPS: submit, status poll, cost estimate, and
  `POST /files/generate-upload-url` for a local or `data:` reference image.
  Redirects are never followed: a 3xx answer is an error.
- **Upload** goes to the presigned URL Higgsfield returns from that request,
  with no Higgsfield credential attached, over `https` only and without
  following redirects.
- **Result download** follows the URL Higgsfield returns for the finished job,
  on whichever host that URL names, without the key.
- **CLI route:** the `higgsfield` binary talks to Higgsfield's own endpoints
  itself; the plugin only reads its JSON output.
- `docs.higgsfield.ai` and `console.higgsfield.ai` appear only as documentation
  links and as hint text ("create a new one in console.higgsfield.ai"); the
  plugin never contacts them.

### Spend

- A generation bills the account with no approval prompt: prepaid USD on the
  API route, plan credits on the CLI route. Calling `image_generate` /
  `video_generate`, or clicking Generate in the desktop pane, is the approval.
- The caps refuse **before** spending. `max_cost_usd` (API) fetches the cost
  estimate first and refuses when it is missing or above the cap;
  `max_credits` (CLI) runs `generate cost` before anything is created.
- A cap that cannot be read (non-numeric, boolean, negative, infinite) sets
  `cap_error` and every paid path refuses until it is fixed — before any HTTP
  call or subprocess, in the agent and in the dashboard backend alike.
- `max_cost_usd: 0` / `max_credits: 0` turns that check off; that is a
  configuration choice, not a vulnerability.
- Free operations: `doctor`, `status`, `models`, the CLI's `model list`, and
  estimates.

### Out of scope

Hermes Agent itself, the `higgsfield` CLI, and Higgsfield's service. Report
those upstream. Misconfiguration that removes a cap is not a vulnerability.
