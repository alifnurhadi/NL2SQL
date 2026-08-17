"""Tests for the embedding cache in engine.llm.

Hermetic: `_embed_uncached` is replaced everywhere here, so nothing reaches a provider.

These exist because of a real failure, not a hypothetical one. `engine.agent` embeds
from two threads at once on the hybrid path, and the cache had an unlocked
check-then-assign on a module global. Both threads built their own dict, the second
assignment won, and the loser's vectors were written into the winner while the loser
looked them up in its own copy. It surfaced in production as a logged
"Catalog vector search failed ('<sha256>')" and a silent downgrade from vector table
retrieval to keyword matching - a correctness regression that never raised.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from engine import llm


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch, tmp_path):
    """Point the cache at a fresh file and clear the in-memory copy around every test."""
    monkeypatch.setattr(llm, "CACHE_PATH", tmp_path / "embeddings.jsonl")
    monkeypatch.setattr(llm, "_embedding_cache", None)
    monkeypatch.setattr(llm, "_embed_uncached", lambda texts: [[0.5, 0.5, 0.5] for _ in texts])
    llm.drain_usage()
    yield
    monkeypatch.setattr(llm, "_embedding_cache", None)


def test_embed_survives_the_cache_being_replaced_mid_call(monkeypatch):
    """The exact interleaving that produced KeyError: '<sha256>' in the hybrid path.

    A second thread finishing its own load and installing its dict as the module global
    while this call is out at the provider. Deterministic here; intermittent in the wild.
    """

    def racing_embed(texts: list[str]) -> list[list[float]]:
        llm._embedding_cache = {}
        return [[0.5, 0.5, 0.5] for _ in texts]

    monkeypatch.setattr(llm, "_embed_uncached", racing_embed)

    vectors = llm.embed(["a question nothing has embedded before"])

    assert vectors == [[0.5, 0.5, 0.5]]


def test_concurrent_first_use_builds_exactly_one_cache(monkeypatch, tmp_path):
    """Every thread must end up holding the same dict object, not its own copy.

    The slow read is what makes this deterministic: it holds the build window open wide
    enough that all eight threads are inside it, which is precisely the situation the
    double-checked lock has to survive.
    """
    real_read = llm._read_cache_file

    def slow_read() -> dict:
        threading.Event().wait(0.05)
        return real_read()

    monkeypatch.setattr(llm, "_read_cache_file", slow_read)

    seen: list[int] = []
    errors: list[str] = []
    barrier = threading.Barrier(8)

    def worker() -> None:
        try:
            barrier.wait()
            seen.append(id(llm._load_cache()))
        except Exception as exc:  # noqa: BLE001 - reported as a test failure below
            errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(set(seen)) == 1


def test_concurrent_embeds_all_get_their_own_vector(monkeypatch):
    """Eight threads embedding eight distinct texts; none may lose its result."""
    real_read = llm._read_cache_file

    def slow_read() -> dict:
        threading.Event().wait(0.05)
        return real_read()

    monkeypatch.setattr(llm, "_read_cache_file", slow_read)
    monkeypatch.setattr(
        llm, "_embed_uncached", lambda texts: [[float(len(text))] * 3 for text in texts]
    )

    results: dict[str, list[float]] = {}
    errors: list[str] = []
    barrier = threading.Barrier(8)

    def worker(index: int) -> None:
        text = "question " + "x" * index
        try:
            barrier.wait()
            results[text] = llm.embed([text])[0]
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(results) == 8
    for text, vector in results.items():
        assert vector == [float(len(text))] * 3


def test_a_cache_hit_does_not_reach_the_provider(monkeypatch):
    llm.embed(["repeated question"])

    def fail(texts: list[str]) -> list[list[float]]:
        raise AssertionError("a cached text must not be embedded again")

    monkeypatch.setattr(llm, "_embed_uncached", fail)

    assert llm.embed(["repeated question"]) == [[0.5, 0.5, 0.5]]


def test_duplicate_texts_in_one_request_are_embedded_once(monkeypatch):
    calls: list[list[str]] = []

    def counting(texts: list[str]) -> list[list[float]]:
        calls.append(texts)
        return [[0.5, 0.5, 0.5] for _ in texts]

    monkeypatch.setattr(llm, "_embed_uncached", counting)

    vectors = llm.embed(["same", "same", "different"])

    assert len(vectors) == 3
    assert sorted(calls[0]) == ["different", "same"]


def test_vectors_are_written_through_to_the_file(monkeypatch):
    llm.embed(["persisted question"])

    lines = [
        json.loads(line)
        for line in Path(llm.CACHE_PATH).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    assert len(lines) == 1
    assert lines[0]["embedding"] == [0.5, 0.5, 0.5]

    # A fresh process reads it back rather than re-embedding.
    monkeypatch.setattr(llm, "_embedding_cache", None)

    def fail(texts: list[str]) -> list[list[float]]:
        raise AssertionError("the file cache must be read back, not re-embedded")

    monkeypatch.setattr(llm, "_embed_uncached", fail)

    assert llm.embed(["persisted question"]) == [[0.5, 0.5, 0.5]]


def test_a_truncated_final_line_is_skipped_not_fatal(monkeypatch):
    """An interrupted run leaves a partial record; the entry is simply re-embedded."""
    Path(llm.CACHE_PATH).write_text(
        json.dumps({"key": "good", "embedding": [1.0]}) + '\n{"key": "trunc", "embed',
        encoding="utf-8",
    )
    monkeypatch.setattr(llm, "_embedding_cache", None)

    cache = llm._load_cache()

    assert cache == {"good": [1.0]}


def test_empty_input_short_circuits(monkeypatch):
    def fail(texts: list[str]) -> list[list[float]]:
        raise AssertionError("an empty request must not reach the provider")

    monkeypatch.setattr(llm, "_embed_uncached", fail)

    assert llm.embed([]) == []
