import io
import os
import subprocess
from collections.abc import Callable
from contextlib import redirect_stderr
from dataclasses import replace
from functools import partial
from typing import Any
from unittest import mock

from omarchy_reopen_windows import daemon, history
from omarchy_reopen_windows.capture import Capturer
from omarchy_reopen_windows.hypr import Client, HyprlandError, Monitor
from omarchy_reopen_windows.identity import Identifier
from omarchy_reopen_windows.launch import create_command, launch
from omarchy_reopen_windows.menu import Entry
from omarchy_reopen_windows.proc import UNIT_VARIABLE
from omarchy_reopen_windows.registry import Adapter, App, Program, Registry, RegistryError, create_app
from omarchy_reopen_windows.restore import LONGEST, Outcome, Restorer
from omarchy_reopen_windows.session import Phase, Session
from omarchy_reopen_windows.snapshot import Snapshot, Terminal, Window
from omarchy_reopen_windows.store import Generation
from tests.desktop import SCREEN, window, workspace
from tests.fakes import REFERENCE, FakeProc, running
from tests.test_capture import FakeHyprland, client
from tests.test_store import StoreTest

EDITOR, MAIL = "org.example.Editor.desktop", "Mail.desktop"


class FakeDesktop(FakeHyprland):
    """Opens a window a while after its app was launched. Time passes only in `wait`."""

    def __init__(self, proc: FakeProc) -> None:
        super().__init__()
        self.proc = proc
        self.now = 1000.0
        self.later: list[tuple[float, Callable[[], None]]] = []
        self.shown = "1"
        self.active = ""
        self.screens = ["TEST-1"]
        self.moves: list[tuple[str, str]] = []
        self.refused: set[str] = set()

    def at(self, seconds: float, change: Callable[[], None]) -> None:
        self.later.append((self.now + seconds, change))

    def wait(self, timeout: float) -> bool:
        self.now += timeout
        due = [change for moment, change in self.later if moment <= self.now]
        self.later = [(moment, change) for moment, change in self.later if moment > self.now]
        for change in due:
            change()
        return bool(due)

    def open(self, pid: int, path: str, unit: str = "", **changes: Any) -> None:
        self.proc.add(pid, running(path))
        self.proc.units[pid] = unit
        self.windows = [*self.windows, client(pid, **changes)]
        self.active = self.windows[-1].address

    def close(self, pid: int) -> None:
        self.windows = [window for window in self.windows if window.pid != pid]

    def active_window(self) -> str:
        return self.active

    def monitors(self) -> list[Monitor]:
        return [Monitor(name, 0, 0, 1920, 1080, (self.shown,), focused=True) for name in self.screens]

    def move_to_workspace(self, address: str, workspace: str) -> None:
        self.moves.append((address, workspace))
        if workspace in self.refused:
            raise HyprlandError("refused")
        self.change(address, workspace=workspace)
        if address == self.active and workspace != self.shown:
            self.active = next((w.address for w in self.windows if w.workspace == self.shown), "")

    def set_floating(self, address: str, floating: bool) -> None:
        self.change(address, floating=floating)

    def change(self, address: str, **changes: Any) -> None:
        self.windows = [
            replace(window, **changes) if window.address == address else window for window in self.windows
        ]

    def find(self, pid: int) -> Client:
        return next(window for window in self.windows if window.pid == pid)


