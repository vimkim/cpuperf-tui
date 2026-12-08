# Agent Guidance

- Use `just check` (`uv lock --check`, `ruff check`, `mypy`, `pytest`) after changes.
- Keep `src/cpuperf_tui/core.py` pure (no `print`, no `sys.exit`, no direct OS calls outside `SystemPort`).
- Keep `justfile` recipes thin (`<= 3` lines) with zero required arguments so `just --choose` works cleanly, and never expose a zero-argument `apply` recipe in `just --choose`.
- Never run `cpuperf apply` against a live host during automated tests; test mutations exclusively with fake in-memory `SystemPort` implementations.
