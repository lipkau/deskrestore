"""Brings the windows of a snapshot back at login, once."""

import contextlib
import os
import time
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass

from omarchy_reopen_windows import history
from omarchy_reopen_windows.capture import UNREADABLE, Capturer, LiveWindow
from omarchy_reopen_windows.files import UntrustedFileError
from omarchy_reopen_windows.hypr import Client, Events, Hyprland, HyprlandError, Monitor
from omarchy_reopen_windows.identity import Identifier, UnverifiedError
from omarchy_reopen_windows.launch import has_environment, launch
from omarchy_reopen_windows.layout import arrange
from omarchy_reopen_windows.proc import Proc, ProcessUnreadableError
from omarchy_reopen_windows.registry import Adapter, App, RegistryError
from omarchy_reopen_windows.session import Phase, SessionError
from omarchy_reopen_windows.snapshot import Snapshot, count_apps, find_missing
from omarchy_reopen_windows.store import Store, StoreError

MONITOR_SECONDS = 10.0
# A monitor that was there before can take longer than the first one, or it was unplugged. And a desktop
# that was changed a lot may never set what Omarchy does.
COMPLETE_SECONDS = 5.0
LONGEST = 60.0
# Right after a login everything starts at once. What has not come by then is taken for missing.
QUIET = 30.0
POLL = 0.3
# When an app from the menu hasn't opened another window for this long, one launch opens no more of them.
SETTLED = 2.0
# And this long when its window floats although the saved one didn't, as splash screens do.
SPLASH = 10.0


@dataclass(frozen=True, slots=True)
class Outcome:
    missing: Mapping[str, int]
    """The apps that didn't all come back, and how many windows they had."""
    remarks: tuple[str, ...]
    """What the user should know."""


