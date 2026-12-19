import json
import os
import re
import socket
import stat
import tempfile
import time
import unittest
from typing import Any

from omarchy_reopen_windows.hypr import Events, Hyprland, HyprlandError, Seat, Workspace, socket_path

CLIENT = {
    "stableId": "1f",
    "address": "0xabc",
    "at": [10, 20],
    "size": [800, 600],
    "workspace": {"address": "mail", "type": "normal", "name": "Post"},
    "floating": False,
    "class": "foot",
    "title": "never kept",
    "pid": 42,
    "xwayland": False,
    "pinned": False,
    "fullscreen": 0,
    "grouped": [],
    "focusHistoryID": 3,
}
MONITOR = {
    "name": "TEST-1",
    "width": 3840,
    "height": 2160,
    "x": 0,
    "y": 0,
    "scale": 2.0,
    "transform": 1,
    "focused": True,
    "activeWorkspace": {"id": 1, "name": "one", "address": "1", "type": "normal"},
    "specialWorkspace": {"name": "", "address": "", "type": ""},
}


class FakeHyprctl(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        program = os.path.join(self.folder, "hyprctl")
        with open(program, "w") as file:
            file.write(
                "#!/bin/sh\n"
                f'[ "$HYPRLAND_INSTANCE_SIGNATURE" = test ] || exit 1\ncd {self.folder} || exit 1\n'
                'case "$1$2" in -j*) exec cat "$2" ;; repl*) exec cat seats ;;'
                ' eval*) printf "%s\\n" "$2" >>sent; exec cat result ;; esac\n'
            )
        os.chmod(program, stat.S_IRWXU)
        self.hyprland = Hyprland("test", program)

    def answer(self, name: str, answer: Any) -> None:
        with open(os.path.join(self.folder, name), "wb") as file:
            file.write(answer if isinstance(answer, bytes) else json.dumps(answer).encode())


class Questions(FakeHyprctl):
    def test_reads_windows_without_their_titles(self) -> None:
        self.answer("clients", [CLIENT])
        [client] = self.hyprland.clients()
        self.assertEqual((client.pid, client.x, client.width, client.focus_rank), (42, 10, 800, 3))
        self.assertNotIn("never kept", repr(client))

    def test_a_series_of_questions_ends_in_time(self) -> None:
        with open(os.path.join(self.folder, "hyprctl"), "w") as file:
            file.write("#!/bin/sh\nexec sleep 30\n")
        started = time.monotonic()
        with self.hyprland.answers_by(started + 0.2):
            for _ in range(3):
                with self.assertRaises(HyprlandError):
                    self.hyprland.clients()
        self.assertLess(time.monotonic() - started, 4)

    def test_survives_a_title_that_is_not_text(self) -> None:
        self.answer("clients", json.dumps([CLIENT]).encode().replace(b"never kept", b"\xff\xfe"))
        self.assertEqual(len(self.hyprland.clients()), 1)

    def test_selects_workspaces_the_way_hyprland_does(self) -> None:
        common = {"monitor": "TEST-1", "tiledLayout": "scrolling", "lastwindow": "0x0"}
        self.answer(
            "workspaces",
            [
                {"id": 3, "name": "three", "address": "3", "type": "normal", **common},
                {"name": "special:notes", "address": "mail", "type": "normal", **common},
                {"name": "x", "address": "special:notes", "type": "special", **common},
            ],
        )
        self.assertEqual(
            self.hyprland.workspaces()[0], Workspace("3", "TEST-1", "scrolling", last_window="0x0")
        )
        self.assertEqual(
            [item.name for item in self.hyprland.workspaces()], ["3", "name:mail", "special:notes"]
        )

    def test_measures_monitors_as_the_layout_does(self) -> None:
        self.answer("monitors", [MONITOR])
        [monitor] = self.hyprland.monitors()
        self.assertEqual((monitor.width, monitor.height, monitor.shown), (1080, 1920, ("1",)))

    def test_reads_places_in_the_scrolling_layout(self) -> None:
        self.answer("seats", b"0xa 0 0 0.5\n0xb 1 2 0.75\n")
        self.assertEqual(self.hyprland.seats(), {"0xa": Seat(0, 0, 0.5), "0xb": Seat(1, 2, 0.75)})
        self.answer("seats", b"")
        self.assertEqual(self.hyprland.seats(), {})

    def test_refuses_answers_that_make_no_sense(self) -> None:
        for name, answer in (
            ("clients", b"Couldn't connect"),
            ("clients", {"a": 1}),
            ("clients", [{**CLIENT, "pid": None}]),
            ("clients", [{**CLIENT, "address": "$(reboot)"}]),
            ("monitors", [{**MONITOR, "scale": 0}]),
            ("workspaces", [{"name": "x"}]),
            ("seats", b"error: no such function"),
            ("seats", b"0xa 0 -1 0.5"),
            ("seats", b"0xa 0 0 nan"),
        ):
            with self.subTest(name=name, answer=answer):
                self.answer(name, answer)
                with self.assertRaises(HyprlandError):
                    getattr(self.hyprland, name)()

    def test_reports_a_hyprctl_that_fails_or_is_missing(self) -> None:
        for hyprland in (
            Hyprland("gone", os.path.join(self.folder, "hyprctl")),
            Hyprland("test", os.path.join(self.folder, "missing")),
        ):
            with self.assertRaises(HyprlandError):
                hyprland.clients()


class Changes(FakeHyprctl):
    def sent(self) -> str:
        with open(os.path.join(self.folder, "sent"), encoding="utf-8") as file:
            return file.read()

    def test_a_name_is_only_ever_a_name(self) -> None:
        """Neither Lua nor hyprctl, which looks for its own commands anywhere, finds anything in it."""
        self.answer("result", b"ok\n")
        for name in ("name:it's\\' , x = os.exit() --", "name:x/--batch ; dispatch y", "name:\u00e9 1"):
            for send in (
                lambda name=name: self.hyprland.move_to_workspace("0xabc", name),
                lambda name=name: self.hyprland.move_workspace("1", name),
                lambda name=name: self.hyprland.focus_workspace(name),
            ):
                with self.subTest(name=name):
                    send()
                    sent = self.sent().splitlines()[-1]
                    self.assertNotIn("/", sent)
                    self.assertNotIn(";", sent)
                    texts = re.findall(r"'((?:[A-Za-z0-9]|\\\d{3})*)'", sent)
                    decoded = [
                        re.sub(rb"\\(\d{3})", lambda m: bytes([int(m[1])]), text.encode()).decode()
                        for text in texts
                    ]
                    self.assertIn(name, decoded)

    def test_an_odd_address_is_never_sent(self) -> None:
        with self.assertRaises(HyprlandError):
            self.hyprland.focus_window("0xabc' })")
        self.assertFalse(os.path.exists(os.path.join(self.folder, "sent")))

    def test_notices_a_refusal_and_does_not_repeat_it(self) -> None:
        self.answer("result", b"error: private name")
        with self.assertRaises(HyprlandError) as caught:
            self.hyprland.tell_layout("0xabc", "promote")
        self.assertNotIn("private", str(caught.exception))


class EventSocket(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = socket_path(folder.name, "test")
        os.makedirs(os.path.dirname(path))
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(path)
        listener.listen()
        self.events = Events(path)
        self.addCleanup(self.events.close)
        self.hyprland, _ = listener.accept()
        self.addCleanup(self.hyprland.close)

    def test_wakes_for_a_change_and_not_for_noise(self) -> None:
        self.hyprland.sendall(b"windowtitle>>abc\nsubmap>>\n")
        self.assertFalse(self.events.wait(0.05))
        self.hyprland.sendall(b"openwindow>>abc,1,foot,a title\n")
        self.assertTrue(self.events.wait(5))

    def test_joins_an_event_that_arrives_in_parts(self) -> None:
        self.hyprland.sendall(b"windowtitlev2>>" + b"x" * 5000)
        self.assertFalse(self.events.wait(0.05))
        self.hyprland.sendall(b" >>closewindow>>\nclosewi")
        self.assertFalse(self.events.wait(0.05))
        self.hyprland.sendall(b"ndow>>abc\n")
        self.assertTrue(self.events.wait(5))

    def test_notices_the_end_of_the_session(self) -> None:
        self.hyprland.close()
        started = time.monotonic()
        with self.assertRaises(HyprlandError):
            self.events.wait(30)
        self.assertLess(time.monotonic() - started, 5)
