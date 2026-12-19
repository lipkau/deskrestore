"""What the kernel says about a process, and a handle that can't slip to another process."""

import contextlib
import errno
import os
import re
import select
import signal
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field

UNIT_VARIABLE = "OMARCHY_REOPEN_WINDOWS_UNIT"
NAMESPACES = ("cgroup", "ipc", "mnt", "net", "pid", "time", "user", "uts")
# A system service can pick its slice, the user's own too, but not a place inside this service.
USER_MANAGER = re.compile(r"/user\.slice/user-(\d+)\.slice/user@\1\.service(?=/|$)")


class ProcessUnreadableError(Exception):
    """The process is gone, or reading it failed. This says nothing about what it was."""


class ProcessGoneError(ProcessUnreadableError):
    """The process has ended. Its PID may come back as another one."""


class ProcessHiddenError(Exception):
    """The kernel doesn't let the user look at the process, as with one that gained privileges."""


@dataclass(frozen=True, slots=True)
class RunningFile:
    """The file a process runs, taken from the process and not from a path lookup."""

    path: str
    """As the kernel prints it, with " (deleted)" behind it once the file was replaced."""
    device: int
    inode: int
    links: int


@dataclass(frozen=True, slots=True)
class Process:
    pid: int
    parent: int
    start_time: int
    # These two change while the process goes on running the same program.
    group: int = field(compare=False)
    foreground_group: int = field(compare=False)
    """The process group its terminal has in the foreground, or -1 without a terminal."""
    uids: tuple[int, ...]
    """Real, effective, saved and filesystem user."""
    no_new_privileges: bool
    seccomp: bool
    namespaces: tuple[str, ...]
    user_manager: str | None
    """The control group of the user's service manager, or None when that didn't start the process."""
    label: str | None
    """The security module's label, or None when no such module runs."""
    exe: RunningFile


class Pin:
    """A pidfd. It names the process it was opened for, even after another one gets its PID.

    Once closed it refuses to be used, because the next pidfd can get the same number.
    """

    def __init__(self, pid: int, descriptor: int) -> None:
        self.pid = pid
        self._descriptor: int | None = descriptor

    def close(self) -> None:
        descriptor, self._descriptor = self._open_descriptor(), None
        os.close(descriptor)

    def alive(self) -> bool:
        return not self.wait(0)

    def wait(self, timeout: float) -> bool:
        """True once the process has exited."""
        poller = select.poll()
        poller.register(self._open_descriptor(), select.POLLIN)
        return bool(poller.poll(max(0.0, timeout) * 1000))

    def terminate(self) -> None:
        signal.pidfd_send_signal(self._open_descriptor(), signal.SIGTERM)

    def _open_descriptor(self) -> int:
        if self._descriptor is None:
            raise ValueError("the pin is closed")
        return self._descriptor


class Proc:
    """Reads /proc. Every read raises ProcessUnreadableError or ProcessHiddenError when it can't."""

    @contextmanager
    def pin(self, pid: int) -> Iterator[Pin]:
        if pid <= 0:
            # Hyprland's answer for a window whose process it doesn't know.
            raise ProcessGoneError(f"{pid} is not a process")
        try:
            descriptor = os.pidfd_open(pid)
        except ProcessLookupError as error:
            raise ProcessGoneError(f"process {pid} is gone") from error
        except OSError as error:
            raise ProcessUnreadableError(f"process {pid}: {type(error).__name__}") from error
        with closing(Pin(pid, descriptor)) as pin:
            yield pin

    def read(self, pid: int) -> Process:
        try:
            stat = _read_stat(pid)
            status = dict(
                line.split(":\t", 1) for line in _read_text(pid, "status").splitlines() if ":\t" in line
            )
            manager = USER_MANAGER.match(_read_control_group(pid))
            return Process(
                pid=pid,
                parent=int(stat[1]),
                group=int(stat[2]),
                foreground_group=int(stat[5]),
                start_time=int(stat[19]),
                uids=tuple(int(uid) for uid in status["Uid"].split()),
                no_new_privileges=status["NoNewPrivs"] != "0",
                seccomp=status["Seccomp"] != "0",
                namespaces=tuple(os.readlink(f"/proc/{pid}/ns/{kind}") for kind in NAMESPACES),
                user_manager=manager[0] if manager else None,
                label=_read_label(pid),
                exe=_read_exe(pid),
            )
        except (OSError, ValueError, IndexError, KeyError) as error:
            raise _unreadable(pid, error) from error

    def pids(self) -> list[int]:
        return [int(name) for name in os.listdir("/proc") if name.isdecimal()]

    def unit(self, pid: int) -> str:
        """The systemd unit the process was launched in, or nothing that names one."""
        # Browsers and similar apps move to a unit of their own, but everything they start keeps this.
        with contextlib.suppress(OSError):
            for variable in _read_text(pid, "environ").split("\0"):
                if variable.startswith(UNIT_VARIABLE + "="):
                    return variable.removeprefix(UNIT_VARIABLE + "=")
        try:
            return os.path.basename(_read_control_group(pid))
        except OSError as error:
            raise _unreadable(pid, error) from error

    def children(self, pid: int) -> list[int]:
        try:
            threads = os.listdir(f"/proc/{pid}/task")
            return [
                int(child)
                for thread in threads
                for child in _read_text(pid, f"task/{thread}/children").split()
            ]
        except (OSError, ValueError) as error:
            raise _unreadable(pid, error) from error

    def directory(self, pid: int) -> str:
        try:
            return os.readlink(f"/proc/{pid}/cwd")
        except OSError as error:
            raise _unreadable(pid, error) from error

    def arguments(self, pid: int) -> list[str]:
        """The process can rewrite these. Use them to tell scripts apart, and never keep them."""
        try:
            return _read_text(pid, "cmdline").split("\0")[:-1]
        except OSError as error:
            raise _unreadable(pid, error) from error


def _unreadable(pid: int, error: Exception) -> Exception:
    kind = ProcessHiddenError if isinstance(error, PermissionError) else ProcessUnreadableError
    return kind(f"process {pid}: {type(error).__name__}")


def _read_text(pid: int, name: str) -> str:
    with open(f"/proc/{pid}/{name}", encoding="utf-8", errors="surrogateescape") as file:
        return file.read()


def _read_stat(pid: int) -> list[str]:
    # The name in parentheses is the process's own choice and can hold anything, ")" included.
    return _read_text(pid, "stat").rpartition(")")[2].split()


def _read_control_group(pid: int) -> str:
    for line in _read_text(pid, "cgroup").splitlines():
        if line.startswith("0::"):
            return line.removeprefix("0::")
    return ""


def _read_label(pid: int) -> str | None:
    try:
        return _read_text(pid, "attr/current").rstrip("\0\n")
    except OSError as error:
        # This is how the kernel answers when no security module gives out labels.
        if error.errno in (errno.EINVAL, errno.ENOENT):
            return None
        raise


def _read_exe(pid: int) -> RunningFile:
    link = f"/proc/{pid}/exe"
    # stat follows the kernel's own link to the running file, even when its name is gone or reused.
    status = os.stat(link)
    return RunningFile(os.readlink(link), status.st_dev, status.st_ino, status.st_nlink)
