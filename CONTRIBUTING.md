# Contributing

One reason per change, a test that failed before it, and a CHANGELOG line. Open
an issue first for anything that changes behaviour, the settings surface or the
dependencies.

## Development setup

Use **Python 3.14**. CI tests 3.14 only: `pyproject.toml` declares Hermes' own
range (`>=3.11,<3.15`) and the code stays 3.11-compatible (ruff
`target-version`), but at Hermes v0.23.4 `ruamel.yaml` is declared for 3.14
only, so Hermes itself does not start on a fresh 3.11 install.

There is no dev extra and the plugin is not a distributable package:
`pyproject.toml` has no `[build-system]` and no `[project.optional-dependencies]`,
so `pip install -e .[dev]` is not the path. Install what CI installs:

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install ruff pytest pyyaml uv

# Hermes, at the tag plugin.yaml declares support for. The published PyPI
# package predates agent.secret_scope, and Hermes refuses to build wheels or
# sdists, so this is an editable install. The Pillow override is Hermes' own:
# Hermes pins Pillow==13.0.0, browser-harness pins pillow==12.3.0.
git clone --depth 1 --branch v0.23.4 \
  https://github.com/NousResearch/hermes-agent ../hermes-agent
printf 'Pillow==13.0.0\n' > ../overrides.txt
uv pip install --python .venv/bin/python --override ../overrides.txt \
  -e ../hermes-agent

# The plugin's own declared ranges.
.venv/bin/python -m pip install "requests>=2.28,<3" "httpx>=0.28,<0.30"

export HERMES_SRC="$PWD/../hermes-agent"
```

`pyyaml` is there for `scripts/live_smoke.py`; the plugin itself does not
import it.

The suite imports Hermes **from its source tree**, not from site-packages.
`HERMES_SRC` must name a directory that has both `agent/` and `hermes_cli/`;
with neither that nor an installed Hermes, every test module skips (a clean
skip, not a failure) and the session still exits 0.

To try the plugin inside a Hermes home, `hermes plugins install .` from the
checkout.

## Running the checks

`.github/workflows/ci.yml` runs three things:

```sh
python -m ruff check .
HERMES_SRC=/path/to/hermes-agent python -m pytest tests -o addopts="" -q
hermes plugins validate . --install-deps   # CI gives it a throwaway HERMES_HOME
```

Locally, the same, plus the syntax check for the desktop half:

```sh
.venv/bin/python -m ruff check .
HERMES_SRC=/path/to/hermes-agent .venv/bin/python -m pytest tests -o addopts="" -q
node --check desktop/plugin.js
hermes plugins validate .
```

CI runs the same three checks (ruff, `node --check`, pytest) plus
`hermes plugins validate`. The full suite is about 1345 tests and runs in roughly 20
seconds.

## Test first

Write the failing test, run it, and see it fail for the right reason before
changing the code. A bug-fix PR should quote the assertion that failed.

Tests use the fakes in `tests/fakes.py`: no network, no subprocess, no real
`higgsfield` binary. If a test needs a live call, it belongs in
`scripts/live_smoke.py` instead.

## No live or paid calls in tests

The suite has to pass offline and free. `scripts/live_smoke.py` is opt-in and
costs money: `--dry-run` and `--estimate-only` are free, a real generation
requires `--i-accept-spend` and is bounded by `--max-usd` (API) or
`--max-credits` (CLI). Never make a test depend on it.

## Commit style

Short imperative subject with a conventional prefix and, when it helps, a
scope — the pattern the log uses:

```
fix(desktop): show the auto pick and unknown CLI probe
fix(commands): keep the readiness probe's model list in the cache
docs: align README, changelog, CI and packaging with the merged fixes
ci: test Python 3.14 only
test(seams): price-vs-submit matrix for model id and billed params
chore(repo): SECURITY, CONTRIBUTING, issue/PR templates, dependabot
```

Subject up to ~72 characters, no trailing period. The body says why, wraps at
80. One logical change per commit; no drive-by reformatting.

## Changelog

Every user-visible change gets a bullet under `## [Unreleased]` in
`CHANGELOG.md`, in the Keep a Changelog sections (`Added`, `Changed`, `Fixed`,
`Removed`). Create the section at the top if it is missing. Never edit a
released section.

## Pull requests

Before opening one: ruff, pytest, `node --check` on the desktop file,
`hermes plugins validate .`, and the CHANGELOG entry. Then fill in the PR
template — what and why, the test that failed before the fix, and the
checklist. Keep it small enough to review in one sitting.
