import contextlib
import os
from unittest import mock

from omarchy_reopen_windows import history
from omarchy_reopen_windows.session import FREEZE_SECONDS, Decision, InstanceError, Phase, Session
from omarchy_reopen_windows.snapshot import EMPTY, Snapshot, count_apps
from omarchy_reopen_windows.store import Generation
from tests.desktop import desktop
from tests.test_store import StoreTest

SAVED = desktop("foot", "foot", "brave", "vscode")
PART = desktop("foot")


class HistoryTest(StoreTest):
    def setUp(self) -> None:
        super().setUp()
        self.assertEqual(self.claim("first"), Decision.RESTORE)
        self.save("first", SAVED)

    def claim(self, instance: str) -> Decision:
        self.decision, self.source = history.claim(self.store, instance)
        return self.decision

    def save(self, instance: str, live: Snapshot, now: float = 0.0) -> bool:
        known = history.read_saved(self.store)
        return history.autosave(self.store, instance, live, known, now) is not None

    def session(self) -> Session:
        session = self.store.read_session()
        assert session is not None
        return session

    def freeze(self, now: float) -> None:
        with self.store.locked():
            self.store.write_session(self.session().frozen(now))

    def saved_apps(self, generation: Generation = Generation.CURRENT) -> dict[str, int]:
        saved = self.store.load(generation)
        assert saved is not None
        return count_apps(saved)

    def assert_kept(self) -> None:
        """Nothing of SAVED is lost, whatever else there is."""
        for app, count in count_apps(SAVED).items():
            self.assertGreaterEqual(self.saved_apps().get(app, 0), count, app)