class RestoreTest(StoreTest):
    def setUp(self) -> None:
        super().setUp()
        self.proc = FakeProc()
        self.desktop = FakeDesktop(self.proc)
        self.path_of = {}
        for name in ("foot", "browser", "notes", "chat", "other", "editor"):
            self.path_of[name] = os.path.realpath(self.path) + "." + name
            with open(self.path_of[name], "w") as file:
                file.write(name)

        def app(name: str, adapter: Adapter, **more: Any) -> App:
            return App(name, adapter, (self.path_of[name],), (self.path_of[name],), **more)

        self.apps = {
            "foot": app("foot", Adapter.TERMINAL, tuis={"nvim": Program("/usr/bin/nvim")}),
            "browser": app("browser", Adapter.SESSION),
            "notes": app("notes", Adapter.PLAIN),
            "chat": app("chat", Adapter.PLAIN, single_instance=True),
        }
        self.menu = {
            EDITOR: Entry(EDITOR, (self.path_of["editor"],), "editor", ""),
            MAIL: Entry(MAIL, ("/usr/bin/env", "open-web-app", "https://mail.example"), "chrome-mail", ""),
        }
        self.launched: list[str] = []
        self.units: list[str] = []
        self.environment = b"HOME=/x\nOZONE_PLATFORM=wayland\n"
        self.opens = 1
        """How many windows the browser opens."""
        self.delay = 2.0
        self.enterContext(mock.patch("subprocess.run", self.start))
        self.enterContext(mock.patch("time.monotonic", lambda: self.desktop.now))
        self.enterContext(mock.patch("time.sleep", self.desktop.wait))
        self.arranged: list[dict[int, str]] = []
        self.enterContext(mock.patch("omarchy_reopen_windows.restore.arrange", self.arrange))

    def arrange(self, _: object, source: Snapshot, placed: dict[int, str]) -> int:
        self.arranged.append(placed)
        return 0

    def start(self, command: list[str], **_: object) -> mock.Mock:
        if command[0] != "systemd-run":
            return mock.Mock(returncode=0, stdout=self.environment)
        [unit] = [word.partition("=")[2] for word in command if word.startswith("--unit=")]
        program = command[command.index("--") + 1]
        name = next(name for name, path in self.path_of.items() if path == program)
        if not os.path.exists(program):
            raise subprocess.CalledProcessError(1, command)
        self.launched.append(name)
        self.units.append(unit)
        first = 100 * len(self.launched)
        for number in range(self.opens if name == "browser" else 1):
            # A browser leaves the unit it was started in.
            where = "app-browser.scope" if name == "browser" else unit
            self.desktop.at(self.delay + number, partial(self.desktop.open, first + number, program, where))
        return mock.Mock(returncode=0)

    def create_restorer(self) -> Restorer:
        def create_identifier() -> Identifier:
            return Identifier(Registry(dict(self.apps), self.menu), self.proc, REFERENCE)  # type: ignore[arg-type]

        self.capturer = Capturer(self.desktop, create_identifier, self.proc)  # type: ignore[arg-type]
        return Restorer(self.store, self.desktop, self.capturer, self.proc, self.desktop, "new")  # type: ignore[arg-type]

    def restore(self, *windows: Window) -> Outcome:
        names = sorted({window.workspace for window in windows})
        self.source = Snapshot((SCREEN,), tuple(workspace(name) for name in names), windows)
        with self.store.locked():
            self.store.commit(self.source)
            self.store.write_session(Session(instance="old"))
        source = history.claim(self.store, "new")[1]
        assert source is not None
        return self.create_restorer().run(source)