class Restorer:
    def __init__(
        self, store: Store, hyprland: Hyprland, capturer: Capturer, proc: Proc, events: Events, instance: str
    ) -> None:
        self._store = store
        self._hyprland = hyprland
        self._capturer = capturer
        self._proc = proc
        self._events = events
        self._instance = instance
        self._user_is_busy = False
        self._seen: set[str] = set()
        self._view: tuple[list[Monitor], str] = [], ""
        self._failures = 0

    def wait_for_desktop(self, saved_monitors: Collection[str]) -> None:
        start = time.monotonic()
        while (waited := time.monotonic() - start) < MONITOR_SECONDS:
            with contextlib.suppress(HyprlandError):
                names = {monitor.name for monitor in self._hyprland.monitors()}
                complete = names.issuperset(saved_monitors) and has_environment()
                if names and (complete or waited >= COMPLETE_SECONDS):
                    return
            self._events.wait(POLL)
        raise HyprlandError("there is no monitor")

    def run(self, source: Snapshot) -> Outcome:
        counts = count_apps(source)
        try:
            identifier = self._capturer.create_identifier()
            live = self._capturer.capture_soon()
            self._seen = {client.id for client in self._hyprland.clients()}
            self._view = self._look()
        except UNREADABLE:
            return Outcome(counts, ("The open windows couldn't be read.",))
        except RegistryError, UntrustedFileError, OSError:
            return Outcome(counts, ("The file apps.toml has a mistake in it.",))
        apps = {app_id: app for app_id in counts if (app := identifier.registry.find(app_id))}
        # An app that the user took off the list isn't missing.
        waiting = [
            index
            for index in find_missing(live.snapshot, source, counts)
            if source.windows[index].app in apps
        ]
        started = history.since_boot()
        units, problems = self._launch(source, waiting, apps, identifier)
        mixed_up = _find_mixed_up(source, apps)
        arrived = self._follow(source, waiting, apps, units, mixed_up, started)
        app_of = {
            client.id: window.app for client, window in zip(live.clients, live.snapshot.windows, strict=True)
        }
        app_of |= {client.id: source.windows[index].app for index, client in arrived.items()}
        placed = self._find_open(arrived, mixed_up, source)
        if placed and not self._user_is_busy and self._goes_on():
            self._failures += arrange(self._hyprland, source, placed)
        # Only now, because any of them can have closed again, also one that was open from the start.
        open_now = Counter(app_of.get(open_id) for open_id in self._read_ids())
        missing = {app for app, count in counts.items() if app in apps and open_now[app] < count}
        if not self._goes_on():
            # Nobody needs to hear it now, and all of it stays saved.
            return Outcome({app: counts[app] for app in missing}, ())
        remarks = (
            [f"Not all windows came back: {', '.join(sorted(apps[app].name for app in missing))}."]
            if missing
            else []
        )
        remarks += problems
        remarks += [
            f"The windows of {apps[app].name} can't be told apart, so they stay where they opened."
            for app in sorted(mixed_up & {source.windows[index].app for index in arrived})
        ]
        if placed and self._user_is_busy:
            remarks.append("You were using the desktop already, so the layout stays as it is.")
        if self._failures:
            remarks.append("Some windows couldn't be put back into their place.")
        return Outcome({app: counts[app] for app in missing}, tuple(remarks))

    def _goes_on(self) -> bool:
        """False once a shutdown has begun, or someone switched omarchy-reopen-windows off."""
        try:
            session = self._store.read_session()
        except SessionError, StoreError:
            return False
        return (
            session is not None
            and session.instance == self._instance
            and session.phase is Phase.RESTORING
            and session.enabled
        )

    def _launch(
        self, source: Snapshot, waiting: list[int], apps: Mapping[str, App], identifier: Identifier
    ) -> tuple[dict[str, int], list[str]]:
        """Returns which unit was started for which window."""
        units = {}
        problems = []
        seen = set()
        # Browsers go first. A web app would start its browser without the windows it had.
        for index in sorted(waiting, key=lambda index: not apps[source.windows[index].app].launches_once):
            app = apps[source.windows[index].app]
            if app.id in seen and (app.launches_once or app.adapter is Adapter.MENU):
                continue
            seen.add(app.id)
            if not self._goes_on():
                break
            # Starting it again would only open an empty window in the one that runs.
            if app.launches_once and self._runs(app, identifier):
                problems.append(f"{app.name} was running already, so it wasn't started again.")
            elif unit := launch(app, source.windows[index]):
                units[unit] = index
            else:
                problems.append(f"{app.name} couldn't be started.")
        return units, problems

    def _runs(self, app: App, identifier: Identifier) -> bool:
        """Whether it runs, also without any window. Omarchy can start a browser like that at login."""
        for pid in self._proc.pids():
            with (
                contextlib.suppress(UnverifiedError, ProcessUnreadableError),
                identifier.verified(pid) as verified,
            ):
                if verified.app.id == app.id:
                    return True
        return False

    def _follow(
        self,
        source: Snapshot,
        waiting: Collection[int],
        apps: Mapping[str, App],
        units: dict[str, int],
        mixed_up: Collection[str],
        launched_at: float,
    ) -> dict[int, Client]:
        """Move each window to its workspace as it opens. Returns them by index in `source`.

        Nothing here changes what is shown or takes the focus from another window.
        """
        arrived: dict[int, Client] = {}
        # Not for an app that ran already: a window it opens now is one that the user asked for.
        started = {source.windows[index].app for index in units.values()}
        left = [index for index in waiting if source.windows[index].app in started]
        counts = count_apps(source)
        start = last = time.monotonic()
        opened_at: dict[str, float] = {}
        # Windows of apps from the menu that were one too many. A splash screen can have the place of one.
        spare: set[str] = set()
        clients: list[Client] = []

        def settled(app_id: str, moment: float) -> bool:
            """Whether the window that opened then is no splash screen, and no other one follows it."""
            floats = any(
                client.floating and not source.windows[index].floating
                for index, client in arrived.items()
                if source.windows[index].app == app_id
            )
            return time.monotonic() >= moment + (SPLASH if floats else SETTLED)

        while (
            (left or not all(settled(app_id, last) for app_id in opened_at))
            and time.monotonic() < min(start + LONGEST, last + QUIET)
            and self._goes_on()
        ):
            self._events.wait(POLL)
            for app_id, moment in list(opened_at.items()):
                index = next((index for index in left if source.windows[index].app == app_id), None)
                if app_id not in {source.windows[index].app for index in arrived}:
                    # That was only a splash screen.
                    del opened_at[app_id]
                    continue
                # Some apps open all their windows again, and others one for each launch. Not for one that is
                # slow: without any window yet, it isn't started a second time.
                if index is not None and settled(app_id, moment):
                    del opened_at[app_id]
                    launches = sum(source.windows[index].app == app_id for index in units.values())
                    if launches < counts[app_id] and (unit := launch(apps[app_id], source.windows[index])):
                        units[unit] = index
            try:
                clients = self._hyprland.clients()
                windows, _ = self._capturer.identify(
                    [c for c in clients if c.id not in self._seen or c.id in spare]
                )
                view = self._look()
            except (*UNREADABLE, RegistryError, UntrustedFileError, OSError):
                continue
            ids = {client.id for client in clients}
            for index, client in list(arrived.items()):
                if client.id not in ids and apps[source.windows[index].app].adapter is Adapter.MENU:
                    del arrived[index]
                    left.append(index)
                    # The windows behind a splash screen get their time from here on.
                    last = time.monotonic()
                    if source.windows[index].app in opened_at:
                        opened_at[source.windows[index].app] = last
            found = {}
            for window in windows:
                index = self._find_place(source, left, apps, units, window, launched_at)
                if index is not None:
                    left.remove(index)
                    found[index] = window
                    spare.discard(window.client.id)
                elif window.client.id not in spare and self._is_from_here(apps, units, window, launched_at):
                    spare.add(window.client.id)
                    last = time.monotonic()
            ours = {window.client.address for window in found.values()}
            self._watch_user(clients, view, ours | {c.address for c in clients if c.id in spare})
            for index, window in found.items():
                arrived[index] = window.client
                last = time.monotonic()
                if apps[window.app].adapter is Adapter.MENU:
                    opened_at[window.app] = last
                if window.app not in mixed_up:
                    self._place(source, index, window)
        # What is still one too many is the user's after all.
        self._watch_opened(client for client in clients if client.id in spare)
        return arrived

    def _look(self) -> tuple[list[Monitor], str]:
        return self._hyprland.monitors(), self._hyprland.active_window()

    def _watch_user(
        self, clients: Collection[Client], view: tuple[list[Monitor], str], ours: Collection[str] = ()
    ) -> None:
        """Notices when the user goes to another workspace or window. When in doubt, it was the user.

        `ours` are the windows that this restore brought back just now.
        """
        (monitors, active), (monitors_before, active_before) = view, self._view
        new = {client.address for client in clients if client.id not in self._seen}
        self._view = view
        self._seen |= {client.id for client in clients}
        in_view = _find_in_view(monitors)
        workspace_of = {client.address: client.workspace for client in clients}
        # A window that opens takes the focus, and one that closes or was moved away hands it on.
        went_to_another = (
            active != active_before
            and active in workspace_of
            and active not in new
            and workspace_of.get(active_before) in in_view
        )
        # Whichever window has the focus by now: one that the restore brought back can have taken it.
        self._watch_opened(client for client in clients if client.address in new.difference(ours))
        if monitors != monitors_before or went_to_another:
            self._user_is_busy = True

    def _watch_opened(self, opened: Iterable[Client]) -> None:
        in_view = _find_in_view(self._view[0])
        if any(client.workspace in in_view for client in opened):
            self._user_is_busy = True

    def _find_open(
        self, arrived: Mapping[int, Client], mixed_up: Collection[str], source: Snapshot
    ) -> dict[int, str]:
        """The addresses of the windows to arrange. Another window can have got one of them by now."""
        try:
            clients = self._hyprland.clients()
            self._watch_user(clients, self._look())
        except HyprlandError:
            return {}
        ids = {client.id for client in clients}
        return {
            index: client.address
            for index, client in arrived.items()
            if client.id in ids and source.windows[index].app not in mixed_up
        }

    def _read_ids(self) -> set[str]:
        """Nothing when Hyprland doesn't answer. All windows then count as missing, and stay saved."""
        with contextlib.suppress(HyprlandError):
            return {client.id for client in self._hyprland.clients()}
        return set()

    def _find_place(
        self,
        source: Snapshot,
        left: Collection[int],
        apps: Mapping[str, App],
        units: Mapping[str, int],
        window: LiveWindow,
        launched_at: float,
    ) -> int | None:
        index = units.get(self._read_unit(window))
        # A shell's startup file can start another app, and that is in the same unit.
        if index is not None and index in left and source.windows[index].app == window.app:
            return index
        app = apps.get(window.app)
        if app is None:
            return None
        # A browser moves itself to another unit. There is only one of it, so all its windows are from here.
        # Of other apps the user can have opened one too.
        if not (app.launches_once or self._is_from_here(apps, units, window, launched_at)):
            return None
        return min((index for index in left if source.windows[index].app == window.app), default=None)

    def _is_from_here(
        self, apps: Mapping[str, App], units: Mapping[str, int], window: LiveWindow, launched_at: float
    ) -> bool:
        """Whether an app from the menu opened it because of a launch, as far as anyone can tell."""
        app = apps.get(window.app)
        if app is None or app.adapter is not Adapter.MENU:
            return False
        # It can also have passed the launch on to a process that was there before.
        return self._read_unit(window) in units or window.started / os.sysconf("SC_CLK_TCK") < launched_at

    def _read_unit(self, window: LiveWindow) -> str:
        with contextlib.suppress(ProcessUnreadableError):
            return self._proc.unit(window.client.pid)
        return ""

    def _place(self, source: Snapshot, index: int, window: LiveWindow) -> None:
        saved, client = source.windows[index], window.client
        try:
            if client.workspace != saved.workspace:
                self._hyprland.move_to_workspace(client.address, saved.workspace)
        except HyprlandError:
            self._failures += 1
        try:
            if client.floating != saved.floating:
                self._hyprland.set_floating(client.address, saved.floating)
        except HyprlandError:
            self._failures += 1


def _find_in_view(monitors: Collection[Monitor]) -> set[str]:
    return {name for monitor in monitors if monitor.focused for name in monitor.shown}


def _find_mixed_up(source: Snapshot, apps: Mapping[str, App]) -> set[str]:
    """Apps that reopen their windows by themselves, and don't say which one belongs on which workspace."""
    places: dict[str, set[tuple[str, bool]]] = {}
    for window in source.windows:
        if window.app in apps and apps[window.app].adapter is Adapter.SESSION:
            places.setdefault(window.app, set()).add((window.workspace, window.floating))
    return {app for app, found in places.items() if len(found) > 1}
