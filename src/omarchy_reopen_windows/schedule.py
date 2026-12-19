"""When to look at the desktop, and when to believe that windows are gone."""

from collections.abc import Collection

DEBOUNCE = 0.75
# A desktop that never comes to rest still gets looked at.
LONGEST_DEBOUNCE = 5.0
RECONCILE = 15.0
FEWER_WINDOWS = 10.0
NO_WINDOWS = 60.0


class Schedule:
    """All times come from the caller, in seconds on any clock that only moves forward."""

    def __init__(self, now: float) -> None:
        self._due = now
        self._first_change: float | None = None

    def changed(self, now: float) -> None:
        if self._first_change is None:
            self._first_change = now
        self._due = min(now + DEBOUNCE, self._first_change + LONGEST_DEBOUNCE)

    def looked(self, now: float) -> None:
        self._first_change = None
        self._due = now + RECONCILE

    def look_again_at(self, time: float) -> None:
        self._due = min(self._due, time)

    def wait(self, now: float) -> float:
        return max(0.0, self._due - now)


class ShrinkGuard:
    """Holds back a snapshot with windows missing until they have been missing for a while.

    Omarchy closes every window right before it ends the session. Not every way to end a session
    tells omarchy-reopen-windows first, and the desktop it leaves behind must not be what the next login gets.
    """

    def __init__(self, saved_count: int) -> None:
        """`saved_count` is how many windows the last snapshot holds, which can't tell which ones."""
        self._saved_count: int | None = saved_count
        self._saved: frozenset[str] = frozenset()
        self._waiting: frozenset[str] | None = None
        self._since = 0.0

    def may_save(self, windows: Collection[str], now: float) -> bool:
        live = frozenset(windows)
        fewer = bool(self._saved - live) or len(live) < (self._saved_count or 0)
        if not fewer:
            self._waiting = None
            return True
        # Every further window that goes starts the wait again: this may be a shutdown.
        if self._waiting is None or self._waiting - live:
            self._since = now
        self._waiting = live
        return now >= self.waits_until()

    def waits_until(self) -> float:
        """When to look again. Only meaningful after `may_save` said no."""
        return self._since + (FEWER_WINDOWS if self._waiting else NO_WINDOWS)

    def saved(self, windows: Collection[str]) -> None:
        self._saved_count = None
        self._saved = frozenset(windows)
        self._waiting = None
