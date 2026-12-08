"""Unit tests for the pure 5-layer CPU policy domain core."""

from __future__ import annotations

import fnmatch
import json
from pathlib import Path

import pytest

from cpuperf_tui.core import (
    BOOT_GUARD_SCRIPT_PATH,
    BOOT_GUARD_UNIT_PATH,
    CPUPOWER_SYSCONFIG_PATH,
    TUNED_ACTIVE_PROFILE_PATH,
    TUNED_PPD_BASE_PATH,
    TUNED_PPD_CONF_PATH,
    DomainError,
    apply_plan,
    build_plan,
    diagnose,
    diff_snapshots,
    observe,
    parse_mode,
    verify_snapshot,
)
from cpuperf_tui.models import HostSnapshot
from cpuperf_tui.ports import CommandResult

FIXTURES = Path(__file__).parent / "fixtures"


class FakeLinuxPort:
    """In-memory Linux host simulator implementing SystemPort."""

    def __init__(
        self,
        *,
        files: dict[str, str] | None = None,
        services: dict[str, tuple[str, str]] | None = None,
        active_profile: str = "balanced",
        fail_on_cmd: str | None = None,
    ) -> None:
        self.files: dict[str, str] = {
            "/etc/os-release": 'PRETTY_NAME="Rocky Linux 9.6 (Blue Onyx)"\n',
            "/sys/devices/system/cpu/cpu0/cpufreq/scaling_driver": "intel_cpufreq\n",
            "/sys/devices/system/cpu/intel_pstate/status": "passive\n",
            "/sys/devices/system/cpu/intel_pstate/min_perf_pct": "20\n",
            "/sys/devices/system/cpu/cpu0/cpufreq/scaling_available_governors": (
                "conservative ondemand userspace powersave performance schedutil\n"
            ),
            "/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor": "schedutil\n",
            "/sys/devices/system/cpu/cpu1/cpufreq/scaling_governor": "schedutil\n",
            "/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq": "1200000\n",
            "/sys/devices/system/cpu/cpu1/cpufreq/scaling_cur_freq": "1400000\n",
            "/usr/share/dbus-1/system-services/org.freedesktop.UPower.PowerProfiles.service": "",
            "/usr/share/dbus-1/system-services/net.hadess.PowerProfiles.service": "",
            TUNED_PPD_CONF_PATH: "[main]\ndefault=balanced\nbattery_detection=true\n",
            TUNED_PPD_BASE_PATH: "balanced\n",
            TUNED_ACTIVE_PROFILE_PATH: f"{active_profile}\n",
            "/etc/tuned/profile_mode": "manual\n",
            CPUPOWER_SYSCONFIG_PATH: (
                'CPUPOWER_START_OPTS="frequency-set -g performance"\nCPUPOWER_STOP_OPTS=""\n'
            ),
        }
        if files:
            self.files.update(files)
        self.services: dict[str, tuple[str, str]] = {
            "tuned.service": ("enabled", "active"),
            "tuned-ppd.service": ("static", "active"),
            "cpupower.service": ("disabled", "inactive"),
            "force-cpu-performance.service": ("not-found", "inactive"),
        }
        if services:
            self.services.update(services)
        self.fail_on_cmd = fail_on_cmd
        self.commands: list[tuple[str, ...]] = []
        self.backups: dict[str, str] = {}

    def is_root(self) -> bool:
        return True

    def hostname(self) -> str:
        return "server-01-sim"

    def kernel(self) -> str:
        return "5.14.0-570.el9_6.x86_64 (x86_64)"

    def which(self, program: str) -> str | None:
        return f"/usr/bin/{program}" if program in ("tuned-adm", "cpupower", "systemctl") else None

    def path_exists(self, path: str) -> bool:
        return path in self.files

    def read_text(self, path: str) -> str | None:
        return self.files.get(path)

    def glob(self, pattern: str) -> tuple[str, ...]:
        return tuple(sorted(p for p in self.files if fnmatch.fnmatch(p, pattern)))

    def write_text(self, path: str, content: str, *, mode: int = 0o644) -> CommandResult:
        self.files[path] = content
        return CommandResult(0, "", "")

    def remove_file(self, path: str) -> CommandResult:
        self.files.pop(path, None)
        return CommandResult(0, "", "")

    def copy_backup(self, src: str, dest: str) -> CommandResult:
        if src in self.files:
            self.backups[dest] = self.files[src]
        return CommandResult(0, "", "")

    def run(self, argv: tuple[str, ...], *, privileged: bool = False) -> CommandResult:
        self.commands.append(argv)
        joined = " ".join(argv)
        if self.fail_on_cmd and self.fail_on_cmd in joined:
            return CommandResult(1, "", f"simulated failure on: {joined}")

        if argv[0] == "systemctl":
            op = argv[1]
            if op == "daemon-reload":
                return CommandResult(0, "", "")
            unit = argv[-1]
            if op == "is-enabled":
                en, _ = self.services.get(unit, ("not-found", "inactive"))
                return CommandResult(0 if en == "enabled" else 1, en + "\n", "")
            if op == "is-active":
                _, act = self.services.get(unit, ("not-found", "inactive"))
                return CommandResult(0 if act == "active" else 3, act + "\n", "")
            if op == "enable":
                self.services[unit] = ("enabled", "active")
                if unit == "force-cpu-performance.service":
                    for k in list(self.files):
                        if k.endswith("/scaling_governor"):
                            self.files[k] = "performance\n"
                return CommandResult(0, "", "")
            if op == "disable":
                self.services[unit] = ("disabled", "inactive")
                return CommandResult(0, "", "")
            if op == "mask":
                self.services[unit] = ("masked", "inactive")
                return CommandResult(0, "", "")
            if op == "unmask":
                self.services[unit] = ("static", "inactive")
                return CommandResult(0, "", "")

        if argv[0] == "tuned-adm":
            sub = argv[1]
            if sub == "active":
                prof = self.files.get(TUNED_ACTIVE_PROFILE_PATH, "balanced").strip()
                return CommandResult(0, f"Current active profile: {prof}\n", "")
            if sub == "recommend":
                return CommandResult(0, "throughput-performance\n", "")
            if sub == "list":
                return CommandResult(
                    0,
                    "Available profiles:\n- balanced - General\n- throughput-performance - Perf\n",
                    "",
                )
            if sub == "verify":
                return CommandResult(0, "Verification succeeded.\n", "")
            if sub == "profile":
                prof = argv[2]
                self.files[TUNED_ACTIVE_PROFILE_PATH] = f"{prof}\n"
                gov = "performance" if prof == "throughput-performance" else "schedutil"
                for k in list(self.files):
                    if k.endswith("/scaling_governor"):
                        self.files[k] = f"{gov}\n"
                return CommandResult(0, "", "")

        if argv[0] == "cpupower" and argv[1] == "frequency-set" and argv[2] == "-g":
            gov = argv[3]
            for k in list(self.files):
                if k.endswith("/scaling_governor"):
                    self.files[k] = f"{gov}\n"
            return CommandResult(0, "", "")

        return CommandResult(0, "", "")


