"""Provider shim for text generation and embeddings.

Every generation and embedding call in the project goes through this module. The
provider is selected by the LLM_PROVIDER environment variable and is read at call
time, not import time, so tests can monkeypatch the environment.

Supported providers:
    openai  -- official openai client
    ollama  -- plain HTTP against a local Ollama daemon
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from engine.config import REPO_ROOT
from engine.types import LLMConfigError

# Anchored to the repo root, not the working directory: a CWD-relative cache would
# silently miss whenever a caller runs from a subdirectory and re-bill every embedding.
CACHE_PATH = REPO_ROOT / ".cache" / "embeddings.jsonl"

# Ollama has no batch embedding endpoint, but the cap is enforced for both providers
# so the request shape does not change when the provider is switched.
EMBED_BATCH_SIZE = 64

_RETRY_ATTEMPTS = 3
_RETRY_BASE_DELAY_S = 1.0

# A local 8B model reading a few thousand tokens of catalog context can spend well over
# two minutes on one generation, and the first call after an idle period also pays for
# loading the weights. The default is generous for that reason; a hosted provider never
# gets near it. Override with LLM_TIMEOUT_S.
_DEFAULT_TIMEOUT_S = 600

_embedding_cache: dict[str, list[float]] | None = None
_embedding_dims: dict[str, int] = {}

# The embedding cache is shared mutable state and the agent embeds from two threads at
# once on the hybrid path, so every read-modify-write of it is serialised. See
# _load_cache for what went wrong without this.
_cache_lock = threading.RLock()

# One record per provider call, drained by the caller. This is the only place that sees
# every generation and every embedding, so it is the only place a per-question token and
# cost figure can be measured rather than reconstructed from whatever the trace happened
# to keep. Bounded like the engine traces, for the same reason: a Streamlit session that
# never drains must not grow without limit.
USAGE: list[dict] = []
_USAGE_LIMIT = 500

# Four characters per token, the same rule of thumb `engine.rag` chunks by. Every figure
# derived from it is an estimate and is labelled as one; neither provider returns a token
# count through the code paths above.
CHARS_PER_TOKEN = 4


class LLMProviderError(RuntimeError):
    """The provider was reachable in principle but the call did not succeed."""


def complete(
    prompt: str,
    system: str = "",
    temperature: float = 0.0,
    max_tokens: int = 2000,
) -> str:
    """Generate a completion for a single prompt and return the text."""
    provider = _provider()
    started = time.perf_counter()

    if provider == "openai":
        text = _openai_complete(prompt, system, temperature, max_tokens)
    elif provider == "ollama":
        text = _ollama_complete(prompt, system, temperature, max_tokens)
    else:
        raise LLMConfigError(f"Unknown LLM_PROVIDER '{provider}'. Expected 'openai' or 'ollama'.")

    _record_usage(
        kind="complete",
        model=chat_model(),
        in_chars=len(prompt) + len(system),
        out_chars=len(text),
        elapsed_ms=int((time.perf_counter() - started) * 1000),
    )
    return text


def embed(texts: list[str]) -> list[list[float]]:
    """Embed a list of texts, returning one vector per input in the same order.

    Results are cached on disk keyed by sha256(model + text), so repeated indexing
    runs do not re-bill the provider.
    """
    if not texts:
        return []

    model = embed_model()
    cache = _load_cache()
    started = time.perf_counter()

    keys = [_cache_key(model, text) for text in texts]
    missing = [(key, text) for key, text in zip(keys, texts, strict=True) if key not in cache]

    # Deduplicate within the request itself, not just against the cache.
    pending: dict[str, str] = {}
    for key, text in missing:
        pending.setdefault(key, text)

    if pending:
        pending_keys = list(pending)
        pending_texts = [pending[key] for key in pending_keys]
        vectors = _embed_uncached(pending_texts)
        _append_to_cache(dict(zip(pending_keys, vectors, strict=True)))

    # Only the texts that actually reached the provider are billable; a cache hit costs
    # nothing and must not inflate the cost figure. Both counts are recorded so a reader
    # can see how much of the run the cache absorbed.
    _record_usage(
        kind="embed",
        model=model,
        in_chars=sum(len(text) for text in pending.values()),
        out_chars=0,
        elapsed_ms=int((time.perf_counter() - started) * 1000),
        billed_texts=len(pending),
        cached_texts=len(texts) - len(pending),
    )

    # Re-read rather than closing over the dict fetched at the top. That local reference
    # is what made the race above lose its vectors, and re-reading costs one global load.
    cache = _load_cache()
    try:
        return [cache[key] for key in keys]
    except KeyError as exc:
        # A bare KeyError here reaches the caller as a 64-character hash and nothing
        # else, which is how this failure hid behind "Catalog vector search failed".
        raise RuntimeError(
            f"Embedding cache lost {exc} after embedding {len(pending)} text(s). "
            "This should be unreachable; it means the cache was replaced mid-call."
        ) from exc


def drain_usage() -> list[dict]:
    """Return the provider-call records collected so far and clear the buffer."""
    records = list(USAGE)
    USAGE.clear()
    return records


def estimate_tokens(chars: int) -> int:
    """Approximate a token count from a character count."""
    return round(chars / CHARS_PER_TOKEN)


def chat_model() -> str:
    """The chat model name for the active provider."""
    provider = _provider()
    if provider == "openai":
        return os.environ.get("OPENAI_CHAT_MODEL", "gpt-4o-mini")
    if provider == "ollama":
        return os.environ.get("OLLAMA_CHAT_MODEL", "qwen2.5-coder:7b-instruct-q6_K")
    raise LLMConfigError(f"Unknown LLM_PROVIDER '{provider}'. Expected 'openai' or 'ollama'.")


def _record_usage(kind: str, model: str, in_chars: int, out_chars: int, **fields: object) -> None:
    USAGE.append(
        {
            "kind": kind,
            "model": model,
            "in_chars": in_chars,
            "out_chars": out_chars,
            "in_tokens": estimate_tokens(in_chars),
            "out_tokens": estimate_tokens(out_chars),
            **fields,
        }
    )
    del USAGE[:-_USAGE_LIMIT]


def embedding_dim() -> int:
    """Return the dimensionality of the active embedding model.

    Derived by embedding a probe string once. The probe goes through the same cache
    as any other text, so the cost is paid at most once per model.
    """
    model = embed_model()
    if model not in _embedding_dims:
        _embedding_dims[model] = len(embed(["probe"])[0])
    return _embedding_dims[model]


# --- provider dispatch ------------------------------------------------------


def _provider() -> str:
    return os.environ.get("LLM_PROVIDER", "openai").strip().lower()


def _timeout_s() -> float:
    return float(os.environ.get("LLM_TIMEOUT_S", _DEFAULT_TIMEOUT_S))


def embed_model() -> str:
    """The embedding model name for the active provider."""
    provider = _provider()
    if provider == "openai":
        return os.environ.get("OPENAI_EMBED_MODEL", "text-embedding-3-small")
    if provider == "ollama":
        return os.environ.get("OLLAMA_EMBED_MODEL", "nomic-embed-text")
    raise LLMConfigError(f"Unknown LLM_PROVIDER '{provider}'. Expected 'openai' or 'ollama'.")


def _embed_uncached(texts: list[str]) -> list[list[float]]:
    provider = _provider()
    vectors: list[list[float]] = []
    for start in range(0, len(texts), EMBED_BATCH_SIZE):
        batch = texts[start : start + EMBED_BATCH_SIZE]
        if provider == "openai":
            vectors.extend(_openai_embed(batch))
        elif provider == "ollama":
            vectors.extend(_ollama_embed(batch))
        else:
            raise LLMConfigError(
                f"Unknown LLM_PROVIDER '{provider}'. Expected 'openai' or 'ollama'."
            )
    return vectors


# --- openai -----------------------------------------------------------------


def _openai_client() -> Any:
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        raise LLMConfigError(
            "OPENAI_API_KEY is not set. Export it, or set LLM_PROVIDER=ollama to run locally."
        )
    try:
        from openai import OpenAI
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise LLMConfigError("The 'openai' package is not installed. Run 'make install'.") from exc
    return OpenAI(api_key=key)


def _openai_complete(prompt: str, system: str, temperature: float, max_tokens: int) -> str:
    client = _openai_client()
    model = chat_model()

    messages: list[dict[str, str]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    def call() -> str:
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        return response.choices[0].message.content or ""

    return _with_retry(call, what=f"openai chat ({model})")


def _openai_embed(texts: list[str]) -> list[list[float]]:
    client = _openai_client()
    model = os.environ.get("OPENAI_EMBED_MODEL", "text-embedding-3-small")

    def call() -> list[list[float]]:
        response = client.embeddings.create(model=model, input=texts)
        # The API preserves input order, but sort by index rather than trusting it.
        ordered = sorted(response.data, key=lambda item: item.index)
        return [list(item.embedding) for item in ordered]

    return _with_retry(call, what=f"openai embeddings ({model})")


# --- ollama -----------------------------------------------------------------


def _ollama_base_url() -> str:
    return os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")


def _ollama_post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    url = f"{_ollama_base_url()}{path}"
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=_timeout_s()) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace").strip()
        raise LLMProviderError(f"Ollama returned HTTP {exc.code} for {url}: {body}") from exc
    except urllib.error.URLError as exc:
        raise LLMProviderError(
            f"Cannot reach Ollama at {_ollama_base_url()} ({exc.reason}). "
            "Start it with 'ollama serve', or set LLM_PROVIDER=openai."
        ) from exc


def _ollama_complete(prompt: str, system: str, temperature: float, max_tokens: int) -> str:
    model = chat_model()

    messages: list[dict[str, str]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    def call() -> str:
        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": temperature, "num_predict": max_tokens},
        }
        return _ollama_post("/api/chat", payload).get("message", {}).get("content", "")

    return _with_retry(call, what=f"ollama chat ({model})")


def _ollama_embed(texts: list[str]) -> list[list[float]]:
    model = os.environ.get("OLLAMA_EMBED_MODEL", "nomic-embed-text")

    def call_one(text: str) -> list[float]:
        payload = {"model": model, "prompt": text}
        vector = _ollama_post("/api/embeddings", payload).get("embedding")
        if not vector:
            raise LLMProviderError(
                f"Ollama returned no embedding for model '{model}'. "
                f"Pull it first with 'ollama pull {model}'."
            )
        return [float(value) for value in vector]

    what = f"ollama embeddings ({model})"
    return [_with_retry(lambda t=text: call_one(t), what=what) for text in texts]


# --- retry ------------------------------------------------------------------


def _is_transient(exc: BaseException) -> bool:
    """Retry rate limits and 5xx only. A 400 is a bug in our request, not bad luck."""
    status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if isinstance(status, int):
        return status == 429 or 500 <= status < 600

    name = type(exc).__name__
    if name in {"RateLimitError", "InternalServerError", "APITimeoutError", "APIConnectionError"}:
        return True
    if name == "BadRequestError":
        return False
    return False


def _with_retry(call: Any, *, what: str) -> Any:
    delay = _RETRY_BASE_DELAY_S
    last: BaseException | None = None

    for attempt in range(_RETRY_ATTEMPTS):
        try:
            return call()
        except (LLMConfigError, LLMProviderError):
            raise
        except Exception as exc:
            if not _is_transient(exc):
                raise
            last = exc
            if attempt == _RETRY_ATTEMPTS - 1:
                break
            time.sleep(delay)
            delay *= 2

    raise LLMProviderError(f"{what} failed after {_RETRY_ATTEMPTS} attempts: {last}") from last


# --- embedding cache --------------------------------------------------------


def _cache_key(model: str, text: str) -> str:
    return hashlib.sha256(f"{model}\x00{text}".encode()).hexdigest()


def _load_cache() -> dict[str, list[float]]:
    """Return the process-wide embedding cache, building it from disk on first use.

    Locked, and double-checked inside the lock, because the unlocked version had a real
    bug rather than a theoretical one. `engine.agent` embeds from two threads at once on
    the hybrid path: both would find `_embedding_cache is None`, both would build their
    own dict, and the second assignment would win. The loser then held a dict that was
    no longer the module's, so `_append_to_cache` wrote its new vectors into the winner
    while the loser looked them up in its own copy - `KeyError: '<sha256>'`, surfacing
    as "Catalog vector search failed" and a silent downgrade to keyword retrieval.

    The fast path stays lock-free: once the cache is built, the global read is enough.
    """
    global _embedding_cache
    if _embedding_cache is not None:
        return _embedding_cache

    with _cache_lock:
        if _embedding_cache is None:
            _embedding_cache = _read_cache_file()
        return _embedding_cache


def _read_cache_file() -> dict[str, list[float]]:
    """Parse the cache file into a dict. Split out so a test can slow it down."""
    cache: dict[str, list[float]] = {}
    if not CACHE_PATH.exists():
        return cache

    with CACHE_PATH.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
                cache[record["key"]] = record["embedding"]
            except (json.JSONDecodeError, KeyError):
                # A truncated final line from an interrupted run is recoverable:
                # the entry is simply re-embedded.
                continue
    return cache


def _append_to_cache(entries: dict[str, list[float]]) -> None:
    """Add entries to the in-memory cache and the file, under the lock.

    The file write is inside the lock as well as the dict update: two threads appending
    at once can interleave partial lines, and a half-written record is a cache entry
    that is silently dropped on the next load.
    """
    if not entries:
        return

    with _cache_lock:
        cache = _load_cache()
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with CACHE_PATH.open("a", encoding="utf-8") as handle:
            for key, vector in entries.items():
                cache[key] = vector
                handle.write(json.dumps({"key": key, "embedding": vector}) + "\n")
