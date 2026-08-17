"""Render the README diagrams to PNG.

Three images, all generated rather than drawn by hand or screenshotted:

- `docs/img/architecture.png` - the system diagram from the layout declared below.
- `docs/img/dbt_lineage.png`  - the warehouse DAG, read out of the dbt manifest.
- `docs/img/answer_flow.png`  - a timeline of one real hybrid answer, from its trace.

The lineage image is generated for the reason T11 gave for generating `docs/lineage.md`
instead of screenshotting the dbt docs site: an image of a graph goes stale silently,
and nobody notices until a reviewer asks about a model that is not on it. Rerun this
after any model change and the diff shows what moved.

Pillow is the only drawing dependency. Mermaid would be the obvious tool, but rendering
it needs node and a headless browser, which is a large amount of toolchain to carry for
two pictures; `docs/architecture.md` keeps the mermaid source for anyone who wants it.

    make diagrams          # redraw all three from what is on disk
    python scripts/generate_diagrams.py --capture   # answer the flagship question first
"""

from __future__ import annotations

import argparse
import json
import pathlib

from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
MANIFEST = REPO_ROOT / "warehouse" / "target" / "manifest.json"
IMG_DIR = REPO_ROOT / "docs" / "img"

# Rendered at 2x and downsampled, which is the cheapest way to get antialiased text and
# edges out of Pillow. Every coordinate below is in final pixels.
SCALE = 2

INK = (24, 28, 35)
MUTED = (110, 118, 130)
EDGE = (150, 158, 170)
PAPER = (255, 255, 255)

# One colour per layer. Fills are pale so black text stays readable on them, which
# matters more than the palette looking lively: these are read, not admired.
PALETTE = {
    "source": ((242, 244, 247), (176, 184, 196)),
    "raw": ((237, 241, 248), (150, 168, 200)),
    "staging": ((233, 243, 238), (128, 176, 152)),
    "marts": ((228, 238, 250), (110, 150, 205)),
    "index": ((246, 240, 250), (170, 140, 195)),
    "engine": ((252, 243, 232), (208, 160, 100)),
    "guard": ((252, 234, 232), (200, 110, 100)),
    "ui": ((240, 240, 244), (150, 155, 168)),
}

FONT_PATHS = {
    "regular": "/System/Library/Fonts/Supplemental/Arial.ttf",
    "bold": "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "mono": "/System/Library/Fonts/Menlo.ttc",
}


def font(kind: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_PATHS[kind], size * SCALE)


