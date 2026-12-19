import os
import tempfile
import unittest
from dataclasses import replace

from omarchy_reopen_windows import menu
from omarchy_reopen_windows.identity import Identifier, UnverifiedError
from omarchy_reopen_windows.menu import Entry
from omarchy_reopen_windows.registry import Adapter, App, Registry
from tests.fakes import HOST, REFERENCE, FakeProc, running

SANDBOX = tuple(name.replace("[1]", "[77]") for name in HOST)


class MenuTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = os.path.realpath(folder.name)

    def write(self, path: str, text: str) -> str:
        path = os.path.join(self.folder, path)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
            file.write(text)
        return path

    def add(self, path: str, command: str = "/usr/bin/x", **keys: str) -> None:
        lines = [f"{key.replace('_', '-')}={value}" for key, value in keys.items()]
        text = "\n".join(("# comment", "[Desktop Entry]", "Type=Application", f"Exec={command}", *lines))
        self.write(path, f"{text}\n[Desktop Action new]\nExec=/usr/bin/other\nNoDisplay=true\n")

    def load(self, *folders: str) -> dict[str, Entry]:
        return menu.load(os.path.join(self.folder, name) for name in folders or ("own", "shared"))


class Entries(MenuTest):
    def test_reads_the_command_the_way_a_launcher_does(self) -> None:
        for text, command in (
            ("/opt/app/app --new %U", ("/opt/app/app", "--new")),
            ("app", ("/usr/bin/env", "app")),
            ('"/opt/my app/run" "a;b $HOME"', ("/opt/my app/run", "a;b $HOME")),
            ("/usr/bin/flatpak run --file-forwarding org.x @@u %u @@", None),
            ("/usr/bin/x --rate=50%% --file=%f", ("/usr/bin/x", "--rate=50%", "--file=")),
            ("/usr/bin/x --name %c %i", ("/usr/bin/x", "--name", "My app", "--icon", "/my pic")),
        ):
            with self.subTest(text):
                self.add("own/app.desktop", text, Name=r"My\sapp", Icon=r"/my\spic")
                expected = command or ("/usr/bin/flatpak", "run", "--file-forwarding", "org.x", "@@u", "@@")
                self.assertEqual(self.load()["app.desktop"].command, expected)

    def test_leaves_out_what_the_menu_does_not_show(self) -> None:
        self.add("own/hidden.desktop", NoDisplay="true")
        self.add("own/terminal.desktop", Terminal="true")
        self.add("own/broken.desktop", "'")
        self.add("own/unknown.desktop", "/usr/bin/x %z")
        self.add("own/flatpak:org.example.Chat.desktop")
        self.add("own/empty.desktop", "")
        self.write("own/link.desktop", "[Desktop Entry]\nType=Link\nExec=/usr/bin/x\n")
        self.add("own/writable.desktop")
        os.chmod(os.path.join(self.folder, "own/writable.desktop"), 0o666)
        self.assertEqual(self.load(), {})

    def test_the_users_own_entry_replaces_or_hides_a_shared_one(self) -> None:
        for name in ("a.desktop", "b.desktop", "sub/c.desktop"):
            self.add(f"shared/{name}")
        self.add("own/a.desktop", "/opt/mine")
        self.add("own/b.desktop", Hidden="true")
        entries = self.load()
        self.assertEqual(sorted(entries), ["a.desktop", "sub-c.desktop"])
        self.assertEqual(entries["a.desktop"].command, ("/opt/mine",))

    def test_notices_an_app_that_was_just_installed_or_changed(self) -> None:
        self.assertEqual(self.load(), {})
        for command in ("/usr/bin/one", "/usr/bin/other"):
            self.add("own/new.desktop", command)
            self.assertEqual(self.load()["new.desktop"].command, (command,))

    def test_looks_where_the_desktop_does(self) -> None:
        folders = menu.find_folders("/home/user", {"XDG_DATA_DIRS": "/a:relative:/b"})
        self.assertEqual(folders[0], "/home/user/.local/share/applications")
        self.assertEqual(folders[-2:], ["/a/applications", "/b/applications"])
        self.assertIn("/usr/share/applications", menu.find_folders("/home/user", {}))