class Login(HistoryTest):
    def test_restores_once_for_each_session(self) -> None:
        self.assertEqual(self.claim("second"), Decision.RESTORE)
        self.assertEqual(self.source, SAVED)
        history.finish_restore(self.store, "second", {})
        self.assertEqual(self.claim("second"), Decision.ALREADY_CLAIMED)
        self.assertIsNone(self.source)

    def test_saves_nothing_before_the_restore_is_over(self) -> None:
        self.assertFalse(self.save("second", PART))
        self.claim("second")
        self.assertFalse(self.save("second", PART))
        self.assertEqual(self.store.load(Generation.CURRENT), SAVED)
        history.finish_restore(self.store, "second", {})
        self.assertTrue(self.save("second", PART))
        self.assertEqual(self.store.load(Generation.CURRENT), PART)
        self.assertEqual(self.store.load(Generation.GOOD), SAVED)

    def test_an_older_session_cannot_save_over_a_newer_one(self) -> None:
        self.claim("second")
        history.finish_restore(self.store, "second", {})
        self.assertFalse(self.save("first", PART))

    def test_what_a_restore_missed_is_restored_at_the_next_login(self) -> None:
        self.claim("second")
        history.finish_restore(self.store, "second", {"foot": 2, "vscode": 1})
        for _ in range(3):
            self.save("second", desktop("foot", "brave", "t3code"))
        self.claim("third")
        assert self.source is not None
        self.assertEqual(self.store.load(Generation.GOOD), SAVED)
        self.assertEqual(count_apps(self.source), {"foot": 2, "brave": 1, "t3code": 1, "vscode": 1})
        history.finish_restore(self.store, "third", {})
        self.save("third", self.source)
        complete = self.store.load(Generation.CURRENT)
        self.claim("fourth")
        self.assert_kept()
        self.assertEqual(self.store.load(Generation.GOOD), complete)

    def test_a_missed_app_is_the_users_again_once_it_is_open(self) -> None:
        self.claim("second")
        history.finish_restore(self.store, "second", {"vscode": 1})
        self.save("second", desktop("vscode"))
        self.save("second", desktop("brave"))
        self.assertEqual(self.saved_apps(), {"brave": 1})

    def test_skips_one_restore_on_request(self) -> None:
        history.set_skip_next(self.store, True)
        self.assertEqual(self.claim("second"), Decision.NOT_WANTED)
        self.save("second", EMPTY)
        self.assert_kept()
        self.assertEqual(self.claim("third"), Decision.RESTORE)

    def test_stays_off_while_disabled(self) -> None:
        history.set_enabled(self.store, False)
        self.assertEqual(self.claim("second"), Decision.NOT_WANTED)
        self.assertFalse(self.save("second", EMPTY))
        self.assertEqual(self.claim("third"), Decision.NOT_WANTED)

    def test_a_damaged_record_neither_restores_nor_loses_anything(self) -> None:
        with open(self.file("session.json"), "w") as file:
            file.write("{")
        self.assertEqual(self.claim("second"), Decision.RECORD_DAMAGED)
        for live in (EMPTY, PART, desktop("t3code"), EMPTY):
            self.save("second", live)
        self.assert_kept()
        self.assertEqual(self.store.load(Generation.GOOD), SAVED)
        self.assertEqual(self.claim("second"), Decision.ALREADY_CLAIMED)

    def test_a_missing_record_is_no_proof_that_everything_came_back(self) -> None:
        self.claim("second")
        history.finish_restore(self.store, "second", {"foot": 1})
        self.save("second", desktop("foot", "t3code"))
        os.unlink(self.file("session.json"))
        self.assertEqual(self.claim("third"), Decision.RECORD_DAMAGED)
        self.assertEqual(self.store.load(Generation.GOOD), SAVED)

    def test_nor_is_one_that_holds_only_settings(self) -> None:
        self.claim("second")
        history.finish_restore(self.store, "second", {"foot": 1})
        self.save("second", desktop("foot", "t3code"))
        for change in (history.set_skip_next, history.set_enabled):
            with self.subTest(change.__name__):
                os.unlink(self.file("session.json"))
                change(self.store, True)
                self.claim("third")
                self.assertEqual(self.store.load(Generation.GOOD), SAVED)

    def test_switching_it_off_outlasts_a_missing_record(self) -> None:
        os.unlink(self.file("session.json"))
        history.set_enabled(self.store, False)
        self.assertEqual(self.claim("second"), Decision.NOT_WANTED)
        self.assertFalse(self.save("second", EMPTY))
        self.assertEqual(self.claim("third"), Decision.NOT_WANTED)

    def test_a_window_that_came_back_is_safe_from_a_slow_writer(self) -> None:
        self.claim("second")
        history.finish_restore(self.store, "second", {"vscode": 1})
        self.save("second", SAVED, 20.0)
        self.assertFalse(self.save("second", PART, 10.0))

    def test_an_explicit_save_that_was_cut_short_is_not_undone(self) -> None:
        with (
            mock.patch.object(self.store, "commit", side_effect=OSError("power cut")),
            contextlib.suppress(OSError),
        ):
            history.save_now(self.store, "first", PART, 20.0)
        self.assertFalse(self.save("first", EMPTY, 10.0))

    def test_neither_does_an_older_snapshot_that_stands_in_for_a_damaged_one(self) -> None:
        self.claim("second")
        history.finish_restore(self.store, "second", {"vscode": 1})
        self.assertTrue(self.save("second", desktop("foot", "foot", "brave")))
        self.assertTrue(self.save("second", desktop("foot", "foot", "brave", "vscode", "foot")))
        self.assertEqual(self.session().expected, {})
        os.truncate(self.file("current.json"), 10)
        self.assertEqual(self.claim("third"), Decision.RESTORE)
        self.assertEqual(self.store.load(Generation.GOOD), SAVED)

    def test_no_save_that_was_cut_short_costs_the_good_snapshot(self) -> None:
        self.claim("second")
        history.finish_restore(self.store, "second", {"vscode": 1})
        self.save("second", desktop("foot", "t3code"))
        for save in (
            lambda: history.save_now(self.store, "second", PART, 20.0),
            lambda: self.save("second", desktop("foot", "vscode"), 20.0),
        ):
            with (
                mock.patch.object(self.store, "commit", side_effect=OSError("power cut")),
                contextlib.suppress(OSError),
            ):
                save()
            self.assertEqual(self.session().expected, {"vscode": 1})
        self.claim("third")
        self.assertEqual(self.store.load(Generation.GOOD), SAVED)

    def test_a_slow_writer_cannot_undo_a_newer_save(self) -> None:
        self.assertTrue(history.save_now(self.store, "first", SAVED, 20.0))
        self.assertFalse(self.save("first", EMPTY, 10.0))
        self.assertTrue(self.save("first", PART, 30.0))
        self.assertFalse(history.save_now(self.store, "first", EMPTY, 25.0))

    def test_an_explicit_save_is_taken_as_it_is(self) -> None:
        self.claim("second")
        history.finish_restore(self.store, "second", {"vscode": 1})
        self.assertTrue(history.save_now(self.store, "second", PART, 0.0))
        self.save("second", PART)
        self.assertEqual(self.store.load(Generation.CURRENT), PART)

    def test_an_odd_instance_changes_nothing(self) -> None:
        history.set_enabled(self.store, False)
        before = self.session()
        with self.assertRaises(InstanceError):
            self.claim("../x")
        self.assertEqual(self.session(), before)


