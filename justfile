ARCHIFY := env("ARCHIFY", home_directory() / ".agents/skills/archify")
fixture := env("FIXTURE", "tests/fixtures/rocky9_ppd_hijack.json")

[private]
default:
    @just --list

# Sync locked Python dependencies into .venv
[group('setup')]
sync:
    uv sync --locked

# Install or refresh user-level cpuperf-tui and cpuperf commands
[group('setup')]
install:
    uv tool install --reinstall .
    @"$(uv tool dir --bin)/cpuperf-tui" --version

# Launch interactive Textual CPU policy dashboard
[group('inspect')]
tui *args:
    uv run --locked cpuperf-tui tui {{args}}

# Launch interactive TUI against a saved offline fixture
[group('inspect')]
tui-offline path=fixture:
    uv run --locked cpuperf-tui tui --offline {{path}}

# Inspect 5-layer CPU policy state on this host
[group('inspect')]
status *args:
    uv run --locked cpuperf-tui status {{args}}

# Inspect a saved offline fixture snapshot (default: rocky9_ppd_hijack)
[group('inspect')]
status-offline path=fixture:
    uv run --locked cpuperf-tui status --offline {{path}}

# Preview remediation steps for a target mode (default: server-performance)
[group('inspect')]
plan *args:
    uv run --locked cpuperf-tui plan {{args}}

# Verify host CPU policy matches expected mode (default: server-performance)
[group('inspect')]
verify *args:
    uv run --locked cpuperf-tui verify {{args}}

# Collect full 5-layer JSON snapshot
[group('inspect')]
collect *args:
    uv run --locked cpuperf-tui collect {{args}}

# Verify lockfile, lint, types, and tests
[group('quality')]
check:
    uv lock --check
    uv run --locked ruff check src tests && uv run --locked mypy
    uv run --locked pytest

# Run unit, CLI, and TUI tests
[group('quality')]
test *args:
    uv run --locked pytest {{args}}

# Run ruff lint checks
[group('quality')]
lint:
    uv run --locked ruff check src tests

# Format Python source and tests with ruff
[group('quality')]
fmt:
    uv run --locked ruff format src tests

# Run strict mypy type checking
[group('quality')]
typecheck:
    uv run --locked mypy

# Build source distribution and wheel into dist/
[group('build')]
build:
    uv build

# Regenerate README Archify light and dark SVGs
[group('build')]
readme-diagrams:
    ARCHIFY="{{ARCHIFY}}" bash scripts/render-readme-diagrams.sh

# Remove local test, lint, and build caches
[group('build')]
clean:
    rm -rf .pytest_cache .mypy_cache .ruff_cache dist
