import contextlib
import io
import os
import subprocess
import sys
from collections.abc import Callable
from typing import Any
from unittest import mock

from omarchy_reopen_windows import cli, daemon, history
from omarchy_reopen_windows.capture import Capture, UnsteadyError
from omarchy_reopen_windows.hypr import HyprlandError
from omarchy_reopen_windows.paths import Paths
from omarchy_reopen_windows.restore import Outcome
from omarchy_reopen_windows.session import Session
from omarchy_reopen_windows.snapshot import Snapshot, count_apps
from omarchy_reopen_windows.store import Generation, StoreError
from tests.desktop import desktop
from tests.test_capture import client
from tests.test_store import StoreTest


class FakeSession:
    """A desktop whose time passes only while the daemon waits for events."""

    def __init__(self, length: float) -> None:
        self.now = 1000.0
        self.end = self.now + length
        self.changes: list[tuple[float, Callable[[], None]]] = []
        self.apps: tuple[str, ...] = ()
        self.error: Exception | None = None
        self.looks = 0

    def at(self, second: float, *apps: str, error: Exception | None = None) -> None:
        def change() -> None:
            self.apps, self.error = apps, error

        self.changes.append((1000.0 + second, change))

    def wait(self, timeout: float) -> bool:
        until = self.now + timeout
        if self.changes and self.changes[0][0] <= until:
            self.now, change = self.changes.pop(0)
            change()
            return True
        if until >= self.end:
            raise HyprlandError("Hyprland is gone")
        self.now = until
        return False

    def wait_for_desktop(self, saved: object) -> None:
        pass

    def run(self, source: Snapshot) -> Outcome:
        return Outcome(count_apps(source), ())

    def capture(self) -> Capture:
        self.looks += 1
        if self.error:
            raise self.error
        return Capture(
            desktop(*self.apps), tuple(client(10 + number) for number in range(len(self.apps))), {}, {}
        )


class DaemonTest(StoreTest):
    def follow(self, session: FakeSession, instance: str) -> str:
        journal = io.StringIO()
        with (
            mock.patch("time.monotonic", lambda: session.now),
            mock.patch.object(history, "since_boot", lambda: session.now),
            contextlib.redirect_stderr(journal),
            self.assertRaises(HyprlandError),
        ):
            daemon.run(self.store, session, session, session, instance)  # type: ignore[arg-type]
        return journal.getvalue()

    def saved(self) -> dict[str, int]:
        saved = self.store.load(Generation.CURRENT)
        return count_apps(saved) if saved else {}

    def test_saves_what_opens_and_believes_what_closes(self) -> None:
        session = FakeSession(60)
        session.at(5, "foot", "brave")
        session.at(20, "foot")
        self.follow(session, "first")
        self.assertEqual(self.saved(), {"foot": 1})

    def test_a_session_that_closes_everything_at_its_end_keeps_its_windows(self) -> None:
        session = FakeSession(62)
        session.at(5, "foot", "brave", "vscode")
        session.at(58, "foot", "brave")
        session.at(59, "foot")
        session.at(60)
        self.follow(session, "first")
        self.assertEqual(self.saved(), {"foot": 1, "brave": 1, "vscode": 1})

    def test_what_the_user_saved_may_not_shrink_at_once_either(self) -> None:
        session = FakeSession(60)
        session.at(5)
        session.at(21)
        session.changes.insert(1, (1020.0, lambda: self.save_now(session)))
        self.follow(session, "first")
        self.assertEqual(self.saved(), {"foot": 1})

    def save_now(self, session: FakeSession) -> None:
        self.assertTrue(history.save_now(self.store, "first", desktop("foot"), session.now))

    def test_nor_what_the_user_saved_right_after_an_autosave(self) -> None:
        session = FakeSession(50)
        session.at(5, "foot")
        autosave, done = history.autosave, []

        def then_save(*arguments: Any) -> Any:
            saved = autosave(*arguments)
            if session.now > 1005 and not done:
                done.append(history.save_now(self.store, "first", desktop("foot", "brave"), session.now))
            return saved

        with mock.patch.object(history, "autosave", then_save):
            session.end = 1014.0
            self.follow(session, "first")
        self.assertEqual((done, self.saved()), ([True], {"foot": 1, "brave": 1}))

    def test_nor_what_the_user_saved_while_the_daemon_looked(self) -> None:
        session = FakeSession(30)
        session.at(5, "foot")
        capture, done = session.capture, []

        def save_first() -> Capture:
            if session.now > 1020 and not done:
                done.append(history.save_now(self.store, "first", desktop("foot", "brave"), session.now))
            return capture()

        with mock.patch.object(session, "capture", save_first):
            session.end = 1024.0
            self.follow(session, "first")
        self.assertEqual((done, self.saved()), ([True], {"foot": 1, "brave": 1}))

    def test_nor_what_the_user_saved_although_it_was_the_same(self) -> None:
        session = FakeSession(30)
        session.at(1, "foot", "brave")
        self.follow(session, "first")
        session = FakeSession(40)
        session.at(1, "foot")
        both = desktop("foot", "brave")
        session.changes.append(
            (1020.0, lambda: self.assertTrue(history.save_now(self.store, "second", both, session.now)))
        )
        session.end = 1028.0
        self.follow(session, "second")
        self.assertEqual(self.saved(), {"foot": 1, "brave": 1})

    def test_windows_that_were_not_restored_stay_saved(self) -> None:
        session = FakeSession(30)
        session.at(1, "foot", "brave")
        self.follow(session, "first")
        session = FakeSession(200)
        session.at(1, "foot")
        self.follow(session, "second")
        self.assertEqual(self.saved(), {"foot": 1, "brave": 1})

    def test_goes_on_after_trouble_and_reports_it_once(self) -> None:
        session = FakeSession(60)
        session.at(1, error=HyprlandError("no answer"))
        session.at(21, error=UnsteadyError("busy"))
        session.at(31, "foot")
        journal = self.follow(session, "first")
        self.assertEqual(self.saved(), {"foot": 1})
        self.assertEqual(journal.count("no answer"), 1)
        self.assertLess(session.looks, 40)

    def test_survives_a_state_folder_that_fails(self) -> None:
        session = FakeSession(60)
        session.at(1, "foot")
        commit = self.store.commit
        with mock.patch.object(
            self.store, "commit", side_effect=[OSError("disk full"), mock.DEFAULT]
        ) as fake:
            fake.side_effect = [OSError("disk full"), *[True] * 50]
            journal = self.follow(session, "first")
        self.assertIn("disk full", journal)
        self.assertIn("saving again", journal)
        self.assertTrue(commit(desktop("foot")))


