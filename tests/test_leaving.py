import contextlib
import io
import os
import time
from unittest import mock

from omarchy_reopen_windows import cli, history, leaving
from omarchy_reopen_windows.capture import Capture, UnsteadyError
from omarchy_reopen_windows.identity import Identifier
from omarchy_reopen_windows.registry import Adapter, App, Quit, Registry, RegistryError
from omarchy_reopen_windows.session import SLOW_QUIT_SECONDS, Phase
from omarchy_reopen_windows.snapshot import Snapshot, count_apps
from omarchy_reopen_windows.store import Generation
from tests.desktop import desktop
from tests.fakes import REFERENCE, FakeProc, running
from tests.test_capture import client
from tests.test_store import StoreTest

BROWSER, EDITOR, TERMINAL = 10, 11, 12


class LeavingTest(StoreTest):
    def setUp(self) -> None:
        super().setUp()
        self.proc = FakeProc()
        apps = {}
        for pid, name in ((BROWSER, "browser"), (EDITOR, "editor"), (TERMINAL, "foot")):
            path = os.path.realpath(self.path) + "." + name
            with open(path, "w") as file:
                file.write(name)
            quit_ = Quit.NONE if name == "foot" else Quit.SIGTERM
            apps[name] = App(name, Adapter.PLAIN, (path,), (path,), quit=quit_)
            self.proc.add(pid, running(path))
        self.identifier = Identifier(Registry(apps), self.proc, REFERENCE)
        self.live = desktop("browser", "editor", "foot", "foot")
        self.captures = 0
        self.told: list[list[str]] = []
        self.notification_works = True
        self.assertEqual(history.claim(self.store, "first")[1], None)
        self.enterContext(mock.patch.object(leaving, "QUIT_SECONDS", 0.05))
        self.enterContext(mock.patch.object(leaving, "QUIT_SECONDS_NOW", 0.05))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(mock.patch("subprocess.run", self.notify))

    def create_identifier(self) -> Identifier:
        return self.identifier

    def capture_soon(self, seconds: float) -> Capture:
        self.captures += 1
        processes = {pid: pid for pid in (BROWSER, EDITOR, TERMINAL)}
        pids = {"browser": BROWSER, "web": BROWSER, "editor": EDITOR, "foot": TERMINAL}
        return Capture(self.live, tuple(client(pids[w.app]) for w in self.live.windows), {}, processes)

    def notify(self, command: list[str], **_: object) -> mock.Mock:
        self.told.append(command)
        return mock.Mock(returncode=0 if self.notification_works else 1)

    def leave(self, *, now: bool = False, instance: str = "first") -> bool:
        return leaving.leave(self.store, self, instance, "reboot", now=now)  # type: ignore[arg-type]

    def saved(self) -> Snapshot | None:
        return self.store.load(Generation.CURRENT)

    def autosave(self, live: Snapshot) -> bool:
        known = history.read_saved(self.store)
        return history.autosave(self.store, "first", live, known, history.since_boot()) is not None

    def test_saves_everything_and_quits_only_the_apps_that_want_it(self) -> None:
        self.assertTrue(self.leave())
        self.assertEqual(self.saved(), self.live)
        self.assertEqual(sorted(self.proc.terminated), [BROWSER, EDITOR])
        self.assertEqual(self.told, [])
        # From here on Omarchy closes the windows.
        self.assertFalse(self.autosave(desktop("foot")))
        self.assertEqual(self.saved(), self.live)

    def test_stops_for_an_app_that_stays_open(self) -> None:
        self.proc.stubborn.add(BROWSER)
        self.assertFalse(self.leave())
        [command] = self.told
        self.assertIn("browser", command[4])
        self.assertNotIn("editor", command[4])
        # Clicking on the notification anywhere runs its first action, so that one has to be harmless.
        self.assertEqual(command[command.index("--action") + 2], "true")
        self.assertEqual(command[-3:], [leaving.SHIM, "reboot", "--leave-now"])
        self.assertTrue(os.access(leaving.SHIM, os.X_OK))

    def test_what_a_stopped_shutdown_closed_stays_saved(self) -> None:
        self.proc.stubborn.add(BROWSER)
        self.assertFalse(self.leave())
        self.assertTrue(self.autosave(desktop("browser", "foot", "foot")))
        saved = self.saved()
        assert saved is not None
        self.assertEqual(count_apps(saved), {"browser": 1, "editor": 1, "foot": 2})

    def test_so_do_the_web_apps_of_a_browser(self) -> None:
        self.live = desktop("browser", "web", "editor")
        self.proc.stubborn.add(EDITOR)
        self.assertFalse(self.leave())
        self.assertTrue(self.autosave(desktop("editor")))
        saved = self.saved()
        assert saved is not None
        self.assertEqual(count_apps(saved), {"browser": 1, "web": 1, "editor": 1})

    def test_so_does_what_closes_only_after_it_was_stopped(self) -> None:
        self.proc.stubborn.add(BROWSER)
        now = history.since_boot()
        self.assertFalse(self.leave())
        self.assertTrue(self.autosave(self.live))
        with mock.patch.object(history, "since_boot", lambda: now + 60):
            self.assertTrue(self.autosave(desktop("foot", "foot")))
        saved = self.saved()
        assert saved is not None
        self.assertEqual(count_apps(saved), {"browser": 1, "editor": 1, "foot": 2})

    def test_also_when_a_second_attempt_was_stopped_before_it_asked_anyone(self) -> None:
        self.proc.stubborn.add(BROWSER)
        now = history.since_boot()
        self.assertFalse(self.leave())
        with mock.patch.object(self, "capture_soon", side_effect=UnsteadyError("busy")):
            self.assertFalse(self.leave())
        self.assertTrue(self.autosave(self.live))
        with mock.patch.object(history, "since_boot", lambda: now + 60):
            self.assertTrue(self.autosave(desktop("foot", "foot")))
        saved = self.saved()
        assert saved is not None
        self.assertEqual(count_apps(saved), {"browser": 1, "editor": 1, "foot": 2})

    def test_the_button_that_goes_on_works_at_once(self) -> None:
        self.proc.stubborn.add(BROWSER)
        notify = self.notify

        def press(command: list[str], **_: object) -> mock.Mock:
            self.live = desktop("browser", "editor", "foot", "foot", "foot")
            self.assertTrue(self.leave(now=True))
            return notify(command)

        with mock.patch("subprocess.run", press):
            self.assertFalse(self.leave())
        # The first attempt ended after the second one, and didn't undo it.
        self.assertFalse(self.autosave(desktop("foot")))
        self.assertEqual(self.saved(), self.live)

    def test_a_window_the_user_closes_then_is_gone_unless_its_app_was_asked_to_quit(self) -> None:
        self.proc.stubborn.add(BROWSER)
        self.assertFalse(self.leave())
        self.assertTrue(self.autosave(desktop("browser", "editor", "foot")))
        self.assertTrue(self.autosave(desktop("foot")))
        saved = self.saved()
        assert saved is not None
        self.assertEqual(count_apps(saved), {"browser": 1, "editor": 1, "foot": 1})

    def test_what_stayed_open_is_the_users_again_after_a_while(self) -> None:
        self.proc.stubborn.add(BROWSER)
        self.assertFalse(self.leave())
        later = history.since_boot() + SLOW_QUIT_SECONDS
        with mock.patch.object(history, "since_boot", lambda: later):
            self.assertTrue(self.autosave(self.live))
            self.assertTrue(self.autosave(desktop("foot", "foot")))
        self.assertEqual(self.saved(), desktop("foot", "foot"))

    def test_a_second_attempt_keeps_what_the_first_one_closed(self) -> None:
        self.assertTrue(self.leave())
        self.live = desktop("foot")
        self.assertTrue(self.leave())
        saved = self.saved()
        assert saved is not None
        self.assertEqual(count_apps(saved), {"browser": 1, "editor": 1, "foot": 2})

    def test_goes_on_when_the_user_insists_or_cannot_be_told(self) -> None:
        self.proc.stubborn.add(BROWSER)
        self.assertTrue(self.leave(now=True))
        self.assertEqual(self.told, [])
        self.notification_works = False
        self.assertTrue(self.leave())
        self.assertFalse(self.autosave(desktop()))

    def test_stops_when_the_desktop_cannot_be_read_or_saved(self) -> None:
        with mock.patch.object(self, "capture_soon", side_effect=UnsteadyError("busy")):
            self.assertFalse(self.leave())
        with mock.patch.object(self.store, "commit", side_effect=OSError("disk full")):
            self.assertFalse(self.leave())
        with mock.patch.object(self.store, "write_session", side_effect=OSError("disk full")):
            self.assertFalse(self.leave())
        self.assertEqual(self.told[0][4], "The open windows couldn't be read.")
        self.assertEqual(self.proc.terminated, [])

    def test_stops_when_the_state_folder_cannot_be_opened(self) -> None:
        with (
            mock.patch.object(cli, "Store", side_effect=OSError("read-only file system")),
            mock.patch.dict(os.environ, {"HYPRLAND_INSTANCE_SIGNATURE": "first"}),
        ):
            self.assertEqual(cli.main(["leave", "reboot"]), leaving.CANCELLED)
            self.assertEqual(cli.main(["leave", "reboot", "--now"]), 0)
        self.assertEqual(self.told[0][4], "The open windows couldn't be saved.")

    def test_stops_for_a_registry_with_a_mistake(self) -> None:
        with mock.patch.object(self, "capture_soon", side_effect=RegistryError("apps.foot")):
            self.assertFalse(self.leave())
        self.assertIn("mistake", self.told[0][4])

    def test_does_nothing_when_it_is_off_or_never_ran_here(self) -> None:
        self.assertTrue(self.leave(instance="other"))
        history.set_enabled(self.store, False)
        self.assertTrue(self.leave())
        self.assertEqual((self.captures, self.proc.terminated, self.saved()), (0, [], None))

    def test_a_failed_save_leaves_the_record_of_what_was_missing(self) -> None:
        self.assertTrue(self.autosave(self.live))
        history.claim(self.store, "second")
        history.finish_restore(self.store, "second", {"browser": 1})
        with mock.patch.object(self.store, "commit", side_effect=OSError("disk full")):
            self.assertTrue(self.leave(instance="second", now=True))
        session = self.store.read_session()
        assert session is not None
        self.assertEqual(session.expected, {"browser": 1})

    def test_leaves_alone_what_is_no_app_any_more(self) -> None:
        self.proc.processes[BROWSER] = self.proc.add(99, running(__file__))
        self.assertTrue(self.leave())
        self.assertEqual(self.proc.terminated, [EDITOR])

    def test_leaves_alone_an_app_that_got_the_pid_of_a_saved_one(self) -> None:
        self.proc.add(BROWSER, self.proc.processes[EDITOR].exe, start_time=999)
        self.assertTrue(self.leave())
        self.assertEqual(self.proc.terminated, [EDITOR])

    def test_a_restore_that_is_cut_short_keeps_its_source(self) -> None:
        self.assertTrue(self.autosave(self.live))
        self.assertIsNotNone(history.claim(self.store, "second")[1])
        source, self.live = self.live, desktop("foot")
        self.assertTrue(self.leave(instance="second"))
        self.assertEqual(self.saved(), source)
        session = self.store.read_session()
        assert session is not None
        self.assertIs(session.phase, Phase.POSTPONED)

    def test_gives_up_on_all_apps_together_after_one_wait(self) -> None:
        self.proc.stubborn.update((BROWSER, EDITOR))
        started = time.monotonic()
        self.assertFalse(self.leave())
        self.assertLess(time.monotonic() - started, 5)
        self.assertIn("browser and editor", self.told[0][4])
