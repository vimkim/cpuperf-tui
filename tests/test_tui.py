"""Headless Textual TUI tests on offline snapshots."""

from __future__ import annotations

import json
from pathlib import Path

from textual.widgets import DataTable, OptionList, Static

from cpuperf_tui.models import HostSnapshot
from cpuperf_tui.tui import CpuPerfApp

FIXTURES = Path(__file__).parent / "fixtures"


def _load(name: str) -> HostSnapshot:
    return HostSnapshot.from_dict(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


async def test_tui_renders_layers_and_updates_plan_preview() -> None:
    snap = _load("rocky9_healthy.json")
    app = CpuPerfApp(snapshot=snap)
    async with app.run_test() as pilot:
        await pilot.pause()
        table = app.query_one("#status-table", DataTable)
        assert table.row_count == 5

        preview = app.query_one("#plan-preview", Static)
        assert "Already converged" in str(preview.content)

        # Move down to tuned:latency-performance, then down to tuned:balanced
        option_list = app.query_one("#mode-list", OptionList)
        option_list.focus()
        await pilot.press("down", "down")
        await pilot.pause()

        updated_text = str(preview.content)
        assert "tuned:balanced" in updated_text
        assert "Disable and stop force-cpu-performance.service" in updated_text

        await pilot.press("v")
        await pilot.press("r")
        await pilot.press("q")


async def test_tui_displays_diagnostics_for_conflict_fixture() -> None:
    snap = _load("rocky9_boot_guard_conflict.json")
    app = CpuPerfApp(snapshot=snap)
    async with app.run_test() as pilot:
        await pilot.pause()
        diag_box = app.query_one("#diagnostics-box", Static)
        assert "CONFLICT_BOOT_GUARD" in str(diag_box.content)
        await pilot.press("q")
