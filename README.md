<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/hero-light.svg">
    <img src="./assets/readme/hero-light.svg" width="100%" alt="cpuperf-tui: five-layer Linux CPU frequency policy inspector, planner, and TUI">
  </picture>
</p>

<p align="center"><strong>English</strong> · <a href="./README.ko.md">한국어</a></p>

`cpuperf-tui` inspects, plans, verifies, and applies Linux CPU frequency policy across all five interacting layers from one CLI or Textual TUI. It stops `tuned-ppd` D-Bus activation from resetting `performance` back to `schedutil` and prevents `force-cpu-performance.service` from overriding non-`performance` modes on reboot.

## How it works

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/how-it-works-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/how-it-works-light.svg">
    <img src="./assets/readme/how-it-works-light.svg" width="100%" alt="cpuperf-tui workflow across CLI/TUI, pure domain core, safety gates, and SystemPort host layers">
  </picture>
</p>

Every command reads host state through `SystemPort` into a five-layer `HostSnapshot`, diagnoses drift and service conflicts in pure domain code, and builds an idempotent `PolicyPlan` before touching the host. A live `apply` first backs up existing TuneD, `cpupower`, and boot-guard files under `/root/cpupower-fix-backup/`, then runs the plan steps and reads host state again. With `--offline`, commands bind `SnapshotReadOnlyPort` and inspect or plan against saved JSON snapshots without root access or host writes.

Managed layers:

1. **Kernel sysfs**: `scaling_driver`, `intel_pstate` (`status`, `min_perf_pct`), `scaling_governor`, `energy_performance_preference`, and per-CPU `scaling_cur_freq`.
2. **TuneD (SSOT)**: `tuned.service`, `/etc/tuned/active_profile`, `/etc/tuned/profile_mode`, and `tuned-adm verify`.
3. **TuneD-PPD bridge**: `tuned-ppd.service` (`masked` status), `/etc/tuned/ppd_base_profile`, `/etc/tuned/ppd.conf`, and D-Bus activation files.
4. **cpupower**: `cpupower.service`, `/etc/sysconfig/cpupower`, and legacy `/etc/default/cpupower` detection.
5. **Boot guard**: `force-cpu-performance.service` and `/usr/local/sbin/force-cpu-performance`.

## Quickstart

Install the `cpuperf` and `cpuperf-tui` commands globally with `uv tool`, inspect the five layers, and verify the active policy:

```bash
uv tool install git+https://github.com/vimkim/cpuperf-tui
cpuperf status
cpuperf verify --expect server-performance
```

From a local checkout, use the interactive `just` menu or run individual recipes directly:

```bash
just --choose
# Or run recipes directly:
just sync
just status
just tui
just install
```

## Example output

Inspect a saved Rocky Linux 9.6 fixture and preview the remediation plan without root privileges:

```bash
cpuperf status --offline tests/fixtures/rocky9_ppd_hijack.json
```

```text
Host: server-01 (Rocky Linux 9.6 (Blue Onyx); kernel 5.14.0-570.30.1.el9_6.x86_64 (x86_64); source=fixture)
CPUfreq: driver=intel_cpufreq intel_pstate=passive governors=[schedutil] (2 CPUs) freq=[min 800 / avg 1200 / max 2100 MHz]
Mode guess: desktop-ppd

5-Layer Ownership:
  1. tuned.service      : enabled / active (profile=balanced, recommend=throughput-performance, verify=True)
  2. tuned-ppd.service  : static / active (ppd_base=balanced, ppd.conf=balanced)
  3. cpupower.service   : disabled / inactive (start='frequency-set -g performance', legacy_default=True)
  4. boot-guard.service : not-found / inactive (unit=False, script=False)
  5. kernel sysfs       : governors=[schedutil], epp=[], min_perf_pct=20

Diagnostics:
  [INFO] LEGACY_DECOY_FILE: /etc/default/cpupower exists but Rocky/RHEL cpupower.service ignores it (reads /etc/sysconfig/cpupower instead).
         Fix: Use /etc/sysconfig/cpupower or manage via TuneD; legacy file may be ignored.
```

```bash
cpuperf plan --mode server-performance --offline tests/fixtures/rocky9_ppd_hijack.json
```