class Restoring(RestoreTest):
    def test_starts_each_app_and_moves_its_windows_to_their_workspaces(self) -> None:
        outcome = self.restore(
            window("foot", "3", terminal=Terminal(None, None)),
            window("notes", "2", floating=True),
            window("foot", "2", terminal=Terminal(None, None)),
            window("browser", "4"),
        )
        self.assertEqual(outcome, Outcome({}, ()))
        self.assertEqual(self.launched, ["browser", "foot", "foot", "notes"])
        where = [self.desktop.find(pid).workspace for pid in (200, 300, 400, 100)]
        self.assertEqual(where, ["3", "2", "2", "4"])
        self.assertTrue(self.desktop.find(400).floating)
        self.assertEqual(self.arranged, [{0: "0x200", 1: "0x400", 2: "0x300", 3: "0x100"}])

    def test_does_not_start_again_what_is_open(self) -> None:
        self.desktop.open(10, self.path_of["notes"], workspace="1")
        self.desktop.open(11, self.path_of["browser"], workspace="1")
        outcome = self.restore(window("notes"), window("notes"), window("browser"))
        self.assertEqual((outcome.missing, self.launched), ({}, ["notes"]))
        self.assertEqual(self.desktop.moves, [])

    def test_an_app_that_runs_without_a_window_is_not_started_into_it(self) -> None:
        self.proc.add(10, running(self.path_of["browser"]))
        outcome = self.restore(window("browser"))
        self.assertEqual((outcome.missing, self.launched), ({"browser": 1}, []))
        self.assertIn("running already", " ".join(outcome.remarks))

    def test_nor_is_the_window_that_the_user_then_opens_in_it(self) -> None:
        self.proc.add(10, running(self.path_of["browser"]))
        self.desktop.at(1, lambda: self.desktop.open(50, self.path_of["browser"]))
        outcome = self.restore(window("browser", "2"), window("notes", "3"))
        self.assertEqual((self.desktop.moves, self.arranged), ([("0x100", "3")], []))
        self.assertEqual(outcome.missing, {"browser": 1})

    def test_counts_every_window_of_an_app_that_did_not_come_back_as_a_whole(self) -> None:
        self.opens = 2
        outcome = self.restore(window("browser"), window("browser"), window("browser"), window("notes"))
        self.assertEqual(outcome.missing, {"browser": 3})
        self.assertEqual(self.launched, ["browser", "notes"])

    def test_an_app_that_never_opens_a_window_holds_nothing_up_for_long(self) -> None:
        self.delay = 1000
        start = self.desktop.now
        self.assertEqual(self.restore(window("notes"), window("chat")).missing, {"notes": 1, "chat": 1})
        self.assertLess(self.desktop.now - start, LONGEST)
        self.assertEqual(self.launched, ["chat", "notes"])

    def test_goes_on_when_one_app_cannot_be_started(self) -> None:
        os.rename(self.path_of["notes"], self.path_of["notes"] + ".gone")
        outcome = self.restore(window("notes"), window("chat"))
        self.assertEqual((outcome.missing, self.launched), ({"notes": 1}, ["chat"]))

    def test_an_app_that_is_not_listed_any_more_is_neither_started_nor_missed(self) -> None:
        del self.apps["notes"]
        outcome = self.restore(window("notes"), window("chat"))
        self.assertEqual((outcome, self.launched), (Outcome({}, ()), ["chat"]))

    def test_starts_nothing_from_a_registry_with_a_mistake(self) -> None:
        with mock.patch("tests.test_restore.Registry", side_effect=RegistryError("apps.foot")):
            self.assertEqual(self.restore(window("notes")).missing, {"notes": 1})
        self.assertEqual(self.launched, [])

    def test_a_browsers_windows_stay_put_when_nobody_can_tell_them_apart(self) -> None:
        self.opens = 2
        outcome = self.restore(window("browser", "2"), window("browser", "3"))
        self.assertEqual((outcome.missing, self.desktop.moves, self.arranged), ({}, [], []))
        self.assertIn("told apart", " ".join(outcome.remarks))

    def test_a_terminal_the_user_opened_meanwhile_is_left_alone(self) -> None:
        self.desktop.at(1, lambda: self.desktop.open(50, self.path_of["foot"], "app-foot.scope"))
        self.assertEqual(self.restore(window("foot", "2", terminal=Terminal(None, None))).missing, {})
        self.assertEqual(self.desktop.moves, [("0x100", "2")])

    def test_so_is_any_other_window_the_user_opened_of_an_app_that_is_slow(self) -> None:
        self.desktop.at(1, lambda: self.desktop.open(50, self.path_of["notes"], "app-notes.scope"))
        self.assertEqual(self.restore(window("notes", "2")).missing, {})
        self.assertEqual(self.desktop.moves, [("0x100", "2")])

    def test_a_window_that_closed_again_did_not_come_back(self) -> None:
        def reuse_address() -> None:
            self.desktop.close(200)
            self.desktop.open(60, self.path_of["other"], address="0x200", id="another", workspace="5")
            self.desktop.active = ""

        self.desktop.at(2.5, reuse_address)
        self.desktop.at(5, lambda: self.desktop.open(300, self.path_of["browser"]))
        self.opens = 0
        outcome = self.restore(window("foot", "2", terminal=Terminal("/", None)), window("browser", "3"))
        self.assertEqual(outcome.missing, {"foot": 1})
        self.assertEqual(self.arranged, [{1: "0x300"}])

    def test_nor_did_one_that_was_open_from_the_start(self) -> None:
        self.desktop.open(10, self.path_of["browser"])
        self.desktop.at(1, lambda: self.desktop.close(10))
        self.assertEqual(self.restore(window("browser"), window("notes")).missing, {"browser": 1})

    def test_an_app_that_a_terminal_starts_is_not_the_terminal(self) -> None:
        def start_another() -> None:
            [unit] = self.units
            self.desktop.open(50, self.path_of["notes"], unit)

        self.desktop.at(1, start_another)
        self.assertEqual(self.restore(window("foot", "2", terminal=Terminal(None, None))).missing, {})
        self.assertEqual(self.desktop.moves, [("0x100", "2")])

    def test_nor_is_a_window_that_opens_out_of_view(self) -> None:
        def open_silently() -> None:
            self.desktop.open(50, self.path_of["other"], workspace="5")
            self.desktop.active = ""

        self.desktop.at(1, open_silently)
        self.assertEqual(self.restore(window("notes", "3")), Outcome({}, ()))
        self.assertEqual(self.arranged, [{0: "0x100"}])

    def test_arranging_is_not_taken_for_the_user(self) -> None:
        def arrange(*_: object) -> int:
            self.desktop.shown, self.desktop.active = "3", "0x100"
            return 0

        with mock.patch("omarchy_reopen_windows.restore.arrange", arrange):
            self.assertEqual(self.restore(window("notes", "3")), Outcome({}, ()))

    def test_a_window_that_cannot_be_moved_is_reported_and_still_floats(self) -> None:
        self.desktop.refused.add("2")
        outcome = self.restore(window("notes", "2", floating=True))
        self.assertEqual(outcome.missing, {})
        self.assertTrue(self.desktop.find(100).floating)
        self.assertIn("back into their place", " ".join(outcome.remarks))

    def test_a_window_of_another_app_does_not_count(self) -> None:
        self.delay = 1000
        self.desktop.at(1, lambda: self.desktop.open(50, self.path_of["other"], window_class="notes"))
        self.assertEqual(self.restore(window("notes", "2")).missing, {"notes": 1})

    def test_rearranges_nothing_once_the_user_went_elsewhere(self) -> None:
        def go() -> None:
            self.desktop.shown = "2"

        def focus_another() -> None:
            self.desktop.active = "0x10"

        real_launch = Restorer._launch

        def launch_slowly(*arguments: Any) -> Any:
            go()
            return real_launch(*arguments)

        # At any moment: while apps are started, while nothing happens, and as a window opens.
        for what, moment, change in (
            ("launching", None, go),
            ("waiting", 1.5, go),
            ("opening", 2.0, go),
            ("a window", 1.5, focus_another),
            ("a window of its own", 1.5, lambda: self.desktop.open(50, self.path_of["foot"])),
            # The restored one opens in the same moment, and takes the focus.
            ("both at once", 1.95, lambda: self.desktop.open(50, self.path_of["other"])),
        ):
            with self.subTest(what):
                self.desktop.windows, self.desktop.moves, self.desktop.shown = [], [], "1"
                self.proc.processes.clear()
                self.launched.clear()
                self.arranged.clear()
                self.desktop.open(10, self.path_of["other"])
                self.desktop.open(11, self.path_of["other"])
                if moment:
                    self.desktop.at(moment, change)
                with mock.patch.object(Restorer, "_launch", real_launch if moment else launch_slowly):
                    outcome = self.restore(window("notes", "3"))
                self.assertEqual((outcome.missing, self.arranged), ({}, []))
                self.assertEqual(self.desktop.moves, [("0x100", "3")])
                self.assertIn("using the desktop", " ".join(outcome.remarks))

    def test_stops_when_a_shutdown_begins(self) -> None:
        self.desktop.at(1, lambda: self.assertTrue(history.freeze(self.store, "new")))
        outcome = self.restore(window("notes", "3"))
        self.assertEqual((outcome, self.desktop.moves, self.arranged), (Outcome({"notes": 1}, ()), [], []))
        history.finish_restore(self.store, "new", outcome.missing)
        session = self.store.read_session()
        assert session is not None
        self.assertIs(session.phase, Phase.POSTPONED)

    def test_waits_for_the_monitors_and_the_environment_but_not_for_ever(self) -> None:
        restorer = self.create_restorer()
        self.desktop.screens = []
        self.desktop.at(2, lambda: self.desktop.screens.append("TEST-1"))
        restorer.wait_for_desktop(["TEST-1"])
        self.assertLess(self.desktop.now, 1003)
        for screens, environment in ((["TEST-1", "TEST-2"], self.environment), (["TEST-1"], b"HOME=/x\n")):
            start, self.environment = self.desktop.now, environment
            restorer.wait_for_desktop(screens)
            self.assertTrue(5 <= self.desktop.now - start < 6)
        self.desktop.screens = []
        with self.assertRaises(HyprlandError):
            restorer.wait_for_desktop([])


