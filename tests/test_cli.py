"""CLI contract and exit code tests (stdout/stderr separation, JSON envelopes)."""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

from cpuperf_tui.cli import main

FIXTURES = Path(__file__).parent / "fixtures"
ROOT = Path(__file__).resolve().parents[1]


def _run_inproc(args: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    code = main(args, stdout=out, stderr=err, stdin=io.StringIO(""))
    return code, out.getvalue(), err.getvalue()


def test_status_json_and_plain() -> None:
    code, out, err = _run_inproc(
        ["status", "--offline", str(FIXTURES / "rocky9_healthy.json"), "--json"]
    )
    assert code == 0
    assert err == ""
    payload = json.loads(out)
    assert payload["ok"] is True
    assert payload["schema_version"] == 1
    assert payload["data"]["current_mode_guess"] == "server-performance"

    code_p, out_p, err_p = _run_inproc(
        ["status", "--offline", str(FIXTURES / "rocky9_healthy.json"), "--plain"]
    )
    assert code_p == 0
    assert err_p == ""
    assert "host\tserver-01\tfixture\tserver-performance" in out_p


def test_verify_json_success_and_failure_contract() -> None:
    ok_code, ok_out, ok_err = _run_inproc(
        [
            "verify",
            "--expect",
            "server-performance",
            "--offline",
            str(FIXTURES / "rocky9_healthy.json"),
            "--json",
        ]
    )
    assert ok_code == 0
    assert ok_err == ""
    assert json.loads(ok_out)["data"]["verified"] is True

    fail_code, fail_out, fail_err = _run_inproc(
        [
            "verify",
            "--expect",
            "server-performance",
            "--offline",
            str(FIXTURES / "rocky9_ppd_hijack.json"),
            "--json",
        ]
    )
    assert fail_code == 1
    assert fail_out == ""  # stdout must remain empty on non-zero --json exit
    err_lines = [line for line in fail_err.splitlines() if line.strip()]
    err_payload = json.loads(err_lines[-1])
    assert err_payload["ok"] is False
    assert err_payload["error"]["code"] == "VERIFY_FAILED"
    assert err_payload["error"]["details"]["verified"] is False


def test_plan_and_diff_offline() -> None:
    code, out, err = _run_inproc(
        [
            "plan",
            "--mode",
            "tuned:balanced",
            "--offline",
            str(FIXTURES / "rocky9_healthy.json"),
            "--json",
        ]
    )
    assert code == 0
    assert err == ""
    data = json.loads(out)["data"]
    assert data["noop"] is False
    assert any(step["id"] == "disable-boot-guard" for step in data["steps"])

    d_code, d_out, d_err = _run_inproc(
        [
            "diff",
            str(FIXTURES / "rocky9_ppd_hijack.json"),
            str(FIXTURES / "rocky9_healthy.json"),
            "--json",
        ]
    )
    assert d_code == 0
    assert d_err == ""
    diff_data = json.loads(d_out)["data"]
    assert diff_data["identical"] is False
    assert len(diff_data["changes"]) >= 3


def test_apply_requires_yes_when_non_interactive() -> None:
    code, out, err = _run_inproc(["apply", "--mode", "server-performance", "--json"])
    assert code == 2
    assert out == ""
    err_payload = json.loads(err.strip().splitlines()[-1])
    assert err_payload["ok"] is False
    assert err_payload["error"]["code"] == "INVALID_USAGE"


def test_missing_fixture_returns_exit_78() -> None:
    code, out, err = _run_inproc(
        ["status", "--offline", str(FIXTURES / "does-not-exist.json"), "--json"]
    )
    assert code == 78
    assert out == ""
    assert json.loads(err.strip())["error"]["code"] == "CONFIG_READ_ERROR"


def test_subprocess_cli_help_and_offline_status() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "cpuperf_tui",
            "status",
            "--offline",
            str(FIXTURES / "rocky9_healthy.json"),
            "--json",
        ],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["ok"] is True
