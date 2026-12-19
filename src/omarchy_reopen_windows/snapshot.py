"""What is saved about a desktop: which registered apps were open, and where.

A snapshot is read back at login and decides what gets launched, so the parser takes nothing on
trust. It accepts exactly what `to_json` writes and rejects the file otherwise.
"""

import json
import os
import re
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace

from omarchy_reopen_windows.registry import is_app_id

VERSION = 1
MAX_BYTES = 1024 * 1024
MAX_WINDOWS = 200
MAX_WORKSPACES = 100
MAX_MONITORS = 16
MAX_COORDINATE = 100_000
MAX_DIRECTORY_BYTES = 4095
MAX_NAME = 64
# A column's share of the monitor. What Hyprland offers lies well within these.
MIN_COLUMN_WIDTH, MAX_COLUMN_WIDTH = 0.01, 10.0
NUMBERED_WORKSPACE = re.compile(r"[1-9][0-9]{0,8}")


class SnapshotError(Exception):
    """The snapshot can't be used. The message names the field, never its value."""


@dataclass(frozen=True, slots=True)
class Monitor:
    name: str
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class Workspace:
    name: str
    """As Hyprland selects it: "3", "name:mail" or "special:notes"."""
    monitor: str
    layout: str
    shown: bool
    """Whether its monitor showed it."""
    columns: tuple[float, ...]
    """Widths of the scrolling layout's columns, left to right. Empty for any other layout."""
    focus: int | None
    """Index of the window that last had focus here. Its position also gives the viewport."""


@dataclass(frozen=True, slots=True)
class Terminal:
    directory: str | None
    tui: str | None
    """A name from the registry."""


@dataclass(frozen=True, slots=True)
class Window:
    app: str
    workspace: str
    x: int
    """Relative to the monitor of its workspace, as is `y`."""
    y: int
    width: int
    height: int
    floating: bool
    pinned: bool
    fullscreen: int
    """Hyprland's mode: 0 none, 1 maximized, 2 fullscreen, 3 both."""
    focus_rank: int
    """0 for the window that had focus last."""
    column: int | None
    row: int | None
    terminal: Terminal | None