```text
Target mode : server-performance
Current guess: desktop-ppd
Backup dir  : /root/cpupower-fix-backup/2026-12-08-205154
Planned steps (11):
  1. [backup] Back up cpupower and TuneD files to /root/cpupower-fix-backup/2026-12-08-205154
  2. [write_file] Set /etc/tuned/ppd_base_profile to performance
  3. [write_file] Set default=performance in /etc/tuned/ppd.conf
  4. [systemctl] Disable and stop tuned-ppd.service -> systemctl disable --now tuned-ppd.service
  5. [systemctl] Mask tuned-ppd.service to block D-Bus profile resets -> systemctl mask tuned-ppd.service
  6. [tuned_adm] Switch TuneD profile to throughput-performance -> tuned-adm profile throughput-performance
  7. [write_file] Install /usr/local/sbin/force-cpu-performance
  8. [write_file] Install /etc/systemd/system/force-cpu-performance.service
  9. [systemctl] Reload systemd unit configuration -> systemctl daemon-reload
  10. [systemctl] Enable and run force-cpu-performance.service -> systemctl enable --now force-cpu-performance.service
  11. [sysfs] Set all CPU scaling_governor entries to performance
```

## Usage and configuration

### Target modes

| Mode | TuneD | `tuned-ppd` | `cpupower.service` | `force-cpu-performance` |
|---|---|---|---|---|
| `server-performance` | `throughput-performance` | `masked` (`performance`) | `disabled` | `enabled` |
| `tuned:<perf-profile>` | `<profile>` | `masked` (`performance`) | `disabled` | preserved |
| `tuned:<non-perf>` | `<profile>` (for example `balanced`) | `masked` (`performance`) | `disabled` | automatically `disabled` |
| `cpupower:<gov>` | `disabled` | `masked` (`performance`) | `enabled` | automatically `disabled` |
| `desktop-ppd` | `balanced` | `unmasked` (`balanced`) | `disabled` | disabled and removed |

### CLI commands

```text
cpuperf status [--json | --plain] [--no-color] [--offline PATH]
cpuperf plan [--mode MODE] [--no-boot-guard] [--json | --plain] [--no-color] [--offline PATH]
cpuperf apply --mode MODE [--yes] [--no-input] [--no-boot-guard] [--json | --plain] [--no-color]
cpuperf verify [--expect MODE] [--no-boot-guard] [--json | --plain] [--no-color] [--offline PATH]
cpuperf collect [-o PATH] [--json | --plain] [--no-color]
cpuperf diff BEFORE.json AFTER.json [--json | --plain] [--no-color]
cpuperf tui [--offline PATH]
cpuperf --version
```

### Stream and exit code contract

- `stdout` receives structured data only (`--json` emits `{"ok": true, "schema_version": 1, "data": ...}`).
- `stderr` receives diagnostics, progress, prompts, and errors (`--json` failures write `{"ok": false, "error": {"code", "message", "fix"}}` on the final non-empty `stderr` line and leave `stdout` empty).

| Exit code | Meaning |
|---|---|
| `0` | Success or verification passed |
| `1` | Domain, apply, or verification failure |
| `2` | Invalid CLI usage or non-interactive `apply` without `--yes` |
| `78` | Unreadable or invalid fixture, config, or output path |
| `130` | Interrupted (`SIGINT`) |

### TUI keybindings

| Key | Action |
|---|---|
| `↑` / `↓` | Select target mode and refresh live plan preview |
| `a` | Open confirmation modal and apply selected mode (suspends TUI for `sudo` if needed; disabled with `--offline`) |
| `v` | Verify current snapshot against highlighted mode |
| `c` | Save snapshot to `collected-YYYYMMDD-HHMMSS.json` |
| `r` | Refresh live host state |
| `q` | Quit |

## Development and license

`src/cpuperf_tui/core.py` keeps domain logic pure by isolating every OS and subprocess call behind `SystemPort`, so `pytest` tests mutations against in-memory fakes without modifying a live host.

```bash
just check
just status --offline tests/fixtures/rocky9_ppd_hijack.json
just plan --mode tuned:balanced --offline tests/fixtures/rocky9_healthy.json
just readme-diagrams
```

- `just check` runs `uv lock --check`, `ruff check src tests`, `mypy`, and `pytest`.
- `just readme-diagrams` regenerates `assets/readme/how-it-works-light.svg` and `assets/readme/how-it-works-dark.svg` from `assets/readme/source/how-it-works.json` using Archify.

Licensed under the MIT License. See [LICENSE](./LICENSE).
