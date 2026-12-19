"""Decides which app a process is, from what the kernel says about it.

A window's class is the window's own choice. It picks among the menu entries that the process could be
started from: any of them for a process without restrictions, which can start them all anyway, and only
its own ones for a Flatpak.
"""

import os
import re
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from omarchy_reopen_windows.flatpak import find_flatpak
from omarchy_reopen_windows.menu import Entry, find_by_class
from omarchy_reopen_windows.proc import (
    Pin,
    Proc,
    Process,
    ProcessHiddenError,
    ProcessUnreadableError,
    RunningFile,
)
from omarchy_reopen_windows.registry import App, Program, Registry, create_app

DELETED = " (deleted)"
# `--appimage-extract-and-run` unpacks here, under $TMPDIR or /tmp.
APPIMAGE_FOLDER = re.compile(r"appimage_extracted_[0-9a-f]+")
# These windows come with the desktop.
PARTS_OF_THE_DESKTOP = frozenset({"org.quickshell", "hyprland-dialog", "xembedsniproxy"})


class UnverifiedError(Exception):
    """The process isn't provably a registered app. The message holds nothing the process chose.

    A process that couldn't be read raises ProcessUnreadableError instead. It may well have been a
    registered app, so whoever counts windows must not take it for one that is gone.
    """


@dataclass(frozen=True, slots=True)
class VerifiedApp:
    app: App
    process: Process
    pin: Pin
    _proc: Proc

    def check_again(self) -> None:
        """Raise unless the process still is what was verified.

        A process keeps its PID and its pidfd when it runs another program. Call this right before
        acting on it. What it does between this check and the action can't be ruled out.

        An update that replaces the app's file changes it too, so this is no proof of another app.
        """
        _require_unchanged(self._proc, self.process)
        if not self.pin.alive():
            raise ProcessUnreadableError("the process ended while it was checked")


