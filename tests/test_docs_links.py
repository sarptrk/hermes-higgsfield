"""Every relative markdown link and anchor in README.md and docs/*.md resolves.

The docs split only works if the links survive it: a README that points at a
renamed page, or a docs page that points at an anchor GitHub never generates,
is a dead end for a new user. This test reads every heading, slugifies it the
way GitHub does (lowercase, punctuation dropped except ``-`` and ``_``, spaces
to ``-``) and checks each ``](target)`` against the file it names.

``CONTRIBUTING.md`` and ``SECURITY.md`` are linked from the README but land on
a separate branch; they are the only targets allowed to be absent.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote

from _bootstrap import ROOT

DOCS = ROOT / "docs"
PAGES = [ROOT / "README.md", *sorted(DOCS.glob("*.md"))]

#: Added by a separate branch; the only files a link may name while missing.
PENDING = frozenset({"CONTRIBUTING.md", "SECURITY.md"})

LINK = re.compile(r"\]\(\s*([^)\s]+)")
FENCE = re.compile(r"^\s*(```|~~~)")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
EXTERNAL = ("http://", "https://", "mailto:", "#")


def _slug(text: str) -> str:
    """GitHub's anchor rule for a heading: lowercase, strip punctuation, spaces to hyphens."""
    text = text.strip().lower()
    text = re.sub(r"[^\w\s-]", "", text)
    return re.sub(r"\s+", "-", text)


def _headings(path: Path) -> set[str]:
    """Every anchor the file's headings generate, ignoring fenced code."""
    slugs: set[str] = set()
    fenced = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        match = HEADING.match(line)
        if match:
            slugs.add(_slug(match.group(2)))
    return slugs


def _links(path: Path) -> list[str]:
    """Every markdown link or image target in the file, outside fenced code."""
    found: list[str] = []
    fenced = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        found.extend(match.group(1) for match in LINK.finditer(line))
    return found


def _is_pending(page: Path, target: str) -> bool:
    """True only for a README link to ``CONTRIBUTING.md`` or ``SECURITY.md`` while missing."""
    if page != ROOT / "README.md":
        return False
    path_part = unquote(target.split("#", 1)[0])
    return path_part in PENDING and not (ROOT / path_part).exists()


def test_every_relative_link_and_anchor_resolves():
    problems: list[str] = []
    for page in PAGES:
        for target in _links(page):
            if target.startswith(EXTERNAL) and not target.startswith("#"):
                continue
            if _is_pending(page, target):
                continue
            path_part, _, anchor = target.partition("#")
            destination = page if not path_part else (page.parent / unquote(path_part)).resolve()
            if not destination.exists():
                problems.append(f"{page.relative_to(ROOT)}: missing file {path_part!r}")
                continue
            if anchor and destination.suffix == ".md":
                if unquote(anchor) not in _headings(destination):
                    problems.append(
                        f"{page.relative_to(ROOT)}: no heading anchor #{anchor} in "
                        f"{destination.relative_to(ROOT)}"
                    )
    assert not problems, "\n".join(problems)


def test_every_page_is_reachable_from_the_readme():
    """The README's docs index lists each file, so nothing moves and gets forgotten."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    index = (DOCS / "README.md").read_text(encoding="utf-8")
    assert "docs/README.md" in readme
    for page in PAGES:
        if page.parent == DOCS and page.name != "README.md":
            assert page.name in index, f"docs/README.md does not list {page.name}"