def _load(name: str) -> HostSnapshot:
    return HostSnapshot.from_dict(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def test_parse_mode_valid_and_invalid() -> None:
    assert parse_mode("server-performance").target == "throughput-performance"
    assert parse_mode("tuned:latency-performance").is_performance_like is True
    assert parse_mode("tuned:balanced").is_performance_like is False
    assert parse_mode("cpupower:schedutil").target == "schedutil"
    assert parse_mode("desktop-ppd").kind == "desktop-ppd"

    with pytest.raises(DomainError) as exc:
        parse_mode("tuned:bad profile!")
    assert exc.value.exit_code == 2

    with pytest.raises(DomainError) as exc2:
        parse_mode("unknown")
    assert exc2.value.code == "INVALID_MODE"


def test_diagnose_detects_ppd_hijack_and_boot_guard_conflict() -> None:
    hijack = _load("rocky9_ppd_hijack.json")
    codes = {d.code for d in diagnose(hijack)}
    assert "LEGACY_DECOY_FILE" in codes

    # Simulate TuneD still on throughput-performance while ppd_base_profile=balanced & unmasked
    hijack_perf = HostSnapshot.from_dict(
        {
            **hijack.to_dict(),
            "tuned": {**hijack.tuned.to_dict(), "active_profile": "throughput-performance"},
        }
    )
    assert "RISK_PPD_HIJACK" in {d.code for d in diagnose(hijack_perf)}

    conflict = _load("rocky9_boot_guard_conflict.json")
    assert "CONFLICT_BOOT_GUARD" in {d.code for d in diagnose(conflict)}


def test_healthy_snapshot_is_noop_and_verifies() -> None:
    healthy = _load("rocky9_healthy.json")
    mode = parse_mode("server-performance")
    plan = build_plan(healthy, mode)
    assert plan.noop is True
    assert plan.steps == ()
    ok, issues = verify_snapshot(healthy, mode)
    assert ok is True
    assert issues == ()


def test_switching_to_non_performance_tuned_disables_boot_guard() -> None:
    healthy = _load("rocky9_healthy.json")
    plan = build_plan(healthy, parse_mode("tuned:balanced"))
    assert plan.noop is False
    step_ids = [s.id for s in plan.steps]
    assert "disable-boot-guard" in step_ids
    assert "set-tuned-profile" in step_ids


def test_apply_plan_converges_hijacked_host_on_fake_port() -> None:
    port = FakeLinuxPort(files={"/etc/default/cpupower": "governor='performance'\n"})
    before = observe(port)
    assert before.cpufreq.unique_governors == ("schedutil",)

    mode = parse_mode("server-performance")
    plan = build_plan(
        before,
        mode,
        timestamp="2026-12-08-203000",
        existing_ppd_conf=port.read_text(TUNED_PPD_CONF_PATH),
    )
    res = apply_plan(port, plan)
    assert res.ok is True
    assert res.after_snapshot is not None
    assert port.backups
    assert port.path_exists(BOOT_GUARD_UNIT_PATH)
    assert port.path_exists(BOOT_GUARD_SCRIPT_PATH)

    ok, issues = verify_snapshot(res.after_snapshot, mode)
    assert ok is True, issues

    diff = diff_snapshots(before, res.after_snapshot)
    changed_fields = {c.field for c in diff.changes}
    assert "tuned.active_profile" in changed_fields
    assert "ppd.service.enabled_state" in changed_fields
    assert "boot_guard.service.enabled_state" in changed_fields


def test_apply_plan_handles_cpupower_and_desktop_rollback() -> None:
    port = FakeLinuxPort()
    res1 = apply_plan(port, build_plan(observe(port), parse_mode("server-performance")))
    assert res1.ok is True

    # Switch to cpupower:schedutil
    res2 = apply_plan(port, build_plan(observe(port), parse_mode("cpupower:schedutil")))
    assert res2.ok is True
    assert res2.after_snapshot is not None
    assert res2.after_snapshot.tuned.service.enabled_state == "disabled"
    assert res2.after_snapshot.cpupower.service.enabled_state == "enabled"
    assert res2.after_snapshot.cpufreq.unique_governors == ("schedutil",)

    # Roll back to desktop-ppd
    res3 = apply_plan(port, build_plan(observe(port), parse_mode("desktop-ppd")))
    assert res3.ok is True
    assert res3.after_snapshot is not None
    assert res3.after_snapshot.ppd.service.enabled_state == "static"
    assert res3.after_snapshot.boot_guard.unit_exists is False
    assert res3.after_snapshot.boot_guard.script_exists is False


def test_apply_plan_stops_on_step_failure() -> None:
    port = FakeLinuxPort(fail_on_cmd="mask tuned-ppd.service")
    plan = build_plan(observe(port), parse_mode("server-performance"))
    res = apply_plan(port, plan)
    assert res.ok is False
    assert res.failed_step == "mask-tuned-ppd"
    assert res.error_message is not None
    assert res.after_snapshot is not None
