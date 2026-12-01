.PHONY: sync lint typecheck boundaries hygiene drift test verify-studies check demo

sync:
	uv sync --frozen

lint:
	uv run ruff check .
	uv run ruff format --check .

typecheck:
	uv run mypy src tests tools

boundaries:
	uv run python tools/check_boundaries.py

hygiene:
	uv run python tools/scan_hygiene.py --git-history

drift:
	uv run python tools/check_readme_drift.py

test:
	uv run pytest

verify-studies:
	uv run harness-bench verify-studies

check: lint typecheck boundaries hygiene test verify-studies drift

demo:
	uv run harness-bench demo --output-dir .runs/demo
