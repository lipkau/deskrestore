"""Hyprland's answers to `hyprctl`, checked and reduced to what omarchy-reopen-windows needs.

Titles come with every answer and are dropped right here.
"""

import json
import math
import os
import re
import select
import socket
import subprocess
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

HYPRCTL = "/usr/bin/hyprctl"
TIMEOUT = 5.0
ADDRESS = re.compile(r"0x[0-9a-f]{1,16}")
# These say nothing about where a window is, and some arrive several times a second.
NOISE = frozenset(
    b"windowtitle windowtitlev2 openlayer closelayer activelayout screencast screencastv2 submap bell "
    b"urgent lockgroups".split()
)


class HyprlandError(Exception):
    """Hyprland gave no answer, or one that makes no sense."""


@dataclass(frozen=True, slots=True)
class Monitor:
    name: str
    x: int
    y: int
    width: int
    height: int
    """Both in the layout's own units, so after scaling and rotation."""
    shown: tuple[str, ...]
    """The workspaces it shows: the regular one, and a special one over it."""
    focused: bool


@dataclass(frozen=True, slots=True)
class Workspace:
    name: str
    """The form Hyprland selects it by: "3", "name:mail" or "special:notes"."""
    monitor: str
    layout: str
    last_window: str


@dataclass(frozen=True, slots=True)
class Client:
    id: str
    """Hyprland never gives it to another window, unlike the address."""
    address: str
    pid: int
    window_class: str
    xwayland: bool
    workspace: str
    x: int
    y: int
    width: int
    height: int
    floating: bool
    pinned: bool
    fullscreen: int
    grouped: bool
    focus_rank: int = field(compare=False)


@dataclass(frozen=True, slots=True)
class Seat:
    """A window's place in the scrolling layout."""

    column: int
    row: int
    width: float


# Reads each tile's place in one go. A window that has none, or goes away meanwhile, is left out.
READ_SEATS = (
    "local rows = {} for _, w in ipairs(hl.get_windows()) do pcall(function() "
    "local l = w.layout local c = l and l.column "
    "if w.mapped and not w.floating and c then "
    "rows[#rows + 1] = table.concat({w.address, c.index, l.index_in_column, c.width}, ' ') end "
    "end) end return table.concat(rows, '\\n')"
)


