"""English and Russian guides must describe the same commands and link to real pages."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
DOCS = ROOT / "docs"
ENGLISH = sorted(path.relative_to(DOCS) for path in DOCS.rglob("*.md") if "ru" not in path.relative_to(DOCS).parts)
FENCE = re.compile(r"^```(\w*)\n(.*?)^```", re.S | re.M)


def text(path):
    return path.read_text(encoding="utf-8")


def code(path):
    """Code blocks without comments; sample skills are written in the reader's language."""
    blocks = [body for language, body in FENCE.findall(text(path)) if language != "markdown"]
    return [[re.sub(r"\s*(#|\(only).*", "", line).replace("ВЕРСИЯ", "VERSION").rstrip() for line in body.splitlines()]
            for body in blocks]


def headings(path):
    return re.findall(r"^(#+) (.*)", FENCE.sub("", text(path)), re.M)


def anchor(title):
    title = re.sub(r"`|\[|\]\([^)]*\)", "", title).lower().strip()
    return re.sub(r"\s", "-", re.sub(r"[^\w\s-]", "", title))


def test_every_guide_exists_in_both_languages():
    russian = {path.relative_to(DOCS / "ru") for path in (DOCS / "ru").rglob("*.md")}
    assert russian - {Path("README.md")} == set(ENGLISH)


@pytest.mark.parametrize("name", ENGLISH, ids=str)
def test_translations_have_the_same_structure_and_commands(name):
    english, russian = DOCS / name, DOCS / "ru" / name
    assert [level for level, _ in headings(english)] == [level for level, _ in headings(russian)]
    assert code(english) == code(russian)


@pytest.mark.parametrize("path", [ROOT / "README.md", *sorted(DOCS.rglob("*.md"))], ids=lambda path: str(path.relative_to(ROOT)))
def test_links_lead_to_existing_pages_and_sections(path):
    for link in re.findall(r"\]\(([^)\s]+)\)", text(path)):
        if link.startswith(("http", "mailto")):
            continue
        target, _, section = link.partition("#")
        page = path.parent / target if target else path
        assert page.exists(), link
        if section:
            assert section in [anchor(title) for _, title in headings(page)], link