class Canvas:
    """A thin drawing surface: boxes, arrows, labels, in final-pixel coordinates."""

    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height
        self.image = Image.new("RGB", (width * SCALE, height * SCALE), PAPER)
        self.draw = ImageDraw.Draw(self.image)

    def _s(self, box: tuple[float, ...]) -> tuple[float, ...]:
        return tuple(value * SCALE for value in box)

    def text(
        self,
        xy: tuple[float, float],
        label: str,
        size: int = 11,
        kind: str = "regular",
        fill: tuple[int, int, int] = INK,
        anchor: str = "la",
    ) -> None:
        self.draw.text(self._s(xy), label, font=font(kind, size), fill=fill, anchor=anchor)

    def box(
        self,
        rect: tuple[float, float, float, float],
        title: str,
        subtitle: str = "",
        style: str = "marts",
        title_size: int = 12,
    ) -> tuple[float, float, float, float]:
        fill, outline = PALETTE[style]
        left, top, right, bottom = rect
        self.draw.rounded_rectangle(
            self._s(rect), radius=6 * SCALE, fill=fill, outline=outline, width=SCALE
        )
        centre_x = (left + right) / 2
        if subtitle:
            self.text(
                (centre_x, top + (bottom - top) / 2 - 7), title, title_size, "bold", anchor="mm"
            )
            self.text(
                (centre_x, top + (bottom - top) / 2 + 8), subtitle, 9, "regular", MUTED, anchor="mm"
            )
        else:
            self.text((centre_x, (top + bottom) / 2), title, title_size, "bold", anchor="mm")
        return rect

    def band(self, rect: tuple[float, float, float, float], label: str) -> None:
        """A labelled background region grouping the boxes of one layer."""
        left, top, right, bottom = rect
        self.draw.rounded_rectangle(
            self._s(rect),
            radius=8 * SCALE,
            fill=(250, 250, 252),
            outline=(228, 230, 236),
            width=SCALE,
        )
        self.text((left + 10, top + 8), label.upper(), 9, "bold", MUTED)

    def arrow(
        self,
        start: tuple[float, float],
        end: tuple[float, float],
        label: str = "",
        dashed: bool = False,
    ) -> None:
        self._line(start, end, dashed)
        self._head(start, end)
        if label:
            mid = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
            self.text((mid[0], mid[1] - 9), label, 9, "regular", MUTED, anchor="mm")

    def _line(self, start: tuple[float, float], end: tuple[float, float], dashed: bool) -> None:
        if not dashed:
            self.draw.line(self._s((*start, *end)), fill=EDGE, width=SCALE)
            return
        length = max(abs(end[0] - start[0]), abs(end[1] - start[1]))
        steps = max(int(length / 6), 1)
        for step in range(steps):
            if step % 2:
                continue
            a = (
                start[0] + (end[0] - start[0]) * step / steps,
                start[1] + (end[1] - start[1]) * step / steps,
            )
            b = (
                start[0] + (end[0] - start[0]) * (step + 1) / steps,
                start[1] + (end[1] - start[1]) * (step + 1) / steps,
            )
            self.draw.line(self._s((*a, *b)), fill=EDGE, width=SCALE)

    def polyline(
        self,
        points: list[tuple[float, float]],
        label: str = "",
        dashed: bool = False,
    ) -> None:
        """An elbowed edge with one arrowhead at the end.

        Needed because a straight line between two boxes several columns apart passes
        through whatever sits between them, and an edge drawn over a box reads as an
        edge into that box. Skip-level edges are routed around instead.
        """
        for start, end in zip(points, points[1:], strict=False):
            self._line(start, end, dashed)
        self._head(points[-2], points[-1])
        if label:
            first, second = points[0], points[1]
            mid = ((first[0] + second[0]) / 2, (first[1] + second[1]) / 2)
            self.text((mid[0], mid[1] - 9), label, 9, "regular", MUTED, anchor="mm")

    def _head(self, start: tuple[float, float], end: tuple[float, float]) -> None:
        dx, dy = end[0] - start[0], end[1] - start[1]
        length = max((dx**2 + dy**2) ** 0.5, 0.001)
        ux, uy = dx / length, dy / length
        size = 5
        tip = end
        left = (end[0] - ux * size - uy * size * 0.55, end[1] - uy * size + ux * size * 0.55)
        right = (end[0] - ux * size + uy * size * 0.55, end[1] - uy * size - ux * size * 0.55)
        self.draw.polygon([self._s(tip), self._s(left), self._s(right)], fill=EDGE)

    def save(self, path: pathlib.Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.image.resize((self.width, self.height), Image.LANCZOS).save(path, "PNG")
        print(f"wrote {path.relative_to(REPO_ROOT)} ({self.width}x{self.height})")


# --- architecture -------------------------------------------------------------


def draw_architecture() -> None:
    """The system diagram: sources to marts, indexes, router, two engines, guard, UI."""
    canvas = Canvas(1180, 720)
    canvas.text((30, 26), "InsightLayer", 20, "bold")
    canvas.text(
        (30, 52),
        "A question reaches the warehouse only through the semantic catalog and the "
        "guard. Neither is optional.",
        11,
        "regular",
        MUTED,
    )

    # Row 1 - the data layer, left to right.
    canvas.band((30, 84, 1150, 196), "data layer  ·  dbt on duckdb")
    row_y, row_h = 116, 56
    boxes = [
        ((48, "8 CSV sources", "customers, invoices, usage, tickets", "source", 150)),
        ((222, "ingest.py", "idempotent, watermarked", "raw", 130)),
        ((376, "raw_*", "8 tables, defects intact", "raw", 130)),
        ((530, "staging", "8 models, typed and deduped", "staging", 160)),
        ((714, "marts", "4 dim, 4 fct, 1 mart", "marts", 150)),
        ((888, "mart_customer_health", "800 rows, churn score", "marts", 240)),
    ]
    for left, title, subtitle, style, width in boxes:
        canvas.box((left, row_y, left + width, row_y + row_h), title, subtitle, style)
    for left, width in [(48, 150), (222, 130), (376, 130), (530, 160), (714, 150)]:
        following = next(box[0] for box in boxes if box[0] > left)
        canvas.arrow((left + width, row_y + row_h / 2), (following - 4, row_y + row_h / 2))

    # Row 2 - what the AI layer indexes, fed from the two authored surfaces.
    canvas.band((30, 216, 560, 392), "semantic layer")
    canvas.box((48, 250, 258, 300), "catalog/semantic.yml", "9 tables, hand-authored", "index")
    canvas.box((48, 316, 258, 352), "catalog_index", "LanceDB, one row per table", "index", 11)
    canvas.arrow((153, 300), (153, 312))
    canvas.box((300, 250, 542, 300), "docs/corpus/*.md", "9 policy documents", "index")
    canvas.box((300, 316, 542, 352), "doc_index", "LanceDB, 87 header-aware chunks", "index", 11)
    canvas.arrow((421, 300), (421, 312))
    canvas.arrow((714, 200), (430, 246), "column names, types, grain", dashed=True)
    canvas.text(
        (48, 366),
        "Retrieval runs over these two indexes, never over the warehouse itself, which "
        "is what keeps the prompt small as the warehouse grows.",
        9,
        "regular",
        MUTED,
    )

    # Row 3 - the AI layer. Laid out as a stack so no edge crosses another: the router
    # fans out to the two engines and both feed the synthesizer directly below them.
    canvas.band((600, 216, 1150, 392), "ai layer")
    canvas.box((618, 244, 1132, 276), "router", "one call at temperature 0, four routes", "engine")
    canvas.box((618, 292, 866, 336), "nl2sql", "retrieve tables, generate, repair x3", "engine")
    canvas.box((884, 292, 1132, 336), "rag", "hybrid retrieval, cited answer", "engine")
    canvas.box((618, 352, 1132, 380), "synthesize", "", "engine", 11)
    canvas.arrow((742, 276), (742, 288))
    canvas.arrow((1008, 276), (1008, 288))
    canvas.arrow((742, 336), (742, 348))
    canvas.arrow((1008, 336), (1008, 348))
    # Drawn after the band so the band fill cannot paint over it.
    canvas.arrow((560, 260), (614, 260), dashed=True)

    # Row 4 - the guard sitting between generation and the database.
    canvas.band((30, 412, 1150, 548), "guardrails  ·  engine/guards.py")
    canvas.box((618, 440, 1132, 496), "", "", "guard")
    canvas.text((875, 458), "validate_sql", 13, "bold", anchor="mm")
    canvas.text(
        (875, 480),
        "sqlglot AST: single statement · SELECT-only · marts allowlist · "
        "no read_csv/duckdb_* · LIMIT <= MAX_ROWS",
        9,
        "regular",
        MUTED,
        anchor="mm",
    )
    canvas.box((618, 506, 866, 536), "EXPLAIN cost ceiling", "", "guard", 10)
    canvas.box((884, 506, 1132, 536), "mask PII after execution", "", "guard", 10)
    canvas.arrow((875, 380), (875, 436), "candidate SQL")
    canvas.arrow((614, 468), (526, 468), "only if it passes")
    canvas.box((300, 440, 520, 496), "warehouse.duckdb", "read_only=True", "marts")
    # The result set goes back to the engine that asked for it, routed up the empty
    # corridor between the semantic and AI bands rather than straight through either.
    canvas.polyline([(410, 436), (410, 400), (588, 400), (588, 320), (614, 314)], "rows")

    canvas.box((48, 440, 270, 496), "logs/audit.jsonl", "every question, route, SQL", "ui")
    canvas.arrow((300, 468), (276, 468))

    # Row 5 - the surfaces.
    canvas.band((30, 568, 1150, 700), "surfaces")
    canvas.box((48, 596, 320, 648), "Streamlit app", "answer, SQL, tables, chunks, timings", "ui")
    canvas.box((350, 596, 590, 648), "scripts/ask.py", "CLI, --json, --explain", "ui")
    canvas.box((620, 596, 900, 648), "evals/run_eval.py", "30 golden questions", "ui")
    canvas.box((930, 596, 1132, 648), "make check", "415 tests, ruff", "ui")
    for x in (184, 470, 760):
        canvas.arrow((x, 592), (x, 552), dashed=True)
    canvas.text(
        (48, 668),
        "Every surface calls engine/agent.py ask() and nothing else, so no caller can "
        "reimplement the flow and drift from it.",
        10,
        "regular",
        MUTED,
    )

    canvas.save(IMG_DIR / "architecture.png")


# --- dbt lineage --------------------------------------------------------------


def load_manifest() -> dict:
    if not MANIFEST.exists():
        raise SystemExit(f"manifest not found at {MANIFEST}: run `make docs` first")
    return json.loads(MANIFEST.read_text())


def draw_lineage() -> None:
    """The warehouse DAG, laid out in four columns by the layer each node belongs to."""
    manifest = load_manifest()
    models = {
        key: node for key, node in manifest["nodes"].items() if node["resource_type"] == "model"
    }
    tests: dict[str, int] = {}
    for node in manifest["nodes"].values():
        if node["resource_type"] == "test":
            for parent in manifest["parent_map"][node["unique_id"]]:
                tests[parent] = tests.get(parent, 0) + 1

    sources = sorted(node["name"] for node in manifest["sources"].values())
    staging = sorted(node["name"] for node in models.values() if node["schema"] == "staging")
    marts = [node for node in models.values() if node["schema"] == "marts"]
    dims = sorted(node["name"] for node in marts if node["name"].startswith("dim_"))
    facts = sorted(node["name"] for node in marts if node["name"].startswith("fct_"))
    final = sorted(node["name"] for node in marts if node["name"].startswith("mart_"))

    canvas = Canvas(1180, 560)
    canvas.text((30, 26), "Warehouse lineage", 20, "bold")
    canvas.text(
        (30, 52),
        f"{len(sources)} sources, {len(staging)} staging models, {len(marts)} marts. "
        "Generated from warehouse/target/manifest.json, so it cannot drift.",
        11,
        "regular",
        MUTED,
    )

    columns = [
        (48, 190, "sources", "source", [(name, "") for name in sources]),
        (268, 200, "staging", "staging", [(name, "") for name in staging]),
        (508, 200, "marts · dimensions", "marts", [(name, "") for name in dims]),
        (748, 200, "marts · facts", "marts", [(name, "") for name in facts]),
        (988, 164, "marts · consumption", "marts", [(name, "") for name in final]),
    ]

    # Geometry first, edges second, boxes last. The draw order is the layout: a
    # skip-level edge from stg_invoices to fct_invoice has to cross the dimensions
    # column, and drawing it before the boxes means it passes behind them instead of
    # across them. Routing every such edge around the columns instead was tried first
    # and produced six full-height risers that read as table rules, not as edges.
    placed: dict[str, tuple[float, float, float, float]] = {}
    column_of: dict[str, int] = {}
    for index, (left, width, _heading, _style, entries) in enumerate(columns):
        top = 112
        for name, _ in entries:
            placed[name] = (left, top, left + width, top + 34)
            column_of[name] = index
            top += 46

    for key, node in sorted(models.items(), key=lambda item: item[1]["name"]):
        target = placed.get(node["name"])
        if target is None:
            continue
        for parent in sorted(manifest["parent_map"][key]):
            origin = placed.get(_label(parent, manifest))
            if origin is None:
                continue
            start = (origin[2], (origin[1] + origin[3]) / 2)
            if origin[0] < target[0]:
                canvas.arrow(start, (target[0] - 3, (target[1] + target[3]) / 2))
            else:
                # Same column: fct_invoice feeds fct_payment. Looped around the right
                # side and arriving at the target's right edge, so it cannot be read as
                # one more incoming left-edge edge.
                side = origin[2] + 18
                end = (target[2] + 3, (target[1] + target[3]) / 2)
                canvas.polyline([start, (side, start[1]), (side, end[1]), end])

    for left, _width, heading, style, entries in columns:
        canvas.text((left, 92), heading.upper(), 9, "bold", MUTED)
        for name, _ in entries:
            rect = placed[name]
            count = tests.get(_unique_id(name, manifest), 0)
            canvas.box(rect, name, f"{count} tests" if count else "", style, 10)

    canvas.text(
        (48, 506),
        "dim_customer is SCD-2, so its unique test is on customer_sk, not customer_id. "
        "fct_usage_daily is incremental with a merge strategy.",
        10,
        "regular",
        MUTED,
    )
    canvas.text(
        (48, 526),
        "dim_date is generated, not sourced, which is why it has no upstream edge. "
        "An edge that disappears behind a box passes behind it; it does not touch it.",
        10,
        "regular",
        MUTED,
    )
    canvas.save(IMG_DIR / "dbt_lineage.png")


def _label(unique_id: str, manifest: dict) -> str:
    if unique_id.startswith("source."):
        return manifest["sources"][unique_id]["name"]
    if unique_id in manifest["nodes"]:
        return manifest["nodes"][unique_id]["name"]
    return ""


def _unique_id(name: str, manifest: dict) -> str:
    for key, node in manifest["nodes"].items():
        if node.get("name") == name:
            return key
    return ""


# --- answer flow ---------------------------------------------------------------

FLAGSHIP = "Which enterprise customers are at high churn risk and what should I do?"
TRACE_PATH = REPO_ROOT / "docs" / "answer_flow.json"

# Which lane each trace step belongs to. The two engines run concurrently, so the
# picture is a timeline rather than a flowchart: what it is there to show is that the
# document half finishes inside the warehouse half's wait, which no flowchart says.
_SQL_LANE = ("retrieve_tables", "generate_sql", "validate_sql", "execute_sql", "repair", "explain")
_DOC_LANE = ("retrieve_chunks", "injection", "answer_docs")


def capture_answer_flow() -> dict:
    """Run the flagship question for real and save its trace. One model call per step.

    Saved to disk so the diagram can be redrawn without paying for the run again, and so
    what the image reports is a specific measured answer rather than a plausible one.
    """
    import time

    from engine import agent

    started = time.perf_counter()
    answer = agent.ask(FLAGSHIP)
    record = {
        "question": FLAGSHIP,
        "captured_wall_ms": int((time.perf_counter() - started) * 1000),
        "route": answer.route.kind,
        "route_reason": answer.route.reason,
        "latency_ms": answer.latency_ms,
        "sql": answer.sql_answer.sql if answer.sql_answer else None,
        "rows": len(answer.sql_answer.rows) if answer.sql_answer else 0,
        "attempts": answer.sql_answer.attempts if answer.sql_answer else 0,
        "citations": [
            f"{citation.doc} § {citation.section}"
            for citation in (answer.doc_answer.citations if answer.doc_answer else [])
        ],
        "answer_chars": len(answer.answer),
        "trace": [
            {"step": step["step"], "ms": step["ms"], "detail": step["detail"]}
            for step in answer.trace
        ],
    }
    TRACE_PATH.write_text(json.dumps(record, indent=2), encoding="utf-8")
    print(f"captured {TRACE_PATH.relative_to(REPO_ROOT)} ({record['latency_ms']} ms)")
    return record


def draw_answer_flow() -> None:
    """A timeline of one real hybrid answer, laid out from its measured step durations.

    Start offsets are reconstructed rather than recorded: the trace carries a duration
    per step, and the concurrency model says the two engines start together once routing
    is done and the synthesizer starts when the slower of them finishes. The `parallel`
    step's own wall-clock measurement is printed alongside so the reconstruction can be
    checked against what the agent actually timed.
    """
    if not TRACE_PATH.exists():
        print(f"skipping answer flow: no {TRACE_PATH.relative_to(REPO_ROOT)} (run --capture)")
        return

    record = json.loads(TRACE_PATH.read_text(encoding="utf-8"))
    steps = {step["step"]: step for step in record["trace"]}
    route_ms = steps.get("route", {}).get("ms", 0)
    synth_ms = steps.get("synthesize", {}).get("ms", 0)

    sql_steps = [(name, steps[name]["ms"]) for name in _SQL_LANE if name in steps]
    doc_steps = [(name, steps[name]["ms"]) for name in _DOC_LANE if name in steps]
    sql_total = sum(ms for _, ms in sql_steps)
    doc_total = sum(ms for _, ms in doc_steps)
    total = route_ms + max(sql_total, doc_total) + synth_ms

    canvas = Canvas(1180, 470)
    canvas.text((30, 26), "One hybrid answer, measured", 20, "bold")
    canvas.text(
        (30, 52),
        f'"{record["question"]}"  ·  routed {record["route"]}  ·  '
        f"{record['rows']} rows in {record['attempts']} attempt(s)  ·  "
        f"{len(record['citations'])} citation(s)  ·  {record['latency_ms'] / 1000:.0f}s end to end",
        11,
        "regular",
        MUTED,
    )

    left, right = 150, 1140
    span = right - left
    scale = span / max(total, 1)

    def bar(row_y: float, offset_ms: float, width_ms: float, label: str, style: str) -> None:
        x0 = left + offset_ms * scale
        x1 = x0 + max(width_ms * scale, 3)
        canvas.box((x0, row_y, x1, row_y + 30), "", "", style)
        seconds = f"{width_ms / 1000:.1f}s"
        if x1 - x0 > 70:
            canvas.text(((x0 + x1) / 2, row_y + 15), f"{label}  {seconds}", 9, "bold", anchor="mm")
        else:
            canvas.text(
                (x1 + 6, row_y + 15), f"{label} {seconds}", 9, "regular", MUTED, anchor="lm"
            )

    rows = [
        (110, "router", [("route", route_ms)], 0, "engine"),
        (170, "warehouse", sql_steps, route_ms, "marts"),
        (230, "documents", doc_steps, route_ms, "index"),
        (
            290,
            "synthesis",
            [("synthesize", synth_ms)],
            route_ms + max(sql_total, doc_total),
            "engine",
        ),
    ]
    for row_y, lane, entries, start_ms, style in rows:
        canvas.text((30, row_y + 15), lane, 11, "bold", anchor="lm")
        offset = start_ms
        for name, ms in entries:
            bar(row_y, offset, ms, name, style)
            offset += ms

    # The concurrency claim, drawn rather than asserted.
    concurrent_x = left + route_ms * scale
    concurrent_end = left + (route_ms + max(sql_total, doc_total)) * scale
    canvas.draw.line(
        canvas._s((concurrent_x, 96, concurrent_x, 330)), fill=(210, 214, 222), width=SCALE
    )
    canvas.draw.line(
        canvas._s((concurrent_end, 96, concurrent_end, 330)), fill=(210, 214, 222), width=SCALE
    )
    canvas.text(
        ((concurrent_x + concurrent_end) / 2, 348),
        f"both engines run inside this window: {max(sql_total, doc_total) / 1000:.0f}s of wall "
        f"clock against {(sql_total + doc_total) / 1000:.0f}s of work",
        10,
        "regular",
        MUTED,
        anchor="mm",
    )

    # The reconstruction is checkable, so it is checked here rather than trusted: the
    # concurrent window derived from the per-step durations against the wall clock the
    # agent's own parallel step measured. If those two ever diverge, the picture is
    # wrong and this line says so.
    measured = steps.get("parallel", {}).get("ms")
    agreement = (
        f"reconstructed window {max(sql_total, doc_total) / 1000:.1f}s against the agent's own "
        f"measurement of {measured / 1000:.1f}s"
        if measured
        else "no independent parallel measurement in this trace"
    )
    canvas.text(
        (30, 388),
        f"Start offsets are reconstructed from the measured per-step durations: {agreement}.",
        9,
        "regular",
        MUTED,
    )

    # The bars that are too thin to label are the whole point of the picture, so they
    # are named in text instead of being lost against the axis.
    thin = [(name, ms) for name, ms in sql_steps + doc_steps if ms * scale < 70]
    if thin:
        canvas.text(
            (30, 410),
            "Too thin to draw: "
            + ", ".join(f"{name} {ms / 1000:.2f}s" for name, ms in thin)
            + ". The cost of this system is inference, not the database.",
            9,
            "regular",
            MUTED,
        )
    if record.get("citations"):
        canvas.text(
            (30, 432),
            "Cited: " + "; ".join(record["citations"][:3]),
            9,
            "regular",
            MUTED,
        )
    canvas.save(IMG_DIR / "answer_flow.png")


def main() -> int:
    parser = argparse.ArgumentParser(description="Render the README diagrams.")
    parser.add_argument(
        "--capture",
        action="store_true",
        help="Answer the flagship question for real first, refreshing docs/answer_flow.json.",
    )
    args = parser.parse_args()

    if args.capture:
        capture_answer_flow()

    draw_architecture()
    draw_lineage()
    draw_answer_flow()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
