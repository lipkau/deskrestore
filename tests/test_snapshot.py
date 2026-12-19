import json
import unittest
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from omarchy_reopen_windows import snapshot
from omarchy_reopen_windows.snapshot import Snapshot, SnapshotError, Terminal, Window
from tests.desktop import FULL, SCREEN, desktop, window, workspace

Document = dict[str, Any]


class Parse(unittest.TestCase):
    def test_reads_what_it_wrote(self) -> None:
        self.assertEqual(snapshot.from_json(FULL.to_json()), FULL)

    def test_holds_only_the_fields_the_readme_lists(self) -> None:
        document = json.loads(FULL.to_json())
        self.assertEqual(set(document), {"version", "monitors", "workspaces", "windows"})
        self.assertEqual(
            set(document["windows"][0]),
            {"app", "workspace", "x", "y", "width", "height", "floating", "pinned", "fullscreen"}
            | {"focus_rank", "column", "row", "terminal"},
        )
        self.assertEqual(set(document["windows"][0]["terminal"]), {"directory", "tui"})

    def test_rejects_hostile_values(self) -> None:
        def terminal(field: str, value: object) -> Callable[[Document], object]:
            return lambda document: document["windows"][0]["terminal"].update({field: value})

        def first(kind: str, field: str, value: object) -> Callable[[Document], object]:
            return lambda document: document[kind][0].update({field: value})

        hostile: dict[str, Callable[[Document], object]] = {
            "a newer version": lambda document: document.update(version=2),
            "true for version 1": lambda document: document.update(version=True),
            "an unknown field": lambda document: document.update(command="x"),
            "a command in a window": first("windows", "command", ["/bin/sh"]),
            "a missing field": lambda document: document["windows"][0].pop("app"),
            "an app ID with a path": first("windows", "app", "../../bin/sh"),
            "an app ID with a line break": first("windows", "app", "foot\n"),
            "a relative directory": terminal("directory", "--server"),
            "a directory with NUL": terminal("directory", "/tmp\0/x"),
            "a directory that isn't Unicode": terminal("directory", "/tmp/\ud800"),
            "an endless directory": terminal("directory", "/" + "x" * 5000),
            "a TUI with arguments": terminal("tui", "nvim -c quit"),
            "a TUI by path": terminal("tui", "/usr/bin/nvim"),
            "a TUI as a list": terminal("tui", ["nvim"]),
            "text for a number": first("windows", "x", "0"),
            "true for a number": first("windows", "x", True),
            "a huge number": first("windows", "width", 10**30),
            "an empty window": first("windows", "width", 0),
            "a column that doesn't exist": first("windows", "column", 7),
            "a row that leaves a gap": first("windows", "row", 5),
            "half a place": first("windows", "row", None),
            "a floating tile": first("windows", "floating", True),
            "a workspace that isn't listed": first("windows", "workspace", "9"),
            "a workspace selector with options": first("workspaces", "name", "1,monitor:x"),
            "a workspace name with a line break": first("workspaces", "name", "name:a\nb"),
            "a monitor that isn't listed": first("workspaces", "monitor", "TEST-9"),
            "a focus on no window": first("workspaces", "focus", 99),
            "a focus on another workspace": first("workspaces", "focus", 3),
            "a width that isn't a number": first("workspaces", "columns", [0.5, float("nan")]),
            "an endless width": first("workspaces", "columns", [0.5, 10**400]),
            "a workspace listed twice": lambda document: document["workspaces"].append(
                document["workspaces"][1]
            ),
            "too many windows": lambda document: document.update(windows=document["windows"][3:] * 300),
            "a list for an object": lambda document: document["windows"].append([]),
        }
        for what, change in hostile.items():
            with self.subTest(what):
                document = json.loads(FULL.to_json())
                change(document)
                with self.assertRaises(SnapshotError):
                    snapshot.from_json(json.dumps(document).encode())

    def test_rejects_what_is_no_snapshot(self) -> None:
        for data in (b"", b"null", b"[]", b"{", b"\xff", b"[" * 100_000, b" " * (snapshot.MAX_BYTES + 1)):
            with self.subTest(data[:10]), self.assertRaises(SnapshotError):
                snapshot.from_json(data)

    def test_an_error_never_repeats_the_value(self) -> None:
        document = json.loads(FULL.to_json())
        document["windows"][0]["terminal"]["directory"] = "private"
        with self.assertRaises(SnapshotError) as caught:
            snapshot.from_json(json.dumps(document).encode())
        self.assertNotIn("private", str(caught.exception))


