"""Textual TUI dashboard for 5-layer CPU frequency policy management."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Footer, Header, OptionList, Static
from textual.widgets.option_list import Option

from .core import (
    TUNED_PPD_CONF_PATH,
    apply_plan,
    build_plan,
    diagnose,
    guess_current_mode,
    observe,
    parse_mode,
    verify_snapshot,
)
from .models import HostSnapshot, PolicyPlan
from .ports import LiveLinuxPort, SnapshotReadOnlyPort, SystemPort

TARGET_MODES: tuple[tuple[str, str], ...] = (
    ("server-performance", "server-performance (TuneD + mask ppd + boot guard)"),
    ("tuned:latency-performance", "tuned:latency-performance (low latency)"),
    ("tuned:balanced", "tuned:balanced (schedutil, disables boot guard)"),
    ("tuned:powersave", "tuned:powersave (power save, disables boot guard)"),
    ("cpupower:performance", "cpupower:performance (disable TuneD & boot guard)"),
    ("cpupower:schedutil", "cpupower:schedutil (disable TuneD & boot guard)"),
    ("desktop-ppd", "desktop-ppd (unmask tuned-ppd, remove boot guard)"),
)


class ConfirmApplyModal(ModalScreen[bool]):
    """Modal confirmation showing exact plan steps before applying changes."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("n", "cancel", "Cancel"),
        Binding("y", "confirm", "Apply"),
    ]

    def __init__(self, plan: PolicyPlan) -> None:
        super().__init__()
        self.plan = plan

    def compose(self) -> ComposeResult:
        lines = [
            f"Apply target mode: {self.plan.mode.raw}",
            f"Backup directory : {self.plan.backup_dir}",
            "",
        ]
        if self.plan.noop:
            lines.append("Already converged. No changes needed.")
        else:
            lines.append(f"Steps ({len(self.plan.steps)}):")
            for idx, step in enumerate(self.plan.steps, start=1):
                lines.append(f"  {idx}. [{step.kind}] {step.description}")
        yield Vertical(
            Static("\n".join(lines), id="confirm-body"),
            Horizontal(
                Button("Apply", variant="primary", id="btn-apply"),
                Button("Cancel", variant="default", id="btn-cancel"),
                id="confirm-buttons",
            ),
            id="confirm-dialog",
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "btn-apply")

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


