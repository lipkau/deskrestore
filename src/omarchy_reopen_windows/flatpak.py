"""Which Flatpak a sandboxed process belongs to, by Flatpak's own record outside the sandbox."""

import json
import os

from omarchy_reopen_windows.files import UntrustedFileError, open_trusted
from omarchy_reopen_windows.proc import (
    NAMESPACES,
    Proc,
    Process,
    ProcessHiddenError,
    ProcessUnreadableError,
)

MOUNTS = NAMESPACES.index("mnt")
MAX_BYTES = 64 * 1024


def find_flatpak(runtime: str, process: Process, proc: Proc) -> str | None:
    folder = os.path.join(runtime, ".flatpak")
    try:
        instances = [name for name in os.listdir(folder) if name.isdecimal()]
    except OSError:
        return None
    for name in instances:
        try:
            sandbox = json.loads(_read(os.path.join(folder, name, "bwrapinfo.json")))
            if process.namespaces[MOUNTS] != f"mnt:[{sandbox['mnt-namespace']}]":
                continue
            # The record outlives its sandbox, and the kernel gives out the same number again.
            if proc.read(sandbox["child-pid"]).namespaces[MOUNTS] == process.namespaces[MOUNTS]:
                return _read_name(_read(os.path.join(folder, name, "info")))
        except (
            OSError,
            UntrustedFileError,
            ValueError,
            KeyError,
            TypeError,
            ProcessHiddenError,
            ProcessUnreadableError,
        ):
            continue
    return None


def _read(path: str) -> str:
    with open_trusted(path) as file:
        return file.read(MAX_BYTES).decode()


def _read_name(info: str) -> str | None:
    section = ""
    for line in info.splitlines():
        if line.startswith("["):
            section = line
        elif section == "[Application]" and line.startswith("name="):
            return line.removeprefix("name=")
    return None