@dataclass(frozen=True, slots=True)
class Snapshot:
    monitors: tuple[Monitor, ...]
    workspaces: tuple[Workspace, ...]
    windows: tuple[Window, ...]

    def to_json(self) -> bytes:
        document = {"version": VERSION, **asdict(self)}
        return json.dumps(document, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode()


EMPTY = Snapshot((), (), ())


def from_json(data: bytes) -> Snapshot:
    if len(data) > MAX_BYTES:
        raise SnapshotError("the file is too large")
    try:
        document = json.loads(data)
    except (ValueError, RecursionError) as error:
        raise SnapshotError("the file is not JSON") from error
    top = _Fields("snapshot", document)
    if top.integer("version", 0, 1_000_000) != VERSION:
        raise SnapshotError("snapshot.version is not supported")
    snapshot = Snapshot(
        monitors=top.items("monitors", MAX_MONITORS, _monitor),
        workspaces=top.items("workspaces", MAX_WORKSPACES, _workspace),
        windows=top.items("windows", MAX_WINDOWS, _window),
    )
    top.finish()
    check(snapshot)
    return snapshot


def check(snapshot: Snapshot) -> None:
    """Reject parts that don't fit together."""
    monitors = {monitor.name for monitor in snapshot.monitors}
    workspaces = {workspace.name: workspace for workspace in snapshot.workspaces}
    if len(monitors) != len(snapshot.monitors) or len(workspaces) != len(snapshot.workspaces):
        raise SnapshotError("a monitor or workspace is listed twice")
    rows: dict[tuple[str, int], list[int]] = {}
    for window in snapshot.windows:
        if window.workspace not in workspaces:
            raise SnapshotError("a window is on a workspace that isn't listed")
        if (window.column is None) != (window.row is None):
            raise SnapshotError("a window has only half a place in the layout")
        if window.column is not None and window.row is not None:
            if window.floating:
                raise SnapshotError("a floating window has a place in the layout")
            rows.setdefault((window.workspace, window.column), []).append(window.row)
    for workspace in snapshot.workspaces:
        if workspace.monitor not in monitors:
            raise SnapshotError("a workspace is on a monitor that isn't listed")
        if workspace.focus is not None and (
            workspace.focus >= len(snapshot.windows)
            or snapshot.windows[workspace.focus].workspace != workspace.name
        ):
            raise SnapshotError("a workspace's focus is on a window elsewhere")
        for column in range(len(workspace.columns)):
            stacked = rows.pop((workspace.name, column), [])
            if not stacked or sorted(stacked) != list(range(len(stacked))):
                raise SnapshotError("a column has a gap")
    if rows:
        raise SnapshotError("a window is in a column that isn't listed")


def count_apps(snapshot: Snapshot) -> dict[str, int]:
    return dict(Counter(window.app for window in snapshot.windows))


def carry(live: Snapshot, saved: Snapshot, expected: Mapping[str, int]) -> Snapshot:
    """`live`, plus as many `saved` windows as it takes to have the `expected` number for each app.

    For windows that went away although the user closed none. Their columns go to the right of the
    live ones. Carrying into the same desktop again gives the same result.
    """
    missing = _missing(live, saved, expected)
    if not missing:
        return live
    workspaces = {workspace.name: workspace for workspace in live.workspaces}
    before = {workspace.name: workspace for workspace in saved.workspaces}
    covered = {
        (workspace.monitor, _is_special(workspace)) for workspace in live.workspaces if workspace.shown
    }
    for name in {saved.windows[index].workspace for index in missing} - workspaces.keys():
        old = before[name]
        shown = old.shown and (old.monitor, _is_special(old)) not in covered
        workspaces[name] = replace(old, columns=(), focus=None, shown=shown)
    columns: dict[tuple[str, int], int] = {}
    heights: dict[tuple[str, int], int] = {}
    placed = {}
    for index in sorted(
        missing, key=lambda index: (saved.windows[index].column or 0, saved.windows[index].row or 0)
    ):
        window = saved.windows[index]
        now, old = workspaces[window.workspace], before[window.workspace]
        column = row = None
        if window.column is not None and now.layout == old.layout:
            place = (window.workspace, window.column)
            if place not in columns:
                columns[place] = len(now.columns)
                now = replace(now, columns=(*now.columns, old.columns[window.column]))
            column, row = columns[place], heights.get(place, 0)
            heights[place] = row + 1
        workspaces[window.workspace] = now
        placed[index] = replace(window, column=column, row=row)
    windows = list(live.windows)
    # Ranks can have gaps, where a window has focus that isn't saved.
    oldest = max((window.focus_rank for window in live.windows), default=-1)
    by_focus = sorted(placed, key=lambda index: saved.windows[index].focus_rank)
    for index in sorted(placed):
        window = placed[index]
        if before[window.workspace].focus == index and workspaces[window.workspace].focus is None:
            workspaces[window.workspace] = replace(workspaces[window.workspace], focus=len(windows))
        windows.append(replace(window, focus_rank=oldest + 1 + by_focus.index(index)))
    used = {workspace.monitor for workspace in workspaces.values()}
    names = {monitor.name for monitor in live.monitors}
    unplugged = (monitor for monitor in saved.monitors if monitor.name in used - names)
    return Snapshot((*live.monitors, *unplugged), tuple(workspaces.values()), tuple(windows))


def _missing(live: Snapshot, saved: Snapshot, expected: Mapping[str, int]) -> list[int]:
    """Which saved windows to add, as indexes.

    The surest matches are made first, over all windows. What is left for the last step is a guess:
    a terminal in a folder that none had before could be any of those that aren't matched yet.
    """
    missing = []
    for app, count in expected.items():
        left = [index for index, window in enumerate(saved.windows) if window.app == app]
        open_now = [window for window in live.windows if window.app == app]
        add = max(0, count - len(open_now))
        for alike in (
            lambda a, b: a.terminal == b.terminal and a.workspace == b.workspace,
            lambda a, b: a.terminal == b.terminal,
            lambda a, b: a.workspace == b.workspace,
            lambda a, b: True,
        ):
            unmatched = []
            for window in open_now:
                match = next((index for index in left if alike(window, saved.windows[index])), None)
                if match is None:
                    unmatched.append(window)
                else:
                    left.remove(match)
            open_now = unmatched
        missing += left[:add]
    return missing


def _is_special(workspace: Workspace) -> bool:
    return workspace.name.partition(":")[0] == "special"


class _Fields:
    """A JSON object whose fields are taken one by one, so that `finish` can reject an extra one."""

    def __init__(self, name: str, value: object) -> None:
        if not isinstance(value, Mapping):
            raise SnapshotError(f"{name} is not an object")
        self._name = name
        self._left = dict(value)

    def take(self, field: str) -> object:
        if field not in self._left:
            raise SnapshotError(f"{self._name}.{field} is missing")
        return self._left.pop(field)

    def finish(self) -> None:
        if self._left:
            raise SnapshotError(f"{self._name} has an unknown field")

    def fail(self, field: str) -> SnapshotError:
        return SnapshotError(f"{self._name}.{field} is not valid")

    def integer(self, field: str, low: int, high: int) -> int:
        value = self.take(field)
        # In Python, True is an int.
        if type(value) is not int or not low <= value <= high:
            raise self.fail(field)
        return value

    def optional_integer(self, field: str, high: int) -> int | None:
        if field in self._left and self._left[field] is None:
            self.take(field)
            return None
        return self.integer(field, 0, high)

    def boolean(self, field: str) -> bool:
        value = self.take(field)
        if not isinstance(value, bool):
            raise self.fail(field)
        return value

    def text(self, field: str, valid: Callable[[str], bool]) -> str:
        value = self.take(field)
        if not isinstance(value, str) or not valid(value):
            raise self.fail(field)
        return value

    def optional_text(self, field: str, valid: Callable[[str], bool]) -> str | None:
        if field in self._left and self._left[field] is None:
            self.take(field)
            return None
        return self.text(field, valid)

    def items[T](self, field: str, most: int, parse: Callable[[object], T]) -> tuple[T, ...]:
        values = self.take(field)
        if not isinstance(values, list) or len(values) > most:
            raise self.fail(field)
        return tuple(parse(value) for value in values)


def is_name(text: str) -> bool:
    return 0 < len(text) <= MAX_NAME and text.isprintable()


def is_workspace_name(text: str) -> bool:
    kind, colon, name = text.partition(":")
    if not colon:
        return text == "special" or NUMBERED_WORKSPACE.fullmatch(text) is not None
    return kind in ("name", "special") and is_name(name)


def is_directory(text: str) -> bool:
    try:
        size = len(text.encode())
    except UnicodeEncodeError:
        return False
    return size <= MAX_DIRECTORY_BYTES and "\0" not in text and os.path.isabs(text)


def _monitor(value: object) -> Monitor:
    fields = _Fields("monitor", value)
    monitor = Monitor(
        name=fields.text("name", is_name),
        width=fields.integer("width", 1, MAX_COORDINATE),
        height=fields.integer("height", 1, MAX_COORDINATE),
    )
    fields.finish()
    return monitor


def _workspace(value: object) -> Workspace:
    fields = _Fields("workspace", value)
    workspace = Workspace(
        name=fields.text("name", is_workspace_name),
        monitor=fields.text("monitor", is_name),
        layout=fields.text("layout", is_name),
        shown=fields.boolean("shown"),
        columns=fields.items("columns", MAX_WINDOWS, _column_width),
        focus=fields.optional_integer("focus", MAX_WINDOWS),
    )
    fields.finish()
    return workspace


def _column_width(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise SnapshotError("a column's width is not a number")
    # NaN fails this too.
    if not MIN_COLUMN_WIDTH <= value <= MAX_COLUMN_WIDTH:
        raise SnapshotError("a column's width is out of range")
    return float(value)


def _window(value: object) -> Window:
    fields = _Fields("window", value)
    window = Window(
        app=fields.text("app", is_app_id),
        workspace=fields.text("workspace", is_workspace_name),
        x=fields.integer("x", -MAX_COORDINATE, MAX_COORDINATE),
        y=fields.integer("y", -MAX_COORDINATE, MAX_COORDINATE),
        width=fields.integer("width", 1, MAX_COORDINATE),
        height=fields.integer("height", 1, MAX_COORDINATE),
        floating=fields.boolean("floating"),
        pinned=fields.boolean("pinned"),
        fullscreen=fields.integer("fullscreen", 0, 3),
        focus_rank=fields.integer("focus_rank", 0, 1_000_000),
        column=fields.optional_integer("column", MAX_WINDOWS),
        row=fields.optional_integer("row", MAX_WINDOWS),
        terminal=_terminal(fields.take("terminal")),
    )
    fields.finish()
    return window


def _terminal(value: object) -> Terminal | None:
    if value is None:
        return None
    fields = _Fields("terminal", value)
    terminal = Terminal(
        directory=fields.optional_text("directory", is_directory),
        tui=fields.optional_text("tui", is_app_id),
    )
    fields.finish()
    return terminal
