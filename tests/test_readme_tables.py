"""The models docs' discovered-model tables must match what the plugin advertises.

Catalog rule 13 asks for accurate disclosure, and the fastest way to lose a
review is a table that promises a control the capability report never sends.
These tests compare the two discovered-model tables in ``docs/models.md``
against :func:`discovery.advertised` and :func:`discovery.derive_spec` instead
of trusting the prose: the tables are data, so they can be checked.
"""

from __future__ import annotations

import json
from pathlib import Path

from _bootstrap import PLUGIN, ROOT

discovery = PLUGIN.discovery
catalog = PLUGIN.catalog

FIXTURES = Path(__file__).resolve().parent / "fixtures"
LIST = json.loads((FIXTURES / "cli_model_list.json").read_text(encoding="utf-8"))
SCHEMAS = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in sorted((FIXTURES / "cli_models").glob("*.json"))
}
ENTRIES = {entry["job_type"]: entry for entry in LIST}
CURATED_IDS = [*catalog.CLI_IMAGE_MODELS, *catalog.CLI_VIDEO_MODELS]
ADVERTISED = discovery.advertised(LIST, SCHEMAS, CURATED_IDS)
README = (ROOT / "docs" / "models.md").read_text(encoding="utf-8")


def _tables() -> dict[str, tuple[int, list[list[str]]]]:
    """``{kind: (header_count, rows)}`` for the two discovered tables."""
    start = README.index("**Image, ")
    end = README.index("<details><summary>All API route models")
    section = README[start:end]
    tables: dict[str, tuple[int, list[list[str]]]] = {}
    kind = ""
    for line in section.splitlines():
        if line.startswith("**Image, ") or line.startswith("**Video, "):
            kind = "image" if line.startswith("**Image, ") else "video"
            count = int(line.split(",")[1].split()[0])
            tables[kind] = (count, [])
        elif line.startswith("| `") and kind:
            tables[kind][1].append([cell.strip() for cell in line.strip().strip("|").split("|")])
    return tables


TABLES = _tables()


def _aspect_column(rows: list[list[str]]) -> int:
    # Every row has the same shape; the ratio cell is the one holding "16:9".
    for index, cell in enumerate(rows[0]):
        if "16:9" in cell or "9:16" in cell:
            return index
    raise AssertionError("no aspect-ratio column found")


def test_the_tables_list_exactly_the_advertised_ids():
    documented = {
        kind: {row[0].strip("`") for row in rows} for kind, (_, rows) in TABLES.items()
    }
    advertised = {
        kind: {model["id"] for model in ADVERTISED if model["kind"] == kind}
        for kind in ("image", "video")
    }
    assert documented == advertised


def test_the_header_counts_match_the_rows():
    for kind, (count, rows) in TABLES.items():
        assert count == len(rows), f"{kind}: header says {count}, table has {len(rows)}"


def test_no_discovered_row_advertises_auto():
    """``auto`` is refused without a reference image, so derive_spec never offers it."""
    for kind, (_, rows) in TABLES.items():
        column = _aspect_column(rows)
        for row in rows:
            assert "auto" not in row[column], f"{kind} {row[0]} advertises auto"


def test_each_row_lists_the_ratios_the_spec_carries():
    for _kind, (_, rows) in TABLES.items():
        column = _aspect_column(rows)
        for row in rows:
            model_id = row[0].strip("`")
            spec = discovery.derive_spec(model_id, ENTRIES[model_id], SCHEMAS[model_id])
            documented = row[column]
            expected = ", ".join(spec.aspect_ratios) if spec.aspect_ratios else "—"
            assert documented == expected, f"{model_id}: README {documented!r} vs spec {expected!r}"


def test_the_prose_count_matches_the_tables():
    total = sum(len(rows) for _, rows in TABLES.values())
    assert f"{total} remain driveable" in README
    assert f"**Image, {len(TABLES['image'][1])} discovered" in README
    assert f"**Video, {len(TABLES['video'][1])} discovered" in README