class CpuPerfApp(App[None]):
    """Interactive Textual dashboard for inspecting and changing CPU frequency policy."""

    TITLE = "cpuperf-tui"
    CSS = """
    Screen {
        layout: vertical;
    }
    #summary-bar {
        height: auto;
        padding: 0 1;
        background: $panel;
        border-bottom: solid $accent;
    }
    #main-columns {
        height: 1fr;
    }
    #left-pane {
        width: 1fr;
        padding: 0 1;
        border-right: solid $surface-lighten-1;
    }
    #right-pane {
        width: 1fr;
        padding: 0 1;
    }
    .section-title {
        text-style: bold;
        margin-top: 1;
        color: $accent;
    }
    #status-table {
        height: auto;
        max-height: 11;
    }
    #diagnostics-box {
        height: 1fr;
        overflow-y: auto;
        border: solid $surface-lighten-1;
        padding: 0 1;
    }
    #mode-list {
        height: auto;
        max-height: 11;
    }
    #plan-preview {
        height: 1fr;
        overflow-y: auto;
        border: solid $surface-lighten-1;
        padding: 0 1;
    }
    ConfirmApplyModal {
        align: center middle;
    }
    #confirm-dialog {
        width: 78;
        max-width: 90%;
        height: auto;
        max-height: 85%;
        background: $surface;
        border: thick $accent;
        padding: 1 2;
    }
    #confirm-buttons {
        height: auto;
        margin-top: 1;
        align-horizontal: right;
    }
    #confirm-buttons Button {
        margin-left: 1;
    }
    """

    BINDINGS = [
        Binding("r", "refresh", "Refresh"),
        Binding("a", "apply_selected", "Apply"),
        Binding("v", "verify_selected", "Verify"),
        Binding("c", "collect_snapshot", "Collect"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(
        self,
        *,
        snapshot: HostSnapshot | None = None,
        port: SystemPort | None = None,
        offline_path: Path | None = None,
    ) -> None:
        super().__init__()
        self._offline_path = offline_path
        if snapshot is not None:
            self._port: SystemPort = port or SnapshotReadOnlyPort(snapshot)
            self._snapshot: HostSnapshot = snapshot
        else:
            live_port = port or LiveLinuxPort(interactive=True)
            self._port = live_port
            self._snapshot = observe(live_port)
        self._selected_mode_raw: str = TARGET_MODES[0][0]
        self._current_plan: PolicyPlan = build_plan(
            self._snapshot, parse_mode(self._selected_mode_raw)
        )

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        yield Static("", id="summary-bar")
        with Horizontal(id="main-columns"):
            with Vertical(id="left-pane"):
                yield Static("5-Layer Status", classes="section-title")
                yield DataTable(id="status-table", cursor_type="row")
                yield Static("Diagnostics", classes="section-title")
                yield Static("", id="diagnostics-box")
            with Vertical(id="right-pane"):
                yield Static("Target Mode", classes="section-title")
                yield OptionList(
                    *[Option(label, id=mode_id) for mode_id, label in TARGET_MODES],
                    id="mode-list",
                )
                yield Static("Live Plan Preview", classes="section-title")
                yield Static("", id="plan-preview")
        yield Footer()

    def on_mount(self) -> None:
        table = self.query_one("#status-table", DataTable)
        table.add_columns("Layer", "State", "Detail")
        mode_list = self.query_one("#mode-list", OptionList)
        mode_list.highlighted = 0
        self._render_all()

    def _render_all(self) -> None:
        snap = self._snapshot
        diags = diagnose(snap)
        mode_guess = guess_current_mode(snap)
        govs = ", ".join(snap.cpufreq.unique_governors) or "none"

        has_err = any(d.severity == "error" for d in diags)
        has_warn = any(d.severity == "warning" for d in diags)
        badge = "ERROR" if has_err else ("WARN" if has_warn else "OK")
        freq_txt = "n/a"
        if (
            snap.cpufreq.freq_khz_min is not None
            and snap.cpufreq.freq_khz_avg is not None
            and snap.cpufreq.freq_khz_max is not None
        ):
            freq_txt = (
                f"{snap.cpufreq.freq_khz_min / 1000:.0f}-"
                f"{snap.cpufreq.freq_khz_max / 1000:.0f} MHz "
                f"(avg {snap.cpufreq.freq_khz_avg / 1000:.0f})"
            )

        summary = (
            f"Host: {snap.hostname} | {snap.os_pretty} | "
            f"Driver: {snap.cpufreq.driver or 'unknown'} | "
            f"Gov: {govs} ({len(snap.cpufreq.governors_by_cpu)} CPUs, {freq_txt}) | "
            f"Mode: {mode_guess} | [{badge}]"
        )
        if snap.source == "fixture":
            summary += " [OFFLINE FIXTURE]"
        self.query_one("#summary-bar", Static).update(summary)

        table = self.query_one("#status-table", DataTable)
        table.clear(columns=False)
        table.add_row(
            "1. tuned.service (SSOT)",
            f"{snap.tuned.service.enabled_state}/{snap.tuned.service.active_state}",
            f"profile={snap.tuned.active_profile or 'none'} verify={snap.tuned.verify_ok}",
        )
        table.add_row(
            "2. force-cpu-performance",
            f"{snap.boot_guard.service.enabled_state}/{snap.boot_guard.service.active_state}",
            f"unit={snap.boot_guard.unit_exists} script={snap.boot_guard.script_exists}",
        )
        table.add_row(
            "3. tuned-ppd.service",
            f"{snap.ppd.service.enabled_state}/{snap.ppd.service.active_state}",
            f"base={snap.ppd.base_profile or 'n/a'} conf={snap.ppd.conf_default or 'n/a'}",
        )
        table.add_row(
            "4. cpupower.service",
            f"{snap.cpupower.service.enabled_state}/{snap.cpupower.service.active_state}",
            f"opts={snap.cpupower.sysconfig_start_opts or 'none'}",
        )
        table.add_row(
            "5. kernel sysfs",
            govs,
            f"epp={list(snap.cpufreq.epp_values)} min_pct={snap.cpufreq.min_perf_pct}",
        )

        if diags:
            diag_lines = [
                f"[{d.severity.upper()}] {d.code}: {d.message}\n  Fix: {d.fix}" for d in diags
            ]
            diag_text = "\n".join(diag_lines)
        else:
            diag_text = "OK: No conflicts or drift detected across all 5 layers."
        self.query_one("#diagnostics-box", Static).update(diag_text)

        self._update_plan_preview()

    def _update_plan_preview(self) -> None:
        target = parse_mode(self._selected_mode_raw)
        existing_conf = self._port.read_text(TUNED_PPD_CONF_PATH)
        plan = build_plan(self._snapshot, target, existing_ppd_conf=existing_conf)
        self._current_plan = plan
        lines = [
            f"Target : {plan.mode.raw}",
            f"Current: {plan.current_mode_guess}",
            "",
        ]
        if plan.warnings:
            for w in plan.warnings:
                lines.append(f"WARNING: {w}")
            lines.append("")
        if plan.noop:
            lines.append("Already converged (no changes needed).")
        else:
            lines.append(f"Planned steps ({len(plan.steps)}):")
            for idx, step in enumerate(plan.steps, start=1):
                lines.append(f"  {idx}. [{step.kind}] {step.description}")
        self.query_one("#plan-preview", Static).update("\n".join(lines))

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option_id:
            self._selected_mode_raw = event.option_id
            self._update_plan_preview()

    def action_refresh(self) -> None:
        if self._snapshot.source == "fixture":
            self.notify("Offline fixture mode: snapshot is static.", severity="information")
            self._render_all()
            return
        self._snapshot = observe(self._port)
        self._render_all()
        self.notify("Refreshed live CPU policy state.")

    def action_verify_selected(self) -> None:
        target = parse_mode(self._selected_mode_raw)
        ok, issues = verify_snapshot(self._snapshot, target)
        if ok:
            self.notify(f"Verified: host matches {target.raw}.", severity="information")
        else:
            codes = ", ".join(i.code for i in issues)
            self.notify(f"Drift/conflict for {target.raw}: {codes}", severity="warning")

    def action_collect_snapshot(self) -> None:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        out_path = Path(f"collected-{ts}.json")
        out_path.write_text(json.dumps(self._snapshot.to_dict(), indent=2) + "\n", encoding="utf-8")
        self.notify(f"Saved snapshot to {out_path}")

    def action_apply_selected(self) -> None:
        if self._snapshot.source == "fixture":
            self.notify("Apply is disabled in offline fixture mode.", severity="warning")
            return
        self._update_plan_preview()
        plan = self._current_plan
        if plan.noop:
            self.notify(f"Already converged to {plan.mode.raw}.", severity="information")
            return
        self.push_screen(ConfirmApplyModal(plan), self._handle_apply_confirm)

    def _handle_apply_confirm(self, confirmed: bool | None) -> None:
        if not confirmed:
            self.notify("Apply cancelled.")
            return
        plan = self._current_plan
        if not self._port.is_root() and isinstance(self._port, LiveLinuxPort):
            with self.suspend():
                result = apply_plan(self._port, plan)
        else:
            result = apply_plan(self._port, plan)
        if result.after_snapshot is not None:
            self._snapshot = result.after_snapshot
        self._render_all()
        if result.ok:
            self.notify(f"Applied {plan.mode.raw} successfully.")
        else:
            self.notify(
                f"Apply failed at {result.failed_step}: {result.error_message}",
                severity="error",
            )
