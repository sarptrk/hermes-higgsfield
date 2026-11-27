# Recorded CLI model schemas

One file per CLI catalog model: the output of `higgsfield model get <id> --json`,
recorded on 2026-11-27 with the official Higgsfield CLI 1.2.2 (logged in, free
call, nothing generated). Each file lists the model's params (name, type,
default, required, enum) and its `rules` (CEL expression plus the message the
CLI prints when a rule fails).

`tests/test_cli_schema_conformance.py` checks every argv the plugin builds for
the CLI route against these files. They contain no account data.

Refresh them when the CLI changes: run `higgsfield model get <id> --json` for
each id in `catalog.CLI_IMAGE_MODELS` and `catalog.CLI_VIDEO_MODELS`, save the
output here under `<id>.json`, and update the date and CLI version above.
