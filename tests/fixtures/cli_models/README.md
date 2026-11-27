# Recorded CLI model schemas

All files were recorded on 2026-11-27 with the official Higgsfield CLI 1.2.2
(logged in, free calls, nothing generated). They contain no account data.

- `../cli_model_list.json` is `higgsfield model list --json`: 125 entries of
  `{display_name, job_type, type}` (types: image 50, video 47, 3d 13, audio 11,
  data 3, text 1).
- One file per model here is `higgsfield model get <id> --json` for every image
  and video model in that list (97 files), plus `nano_banana_2.json` for the
  curated id `nano_banana_2`. The CLI answers `model get nano_banana_2` with the
  schema of `nano_banana_pro` (the file says `"job_type": "nano_banana_pro"` and
  is byte-identical to `nano_banana_pro.json`); `nano_banana_2` itself is not in
  the list. Each schema lists the model's params (name, type, default, required,
  enum) and its `rules` (CEL expression plus the message the CLI prints when a
  rule fails).

The 14 curated files (one per id in `catalog.CLI_IMAGE_MODELS` and
`catalog.CLI_VIDEO_MODELS`) were recorded first; the other 84 and the list were
added the same day for model discovery.

`tests/test_cli_schema_conformance.py` checks every argv the plugin builds for
the CLI route against these files: the curated models including their CEL rules
(encoded as Python predicates), and every usable discovered model against its
params, types, enums and required fields.

Refresh them when the CLI changes: save `higgsfield model list --json` as
`../cli_model_list.json`, run `higgsfield model get <id> --json` for each image
and video id in it and for each curated id, save the output here under
`<id>.json`, and update the date and CLI version above.
