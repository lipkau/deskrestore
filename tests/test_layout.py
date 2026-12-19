import unittest
from dataclasses import replace
from typing import Any

from omarchy_reopen_windows.hypr import Client, HyprlandError, Monitor, Seat, Workspace
from omarchy_reopen_windows.layout import arrange
from omarchy_reopen_windows.snapshot import Snapshot, Window
from tests.desktop import SCREEN, window, workspace
from tests.test_capture import client

WIDTH, HEIGHT = 1920, 1080


class FakeLayout:
    """One scrolling workspace, "1", that follows the same rules as Hyprland's."""

    def __init__(self, *columns: list[str]) -> None:
        self.columns = [list(column) for column in columns]
        self.widths = {address: 0.5 for column in columns for address in column}
        self.edges: dict[str, int] = {}
        """Upper edges of rows that were resized."""
        self.view = 0
        self.focused = ""
        self.others: list[Client] = []
        self.done: list[tuple[Any, ...]] = []
        self.layout = "scrolling"
        self.stuck = False

    def seats(self) -> dict[str, Seat]:
        return {
            address: Seat(column, row, self.widths[stack[0]])
            for column, stack in enumerate(self.columns)
            for row, address in enumerate(stack)
        }

    def clients(self) -> list[Client]:
        result, x = [], -self.view
        for stack in self.columns:
            width = round(self.widths[stack[0]] * WIDTH)
            tops = [
                self.edges.get(a, row * HEIGHT // len(stack)) if row else 0 for row, a in enumerate(stack)
            ]
            for address, top, bottom in zip(stack, tops, [*tops[1:], HEIGHT], strict=True):
                result.append(tile(address, x, top, width, bottom - top))
            x += width
        return [*result, *self.others]

    def monitors(self) -> list[Monitor]:
        return [Monitor("TEST-1", 0, 0, WIDTH, HEIGHT, ("1",), focused=True)]

    def workspaces(self) -> list[Workspace]:
        return [Workspace("1", "TEST-1", self.layout, "0x0")]

    def active_window(self) -> str:
        return self.focused

    def focus_window(self, address: str) -> None:
        self.focused = address

    def focus_without_scrolling(self, address: str) -> None:
        self.focused = address

    def focus_workspace(self, name: str) -> None:
        self.done.append(("show", name))

    def swap(self, address: str, other: str) -> None:
        if self.stuck:
            return
        names = {address: other, other: address}
        self.columns = [[names.get(name, name) for name in stack] for stack in self.columns]

    def resize_by(self, address: str, width: int, height: int) -> None:
        self.edges[address] = next(c.y for c in self.clients() if c.address == address) - height

    def tell_layout(self, address: str, message: str) -> None:
        assert self.focused == address
        command, _, value = message.partition(" ")
        column = next(index for index, stack in enumerate(self.columns) if address in stack)
        match command:
            case "promote":
                self.columns[column].remove(address)
                self.columns.insert(column + 1, [address])
            case "consume":
                stack = self.columns[column + 1]
                self.columns[column].append(stack.pop(0))
                self.columns = [stack for stack in self.columns if stack]
            case "colresize":
                self.widths.update(dict.fromkeys(self.columns[column], float(value)))
            case "move":
                self.view -= int(value)
                self.focused = self.columns[0][0]

    def __getattr__(self, name: str) -> Any:
        return lambda *arguments: self.done.append((name, *arguments))


def tile(address: str, x: int, y: int, width: int, height: int, **changes: Any) -> Client:
    return client(1, address=address, x=x, y=y, width=width, height=height, **changes)


def saved_scrolling(layout: FakeLayout, focus: str) -> tuple[Snapshot, dict[int, str]]:
    """What capturing that layout would have saved."""
    seats, clients = layout.seats(), layout.clients()
    windows = tuple(
        window(
            "notes",
            x=c.x,
            y=c.y,
            width=c.width,
            height=c.height,
            column=seats[c.address].column,
            row=seats[c.address].row,
            focus_rank=int(c.address != focus),
        )
        for c in clients
    )
    placed = {index: c.address for index, c in enumerate(clients)}
    columns = tuple(layout.widths[stack[0]] for stack in layout.columns)
    focused = next(index for index, address in placed.items() if address == focus)
    space = workspace("1", "scrolling", shown=True, columns=columns, focus=focused)
    return Snapshot((SCREEN,), (space,), windows), placed


class Scrolling(unittest.TestCase):
    def setUp(self) -> None:
        before = FakeLayout(["a", "b"], ["c"], ["d", "e", "f"])
        before.widths.update(a=0.25, b=0.25, c=0.75, d=0.5, e=0.5, f=0.5)
        before.edges.update(b=300, e=200, f=900)
        before.view = 300
        self.before = before
        self.source, self.placed = saved_scrolling(before, "c")

    def test_puts_everything_back_from_any_order(self) -> None:
        for columns in (
            [["f"], ["e"], ["d"], ["c"], ["b"], ["a"]],
            [["c", "a"], ["f", "b", "d"], ["e"]],
            self.before.columns,
        ):
            with self.subTest(columns=columns):
                live = FakeLayout(*columns)
                self.assertEqual(arrange(live, self.source, self.placed), 0)  # type: ignore[arg-type]
                self.assertEqual(live.columns, self.before.columns)
                self.assertEqual(live.clients(), self.before.clients())
                self.assertEqual(live.focused, "c")

    def test_a_single_column_gets_its_width_and_its_rows_back(self) -> None:
        for column in (["a"], ["a", "b"]):
            with self.subTest(column):
                before = FakeLayout(column)
                before.widths.update(dict.fromkeys(column, 0.7))
                before.edges = {"b": 300}
                source, placed = saved_scrolling(before, "a")
                live = FakeLayout(column)
                self.assertEqual(arrange(live, source, placed), 0)  # type: ignore[arg-type]
                self.assertEqual(live.clients(), before.clients())

    def test_a_monitor_that_goes_away_meanwhile_is_one_failed_step(self) -> None:
        live = FakeLayout(*self.before.columns)
        live.monitors = list  # type: ignore[method-assign]
        self.assertEqual(arrange(live, self.source, self.placed), 1)  # type: ignore[arg-type]

    def test_leaves_a_workspace_alone_that_holds_other_windows(self) -> None:
        columns = [["f"], ["e"], ["d"], ["c"], ["b"], ["a"]]
        cases: dict[str, dict[str, Any]] = {
            "another tile": {"others": [tile("x", 0, 0, 9, 9)]},
            "a fullscreen window": {"others": [tile("x", 0, 0, 9, 9, floating=True, fullscreen=2)]},
            "another layout": {"layout": "master"},
        }
        for what, changes in cases.items():
            with self.subTest(what):
                live = FakeLayout(*columns)
                vars(live).update(changes)
                self.assertEqual(arrange(live, self.source, self.placed), 0)  # type: ignore[arg-type]
                self.assertEqual(live.columns, columns)
        live = FakeLayout(*columns)
        del self.placed[0]
        arrange(live, self.source, self.placed)  # type: ignore[arg-type]
        self.assertEqual(live.columns, columns)

    def test_stops_when_hyprland_does_not_do_what_it_was_asked(self) -> None:
        live = FakeLayout(["f"], ["e"], ["d"], ["c"], ["b"], ["a"])
        live.stuck = True
        self.assertEqual(arrange(live, self.source, self.placed), 1)  # type: ignore[arg-type]


class Dwindle(unittest.TestCase):
    """The left half is one tile, and the right one is split again."""

    def arrange(self, left: int, *order: str) -> list[tuple[Any, ...]]:
        boxes = ((0, 0, left, HEIGHT), (left, 0, WIDTH - left, 500), (left, 500, WIDTH - left, 580))
        live = FakeLayout()
        live.layout = "dwindle"
        live.others = [tile(address, *box) for address, box in zip(order, boxes, strict=True)]
        saved = ((0, 0, 960, HEIGHT), (960, 0, 960, 540), (960, 540, 960, 540))
        windows = tuple(window("notes", x=x, y=y, width=w, height=h) for x, y, w, h in saved)
        live.swap = lambda *pair: live.done.append(pair)  # type: ignore[method-assign]
        source = Snapshot((SCREEN,), (workspace(),), windows)
        self.assertEqual(arrange(live, source, dict(enumerate("abc"))), 0)  # type: ignore[arg-type]
        return live.done

    def test_swaps_tiles_back_also_when_the_splits_are_uneven(self) -> None:
        self.assertEqual(self.arrange(1200, "a", "b", "c"), [])
        self.assertEqual(self.arrange(1200, "c", "a", "b"), [("a", "c"), ("b", "c")])


class State(unittest.TestCase):
    def arrange(self, saved: Window, monitor: Monitor | None = None, **space: Any) -> list[tuple[Any, ...]]:
        live = FakeLayout()
        live.others = [tile("a", 5, 5, 9, 9, floating=saved.floating)]
        if monitor:
            live.monitors = lambda: [monitor]  # type: ignore[method-assign]
        source = Snapshot((SCREEN,), (workspace(**space),), (saved,))
        arrange(live, source, {0: "a"})  # type: ignore[arg-type]
        return live.done

    def test_a_floating_window_gets_its_size_place_and_pin(self) -> None:
        saved = window("notes", floating=True, pinned=True, x=-40, y=20, width=300, height=200)
        there = Monitor("TEST-1", 1000, 0, WIDTH, HEIGHT, ("1",), focused=True)
        self.assertEqual(
            self.arrange(saved, there), [("resize", "a", 300, 200), ("move", "a", 960, 20), ("pin", "a")]
        )
        # It could be out of sight on a smaller monitor.
        self.assertEqual(
            self.arrange(saved, replace(there, width=800)), [("resize", "a", 300, 200), ("pin", "a")]
        )

    def test_a_fullscreen_window_and_the_workspace_that_was_shown(self) -> None:
        saved = window("notes", fullscreen=2)
        self.assertEqual(self.arrange(saved, shown=True), [("set_fullscreen", "a", 2), ("show", "1")])

    def test_a_workspace_goes_back_to_its_monitor_only_when_that_is_there(self) -> None:
        for names, expected in (
            (("TEST-1", "TEST-2"), [("move_workspace", "1", "TEST-2")]),
            (("TEST-1",), []),
        ):
            live = FakeLayout()
            live.monitors = lambda names=names: [  # type: ignore[method-assign,misc]
                Monitor(name, 0, 0, WIDTH, HEIGHT, (), focused=False) for name in names
            ]
            screens = (SCREEN, replace(SCREEN, name="TEST-2"))
            source = Snapshot(screens, (workspace(monitor="TEST-2"),), (window("notes"),))
            arrange(live, source, {0: "a"})  # type: ignore[arg-type]
            self.assertEqual(live.done, expected)

    def test_one_window_that_fails_does_not_stop_the_others(self) -> None:
        live = FakeLayout()

        def refuse(address: str, mode: int) -> None:
            live.done.append((address, mode))
            if address == "a":
                raise HyprlandError("no")

        live.set_fullscreen = refuse
        windows = (window("notes", fullscreen=1), window("notes", fullscreen=2))
        source = Snapshot((SCREEN,), (workspace(),), windows)
        self.assertEqual(arrange(live, source, {0: "a", 1: "b"}), 1)  # type: ignore[arg-type]
        self.assertEqual(live.done, [("a", 1), ("b", 2)])
