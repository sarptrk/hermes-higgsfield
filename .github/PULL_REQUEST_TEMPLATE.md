## What and why

<!-- The change in one or two sentences, and the problem it fixes. Link the issue. -->

## Tests

<!-- Which test failed before the fix? Quote the assertion or the error. -->

- [ ] A test covers this: it failed before the change and passes after it.

## Checklist

- [ ] `python -m pytest tests -o addopts="" -q` passes locally
- [ ] `python -m ruff check .` passes
- [ ] `node --check desktop/plugin.js` passes (if the desktop half changed)
- [ ] `hermes plugins validate .` passes
- [ ] `CHANGELOG.md` has an entry under `[Unreleased]`
- [ ] `README.md` / docs updated if behaviour, settings or output changed
