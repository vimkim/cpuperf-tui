"""Pure 5-layer domain logic for CPU frequency policy management."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from . import SCHEMA_VERSION
from .models import (
    ApplyResult,
    BootGuardState,
    CpuFreqSnapshot,
    CpupowerState,
    Diagnostic,
    FieldChange,
    HostSnapshot,
    ModeSpec,
    PlanStep,
    PolicyPlan,
    PpdState,
    ServiceState,
    SnapshotDiff,
    TuneDState,
)
from .ports import CommandResult, SystemPort

PERFORMANCE_TUNED_PROFILES: frozenset[str] = frozenset(
    {
        "throughput-performance",
        "latency-performance",
        "hpc-compute",
        "network-latency",
        "network-throughput",
        "server-performance",
    }
)

BOOT_GUARD_SCRIPT_PATH = "/usr/local/sbin/force-cpu-performance"
BOOT_GUARD_UNIT_PATH = "/etc/systemd/system/force-cpu-performance.service"
CPUPOWER_SYSCONFIG_PATH = "/etc/sysconfig/cpupower"
CPUPOWER_DEFAULT_LEGACY_PATH = "/etc/default/cpupower"
TUNED_PPD_CONF_PATH = "/etc/tuned/ppd.conf"
TUNED_PPD_BASE_PATH = "/etc/tuned/ppd_base_profile"
TUNED_ACTIVE_PROFILE_PATH = "/etc/tuned/active_profile"
TUNED_PROFILE_MODE_PATH = "/etc/tuned/profile_mode"

DBUS_PPD_FILES: tuple[str, ...] = (
    "/usr/share/dbus-1/system-services/org.freedesktop.UPower.PowerProfiles.service",
    "/usr/share/dbus-1/system-services/net.hadess.PowerProfiles.service",
)

BOOT_GUARD_SCRIPT_CONTENT = """#!/usr/bin/env bash
set -euo pipefail

for gov_file in /sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_governor; do
  [[ -e "${gov_file}" ]] || continue
  echo performance > "${gov_file}" 2>/dev/null || true
done

for epp_file in /sys/devices/system/cpu/cpu[0-9]*/cpufreq/energy_performance_preference; do
  [[ -e "${epp_file}" ]] || continue
  echo performance > "${epp_file}" 2>/dev/null || true
done

min_perf_file=/sys/devices/system/cpu/intel_pstate/min_perf_pct
if [[ -w "${min_perf_file}" ]]; then
  echo 100 > "${min_perf_file}" 2>/dev/null || true
fi
"""

BOOT_GUARD_UNIT_CONTENT = """[Unit]
Description=Force CPU frequency policy to performance
After=tuned.service cpupower.service power-profiles-daemon.service tuned-ppd.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/force-cpu-performance
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
"""

TOKEN_RE = re.compile(r"^[A-Za-z0-9._-]+$")
CPU_INDEX_RE = re.compile(r"/cpu(\d+)/cpufreq/")


class DomainError(Exception):
    """Structured domain or validation error mapped to CLI exit codes."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        fix: str = "",
        exit_code: int = 1,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.fix = fix
        self.exit_code = exit_code


def parse_mode(raw: str) -> ModeSpec:
    """Parse and validate a target mode specification."""
    cleaned = raw.strip()
    if cleaned == "server-performance":
        return ModeSpec(
            raw=cleaned,
            kind="server-performance",
            target="throughput-performance",
            is_performance_like=True,
        )
    if cleaned == "desktop-ppd":
        return ModeSpec(
            raw=cleaned,
            kind="desktop-ppd",
            target="balanced",
            is_performance_like=False,
        )
    if cleaned.startswith("tuned:"):
        profile = cleaned[len("tuned:") :]
        if not profile or not TOKEN_RE.fullmatch(profile):
            raise DomainError(
                "INVALID_MODE",
                f"Invalid TuneD profile name in mode: {raw!r}",
                fix=(
                    "Use e.g. tuned:throughput-performance, "
                    "tuned:latency-performance, or tuned:balanced."
                ),
                exit_code=2,
            )
        return ModeSpec(
            raw=cleaned,
            kind="tuned",
            target=profile,
            is_performance_like=profile in PERFORMANCE_TUNED_PROFILES,
        )
    if cleaned.startswith("cpupower:"):
        gov = cleaned[len("cpupower:") :]
        if not gov or not TOKEN_RE.fullmatch(gov):
            raise DomainError(
                "INVALID_MODE",
                f"Invalid cpupower governor in mode: {raw!r}",
                fix="Use e.g. cpupower:performance or cpupower:schedutil.",
                exit_code=2,
            )
        return ModeSpec(
            raw=cleaned,
            kind="cpupower",
            target=gov,
            is_performance_like=(gov == "performance"),
        )
    raise DomainError(
        "INVALID_MODE",
        f"Unsupported mode: {raw!r}",
        fix=(
            "Supported modes: server-performance, desktop-ppd, "
            "tuned:<profile>, cpupower:<governor>."
        ),
        exit_code=2,
    )


