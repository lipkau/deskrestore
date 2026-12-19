"""Save which apps are open and where, and what the next login does with them."""

import argparse
import os
import sys
import time
from contextlib import closing

from omarchy_reopen_windows import daemon, history, install, leaving, menu, registry
from omarchy_reopen_windows.capture import Capturer, UnsteadyError
from omarchy_reopen_windows.files import UntrustedFileError
from omarchy_reopen_windows.hypr import Events, Hyprland, HyprlandError, socket_path
from omarchy_reopen_windows.identity import Identifier
from omarchy_reopen_windows.install import InstallError
from omarchy_reopen_windows.paths import Paths
from omarchy_reopen_windows.proc import Proc, Process, ProcessHiddenError, ProcessUnreadableError
from omarchy_reopen_windows.registry import RegistryError
from omarchy_reopen_windows.restore import Restorer
from omarchy_reopen_windows.session import InstanceError, SessionError
from omarchy_reopen_windows.snapshot import Snapshot, SnapshotError, count_apps
from omarchy_reopen_windows.store import Generation, Store, StoreError

LABEL_WIDTH = 22
FAILURES = (
    HyprlandError,
    InstallError,
    InstanceError,
    ProcessHiddenError,
    ProcessUnreadableError,
    RegistryError,
    SessionError,
    SnapshotError,
    StoreError,
    UnsteadyError,
    UntrustedFileError,
    OSError,
)


def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="omarchy-reopen-windows", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="show what is saved, and which open windows would be")
    commands.add_parser("save", help="save the desktop as it is now, also when it has fewer windows")
    commands.add_parser("skip-next", help="don't restore at the next login")
    commands.add_parser("disable", help="neither save nor restore until enabled again")
    commands.add_parser("enable", help="save and restore again")
    commands.add_parser("daemon", help="what the user service runs")
    leave = commands.add_parser("leave", help="what runs before Omarchy ends the session")
    leave.add_argument("action", choices=leaving.WORDS)
    leave.add_argument("--now", action="store_true", help="go on, whatever happens")
    commands.add_parser("install", help="install or update it for this user")
    remove = commands.add_parser("uninstall", help="remove it with its settings and snapshots")
    remove.add_argument("--yes", action="store_true", help="don't ask first")
    options = parser.parse_args(arguments)
    command = options.command
    paths = Paths.from_environment()
    try:
        if command == "leave":
            return 0 if leave_session(paths, options.action, now=options.now) else leaving.CANCELLED
        if command == "install":
            install.install(paths, ask)
            return 0
        if command == "uninstall":
            if options.yes or ask("Remove omarchy-reopen-windows, your list of apps and all snapshots?"):
                install.uninstall(paths)
                print("Removed.")
            return 0
        with closing(Store(paths.state)) as store:
            match command:
                case "status":
                    show_status(paths, store)
                case "save":
                    save(paths, store)
                case "skip-next":
                    history.set_skip_next(store, True)
                    print("The next login starts without restoring. The snapshot is kept.")
                case "disable" | "enable":
                    history.set_enabled(store, command == "enable")
                case "daemon":
                    run_daemon(paths, store)
    except FAILURES as error:
        print(f"omarchy-reopen-windows: {error}", file=sys.stderr)
        return 1
    return 0


def ask(question: str) -> bool:
    """No without a terminal."""
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def create_capturer(paths: Paths, instance: str, proc: Proc, reference: Process) -> Capturer:

    def create_identifier() -> Identifier:
        entries = menu.load(menu.find_folders(paths.home, os.environ))
        return Identifier(registry.load(paths.registry, paths.home, entries), proc, reference, paths.runtime)

    return Capturer(Hyprland(instance), create_identifier, proc)


def create_visiting_capturer(paths: Paths, store: Store, instance: str) -> Capturer:
    """For a command from a shell, which may run in a sandbox or a login that apps don't share.

    So windows are compared with the daemon, which runs where apps get launched.
    """
    proc = Proc()
    pid = store.daemon()
    if pid is None:
        raise StoreError("the service omarchy-reopen-windows isn't running")
    return create_capturer(paths, instance, proc, proc.read(pid))


def run_daemon(paths: Paths, store: Store) -> None:
    instance = daemon.current_instance()
    proc = Proc()
    capturer = create_capturer(paths, instance, proc, proc.read(os.getpid()))
    with closing(Events(socket_path(paths.runtime, instance))) as events:
        restorer = Restorer(store, Hyprland(instance), capturer, proc, events, instance)
        daemon.run(store, capturer, restorer, events, instance)


def leave_session(paths: Paths, action: str, *, now: bool) -> bool:
    """Whether the session may end."""
    instance = daemon.current_instance()
    try:
        store = Store(paths.state)
    except StoreError, OSError:
        return leaving.goes_on(action, leaving.NOT_SAVED, now=now)
    with closing(store):
        # The shim runs this in a unit of its own, so under the same conditions as the apps.
        proc = Proc()
        capturer = create_capturer(paths, instance, proc, proc.read(os.getpid()))
        return leaving.leave(store, capturer, instance, action, now=now)


def save(paths: Paths, store: Store) -> None:
    instance = daemon.current_instance()
    taken_at = history.since_boot()
    captured = create_visiting_capturer(paths, store, instance).capture_soon()
    if not history.save_now(store, instance, captured.snapshot, taken_at):
        raise StoreError(
            "a restore or a shutdown is under way, or omarchy-reopen-windows is off or hasn't started"
        )
    print(f"Saved {len(captured.snapshot.windows)} windows.")


def show_status(paths: Paths, store: Store) -> None:
    session = store.read_session()
    if session is None:
        print("omarchy-reopen-windows hasn't run yet.")
    else:
        print(f"Saving and restoring: {'on' if session.enabled else 'off'}")
        restores = session.enabled and not session.skip_next
        print(f"Next login:           {'restores' if restores else 'starts without restoring'}")
        print(f"This session:         {session.phase}")
    for generation in Generation:
        label = f"Saved, {generation}:".ljust(LABEL_WIDTH)
        try:
            saved = store.load(generation)
        except (SnapshotError, StoreError) as error:
            print(f"{label}can't be used: {error}")
            continue
        if saved:
            written = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(store.written_at(generation)))
            print(f"{label}{_describe(saved)}, {written}")
    for app in registry.load(paths.registry, paths.home).apps.values():
        # The list has apps that aren't installed. But with one path of two, it is likely out of date.
        paths_of_app = (*app.executables, app.launch[0])
        for path in paths_of_app:
            if not os.path.exists(path) and any(map(os.path.exists, paths_of_app)):
                print(f"Check apps.toml:      {app.id}, {path} is missing")
    if "HYPRLAND_INSTANCE_SIGNATURE" in os.environ:
        captured = create_visiting_capturer(paths, store, daemon.current_instance()).capture_soon()
        print(f"Open and saved:       {_describe(captured.snapshot)}")
        for reason, count in sorted(captured.skipped.items()):
            print(f"Left out:             {count}, because {reason}")


def _describe(desktop: Snapshot) -> str:
    return (
        ", ".join(f"{count} {menu.shorten(app)}" for app, count in sorted(count_apps(desktop).items()))
        or "no windows"
    )
