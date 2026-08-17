.DEFAULT_GOAL := help
.PHONY: help install seed ingest build docs lineage diagrams index ask eval app check all

VENV := .venv
BIN := $(VENV)/bin

# Keep dbt out of ~/.dbt/ : the profile lives next to the project.
export DBT_PROFILES_DIR := $(CURDIR)/warehouse

help:  ## Show this target list
	@echo "InsightLayer targets:"
	@grep -E '^[a-z][a-zA-Z_-]*:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  %-10s %s\n", $$1, $$2}'

install:  ## Install dependencies into .venv (uv if available, else stdlib venv)
	@if command -v uv >/dev/null 2>&1; then \
		echo "using uv"; \
		uv venv --python 3.11 --allow-existing $(VENV) && uv pip install --python $(BIN)/python -e .; \
	else \
		echo "using python venv"; \
		python3 -m venv $(VENV) && $(BIN)/pip install --upgrade pip && $(BIN)/pip install -e .; \
	fi

seed:  ## Generate raw CSVs into data/raw/
	$(BIN)/python scripts/generate_sources.py

ingest:  ## Load raw CSVs into DuckDB raw_* tables
	$(BIN)/python scripts/ingest.py

build:  ## dbt run && dbt test
	cd warehouse && $(CURDIR)/$(BIN)/dbt run && $(CURDIR)/$(BIN)/dbt test

docs:  ## dbt docs generate, then regenerate docs/lineage.md from the manifest
	cd warehouse && $(CURDIR)/$(BIN)/dbt docs generate
	$(BIN)/python scripts/generate_lineage_doc.py

lineage:  ## Regenerate docs/lineage.md from the existing manifest
	$(BIN)/python scripts/generate_lineage_doc.py

diagrams:  ## Regenerate the README diagrams into docs/img/
	$(BIN)/python scripts/generate_diagrams.py

index:  ## Build catalog and doc vector indexes
	$(BIN)/python -m engine.catalog
	$(BIN)/python -m engine.rag

ask:  ## Ask a single question via CLI: make ask Q="..."
	@test -n "$(Q)" || { echo 'usage: make ask Q="your question"'; exit 2; }
	$(BIN)/python scripts/ask.py "$(Q)" $(ASK_FLAGS)

eval:  ## Run the golden set into evals/scoreboard.md: make eval [EVAL_FLAGS="--only docs"]
	$(BIN)/python evals/run_eval.py $(EVAL_FLAGS)

app:  ## Launch the Streamlit UI
	$(BIN)/streamlit run app/streamlit_app.py

check:  ## Lint and test
	$(BIN)/ruff check .
	$(BIN)/pytest -q || [ $$? -eq 5 ]

all: seed ingest build index  ## Full pipeline: seed -> ingest -> build -> index