class CommandLine(StoreTest):
    def setUp(self) -> None:
        super().setUp()
        self.root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.home = os.path.join(os.path.dirname(self.path), "home")
        config = os.path.join(self.home, ".config/omarchy-reopen-windows")
        os.makedirs(config)
        registry = os.path.join(config, "apps.toml")
        with open(registry, "w") as file:
            os.chmod(registry, 0o600)
            file.write(f'version = 1\n[apps.python]\nadapter = "plain"\nexecutables = ["{sys.executable}"]\n')
            file.write(f'launch = ["{sys.executable}"]\n')

    def run_command(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        program = os.path.join(self.root, "bin/omarchy-reopen-windows")
        # A folder that holds a module of the same name must not be what gets run.
        return subprocess.run(
            [sys.executable, "-I", program, *arguments],
            env={"HOME": self.home, "PATH": "/usr/bin:/bin"},
            cwd=self.home,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_shows_and_changes_what_the_next_login_does(self) -> None:
        for change, expected in (
            (None, "hasn't run yet"),
            ("skip-next", "starts without restoring"),
            ("enable", "Saving and restoring: on"),
            ("disable", "Saving and restoring: off"),
        ):
            with self.subTest(change):
                if change:
                    self.assertEqual(self.run_command(change).returncode, 0)
                status = self.run_command("status")
                self.assertEqual((status.returncode, status.stderr), (0, ""))
                self.assertIn(expected, status.stdout)

    def test_the_next_login_restores_only_when_it_is_on_and_not_skipped(self) -> None:
        with self.store.locked():
            for enabled, skip in ((True, False), (True, True), (False, False)):
                self.store.write_session(Session(enabled=enabled, skip_next=skip))
                with contextlib.redirect_stdout(io.StringIO()) as output, mock.patch.dict(os.environ, {}):
                    os.environ.pop("HYPRLAND_INSTANCE_SIGNATURE", None)
                    cli.show_status(self.paths(), self.store)
                self.assertEqual("starts without" in output.getvalue(), not enabled or skip)

    def paths(self) -> Paths:
        with mock.patch.dict(os.environ, {"HOME": self.home}, clear=True):
            return Paths.from_environment()

    def test_fails_with_a_reason_outside_hyprland(self) -> None:
        for command in ("daemon", "save"):
            done = self.run_command(command)
            self.assertEqual(done.returncode, 1)
            self.assertIn("no Hyprland session", done.stderr)
            self.assertNotIn("Traceback", done.stderr)

    def test_compares_windows_with_the_daemon_and_not_with_the_shell_it_runs_in(self) -> None:
        paths = Paths.from_environment()
        with self.assertRaisesRegex(StoreError, "isn't running"):
            cli.create_visiting_capturer(paths, self.store, "first")
        with self.store.only_daemon(), mock.patch.object(cli, "create_capturer") as create:
            cli.create_visiting_capturer(paths, self.store, "first")
        self.assertEqual(create.call_args.args[-1].pid, os.getpid())
        with self.assertRaisesRegex(StoreError, "isn't running"):
            cli.create_visiting_capturer(paths, self.store, "first")

    def test_reports_every_expected_failure(self) -> None:
        with (
            mock.patch.object(cli, "show_status", side_effect=HyprlandError("no answer")),
            mock.patch.dict(os.environ, {"HOME": self.home}),
            contextlib.redirect_stderr(io.StringIO()) as errors,
        ):
            self.assertEqual(cli.main(["status"]), 1)
        self.assertIn("no answer", errors.getvalue())