class FromTheMenu(RestoreTest):
    """Apps that nobody listed anywhere."""

    def setUp(self) -> None:
        super().setUp()
        self.per_launch = [1]
        """How many windows each launch of the editor opens."""
        self.enterContext(mock.patch("subprocess.run", self.start_editor))

    def start_editor(self, command: list[str], **more: object) -> mock.Mock:
        if command[0] != "systemd-run" or self.path_of["editor"] not in command:
            return self.start(command, **more)
        [unit] = [word.partition("=")[2] for word in command if word.startswith("--unit=")]
        self.launched.append("editor")
        first = 100 * len(self.launched)
        amount = self.per_launch.pop(0) if self.per_launch else 0
        for number in range(amount):
            self.desktop.at(2 + number, partial(self.open_editor, first + number, unit))
        return mock.Mock(returncode=0)

    def open_editor(self, pid: int, unit: str, started: int = 10**9, **changes: Any) -> None:
        self.desktop.open(pid, self.path_of["editor"], unit, window_class="editor", **changes)
        self.proc.processes[pid] = replace(self.proc.processes[pid], start_time=started)

    def test_one_that_opens_all_its_windows_again_is_started_once(self) -> None:
        self.per_launch = [3]
        outcome = self.restore(window(EDITOR, "2"), window(EDITOR, "3"), window(EDITOR, "3"))
        self.assertEqual((outcome, self.launched), (Outcome({}, ()), ["editor"]))
        self.assertEqual(self.desktop.moves, [("0x100", "2"), ("0x101", "3"), ("0x102", "3")])

    def test_one_that_opens_a_window_each_time_is_started_for_each(self) -> None:
        self.per_launch = [1, 1]
        outcome = self.restore(window(EDITOR, "2"), window(EDITOR, "3"))
        self.assertEqual((outcome, self.launched), (Outcome({}, ()), ["editor", "editor"]))
        self.assertEqual(self.desktop.moves, [("0x100", "2"), ("0x200", "3")])

    def test_one_that_is_slow_or_opens_no_more_is_not_started_again_and_again(self) -> None:
        for per_launch, launches in (([], 1), ([1], 2)):
            with self.subTest(per_launch):
                self.desktop.windows = []
                self.proc.processes.clear()
                self.launched.clear()
                self.per_launch = per_launch
                outcome = self.restore(window(EDITOR), window(EDITOR), window(EDITOR))
                self.assertEqual((outcome.missing, len(self.launched)), ({EDITOR: 3}, launches))
                self.assertEqual(outcome.remarks, ("Not all windows came back: org.example.Editor.",))

    def test_one_whose_window_closes_at_once_is_not_started_over_and_over(self) -> None:
        open_window = self.open_editor

        def open_briefly(pid: int, unit: str) -> None:
            open_window(pid, unit)
            if pid > 100:
                self.desktop.at(1, lambda: self.desktop.close(pid))

        self.per_launch = [1] * 30
        with mock.patch.object(self, "open_editor", open_briefly):
            outcome = self.restore(window(EDITOR), window(EDITOR))
        self.assertEqual((outcome.missing, self.launched), ({EDITOR: 2}, ["editor", "editor"]))

    def test_one_that_opened_no_more_is_not_started_again_when_a_window_closes(self) -> None:
        self.per_launch = [2, 0, 1]
        self.desktop.at(10, lambda: self.desktop.close(100))
        outcome = self.restore(window(EDITOR), window(EDITOR), window(EDITOR))
        self.assertEqual((outcome.missing, self.launched), ({EDITOR: 3}, ["editor", "editor"]))

    def test_a_splash_screen_is_not_the_window(self) -> None:
        self.desktop.at(4, lambda: self.desktop.close(100))
        self.desktop.at(9, lambda: self.open_editor(101, self.desktop_unit()))
        self.delay = 10
        outcome = self.restore(window(EDITOR, "2"), window("notes", "3"))
        self.assertEqual((outcome, self.launched), (Outcome({}, ()), ["editor", "notes"]))
        self.assertEqual(self.desktop.find(101).workspace, "2")

    def test_neither_is_it_when_nothing_else_is_missing(self) -> None:
        self.desktop.at(3, lambda: self.desktop.close(100))
        self.desktop.at(9, lambda: self.open_editor(101, self.desktop_unit()))
        self.assertEqual(self.restore(window(EDITOR, "2")), Outcome({}, ()))
        self.assertEqual((self.desktop.find(101).workspace, self.launched), ("2", ["editor"]))

    def test_nor_when_it_stays_until_after_the_window_opened(self) -> None:
        # The second one is of a process that was there before, which the launch was passed on to.
        for open_window in (
            lambda: self.open_editor(101, self.desktop_unit()),
            lambda: self.open_editor(101, "app-editor.scope", started=10),
        ):
            with self.subTest(open_window):
                self.desktop.windows, self.per_launch = [], [1]
                self.launched.clear()
                self.arranged.clear()
                now = self.desktop.now
                self.desktop.at(3, open_window)
                self.desktop.at(5, lambda: self.desktop.close(100))
                self.assertEqual(self.restore(window(EDITOR, "2")), Outcome({}, ()))
                self.assertEqual((self.desktop.find(101).workspace, self.launched), ("2", ["editor"]))
                self.assertEqual(self.arranged, [{0: "0x101"}])
                self.assertLess(self.desktop.now - now, 10)

    def test_a_window_that_stays_one_too_many_is_the_users(self) -> None:
        self.desktop.at(3, lambda: self.open_editor(101, self.desktop_unit()))
        self.assertEqual(self.restore(window(EDITOR, "2")).missing, {})
        self.assertEqual((self.desktop.moves, self.arranged), ([("0x100", "2")], []))

    def test_nor_when_it_stays_for_long(self) -> None:
        open_window = self.open_editor
        self.desktop.at(9, lambda: self.desktop.close(100))
        self.desktop.at(12, lambda: open_window(101, self.desktop_unit()))
        with mock.patch.object(self, "open_editor", partial(open_window, floating=True)):
            self.assertEqual(self.restore(window(EDITOR, "2")), Outcome({}, ()))
        self.assertEqual(self.arranged, [{0: "0x101"}])

    def test_nor_is_it_a_reason_to_start_the_app_again(self) -> None:
        open_window = self.open_editor
        for first, closes, second in ((7, 7, 8), (3, 5, 6)):
            with self.subTest(first):
                self.desktop.windows, self.per_launch = [], [1]
                self.launched.clear()
                self.desktop.at(first, lambda: open_window(101, self.desktop_unit()))
                self.desktop.at(closes, lambda: self.desktop.close(100))
                self.desktop.at(second, lambda: open_window(102, self.desktop_unit()))
                with mock.patch.object(self, "open_editor", partial(open_window, floating=True)):
                    outcome = self.restore(window(EDITOR, "2"), window(EDITOR, "3"))
                self.assertEqual((outcome, self.launched), (Outcome({}, ()), ["editor"]))

    def desktop_unit(self) -> str:
        return self.proc.units[100]

    def test_takes_a_window_from_a_process_that_was_there_before_but_not_the_users(self) -> None:
        for started, missing, moves in ((10, {}, [("0x50", "2")]), (10**9, {EDITOR: 1}, [])):
            with self.subTest(started):
                self.desktop.windows, self.desktop.moves, self.per_launch = [], [], []
                self.desktop.at(1, partial(self.open_editor, 50, "app-editor.scope", started))
                outcome = self.restore(window(EDITOR, "2"))
                self.assertEqual((outcome.missing, self.desktop.moves), (missing, moves))

    def test_a_browser_is_started_before_a_web_app_that_would_start_it(self) -> None:
        with mock.patch("omarchy_reopen_windows.restore.launch", return_value=None) as start:
            self.restore(window(MAIL), window("browser"))
        self.assertEqual([call.args[0].id for call in start.call_args_list], ["browser", MAIL])

    def test_one_that_was_uninstalled_is_not_missed(self) -> None:
        del self.menu[EDITOR]
        self.assertEqual(self.restore(window(EDITOR)), Outcome({}, ()))


