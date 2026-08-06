"""Generate the lineage documentation from the dbt manifest.

Run `make docs` first so `warehouse/target/manifest.json` is current, then run
this to refresh `docs/lineage.md`. The document is generated rather than
screenshotted so the lineage graph cannot drift out of date the way an image
would: rerun it after any model change and the diff shows what moved.
"""

from __future__ import annotations

import json
import pathlib
from collections import defaultdict

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
MANIFEST = REPO_ROOT / "warehouse" / "target" / "manifest.json"
OUTPUT = REPO_ROOT / "docs" / "lineage.md"

# The model the demo opens on. Its ancestry is rendered as a focused sub-graph.
FOCUS_MODEL = "mart_customer_health"


def load_manifest() -> dict:
    if not MANIFEST.exists():
        raise SystemExit(f"manifest not found at {MANIFEST}: run `make docs` first")
    return json.loads(MANIFEST.read_text())


def node_label(unique_id: str, manifest: dict) -> str:
    """Short display name for a manifest node id."""
    if unique_id.startswith("source."):
        return manifest["sources"][unique_id]["name"]
    return manifest["nodes"][unique_id]["name"]


def node_id(unique_id: str, manifest: dict) -> str:
    """Readable mermaid node id. Sources are prefixed to avoid colliding with models."""
    label = node_label(unique_id, manifest)
    return f"src_{label}" if unique_id.startswith("source.") else label


def ancestors(unique_id: str, manifest: dict) -> set[str]:
    """Every model and source `unique_id` upstream of the given node."""
    parent_map = manifest["parent_map"]
    seen: set[str] = set()
    stack = list(parent_map.get(unique_id, []))
    while stack:
        current = stack.pop()
        if current in seen or current.startswith("test."):
            continue
        seen.add(current)
        stack.extend(parent_map.get(current, []))
    return seen


def test_counts(manifest: dict) -> dict[str, int]:
    """Number of data tests attached to each model, by unique_id."""
    counts: dict[str, int] = defaultdict(int)
    for node in manifest["nodes"].values():
        if node["resource_type"] != "test":
            continue
        for parent in manifest["parent_map"].get(node["unique_id"], []):
            counts[parent] += 1
    return counts


def first_sentence(text: str) -> str:
    """The grain statement: every model description leads with it by convention."""
    collapsed = " ".join(text.split())
    head, _, _ = collapsed.partition(". ")
    return head.rstrip(".") + "." if head else ""


def mermaid_graph(manifest: dict) -> str:
    """Full project DAG, grouped into source, staging and mart layers."""
    models = {
        uid: node
        for uid, node in manifest["nodes"].items()
        if node["resource_type"] == "model"
    }
    sources = manifest["sources"]

    lines = ["graph LR"]

    lines.append("  subgraph raw[raw sources]")
    for uid, src in sorted(sources.items(), key=lambda kv: kv[1]["name"]):
        lines.append(f"    {node_id(uid, manifest)}([{src['name']}])")
    lines.append("  end")

    for layer, title in (("staging", "staging"), ("marts", "marts")):
        lines.append(f"  subgraph {layer}[{title}]")
        for uid, node in sorted(models.items(), key=lambda kv: kv[1]["name"]):
            if node["schema"].endswith(layer):
                lines.append(f"    {node_id(uid, manifest)}[{node['name']}]")
        lines.append("  end")

    for uid in sorted(models):
        for parent in sorted(manifest["parent_map"].get(uid, [])):
            if parent.startswith("test."):
                continue
            lines.append(f"  {node_id(parent, manifest)} --> {node_id(uid, manifest)}")

    return "\n".join(lines)


