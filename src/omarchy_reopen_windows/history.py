"""The rules for what may replace which saved desktop.

Everything that changes a snapshot goes through here, in one step under the store's lock, so the
daemon, a shutdown and the command line can't undo each other's work.
"""

import time
from collections.abc import Collection, Mapping
from dataclasses import dataclass, replace

from omarchy_reopen_windows.session import Decision, Phase, Session, SessionError, check_instance
from omarchy_reopen_windows.snapshot import EMPTY, Snapshot, carry, count_apps
from omarchy_reopen_windows.store import Generation, Store


def since_boot() -> float:
    """Goes on during a suspend, and starts again at each boot, like Hyprland's instances do."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def claim(store: Store, instance: str) -> tuple[Decision, Snapshot | None]:
    """Decide once for each Hyprland session what to restore, and record that before anything starts.

    Returns the snapshot to restore with Decision.RESTORE, and None with any other decision.
    """
    check_instance(instance)
    with store.locked():
        saved = store.newest() or EMPTY
        before = Session()
        try:
            before = _session(store)
            if not before.instance and before.expected:
                raise SessionError("the session record is missing")
            after, decision = before.claim(instance, count_apps(saved))
            complete = not before.expected
        except SessionError:
            # It may have said that this session was restored already, so don't do that twice. Or that
            # an earlier restore was incomplete.
            complete = False
            after = Session(instance=instance, enabled=before.enabled, expected=count_apps(saved))
            decision = Decision.RECORD_DAMAGED if before.enabled else Decision.NOT_WANTED
        # A snapshot that still carries windows from an earlier one knows only roughly where they were.
        # The one they came from stays until everything in it was open again.
        # Nor does it make way for an older one that stands in for a damaged one: whether that was complete
        # isn't recorded.
        complete = complete and store.has(Generation.CURRENT)
        replaceable = complete or not store.has(Generation.GOOD)
        if decision is not Decision.ALREADY_CLAIMED and saved.windows and replaceable:
            store.keep_as_good()
        if decision is Decision.RESTORE and not saved.windows:
            after = after.restored({})
        if after != before:
            store.write_session(after)
        return decision, saved if after.phase is Phase.RESTORING else None


def finish_restore(store: Store, instance: str, missing: Mapping[str, int]) -> None:
    """`missing` names the apps that didn't all come back, and how many windows they had."""
    with store.locked():
        session = store.read_session()
        # A shutdown that began meanwhile has postponed the restore, and that has to stay.
        if session and session.instance == instance and session.phase is Phase.RESTORING:
            store.write_session(session.restored(missing))


@dataclass(frozen=True, slots=True)
class Saved:
    desktop: Snapshot
    since: float
    """Differs after every save that wrote something, also when that was the same desktop again."""


def read_saved(store: Store) -> Saved:
    session = store.read_session()
    return Saved(store.newest() or EMPTY, session.not_before if session else 0.0)


def autosave(store: Store, instance: str, live: Snapshot, known: Saved, taken_at: float) -> Saved | None:
    """Save the desktop. `taken_at` is what `since_boot` said before anything of it was read.

    `known` is what `live` was compared with. When someone else saved since, nobody has yet asked
    whether `live` may replace that, so this refuses.

    Only for the one that holds `store.only_daemon`. Others save too, but they always leave behind
    from when on a desktop is new enough, so whatever this one read before that is refused.

    Returns what is saved now. None when it refused, also because a restore or a shutdown is under way
    or saving is off.
    """
    with store.locked():
        session = store.read_session()
        if not session or not session.may_save(instance, taken_at) or read_saved(store) != known:
            return None
        saved = known.desktop
        thawed = session.thawed(count_apps(saved)) if session.closing else session
        seen = thawed.seen(count_apps(live), taken_at)
        new = carry(live, saved, seen.expected)
        # A look that changes nothing isn't worth a write. When someone with an older desktop saves after
        # it, the next look corrects that.
        changed = seen != session or new != saved
        if changed:
            # Cut short after this step, no older desktop can be saved. Cut short after the next one, the
            # record still says what was missing before, so the next login keeps the good snapshot.
            store.write_session(replace(thawed, not_before=taken_at))
        store.commit(new)
        if seen != thawed:
            store.write_session(replace(seen, not_before=taken_at))
        return Saved(new, taken_at) if changed else known


def save_now(store: Store, instance: str, live: Snapshot, taken_at: float) -> bool:
    """Save what the user explicitly asked to save: exactly this desktop, whatever was kept before."""
    with store.locked():
        session = store.read_session()
        if not session or not session.may_save(instance, taken_at):
            return False
        # In the same order as in `autosave`, for the same reasons.
        session = replace(session, not_before=taken_at)
        store.write_session(session)
        store.commit(live)
        store.write_session(replace(session, phase=Phase.SETTLED, closing=False, expected={}))
        return True


def freeze(store: Store, instance: str) -> bool:
    """A shutdown begins: from here on only `checkpoint` saves. False when there is nothing to save."""
    with store.locked():
        session = store.read_session()
        if not session or session.instance != instance or not session.enabled:
            return False
        if session.closing:
            # An earlier shutdown didn't happen, and may have closed some windows already.
            session = session.thawed(count_apps(store.newest() or EMPTY))
        store.write_session(session.frozen(since_boot()))
        return True


def checkpoint(store: Store, instance: str, live: Snapshot, taken_at: float) -> None:
    """Save the desktop that a shutdown is about to close. Only between `freeze` and `stay`."""
    with store.locked():
        session = store.read_session()
        if not session or session.instance != instance or not session.closing:
            return
        # A restore that isn't over has opened only some of the windows, so its source has to stay.
        if session.phase is not Phase.POSTPONED:
            seen = session.seen(count_apps(live), taken_at)
            # In this order for the same reason as in `autosave`.
            store.commit(carry(live, store.newest() or EMPTY, seen.expected))
            store.write_session(seen)


def stay(store: Store, instance: str, asked: Collection[str]) -> None:
    """The shutdown was called off. Apps that were `asked` to quit stay saved until they are open again."""
    with store.locked():
        session = store.read_session()
        if session and session.instance == instance and session.closing:
            saved = count_apps(store.newest() or EMPTY)
            store.write_session(session.stayed(saved, asked, since_boot()))


def set_skip_next(store: Store, skip: bool) -> None:
    with store.locked():
        store.write_session(replace(_session(store), skip_next=skip))


def set_enabled(store: Store, enabled: bool) -> None:
    with store.locked():
        store.write_session(replace(_session(store), enabled=enabled))


def _session(store: Store) -> Session:
    """The record, or a first one. Then nobody knows whether the windows in a snapshot came back."""
    return store.read_session() or Session(expected=count_apps(store.newest() or EMPTY))
