"""Follows one Hyprland session: restores once, then saves until the session ends."""

import os
import sys
import time

from omarchy_reopen_windows import history
from omarchy_reopen_windows.capture import Capturer, UnsteadyError
from omarchy_reopen_windows.files import UntrustedFileError
from omarchy_reopen_windows.hypr import Events, HyprlandError
from omarchy_reopen_windows.proc import ProcessHiddenError, ProcessUnreadableError
from omarchy_reopen_windows.registry import RegistryError
from omarchy_reopen_windows.schedule import Schedule, ShrinkGuard
from omarchy_reopen_windows.session import Decision, SessionError
from omarchy_reopen_windows.snapshot import SnapshotError, count_apps
from omarchy_reopen_windows.store import Store, StoreError

# After a reading that failed. Soon enough to catch up, too late to spin.
RETRY = 2.0


def log(message: str) -> None:
    """The journal is no private place: counts and reasons only."""
    print(message, file=sys.stderr, flush=True)


def run(store: Store, capturer: Capturer, events: Events, instance: str) -> None:
    """Returns only by an error, normally HyprlandError when the session ends."""
    with store.only_daemon():
        decision, source = history.claim(store, instance)
        log(f"restore: {decision}")
        if decision is Decision.RESTORE and source is not None:
            # Restoring isn't part of omarchy-reopen-windows yet, so all of it is missing.
            history.finish_restore(store, instance, count_apps(source))
        save_until_the_end(store, capturer, events, instance)


def save_until_the_end(store: Store, capturer: Capturer, events: Events, instance: str) -> None:
    watched = Watched(store, capturer, instance)
    schedule = Schedule(time.monotonic())
    trouble = ""
    while True:
        # Hyprland is asked only after this returns, so a session that ended is noticed here first.
        if events.wait(schedule.wait(time.monotonic())):
            schedule.changed(time.monotonic())
            continue
        schedule.looked(time.monotonic())
        problem = ""
        try:
            watched.look(schedule)
        except UnsteadyError:
            schedule.look_again_at(time.monotonic() + RETRY)
        except (
            HyprlandError,
            ProcessHiddenError,
            ProcessUnreadableError,
            RegistryError,
            SnapshotError,
            SessionError,
            StoreError,
            UntrustedFileError,
            OSError,
        ) as error:
            problem = f"not saved: {error}"
            schedule.look_again_at(time.monotonic() + RETRY)
        if problem != trouble:
            log(problem or "saving again")
            trouble = problem


class Watched:
    """The desktop of one session, and what of it was saved last."""

    def __init__(self, store: Store, capturer: Capturer, instance: str) -> None:
        self._store = store
        self._capturer = capturer
        self._instance = instance
        self._saved = history.read_saved(store)
        self._guard = ShrinkGuard(len(self._saved.desktop.windows))

    def look(self, schedule: Schedule) -> None:
        saved = history.read_saved(self._store)
        if saved != self._saved:
            # Someone else saved, so that is what must not shrink now.
            self._saved, self._guard = saved, ShrinkGuard(len(saved.desktop.windows))
        taken_at = history.since_boot()
        captured = self._capturer.capture()
        windows = [client.id for client in captured.clients]
        if not self._guard.may_save(windows, time.monotonic()):
            schedule.look_again_at(self._guard.waits_until())
        elif done := history.autosave(self._store, self._instance, captured.snapshot, self._saved, taken_at):
            self._guard.saved(windows)
            self._saved = done


def current_instance() -> str:
    instance = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
    if not instance:
        # systemd starts the daemon again, by then with the environment of the finished login.
        raise HyprlandError("this is no Hyprland session, or its environment isn't ready yet")
    return instance
