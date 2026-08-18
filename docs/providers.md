# Changing the model provider

The README numbers and `evals/scoreboard.md` were produced by a local Ollama running
`qwen2.5-coder:7b-instruct-q6_K` for chat and `nomic-embed-text` for embeddings. That
pair is the default in `.env.example`, so a fresh clone runs with no API key at all.

Two older sets of figures were measured on `llama3` with the same embedding model: the
timings on `docs/img/answer_flow.png`, and the 30-question scoreboard that the current
10-question run replaced. Both are still in git history.

This document is what to do when that changes.

## What is already portable

`engine/llm.py` is the only module that talks to a provider. It is a project rule, not a
convention: importing a provider SDK anywhere else is forbidden, and nothing in
`engine/`, `app/`, `scripts/` or `evals/` knows which provider is active. Two functions
are the whole surface.

```python
complete(prompt, system="", temperature=0.0, max_tokens=2000) -> str
embed(texts: list[str]) -> list[list[float]]
```

So a provider switch is a change inside one file plus environment variables. Nothing
downstream needs touching, and the guard, the catalog, the router and the eval harness
are all provider-agnostic by construction.

## Switching to OpenAI — already implemented, env only

```bash
LLM_PROVIDER=openai
OPENAI_API_KEY=sk-...
OPENAI_CHAT_MODEL=gpt-4o-mini
OPENAI_EMBED_MODEL=text-embedding-3-small
```

Then **rebuild both vector indexes** — see the embedding-dimension trap below — and
re-run the eval. Expect the accuracy figures to move a long way up and the latency
figures to collapse: generation is 95% of this system's wall clock, and a hosted model
answers in seconds where `llama3` takes minutes.

`LLM_TIMEOUT_S=600` exists for the local model. A hosted provider never approaches it;
lowering it to 60 makes a hung call fail fast instead of hanging a demo.

## Adding Anthropic — not implemented, and one thing blocks it

Anthropic is **not** a supported value of `LLM_PROVIDER` today. Adding it is small, with
one design decision that has to be made first.

### The blocker: there is no Anthropic embeddings endpoint

Anthropic serves chat, not embeddings. This project embeds in two places that matter —
the catalog index and the document index — so "switch to Anthropic" cannot mean
switching both halves. The provider selector has to split:

```python
# engine/llm.py, today
def _provider() -> str:
    return os.environ.get("LLM_PROVIDER", "openai").strip().lower()

# what Anthropic requires
def _chat_provider() -> str:
    return os.environ.get("LLM_PROVIDER", "ollama").strip().lower()

def _embed_provider() -> str:
    # Defaults to the chat provider, so nothing changes for openai or ollama.
    return os.environ.get("EMBED_PROVIDER", _chat_provider()).strip().lower()
```

`complete()` then dispatches on `_chat_provider()`, and `embed()`, `embed_model()` and
`embedding_dim()` on `_embed_provider()`. A working Anthropic configuration is chat on
Anthropic and embeddings on OpenAI or a local Ollama:

```bash
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
ANTHROPIC_CHAT_MODEL=claude-sonnet-4-5
EMBED_PROVIDER=ollama          # or openai
OLLAMA_EMBED_MODEL=nomic-embed-text
```

This split is deliberately not implemented yet. Adding an unused seam for a provider
nobody has configured is speculative; the point of writing it down here is that when it
is needed, the shape is already decided and it is an afternoon rather than a redesign.

### The rest of the work

1. `_anthropic_complete(prompt, system, temperature, max_tokens)` in `engine/llm.py`,
   mirroring `_ollama_complete`. The Messages API takes `system` as a top-level
   parameter rather than a message with `role: "system"` — that is the one shape
   difference from the OpenAI call already in the file.
2. Add the branch in `complete()` and to the `LLMConfigError` message listing valid
   providers.
3. Add `anthropic` to `pyproject.toml`, or call the HTTP API directly with `urllib` the
   way the Ollama path does and add no dependency at all.
4. Tests: `tests/` mock `engine.llm` everywhere, so nothing existing needs changing. Add
   cases for the new dispatch branch and for the config error on an unknown provider.

## The embedding-dimension trap

**Changing the embedding model requires a forced index rebuild.** This is the one way a
provider switch fails silently rather than loudly.

Both LanceDB tables declare a fixed-width vector column built from
`llm.embedding_dim()` at creation time — 768 for `nomic-embed-text`, 1536 for
`text-embedding-3-small`. But the incremental rebuild in `engine/rag.py` and
`engine/catalog.py` keys off source file mtimes, not off the embedding model. Change the
model without touching a document and nothing looks stale, so nothing is re-embedded,
and the question gets embedded with the new model and searched against vectors from the
old one.

```bash
rm -rf .lancedb && make index          # the reliable version
```

The on-disk embedding cache is safe either way: its key is `sha256(model + text)`, so a
new model simply misses and re-embeds rather than returning a stale vector.

A better fix — recording the embedding model alongside the rows and rebuilding
automatically when it differs — is worth doing before anyone else runs this. It is not
done today, and this paragraph is the mitigation.

## After any provider change, re-measure

Every accuracy number in this repo is a property of the model, not of the code. The
scoreboard is regenerated by:

```bash
make eval
```

Do not carry the old figures into a README describing a new provider. Two runs of the
identical golden set on the *same* local model already differed by nearly five points of
execution accuracy (28.6% and 23.8%), which is the ceiling on how precisely any single
run should be quoted. Across providers the numbers are not comparable at all.

Worth re-checking specifically after a switch:

- **Execution accuracy**, obviously.
- **Repair rate.** A stronger model should need fewer of the three attempts. If it does
  not, the failure is in the catalog rather than in the model.
- **Route accuracy.** The router prompt was tuned against `llama3`'s failure modes; a
  stronger model may make some of that tuning unnecessary and some of it harmful.
- **The `_reminder` block in `engine/nl2sql.py`.** Its rules are ordered for a small
  model that loses instructions in a long context. The display-name rule is first
  because nothing else worked on `llama3` — that position was measured, not assumed, and
  it is exactly the kind of tuning a larger model makes redundant.
