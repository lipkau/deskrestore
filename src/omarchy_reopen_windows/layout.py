"""Puts windows that are on their workspace back into their place in it.

How the scrolling and the dwindle layout are rebuilt is adapted from omarchy-last-session, Copyright (c)
2026 Aleksandr Smyshliaev, under the MIT License in licenses/omarchy-last-session.txt.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from itertools import pairwise

from omarchy_reopen_windows.hypr import Client, Hyprland, HyprlandError, Monitor, Seat
from omarchy_reopen_windows.snapshot import Snapshot, Window, Workspace, is_special

# Borders and rounding make a window miss its place by this much.
CLOSE = 4


@dataclass(frozen=True, slots=True)
class Tile:
    address: str
    saved: Window

    @property
    def seat(self) -> tuple[int | None, int | None]:
        return self.saved.column, self.saved.row


def arrange(hyprland: Hyprland, source: Snapshot, placed: Mapping[int, str]) -> int:
    """`placed` has the address of each window that came back, by its index in `source`.

    Returns how many workspaces or windows couldn't be put back exactly. Those stay usable as they are.
    """
    used = {source.windows[index].workspace for index in placed}
    workspaces = [workspace for workspace in source.workspaces if workspace.name in used]
    steps = [
        partial(_move_to_monitors, hyprland, workspaces),
        *(partial(_rebuild, hyprland, source, workspace, placed) for workspace in workspaces),
        *(
            partial(_restore_state, hyprland, source, source.windows[index], address)
            for index, address in placed.items()
        ),
        partial(_show, hyprland, source, placed),
    ]
    failures = 0
    for step in steps:
        try:
            step()
        except HyprlandError:
            failures += 1
    return failures


def _move_to_monitors(hyprland: Hyprland, workspaces: Sequence[Workspace]) -> None:
    monitors = {monitor.name for monitor in hyprland.monitors()}
    monitor_of = {workspace.name: workspace.monitor for workspace in hyprland.workspaces()}
    for workspace in workspaces:
        # A special workspace appears on whichever monitor asks for it.
        there = is_special(workspace) or monitor_of.get(workspace.name) in (None, workspace.monitor)
        if not there and workspace.monitor in monitors:
            hyprland.move_workspace(workspace.name, workspace.monitor)


def _restore_state(hyprland: Hyprland, source: Snapshot, saved: Window, address: str) -> None:
    if saved.floating:
        hyprland.resize(address, saved.width, saved.height)
        monitor_of = {workspace.name: workspace.monitor for workspace in source.workspaces}
        before = {monitor.name: monitor for monitor in source.monitors}[monitor_of[saved.workspace]]
        for monitor in hyprland.monitors():
            # On a monitor of another size, the window could end up out of sight.
            if (monitor.name, monitor.width, monitor.height) == (before.name, before.width, before.height):
                hyprland.move(address, monitor.x + saved.x, monitor.y + saved.y)
        if saved.pinned:
            hyprland.pin(address)
    if saved.fullscreen:
        hyprland.set_fullscreen(address, saved.fullscreen)


def _show(hyprland: Hyprland, source: Snapshot, placed: Mapping[int, str]) -> None:
    """Show on each monitor what it showed, and give focus to the window that had it last."""
    monitors = {monitor.name for monitor in hyprland.monitors()}
    shown = [
        workspace
        for workspace in source.workspaces
        if workspace.shown and not is_special(workspace) and workspace.monitor in monitors
    ]

    def age(workspace: Workspace) -> int:
        ranks = [window.focus_rank for window in source.windows if window.workspace == workspace.name]
        return min(ranks, default=len(source.windows))

    # The one used last gets its turn last, because each of these also moves the focus.
    for workspace in sorted(shown, key=age, reverse=True):
        hyprland.focus_workspace(workspace.name)
        if workspace.focus is not None and workspace.focus in placed:
            hyprland.focus_window(placed[workspace.focus])


def _rebuild(hyprland: Hyprland, source: Snapshot, workspace: Workspace, placed: Mapping[int, str]) -> None:
    """Only a workspace that holds exactly the tiles it had. Any other keeps the order it has now."""
    saved = [
        (index, window) for index, window in enumerate(source.windows) if window.workspace == workspace.name
    ]
    tiles = [
        Tile(placed[index], window) for index, window in saved if not window.floating and index in placed
    ]
    live = [client for client in hyprland.clients() if client.workspace == workspace.name]
    now = next((found for found in hyprland.workspaces() if found.name == workspace.name), None)
    if (
        not tiles
        or len(tiles) != sum(not window.floating for _, window in saved)
        or {tile.address for tile in tiles} != {client.address for client in live if not client.floating}
        or any(client.grouped or client.fullscreen for client in live)
        or now is None
        or now.layout != workspace.layout
        or is_special(workspace)
    ):
        return
    if workspace.layout == "dwindle":
        _rebuild_dwindle(hyprland, tiles)
    elif workspace.layout == "scrolling" and workspace.columns:
        monitor = next((monitor for monitor in hyprland.monitors() if monitor.name == now.monitor), None)
        if monitor is None:
            raise HyprlandError("a monitor went away")
        focused = placed.get(workspace.focus) if workspace.focus is not None else None
        _Scrolling(hyprland, workspace, tiles).rebuild(focused, monitor)


class _Scrolling:
    """Every step checks that Hyprland did what it was asked, and raises when it didn't."""

    def __init__(self, hyprland: Hyprland, workspace: Workspace, tiles: Sequence[Tile]) -> None:
        self._hyprland = hyprland
        self._widths = workspace.columns
        self._tiles = sorted(tiles, key=lambda tile: (tile.saved.column or 0, tile.saved.row or 0))

    def rebuild(self, focused: str | None, monitor: Monitor) -> None:
        if not self._goes_right():
            return
        self._reorder()
        self._resize_rows()
        self._resize_columns()
        tile = next((tile for tile in self._tiles if tile.address == focused), None)
        if tile:
            self._scroll_to(tile, monitor)

    def _seats(self) -> dict[str, Seat]:
        seats = self._hyprland.seats()
        if not all(tile.address in seats for tile in self._tiles):
            raise HyprlandError("a tile went away")
        return {tile.address: seats[tile.address] for tile in self._tiles}

    def _clients(self) -> dict[str, Client]:
        clients = {client.address: client for client in self._hyprland.clients()}
        if not all(tile.address in clients for tile in self._tiles):
            raise HyprlandError("a tile went away")
        return clients

    def _goes_right(self) -> bool:
        """The layout can grow in any direction, and Hyprland only tells by where the tiles are."""
        clients = self._clients()
        seats = sorted((seat.column, seat.row, address) for address, seat in self._seats().items())
        firsts = [clients[address] for _, row, address in seats if row == 0]
        if len(firsts) == 1:
            stack = [clients[address] for _, _, address in seats]
            return all(a.y + a.height <= b.y for a, b in pairwise(stack))
        return all(a.x + a.width <= b.x for a, b in pairwise(firsts))

    def _focus(self, address: str) -> None:
        self._hyprland.focus_window(address)
        if self._hyprland.active_window() != address:
            raise HyprlandError("a tile didn't take the focus")

    def _tell(self, address: str, message: str) -> None:
        self._focus(address)
        self._hyprland.tell_layout(address, message)

    def _reorder(self) -> None:
        seats = self._seats()
        if all((seats[tile.address].column, seats[tile.address].row) == tile.seat for tile in self._tiles):
            return
        # First give every tile a column of its own, then sort those, then stack the tiles again.
        for tile in self._tiles:
            if self._seats()[tile.address].row > 0:
                self._tell(tile.address, "promote")
        for column, tile in enumerate(self._tiles):
            seats = self._seats()
            if seats[tile.address].column != column:
                other = next((address for address, seat in seats.items() if seat.column == column), None)
                if other is None:
                    raise HyprlandError("a column is missing")
                self._hyprland.swap(tile.address, other)
        seats = self._seats()
        if any(seats[tile.address].column != column for column, tile in enumerate(self._tiles)):
            raise HyprlandError("the columns are in another order")
        above = self._tiles[0]
        for tile in self._tiles:
            if tile.saved.row == 0:
                above = tile
            else:
                self._tell(above.address, "consume")
        self._check_seats()

    def _check_seats(self) -> None:
        seats = self._seats()
        if any((seats[tile.address].column, seats[tile.address].row) != tile.seat for tile in self._tiles):
            raise HyprlandError("the columns are in another order")

    def _resize_rows(self) -> None:
        targets = self._row_targets()
        clients = self._clients()
        up = [address for address, y in targets.items() if clients[address].y > y]
        down = [address for address, y in reversed(targets.items()) if clients[address].y < y]
        # In this order no row is in the way of the next one.
        for address in up + down:
            self._focus(address)
            if change := self._clients()[address].y - targets[address]:
                self._hyprland.resize_by(address, 0, change)

    def _row_targets(self) -> dict[str, int]:
        """The upper edge of each row but the first, in proportion to the height there is now."""
        clients = self._clients()
        targets = {}
        for column in range(len(self._widths)):
            rows = [tile for tile in self._tiles if tile.saved.column == column]
            first, last = rows[0], rows[-1]
            top, height = first.saved.y, last.saved.y + last.saved.height - first.saved.y
            now = clients[first.address].y
            height_now = clients[last.address].y + clients[last.address].height - now
            for tile in rows[1:]:
                if height > 0:
                    targets[tile.address] = now + round((tile.saved.y - top) * height_now / height)
        return targets

    def _resize_columns(self) -> None:
        seats = self._seats()
        for tile in self._tiles:
            if tile.saved.row == 0 and tile.saved.column is not None:
                width = self._widths[tile.saved.column]
                if abs(seats[tile.address].width - width) > 0.001:
                    self._tell(tile.address, f"colresize {width}")
        self._check_seats()

    def _scroll_to(self, tile: Tile, monitor: Monitor) -> None:
        """Put the tile that had focus where it was on the screen, and so all the others too."""
        self._focus(tile.address)
        client = self._clients()[tile.address]
        target = monitor.x + tile.saved.x
        if len(self._widths) < 2 or abs(client.width - tile.saved.width) > max(CLOSE, client.width // 50):
            return
        if client.x != target:
            self._hyprland.tell_layout(tile.address, f"move {target - client.x}")
            # That gives focus to the column in the middle. Focusing a tile normally scrolls to it.
            if self._hyprland.active_window() != tile.address:
                self._hyprland.focus_without_scrolling(tile.address)
        if abs(self._clients()[tile.address].x - target) > CLOSE:
            # The move ends by fitting the middle column into view. The tile then was at the far edge, and
            # fitting that one puts it back there.
            self._hyprland.tell_layout(tile.address, "fit_into_view")


type Box = tuple[int, int, int, int]


def _rebuild_dwindle(hyprland: Hyprland, tiles: Sequence[Tile]) -> None:
    """Swap the tiles into place when the splits are the same ones. The splits themselves stay."""
    clients = {client.address: client for client in hyprland.clients()}
    if not all(tile.address in clients for tile in tiles):
        raise HyprlandError("a tile went away")
    wanted = _cells({tile.address: _box(tile.saved) for tile in tiles})
    occupied = _cells({tile.address: _box(clients[tile.address]) for tile in tiles})
    if wanted.keys() != occupied.keys():
        return
    for cell, address in wanted.items():
        if (other := occupied[cell]) != address:
            hyprland.swap(address, other)
            elsewhere = next(found for found, occupant in occupied.items() if occupant == address)
            occupied[cell], occupied[elsewhere] = address, other


def _box(window: Window | Client) -> Box:
    return window.x, window.y, window.x + window.width, window.y + window.height


def _cells(boxes: Mapping[str, Box]) -> dict[Box, str]:
    """Who is where, in terms of the order of all edges. So other split ratios don't matter."""
    across = sorted({edge for box in boxes.values() for edge in (box[0], box[2])})
    down = sorted({edge for box in boxes.values() for edge in (box[1], box[3])})
    return {
        (across.index(left), down.index(top), across.index(right), down.index(bottom)): address
        for address, (left, top, right, bottom) in boxes.items()
    }
