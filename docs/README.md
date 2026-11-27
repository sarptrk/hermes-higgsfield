# hermes-higgsfield docs

The [README](../README.md) is the quickstart: install, pick a route, generate something. These pages hold the reference behind it.

| Page | What is in it |
|---|---|
| [Setup](setup.md) | Requirements, install, readiness, both routes, the headless login |
| [Models](models.md) | Every model on both routes, how a request maps to a model, switching models |
| [`auto`](auto.md) | How the router picks a model per request, and why |
| [Model discovery](discovery.md) | The CLI route's live model list and what a discovered model may send |
| [Configuration](configuration.md) | Every setting, and the cost checks in full |
| [Troubleshooting](troubleshooting.md) | Every error type and its fix |
| [Design](design.md) | Why a plugin, why the CLI route is allowed, status, limits, roadmap |
| [Scripts](scripts.md) | The maintainer scripts |

## Tests

Tests run offline against a mocked API and a stubbed CLI; nothing in the suite spends money or needs a key. They need Hermes Agent importable: installed in the same Python, or a checkout named by `HERMES_SRC=/path/to/hermes-agent`. Without either, every test module is skipped with that reason instead of erroring.

```sh
hermes plugins validate . --install-deps
pytest tests
```

Conventional Commits, one logical change per PR.
