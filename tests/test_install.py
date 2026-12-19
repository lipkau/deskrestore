import contextlib
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from omarchy_reopen_windows import history, install, registry
from omarchy_reopen_windows.install import BLOCK, InstallError, Places
from omarchy_reopen_windows.paths import Paths
from omarchy_reopen_windows.session import Phase
from omarchy_reopen_windows.snapshot import Snapshot
from omarchy_reopen_windows.store import Store
from tests.desktop import desktop

CONFIG = 'require("hypr.looknfeel")\n-- my own last line'


class Installing(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = os.path.realpath(folder.name)
        with mock.patch.dict(os.environ, {"HOME": self.home}, clear=True):
            self.paths = Paths.from_environment()
        self.places = Places.of(self.paths)
        self.write(self.places.hyprland, CONFIG)
        self.systemctl: list[list[str]] = []
        self.asked: list[str] = []
        self.answer = True
        self.environment = "HYPRLAND_INSTANCE_SIGNATURE=here"
        self.masked = False
        self.broken = ""
        prewarm = os.path.join(self.home, "prewarm.service")
        self.write(prewarm, "")
        self.enterContext(mock.patch.object(install, "PREWARM_FILE", prewarm))
        self.enterContext(mock.patch("subprocess.run", self.run_systemctl))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def write(self, path: str, text: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as file:
            file.write(text)

    def read(self, path: str) -> str:
        with open(path) as file:
            return file.read()

    def run_systemctl(self, command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        verb = command[2]
        if verb == "show-environment" and verb != self.broken:
            return subprocess.CompletedProcess(command, 0, f"HOME=/x\n{self.environment}\n", "")
        if verb == "is-enabled":
            return subprocess.CompletedProcess(command, 1, "masked\n" if self.masked else "static\n", "")
        self.systemctl.append(command[2:])
        if verb == self.broken:
            return subprocess.CompletedProcess(command, 1, "", "no bus")
        if "mask" in verb:
            self.masked = verb == "mask"
        return subprocess.CompletedProcess(command, 0, "", "")

    def ask(self, question: str) -> bool:
        self.asked.append(question)
        return self.answer

    def install(self) -> None:
        install.install(self.paths, self.ask)

    def files(self) -> set[str]:
        return {
            os.path.relpath(os.path.join(folder, name), self.home)
            for folder, _, names in os.walk(self.home)
            for name in names
        }

    def test_uninstalling_leaves_everything_as_it_was(self) -> None:
        before = self.files()
        self.install()
        self.assertTrue(os.access(self.places.command, os.X_OK))
        self.assertTrue(os.access(os.path.join(self.places.library, "shell/shim/omarchy-system"), os.X_OK))
        self.assertTrue(self.read(self.places.hyprland).startswith(CONFIG))
        install.uninstall(self.paths)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.read(self.places.hyprland), CONFIG)
        install.uninstall(self.paths)

    def test_no_one_else_can_change_what_runs_whatever_the_umask_is(self) -> None:
        self.addCleanup(os.umask, os.umask(0o000))
        self.install()
        self.assertIn("foot", registry.load(self.paths.registry, self.home).apps)
        for path in (self.places.library, self.places.service, os.path.dirname(self.places.command)):
            self.assertFalse(os.stat(path).st_mode & 0o022)

    def test_an_update_keeps_what_the_user_changed(self) -> None:
        self.install()
        self.write(self.paths.registry, "mine")
        self.write(os.path.join(self.places.library, "src/left-over.py"), "")
        self.install()
        self.assertEqual(self.read(self.paths.registry), "mine")
        self.assertEqual(self.read(self.places.hyprland).count(BLOCK), 1)
        self.assertFalse(os.path.exists(os.path.join(self.places.library, "src/left-over.py")))
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(os.listdir(os.path.dirname(self.places.library)), ["omarchy-reopen-windows"])

    def test_follows_the_link_of_a_dotfile_manager(self) -> None:
        real = os.path.join(self.home, "dotfiles/hyprland.lua")
        os.makedirs(os.path.dirname(real))
        os.rename(self.places.hyprland, real)
        os.symlink(real, self.places.hyprland)
        self.install()
        self.assertTrue(os.path.islink(self.places.hyprland))
        self.assertIn(BLOCK, self.read(real))

    def test_turns_prewarming_off_only_when_allowed_and_on_again_only_when_it_did(self) -> None:
        self.answer = False
        self.install()
        install.uninstall(self.paths)
        self.assertFalse([command for command in self.systemctl if "mask" in command[0]])
        self.answer = True
        self.install()
        install.uninstall(self.paths)
        changes = [command for command in self.systemctl if "mask" in command[0]]
        self.assertEqual(changes, [["mask", install.PREWARM], ["unmask", install.PREWARM]])

    def test_does_not_restore_into_the_session_it_was_installed_in(self) -> None:
        for saved in (None, desktop("foot")):
            with self.subTest(saved=bool(saved)):
                self.install_over(saved)
                with contextlib.closing(Store(self.paths.state)) as store:
                    session = store.read_session()
                    assert session is not None
                    self.assertEqual((session.instance, session.phase), ("here", Phase.SETTLED))
                    self.assertIsNone(history.claim(store, "here")[1])
                    # And an update changes nothing about the next login.
                    self.install()
                    session = store.read_session()
                    assert session is not None
                    self.assertFalse(session.skip_next)
                    if saved:
                        self.assertEqual(history.claim(store, "next")[1], saved)

    def install_over(self, saved: Snapshot | None) -> None:
        with contextlib.closing(Store(self.paths.state)) as store, store.locked():
            store.write_session(history.Session(instance="earlier"))
            if saved:
                store.commit(saved)
        self.install()

    def test_changes_nothing_when_something_is_in_the_way(self) -> None:
        for path in (
            self.places.command,
            self.places.service,
            os.path.join(self.places.library, "my-own-work"),
        ):
            with self.subTest(path):
                someone_elses = f"ExecStart={self.places.program} daemon"
                self.write(path, someone_elses)
                before = self.files()
                with self.assertRaisesRegex(InstallError, "something else"):
                    self.install()
                # Nor does uninstalling take it for ours.
                install.uninstall(self.paths)
                self.assertEqual(self.files(), before)
                self.assertEqual(self.read(path), someone_elses)
                os.unlink(path)
                shutil.rmtree(self.places.library, ignore_errors=True)
        self.assertEqual(self.systemctl, [])

    def test_adds_nothing_behind_the_end_of_a_lua_file(self) -> None:
        for end in ('return require("personal.desktop")', "  return x", "local y = 1; return y"):
            with self.subTest(end):
                self.write(self.places.hyprland, f"local x = 1\n{end}\n")
                with self.assertRaisesRegex(InstallError, "Add this line"):
                    self.install()
        mine = f'{install.LINE}\nreturn require("personal.desktop")\n'
        self.write(self.places.hyprland, mine)
        self.install()
        self.assertEqual(self.read(self.places.hyprland), mine)

    def test_an_update_that_fails_keeps_the_version_that_works(self) -> None:
        self.install()
        before = self.files()
        with (
            mock.patch.object(install, "_exchange", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            self.install()
        self.assertEqual(self.files(), before)

    def test_says_so_when_systemd_fails_and_can_be_repeated(self) -> None:
        for step in ("show-environment", "mask", "enable", "restart"):
            with self.subTest(step):
                self.broken = step
                with self.assertRaisesRegex(InstallError, "no bus"):
                    self.install()
        self.broken = ""
        self.install()
        for step in ("disable", "unmask"):
            with self.subTest(step):
                self.broken = step
                with self.assertRaisesRegex(InstallError, "no bus"):
                    install.uninstall(self.paths)
                self.assertTrue(os.access(self.places.command, os.X_OK))
        self.broken = ""
        install.uninstall(self.paths)
        self.assertFalse(self.masked)
        self.assertEqual(self.files(), {"prewarm.service", ".config/hypr/hyprland.lua"})

    def test_uninstalling_again_removes_what_was_left_the_first_time(self) -> None:
        self.install()
        with mock.patch.object(shutil, "rmtree", side_effect=OSError("busy")), self.assertRaises(OSError):
            install.uninstall(self.paths)
        real, parent = shutil.rmtree, os.path.dirname(self.places.library)

        def fail_for_the_program(path: str) -> None:
            if path.startswith(parent):
                raise OSError("busy")
            real(path)

        with (
            mock.patch.object(shutil, "rmtree", fail_for_the_program),
            self.assertRaises(OSError),
        ):
            install.uninstall(self.paths)
        self.assertFalse(os.path.lexists(self.places.library))
        install.uninstall(self.paths)
        self.assertEqual(os.listdir(parent), [])

    def test_keeps_a_copy_that_the_user_made_of_it(self) -> None:
        self.install()
        backup = os.path.join(os.path.dirname(self.places.library), ".omarchy-reopen-windows-backup")
        shutil.copytree(self.places.library, backup)
        self.install()
        install.uninstall(self.paths)
        self.assertTrue(os.path.exists(os.path.join(backup, "bin/omarchy-reopen-windows")))

    def test_waits_for_the_next_login_when_there_is_no_desktop(self) -> None:
        self.environment = ""
        with mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "yesterday"}):
            self.install()
        self.assertNotIn(["restart", install.SERVICE], self.systemctl)
        self.assertFalse(os.path.exists(self.paths.state))
