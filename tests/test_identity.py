import errno
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from dataclasses import replace
from typing import Any
from unittest import mock

from omarchy_reopen_windows.identity import Identifier, UnverifiedError, is_running
from omarchy_reopen_windows.proc import (
    UNIT_VARIABLE,
    Proc,
    Process,
    ProcessHiddenError,
    ProcessUnreadableError,
    RunningFile,
)
from omarchy_reopen_windows.registry import Adapter, App, Program, Registry
from tests.fakes import HOST, REFERENCE, FakeProc, running

MANAGER = "/user.slice/user-1000.slice/user@1000.service"


class IdentityTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = os.path.realpath(folder.name)
        self.browser = self.file("opt/browser")
        self.image = self.file("App.AppImage")
        self.unpacked = self.file("appimage_extracted_0123abcd/app")
        self.proc = FakeProc()
        apps = [
            App("browser", Adapter.SESSION, (self.browser,), ("/usr/bin/browser",)),
            App("packed", Adapter.PLAIN, (self.image,), (self.image,), appimage_executable="app"),
        ]
        self.identifier = Identifier(Registry({app.id: app for app in apps}), self.proc, REFERENCE)

    def file(self, name: str, content: str = "x") -> str:
        path = os.path.join(self.folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as file:
            file.write(content)
        return path

    def identify(self, pid: int) -> str:
        with self.identifier.verified(pid) as verified:
            return verified.app.id

    def assert_unverified(self, pid: int, reason: str) -> None:
        with self.assertRaisesRegex(UnverifiedError, reason):
            self.identify(pid)


class Confinement(IdentityTest):
    def test_recognises_a_registered_executable(self) -> None:
        self.proc.add(10, running(self.browser))
        self.assertEqual(self.identify(10), "browser")

    def test_rejects_the_real_browser_inside_a_sandbox(self) -> None:
        for index, namespace in enumerate(HOST):
            with self.subTest(namespace):
                own = (*HOST[:index], namespace + "2", *HOST[index + 1 :])
                self.proc.add(10, running(self.browser), namespaces=own)
                self.assert_unverified(10, "sandbox")

    def test_rejects_each_kind_of_foreign_process(self) -> None:
        foreign = {
            "another user": {"uids": (1000, 0, 0, 0)},
            "restriction": {"seccomp": True},
            "a restriction": {"no_new_privileges": True},
            "service manager": {"user_manager": None},
            "security label": {"label": "confined"},
        }
        for reason, changes in foreign.items():
            with self.subTest(changes):
                self.proc.add(10, running(self.browser), **changes)
                self.assert_unverified(10, reason)

    def test_tells_a_process_it_could_not_read_from_one_that_is_no_app(self) -> None:
        with self.assertRaises(ProcessUnreadableError):
            self.identify(10)
        self.proc.add(10, running(self.browser))
        self.proc.after_read[10] = None
        with self.assertRaises(ProcessUnreadableError):
            self.identify(10)
        self.proc.add(10, running(self.browser))
        self.proc.hidden.add(10)
        self.assert_unverified(10, "hidden")

    def test_a_hidden_child_says_nothing_about_the_app_itself(self) -> None:
        self.proc.add(10, running(self.browser))
        self.proc.add(11, running(self.file("sudo")), parent=10)
        self.proc.hidden.add(11)
        with self.assertRaises(ProcessHiddenError), self.identifier.verified(10):
            self.proc.read(11)

    def test_an_app_that_became_hidden_has_changed(self) -> None:
        self.proc.add(10, running(self.browser))
        with self.assertRaises(ProcessUnreadableError), self.identifier.verified(10) as verified:
            self.proc.hidden.add(10)
            verified.check_again()

    def test_a_failed_lookup_of_the_registered_file_is_no_answer(self) -> None:
        error = OSError(errno.EIO, "I/O error")
        updated = RunningFile(self.browser + " (deleted)", 1, 2, 0)
        for exe, broken in ((running(self.browser), "os.stat"), (updated, "os.lstat")):
            with self.subTest(broken):
                self.proc.add(10, exe)
                with mock.patch(broken, side_effect=error), self.assertRaises(ProcessUnreadableError):
                    self.identify(10)

    def test_an_app_that_is_not_installed_matches_nothing(self) -> None:
        os.unlink(self.browser)
        self.proc.add(10, running(self.file("other")))
        self.assert_unverified(10, "no entry")

    def test_gives_no_answer_on_a_process_that_changes_during_the_check(self) -> None:
        changes = {
            "its PID went to another process": {"start_time": 99},
            "it runs another program now": {"exe": running(self.file("other"))},
            "an update replaced its file": {"exe": RunningFile(self.browser + " (deleted)", 1, 2, 0)},
            "it gained a filter": {"seccomp": True},
        }
        for change, fields in changes.items():
            with self.subTest(change):
                process = self.proc.add(10, running(self.browser))
                self.proc.after_read[10] = replace(process, **fields)
                with self.assertRaisesRegex(ProcessUnreadableError, "changed"):
                    self.identify(10)

    def test_gives_no_answer_when_an_update_comes_between_the_two_lookups(self) -> None:
        for path, pid in ((self.browser, 10), (self.image, 5)):
            with self.subTest(path):
                self.proc.add(5, running(self.image))
                child = running(self.unpacked if pid == 5 else self.browser)
                self.proc.add(10, child, parent=5)
                process = self.proc.processes[pid]
                os.rename(self.file("update", "new"), path)
                updated = RunningFile(path + " (deleted)", process.exe.device, process.exe.inode, 0)
                self.proc.after_read[pid] = replace(process, exe=updated)
                with self.assertRaisesRegex(ProcessUnreadableError, "changed"):
                    self.identify(10)
                self.identify(10)

    def test_notices_another_program_after_the_check(self) -> None:
        process = self.proc.add(10, running(self.browser))
        with self.assertRaises(ProcessUnreadableError), self.identifier.verified(10) as verified:
            verified.check_again()
            self.proc.processes[10] = replace(process, exe=running(self.file("other")))
            verified.check_again()


class Executable(IdentityTest):
    def test_rejects_a_copy_under_another_name_and_a_stranger_under_the_same_name(self) -> None:
        self.proc.add(10, running(self.file("tmp/browser")))
        self.assert_unverified(10, "no entry")

    def test_follows_the_file_rather_than_its_name(self) -> None:
        renamed = self.browser + ".old"
        self.proc.add(10, running(self.browser))
        os.rename(self.browser, renamed)
        self.file("opt/browser", "impostor")
        self.proc.processes[10] = replace(self.proc.processes[10], exe=running(renamed))
        self.assert_unverified(10, "no entry")

    def test_recognises_an_app_that_was_updated_while_it_ran(self) -> None:
        self.proc.add(10, RunningFile(self.browser + " (deleted)", 1, 2, 0))
        self.assertEqual(self.identify(10), "browser")

    def test_rejects_a_file_named_like_a_deleted_one(self) -> None:
        self.proc.add(10, running(self.file("opt/browser (deleted)")))
        self.assert_unverified(10, "no entry")

    def test_rejects_a_process_that_fits_two_apps(self) -> None:
        link = self.browser + ".link"
        os.symlink(self.browser, link)
        twins = {
            name: App(name, Adapter.PLAIN, (path,), (path,))
            for name, path in (("a", link), ("b", self.browser))
        }
        self.identifier = Identifier(Registry(twins), self.proc, REFERENCE)
        self.proc.add(10, running(self.browser))
        self.assert_unverified(10, "several")

    def test_a_script_needs_its_interpreter_and_its_own_path(self) -> None:
        interpreter, script = self.file("python"), self.file("ranger")
        program = Program(script, interpreter)
        process = self.proc.add(10, running(interpreter))
        self.assertFalse(self.identifier.runs(process, program))
        self.proc.command_lines[10] = ["python", "-O", script, "/some/folder"]
        self.assertTrue(self.identifier.runs(process, program))
        self.assertFalse(self.identifier.runs(self.proc.add(11, running(self.browser)), program))


class AppImage(IdentityTest):
    def test_recognises_an_app_its_appimage_started(self) -> None:
        self.proc.add(5, running(self.image))
        self.proc.add(10, running(self.unpacked), parent=5)
        self.assertEqual(self.identify(10), "packed")

    def test_rejects_a_lookalike_started_from_a_shell_inside_the_app(self) -> None:
        self.proc.add(5, running(self.image))
        self.proc.add(6, running(self.unpacked), parent=5)
        self.proc.add(7, running(self.file("bash")), parent=6)
        self.proc.add(10, running(self.file("home/appimage_extracted_ff/app")), parent=7)
        self.assert_unverified(10, "no entry")

    def test_rejects_the_unpacked_path_alone(self) -> None:
        self.proc.add(10, running(self.unpacked))
        self.assert_unverified(10, "no entry")

    def test_rejects_a_parent_that_is_another_appimage(self) -> None:
        self.proc.add(5, running(self.file("Other.AppImage")))
        self.proc.add(10, running(self.unpacked), parent=5)
        self.assert_unverified(10, "no entry")

    def test_rejects_a_program_the_app_started(self) -> None:
        self.proc.add(5, running(self.image))
        self.proc.add(10, running(self.file("tmp/app")), parent=5)
        self.assert_unverified(10, "no entry")

    def test_gives_no_answer_on_a_parent_that_was_replaced_during_the_check(self) -> None:
        image = self.proc.add(5, running(self.image))
        self.proc.add(10, running(self.unpacked), parent=5)
        self.proc.after_read[5] = replace(image, start_time=99)
        with self.assertRaisesRegex(ProcessUnreadableError, "parent"):
            self.identify(10)


class UserManager(unittest.TestCase):
    def read_with(self, group: str) -> Process:
        def opened(path: str, *args: Any, **kwargs: Any) -> Any:
            if path.endswith("/cgroup"):
                return io.StringIO(f"1:name=systemd:/ignored\n0::{group}\n")
            return open(path, *args, **kwargs)

        with mock.patch("omarchy_reopen_windows.proc.open", opened, create=True):
            return Proc().read(os.getpid())

    def test_is_the_same_for_every_unit_the_user_started(self) -> None:
        for unit in ("", "/app.slice/app-browser.scope", "/session.slice/desktop.service"):
            with self.subTest(unit):
                self.assertEqual(self.read_with(MANAGER + unit).user_manager, MANAGER)

    def test_leaves_out_units_of_the_system_even_in_the_users_slice(self) -> None:
        for group in (
            "/system.slice/app.service",
            "/user.slice/user-1000.slice/app.service",
            "/user.slice/user-1000.slice/session-2.scope",
            "/user.slice/user-1000.slice/user@1001.service",
            "/user.slice/user-1000.slice/user@1000.service.d/app.service",
            "/system.slice/user.slice/user-1000.slice/user@1000.service",
        ):
            with self.subTest(group):
                self.assertIsNone(self.read_with(group).user_manager)


class SecurityLabel(unittest.TestCase):
    def read_with(self, number: int) -> str | None:
        def opened(path: str, *args: Any, **kwargs: Any) -> Any:
            if path.endswith("attr/current"):
                raise OSError(number, "refused")
            return open(path, *args, **kwargs)

        with mock.patch("omarchy_reopen_windows.proc.open", opened, create=True):
            return Proc().read(os.getpid()).label

    def test_only_a_missing_security_module_means_no_label(self) -> None:
        self.assertIsNone(self.read_with(errno.EINVAL))
        with self.assertRaises(ProcessUnreadableError):
            self.read_with(errno.EIO)
        with self.assertRaises(ProcessHiddenError):
            self.read_with(errno.EACCES)


class RealProcess(unittest.TestCase):
    """The fakes describe these kernel answers, so check them against the kernel itself."""

    def test_a_process_keeps_the_unit_it_was_launched_in(self) -> None:
        environment = {**os.environ, UNIT_VARIABLE: "made-up.service"}
        pipe = subprocess.PIPE
        with subprocess.Popen(["/usr/bin/cat"], env=environment, stdin=pipe, stdout=pipe) as child:
            assert child.stdin and child.stdout
            # Once it answers it runs. The kernel shows no environment for a moment before that.
            child.stdin.write(b"x")
            child.stdin.flush()
            child.stdout.read(1)
            self.assertEqual(Proc().unit(child.pid), "made-up.service")

    def test_a_deleted_executable_has_no_links_and_a_marked_path(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            # It has to keep its name: some systems have one program for all these commands.
            program = os.path.join(os.path.realpath(folder), "sleep")
            shutil.copy("/usr/bin/sleep", program)
            with subprocess.Popen([program, "60"]) as child:
                try:
                    proc = Proc()
                    self.assertTrue(is_running(proc.read(child.pid).exe, program))
                    replacement = program + ".new"
                    shutil.copy("/usr/bin/sleep", replacement)
                    os.rename(replacement, program)
                    updated = proc.read(child.pid)
                    self.assertEqual(updated.exe.links, 0)
                    self.assertTrue(is_running(updated.exe, program))
                    self.assertEqual(updated.parent, os.getpid())
                    # Some kernels are built without this file. Arch's has it.
                    if os.path.exists("/proc/thread-self/children"):
                        self.assertIn(child.pid, proc.children(os.getpid()))
                    with proc.pin(child.pid) as pin:
                        self.assertTrue(pin.alive())
                        pin.terminate()
                        self.assertTrue(pin.wait(10))
                    for use in (pin.alive, pin.terminate):
                        with self.assertRaises(ValueError):
                            use()
                finally:
                    child.kill()