class Hyprland:
    def __init__(self, instance: str, hyprctl: str = HYPRCTL) -> None:
        self.instance = instance
        self._hyprctl = hyprctl
        self._deadline = float("inf")

    @contextmanager
    def answers_by(self, deadline: float) -> Iterator[None]:
        """For a series of questions whose answers are of no use after that moment."""
        self._deadline = deadline
        try:
            yield
        finally:
            self._deadline = float("inf")

    def monitors(self) -> list[Monitor]:
        return [_monitor(item) for item in self._query("monitors")]

    def workspaces(self) -> list[Workspace]:
        return [_workspace(item) for item in self._query("workspaces")]

    def clients(self) -> list[Client]:
        return [_client(item) for item in self._query("clients")]

    def seats(self) -> dict[str, Seat]:
        seats = {}
        for line in self._request("repl", READ_SEATS).splitlines():
            parts = line.split()
            if len(parts) != 4 or not ADDRESS.fullmatch(parts[0]):
                raise HyprlandError("Hyprland can't say where the scrolling tiles are")
            try:
                seat = Seat(int(parts[1]), int(parts[2]), float(parts[3]))
            except ValueError:
                raise HyprlandError("Hyprland gave a scrolling tile an odd place") from None
            if seat.column < 0 or seat.row < 0 or not math.isfinite(seat.width):
                raise HyprlandError("Hyprland gave a scrolling tile an odd place")
            seats[parts[0]] = seat
        return seats

    def active_window(self) -> str:
        """The address of the window that has focus, or nothing."""
        try:
            answer = json.loads(self._request("-j", "activewindow"))
            address = str(answer.get("address", ""))
        except (ValueError, RecursionError, AttributeError) as error:
            raise HyprlandError("hyprctl activewindow gave an unexpected answer") from error
        return address if ADDRESS.fullmatch(address) else ""

    def move_to_workspace(self, address: str, workspace: str) -> None:
        """Without following it there. The workspace comes into being if it has to."""
        target = f"workspace = {_quote(workspace)}, follow = false"
        self._dispatch(f"hl.dsp.window.move({{ {target}, window = {_window(address)} }})")

    def move_to_monitor(self, address: str, monitor: str) -> None:
        target = f"monitor = {_quote(monitor)}, follow = false"
        self._dispatch(f"hl.dsp.window.move({{ {target}, window = {_window(address)} }})")

    def set_floating(self, address: str, floating: bool) -> None:
        action = "on" if floating else "off"
        self._dispatch(f"hl.dsp.window.float({{ action = '{action}', window = {_window(address)} }})")

    def pin(self, address: str) -> None:
        self._dispatch(f"hl.dsp.window.pin({{ action = 'on', window = {_window(address)} }})")

    def set_fullscreen(self, address: str, mode: int) -> None:
        kind = "fullscreen" if mode & 2 else "maximized"
        self._dispatch(
            f"hl.dsp.window.fullscreen({{ mode = '{kind}', action = 'set', window = {_window(address)} }})"
        )

    def resize(self, address: str, width: int, height: int) -> None:
        self._dispatch(f"hl.dsp.window.resize({{ x = {width}, y = {height}, window = {_window(address)} }})")

    def resize_by(self, address: str, width: int, height: int) -> None:
        change = f"x = {width}, y = {height}, relative = true"
        self._dispatch(f"hl.dsp.window.resize({{ {change}, window = {_window(address)} }})")

    def move(self, address: str, x: int, y: int) -> None:
        self._dispatch(f"hl.dsp.window.move({{ x = {x}, y = {y}, window = {_window(address)} }})")

    def swap(self, address: str, other: str) -> None:
        self._dispatch(f"hl.dsp.window.swap({{ window = {_window(address)}, target = {_window(other)} }})")

    def move_workspace(self, workspace: str, monitor: str) -> None:
        target = f"workspace = {_quote(workspace)}, monitor = {_quote(monitor)}"
        self._dispatch(f"hl.dsp.workspace.move({{ {target} }})")

    def focus_window(self, address: str) -> None:
        self._dispatch(f"hl.dsp.focus({{ window = {_window(address)} }})")

    def focus_workspace(self, workspace: str) -> None:
        self._dispatch(f"hl.dsp.focus({{ workspace = {_quote(workspace)} }})")

    def focus_monitor(self, monitor: str) -> None:
        self._dispatch(f"hl.dsp.focus({{ monitor = {_quote(monitor)} }})")

    def tell_layout(self, address: str, message: str) -> None:
        """A message to the scrolling layout, about the tile that has focus. Fails when another has it."""
        self._run(
            _only_on_shown_workspace(address) + "local focused = hl.get_active_window() "
            "assert(focused and focused.address == window.address, 'the user is elsewhere') "
            f"run(hl.dsp.layout({_quote(message)}))"
        )

    def focus_without_scrolling(self, address: str) -> None:
        """Focus a tile of the shown workspace, but leave the part of the layout that is in view."""
        self._run(
            _only_on_shown_workspace(address) + "run(hl.dsp.layout('inhibit_scroll true')) "
            f"local focused = pcall(run, hl.dsp.focus({{ window = {_window(address)} }})) "
            "run(hl.dsp.layout('inhibit_scroll false')) assert(focused, 'refused')"
        )

    def _dispatch(self, dispatcher: str) -> None:
        self._run(f"run({dispatcher})")

    def _run(self, lua: str) -> None:
        # A dispatcher that fails only says so in what it returns.
        run = "local function run(d) local done = hl.dispatch(d) assert(done and done.ok, 'refused') end "
        if self._request("eval", run + lua) != "ok":
            # The answer can quote what was sent, and that has no place in the journal.
            raise HyprlandError("Hyprland refused to rearrange a window")

    def _query(self, command: str) -> list[Mapping[str, Any]]:
        try:
            answer = json.loads(self._request("-j", command))
        except (ValueError, RecursionError) as error:
            raise HyprlandError(f"hyprctl {command} gave no JSON") from error
        if not isinstance(answer, list) or not all(isinstance(item, dict) for item in answer):
            raise HyprlandError(f"hyprctl {command} gave an unexpected answer")
        return answer

    def _request(self, verb: str, *arguments: str) -> str:
        try:
            done = subprocess.run(
                [self._hyprctl, verb, *arguments],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=max(0.0, min(TIMEOUT, self._deadline - time.monotonic())),
                env={**os.environ, "HYPRLAND_INSTANCE_SIGNATURE": self.instance},
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as error:
            # Not the error's own text: it repeats what was sent.
            raise HyprlandError(f"hyprctl {verb} failed: {type(error).__name__}") from None
        # A class or title can hold any bytes its window likes.
        return done.stdout.decode(errors="replace").strip()


class Events:
    """Hyprland's event socket. It only tells that something changed; what did is read afresh."""

    def __init__(self, path: str) -> None:
        self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._partial = b""
        try:
            self._socket.connect(path)
        except OSError as error:
            self._socket.close()
            raise HyprlandError(f"Hyprland's event socket can't be opened: {error.strerror}") from error

    def close(self) -> None:
        self._socket.close()

    def wait(self, timeout: float) -> bool:
        """True when something changed, False after `timeout`. Raises when Hyprland is gone."""
        deadline = time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            if not select.select([self._socket], [], [], left)[0]:
                return False
            try:
                data = self._socket.recv(65536)
            except OSError as error:
                raise HyprlandError("Hyprland's event socket failed") from error
            if not data:
                raise HyprlandError("Hyprland is gone")
            *lines, self._partial = (self._partial + data).split(b"\n")
            # A title can be as long as it likes. The event's name comes first, so the rest can go.
            self._partial = self._partial[:256]
            if any(line.partition(b">>")[0] not in NOISE for line in lines):
                return True
        return False


def socket_path(runtime_folder: str, instance: str) -> str:
    return os.path.join(runtime_folder, "hypr", instance, ".socket2.sock")


def _quote(text: str) -> str:
    """A Lua string that has only letters and digits as they are.

    hyprctl looks for words such as "/--batch" anywhere in a request, not only where its command is.
    """
    return "'" + "".join(chr(b) if chr(b).isalnum() and b < 128 else f"\\{b:03}" for b in text.encode()) + "'"


def _window(address: str) -> str:
    if not ADDRESS.fullmatch(address):
        raise HyprlandError("a window has an odd address")
    return _quote(f"address:{address}")


def _only_on_shown_workspace(address: str) -> str:
    """Lua that ends the request unless the window is where layout messages go.

    They go to the shown workspace of the focused monitor. The user can switch between two requests, so
    the check and the message have to be in one.
    """
    return (
        f"local window = hl.get_window({_window(address)}) local there = window and window.workspace "
        "local shown = hl.get_active_workspace() "
        "assert(there and shown and not hl.get_active_special_workspace() and there.id == shown.id "
        "and there.addressable_name == shown.addressable_name, 'the user is elsewhere') "
    )


def _monitor(item: Mapping[str, Any]) -> Monitor:
    try:
        width, height = int(item["width"]), int(item["height"])
        # An odd transform turns the picture by a quarter.
        if int(item["transform"]) % 2 == 1:
            width, height = height, width
        scale = float(item["scale"])
        shown = [
            _selector(item[kind]) for kind in ("activeWorkspace", "specialWorkspace") if item[kind]["name"]
        ]
        return Monitor(
            name=str(item["name"]),
            x=int(item["x"]),
            y=int(item["y"]),
            width=round(width / scale),
            height=round(height / scale),
            shown=tuple(shown),
            focused=item["focused"] is True,
        )
    except (KeyError, TypeError, ValueError, ArithmeticError) as error:
        raise HyprlandError(f"hyprctl monitors lacks something: {type(error).__name__}") from None


def _workspace(item: Mapping[str, Any]) -> Workspace:
    try:
        return Workspace(
            name=_selector(item),
            monitor=str(item["monitor"]),
            layout=str(item["tiledLayout"]),
            last_window=str(item["lastwindow"]),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise HyprlandError(f"hyprctl workspaces lacks something: {type(error).__name__}") from None


def _client(item: Mapping[str, Any]) -> Client:
    try:
        address = str(item["address"])
        if not ADDRESS.fullmatch(address):
            raise ValueError
        return Client(
            id=str(item["stableId"]),
            address=address,
            pid=int(item["pid"]),
            window_class=str(item["class"]),
            xwayland=item["xwayland"] is True,
            workspace=_selector(item["workspace"]),
            x=int(item["at"][0]),
            y=int(item["at"][1]),
            width=int(item["size"][0]),
            height=int(item["size"][1]),
            floating=item["floating"] is True,
            pinned=item["pinned"] is True,
            fullscreen=int(item["fullscreen"]),
            grouped=bool(item["grouped"]),
            focus_rank=int(item["focusHistoryID"]),
        )
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise HyprlandError(f"hyprctl clients lacks something: {type(error).__name__}") from None


def _selector(item: Mapping[str, Any]) -> str:
    """A numbered workspace goes by its number, even when the user gave it a name to show."""
    number = item.get("id")
    if type(number) is int and number > 0:
        return str(number)
    # The name is only for show, and a user can change it to anything.
    address = str(item["address"])
    if item["type"] != "special":
        return f"name:{address}"
    return address if address.partition(":")[0] == "special" else f"special:{address}"
