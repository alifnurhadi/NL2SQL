# Orchestration Guide

How to run this task pack through Claude Code.

## Setup

```bash
mkdir insightlayer && cd insightlayer && git init
# copy PRD.md, CLAUDE.md, ORCHESTRATION.md, PROGRESS.md and tasks/ into the repo root
claude
```

## Kickoff prompt (paste this first)

> Read `PRD.md` sections 5 through 10 and `CLAUDE.md`, then execute `tasks/T01.md`.
>
> Rules for every task, without exception:
> - Read only the task file you are executing, plus `CLAUDE.md`. Do not read the other task files.
> - Implement, then actually run the commands in the task's Acceptance block. Paste the real output.
> - A task is done only when every acceptance command exits 0. If something fails, fix it and rerun. Do not report success on unverified work.
> - If you cannot complete a task, stop and tell me what is blocking. Never stub a function to make a check pass.
> - Append one line to `PROGRESS.md` when done, then stop and wait for me.
>
> Start with T01.

## Continuation prompt (every subsequent task)

> Execute `tasks/T02.md`. Same rules. Run the acceptance commands, paste the output, update `PROGRESS.md`, then stop.

Keep one task per session where practical. If context gets long, `/clear` between tasks — the task files are self-contained by design, so nothing is lost.

## Parallel lanes

Three chains are independent after T01 and can run in separate terminals or worktrees if you want to compress the wall clock:

| Lane | Tasks | Notes |
|---|---|---|
| **A — Data** | T04 → T05 → T06 → T07 → T08 → T09 → T10 → T11 | The critical path. Start here |
| **B — Platform** | T02 → T03 → T15 | Small, no dependency on the warehouse |
| **C — Corpus** | T19 | Pure authoring, can run any time after T01 |

Everything merges at T12 (needs T11) and T16 (needs T14 and T15). Do not parallelize past those joins — the failure modes get expensive to untangle and you do not have the budget for it.

Realistic advice for a 48-hour window: run lane A serially and give lane C to a second session while you wait on dbt builds. Do not try to run three lanes at once.

## Schedule against the 48 hours

| Window | Tasks | Gate |
|---|---|---|
| Day 1 morning | T01-T06 | `make build` succeeds |
| Day 1 afternoon | T07-T11 | dbt tests pass, lineage screenshot captured |
| Day 1 evening | T12-T18 | **Day 1 gate: five CLI questions answered correctly** |
| Day 2 morning | T19-T24 | Flagship hybrid question works end to end |
| Day 2 afternoon | T25-T27 | Scoreboard generated, UI boots |
| Day 2 evening | T28-T30 | Cold clone verified, demo recorded |

## If you fall behind

Cut in this order. Never cut a P0.

1. T28 (guardrail hardening, P2)
2. T27 (Streamlit — fall back to the CLI plus screenshots)
3. T09 incremental config (make it a plain table)
4. T08 SCD-2 (degrade to a current-state dimension)
5. T23 (drop hybrid, answer with whichever engine the router picks)

Record every cut in `PROGRESS.md` with the reason. Under a stated 48-hour constraint, a documented descope decision reads as judgment, not as a gap.

## Common failure points

| Symptom | Likely cause |
|---|---|
| `dbt debug` cannot find the profile | `DBT_PROFILES_DIR` not set in the Makefile; T06 covers this |
| dbt cannot find the duckdb file | Relative path in `profiles.yml` resolves from the dbt dir, not the repo root |
| DuckDB "file is locked" | A read-only connection is still open. Only `ingest.py` writes; everything else must use `get_db()` |
| Retrieval picks the wrong table | Fix `catalog/semantic.yml` synonyms, not the prompt. This is the whole thesis of the project |
| Low execution accuracy | Same answer. Catalog first, prompt last |
| Embedding bill climbing | The T02 cache is not working. Check `.cache/embeddings.jsonl` |
