import os
import tempfile
import unittest
from dataclasses import replace
from unittest import mock

from omarchy_reopen_windows.identity import Identifier
from omarchy_reopen_windows.proc import ProcessUnreadableError
from omarchy_reopen_windows.registry import Adapter, App, Program, Registry
from omarchy_reopen_windows.snapshot import Terminal
from omarchy_reopen_windows.terminal import UNKNOWN, read_terminal
from tests.fakes import REFERENCE, FakeProc, running

FOOT, SHELL = 10, 20


class TerminalTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = os.path.realpath(folder.name)
        self.foot, self.bash, self.nvim, self.other = map(self.file, ("foot", "bash", "nvim", "other"))
        app = App(
            "foot",
            Adapter.TERMINAL,
            (self.foot,),
            (self.foot,),
            shells=(self.bash,),
            tuis={"nvim": Program(self.nvim)},
        )
        self.proc = FakeProc()
        self.identifier = Identifier(Registry({"foot": app}), self.proc, REFERENCE)
        self.proc.add(FOOT, running(self.foot))
        self.proc.add(SHELL, running(self.bash), parent=FOOT, foreground_group=SHELL)
        self.proc.directories[SHELL] = "/home/user/project"

    def file(self, name: str) -> str:
        path = os.path.join(self.folder, name)
        with open(path, "w") as file:
            file.write(name)
        return path

    def in_front(self, pid: int, program: str, parent: int = SHELL) -> None:
        self.proc.add(pid, running(program), parent=parent)
        self.proc.processes[SHELL] = replace(self.proc.processes[SHELL], foreground_group=pid)

    def read(self) -> Terminal:
        with self.identifier.verified(FOOT) as verified:
            return read_terminal(verified, self.identifier, self.proc)  # type: ignore[arg-type]

    def test_a_shell_at_its_prompt(self) -> None:
        self.assertEqual(self.read(), Terminal("/home/user/project", None))

    def test_a_listed_tui_in_front(self) -> None:
        self.in_front(30, self.nvim)
        self.assertEqual(self.read(), Terminal("/home/user/project", "nvim"))

    def test_a_tui_started_by_a_wrapper_script(self) -> None:
        self.in_front(30, self.bash)
        self.proc.add(31, running(self.nvim), parent=30, group=30)
        self.assertEqual(self.read().tui, "nvim")

    def test_a_tui_in_the_background_is_left_out(self) -> None:
        self.proc.add(30, running(self.nvim), parent=SHELL)
        self.assertIsNone(self.read().tui)

    def test_anything_else_in_front_is_never_named(self) -> None:
        self.in_front(30, self.other)
        self.assertEqual(self.read(), Terminal("/home/user/project", None))

    def test_a_tui_the_terminal_runs_without_a_shell(self) -> None:
        self.proc.processes[SHELL] = replace(self.proc.processes[SHELL], exe=running(self.nvim))
        self.assertEqual(self.read(), Terminal("/home/user/project", "nvim"))

    def test_a_terminal_that_runs_something_else_is_a_plain_one(self) -> None:
        self.proc.processes[SHELL] = replace(self.proc.processes[SHELL], exe=running(self.other))
        self.assertEqual(self.read(), UNKNOWN)

    def test_a_hidden_or_sandboxed_shell_makes_it_a_plain_one(self) -> None:
        self.proc.hidden.add(SHELL)
        self.assertEqual(self.read(), UNKNOWN)
        self.proc.hidden.clear()
        self.proc.processes[SHELL] = replace(self.proc.processes[SHELL], no_new_privileges=True)
        self.assertEqual(self.read(), UNKNOWN)

    def test_a_tui_under_sudo_is_left_out(self) -> None:
        self.in_front(30, self.other)
        self.proc.hidden.add(30)
        self.proc.add(31, running(self.nvim), parent=30, group=30, uids=(0, 0, 0, 0))
        self.assertIsNone(self.read().tui)

    def test_a_build_in_front_does_not_stop_the_reading(self) -> None:
        self.in_front(30, self.other)
        self.proc.add(31, running(self.other), parent=30, group=30)
        self.proc.after_read[31] = None
        self.proc.add(32, running(self.other), parent=30, group=30)
        self.proc.after_read[32] = replace(self.proc.processes[32], exe=running(self.bash))
        self.assertEqual(self.read(), Terminal("/home/user/project", None))

    def test_a_shell_that_goes_away_gives_no_answer(self) -> None:
        self.proc.after_read[SHELL] = None
        with self.assertRaises(ProcessUnreadableError):
            self.read()

    def test_a_pid_that_went_to_another_shell_gives_no_answer(self) -> None:
        children = self.proc.children

        def reuse(pid: int) -> list[int]:
            found = children(pid)
            self.proc.add(SHELL, running(self.bash), parent=99, start_time=999)
            return found

        with mock.patch.object(self.proc, "children", reuse), self.assertRaises(ProcessUnreadableError):
            self.read()

    def test_an_odd_folder_is_left_out(self) -> None:
        self.proc.directories[SHELL] = "(unreachable)/x"
        self.assertEqual(self.read(), UNKNOWN)
