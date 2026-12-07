#!/usr/bin/env bash
# The fast CI checks (jobs "Lint and type check" and "test" in .github/workflows/ci.yml).
set -euo pipefail
cd "$(dirname "$0")/.."

uv sync --frozen --quiet
uv run ruff check bot tests
uv run pyright bot
uv run pytest -q
