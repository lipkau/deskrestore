import os
import tempfile
import unittest
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from unittest import mock

from omarchy_reopen_windows.capture import Capturer, UnsteadyError
from omarchy_reopen_windows.hypr import Client, Monitor, Seat, Workspace
from omarchy_reopen_windows.identity import Identifier
from omarchy_reopen_windows.proc import ProcessUnreadableError
from omarchy_reopen_windows.registry import Adapter, App, Registry
from omarchy_reopen_windows.snapshot import EMPTY
from tests.fakes import REFERENCE, FakeProc, running


def client(number: int, workspace: str = "1", **changes: object) -> Client:
    """A window with that address, of the process with that PID."""
    window = Client(
        id=str(number),
        address=f"0x{number}",
        pid=number,
        window_class="browser",
        xwayland=False,
        workspace=workspace,
        x=1920,
        y=0,
        width=800,
        height=600,
        floating=False,
        pinned=False,
        fullscreen=0,
        grouped=False,
        focus_rank=0,
    )
    return replace(window, **changes)  # type: ignore[arg-type]


@dataclass
class FakeHyprland:
    windows: list[Client] = field(default_factory=list)
    then: list[Client] | None = None
    """The windows from the second question on."""
    layout: str = "dwindle"
    places: dict[str, Seat] = field(default_factory=dict)
    last_window: str = "0x0"

    def clients(self) -> list[Client]:
        windows = self.windows
        if self.then is not None:
            self.windows, self.then = self.then, None
        return windows

    def monitors(self) -> list[Monitor]:
        return [Monitor("TEST-1", 1920, 0, 1920, 1080, ("1",), focused=True)]

    def workspaces(self) -> list[Workspace]:
        return [
            Workspace("1", "TEST-1", self.layout, self.last_window),
            Workspace("2", "TEST-1", "dwindle", "0x0"),
        ]

    def seats(self) -> dict[str, Seat]:
        return self.places

    def answers_by(self, deadline: float) -> nullcontext[None]:
        return nullcontext()


class CaptureTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = os.path.realpath(folder.name)
        self.browser, self.foot, self.other = map(self.file, ("browser", "foot", "other"))
        apps = {
            "browser": App(
                "browser", Adapter.SESSION, (self.browser,), (self.browser,), classes=("browser",)
            ),
            "foot": App("foot", Adapter.TERMINAL, (self.foot,), (self.foot,)),
        }
        self.proc = FakeProc()
        self.hyprland = FakeHyprland()
        self.apps = apps

        def create_identifier() -> Identifier:
            return Identifier(Registry(dict(self.apps)), self.proc, REFERENCE)

        self.capturer = Capturer(self.hyprland, create_identifier, self.proc)  # type: ignore[arg-type]

    def file(self, name: str) -> str:
        path = os.path.join(self.folder, name)
        with open(path, "w") as file:
            file.write(name)
        return path

    def open(self, *clients: Client, program: str | None = None) -> None:
        for window in clients:
            self.proc.add(window.pid, running(program or self.browser))
        self.hyprland.windows = [*self.hyprland.windows, *clients]


class Windows(CaptureTest):
    def test_keeps_windows_of_apps_and_their_place_on_the_monitor(self) -> None:
        self.open(client(10, x=2000, y=50, floating=True))
        self.open(client(11), program=self.other)
        self.hyprland.last_window = "0x10"
        captured = self.capturer.capture()
        [window] = captured.snapshot.windows
        self.assertEqual((window.app, window.x, window.y, window.floating), ("browser", 80, 50, True))
        self.assertEqual([client.address for client in captured.clients], ["0x10"])
        self.assertEqual(captured.skipped, {"it has no entry in the app menu": 1})
        [workspace] = captured.snapshot.workspaces
        self.assertEqual((workspace.name, workspace.shown, workspace.focus), ("1", True, 0))

    def test_a_class_alone_proves_nothing(self) -> None:
        self.open(client(10, window_class="browser"), program=self.other)
        self.assertEqual(self.capturer.capture().snapshot.windows, EMPTY.windows)

    def test_leaves_out_other_windows_of_a_listed_app(self) -> None:
        self.open(client(10, window_class="chat.example.com"))
        captured = self.capturer.capture()
        self.assertEqual((len(captured.snapshot.windows), sum(captured.skipped.values())), (0, 1))

    def test_saves_windows_under_xwayland_unless_their_process_is_unknown(self) -> None:
        self.open(client(10, xwayland=True))
        self.hyprland.windows.append(client(0, xwayland=True))
        captured = self.capturer.capture()
        self.assertEqual(len(captured.snapshot.windows), 1)
        self.assertEqual(captured.skipped, {"its process is gone": 1})

    def test_follows_changes_to_the_registry(self) -> None:
        self.open(client(10), client(11))
        self.assertEqual(len(self.capturer.capture().snapshot.windows), 2)
        del self.apps["browser"]
        self.assertEqual(len(self.capturer.capture().snapshot.windows), 0)

    def test_a_terminal_process_with_two_windows_cannot_say_which_is_which(self) -> None:
        self.open(client(10), program=self.foot)
        self.hyprland.windows.append(client(10, id="11", address="0x11"))
        windows = self.capturer.capture().snapshot.windows
        self.assertEqual([window.terminal and window.terminal.directory for window in windows], [None, None])