class CrashError(Exception):
    """The daemon dies."""


class Logins(RestoreTest):
    def follow(self, instance: str) -> None:
        restorer = self.create_restorer()
        restorer._instance = instance
        with (
            mock.patch.object(daemon, "save_until_the_end"),
            redirect_stderr(io.StringIO()),
        ):
            daemon.run(self.store, self.capturer, restorer, self.desktop, instance)  # type: ignore[arg-type]

    def save(self, *windows: Window) -> Snapshot:
        saved = Snapshot((SCREEN,), (workspace(),), windows)
        with self.store.locked():
            self.store.commit(saved)
            self.store.write_session(Session(instance="old"))
        return saved

    def test_restores_once_and_never_loses_the_source_wherever_it_dies(self) -> None:
        saved = self.save(window("notes"), window("chat"))
        for moment in ("_launch", "_follow", "_goes_on"):
            with self.subTest(moment):
                self.desktop.windows = []
                self.proc.processes.clear()
                self.launched.clear()
                with (
                    mock.patch.object(Restorer, moment, side_effect=CrashError),
                    self.assertRaises(CrashError),
                ):
                    self.follow(moment)
                launched = list(self.launched)
                # systemd starts the daemon again, within the same session.
                self.follow(moment)
                self.assertEqual(self.launched, launched)
                self.assertEqual(self.store.load(Generation.CURRENT), saved)
                session = self.store.read_session()
                assert session is not None
                self.assertEqual(session.expected, {"notes": 1, "chat": 1})
                with self.store.locked():
                    self.store.write_session(replace(session, failures=0))

    def test_after_two_logins_that_died_the_third_starts_without_windows_and_says_so(self) -> None:
        self.save(window("notes"))
        with mock.patch.object(Restorer, "run", side_effect=CrashError):
            for instance in ("a", "b"):
                with self.assertRaises(CrashError):
                    self.follow(instance)
        with mock.patch.object(daemon, "send", side_effect=[False, True]) as send:
            self.follow("c")
        self.assertEqual((self.launched, send.call_count), ([], 2))
        self.assertIn("last two logins", send.call_args.args[1])

    def test_remembers_and_reports_what_did_not_come_back(self) -> None:
        self.save(window("notes"), window("chat"))
        self.proc.add(10, running(self.path_of["chat"]))
        with mock.patch.object(daemon, "send", return_value=True) as send:
            self.follow("a")
        session = self.store.read_session()
        assert session is not None
        self.assertEqual((session.phase, session.expected), (Phase.SETTLED, {"chat": 1}))
        self.assertIn("chat", send.call_args.args[1])


