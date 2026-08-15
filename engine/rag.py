"""Header-aware chunking and the LanceDB document index.

The corpus is short, hand-written markdown, so structure is the strongest retrieval
signal available: a section heading carries the exact vocabulary a question will use.
Chunks therefore follow heading boundaries rather than a fixed window, and every
chunk embeds its own heading path ahead of its body.

Retrieval over the index lives in T21. This module only builds it.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any

import lancedb
import pyarrow as pa

from engine import llm
from engine.config import REPO_ROOT, get_settings

TABLE_NAME = "doc_index"

# A section shorter than this merges forward: an orphan fragment shares its vocabulary
# with its neighbours and wins retrieval on none of it.
MIN_CHUNK_TOKENS = 80

# A section longer than this splits at paragraph boundaries. Beyond roughly this size a
# chunk covers several claims and a citation stops pointing at anything specific.
MAX_CHUNK_TOKENS = 600

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")


# --- token estimation -------------------------------------------------------


def estimate_tokens(text: str) -> int:
    """Approximate the token count of a string.

    Four characters per token, the usual English rule of thumb. Chunk boundaries only
    need to be roughly right, so the estimate is not worth a tokenizer dependency that
    would also have to track whichever embedding model is configured.
    """
    return max(1, round(len(text) / 4))


# --- markdown parsing -------------------------------------------------------


class _Section:
    """One heading and the body beneath it, before merging or splitting."""

    def __init__(self, level: int, heading: str, path: list[str]) -> None:
        self.level = level
        self.heading = heading
        self.path = path
        self.lines: list[str] = []

    @property
    def body(self) -> str:
        return "\n".join(self.lines).strip()

    def absorb(self, other: _Section) -> None:
        """Append another section's heading and body into this one.

        The follower's heading stays in the body as literal markdown. It is part of the
        text a reader sees, and its wording is exactly what makes the merged chunk
        findable, so it must not be dropped on the way in.
        """
        marker = "#" * other.level
        tail = f"{marker} {other.heading}\n\n{other.body}".strip()
        self.lines = [self.body, "", tail]


def _parse_sections(text: str, doc: str) -> list[_Section]:
    """Split markdown into sections at '##' and '###' boundaries.

    A single '#' names the document and becomes the root of every heading path. Headings
    at '####' and deeper are left inside the body: they are too fine to retrieve alone.
    """
    lines = text.splitlines()
    doc_title = _document_title(lines, doc)

    sections: list[_Section] = []
    preamble = _Section(1, doc_title, [doc_title])
    sections.append(preamble)

    current = preamble
    h2: str | None = None
    in_fence = False

    for line in lines:
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            current.lines.append(line)
            continue
        if in_fence:
            current.lines.append(line)
            continue

        match = _HEADING_RE.match(line)
        if match is None:
            current.lines.append(line)
            continue

        level = len(match.group(1))
        heading = match.group(2).strip()

        if level == 1:
            # The title itself is already the path root and carries no body of its own.
            continue
        if level == 2:
            h2 = heading
            current = _Section(2, heading, [doc_title, heading])
            sections.append(current)
        elif level == 3:
            path = [doc_title, h2, heading] if h2 else [doc_title, heading]
            current = _Section(3, heading, path)
            sections.append(current)
        else:
            current.lines.append(line)

    return [section for section in sections if section.body]


def _document_title(lines: list[str], doc: str) -> str:
    for line in lines:
        match = _HEADING_RE.match(line)
        if match and len(match.group(1)) == 1:
            return match.group(2).strip()
    return Path(doc).stem.replace("-", " ").title()


def _split_blocks(body: str) -> list[str]:
    """Split a body into atomic blocks on blank lines, respecting fenced code.

    Blank-line splitting is what keeps markdown tables intact: a table has no blank line
    inside it, so it always lands in exactly one block and can never be cut in half.
    Lists survive for the same reason.
    """
    blocks: list[str] = []
    buffer: list[str] = []
    in_fence = False

    for line in body.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            buffer.append(line)
            continue
        if not line.strip() and not in_fence:
            if buffer:
                blocks.append("\n".join(buffer).strip())
                buffer = []
            continue
        buffer.append(line)

    if buffer:
        blocks.append("\n".join(buffer).strip())
    return [block for block in blocks if block]


# --- chunk assembly ---------------------------------------------------------


def _merge_short(sections: list[_Section]) -> list[_Section]:
    """Fold sections below the minimum into the section that follows them.

    Merging forward keeps the parent heading as the chunk's identity, which is the right
    one: a short '## Uptime commitment' lead-in followed by '### How uptime is measured'
    belongs under the parent, not under the subsection.
    """
    merged: list[_Section] = []
    queue = list(sections)

    while queue:
        current = queue.pop(0)
        while estimate_tokens(current.body) < MIN_CHUNK_TOKENS and queue:
            current.absorb(queue.pop(0))
        if estimate_tokens(current.body) < MIN_CHUNK_TOKENS and merged:
            # Nothing follows a trailing short section, so it merges backward instead.
            merged[-1].absorb(current)
        else:
            merged.append(current)

    return merged


def _split_long(section: _Section) -> list[str]:
    """Split an oversized section body at block boundaries, never mid-sentence."""
    body = section.body
    if estimate_tokens(body) <= MAX_CHUNK_TOKENS:
        return [body]

    parts: list[str] = []
    buffer: list[str] = []

    for block in _split_blocks(body):
        candidate = buffer + [block]
        if buffer and estimate_tokens("\n\n".join(candidate)) > MAX_CHUNK_TOKENS:
            parts.append("\n\n".join(buffer))
            buffer = [block]
        else:
            buffer = candidate

    if buffer:
        parts.append("\n\n".join(buffer))
    return parts


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "section"


def chunk_document(path: str) -> list[dict]:
    """Chunk one markdown document into indexable records.

    Records carry no vector: embedding happens in build_doc_index, which keeps this
    function pure, fast and testable without a provider.
    """
    source = Path(path)
    if not source.is_absolute() and not source.exists():
        source = REPO_ROOT / path

    doc = source.name
    text = source.read_text(encoding="utf-8")

    chunks: list[dict] = []
    used_ids: set[str] = set()

    for section in _merge_short(_parse_sections(text, doc)):
        heading_path = " > ".join(section.path)
        for index, body in enumerate(_split_long(section)):
            chunk_id = f"{doc}#{_slug(section.heading)}-{index}"
            while chunk_id in used_ids:
                chunk_id = f"{chunk_id}x"
            used_ids.add(chunk_id)

            # The heading path leads the embedded text on purpose: it holds the
            # vocabulary of the question far more often than the body does.
            embed_text = f"{doc} > {heading_path}\n\n{body}"
            chunks.append(
                {
                    "chunk_id": chunk_id,
                    "doc": doc,
                    "section": section.heading,
                    "heading_path": heading_path,
                    "text": body,
                    "embed_text": embed_text,
                    "token_estimate": estimate_tokens(body),
                }
            )

    return chunks


# --- index build ------------------------------------------------------------


def _schema(dim: int) -> pa.Schema:
    return pa.schema(
        [
            pa.field("chunk_id", pa.string()),
            pa.field("doc", pa.string()),
            pa.field("section", pa.string()),
            pa.field("heading_path", pa.string()),
            pa.field("text", pa.string()),
            pa.field("embed_text", pa.string()),
            pa.field("token_estimate", pa.int32()),
            pa.field("source_mtime", pa.float64()),
            pa.field("vector", pa.list_(pa.float32(), dim)),
        ]
    )


def _escape(value: str) -> str:
    return value.replace("'", "''")


def _table_names(db: Any) -> list[str]:
    """List table names across lancedb versions.

    Older releases return a plain list from list_tables(); 0.36 returns a response object
    holding one. Reading through the attribute when it is there covers both.
    """
    listing = db.list_tables()
    return list(getattr(listing, "tables", listing))


def build_doc_index(force: bool = False) -> int:
    """Embed the corpus into the LanceDB doc_index table and return its total rows.

    Incremental by default: a document is re-chunked and re-embedded only when its file
    mtime differs from the one recorded alongside its rows. force=True drops the table
    and rebuilds everything.
    """
    settings = get_settings()
    corpus_dir = settings.corpus_path
    if not corpus_dir.exists():
        raise FileNotFoundError(f"No corpus directory at {corpus_dir}.")

    sources = sorted(corpus_dir.glob("*.md"))
    if not sources:
        raise FileNotFoundError(f"No markdown documents in {corpus_dir}.")

    settings.lancedb_path.mkdir(parents=True, exist_ok=True)
    db = lancedb.connect(str(settings.lancedb_path))

    if force and TABLE_NAME in _table_names(db):
        db.drop_table(TABLE_NAME)

    if TABLE_NAME in _table_names(db):
        table = db.open_table(TABLE_NAME)
    else:
        table = db.create_table(TABLE_NAME, schema=_schema(llm.embedding_dim()))

    indexed = _indexed_mtimes(table)
    on_disk = {source.name: source for source in sources}

    for stale in sorted(set(indexed) - set(on_disk)):
        table.delete(f"doc = '{_escape(stale)}'")

    pending: list[dict] = []
    changed: list[str] = []
    for name, source in on_disk.items():
        mtime = source.stat().st_mtime
        if name in indexed and indexed[name] == mtime:
            continue
        changed.append(name)
        for chunk in chunk_document(str(source)):
            chunk["source_mtime"] = mtime
            pending.append(chunk)

    if pending:
        vectors = llm.embed([chunk["embed_text"] for chunk in pending])
        for chunk, vector in zip(pending, vectors, strict=True):
            chunk["vector"] = vector
        for name in changed:
            if name in indexed:
                table.delete(f"doc = '{_escape(name)}'")
        table.add(pending)

    rows = table.to_arrow().to_pylist()
    _print_summary(rows, changed)
    return len(rows)


def _indexed_mtimes(table: Any) -> dict[str, float]:
    if table.count_rows() == 0:
        return {}
    recorded = table.to_arrow().select(["doc", "source_mtime"]).to_pylist()
    return {row["doc"]: row["source_mtime"] for row in recorded}


def _print_summary(rows: list[dict], changed: list[str]) -> None:
    by_doc: dict[str, list[int]] = {}
    for row in rows:
        by_doc.setdefault(row["doc"], []).append(int(row["token_estimate"]))

    width = max((len(doc) for doc in by_doc), default=8)
    header = f"{'document':<{width}}  {'chunks':>6}  {'mean':>6}  {'min':>5}  {'max':>5}  state"
    print(header)
    print("-" * len(header))

    for doc in sorted(by_doc):
        tokens = by_doc[doc]
        state = "rebuilt" if doc in changed else "cached"
        print(
            f"{doc:<{width}}  {len(tokens):>6}  {round(sum(tokens) / len(tokens)):>6}  "
            f"{min(tokens):>5}  {max(tokens):>5}  {state}"
        )

    print("-" * len(header))
    totals = [token for tokens in by_doc.values() for token in tokens]
    print(
        f"{'total':<{width}}  {len(totals):>6}  {round(sum(totals) / len(totals)):>6}  "
        f"{min(totals):>5}  {max(totals):>5}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the document vector index.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Drop the table and re-embed every document.",
    )
    args = parser.parse_args()
    build_doc_index(force=args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
