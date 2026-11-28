"""The version badge is a committed SVG, so nothing bumps it automatically: it
rotted to 0.2.0 while plugin.yaml said 0.2.1. This keeps README, badge and
manifest in step without a third-party badge host."""
import json
import re
from pathlib import Path

import _bootstrap  # noqa: F401  # skips the module when Hermes Agent is absent

ROOT = Path(__file__).resolve().parent.parent


def _version() -> str:
    return re.search(r"^version:\s*(\S+)", (ROOT / "plugin.yaml").read_text(), re.M).group(1)


def test_the_version_badge_matches_the_manifest():
    version = _version()
    svg = (ROOT / "assets" / "badges" / "version.svg").read_text()
    texts = re.findall(r">([^<>]+)<", svg)
    assert version in texts, f"version.svg does not show {version}: {texts}"


def test_the_readme_badge_alt_text_matches_the_manifest():
    version = _version()
    readme = (ROOT / "README.md").read_text()
    alt = re.search(r"!\[Version ([^\]]+)\]\(assets/badges/version\.svg\)", readme)
    assert alt and alt.group(1) == version, f"README alt text says {alt and alt.group(1)}"


def test_every_version_copy_matches_the_manifest():
    """pyproject and the dashboard manifest carry the version too, not only the badge."""
    version = _version()
    pyproject = (ROOT / "pyproject.toml").read_text()
    declared = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.M)
    assert declared and declared.group(1) == version, f"pyproject says {declared and declared.group(1)}"
    manifest = json.loads((ROOT / "dashboard" / "manifest.json").read_text())
    assert manifest["version"] == version, f"dashboard manifest says {manifest['version']}"
