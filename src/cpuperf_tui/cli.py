"""Unix-composable CLI entry point and formatters for cpuperf-tui."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, NoReturn, TextIO

from . import SCHEMA_VERSION, __version__
from .core import (
    TUNED_PPD_CONF_PATH,
    DomainError,
    apply_plan,
    build_plan,
    diagnose,
    diff_snapshots,
    guess_current_mode,
    observe,
    parse_mode,
    verify_snapshot,
)
from .models import ApplyResult, Diagnostic, HostSnapshot, PolicyPlan, SnapshotDiff
from .ports import LiveLinuxPort, SnapshotReadOnlyPort, SystemPort

OutputFormat = Literal["human", "plain", "json"]


@dataclass(frozen=True)
class OutputMode:
    """Resolved output format and color settings."""

    fmt: OutputFormat
    color: bool


class CliUsageError(DomainError):
    """Invalid CLI flags or arguments (exit code 2)."""

    def __init__(self, message: str, *, fix: str = "Run `cpuperf --help` for usage.") -> None:
        super().__init__("INVALID_USAGE", message, fix=fix, exit_code=2)


class _StrictParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise CliUsageError(message)


def resolve_output_mode(
    *,
    json_flag: bool,
    plain_flag: bool,
    no_color_flag: bool,
    stdout_is_tty: bool,
) -> OutputMode:
    """Resolve output format and ANSI color support once at entry."""
    if json_flag and plain_flag:
        raise CliUsageError(
            "Choose either --json or --plain, not both.",
            fix="Pass only one format flag.",
        )
    if json_flag:
        return OutputMode(fmt="json", color=False)
    if plain_flag:
        return OutputMode(fmt="plain", color=False)

    if no_color_flag:
        return OutputMode(fmt="human" if stdout_is_tty else "plain", color=False)

    force_color = os.environ.get("FORCE_COLOR")
    if force_color is not None:
        color_enabled = force_color in ("", "1", "2", "3", "true")
    elif os.environ.get("NO_COLOR", "") != "" or "NODE_DISABLE_COLORS" in os.environ:
        color_enabled = False
    elif os.environ.get("TERM") == "dumb":
        color_enabled = False
    else:
        color_enabled = stdout_is_tty

    return OutputMode(fmt="human", color=color_enabled)


def _style(text: str, code: str, *, color: bool) -> str:
    if not color:
        return text
    return f"\033[{code}m{text}\033[0m"


def _load_fixture_snapshot(path: Path) -> HostSnapshot:
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DomainError(
            "CONFIG_READ_ERROR",
            f"Cannot read fixture file {path}: {exc}",
            fix="Check that the fixture path exists and is readable.",
            exit_code=78,
        ) from exc
    try:
        raw_data = json.loads(raw_text)
        if not isinstance(raw_data, dict):
            raise ValueError("Top-level JSON must be an object.")
        if "ok" in raw_data and "data" in raw_data and isinstance(raw_data["data"], dict):
            payload = raw_data["data"]
            if "snapshot" in payload and isinstance(payload["snapshot"], dict):
                payload = payload["snapshot"]
        else:
            payload = raw_data
        return HostSnapshot.from_dict(payload, source_override="fixture")
    except (ValueError, KeyError, TypeError) as exc:
        raise DomainError(
            "INVALID_FIXTURE",
            f"Invalid snapshot fixture {path}: {exc}",
            fix="Generate a valid snapshot with `cpuperf collect -o snapshot.json`.",
            exit_code=78,
        ) from exc


def _resolve_snapshot(
    offline_path: str | None,
    *,
    interactive: bool = False,
) -> tuple[HostSnapshot, SystemPort]:
    if offline_path is not None:
        snap = _load_fixture_snapshot(Path(offline_path))
        return snap, SnapshotReadOnlyPort(snap)
    port = LiveLinuxPort(interactive=interactive)
    return observe(port), port


def _format_freq_range(snap: HostSnapshot) -> str:
    cf = snap.cpufreq
    if cf.freq_khz_min is None or cf.freq_khz_avg is None or cf.freq_khz_max is None:
        return "n/a"
    return (
        f"min {cf.freq_khz_min / 1000:.0f} / "
        f"avg {cf.freq_khz_avg / 1000:.0f} / "
        f"max {cf.freq_khz_max / 1000:.0f} MHz"
    )


def _render_status_human(
    snap: HostSnapshot,
    diags: tuple[Diagnostic, ...],
    *,
    color: bool,
) -> str:
    mode_guess = guess_current_mode(snap)
    govs = ", ".join(snap.cpufreq.unique_governors) or "none"
    cpu_count = len(snap.cpufreq.governors_by_cpu)
    lines = [
        f"Host: {snap.hostname} ({snap.os_pretty}; kernel {snap.kernel}; source={snap.source})",
        (
            f"CPUfreq: driver={snap.cpufreq.driver or 'unknown'} "
            f"intel_pstate={snap.cpufreq.intel_pstate_status or 'n/a'} "
            f"governors=[{govs}] ({cpu_count} CPUs) freq=[{_format_freq_range(snap)}]"
        ),
        f"Mode guess: {_style(mode_guess, '1;36', color=color)}",
        "",
        "5-Layer Ownership:",
        (
            f"  1. tuned.service      : {snap.tuned.service.enabled_state} / "
            f"{snap.tuned.service.active_state} "
            f"(profile={snap.tuned.active_profile or 'none'}, "
            f"recommend={snap.tuned.recommended_profile or 'n/a'}, "
            f"verify={snap.tuned.verify_ok})"
        ),
        (
            f"  2. tuned-ppd.service  : {snap.ppd.service.enabled_state} / "
            f"{snap.ppd.service.active_state} "
            f"(ppd_base={snap.ppd.base_profile or 'n/a'}, "
            f"ppd.conf={snap.ppd.conf_default or 'n/a'})"
        ),
        (
            f"  3. cpupower.service   : {snap.cpupower.service.enabled_state} / "
            f"{snap.cpupower.service.active_state} "
            f"(start={snap.cpupower.sysconfig_start_opts!r}, "
            f"legacy_default={snap.cpupower.legacy_default_exists})"
        ),
        (
            f"  4. boot-guard.service : {snap.boot_guard.service.enabled_state} / "
            f"{snap.boot_guard.service.active_state} "
            f"(unit={snap.boot_guard.unit_exists}, script={snap.boot_guard.script_exists})"
        ),
        (
            f"  5. kernel sysfs       : governors=[{govs}], "
            f"epp={list(snap.cpufreq.epp_values)}, "
            f"min_perf_pct={snap.cpufreq.min_perf_pct}"
        ),
    ]
    if diags:
        lines.append("")
        lines.append("Diagnostics:")
        for d in diags:
            sev_color = (
                "31"
                if d.severity == "error"
                else ("33" if d.severity == "warning" else "34")
            )
            tag = _style(d.severity.upper(), sev_color, color=color)
            lines.append(f"  [{tag}] {d.code}: {d.message}")
            if d.fix:
                lines.append(f"         Fix: {d.fix}")
    else:
        lines.append("")
        lines.append(_style("Diagnostics: OK (no conflicts or drift detected)", "32", color=color))
    return "\n".join(lines)


def _render_status_plain(snap: HostSnapshot, diags: tuple[Diagnostic, ...]) -> str:
    govs = ",".join(snap.cpufreq.unique_governors) or "none"
    rows = [
        f"host\t{snap.hostname}\t{snap.source}\t{guess_current_mode(snap)}",
        f"cpufreq\t{snap.cpufreq.driver or 'none'}\t{govs}\t{len(snap.cpufreq.governors_by_cpu)}",
        (
            f"tuned\t{snap.tuned.service.enabled_state}\t"
            f"{snap.tuned.service.active_state}\t{snap.tuned.active_profile or 'none'}"
        ),
        (
            f"tuned-ppd\t{snap.ppd.service.enabled_state}\t"
            f"{snap.ppd.service.active_state}\t{snap.ppd.base_profile or 'none'}"
        ),
        (
            f"cpupower\t{snap.cpupower.service.enabled_state}\t"
            f"{snap.cpupower.service.active_state}\t{snap.cpupower.sysconfig_start_opts or 'none'}"
        ),
        (
            f"boot-guard\t{snap.boot_guard.service.enabled_state}\t"
            f"{snap.boot_guard.service.active_state}\t{snap.boot_guard.unit_exists}"
        ),
    ]
    for d in diags:
        rows.append(f"diag\t{d.severity}\t{d.code}\t{d.message}")
    return "\n".join(rows)


def _render_plan_human(plan: PolicyPlan, *, color: bool) -> str:
    lines = [
        f"Target mode : {_style(plan.mode.raw, '1;36', color=color)}",
        f"Current guess: {plan.current_mode_guess}",
        f"Backup dir  : {plan.backup_dir}",
    ]
    if plan.warnings:
        for w in plan.warnings:
            lines.append(_style(f"WARNING: {w}", "33", color=color))
    if plan.noop:
        lines.append(_style("No changes required (already converged).", "32", color=color))
        return "\n".join(lines)
    lines.append(f"Planned steps ({len(plan.steps)}):")
    for idx, step in enumerate(plan.steps, start=1):
        cmd_hint = f" -> {' '.join(step.command)}" if step.command else ""
        lines.append(f"  {idx}. [{step.kind}] {step.description}{cmd_hint}")
    return "\n".join(lines)


def _render_plan_plain(plan: PolicyPlan) -> str:
    if plan.noop:
        return f"noop\t{plan.mode.raw}\t0"
    return "\n".join(
        f"{idx}\t{step.id}\t{step.kind}\t{step.description}"
        for idx, step in enumerate(plan.steps, start=1)
    )


def _render_apply_human(res: ApplyResult, *, color: bool) -> str:
    status = _style("APPLIED", "32", color=color) if res.ok else _style("FAILED", "31", color=color)
    lines = [
        f"Result: {status} (mode={res.mode.raw}, completed={len(res.completed_steps)})",
        f"Backup: {res.backup_dir}",
    ]
    if res.after_snapshot is not None:
        lines.append(
            "After : "
            f"mode_guess={guess_current_mode(res.after_snapshot)}, "
            f"governors={list(res.after_snapshot.cpufreq.unique_governors)}"
        )
    if not res.ok:
        lines.append(f"Failed step: {res.failed_step} ({res.error_message})")
    return "\n".join(lines)


def _render_diff_human(diff: SnapshotDiff) -> str:
    if diff.identical:
        return "No differences across the 5 CPU policy layers."
    lines = [
        f"Diff ({diff.before_captured_at} -> {diff.after_captured_at}): "
        f"{len(diff.changes)} change(s)"
    ]
    for ch in diff.changes:
        lines.append(f"  - {ch.field}: {ch.before!r} -> {ch.after!r}")
    return "\n".join(lines)


def _emit_json_success(stdout: TextIO, data: Any) -> None:
    payload = {"ok": True, "schema_version": SCHEMA_VERSION, "data": data}
    stdout.write(json.dumps(payload, indent=2) + "\n")


def _emit_error(
    stderr: TextIO,
    *,
    fmt: OutputFormat,
    code: str,
    message: str,
    fix: str,
    details: dict[str, Any] | None = None,
) -> None:
    if fmt == "json":
        err_obj: dict[str, Any] = {"code": code, "message": message, "fix": fix}
        if details is not None:
            err_obj["details"] = details
        stderr.write(json.dumps({"ok": False, "error": err_obj}) + "\n")
        return
    stderr.write(f"Error: {code} - {message}\n")
    if fix:
        stderr.write(f"Fix: {fix}\n")


def _build_parser() -> _StrictParser:
    epilog = (
        "Examples:\n"
        "  cpuperf status\n"
        "  cpuperf plan --mode tuned:balanced --json\n"
        "  cpuperf verify --expect server-performance --json\n\n"
        "Exit codes:\n"
        "  0   Success / verification passed\n"
        "  1   Domain or verification failure\n"
        "  2   Invalid CLI usage or missing confirmation\n"
        "  78  Configuration or unreadable fixture error\n"
        "  130 Interrupted (SIGINT)"
    )
    parser = _StrictParser(
        prog="cpuperf",
        description="5-layer Linux CPU frequency policy inspector, planner, and TUI.",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    common = _StrictParser(add_help=False)
    common.add_argument("--json", action="store_true", help="Emit structured JSON to stdout.")
    common.add_argument("--plain", action="store_true", help="Emit grep-friendly tab lines.")
    common.add_argument("--no-color", action="store_true", help="Disable ANSI colors.")

    sub = parser.add_subparsers(dest="command")

    p_status = sub.add_parser("status", parents=[common], help="Inspect all 5 CPU policy layers.")
    p_status.add_argument("--offline", metavar="PATH", help="Inspect a saved JSON snapshot.")

    p_plan = sub.add_parser("plan", parents=[common], help="Preview changes for a target mode.")
    p_plan.add_argument(
        "--mode",
        default="server-performance",
        help="Target mode (server-performance, desktop-ppd, tuned:<prof>, cpupower:<gov>).",
    )
    p_plan.add_argument(
        "--no-boot-guard",
        action="store_true",
        help="Do not install/enable force-cpu-performance.service in server-performance mode.",
    )
    p_plan.add_argument("--offline", metavar="PATH", help="Plan against a saved JSON snapshot.")

    p_apply = sub.add_parser("apply", parents=[common], help="Apply a target CPU policy mode.")
    p_apply.add_argument("--mode", required=True, help="Target mode to apply.")
    p_apply.add_argument("--yes", "-y", action="store_true", help="Skip confirmation prompt.")
    p_apply.add_argument("--no-input", action="store_true", help="Fail instead of prompting.")
    p_apply.add_argument("--no-boot-guard", action="store_true", help="Skip boot guard setup.")

    p_verify = sub.add_parser("verify", parents=[common], help="Verify host matches expected mode.")
    p_verify.add_argument(
        "--expect",
        default="server-performance",
        help="Expected mode (default: server-performance).",
    )
    p_verify.add_argument(
        "--no-boot-guard",
        action="store_true",
        help="Allow missing boot guard when verifying server-performance.",
    )
    p_verify.add_argument("--offline", metavar="PATH", help="Verify a saved JSON snapshot.")

    p_collect = sub.add_parser("collect", parents=[common], help="Capture full host JSON snapshot.")
    p_collect.add_argument("-o", "--output", metavar="PATH", help="Write snapshot JSON to file.")

    p_diff = sub.add_parser("diff", parents=[common], help="Compare two saved JSON snapshots.")
    p_diff.add_argument("before", help="Path to before snapshot JSON.")
    p_diff.add_argument("after", help="Path to after snapshot JSON.")

    p_tui = sub.add_parser("tui", help="Launch interactive Textual TUI dashboard.")
    p_tui.add_argument("--offline", metavar="PATH", help="Launch TUI with a saved snapshot.")

    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
    stdin: TextIO | None = None,
) -> int:
    """CLI main entry point."""
    out = stdout if stdout is not None else sys.stdout
    err = stderr if stderr is not None else sys.stderr
    inp = stdin if stdin is not None else sys.stdin

    raw_args = list(argv) if argv is not None else sys.argv[1:]
    parser = _build_parser()
    if not raw_args:
        parser.print_help(file=out)
        return 0

    mode_out = resolve_output_mode(
        json_flag=("--json" in raw_args),
        plain_flag=("--plain" in raw_args),
        no_color_flag=("--no-color" in raw_args),
        stdout_is_tty=out.isatty(),
    )

    try:
        ns = parser.parse_args(raw_args)
        mode_out = resolve_output_mode(
            json_flag=bool(getattr(ns, "json", False)),
            plain_flag=bool(getattr(ns, "plain", False)),
            no_color_flag=bool(getattr(ns, "no_color", False)),
            stdout_is_tty=out.isatty(),
        )

        if ns.command == "status":
            snap, _ = _resolve_snapshot(ns.offline)
            diags = diagnose(snap)
            if mode_out.fmt == "json":
                _emit_json_success(
                    out,
                    {
                        "current_mode_guess": guess_current_mode(snap),
                        "snapshot": snap.to_dict(),
                        "diagnostics": [d.to_dict() for d in diags],
                    },
                )
            elif mode_out.fmt == "plain":
                out.write(_render_status_plain(snap, diags) + "\n")
            else:
                out.write(_render_status_human(snap, diags, color=mode_out.color) + "\n")
            return 0

        if ns.command == "plan":
            target = parse_mode(ns.mode)
            snap, port = _resolve_snapshot(ns.offline)
            existing_ppd_conf = port.read_text(TUNED_PPD_CONF_PATH)
            plan = build_plan(
                snap,
                target,
                include_boot_guard=not ns.no_boot_guard,
                existing_ppd_conf=existing_ppd_conf,
            )
            if mode_out.fmt == "json":
                _emit_json_success(out, plan.to_dict())
            elif mode_out.fmt == "plain":
                out.write(_render_plan_plain(plan) + "\n")
            else:
                out.write(_render_plan_human(plan, color=mode_out.color) + "\n")
            return 0

        if ns.command == "verify":
            expect = parse_mode(ns.expect)
            snap, _ = _resolve_snapshot(ns.offline)
            ok, issues = verify_snapshot(
                snap,
                expect,
                include_boot_guard=not ns.no_boot_guard,
            )
            if ok:
                if mode_out.fmt == "json":
                    _emit_json_success(
                        out,
                        {
                            "verified": True,
                            "expect": expect.raw,
                            "current_mode_guess": guess_current_mode(snap),
                            "diagnostics": [d.to_dict() for d in issues],
                        },
                    )
                elif mode_out.fmt == "plain":
                    out.write(f"ok\t{expect.raw}\t{guess_current_mode(snap)}\n")
                else:
                    msg = f"VERIFIED: host matches {expect.raw}"
                    out.write(_style(msg, "32", color=mode_out.color) + "\n")
                return 0

            details = {
                "verified": False,
                "expect": expect.raw,
                "current_mode_guess": guess_current_mode(snap),
                "diagnostics": [d.to_dict() for d in issues],
            }
            if mode_out.fmt == "json":
                _emit_error(
                    err,
                    fmt="json",
                    code="VERIFY_FAILED",
                    message=f"Host does not match expected mode {expect.raw!r}.",
                    fix=f"Run `cpuperf plan --mode {expect.raw}` to inspect remediation steps.",
                    details=details,
                )
            else:
                _emit_error(
                    err,
                    fmt=mode_out.fmt,
                    code="VERIFY_FAILED",
                    message=f"Host does not match expected mode {expect.raw!r}.",
                    fix=f"Run `cpuperf plan --mode {expect.raw}` to inspect remediation steps.",
                )
                for issue in issues:
                    err.write(f"  - [{issue.severity}] {issue.code}: {issue.message}\n")
            return 1

        if ns.command == "collect":
            snap, _ = _resolve_snapshot(None)
            raw_json = json.dumps(snap.to_dict(), indent=2) + "\n"
            if ns.output:
                out_path = Path(ns.output)
                try:
                    out_path.write_text(raw_json, encoding="utf-8")
                except OSError as exc:
                    raise DomainError(
                        "WRITE_FAILED",
                        f"Cannot write snapshot to {out_path}: {exc}",
                        fix="Verify directory permissions and target path.",
                        exit_code=78,
                    ) from exc
                if mode_out.fmt == "json":
                    _emit_json_success(out, {"path": str(out_path), "hostname": snap.hostname})
                elif mode_out.fmt == "plain":
                    out.write(f"{out_path}\n")
                else:
                    out.write(f"Snapshot saved to {out_path}\n")
            else:
                if mode_out.fmt == "json":
                    _emit_json_success(out, snap.to_dict())
                else:
                    out.write(raw_json)
            return 0

        if ns.command == "diff":
            before = _load_fixture_snapshot(Path(ns.before))
            after = _load_fixture_snapshot(Path(ns.after))
            diff = diff_snapshots(before, after)
            if mode_out.fmt == "json":
                _emit_json_success(out, diff.to_dict())
            elif mode_out.fmt == "plain":
                if diff.identical:
                    out.write("identical\n")
                else:
                    for ch in diff.changes:
                        out.write(f"{ch.field}\t{ch.before!r}\t{ch.after!r}\n")
            else:
                out.write(_render_diff_human(diff) + "\n")
            return 0

        if ns.command == "apply":
            target = parse_mode(ns.mode)
            interactive = (
                not ns.no_input
                and mode_out.fmt != "json"
                and inp.isatty()
                and err.isatty()
            )
            if not ns.yes and not interactive:
                raise CliUsageError(
                    "Non-interactive apply requires --yes after reviewing `plan`.",
                    fix=f"Run `cpuperf plan --mode {target.raw}` then pass `--yes`.",
                )
            port = LiveLinuxPort(interactive=interactive)
            snap = observe(port)
            plan = build_plan(
                snap,
                target,
                include_boot_guard=not ns.no_boot_guard,
                existing_ppd_conf=port.read_text(TUNED_PPD_CONF_PATH),
            )
            if not plan.noop and not ns.yes:
                err.write(_render_plan_human(plan, color=False) + "\n")
                err.write("Apply these changes? [y/N]: ")
                err.flush()
                answer = inp.readline().strip().lower()
                if answer not in ("y", "yes"):
                    raise DomainError(
                        "APPLY_CANCELLED",
                        "Apply aborted by user.",
                        fix="Re-run with --yes when ready.",
                        exit_code=1,
                    )
            res = apply_plan(port, plan)
            if res.ok:
                if mode_out.fmt == "json":
                    _emit_json_success(out, res.to_dict())
                elif mode_out.fmt == "plain":
                    out.write(f"ok\t{res.mode.raw}\t{len(res.completed_steps)}\n")
                else:
                    out.write(_render_apply_human(res, color=mode_out.color) + "\n")
                return 0
            _emit_error(
                err,
                fmt=mode_out.fmt,
                code="APPLY_FAILED",
                message=f"Apply failed at step {res.failed_step}: {res.error_message}",
                fix="Run `cpuperf status` to inspect current host state before retrying.",
                details=res.to_dict(),
            )
            return 1

        if ns.command == "tui":
            if ns.offline is None and not (inp.isatty() and out.isatty()):
                raise CliUsageError(
                    "`cpuperf tui` requires an interactive terminal.",
                    fix="Run from a terminal or use `cpuperf status` / `cpuperf plan`.",
                )
            from .tui import CpuPerfApp

            offline_path = Path(ns.offline) if ns.offline else None
            initial_snap: HostSnapshot | None = None
            tui_port: SystemPort | None = None
            if offline_path is not None:
                initial_snap = _load_fixture_snapshot(offline_path)
                tui_port = SnapshotReadOnlyPort(initial_snap)
            app = CpuPerfApp(snapshot=initial_snap, port=tui_port, offline_path=offline_path)
            app.run()
            return 0

        parser.print_help(file=out)
        return 0

    except KeyboardInterrupt:
        _emit_error(
            err,
            fmt=mode_out.fmt,
            code="INTERRUPTED",
            message="Interrupted by user.",
            fix="",
        )
        return 130
    except DomainError as exc:
        _emit_error(
            err,
            fmt=mode_out.fmt,
            code=exc.code,
            message=exc.message,
            fix=exc.fix,
        )
        return exc.exit_code
