<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/hero-light.svg">
    <img src="./assets/readme/hero-light.svg" width="100%" alt="cpuperf-tui: 리눅스 CPU 주파수 정책 5계층 점검, 계획, 검증 도구">
  </picture>
</p>

<p align="center"><a href="./README.md">English</a> · <strong>한국어</strong></p>

`cpuperf-tui`는 리눅스 CPU 주파수 정책의 다섯 개 계층을 하나의 CLI와 Textual TUI로 점검하고, 변경 계획을 세우고, 검증하고 적용합니다. `tuned-ppd`가 D-Bus로 실행되면서 `performance` 설정을 `schedutil`로 되돌리는 문제를 막고, 재부팅할 때 `force-cpu-performance.service`가 의도한 비-`performance` 모드를 덮어쓰지 않도록 관리합니다.

## 동작 방식

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/how-it-works-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/how-it-works-light.svg">
    <img src="./assets/readme/how-it-works-light.svg" width="100%" alt="CLI/TUI, 순수 도메인 계층, 안전 게이트, SystemPort 호스트 계층을 잇는 cpuperf-tui 동작 흐름">
  </picture>
</p>

모든 명령은 `SystemPort`로 다섯 개 계층의 상태를 읽어 `HostSnapshot`을 만들고, 순수 도메인 계층에서 설정 이탈과 서비스 충돌을 진단한 뒤 멱등적인 `PolicyPlan`을 계산합니다. 실제 호스트를 바꿀 때는 먼저 기존 TuneD, `cpupower`, 부팅 가드 파일을 `/root/cpupower-fix-backup/` 아래에 백업한 뒤 단계를 실행하고 상태를 다시 읽습니다. `--offline` 옵션을 주면 `SnapshotReadOnlyPort`가 쓰기와 명령 실행을 막아주므로, 루트 권한 없이 저장된 JSON 스냅샷으로 점검과 계획 수립을 할 수 있습니다.

관리 대상 5개 계층:

1. **커널 sysfs**: `scaling_driver`, `intel_pstate` (`status`, `min_perf_pct`), `scaling_governor`, `energy_performance_preference`, CPU별 `scaling_cur_freq`.
2. **TuneD (SSOT)**: `tuned.service`, `/etc/tuned/active_profile`, `/etc/tuned/profile_mode`, `tuned-adm verify`.
3. **TuneD-PPD 브리지**: `tuned-ppd.service` (`masked` 상태), `/etc/tuned/ppd_base_profile`, `/etc/tuned/ppd.conf`, D-Bus 활성화 파일.
4. **cpupower**: `cpupower.service`, `/etc/sysconfig/cpupower`, 레거시 `/etc/default/cpupower` 존재 여부 탐지.
5. **부팅 가드**: `force-cpu-performance.service` 및 `/usr/local/sbin/force-cpu-performance`.

## 빠른 시작

`uv tool`로 `cpuperf`와 `cpuperf-tui` 명령을 전역 설치한 뒤 현재 상태와 목표 정책을 확인합니다.

```bash
uv tool install git+https://github.com/vimkim/cpuperf-tui
cpuperf status
cpuperf verify --expect server-performance
```

로컬 저장소에서는 `just --choose` 메뉴를 열거나 각 레시피를 바로 실행할 수 있습니다.

```bash
just --choose
# Or run recipes directly:
just sync
just status
just tui
just install
```

## 실행 예시

루트 권한 없이 저장된 Rocky Linux 9.6 스냅샷을 점검하고 `server-performance` 전환 계획을 미리 볼 수 있습니다.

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

## 사용법과 설정

### 대상 모드

| 모드 | TuneD | `tuned-ppd` | `cpupower.service` | `force-cpu-performance` |
|---|---|---|---|---|
| `server-performance` | `throughput-performance` | `masked` (`performance`) | `disabled` | `enabled` |
| `tuned:<perf-profile>` | `<profile>` | `masked` (`performance`) | `disabled` | 기존 상태 유지 |
| `tuned:<non-perf>` | `<profile>` (예: `balanced`) | `masked` (`performance`) | `disabled` | 자동으로 `disabled` |
| `cpupower:<gov>` | `disabled` | `masked` (`performance`) | `enabled` | 자동으로 `disabled` |
| `desktop-ppd` | `balanced` | `unmasked` (`balanced`) | `disabled` | 비활성화 후 파일 제거 |

### CLI 명령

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

### 출력 스트림과 종료 코드

- `stdout`에는 구조화된 데이터만 출력합니다(`--json` 사용 시 `{"ok": true, "schema_version": 1, "data": ...}`).
- `stderr`에는 진단 메시지, 진행 안내, 확인 프롬프트, 오류를 출력합니다(`--json` 실패 시 `stdout`은 비워 두고 `stderr` 마지막 비어 있지 않은 줄에 `{"ok": false, "error": {"code", "message", "fix"}}`를 기록합니다).

| 종료 코드 | 의미 |
|---|---|
| `0` | 성공 또는 검증 통과 |
| `1` | 도메인, 적용, 검증 실패 |
| `2` | 잘못된 CLI 인자 또는 비대화형 `apply`에서 `--yes` 누락 |
| `78` | 픽스처, 설정 파일, 출력 경로 읽기/쓰기 오류 |
| `130` | 사용자 인터럽트 (`SIGINT`) |

### TUI 단축키

| 키 | 동작 |
|---|---|
| `↑` / `↓` | 대상 모드 선택 및 실시간 계획 미리보기 갱신 |
| `a` | 확인 모달 열기 및 선택한 모드 적용 (필요 시 `sudo` 입력을 위해 TUI 일시 중단, `--offline`에서는 비활성) |
| `v` | 현재 스냅샷이 선택한 모드와 일치하는지 검증 |
| `c` | 현재 스냅샷을 `collected-YYYYMMDD-HHMMSS.json`으로 저장 |
| `r` | 라이브 호스트 상태 새로고침 |
| `q` | 종료 |

## 개발과 라이선스

`src/cpuperf_tui/core.py`는 모든 OS 및 하위 프로세스 호출을 `SystemPort` 뒤로 분리해 순수 로직을 유지하므로, `pytest`는 라이브 호스트를 변경하지 않고 인메모리 가짜 구현체로만 변경 동작을 테스트합니다.

```bash
just check
just status --offline tests/fixtures/rocky9_ppd_hijack.json
just plan --mode tuned:balanced --offline tests/fixtures/rocky9_healthy.json
just readme-diagrams
```

- `just check`는 `uv lock --check`, `ruff check src tests`, `mypy`, `pytest`를 순서대로 실행합니다.
- `just readme-diagrams`는 `assets/readme/source/how-it-works.json`에서 Archify로 `assets/readme/how-it-works-light.svg`와 `assets/readme/how-it-works-dark.svg`를 다시 생성합니다.

MIT 라이선스를 따릅니다. 자세한 내용은 [LICENSE](./LICENSE)를 참고하세요.