class Commands(RestoreTest):
    def test_adds_only_a_folder_that_exists_and_a_program_from_the_registry(self) -> None:
        foot, program = self.apps["foot"], self.path_of["foot"]
        odd = self.path + ".$(id) %h; 'x'"
        os.mkdir(odd)
        for terminal, added in (
            (Terminal(odd, None), [f"--working-directory={odd}"]),
            (Terminal(odd + "/gone", "nvim"), ["/usr/bin/nvim"]),
            (Terminal(None, "rm"), []),
            (None, []),
        ):
            with self.subTest(terminal):
                self.assertEqual(create_command(foot, window("foot", terminal=terminal)), [program, *added])
        notes = window("notes", terminal=Terminal(odd, "nvim"))
        self.assertEqual(create_command(self.apps["notes"], notes), [self.path_of["notes"]])

    def test_marks_what_it_starts_except_for_terminals(self) -> None:
        """Apps move to another unit. But what the user starts in a terminal isn't from here."""
        for app, marked in ((create_app(self.menu[EDITOR]), True), (self.apps["foot"], False)):
            with mock.patch("subprocess.run") as run:
                unit = launch(app, window(app.id))
            [command] = run.call_args.args
            self.assertEqual(f"--setenv={UNIT_VARIABLE}={unit}" in command, marked)

    def test_the_journal_never_gets_to_see_a_folder_or_an_app(self) -> None:
        folder = self.path + ".secret"
        os.mkdir(folder)
        with mock.patch("subprocess.run") as run:
            launch(self.apps["foot"], window("foot", terminal=Terminal(folder, None)))
        [command] = run.call_args.args
        [description] = [word for word in command if word.startswith("--description=")]
        self.assertNotIn("secret", description)
        self.assertFalse(
            [word for word in command if word.startswith(("--unit=", "--description=")) and "foot" in word]
        )
        self.assertEqual(sum("secret" in word for word in command), 1)
