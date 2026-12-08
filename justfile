ARCHIFY := env("ARCHIFY", home_directory() / ".agents/skills/archify")

[private]
default:
    @just --list

# Sync locked Python dependencies into .venv
sync:
    uv sync --locked

# Install or refresh user-level cpuperf-tui and cpuperf commands
install:
    uv tool install --reinstall .
    @"$(uv tool dir --bin)/cpuperf-tui" --version

# Launch interactive Textual CPU policy dashboard
tui *args:
    uv run --locked cpuperf-tui tui {{args}}

# Inspect 5-layer CPU policy state on this host
status *args:
    uv run --locked cpuperf-tui status {{args}}

# Preview remediation steps for a target mode (default: server-performance)
plan *args:
    uv run --locked cpuperf-tui plan {{args}}

# Verify host CPU policy matches expected mode (default: server-performance)
verify *args:
    uv run --locked cpuperf-tui verify {{args}}

# Collect full 5-layer JSON snapshot
collect *args:
    uv run --locked cpuperf-tui collect {{args}}

# Run unit, CLI, and TUI tests
test:
    uv run --locked pytest

# Run ruff lint checks
lint:
    uv run --locked ruff check src tests

# Run strict mypy type checking
typecheck:
    uv run --locked mypy

# Verify lockfile, lint, types, and tests
check:
    uv lock --check
    uv run --locked ruff check src tests && uv run --locked mypy
    uv run --locked pytest

# Remove local test, lint, and build caches
clean:
    rm -rf .pytest_cache .mypy_cache .ruff_cache dist

# Regenerate README Archify light and dark SVGs
readme-diagrams:
    ARCHIFY="{{ARCHIFY}}" bash scripts/render-readme-diagrams.sh
