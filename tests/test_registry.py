import os
import tempfile
import tomllib
import unittest
from importlib.resources import files

from omarchy_reopen_windows import registry
from omarchy_reopen_windows.files import UntrustedFileError
from omarchy_reopen_windows.menu import Entry
from omarchy_reopen_windows.registry import Adapter, App, Quit, RegistryError

VALID = """
version = 1

[apps.editor]
adapter = "session"
executables = ["/opt/editor/editor"]
launch = ["/usr/bin/editor", "--flag"]
classes = ["editor"]
quit = "sigterm"

[apps.term]
adapter = "terminal"
executables = ["/usr/bin/term"]
launch = ["~/bin/term"]
shells = ["/usr/bin/bash"]
tuis.files = { executable = "/usr/bin/files", interpreter = "/usr/bin/python3" }
"""


class Parse(unittest.TestCase):
    def parse(self, text: str) -> registry.Registry:
        return registry.parse(tomllib.loads(text), "/home/user")

    def test_reads_every_setting(self) -> None:
        apps = self.parse(VALID).apps
        editor, term = apps["editor"], apps["term"]
        self.assertEqual(editor.launch, ("/usr/bin/editor", "--flag"))
        self.assertIs(editor.quit, Quit.SIGTERM)
        self.assertTrue(editor.launches_once)
        self.assertIs(term.adapter, Adapter.TERMINAL)
        self.assertEqual(term.launch, ("/home/user/bin/term",))
        self.assertFalse(term.launches_once)
        assert term.tuis is not None
        self.assertEqual(term.tuis["files"].interpreter, "/usr/bin/python3")

    def test_knows_the_apps_in_the_menu_but_not_those_the_user_leaves_out(self) -> None:
        entries = {
            name: Entry(name, ("/x",), "", "")
            for name in ("a.desktop", "b.desktop", "c.desktop", "term.desktop.desktop")
        }
        text = VALID.replace("version = 1", 'version = 1\nleave_out = ["b", "c", "term.desktop"]')
        found = registry.parse(tomllib.loads(text), "/home/user", entries)
        self.assertEqual(found.find("a.desktop"), App("a.desktop", Adapter.MENU, (), ("/x",)))
        for app_id in ("b.desktop", "c.desktop", "term.desktop.desktop", "unknown"):
            self.assertIsNone(found.find(app_id))
        self.assertEqual(found.find("editor"), found.apps["editor"])

    def test_rejects_a_registry_without_apps(self) -> None:
        for text in ("version = 1", "version = 1\n[apps]"):
            with self.subTest(text), self.assertRaises(RegistryError):
                self.parse(text)

    def test_rejects_what_it_does_not_understand(self) -> None:
        mistakes = {
            "unknown version": ("version = 1", "version = 2"),
            "true for a version": ("version = 1", "version = true"),
            "fraction for a version": ("version = 1", "version = 1.0"),
            "misspelt setting": ("quit =", "qiut ="),
            "relative program": ('["/usr/bin/editor"', '["editor"'),
            "path that climbs": ("/opt/editor/editor", "/opt/../editor"),
            "path that leaves the home folder": ("~/bin/term", "~//bin/term"),
            "one executable for two apps": ("/usr/bin/term", "/opt/editor/editor"),
            "no program": ('["/usr/bin/editor", "--flag"]', "[]"),
            "text for what is left out": ("version = 1", 'version = 1\nleave_out = "b"'),
            "adapter for the menu": ('"session"', '"menu"'),
            "unknown adapter": ('"session"', '"shell"'),
            "unknown quit": ('"sigterm"', '"sigkill"'),
            "app ID with a path": ("apps.editor", 'apps."../editor"'),
            "text for a list": ('["editor"]', '"editor"'),
            "NUL in an argument": ("--flag", "--fl\\u0000ag"),
            "shells outside a terminal": ('classes = ["editor"]', 'shells = ["/usr/bin/bash"]'),
            "signal to a terminal": ('launch = ["~/bin/term"]', 'launch = ["/t"]\nquit = "sigterm"'),
        }
        for mistake, (old, new) in mistakes.items():
            with self.subTest(mistake):
                self.assertIn(old, VALID)
                with self.assertRaises(RegistryError):
                    self.parse(VALID.replace(old, new))


class Shipped(unittest.TestCase):
    def test_the_registry_that_gets_installed_is_valid(self) -> None:
        path = files("omarchy_reopen_windows") / "data" / "apps.toml"
        apps = registry.parse(tomllib.loads(path.read_text()), "/home/user").apps
        self.assertEqual(set(apps), {"brave", "chrome", "chromium", "edge", "foot", "vscode", "t3code"})


class Load(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "apps.toml")
        with open(self.path, "w") as file:
            file.write(VALID)
        os.chmod(self.path, 0o600)

    def test_loads_a_private_file_and_a_link_to_one(self) -> None:
        link = self.path + ".link"
        os.symlink(self.path, link)
        for path in (self.path, link):
            self.assertIn("editor", registry.load(path, "/home/user").apps)

    def test_refuses_a_file_others_can_write(self) -> None:
        for mode in (0o620, 0o602):
            os.chmod(self.path, mode)
            with self.assertRaises(UntrustedFileError):
                registry.load(self.path, "/home/user")

    def test_refuses_a_fifo_without_waiting_for_a_writer(self) -> None:
        fifo = self.path + ".fifo"
        os.mkfifo(fifo, 0o600)
        with self.assertRaises(UntrustedFileError):
            registry.load(fifo, "/home/user")

    def test_reports_broken_toml_as_a_registry_mistake(self) -> None:
        with open(self.path, "wb") as file:
            file.write(b"version = \xff")
        with self.assertRaises(RegistryError):
            registry.load(self.path, "/home/user")
