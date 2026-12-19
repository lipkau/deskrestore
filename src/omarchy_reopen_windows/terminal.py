"""What runs inside a terminal: the folder its shell is in, and a listed TUI in front."""

import contextlib
from collections.abc import Iterator, Mapping

from omarchy_reopen_windows.identity import Identifier, UnverifiedError, VerifiedApp
from omarchy_reopen_windows.proc import Proc, Process, ProcessHiddenError, ProcessUnreadableError
from omarchy_reopen_windows.registry import App, Program
from omarchy_reopen_windows.snapshot import Terminal, is_directory

UNKNOWN = Terminal(None, None)
# A shell in a shell in a shell. Something deeper isn't what the window is for.
MAX_DEPTH = 3


def read_terminal(terminal: VerifiedApp, identifier: Identifier, proc: Proc) -> Terminal:
    """`UNKNOWN` stands for a plain terminal in the home folder."""
    children = proc.children(terminal.process.pid)
    if len(children) != 1:
        return UNKNOWN
    try:
        child = proc.read(children[0])
        # While the terminal lives, only its own child can have it as its parent.
        if child.parent != terminal.process.pid or not terminal.pin.alive():
            raise ProcessUnreadableError("the shell ended while it was read")
        # Started in a sandbox from the terminal, it may not see the same folders.
        identifier.require_unconfined(child)
        tuis = terminal.app.tuis or {}
        tui = _tui(child, tuis, identifier)
        if tui is None:
            if not _is_shell(child, terminal.app, identifier):
                return UNKNOWN
            tui = _tui_in_front(child, tuis, identifier, proc)
        directory = proc.directory(child.pid)
        if proc.read(child.pid) != child:
            raise ProcessUnreadableError("the shell changed while it was read")
    except UnverifiedError, ProcessHiddenError:
        return UNKNOWN
    return Terminal(directory if is_directory(directory) else None, tui)


def _is_shell(process: Process, app: App, identifier: Identifier) -> bool:
    return any(identifier.runs(process, Program(path)) for path in app.shells)


def _tui(process: Process, tuis: Mapping[str, Program], identifier: Identifier) -> str | None:
    return next((name for name, program in tuis.items() if identifier.runs(process, program)), None)


def _tui_in_front(
    shell: Process, tuis: Mapping[str, Program], identifier: Identifier, proc: Proc
) -> str | None:
    for process in _descendants(shell, identifier, proc):
        if process.group == shell.foreground_group:
            # A build starts and ends processes all the time. Waiting for it to rest would mean that
            # nothing on the whole desktop gets saved as long as it runs.
            with contextlib.suppress(ProcessUnreadableError):
                if tui := _tui(process, tuis, identifier):
                    return tui
    return None


def _descendants(process: Process, identifier: Identifier, proc: Proc) -> Iterator[Process]:
    level = [process]
    for _ in range(MAX_DEPTH):
        pids = []
        above = {parent.pid for parent in level}
        for parent in level:
            with contextlib.suppress(ProcessUnreadableError):
                pids += proc.children(parent.pid)
        below = []
        for pid in pids:
            # Gone already, or such as sudo or a container: what that runs isn't the user's to reopen.
            with contextlib.suppress(ProcessUnreadableError, ProcessHiddenError, UnverifiedError):
                child = proc.read(pid)
                if child.parent in above:
                    identifier.require_unconfined(child)
                    below.append(child)
        yield from below
        level = below
