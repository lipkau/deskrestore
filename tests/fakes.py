"""Stand-ins for the kernel and the desktop. All names and paths are made up."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace

from omarchy_reopen_windows.proc import (
    NAMESPACES,
    Process,
    ProcessGoneError,
    ProcessHiddenError,
    ProcessUnreadableError,
    RunningFile,
)

HOST = tuple(f"{kind}:[1]" for kind in NAMESPACES)
REFERENCE = Process(
    pid=1,
    parent=0,
    start_time=1,
    group=1,
    foreground_group=-1,
    uids=(1000, 1000, 1000, 1000),
    no_new_privileges=False,
    seccomp=False,
    namespaces=HOST,
    user_manager="/user.slice/user-1000.slice/user@1000.service",
    label=None,
    exe=RunningFile("/usr/bin/python3", 1, 1, 1),
)


def running(path: str) -> RunningFile:
    """What the kernel reports for a process started from the file at `path`."""
    status = os.stat(path)
    return RunningFile(os.path.realpath(path), status.st_dev, status.st_ino, status.st_nlink)


@dataclass
class FakePin:
    proc: FakeProc
    pid: int
    start_time: int

    def alive(self) -> bool:
        process = self.proc.processes.get(self.pid)
        ended = self.pid in self.proc.zombies
        return not ended and process is not None and process.start_time == self.start_time

    def wait(self, timeout: float) -> bool:
        return not self.alive()

    def terminate(self) -> None:
        self.proc.terminated.append(self.pid)
        if self.pid not in self.proc.stubborn:
            self.proc.processes.pop(self.pid, None)


@dataclass
class FakeProc:
    processes: dict[int, Process] = field(default_factory=dict)
    directories: dict[int, str] = field(default_factory=dict)
    command_lines: dict[int, list[str]] = field(default_factory=dict)
    units: dict[int, str] = field(default_factory=dict)
    terminated: list[int] = field(default_factory=list)
    stubborn: set[int] = field(default_factory=set)
    hidden: set[int] = field(default_factory=set)
    zombies: set[int] = field(default_factory=set)
    broken: set[int] = field(default_factory=set)
    """Processes whose every read fails."""
    after_read: dict[int, Process | None] = field(default_factory=dict)
    """What a PID becomes right after it was read, None for nothing."""

    def add(self, pid: int, exe: RunningFile, parent: int = 1, **changes: object) -> Process:
        process = replace(REFERENCE, pid=pid, parent=parent, start_time=pid, group=pid, exe=exe)
        self.processes[pid] = process = replace(process, **changes)  # type: ignore[arg-type]
        return process

    @contextmanager
    def pin(self, pid: int) -> Iterator[FakePin]:
        if pid not in self.processes:
            raise ProcessGoneError(str(pid))
        yield FakePin(self, pid, self.processes[pid].start_time)

    def read(self, pid: int) -> Process:
        if pid not in self.processes or pid in self.zombies | self.broken:
            raise ProcessUnreadableError(str(pid))
        if pid in self.hidden:
            raise ProcessHiddenError(str(pid))
        process = self.processes[pid]
        if pid in self.after_read:
            successor = self.after_read.pop(pid)
            if successor is None:
                del self.processes[pid]
            else:
                self.processes[pid] = successor
        return process

    def pids(self) -> list[int]:
        return list(self.processes)

    def unit(self, pid: int) -> str:
        return self.units.get(pid, "")

    def children(self, pid: int) -> list[int]:
        return [process.pid for process in self.processes.values() if process.parent == pid]

    def directory(self, pid: int) -> str:
        if pid not in self.directories:
            raise ProcessUnreadableError(str(pid))
        return self.directories[pid]

    def arguments(self, pid: int) -> list[str]:
        return self.command_lines.get(pid, [])
