"""Immutable data models for CPU frequency policy inspection, planning, and diffing."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal

from . import SCHEMA_VERSION

Severity = Literal["error", "warning", "info"]
SnapshotSource = Literal["live", "fixture"]
ModeKind = Literal["server-performance", "tuned", "cpupower", "desktop-ppd"]
StepKind = Literal[
    "backup",
    "write_file",
    "remove_file",
    "systemctl",
    "tuned_adm",
    "sysfs",
    "verify",
]


@dataclass(frozen=True)
class CpuFreqSnapshot:
    """Kernel cpufreq / intel_pstate state across online CPUs."""

    driver: str | None
    intel_pstate_status: str | None
    min_perf_pct: int | None
    available_governors: tuple[str, ...]
    governors_by_cpu: dict[str, str]
    unique_governors: tuple[str, ...]
    epp_values: tuple[str, ...]
    freq_khz_min: int | None
    freq_khz_avg: int | None
    freq_khz_max: int | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CpuFreqSnapshot:
        return cls(
            driver=raw.get("driver"),
            intel_pstate_status=raw.get("intel_pstate_status"),
            min_perf_pct=raw.get("min_perf_pct"),
            available_governors=tuple(raw.get("available_governors", ())),
            governors_by_cpu=dict(raw.get("governors_by_cpu", {})),
            unique_governors=tuple(raw.get("unique_governors", ())),
            epp_values=tuple(raw.get("epp_values", ())),
            freq_khz_min=raw.get("freq_khz_min"),
            freq_khz_avg=raw.get("freq_khz_avg"),
            freq_khz_max=raw.get("freq_khz_max"),
        )


@dataclass(frozen=True)
class ServiceState:
    """Systemd unit enablement and runtime activity state."""

    name: str
    enabled_state: str
    active_state: str

    @property
    def is_enabled(self) -> bool:
        return self.enabled_state in ("enabled", "enabled-runtime", "static", "alias")

    @property
    def is_active(self) -> bool:
        return self.active_state == "active"

    @property
    def is_masked(self) -> bool:
        return self.enabled_state in ("masked", "masked-runtime")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ServiceState:
        return cls(
            name=str(raw["name"]),
            enabled_state=str(raw.get("enabled_state", "unknown")),
            active_state=str(raw.get("active_state", "unknown")),
        )


@dataclass(frozen=True)
class TuneDState:
    """TuneD daemon and active profile state."""

    service: ServiceState
    active_profile: str | None
    profile_mode: str | None
    recommended_profile: str | None
    available_profiles: tuple[str, ...]
    verify_ok: bool | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "service": self.service.to_dict(),
            "active_profile": self.active_profile,
            "profile_mode": self.profile_mode,
            "recommended_profile": self.recommended_profile,
            "available_profiles": list(self.available_profiles),
            "verify_ok": self.verify_ok,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> TuneDState:
        return cls(
            service=ServiceState.from_dict(raw["service"]),
            active_profile=raw.get("active_profile"),
            profile_mode=raw.get("profile_mode"),
            recommended_profile=raw.get("recommended_profile"),
            available_profiles=tuple(raw.get("available_profiles", ())),
            verify_ok=raw.get("verify_ok"),
        )


@dataclass(frozen=True)
class PpdState:
    """TuneD Power Profiles Daemon compatibility bridge state."""

    service: ServiceState
    base_profile: str | None
    conf_default: str | None
    dbus_files: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "service": self.service.to_dict(),
            "base_profile": self.base_profile,
            "conf_default": self.conf_default,
            "dbus_files": list(self.dbus_files),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PpdState:
        return cls(
            service=ServiceState.from_dict(raw["service"]),
            base_profile=raw.get("base_profile"),
            conf_default=raw.get("conf_default"),
            dbus_files=tuple(raw.get("dbus_files", ())),
        )


@dataclass(frozen=True)
class CpupowerState:
    """cpupower systemd unit and sysconfig/legacy file state."""

    service: ServiceState
    sysconfig_start_opts: str | None
    sysconfig_stop_opts: str | None
    legacy_default_exists: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "service": self.service.to_dict(),
            "sysconfig_start_opts": self.sysconfig_start_opts,
            "sysconfig_stop_opts": self.sysconfig_stop_opts,
            "legacy_default_exists": self.legacy_default_exists,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> CpupowerState:
        return cls(
            service=ServiceState.from_dict(raw["service"]),
            sysconfig_start_opts=raw.get("sysconfig_start_opts"),
            sysconfig_stop_opts=raw.get("sysconfig_stop_opts"),
            legacy_default_exists=bool(raw.get("legacy_default_exists", False)),
        )


@dataclass(frozen=True)
class BootGuardState:
    """Late-boot force-cpu-performance systemd guard state."""

    service: ServiceState
    script_exists: bool
    unit_exists: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "service": self.service.to_dict(),
            "script_exists": self.script_exists,
            "unit_exists": self.unit_exists,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BootGuardState:
        return cls(
            service=ServiceState.from_dict(raw["service"]),
            script_exists=bool(raw.get("script_exists", False)),
            unit_exists=bool(raw.get("unit_exists", False)),
        )


@dataclass(frozen=True)
class HostSnapshot:
    """Complete 5-layer CPU frequency policy snapshot of a Linux host."""

    schema_version: int
    captured_at: str
    hostname: str
    os_pretty: str
    kernel: str
    source: SnapshotSource
    cpufreq: CpuFreqSnapshot
    tuned: TuneDState
    ppd: PpdState
    cpupower: CpupowerState
    boot_guard: BootGuardState

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "captured_at": self.captured_at,
            "hostname": self.hostname,
            "os_pretty": self.os_pretty,
            "kernel": self.kernel,
            "source": self.source,
            "cpufreq": self.cpufreq.to_dict(),
            "tuned": self.tuned.to_dict(),
            "ppd": self.ppd.to_dict(),
            "cpupower": self.cpupower.to_dict(),
            "boot_guard": self.boot_guard.to_dict(),
        }

    @classmethod
    def from_dict(
        cls,
        raw: dict[str, Any],
        *,
        source_override: SnapshotSource | None = None,
    ) -> HostSnapshot:
        schema = int(raw.get("schema_version", SCHEMA_VERSION))
        if schema != SCHEMA_VERSION:
            raise ValueError(f"Unsupported snapshot schema_version: {schema}")
        source: SnapshotSource = (
            source_override
            if source_override is not None
            else ("fixture" if raw.get("source") == "fixture" else "live")
        )
        return cls(
            schema_version=schema,
            captured_at=str(raw.get("captured_at", "")),
            hostname=str(raw.get("hostname", "unknown")),
            os_pretty=str(raw.get("os_pretty", "unknown")),
            kernel=str(raw.get("kernel", "unknown")),
            source=source,
            cpufreq=CpuFreqSnapshot.from_dict(raw["cpufreq"]),
            tuned=TuneDState.from_dict(raw["tuned"]),
            ppd=PpdState.from_dict(raw["ppd"]),
            cpupower=CpupowerState.from_dict(raw["cpupower"]),
            boot_guard=BootGuardState.from_dict(raw["boot_guard"]),
        )


@dataclass(frozen=True)
class Diagnostic:
    """Detected drift, conflict, or informational hint."""

    code: str
    severity: Severity
    message: str
    fix: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ModeSpec:
    """Declarative target CPU frequency policy mode."""

    raw: str
    kind: ModeKind
    target: str
    is_performance_like: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PlanStep:
    """Single deterministic remediation or configuration step."""

    id: str
    kind: StepKind
    description: str
    command: tuple[str, ...] = ()
    path: str | None = None
    content: str | None = None
    mode_bits: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "description": self.description,
            "command": list(self.command),
            "path": self.path,
            "content": self.content,
            "mode_bits": self.mode_bits,
        }


@dataclass(frozen=True)
class PolicyPlan:
    """Ordered plan to converge a host snapshot to a target mode."""

    mode: ModeSpec
    current_mode_guess: str
    steps: tuple[PlanStep, ...]
    noop: bool
    warnings: tuple[str, ...]
    backup_dir: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode.to_dict(),
            "current_mode_guess": self.current_mode_guess,
            "noop": self.noop,
            "backup_dir": self.backup_dir,
            "warnings": list(self.warnings),
            "steps": [step.to_dict() for step in self.steps],
        }


@dataclass(frozen=True)
class ApplyResult:
    """Execution outcome after running a PolicyPlan."""

    mode: ModeSpec
    ok: bool
    backup_dir: str
    completed_steps: tuple[str, ...]
    failed_step: str | None
    error_message: str | None
    after_snapshot: HostSnapshot | None
    diagnostics_after: tuple[Diagnostic, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode.to_dict(),
            "ok": self.ok,
            "backup_dir": self.backup_dir,
            "completed_steps": list(self.completed_steps),
            "failed_step": self.failed_step,
            "error_message": self.error_message,
            "after_snapshot": (
                self.after_snapshot.to_dict() if self.after_snapshot is not None else None
            ),
            "diagnostics_after": [d.to_dict() for d in self.diagnostics_after],
        }


@dataclass(frozen=True)
class FieldChange:
    """Single changed attribute between two HostSnapshots."""

    field: str
    before: Any
    after: Any

    def to_dict(self) -> dict[str, Any]:
        return {"field": self.field, "before": self.before, "after": self.after}


@dataclass(frozen=True)
class SnapshotDiff:
    """Structured diff between two HostSnapshots."""

    before_captured_at: str
    after_captured_at: str
    changes: tuple[FieldChange, ...]

    @property
    def identical(self) -> bool:
        return len(self.changes) == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "before_captured_at": self.before_captured_at,
            "after_captured_at": self.after_captured_at,
            "identical": self.identical,
            "changes": [c.to_dict() for c in self.changes],
        }
