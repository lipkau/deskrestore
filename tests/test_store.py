import contextlib
import json
import multiprocessing
import os
import stat
import tempfile
import unittest
from dataclasses import asdict, replace
from typing import Any
from unittest import mock

from omarchy_reopen_windows.session import Session, SessionError
from omarchy_reopen_windows.snapshot import SnapshotError, Terminal
from omarchy_reopen_windows.store import Generation, Store, StoreError
from tests.desktop import FULL, desktop, window

OLD, NEW, GOOD = desktop("foot"), desktop("foot", "brave"), FULL


class StoreTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "state")
        self.store = self.open()

    def open(self) -> Store:
        store = Store(self.path)
        self.addCleanup(store.close)
        return store

    def file(self, name: str) -> str:
        return os.path.join(self.path, name)


class Generations(StoreTest):
    def test_commit_keeps_the_previous_snapshot(self) -> None:
        with self.store.locked():
            self.assertTrue(self.store.commit(OLD))
            self.assertTrue(self.store.commit(NEW))
            self.assertFalse(self.store.commit(NEW))
        self.assertEqual(self.store.load(Generation.CURRENT), NEW)
        self.assertEqual(self.store.load(Generation.PREVIOUS), OLD)

    def test_the_good_snapshot_outlives_later_ones(self) -> None:
        with self.store.locked():
            self.store.commit(GOOD)
            self.store.keep_as_good()
            self.store.commit(OLD)
            self.store.commit(NEW)
        self.assertEqual(self.store.load(Generation.GOOD), GOOD)

    def test_a_snapshot_that_can_be_read_can_still_be_read_once_it_was_copied(self) -> None:
        folders = tuple(window("foot", terminal=Terminal(f"/{i}" + "é" * 2000, None)) for i in range(100))
        big = replace(desktop(), windows=folders)
        with open(self.file("current.json"), "w") as file:
            json.dump({"version": 1, **asdict(big)}, file, ensure_ascii=False)
        with self.store.locked():
            self.store.keep_as_good()
            self.store.commit(NEW)
        for generation in (Generation.GOOD, Generation.PREVIOUS):
            self.assertEqual(self.store.load(generation), big)

    def test_never_follows_a_link_into_the_folder_of_another_app(self) -> None:
        os.symlink(self.path, self.path + ".link")
        with self.assertRaises(OSError):
            Store(self.path + ".link")

    def test_a_damaged_snapshot_falls_back_and_pushes_nothing_out(self) -> None:
        with self.store.locked():
            self.store.commit(OLD)
            self.store.commit(NEW)
        with open(self.file("current.json"), "w") as file:
            file.write('{"version": 1')
        with self.assertRaises(SnapshotError):
            self.store.load(Generation.CURRENT)
        self.assertEqual(self.store.newest(), OLD)
        with self.store.locked():
            self.store.commit(GOOD)
        self.assertEqual(self.store.load(Generation.PREVIOUS), OLD)

    def test_damage_to_one_file_leaves_the_others_alone(self) -> None:
        with self.store.locked():
            self.store.commit(GOOD)
            self.store.keep_as_good()
            self.store.commit(NEW)
        for name in ("current.json", "previous.json"):
            os.truncate(self.file(name), 10)
        self.assertEqual(self.store.newest(), GOOD)

    def test_files_are_private_even_in_a_folder_that_was_not(self) -> None:
        os.chmod(self.path, 0o755)
        store = self.open()
        with store.locked():
            store.commit(OLD)
            store.write_session(Session())
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o700)
        for name in os.listdir(self.path):
            self.assertEqual(stat.S_IMODE(os.stat(self.file(name)).st_mode), 0o600, name)


class PowerCutError(Exception):
    """The power goes out."""


class InterruptedWrites(StoreTest):
    def cut_at(self, step: int) -> contextlib.ExitStack[None]:
        """Let `step` changes to the disk through and stop at the next one."""
        done = 0
        stack = contextlib.ExitStack()
        for name in ("fsync", "replace"):
            real = getattr(os, name)

            def interrupted(*args: Any, _real: Any = real, **kwargs: Any) -> Any:
                nonlocal done
                if done == step:
                    raise PowerCutError
                done += 1
                return _real(*args, **kwargs)

            stack.enter_context(mock.patch.object(os, name, interrupted))
        return stack

    def test_every_step_leaves_a_usable_snapshot(self) -> None:
        with self.store.locked():
            self.store.commit(GOOD)
            self.store.keep_as_good()
            self.store.commit(OLD)
        for step in range(50):
            with self.subTest(step=step):
                with self.cut_at(step), self.store.locked():
                    try:
                        self.store.commit(NEW)
                        finished = True
                    except PowerCutError:
                        finished = False
                store = self.open()
                self.assertIn(store.load(Generation.CURRENT), (OLD, NEW))
                self.assertEqual(store.load(Generation.GOOD), GOOD)
                with store.locked():
                    self.assertFalse([name for name in os.listdir(self.path) if name.startswith(".new-")])
                if finished:
                    self.assertGreater(step, 4)
                    return
                with store.locked():
                    store.commit(OLD)
        self.fail("the commit never finished")


def hold_lock(path: str, held: Any, release: Any) -> None:
    with Store(path).locked():
        held.set()
        release.wait(30)


class Lock(StoreTest):
    def test_gives_up_when_another_process_keeps_the_lock(self) -> None:
        context = multiprocessing.get_context("spawn")
        held, release = context.Event(), context.Event()
        process = context.Process(target=hold_lock, args=(self.path, held, release))
        process.start()
        try:
            self.assertTrue(held.wait(30))
            with self.assertRaises(StoreError), self.store.locked(timeout=0.1):
                pass
        finally:
            release.set()
            process.join()
        with self.store.locked(timeout=0.1):
            pass

    def test_only_one_daemon_runs_at_a_time(self) -> None:
        self.assertIsNone(self.store.daemon())
        with Store(self.path).only_daemon():
            self.assertEqual(self.store.daemon(), os.getpid())
            with self.assertRaisesRegex(StoreError, "running already"), self.store.only_daemon():
                pass
            with self.store.locked():
                self.store.commit(OLD)
        self.assertIsNone(self.store.daemon())
        with self.store.only_daemon():
            pass


class SessionRecord(StoreTest):
    def test_reads_what_it_wrote(self) -> None:
        self.assertIsNone(self.store.read_session())
        session = Session(instance="abc_1", failures=1, not_before=12.5, expected={"brave": 2})
        self.store.write_session(session)
        self.assertEqual(self.store.read_session(), session)

    def test_reports_a_damaged_record(self) -> None:
        valid = json.dumps(asdict(Session()))
        damaged = ["", "[]", '{"version": 1}']
        damaged += [
            valid.replace('"version": 1', f'"version": {version}') for version in ("2", "true", "1.0")
        ]
        damaged += [valid.replace("{}", text) for text in ('{"brave": 0}', '{"../x": 1}', '{"brave": true}')]
        for text in damaged:
            with open(self.file("session.json"), "w") as file:
                file.write(text)
            with self.subTest(text), self.assertRaises(SessionError):
                self.store.read_session()
