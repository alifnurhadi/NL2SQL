"""Chunker tests. No provider is involved: chunk_document never embeds."""

from __future__ import annotations

from pathlib import Path

import pytest

from engine.config import REPO_ROOT
from engine.rag import MAX_CHUNK_TOKENS, MIN_CHUNK_TOKENS, chunk_document, estimate_tokens

CORPUS = REPO_ROOT / "docs" / "corpus"


def _write(tmp_path: Path, name: str, text: str) -> str:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_heading_path_leads_every_embedded_text() -> None:
    for source in sorted(CORPUS.glob("*.md")):
        for chunk in chunk_document(str(source)):
            assert chunk["embed_text"].startswith(f"{chunk['doc']} > {chunk['heading_path']}")
            assert chunk["text"] in chunk["embed_text"]


def test_corpus_has_no_orphan_fragments() -> None:
    for source in sorted(CORPUS.glob("*.md")):
        for chunk in chunk_document(str(source)):
            assert chunk["token_estimate"] >= MIN_CHUNK_TOKENS
            assert chunk["chunk_id"] and chunk["section"]


def test_chunk_ids_are_unique_within_a_document() -> None:
    for source in sorted(CORPUS.glob("*.md")):
        ids = [chunk["chunk_id"] for chunk in chunk_document(str(source))]
        assert len(ids) == len(set(ids))


def test_short_section_merges_into_the_following_one(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "merge.md",
        "# Title\n\n## Lead in\n\nToo short to stand alone.\n\n"
        "### Detail\n\n" + ("Substantial body text repeated. " * 40) + "\n",
    )
    chunks = chunk_document(path)

    assert len(chunks) == 1
    assert chunks[0]["section"] == "Lead in"
    assert chunks[0]["heading_path"] == "Title > Lead in"
    # The absorbed heading stays in the body, so its wording is still embedded.
    assert "### Detail" in chunks[0]["text"]


def test_trailing_short_section_merges_backward(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "trailing.md",
        "# Title\n\n## Body\n\n" + ("Substantial body text repeated. " * 40) + "\n\n"
        "## Tail\n\nToo short.\n",
    )
    chunks = chunk_document(path)

    assert len(chunks) == 1
    assert "## Tail" in chunks[0]["text"]


def test_long_section_splits_at_paragraph_boundaries(tmp_path: Path) -> None:
    paragraph = "Sentence one is here. Sentence two follows it closely. " * 12
    path = _write(
        tmp_path,
        "long.md",
        "# Title\n\n## Big\n\n" + "\n\n".join(paragraph.strip() for _ in range(6)) + "\n",
    )
    chunks = chunk_document(path)

    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk["token_estimate"] <= MAX_CHUNK_TOKENS
        # Splitting happens between paragraphs, so no chunk ends mid-sentence.
        assert chunk["text"].rstrip().endswith(".")
    assert [chunk["chunk_id"] for chunk in chunks] == [
        f"long.md#big-{index}" for index in range(len(chunks))
    ]


def test_markdown_table_is_never_split(tmp_path: Path) -> None:
    table = "\n".join(
        ["| Tier | Limit |", "|---|---|"] + [f"| tier {i} | {i * 100} |" for i in range(60)]
    )
    filler = "Preceding prose that pushes the section past the split threshold. " * 60
    path = _write(tmp_path, "table.md", f"# Title\n\n## Limits\n\n{filler}\n\n{table}\n")
    chunks = chunk_document(path)

    assert len(chunks) > 1
    holders = [chunk for chunk in chunks if "| tier 0 |" in chunk["text"]]
    assert len(holders) == 1
    assert table in holders[0]["text"]


def test_fenced_code_headings_do_not_start_a_section(tmp_path: Path) -> None:
    body = "Body text that is long enough to survive the merge rule on its own. " * 6
    path = _write(
        tmp_path,
        "fence.md",
        f"# Title\n\n## Real\n\n{body}\n\n```\n# not a heading\n## also not\n```\n",
    )
    chunks = chunk_document(path)

    assert len(chunks) == 1
    assert chunks[0]["section"] == "Real"
    assert "# not a heading" in chunks[0]["text"]


@pytest.mark.parametrize("text,expected", [("", 1), ("abcd", 1), ("a" * 400, 100)])
def test_estimate_tokens(text: str, expected: int) -> None:
    assert estimate_tokens(text) == expected
