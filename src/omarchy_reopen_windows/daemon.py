"""Follows one Hyprland session: restores once, then saves until the session ends."""

import os
import sys
import time
from collections.abc import Sequence

from omarchy_reopen_windows import history
from omarchy_reopen_windows.capture import Capturer, UnsteadyError
from omarchy_reopen_windows.files import UntrustedFileError
from omarchy_reopen_windows.hypr import Events, HyprlandError
from omarchy_reopen_windows.notify import send
from omarchy_reopen_windows.proc import ProcessHiddenError, ProcessUnreadableError
from omarchy_reopen_windows.registry import RegistryError
from omarchy_reopen_windows.restore import Restorer
from omarchy_reopen_windows.schedule import Schedule, ShrinkGuard
from omarchy_reopen_windows.session import Decision, SessionError
from omarchy_reopen_windows.snapshot import EMPTY, SnapshotError
from omarchy_reopen_windows.store import Store, StoreError

TELL_ATTEMPTS, TELL_PAUSE = 5, 2.0
REMARKS = {
    Decision.TOO_MANY_FAILURES: "The last two logins ended before all windows were back, so this one "
    "starts without them.",
    Decision.RECORD_DAMAGED: "The record of the last session is damaged, so nothing was reopened. The "
    "windows stay saved.",
}
# After a reading that failed. Soon enough to catch up, too late to spin.
RETRY = 2.0


def log(message: str) -> None:
    """The journal is no private place: counts and reasons only."""
    print(message, file=sys.stderr, flush=True)


def run(store: Store, capturer: Capturer, restorer: Restorer, events: Events, instance: str) -> None:
    """Returns only by an error, normally HyprlandError when the session ends."""
    with store.only_daemon():
        # Before the claim: a desktop that doesn't come up isn't a restore that failed.
        restorer.wait_for_desktop([monitor.name for monitor in (store.newest() or EMPTY).monitors])
        decision, source = history.claim(store, instance)
        log(f"restore: {decision}")
        remarks: tuple[str, ...] = ()
        if decision in REMARKS:
            remarks = (REMARKS[decision],)
        elif source is not None and source.windows:
            outcome = restorer.run(source)
            history.finish_restore(store, instance, outcome.missing)
            remarks = outcome.remarks
            # Which apps they are is for the notification only.
            log(f"restore: {len(outcome.missing)} apps didn't come back, {len(remarks)} remarks")
        if remarks:
            tell(remarks)
        save_until_the_end(store, capturer, events, instance)


def tell(remarks: Sequence[str]) -> None:
    for _ in range(TELL_ATTEMPTS):
        # At login, the part of Omarchy that shows them may still be starting.
        if send("Windows reopened", " ".join(remarks)):
            return
        time.sleep(TELL_PAUSE)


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