class Unsteady(CaptureTest):
    def test_gives_up_when_the_desktop_changes_meanwhile(self) -> None:
        self.open(client(10), client(11))
        self.hyprland.then = [client(10)]
        with self.assertRaises(UnsteadyError):
            self.capturer.capture()
        self.assertEqual(len(self.capturer.capture().snapshot.windows), 1)

    def test_gives_up_when_a_monitor_shows_another_workspace_meanwhile(self) -> None:
        self.open(client(10))
        shown = iter(("1", "2"))

        def monitors() -> list[Monitor]:
            return [Monitor("TEST-1", 1920, 0, 1920, 1080, (next(shown),), focused=True)]

        with mock.patch.object(self.hyprland, "monitors", monitors), self.assertRaises(UnsteadyError):
            self.capturer.capture()

    def test_an_app_that_could_not_be_read_is_not_taken_for_a_closed_one(self) -> None:
        self.open(client(10), client(11))
        self.proc.broken.add(11)
        with self.assertRaises(ProcessUnreadableError):
            self.capturer.capture()

    def test_a_window_that_outlives_its_process_does_not_stop_the_saving(self) -> None:
        self.open(client(10), client(11), client(12))
        del self.proc.processes[11]
        # This one has ended, and its parent hasn't noticed yet.
        self.proc.zombies.add(12)
        captured = self.capturer.capture()
        self.assertEqual((len(captured.snapshot.windows), captured.skipped), (1, {"its process is gone": 2}))


class Scrolling(CaptureTest):
    def setUp(self) -> None:
        super().setUp()
        self.hyprland.layout = "scrolling"

    def places(self) -> list[tuple[int | None, int | None]]:
        self.captured = self.capturer.capture().snapshot
        return [(window.column, window.row) for window in self.captured.windows]

    def test_closes_the_gaps_of_windows_that_are_left_out(self) -> None:
        self.open(client(10), client(12), client(13))
        self.open(client(11), program=self.other)
        self.hyprland.places = {
            "0x11": Seat(0, 0, 0.9),
            "0x13": Seat(1, 2, 0.5),
            "0x10": Seat(1, 0, 0.5),
            "0x12": Seat(3, 0, 0.75),
        }
        self.assertEqual(self.places(), [(0, 0), (1, 0), (0, 1)])
        self.assertEqual(self.captured.workspaces[0].columns, (0.5, 0.75))

    def test_saves_no_columns_it_cannot_be_sure_of(self) -> None:
        self.open(client(10), client(11))
        for what, places in {
            "a tile without a place": {"0x10": Seat(0, 0, 0.5)},
            "two in one place, as in a group": {"0x10": Seat(0, 0, 0.5), "0x11": Seat(0, 0, 0.5)},
            "an odd width": {"0x10": Seat(0, 0, 0.5), "0x11": Seat(1, 0, 99.0)},
        }.items():
            with self.subTest(what):
                self.hyprland.places = places
                self.assertEqual(self.places(), [(None, None), (None, None)])
                self.assertEqual(self.captured.workspaces[0].columns, ())

    def test_a_floating_window_has_no_column(self) -> None:
        self.open(client(10), client(11, floating=True))
        self.hyprland.places = {"0x10": Seat(0, 0, 0.5)}
        self.assertEqual(self.places(), [(0, 0), (None, None)])
