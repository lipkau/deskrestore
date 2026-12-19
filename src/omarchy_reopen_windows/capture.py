"""Takes a snapshot of the desktop."""

import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from omarchy_reopen_windows import snapshot
from omarchy_reopen_windows.hypr import Client, Hyprland, HyprlandError, Monitor, Seat, Workspace
from omarchy_reopen_windows.identity import Identifier, UnverifiedError
from omarchy_reopen_windows.proc import Proc, ProcessGoneError, ProcessHiddenError, ProcessUnreadableError
from omarchy_reopen_windows.registry import Adapter
from omarchy_reopen_windows.snapshot import MAX_COLUMN_WIDTH, MIN_COLUMN_WIDTH, Snapshot, Terminal, Window
from omarchy_reopen_windows.terminal import UNKNOWN, read_terminal

SCROLLING = "scrolling"


class UnsteadyError(Exception):
    """The desktop changed while it was read. The next attempt will do better."""


UNREADABLE = (HyprlandError, ProcessHiddenError, ProcessUnreadableError, UnsteadyError)


@dataclass(frozen=True, slots=True)
class Capture:
    snapshot: Snapshot
    clients: tuple[Client, ...]
    """The live window behind each of the snapshot's windows, in the same order. Never saved."""
    skipped: Mapping[str, int]
    """How many windows were left out, by reason."""
    processes: Mapping[int, int]
    """When each process behind those clients started, by PID."""


@dataclass(frozen=True, slots=True)
class LiveWindow:
    client: Client
    app: str
    terminal: Terminal | None
    started: int
    """When its process started."""


class Capturer:
    def __init__(self, hyprland: Hyprland, create_identifier: Callable[[], Identifier], proc: Proc) -> None:
        """`create_identifier` reads the registry, which the user can change at any time."""
        self._hyprland = hyprland
        self.create_identifier = create_identifier
        self._proc = proc

    def capture(self) -> Capture:
        """Raises one of UNREADABLE rather than guess."""
        clients = self._hyprland.clients()
        monitors = self._hyprland.monitors()
        workspaces = self._hyprland.workspaces()
        scrolling = any(workspace.layout == SCROLLING for workspace in workspaces)
        seats = self._hyprland.seats() if scrolling else {}
        windows, skipped = self.identify(clients)
        # These were separate questions, so make sure that all answers are about the same desktop.
        again = (self._hyprland.clients(), self._hyprland.monitors(), self._hyprland.workspaces())
        if again != (clients, monitors, workspaces):
            raise UnsteadyError("the desktop changed while it was read")
        return Capture(
            _snapshot(windows, monitors, workspaces, seats),
            tuple(window.client for window in windows),
            skipped,
            {window.client.pid: window.started for window in windows},
        )

    def capture_soon(self, seconds: float = 5.0) -> Capture:
        """Try again for a while, for someone who waits for the answer."""
        deadline = time.monotonic() + seconds
        with self._hyprland.answers_by(deadline):
            while True:
                try:
                    return self.capture()
                except UNREADABLE:
                    if time.monotonic() >= deadline:
                        raise
                time.sleep(0.2)

    def identify(self, clients: Sequence[Client]) -> tuple[list[LiveWindow], Mapping[str, int]]:
        """The windows of registered apps, and how many others there are by reason."""
        identifier = self.create_identifier()
        windows = []
        skipped = Counter[str]()
        # Under XWayland too, the PID isn't the window's own claim. Hyprland gets it from the X server.
        windows_of = Counter(client.pid for client in clients)
        for client in clients:
            try:
                window = self._identify(client, identifier, alone=windows_of[client.pid] == 1)
            except UnverifiedError as error:
                skipped[str(error)] += 1
            except ProcessGoneError:
                # Its window is about to go too, or belongs to a process that Hyprland can't name.
                skipped["its process is gone"] += 1
            else:
                windows.append(window)
        return windows, skipped

    def _identify(self, client: Client, identifier: Identifier, *, alone: bool) -> LiveWindow:
        with self._proc.pin(client.pid) as pin:
            try:
                with identifier.verified(client.pid, client.window_class) as verified:
                    app = verified.app
                    terminal = None
                    if app.adapter is Adapter.TERMINAL:
                        # One process with several windows can't say which shell is in which.
                        terminal = read_terminal(verified, identifier, self._proc) if alone else UNKNOWN
                    return LiveWindow(client, app.id, terminal, verified.process.start_time)
            except ProcessUnreadableError as error:
                if pin.alive():
                    raise
                raise ProcessGoneError("it ended") from error