class Crash(HistoryTest):
    def test_a_daemon_that_died_while_restoring_does_not_restore_again(self) -> None:
        self.claim("second")
        self.assertEqual(self.claim("second"), Decision.ALREADY_CLAIMED)
        self.assertIs(self.session().phase, Phase.INTERRUPTED)
        self.save("second", PART)
        self.assert_kept()

    def test_gives_up_after_two_logins_that_never_finished(self) -> None:
        self.assertEqual(self.claim("second"), Decision.RESTORE)
        self.assertEqual(self.claim("third"), Decision.RESTORE)
        self.assertEqual(self.claim("fourth"), Decision.TOO_MANY_FAILURES)
        self.assertIsNone(self.source)
        self.save("fourth", EMPTY)
        self.assert_kept()
        self.assertEqual(self.claim("fifth"), Decision.RESTORE)

    def test_a_finished_login_resets_the_count(self) -> None:
        self.claim("second")
        self.claim("third")
        history.finish_restore(self.store, "third", {})
        self.assertEqual(self.claim("fourth"), Decision.RESTORE)
        self.assertEqual(self.claim("fifth"), Decision.RESTORE)


class Shutdown(HistoryTest):
    later = 100.0 + FREEZE_SECONDS

    def test_the_emptying_desktop_is_not_saved(self) -> None:
        self.freeze(100.0)
        self.assertFalse(self.save("first", EMPTY, now=101.0))
        self.assertEqual(self.store.load(Generation.CURRENT), SAVED)

    def test_a_desktop_read_before_or_during_the_shutdown_never_ends_the_freeze(self) -> None:
        self.freeze(100.0)
        before = self.session()
        for taken_at in (99.0, 101.0, self.later - 1):
            self.assertFalse(self.save("first", SAVED, taken_at))
        self.assertEqual(self.session(), before)

    def test_a_late_writer_cannot_save_the_emptied_desktop_either(self) -> None:
        self.freeze(100.0)
        self.assertTrue(self.save("first", SAVED, self.later))
        self.assertFalse(self.save("first", EMPTY, 110.0))
        self.assertEqual(self.saved_apps(), count_apps(SAVED))

    def test_a_desktop_that_outlives_its_shutdown_keeps_what_was_closed(self) -> None:
        self.freeze(100.0)
        self.assertTrue(self.save("first", desktop("foot"), self.later))
        self.assertEqual(self.saved_apps(), count_apps(SAVED))
        self.save("first", desktop("brave", "t3code"), self.later)
        self.assertEqual(self.saved_apps(), {"brave": 1, "t3code": 1, "foot": 2, "vscode": 1})
        self.save("first", desktop("t3code"), self.later)
        self.assertEqual(self.saved_apps(), {"t3code": 1, "foot": 2, "vscode": 1})

    def test_a_shutdown_during_the_restore_retries_it_without_counting_a_failure(self) -> None:
        self.claim("second")
        self.freeze(100.0)
        history.finish_restore(self.store, "second", {"brave": 1})
        self.assertFalse(self.save("second", PART, now=101.0))
        self.assertEqual(self.claim("third"), Decision.RESTORE)
        self.assertEqual((self.source, self.session().failures), (SAVED, 0))

    def test_saving_goes_on_when_such_a_shutdown_did_not_happen(self) -> None:
        self.claim("second")
        self.freeze(100.0)
        self.assertTrue(self.save("second", desktop("t3code"), self.later))
        self.assert_kept()
        self.assertIn("t3code", self.saved_apps())


class FirstRun(StoreTest):
    def test_has_nothing_to_restore_and_starts_saving(self) -> None:
        self.assertEqual(history.claim(self.store, "first"), (Decision.RESTORE, None))
        self.assertTrue(history.autosave(self.store, "first", PART, history.read_saved(self.store), 0.0))

    def test_survives_a_snapshot_it_cannot_read(self) -> None:
        with open(os.path.join(self.path, "current.json"), "w") as file:
            file.write("{}")
        self.assertEqual(history.claim(self.store, "first"), (Decision.RESTORE, None))