class Identifier:
    def __init__(
        self, registry: Registry, proc: Proc, reference: Process | None = None, runtime: str = "/nowhere"
    ) -> None:
        self.registry = registry
        self._runtime = runtime
        self._proc = proc
        # omarchy-reopen-windows launches apps into the same surroundings it runs in, so those are the ones a
        # saved app must come from. A sandboxed app differs, and would otherwise return unsandboxed.
        self._reference = reference or proc.read(os.getpid())

    @contextmanager
    def verified(self, pid: int, window_class: str | None = None) -> Iterator[VerifiedApp]:
        """The app `pid` runs. Inside the block, `pin` proves that it is still the same process.

        Without one of its windows' class, only the apps in the user's file are found.
        """
        with self._proc.pin(pid) as pin:
            try:
                process = self._proc.read(pid)
            except ProcessHiddenError as error:
                raise UnverifiedError("the process is hidden from the user") from error
            try:
                app = self._find_app(process, window_class)
                # Only now: without it, another app could look like the only one that fits.
                if app.name in self.registry.left_out:
                    raise UnverifiedError("apps.toml leaves it out")
            except UnverifiedError:
                # An update can replace the app's file between the two lookups that were compared.
                _require_unchanged(self._proc, process)
                raise
            verified = VerifiedApp(app, process, pin, self._proc)
            verified.check_again()
            yield verified

    def require_unconfined(self, process: Process) -> None:
        """Raise when starting the app again would free it of something that contains it now.

        That is about what it may reach. How much memory or processor time it may use isn't compared.
        """
        if set(process.uids) != set(self._reference.uids):
            raise UnverifiedError("it runs as another user")
        if process.namespaces != self._reference.namespaces:
            raise UnverifiedError("it runs in a sandbox")
        # A system service can run as the user and still be cut off from the network, for example.
        # Only the system can do that: the user's own services have no such power over a process.
        # Omarchy's desktop and what it starts run in the user's manager. A login on a console or
        # over SSH doesn't, and has no saved windows either.
        if process.user_manager is None or process.user_manager != self._reference.user_manager:
            raise UnverifiedError("the user's service manager didn't start it")
        # /proc shows that a filter exists, not what it forbids. Landlock needs no_new_privs as well.
        if process.no_new_privileges or process.seccomp:
            raise UnverifiedError("it runs under a restriction")
        if process.label != self._reference.label:
            raise UnverifiedError("it runs under another security label")

    def runs(self, process: Process, program: Program) -> bool:
        """Whether a process that passed `require_unconfined` runs `program`.

        For a script this is a hint: its name comes from arguments the process can rewrite. That is
        enough to pick a listed TUI for a terminal, and too little to signal the process.
        """
        runs = self._runs(process, program)
        if not runs:
            _require_unchanged(self._proc, process)
        return runs

    def _runs(self, process: Process, program: Program) -> bool:
        if program.interpreter is None:
            return is_running(process.exe, program.path)
        if not is_running(process.exe, program.interpreter):
            return False
        # A script's first line can pass options to its interpreter, and the script comes after them.
        arguments = self._proc.arguments(process.pid)[1:]
        return next((text for text in arguments if not text.startswith("-")), None) == program.path

    def _find_app(self, process: Process, window_class: str | None) -> App:
        if window_class in PARTS_OF_THE_DESKTOP:
            raise UnverifiedError("it belongs to the desktop itself")
        try:
            self.require_unconfined(process)
        except UnverifiedError:
            flatpak = find_flatpak(self._runtime, process, self._proc)
            # Its entry starts it in its sandbox again.
            own = [entry for entry in self.registry.menu.values() if flatpak and entry.flatpak == flatpak]
            if not own or window_class is None:
                raise
            return create_app(find_by_class(own, window_class) or own[0])
        found = [app for app in self.registry.apps.values() if self._is_app(process, app)]
        if len(found) > 1:
            raise UnverifiedError("it fits several registered apps")
        if found and (window_class is None or not found[0].classes or window_class in found[0].classes):
            return found[0]
        if window_class is not None:
            entries = [entry for entry in self.registry.menu.values() if not entry.flatpak]
            entry = find_by_class(entries, window_class)
            if entry is None and not found:
                entry = self._find_by_program(entries, process)
            if entry:
                return create_app(entry)
        raise UnverifiedError("it has no entry in the app menu")

    def _find_by_program(self, entries: list[Entry], process: Process) -> Entry | None:
        """For an app that calls its windows something else. None when it could be several."""
        fitting = []
        for entry in entries:
            program, *arguments = entry.command[entry.command[0] == "/usr/bin/env" :]
            path = shutil.which(program)
            # With a file as an argument, the program is an interpreter or the like, and not the app.
            if path and all(text.startswith("-") for text in arguments) and is_running(process.exe, path):
                fitting.append(entry)
        return fitting[0] if len(fitting) == 1 else None

    def _is_app(self, process: Process, app: App) -> bool:
        if app.appimage_executable is not None:
            return self._is_started_by_appimage(process, app, app.appimage_executable)
        return any(is_running(process.exe, path) for path in app.executables)

    def _is_started_by_appimage(self, process: Process, app: App, executable: str) -> bool:
        """Whether the AppImage's own runtime started the process.

        The unpacked folder in /tmp proves nothing: anyone can make one. But the runtime waits for
        the one program it starts, and what it runs itself is the AppImage file. Only its direct
        child counts, because the app's own children, such as a shell in it, run anything.

        This can't tell who started the child. A process could start a lookalike and then turn into
        the AppImage itself. It would have to be one of the user's own without any restriction, and
        such a process can start every registered app anyway.
        """
        folder, name = os.path.split(process.exe.path.removesuffix(DELETED))
        if name != executable or not APPIMAGE_FOLDER.fullmatch(os.path.basename(folder)):
            return False
        if process.parent <= 1:
            return False
        with self._proc.pin(process.parent) as pin:
            try:
                runtime = self._proc.read(process.parent)
            except ProcessHiddenError:
                return False
            started = any(is_running(runtime.exe, path) for path in app.executables)
            # A dead parent's PID can be someone else's by now; the child would have a new parent.
            if not pin.alive():
                raise ProcessUnreadableError("the process lost its parent while it was checked")
            _require_unchanged(self._proc, process)
            _require_unchanged(self._proc, runtime)
        self.require_unconfined(runtime)
        return started


def _require_unchanged(proc: Proc, process: Process) -> None:
    """Raise unless `process` still is what was read. It became another one if it is hidden now."""
    try:
        unchanged = proc.read(process.pid) == process
    except ProcessHiddenError:
        unchanged = False
    if not unchanged:
        raise ProcessUnreadableError("the process changed while it was checked")


def is_running(running: RunningFile, path: str) -> bool:
    """Whether the running file is the one at `path`, or the one an update replaced there.

    An update swaps the file under a running app, and the reboot Omarchy offers comes right after
    one. The kernel then reports the old path with " (deleted)". A file can also have that as its
    real name, but it still has a link, and a deleted one has none.
    """
    try:
        # Without `strict`, Python hides a lookup error and returns a path it resolved only in part.
        resolved = os.path.realpath(path, strict=os.path.ALLOW_MISSING)
        if running.links == 0:
            return running.path == resolved + DELETED
        current = os.stat(resolved)
    except FileNotFoundError, NotADirectoryError:
        return False
    except OSError as error:
        raise ProcessUnreadableError(f"{path}: {type(error).__name__}") from error
    return (current.st_dev, current.st_ino) == (running.device, running.inode)
