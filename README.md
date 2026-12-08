# cpuperf-tui

Inspect, diagnose, plan, verify, and safely manage Linux CPU frequency policy across all 5 interacting layers:

1. **Kernel sysfs**: `scaling_driver`, `intel_pstate`, `scaling_governor`, `energy_performance_preference`, per-CPU frequencies
2. **TuneD (SSOT)**: `tuned.service`, `/etc/tuned/active_profile`, `tuned-adm verify`
3. **TuneD-PPD bridge**: `tuned-ppd.service` (`masked` status), `/etc/tuned/ppd_base_profile`, `/etc/tuned/ppd.conf`, D-Bus activation files
4. **cpupower**: `cpupower.service`, `/etc/sysconfig/cpupower`, legacy `/etc/default/cpupower` detection
5. **Boot guard**: `force-cpu-performance.service` and `/usr/local/sbin/force-cpu-performance`

Built to eliminate silent `performance` -> `schedutil` resets caused by `tuned-ppd` D-Bus activation and prevent `force-cpu-performance.service` from silently overriding intentional non-`performance` mode switches on reboot.

## Quick Start

```bash
just sync
just status
just verify --expect server-performance
just tui
```

Install globally via `uv tool`:

```bash
uv tool install git+https://github.com/vimkim/cpuperf-tui
# or from a local checkout:
just install
cpuperf status
```

## Target Modes

| Mode | TuneD | `tuned-ppd` | `cpupower.service` | `force-cpu-performance` |
|---|---|---|---|---|
| `server-performance` | `throughput-performance` | `masked` (`performance`) | `disabled` | `enabled` |
| `tuned:<perf-profile>` | `<profile>` | `masked` (`performance`) | `disabled` | preserved |
| `tuned:<non-perf>` | `<profile>` (e.g. `balanced`) | `masked` (`performance`) | `disabled` | automatically `disabled` |
| `cpupower:<gov>` | `disabled` | `masked` (`performance`) | `enabled` | automatically `disabled` |
| `desktop-ppd` | `balanced` | `unmasked` (`balanced`) | `disabled` | disabled & removed |

## CLI Commands

- `cpuperf status [--json | --plain] [--offline PATH]`
- `cpuperf plan --mode <MODE> [--no-boot-guard] [--json | --plain] [--offline PATH]`
- `cpuperf apply --mode <MODE> [--yes] [--no-boot-guard] [--no-input] [--json]`
- `cpuperf verify [--expect <MODE>] [--json | --plain] [--offline PATH]`
- `cpuperf collect [-o PATH] [--json]`
- `cpuperf diff BEFORE.json AFTER.json [--json | --plain]`
- `cpuperf tui [--offline PATH]`

### Stream & Exit Code Contract

- `stdout` receives data only (`--json` emits `{"ok": true, "schema_version": 1, "data": ...}`).
- `stderr` receives diagnostics, progress, prompts, and errors (`--json` failures emit `{"ok": false, "error": {"code", "message", "fix"}}` on the final non-empty `stderr` line with empty `stdout`).
- Exit codes: `0` success, `1` domain/verification failure, `2` invalid usage or missing `--yes`, `78` unreadable fixture/config error, `130` SIGINT.

## TUI Keybindings

- `↑` / `↓`: select target mode and update live plan preview
- `a`: preview modal and apply selected mode (suspends TUI for `sudo` if needed; disabled in `--offline` mode)
- `v`: verify current snapshot against highlighted mode
- `c`: save snapshot to `collected-YYYYMMDD-HHMMSS.json`
- `r`: refresh live host state
- `q`: quit

## Offline Testing & Development

```bash
just check
just status --offline tests/fixtures/rocky9_ppd_hijack.json
just plan --mode tuned:balanced --offline tests/fixtures/rocky9_healthy.json
```