class Identity(MenuTest):
    def setUp(self) -> None:
        super().setUp()
        self.proc = FakeProc()
        self.left_out: frozenset[str] = frozenset()
        self.program = self.write("bin/program", "x")
        self.browser = self.write("bin/browser", "x")
        self.apps = {
            "browser": App("browser", Adapter.SESSION, (self.browser,), (self.browser,), ("main",)),
        }
        os.chmod(self.program, 0o700)
        self.proc.add(10, running(self.program))

    def find(self, window_class: str, pid: int = 10) -> str:
        registry = Registry(self.apps, self.load(), self.left_out)
        identifier = Identifier(registry, self.proc, REFERENCE, self.folder)  # type: ignore[arg-type]
        with identifier.verified(pid, window_class) as verified:
            return verified.app.id

    def assert_unknown(self, reason: str, window_class: str, pid: int = 10) -> None:
        with self.assertRaisesRegex(UnverifiedError, reason):
            self.find(window_class, pid)

    def test_finds_an_entry_by_its_name_or_by_the_class_it_gives(self) -> None:
        self.add("shared/org.example.Editor.desktop")
        self.add("shared/mail.desktop", StartupWMClass="Post")
        for window_class, entry in (
            ("org.example.Editor", "org.example.Editor.desktop"),
            ("org.example.editor", "org.example.Editor.desktop"),
            ("Post", "mail.desktop"),
            ("post", "mail.desktop"),
            ("mail", "mail.desktop"),
        ):
            self.assertEqual(self.find(window_class), entry)
        self.assert_unknown("no entry", "other")
        self.assert_unknown("no entry", "")

    def test_finds_an_app_with_another_class_by_its_program_when_only_one_fits(self) -> None:
        self.add("shared/a.desktop", f"{self.program} --flag %U")
        self.add("shared/b.desktop", f"{self.program} /opt/script")
        self.assertEqual(self.find("odd"), "a.desktop")
        self.add("shared/c.desktop", self.program)
        self.assert_unknown("no entry", "odd")

    def test_leaving_an_app_out_does_not_make_it_another_one(self) -> None:
        self.add("shared/a.desktop", self.program)
        self.add("shared/b.desktop", self.program)
        self.left_out = frozenset({"a", "browser"})
        self.assert_unknown("leaves it out", "a")
        self.assert_unknown("no entry", "odd")
        self.proc.add(11, running(self.browser))
        self.assert_unknown("leaves it out", "main", 11)

    def test_tells_a_web_app_from_its_browser(self) -> None:
        self.add("shared/browser.desktop", self.browser)
        self.add("shared/Mail.desktop", StartupWMClass="chrome-mail.example__-Default")
        self.proc.add(11, running(self.browser))
        self.assertEqual(self.find("main", 11), "browser")
        self.assertEqual(self.find("brave-mail.example__-Default", 11), "Mail.desktop")
        # Starting its browser instead would open a window that nobody had.
        self.assert_unknown("no entry", "brave-other.example__-Default", 11)

    def test_parts_of_the_desktop_are_no_apps(self) -> None:
        self.add("shared/org.quickshell.desktop")
        self.assert_unknown("desktop itself", "org.quickshell")

    def test_a_sandboxed_process_cannot_pick_an_app_outside(self) -> None:
        self.add("shared/org.example.Editor.desktop")
        self.add("shared/org.example.Other.desktop", X_Flatpak="org.example.Other")
        self.add("shared/org.example.Chat.desktop", X_Flatpak="org.example.Chat")
        self.proc.processes[10] = replace(self.proc.processes[10], namespaces=SANDBOX)
        for window_class in ("org.example.Editor", "org.example.Chat"):
            self.assert_unknown("sandbox", window_class)
        self.write(".flatpak/5/bwrapinfo.json", '{"mnt-namespace": 77, "child-pid": 12}')
        self.write(".flatpak/5/info", "[Application]\nname=org.example.Chat\n[Instance]\nname=other\n")
        # The sandbox in the record is gone, and another one has its number.
        self.assert_unknown("sandbox", "org.example.Chat")
        self.proc.add(12, running(self.program), namespaces=SANDBOX)
        for window_class in ("org.example.Editor", "org.example.Other", "org.example.Chat"):
            self.assertEqual(self.find(window_class), "flatpak:org.example.Chat.desktop")
        # The same app from elsewhere, with the same name but without a sandbox.
        self.add("own/org.example.Chat.desktop")
        self.assertNotIn("flatpak:org.example.Chat.desktop", self.load())

    def test_a_flatpaks_entry_is_only_for_the_flatpak(self) -> None:
        self.add("shared/org.example.Chat.desktop", X_Flatpak="org.example.Chat")
        self.assert_unknown("no entry", "org.example.Chat")
