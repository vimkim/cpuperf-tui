"""System port abstraction and live Linux / offline fixture adapters."""

from __future__ import annotations

import os
import platform
import shutil
import socket
import subprocess
from dataclasses import dataclass
from glob import glob as host_glob
from pathlib import Path
from typing import Protocol

from .models import HostSnapshot


@dataclass(frozen=True)
class CommandResult:
    """Result of executing an external command."""

    returncode: int
    stdout: str
    stderr: str


class SystemPort(Protocol):
    """Boundary between pure domain logic and OS/subprocess I/O."""

    def read_text(self, path: str) -> str | None: ...

    def path_exists(self, path: str) -> bool: ...

    def glob(self, pattern: str) -> tuple[str, ...]: ...

    def run(self, argv: tuple[str, ...], *, privileged: bool = False) -> CommandResult: ...

    def write_text(self, path: str, content: str, *, mode: int = 0o644) -> CommandResult: ...

    def remove_file(self, path: str) -> CommandResult: ...

    def copy_backup(self, src: str, dest: str) -> CommandResult: ...

    def hostname(self) -> str: ...

    def kernel(self) -> str: ...

    def is_root(self) -> bool: ...

    def which(self, program: str) -> str | None: ...


class LiveLinuxPort:
    """Linux sysfs/systemd/tuned-adm port.

    Read-only calls never open a TTY prompt (stdin=DEVNULL). Mutating calls
    automatically prepend sudo (or sudo -n when non-interactive) if euid != 0.
    """

    def __init__(self, *, interactive: bool = False) -> None:
        self.interactive = interactive

    def is_root(self) -> bool:
        return os.geteuid() == 0

    def hostname(self) -> str:
        return socket.gethostname()

    def kernel(self) -> str:
        rel = platform.release()
        machine = platform.machine()
        return f"{rel} ({machine})"

    def which(self, program: str) -> str | None:
        return shutil.which(program)

    def path_exists(self, path: str) -> bool:
        return Path(path).exists()

    def read_text(self, path: str) -> str | None:
        try:
            return Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

    def glob(self, pattern: str) -> tuple[str, ...]:
        return tuple(sorted(host_glob(pattern)))

    def _sudo_prefix(self) -> tuple[str, ...]:
        if self.is_root():
            return ()
        return ("sudo", "--") if self.interactive else ("sudo", "-n", "--")

    def run(self, argv: tuple[str, ...], *, privileged: bool = False) -> CommandResult:
        cmd = list(self._sudo_prefix() + argv) if privileged else list(argv)
        try:
            if privileged and self.interactive and not self.is_root():
                proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            else:
                proc = subprocess.run(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    check=False,
                )
            return CommandResult(proc.returncode, proc.stdout, proc.stderr)
        except OSError as exc:
            return CommandResult(127, "", str(exc))

    def write_text(self, path: str, content: str, *, mode: int = 0o644) -> CommandResult:
        parent = str(Path(path).parent)
        mkdir_res = self.run(("mkdir", "-p", parent), privileged=True)
        if mkdir_res.returncode != 0:
            return mkdir_res

        if self.is_root():
            try:
                target = Path(path)
                target.write_text(content, encoding="utf-8")
                os.chmod(target, mode)
                return CommandResult(0, "", "")
            except OSError as exc:
                return CommandResult(1, "", str(exc))

        cmd = list(self._sudo_prefix() + ("tee", path))
        try:
            proc = subprocess.run(
                cmd,
                input=content,
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            return CommandResult(127, "", str(exc))
        if proc.returncode != 0:
            return CommandResult(proc.returncode, "", proc.stderr)
        return self.run(("chmod", f"{mode:04o}", path), privileged=True)

    def remove_file(self, path: str) -> CommandResult:
        return self.run(("rm", "-f", path), privileged=True)

    def copy_backup(self, src: str, dest: str) -> CommandResult:
        if not self.path_exists(src):
            return CommandResult(0, "", "")
        parent = str(Path(dest).parent)
        mkdir_res = self.run(("mkdir", "-p", parent), privileged=True)
        if mkdir_res.returncode != 0:
            return mkdir_res
        return self.run(("cp", "-a", src, dest), privileged=True)


class SnapshotReadOnlyPort:
    """Read-only guard port for offline fixture inspection."""

    def __init__(self, snapshot: HostSnapshot) -> None:
        self.snapshot = snapshot

    def is_root(self) -> bool:
        return False

    def hostname(self) -> str:
        return self.snapshot.hostname

    def kernel(self) -> str:
        return self.snapshot.kernel

    def which(self, program: str) -> str | None:
        return None

    def path_exists(self, path: str) -> bool:
        return False

    def read_text(self, path: str) -> str | None:
        return None

    def glob(self, pattern: str) -> tuple[str, ...]:
        return ()

    def run(self, argv: tuple[str, ...], *, privileged: bool = False) -> CommandResult:
        return CommandResult(1, "", "Offline fixture mode does not execute host commands.")

    def write_text(self, path: str, content: str, *, mode: int = 0o644) -> CommandResult:
        return CommandResult(1, "", "Offline fixture mode is read-only.")

    def remove_file(self, path: str) -> CommandResult:
        return CommandResult(1, "", "Offline fixture mode is read-only.")

    def copy_backup(self, src: str, dest: str) -> CommandResult:
        return CommandResult(1, "", "Offline fixture mode is read-only.")