def focus_graph(manifest: dict) -> str:
    """The path from raw sources through staging to the focus model only."""
    models = {
        uid: node
        for uid, node in manifest["nodes"].items()
        if node["resource_type"] == "model"
    }
    target = next(
        uid for uid, node in models.items() if node["name"] == FOCUS_MODEL
    )
    in_scope = ancestors(target, manifest) | {target}

    lines = ["graph LR"]
    for uid in sorted(in_scope):
        label = node_label(uid, manifest)
        safe = node_id(uid, manifest)
        if uid.startswith("source."):
            lines.append(f"  {safe}([{label}])")
        elif uid == target:
            lines.append(f"  {safe}[{label}]:::focus")
        else:
            lines.append(f"  {safe}[{label}]")
    for uid in sorted(in_scope):
        for parent in sorted(manifest["parent_map"].get(uid, [])):
            if parent in in_scope:
                lines.append(
                    f"  {node_id(parent, manifest)} --> {node_id(uid, manifest)}"
                )
    lines.append("  classDef focus stroke-width:3px;")
    return "\n".join(lines)


def model_table(manifest: dict, layer: str) -> str:
    counts = test_counts(manifest)
    rows = [
        "| Model | Materialisation | Tests | Grain |",
        "| --- | --- | --- | --- |",
    ]
    models = sorted(
        (
            node
            for node in manifest["nodes"].values()
            if node["resource_type"] == "model" and node["schema"].endswith(layer)
        ),
        key=lambda n: n["name"],
    )
    for node in models:
        rows.append(
            "| `{name}` | {mat} | {tests} | {grain} |".format(
                name=node["name"],
                mat=node["config"]["materialized"],
                tests=counts.get(node["unique_id"], 0),
                grain=first_sentence(node.get("description", "")),
            )
        )
    return "\n".join(rows)


def render(manifest: dict) -> str:
    counts = test_counts(manifest)
    total_tests = sum(
        1 for n in manifest["nodes"].values() if n["resource_type"] == "test"
    )
    model_count = sum(
        1 for n in manifest["nodes"].values() if n["resource_type"] == "model"
    )
    source_count = len(manifest["sources"])
    untested = [
        n["name"]
        for n in manifest["nodes"].values()
        if n["resource_type"] == "model" and counts.get(n["unique_id"], 0) == 0
    ]
    coverage = (
        "Every model has at least one test."
        if not untested
        else "Models with no tests: " + ", ".join(sorted(untested)) + "."
    )

    return f"""# Warehouse lineage

Generated from `warehouse/target/manifest.json` by `scripts/generate_lineage_doc.py`.
Regenerate with `make docs && make lineage` after any model change; do not edit by hand.

{source_count} raw sources feed {model_count} models carrying {total_tests} data tests.
{coverage}

## The path to `{FOCUS_MODEL}`

This is the model business questions land on first. Everything below is upstream
of it, from the raw CSV landing tables through staging to the star schema.

```mermaid
{focus_graph(manifest)}
```

## Full project DAG

```mermaid
{mermaid_graph(manifest)}
```

## Layers

Raw CSVs land in `raw_*` tables untouched. Staging is where every planted defect
is handled: duplicate primary keys deduplicated, two date formats parsed into
one, non-positive amounts and orphan foreign keys flagged rather than dropped.
Marts are the only schema the agent is permitted to query.

### Staging

Views over the raw tables. One staging model per source, no joins between them,
so a failure here is always attributable to a single source.

{model_table(manifest, "staging")}

### Marts

{model_table(manifest, "marts")}

## Notes on the graph

- `dim_customer` is a type 2 slowly-changing dimension. The fact tables resolve
  `customer_sk` point-in-time against it, so a fact is attributed to the customer
  record in force on its own date rather than to the current record.
- `fct_usage_daily` is the only incremental model. It merges on a three-day
  lookback window, so a rerun updates recent days in place instead of rebuilding
  the table or duplicating rows.
- `mart_customer_health` depends on all four fact tables plus `dim_customer`. It
  is the widest node in the graph and the one most affected by an upstream change.
- Interactive lineage with column-level detail is available from the dbt docs
  site: run `make docs` then `cd warehouse && dbt docs serve`.
"""


def main() -> None:
    manifest = load_manifest()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(render(manifest))
    print(f"wrote {OUTPUT.relative_to(REPO_ROOT)}")


if __name__ == "__main__":
    main()