def _snapshot(
    windows: Sequence[LiveWindow],
    monitors: Sequence[Monitor],
    workspaces: Sequence[Workspace],
    seats: Mapping[str, Seat],
) -> Snapshot:
    monitor_of = {monitor.name: monitor for monitor in monitors}
    by_name = {workspace.name: workspace for workspace in workspaces}
    if any(workspace.monitor not in monitor_of for workspace in workspaces):
        raise UnsteadyError("a workspace is on no monitor")
    if any(window.client.workspace not in by_name for window in windows):
        raise UnsteadyError("a window is on no workspace")
    used = {window.client.workspace for window in windows}
    shown = {name for monitor in monitors for name in monitor.shown}
    index = {window.client.address: position for position, window in enumerate(windows)}
    places: dict[str, tuple[int, int]] = {}
    saved_workspaces = []
    for workspace in workspaces:
        if workspace.name not in used | shown:
            continue
        clients = [window.client for window in windows if window.client.workspace == workspace.name]
        columns: tuple[float, ...] = ()
        if workspace.layout == SCROLLING:
            columns, seated = _columns(clients, seats)
            places |= seated
        saved_workspaces.append(
            snapshot.Workspace(
                name=workspace.name,
                monitor=workspace.monitor,
                layout=workspace.layout,
                shown=workspace.name in shown,
                columns=columns,
                focus=index.get(workspace.last_window),
            )
        )
    result = Snapshot(
        tuple(snapshot.Monitor(monitor.name, monitor.width, monitor.height) for monitor in monitors),
        tuple(saved_workspaces),
        tuple(
            _window(window, monitor_of[by_name[window.client.workspace].monitor], places)
            for window in windows
        ),
    )
    try:
        snapshot.check(result)
    except snapshot.SnapshotError as error:
        raise UnsteadyError(str(error)) from error
    return result


def _columns(
    clients: Sequence[Client], seats: Mapping[str, Seat]
) -> tuple[tuple[float, ...], dict[str, tuple[int, int]]]:
    """Widths and places of the tiles that are saved, closing the gaps of those that aren't.

    Nothing when a tile's place isn't known, or when windows share one as they do in a group.
    """
    tiles = [client for client in clients if not client.floating]
    stacks: dict[int, dict[int, str]] = {}
    for client in tiles:
        seat = seats.get(client.address)
        if seat is None or not MIN_COLUMN_WIDTH <= seat.width <= MAX_COLUMN_WIDTH:
            return (), {}
        stacks.setdefault(seat.column, {})[seat.row] = client.address
    if sum(len(stack) for stack in stacks.values()) != len(tiles):
        return (), {}
    ordered = [[stack[row] for row in sorted(stack)] for _, stack in sorted(stacks.items())]
    places = {
        address: (column, row) for column, stack in enumerate(ordered) for row, address in enumerate(stack)
    }
    return tuple(seats[stack[0]].width for stack in ordered), places


def _window(window: LiveWindow, monitor: Monitor, places: Mapping[str, tuple[int, int]]) -> Window:
    client = window.client
    column, row = places.get(client.address, (None, None))
    return Window(
        app=window.app,
        workspace=client.workspace,
        x=client.x - monitor.x,
        y=client.y - monitor.y,
        width=client.width,
        height=client.height,
        floating=client.floating,
        pinned=client.pinned,
        fullscreen=client.fullscreen,
        focus_rank=max(0, client.focus_rank),
        column=column,
        row=row,
        terminal=window.terminal,
    )