class Carry(unittest.TestCase):
    def test_tops_up_only_the_expected_apps(self) -> None:
        saved = desktop("foot", "brave", "vscode")
        merged = snapshot.carry(desktop("foot"), saved, {"brave": 1, "foot": 1})
        self.assertEqual([window.app for window in merged.windows], ["foot", "brave"])

    def test_keeps_the_window_that_is_gone_and_not_the_one_that_is_open(self) -> None:
        def terminal(directory: str) -> Window:
            return window("foot", terminal=Terminal(directory, None))

        saved = replace(desktop(), windows=(terminal("/a"), terminal("/b"), terminal("/c")))
        for live, expected in ((["/b"], ["/b", "/a", "/c"]), (["/d", "/a"], ["/d", "/a", "/c"])):
            with self.subTest(live):
                now = replace(desktop(), windows=tuple(terminal(folder) for folder in live))
                merged = snapshot.carry(now, saved, {"foot": 3})
                folders = [window.terminal and window.terminal.directory for window in merged.windows]
                self.assertEqual(folders, expected)

    def test_an_emptied_desktop_keeps_its_layout(self) -> None:
        merged = snapshot.carry(snapshot.EMPTY, FULL, snapshot.count_apps(FULL))
        snapshot.check(merged)
        self.assertEqual(merged.monitors, FULL.monitors)
        kept = {workspace.name: workspace for workspace in merged.workspaces}["1"]
        self.assertEqual((kept.columns, kept.shown), ((0.5, 0.75), True))
        assert kept.focus is not None
        self.assertEqual(merged.windows[kept.focus].app, "brave")
        places = {(window.app, window.column, window.row) for window in merged.windows}
        self.assertEqual(places, {("foot", 0, 0), ("foot", 0, 1), ("brave", 1, 0), ("vscode", None, None)})

    def test_keeps_the_order_of_the_windows(self) -> None:
        saved = replace(desktop(), windows=(window("foot", focus_rank=1), window("brave")))
        self.assertEqual(snapshot.carry(desktop(), saved, {"foot": 1, "brave": 1}).windows, saved.windows)

    def test_a_window_that_is_open_had_focus_after_one_that_is_not(self) -> None:
        # The gap is a window that isn't saved.
        live = replace(desktop(), windows=(window("foot", focus_rank=3),))
        merged = snapshot.carry(live, desktop("foot", "brave"), {"foot": 1, "brave": 1})
        self.assertEqual([window.focus_rank for window in merged.windows], [3, 4])

    def test_puts_columns_to_the_right_of_the_live_ones(self) -> None:
        live = Snapshot(
            (SCREEN,), (workspace("1", "scrolling", columns=(1.0,)),), (window("t3code", column=0, row=0),)
        )
        merged = snapshot.carry(live, FULL, {"brave": 1})
        snapshot.check(merged)
        self.assertEqual(merged.workspaces[0].columns, (1.0, 0.75))
        self.assertEqual(merged.windows[1].column, 1)

    def test_does_not_show_a_second_workspace_on_a_monitor(self) -> None:
        live = Snapshot((SCREEN,), (workspace("2", shown=True),), ())
        merged = snapshot.carry(live, FULL, {"brave": 1})
        self.assertEqual([item.name for item in merged.workspaces if item.shown], ["2"])

    def test_drops_the_place_when_the_layout_changed(self) -> None:
        merged = snapshot.carry(desktop("t3code"), FULL, {"foot": 2})
        snapshot.check(merged)
        self.assertEqual([window.column for window in merged.windows], [None, None, None])

    def test_carrying_again_changes_nothing(self) -> None:
        live, expected = desktop("t3code"), snapshot.count_apps(FULL)
        once = snapshot.carry(live, FULL, expected)
        self.assertEqual(snapshot.carry(live, once, expected), once)
        self.assertEqual(sorted(window.focus_rank for window in once.windows), [0, 1, 2, 3, 4])