def _cpu_sort_key(path: str) -> tuple[int, str]:
    match = CPU_INDEX_RE.search(path)
    return (int(match.group(1)), path) if match else (999999, path)


def _read_stripped(port: SystemPort, path: str) -> str | None:
    text = port.read_text(path)
    if text is None:
        return None
    val = text.strip()
    return val if val else None


def _read_int(port: SystemPort, path: str) -> int | None:
    val = _read_stripped(port, path)
    if val is None:
        return None
    try:
        return int(val)
    except ValueError:
        return None


def _parse_os_pretty(port: SystemPort) -> str:
    content = port.read_text("/etc/os-release")
    if not content:
        return "unknown"
    for line in content.splitlines():
        if line.startswith("PRETTY_NAME="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return "unknown"


def _query_service(port: SystemPort, unit: str) -> ServiceState:
    en_res = port.run(("systemctl", "is-enabled", unit))
    enabled_raw = en_res.stdout.strip().splitlines()
    enabled = enabled_raw[-1].strip() if enabled_raw else ""
    if not enabled:
        err = en_res.stderr.strip()
        enabled = "not-found" if "No such file" in err or "not found" in err.lower() else "unknown"

    act_res = port.run(("systemctl", "is-active", unit))
    active_raw = act_res.stdout.strip().splitlines()
    active = active_raw[-1].strip() if act_res.stdout.strip() else "unknown"
    return ServiceState(name=unit, enabled_state=enabled, active_state=active)


def _parse_tuned_active(stdout: str) -> str | None:
    for line in stdout.splitlines():
        if "Current active profile:" in line:
            return line.split(":", 1)[1].strip() or None
    return None


def _parse_tuned_list(stdout: str) -> tuple[str, ...]:
    profiles: list[str] = []
    for line in stdout.splitlines():
        stripped = line.strip()
        if stripped.startswith("- "):
            name = stripped[2:].split(" - ", 1)[0].strip()
            if name:
                profiles.append(name)
    return tuple(profiles)


def _parse_ppd_conf_default(content: str | None) -> str | None:
    if not content:
        return None
    in_main = False
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_main = line.lower() == "[main]"
            continue
        if in_main and line.startswith("default="):
            return line.split("=", 1)[1].strip() or None
    return None


def _parse_sysconfig_kv(content: str | None, key: str) -> str | None:
    if not content:
        return None
    prefix = f"{key}="
    found: str | None = None
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(prefix):
            val = line[len(prefix) :].strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                val = val[1:-1]
            found = val
    return found


def observe(port: SystemPort) -> HostSnapshot:
    """Observe all 5 CPU frequency policy layers from SystemPort."""
    driver = _read_stripped(port, "/sys/devices/system/cpu/cpu0/cpufreq/scaling_driver")
    intel_status = _read_stripped(port, "/sys/devices/system/cpu/intel_pstate/status")
    min_perf_pct = _read_int(port, "/sys/devices/system/cpu/intel_pstate/min_perf_pct")

    avail_raw = _read_stripped(
        port, "/sys/devices/system/cpu/cpu0/cpufreq/scaling_available_governors"
    )
    available_governors = tuple(avail_raw.split()) if avail_raw else ()

    gov_files = sorted(
        port.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_governor"),
        key=_cpu_sort_key,
    )
    governors_by_cpu: dict[str, str] = {}
    for gfile in gov_files:
        match = CPU_INDEX_RE.search(gfile)
        cpu_key = f"cpu{match.group(1)}" if match else gfile
        val = _read_stripped(port, gfile)
        if val is not None:
            governors_by_cpu[cpu_key] = val
    unique_governors = tuple(sorted(set(governors_by_cpu.values())))

    epp_files = sorted(
        port.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/energy_performance_preference"),
        key=_cpu_sort_key,
    )
    epp_set: set[str] = set()
    for efile in epp_files:
        val = _read_stripped(port, efile)
        if val is not None:
            epp_set.add(val)

    freq_files = port.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq")
    freqs: list[int] = []
    for ffile in freq_files:
        fval = _read_int(port, ffile)
        if fval is not None:
            freqs.append(fval)
    freq_min = min(freqs) if freqs else None
    freq_max = max(freqs) if freqs else None
    freq_avg = round(sum(freqs) / len(freqs)) if freqs else None

    cpufreq = CpuFreqSnapshot(
        driver=driver,
        intel_pstate_status=intel_status,
        min_perf_pct=min_perf_pct,
        available_governors=available_governors,
        governors_by_cpu=governors_by_cpu,
        unique_governors=unique_governors,
        epp_values=tuple(sorted(epp_set)),
        freq_khz_min=freq_min,
        freq_khz_avg=freq_avg,
        freq_khz_max=freq_max,
    )

    tuned_svc = _query_service(port, "tuned.service")
    active_profile = _read_stripped(port, TUNED_ACTIVE_PROFILE_PATH)
    profile_mode = _read_stripped(port, TUNED_PROFILE_MODE_PATH)
    recommended: str | None = None
    avail_profiles: tuple[str, ...] = ()
    verify_ok: bool | None = None
    if port.which("tuned-adm") is not None:
        if active_profile is None:
            act_adm = port.run(("tuned-adm", "active"))
            if act_adm.returncode == 0:
                active_profile = _parse_tuned_active(act_adm.stdout)
        rec_res = port.run(("tuned-adm", "recommend"))
        if rec_res.returncode == 0 and rec_res.stdout.strip():
            recommended = rec_res.stdout.strip().splitlines()[0].strip()
        list_res = port.run(("tuned-adm", "list"))
        if list_res.returncode == 0:
            avail_profiles = _parse_tuned_list(list_res.stdout)
        if tuned_svc.is_active:
            ver_res = port.run(("tuned-adm", "verify"))
            verify_ok = ver_res.returncode == 0

    tuned = TuneDState(
        service=tuned_svc,
        active_profile=active_profile,
        profile_mode=profile_mode,
        recommended_profile=recommended,
        available_profiles=avail_profiles,
        verify_ok=verify_ok,
    )

    ppd_svc = _query_service(port, "tuned-ppd.service")
    ppd_base = _read_stripped(port, TUNED_PPD_BASE_PATH)
    ppd_conf_default = _parse_ppd_conf_default(port.read_text(TUNED_PPD_CONF_PATH))
    dbus_present = tuple(p for p in DBUS_PPD_FILES if port.path_exists(p))
    ppd = PpdState(
        service=ppd_svc,
        base_profile=ppd_base,
        conf_default=ppd_conf_default,
        dbus_files=dbus_present,
    )

    cpupower_svc = _query_service(port, "cpupower.service")
    sysconfig_raw = port.read_text(CPUPOWER_SYSCONFIG_PATH)
    cpupower = CpupowerState(
        service=cpupower_svc,
        sysconfig_start_opts=_parse_sysconfig_kv(sysconfig_raw, "CPUPOWER_START_OPTS"),
        sysconfig_stop_opts=_parse_sysconfig_kv(sysconfig_raw, "CPUPOWER_STOP_OPTS"),
        legacy_default_exists=port.path_exists(CPUPOWER_DEFAULT_LEGACY_PATH),
    )

    guard_svc = _query_service(port, "force-cpu-performance.service")
    boot_guard = BootGuardState(
        service=guard_svc,
        script_exists=port.path_exists(BOOT_GUARD_SCRIPT_PATH),
        unit_exists=port.path_exists(BOOT_GUARD_UNIT_PATH),
    )

    return HostSnapshot(
        schema_version=SCHEMA_VERSION,
        captured_at=datetime.now(UTC).replace(microsecond=0).isoformat(),
        hostname=port.hostname(),
        os_pretty=_parse_os_pretty(port),
        kernel=port.kernel(),
        source="live",
        cpufreq=cpufreq,
        tuned=tuned,
        ppd=ppd,
        cpupower=cpupower,
        boot_guard=boot_guard,
    )


def _cpupower_target_governor(start_opts: str | None) -> str | None:
    if not start_opts:
        return None
    tokens = start_opts.split()
    for idx, tok in enumerate(tokens):
        if tok in ("-g", "--governor") and idx + 1 < len(tokens):
            return tokens[idx + 1]
        if tok.startswith("--governor="):
            return tok.split("=", 1)[1]
    return None


def diagnose(snap: HostSnapshot) -> tuple[Diagnostic, ...]:
    """Detect conflicts, drift, and risks across the 5 layers."""
    diags: list[Diagnostic] = []

    if len(snap.cpufreq.unique_governors) > 1:
        diags.append(
            Diagnostic(
                code="GOVERNOR_MIXED",
                severity="error",
                message=(
                    "CPUs have mixed governors: "
                    + ", ".join(snap.cpufreq.unique_governors)
                ),
                fix="Run `cpuperf apply --mode server-performance` to unify all CPUs.",
            )
        )

    if (snap.tuned.service.is_enabled and snap.cpupower.service.is_enabled) or (
        snap.tuned.service.is_active and snap.cpupower.service.is_active
    ):
        diags.append(
            Diagnostic(
                code="CONFLICT_DUAL_OWNER",
                severity="error",
                message="Both tuned.service and cpupower.service are enabled or active.",
                fix="Disable one owner (normally keep tuned.service and disable cpupower.service).",
            )
        )

    if not snap.tuned.service.is_enabled and not snap.cpupower.service.is_enabled:
        diags.append(
            Diagnostic(
                code="NO_POLICY_OWNER",
                severity="warning",
                message="Neither tuned.service nor cpupower.service is enabled at boot.",
                fix="Apply a managed mode such as `server-performance` or `cpupower:performance`.",
            )
        )

    if snap.boot_guard.service.is_enabled:
        tuned_non_perf = (
            snap.tuned.service.is_enabled
            and snap.tuned.active_profile is not None
            and snap.tuned.active_profile not in PERFORMANCE_TUNED_PROFILES
        )
        cpupower_gov = _cpupower_target_governor(snap.cpupower.sysconfig_start_opts)
        cpupower_non_perf = (
            snap.cpupower.service.is_enabled
            and cpupower_gov is not None
            and cpupower_gov != "performance"
        )
        if tuned_non_perf or cpupower_non_perf:
            diags.append(
                Diagnostic(
                    code="CONFLICT_BOOT_GUARD",
                    severity="warning",
                    message=(
                        "force-cpu-performance.service is enabled while primary policy "
                        "targets a non-performance governor; next reboot will force performance."
                    ),
                    fix="Disable force-cpu-performance.service before switching off performance.",
                )
            )

    if not snap.ppd.service.is_masked and snap.ppd.dbus_files:
        ppd_mismatch = (
            snap.ppd.base_profile not in (None, "performance")
            or snap.ppd.conf_default not in (None, "performance")
        )
        if snap.tuned.active_profile in PERFORMANCE_TUNED_PROFILES and ppd_mismatch:
            diags.append(
                Diagnostic(
                    code="RISK_PPD_HIJACK",
                    severity="warning",
                    message=(
                        "tuned-ppd.service is not masked and D-Bus PPD activation files exist "
                        f"(ppd_base_profile={snap.ppd.base_profile!r}, "
                        f"ppd.conf default={snap.ppd.conf_default!r})."
                    ),
                    fix="Set ppd_base_profile/ppd.conf to performance and mask tuned-ppd.service.",
                )
            )

    if snap.tuned.service.is_active and snap.tuned.verify_ok is False:
        diags.append(
            Diagnostic(
                code="TUNED_VERIFY_FAILED",
                severity="warning",
                message="`tuned-adm verify` reported mismatch with active TuneD profile.",
                fix="Inspect /var/log/tuned/tuned.log or re-apply the target mode.",
            )
        )

    if snap.cpupower.legacy_default_exists and (
        "rocky" in snap.os_pretty.lower()
        or "red hat" in snap.os_pretty.lower()
        or "alma" in snap.os_pretty.lower()
    ):
        diags.append(
            Diagnostic(
                code="LEGACY_DECOY_FILE",
                severity="info",
                message=(
                    f"{CPUPOWER_DEFAULT_LEGACY_PATH} exists but Rocky/RHEL cpupower.service "
                    f"ignores it (reads {CPUPOWER_SYSCONFIG_PATH} instead)."
                ),
                fix=(
                    f"Use {CPUPOWER_SYSCONFIG_PATH} or manage via TuneD; "
                    "legacy file may be ignored."
                ),
            )
        )

    return tuple(diags)


def guess_current_mode(snap: HostSnapshot) -> str:
    """Infer a human-readable current mode summary from a HostSnapshot."""
    if snap.tuned.service.is_enabled:
        prof = snap.tuned.active_profile or "unknown"
        if (
            prof == "throughput-performance"
            and snap.ppd.service.is_masked
            and not snap.cpupower.service.is_enabled
            and snap.boot_guard.service.is_enabled
            and snap.cpufreq.unique_governors == ("performance",)
        ):
            return "server-performance"
        if (
            prof == "balanced"
            and not snap.ppd.service.is_masked
            and not snap.boot_guard.service.is_enabled
        ):
            return "desktop-ppd"
        return f"tuned:{prof}"
    if snap.cpupower.service.is_enabled:
        gov = _cpupower_target_governor(snap.cpupower.sysconfig_start_opts) or "unknown"
        return f"cpupower:{gov}"
    return "unmanaged"


def _rewrite_ppd_conf(existing: str | None, default_value: str) -> str:
    if not existing:
        return (
            "[main]\n"
            "# The default PPD profile\n"
            f"default={default_value}\n"
            "battery_detection=true\n"
        )
    lines = existing.splitlines(keepends=True)
    out: list[str] = []
    in_main = False
    replaced = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_main and not replaced:
                out.append(f"default={default_value}\n")
                replaced = True
            in_main = stripped.lower() == "[main]"
            out.append(line)
            continue
        if in_main and stripped.startswith("default="):
            newline = "\n" if line.endswith("\n") else ""
            out.append(f"default={default_value}{newline}")
            replaced = True
            continue
        out.append(line)
    if in_main and not replaced:
        out.append(f"default={default_value}\n")
    return "".join(out)


def build_plan(
    snap: HostSnapshot,
    mode: ModeSpec,
    *,
    timestamp: str | None = None,
    include_boot_guard: bool = True,
    existing_ppd_conf: str | None = None,
) -> PolicyPlan:
    """Compute an idempotent, ordered PolicyPlan to converge snap to mode."""
    ts = timestamp or datetime.now().strftime("%Y-%m-%d-%H%M%S")
    backup_dir = f"/root/cpupower-fix-backup/{ts}"
    steps: list[PlanStep] = []
    warnings: list[str] = []

    if (
        mode.kind == "cpupower"
        and snap.cpufreq.available_governors
        and mode.target not in snap.cpufreq.available_governors
    ):
        warnings.append(
            f"Governor {mode.target!r} is not listed in available governors: "
            + ", ".join(snap.cpufreq.available_governors)
        )

    def add_backup() -> None:
        if any(s.kind == "backup" for s in steps):
            return
        steps.append(
            PlanStep(
                id="backup-state",
                kind="backup",
                description=f"Back up cpupower and TuneD files to {backup_dir}",
                path=backup_dir,
            )
        )

    def ensure_boot_guard_disabled(*, remove_files: bool) -> None:
        if snap.boot_guard.service.is_enabled or snap.boot_guard.service.is_active:
            add_backup()
            steps.append(
                PlanStep(
                    id="disable-boot-guard",
                    kind="systemctl",
                    description="Disable and stop force-cpu-performance.service",
                    command=("systemctl", "disable", "--now", "force-cpu-performance.service"),
                )
            )
        if remove_files and (snap.boot_guard.unit_exists or snap.boot_guard.script_exists):
            add_backup()
            if snap.boot_guard.unit_exists:
                steps.append(
                    PlanStep(
                        id="remove-boot-guard-unit",
                        kind="remove_file",
                        description=f"Remove {BOOT_GUARD_UNIT_PATH}",
                        path=BOOT_GUARD_UNIT_PATH,
                    )
                )
            if snap.boot_guard.script_exists:
                steps.append(
                    PlanStep(
                        id="remove-boot-guard-script",
                        kind="remove_file",
                        description=f"Remove {BOOT_GUARD_SCRIPT_PATH}",
                        path=BOOT_GUARD_SCRIPT_PATH,
                    )
                )
            steps.append(
                PlanStep(
                    id="daemon-reload-guard",
                    kind="systemctl",
                    description="Reload systemd unit configuration",
                    command=("systemctl", "daemon-reload"),
                )
            )

    def ensure_ppd_masked(default_val: str = "performance") -> None:
        if snap.ppd.base_profile != default_val:
            add_backup()
            steps.append(
                PlanStep(
                    id="write-ppd-base",
                    kind="write_file",
                    description=f"Set {TUNED_PPD_BASE_PATH} to {default_val}",
                    path=TUNED_PPD_BASE_PATH,
                    content=f"{default_val}\n",
                    mode_bits=0o644,
                )
            )
        if snap.ppd.conf_default != default_val:
            add_backup()
            steps.append(
                PlanStep(
                    id="write-ppd-conf",
                    kind="write_file",
                    description=f"Set default={default_val} in {TUNED_PPD_CONF_PATH}",
                    path=TUNED_PPD_CONF_PATH,
                    content=_rewrite_ppd_conf(existing_ppd_conf, default_val),
                    mode_bits=0o644,
                )
            )
        if not snap.ppd.service.is_masked:
            add_backup()
            if snap.ppd.service.is_active or snap.ppd.service.is_enabled:
                steps.append(
                    PlanStep(
                        id="disable-tuned-ppd",
                        kind="systemctl",
                        description="Disable and stop tuned-ppd.service",
                        command=("systemctl", "disable", "--now", "tuned-ppd.service"),
                    )
                )
            steps.append(
                PlanStep(
                    id="mask-tuned-ppd",
                    kind="systemctl",
                    description="Mask tuned-ppd.service to block D-Bus profile resets",
                    command=("systemctl", "mask", "tuned-ppd.service"),
                )
            )

    def ensure_cpupower_disabled(desired_gov: str = "performance") -> None:
        desired_start = f"frequency-set -g {desired_gov}"
        if (
            snap.cpupower.sysconfig_start_opts != desired_start
            or snap.cpupower.sysconfig_stop_opts != ""
        ):
            add_backup()
            steps.append(
                PlanStep(
                    id="write-sysconfig-cpupower",
                    kind="write_file",
                    description=f"Write {CPUPOWER_SYSCONFIG_PATH} (stop neutralized)",
                    path=CPUPOWER_SYSCONFIG_PATH,
                    content=(
                        "# Managed by cpuperf-tui\n"
                        f'CPUPOWER_START_OPTS="{desired_start}"\n'
                        'CPUPOWER_STOP_OPTS=""\n'
                    ),
                    mode_bits=0o644,
                )
            )
        if snap.cpupower.service.is_enabled or snap.cpupower.service.is_active:
            add_backup()
            steps.append(
                PlanStep(
                    id="disable-cpupower",
                    kind="systemctl",
                    description="Disable and stop cpupower.service (TuneD owns policy)",
                    command=("systemctl", "disable", "--now", "cpupower.service"),
                )
            )

    if mode.kind in ("server-performance", "tuned"):
        target_profile = mode.target
        ensure_cpupower_disabled("performance" if mode.is_performance_like else "schedutil")
        ensure_ppd_masked("performance")

        if not snap.tuned.service.is_enabled or not snap.tuned.service.is_active:
            add_backup()
            steps.append(
                PlanStep(
                    id="enable-tuned",
                    kind="systemctl",
                    description="Enable and start tuned.service",
                    command=("systemctl", "enable", "--now", "tuned.service"),
                )
            )
        if snap.tuned.active_profile != target_profile:
            add_backup()
            steps.append(
                PlanStep(
                    id="set-tuned-profile",
                    kind="tuned_adm",
                    description=f"Switch TuneD profile to {target_profile}",
                    command=("tuned-adm", "profile", target_profile),
                )
            )
        if mode.kind == "server-performance" and include_boot_guard:
            if not snap.boot_guard.script_exists:
                add_backup()
                steps.append(
                    PlanStep(
                        id="install-boot-guard-script",
                        kind="write_file",
                        description=f"Install {BOOT_GUARD_SCRIPT_PATH}",
                        path=BOOT_GUARD_SCRIPT_PATH,
                        content=BOOT_GUARD_SCRIPT_CONTENT,
                        mode_bits=0o755,
                    )
                )
            if not snap.boot_guard.unit_exists:
                add_backup()
                steps.append(
                    PlanStep(
                        id="install-boot-guard-unit",
                        kind="write_file",
                        description=f"Install {BOOT_GUARD_UNIT_PATH}",
                        path=BOOT_GUARD_UNIT_PATH,
                        content=BOOT_GUARD_UNIT_CONTENT,
                        mode_bits=0o644,
                    )
                )
                steps.append(
                    PlanStep(
                        id="daemon-reload-guard",
                        kind="systemctl",
                        description="Reload systemd unit configuration",
                        command=("systemctl", "daemon-reload"),
                    )
                )
            if not snap.boot_guard.service.is_enabled or not snap.boot_guard.service.is_active:
                add_backup()
                steps.append(
                    PlanStep(
                        id="enable-boot-guard",
                        kind="systemctl",
                        description="Enable and run force-cpu-performance.service",
                        command=("systemctl", "enable", "--now", "force-cpu-performance.service"),
                    )
                )
        elif not mode.is_performance_like:
            ensure_boot_guard_disabled(remove_files=False)
        elif mode.kind == "server-performance" and not include_boot_guard:
            ensure_boot_guard_disabled(remove_files=False)

        if mode.is_performance_like and snap.cpufreq.unique_governors != ("performance",):
            steps.append(
                PlanStep(
                    id="force-sysfs-performance",
                    kind="sysfs",
                    description="Set all CPU scaling_governor entries to performance",
                    path="performance",
                )
            )

    elif mode.kind == "cpupower":
        ensure_boot_guard_disabled(remove_files=False)
        ensure_ppd_masked("performance")
        if snap.tuned.service.is_enabled or snap.tuned.service.is_active:
            add_backup()
            steps.append(
                PlanStep(
                    id="disable-tuned",
                    kind="systemctl",
                    description="Disable and stop tuned.service (cpupower owns policy)",
                    command=("systemctl", "disable", "--now", "tuned.service"),
                )
            )
        desired_start = f"frequency-set -g {mode.target}"
        if (
            snap.cpupower.sysconfig_start_opts != desired_start
            or snap.cpupower.sysconfig_stop_opts != ""
        ):
            add_backup()
            steps.append(
                PlanStep(
                    id="write-sysconfig-cpupower",
                    kind="write_file",
                    description=f"Configure {CPUPOWER_SYSCONFIG_PATH} for {mode.target}",
                    path=CPUPOWER_SYSCONFIG_PATH,
                    content=(
                        "# Managed by cpuperf-tui\n"
                        f'CPUPOWER_START_OPTS="{desired_start}"\n'
                        'CPUPOWER_STOP_OPTS=""\n'
                    ),
                    mode_bits=0o644,
                )
            )
        if not snap.cpupower.service.is_enabled or not snap.cpupower.service.is_active:
            add_backup()
            steps.append(
                PlanStep(
                    id="enable-cpupower",
                    kind="systemctl",
                    description="Enable and start cpupower.service",
                    command=("systemctl", "enable", "--now", "cpupower.service"),
                )
            )
        if snap.cpufreq.unique_governors != (mode.target,):
            steps.append(
                PlanStep(
                    id="apply-cpupower-now",
                    kind="sysfs",
                    description=f"Apply governor {mode.target} immediately via cpupower",
                    command=("cpupower", "frequency-set", "-g", mode.target),
                    path=mode.target,
                )
            )

    elif mode.kind == "desktop-ppd":
        ensure_boot_guard_disabled(remove_files=True)
        ensure_cpupower_disabled("schedutil")
        if snap.ppd.service.is_masked:
            add_backup()
            steps.append(
                PlanStep(
                    id="unmask-tuned-ppd",
                    kind="systemctl",
                    description="Unmask tuned-ppd.service for desktop power profiles",
                    command=("systemctl", "unmask", "tuned-ppd.service"),
                )
            )
        if snap.ppd.base_profile != "balanced":
            add_backup()
            steps.append(
                PlanStep(
                    id="write-ppd-base",
                    kind="write_file",
                    description=f"Set {TUNED_PPD_BASE_PATH} to balanced",
                    path=TUNED_PPD_BASE_PATH,
                    content="balanced\n",
                    mode_bits=0o644,
                )
            )
        if snap.ppd.conf_default != "balanced":
            add_backup()
            steps.append(
                PlanStep(
                    id="write-ppd-conf",
                    kind="write_file",
                    description=f"Set default=balanced in {TUNED_PPD_CONF_PATH}",
                    path=TUNED_PPD_CONF_PATH,
                    content=_rewrite_ppd_conf(existing_ppd_conf, "balanced"),
                    mode_bits=0o644,
                )
            )
        if not snap.tuned.service.is_enabled or not snap.tuned.service.is_active:
            add_backup()
            steps.append(
                PlanStep(
                    id="enable-tuned",
                    kind="systemctl",
                    description="Enable and start tuned.service",
                    command=("systemctl", "enable", "--now", "tuned.service"),
                )
            )
        if snap.tuned.active_profile != "balanced":
            add_backup()
            steps.append(
                PlanStep(
                    id="set-tuned-profile",
                    kind="tuned_adm",
                    description="Switch TuneD profile to balanced",
                    command=("tuned-adm", "profile", "balanced"),
                )
            )

    return PolicyPlan(
        mode=mode,
        current_mode_guess=guess_current_mode(snap),
        steps=tuple(steps),
        noop=(len(steps) == 0),
        warnings=tuple(warnings),
        backup_dir=backup_dir,
    )


def _execute_step(port: SystemPort, step: PlanStep) -> CommandResult:
    if step.kind == "backup":
        backup_root = step.path or "/root/cpupower-fix-backup/latest"
        targets = (
            (CPUPOWER_SYSCONFIG_PATH, f"{backup_root}/cpupower.sysconfig"),
            (TUNED_ACTIVE_PROFILE_PATH, f"{backup_root}/tuned.active_profile"),
            (TUNED_PPD_BASE_PATH, f"{backup_root}/tuned.ppd_base_profile"),
            (TUNED_PPD_CONF_PATH, f"{backup_root}/tuned.ppd.conf"),
            (BOOT_GUARD_UNIT_PATH, f"{backup_root}/force-cpu-performance.service"),
            (BOOT_GUARD_SCRIPT_PATH, f"{backup_root}/force-cpu-performance"),
        )
        for src, dst in targets:
            res = port.copy_backup(src, dst)
            if res.returncode != 0:
                return res
        return CommandResult(0, "", "")

    if step.kind == "write_file":
        if step.path is None or step.content is None:
            return CommandResult(1, "", "Missing path or content for write_file step.")
        return port.write_text(step.path, step.content, mode=step.mode_bits or 0o644)

    if step.kind == "remove_file":
        if step.path is None:
            return CommandResult(1, "", "Missing path for remove_file step.")
        return port.remove_file(step.path)

    if step.kind in ("systemctl", "tuned_adm"):
        if not step.command:
            return CommandResult(1, "", f"Missing command for {step.kind} step.")
        return port.run(step.command, privileged=True)

    if step.kind == "sysfs":
        if step.command:
            return port.run(step.command, privileged=True)
        gov = step.path or "performance"
        gov_files = port.glob("/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_governor")
        for gfile in gov_files:
            res = port.write_text(gfile, f"{gov}\n", mode=0o644)
            if res.returncode != 0:
                return res
        if gov == "performance":
            epp_files = port.glob(
                "/sys/devices/system/cpu/cpu[0-9]*/cpufreq/energy_performance_preference"
            )
            for efile in epp_files:
                port.write_text(efile, "performance\n", mode=0o644)
            min_perf = "/sys/devices/system/cpu/intel_pstate/min_perf_pct"
            if port.path_exists(min_perf):
                port.write_text(min_perf, "100\n", mode=0o644)
        return CommandResult(0, "", "")

    return CommandResult(1, "", f"Unknown plan step kind: {step.kind}")


def apply_plan(port: SystemPort, plan: PolicyPlan) -> ApplyResult:
    """Execute a PolicyPlan sequentially against SystemPort and re-observe state."""
    completed: list[str] = []
    for step in plan.steps:
        res = _execute_step(port, step)
        if res.returncode != 0:
            err = res.stderr.strip() or res.stdout.strip() or f"exit {res.returncode}"
            after = observe(port)
            return ApplyResult(
                mode=plan.mode,
                ok=False,
                backup_dir=plan.backup_dir,
                completed_steps=tuple(completed),
                failed_step=step.id,
                error_message=err,
                after_snapshot=after,
                diagnostics_after=diagnose(after),
            )
        completed.append(step.id)

    after = observe(port)
    diags = diagnose(after)
    return ApplyResult(
        mode=plan.mode,
        ok=True,
        backup_dir=plan.backup_dir,
        completed_steps=tuple(completed),
        failed_step=None,
        error_message=None,
        after_snapshot=after,
        diagnostics_after=diags,
    )


def verify_snapshot(
    snap: HostSnapshot,
    expect: ModeSpec,
    *,
    include_boot_guard: bool = True,
) -> tuple[bool, tuple[Diagnostic, ...]]:
    """Verify whether HostSnapshot satisfies the expected mode with zero blocking issues."""
    diags = diagnose(snap)
    plan = build_plan(snap, expect, include_boot_guard=include_boot_guard)
    issues = list(diags)

    if not plan.noop:
        issues.append(
            Diagnostic(
                code="DRIFT_FROM_EXPECTED_MODE",
                severity="error",
                message=(
                    f"Host differs from expected mode {expect.raw!r} "
                    f"({len(plan.steps)} remediation step(s) needed)."
                ),
                fix=f"Run `cpuperf plan --mode {expect.raw}` to inspect required changes.",
            )
        )

    expected_gov: str | None = None
    if expect.kind == "server-performance":
        expected_gov = "performance"
    elif expect.kind == "cpupower":
        expected_gov = expect.target

    if expected_gov is not None and snap.cpufreq.unique_governors != (expected_gov,):
        issues.append(
            Diagnostic(
                code="GOVERNOR_MISMATCH",
                severity="error",
                message=(
                    f"Expected governor {expected_gov!r}, observed "
                    f"{list(snap.cpufreq.unique_governors)}."
                ),
                fix=f"Run `cpuperf apply --mode {expect.raw}`.",
            )
        )

    blocking = any(
        d.severity == "error" or d.code in ("CONFLICT_BOOT_GUARD", "RISK_PPD_HIJACK")
        for d in issues
    )
    return (not blocking and plan.noop), tuple(issues)


def diff_snapshots(before: HostSnapshot, after: HostSnapshot) -> SnapshotDiff:
    """Compare key fields across all 5 layers between two snapshots."""
    pairs: tuple[tuple[str, object, object], ...] = (
        ("cpufreq.driver", before.cpufreq.driver, after.cpufreq.driver),
        (
            "cpufreq.intel_pstate_status",
            before.cpufreq.intel_pstate_status,
            after.cpufreq.intel_pstate_status,
        ),
        ("cpufreq.min_perf_pct", before.cpufreq.min_perf_pct, after.cpufreq.min_perf_pct),
        (
            "cpufreq.unique_governors",
            list(before.cpufreq.unique_governors),
            list(after.cpufreq.unique_governors),
        ),
        ("cpufreq.epp_values", list(before.cpufreq.epp_values), list(after.cpufreq.epp_values)),
        (
            "tuned.service.enabled_state",
            before.tuned.service.enabled_state,
            after.tuned.service.enabled_state,
        ),
        (
            "tuned.service.active_state",
            before.tuned.service.active_state,
            after.tuned.service.active_state,
        ),
        ("tuned.active_profile", before.tuned.active_profile, after.tuned.active_profile),
        ("tuned.verify_ok", before.tuned.verify_ok, after.tuned.verify_ok),
        (
            "ppd.service.enabled_state",
            before.ppd.service.enabled_state,
            after.ppd.service.enabled_state,
        ),
        ("ppd.base_profile", before.ppd.base_profile, after.ppd.base_profile),
        ("ppd.conf_default", before.ppd.conf_default, after.ppd.conf_default),
        (
            "cpupower.service.enabled_state",
            before.cpupower.service.enabled_state,
            after.cpupower.service.enabled_state,
        ),
        (
            "cpupower.sysconfig_start_opts",
            before.cpupower.sysconfig_start_opts,
            after.cpupower.sysconfig_start_opts,
        ),
        (
            "cpupower.sysconfig_stop_opts",
            before.cpupower.sysconfig_stop_opts,
            after.cpupower.sysconfig_stop_opts,
        ),
        (
            "boot_guard.service.enabled_state",
            before.boot_guard.service.enabled_state,
            after.boot_guard.service.enabled_state,
        ),
        (
            "boot_guard.service.active_state",
            before.boot_guard.service.active_state,
            after.boot_guard.service.active_state,
        ),
        (
            "boot_guard.script_exists",
            before.boot_guard.script_exists,
            after.boot_guard.script_exists,
        ),
        ("boot_guard.unit_exists", before.boot_guard.unit_exists, after.boot_guard.unit_exists),
    )
    changes = tuple(
        FieldChange(field=name, before=bval, after=aval)
        for name, bval, aval in pairs
        if bval != aval
    )
    return SnapshotDiff(
        before_captured_at=before.captured_at,
        after_captured_at=after.captured_at,
        changes=changes,
    )
