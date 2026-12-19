"""The record of one Hyprland session: whether it was restored, and whether saving is allowed.

Each function returns the next record. Nothing here reads a clock, a file or the desktop, so every
way a session can be cut short is a plain sequence of calls.
"""

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, fields, replace
from enum import StrEnum

from omarchy_reopen_windows.registry import is_app_id
from omarchy_reopen_windows.snapshot import MAX_WINDOWS

VERSION = 1
MAX_FAILURES = 2
INSTANCE = re.compile(r"[A-Za-z0-9_.-]{1,200}")
# Apps get up to 15 s to quit, and then Omarchy's own power unit gives up after 30 s. A session that
# is still here later stays.
FREEZE_SECONDS = 60.0
# An app that was asked to quit may need that long, for example until the user has answered a question.
SLOW_QUIT_SECONDS = 120.0


class SessionError(Exception):
    """The session record is damaged."""


class InstanceError(Exception):
    """Hyprland's instance signature has an unexpected form."""


class Phase(StrEnum):
    RESTORING = "restoring"
    INTERRUPTED = "interrupted"
    """The daemon died during the restore. What is open may be only part of the snapshot."""
    POSTPONED = "postponed"
    """The user left before the restore was over, so nothing failed and the next login retries."""
    SETTLED = "settled"


class Decision(StrEnum):
    RESTORE = "restore"
    ALREADY_CLAIMED = "already claimed"
    NOT_WANTED = "not wanted"
    TOO_MANY_FAILURES = "too many failures"
    RECORD_DAMAGED = "record damaged"


@dataclass(frozen=True, slots=True)
class Session:
    version: int = VERSION
    instance: str = ""
    """Hyprland's instance signature. It differs for every compositor start."""
    phase: Phase = Phase.SETTLED
    failures: int = 0
    """Logins in a row whose restore didn't come to an end."""
    enabled: bool = True
    skip_next: bool = False
    closing: bool = False
    """A shutdown began, and no desktop was saved since."""
    not_before: float = 0.0
    """Desktops read earlier than this aren't saved, in seconds since boot.

    Set by a shutdown and by whatever was saved last: a slow writer may hold an older desktop."""
    quitting_until: float = 0.0
    """Until then, an open window may belong to an app that a shutdown asked to quit and that is slow.

    Such an app has to stay in `expected`, although all its windows are still there."""
    expected: Mapping[str, int] = field(default_factory=dict)
    """How many windows of an app stay in the snapshot although fewer are open.

    Set whenever windows went missing and the user closed none: a restore that brought back less
    than it should or never ended, a shutdown that closed apps and then didn't happen. It ends for
    an app once that many are open again."""

    @classmethod
    def from_document(cls, document: object) -> Session:
        if not isinstance(document, dict) or set(document) != {item.name for item in fields(cls)}:
            raise SessionError("the session record has unknown or missing fields")
        times, expected = (document["not_before"], document["quitting_until"]), document["expected"]
        valid = (
            # In Python, true and 1.0 equal 1, so look at the type as well.
            (type(document["version"]), document["version"]) == (int, VERSION)
            and isinstance(document["instance"], str)
            and (document["instance"] == "" or INSTANCE.fullmatch(document["instance"]))
            and document["phase"] in list(Phase)
            and type(document["failures"]) is int
            and 0 <= document["failures"] <= MAX_FAILURES
            and all(type(document[name]) is bool for name in ("enabled", "skip_next", "closing"))
            and all(type(time) is float and 0 <= time < float("inf") for time in times)
            and isinstance(expected, dict)
            and all(
                is_app_id(app) and type(count) is int and 0 < count <= MAX_WINDOWS
                for app, count in expected.items()
            )
        )
        if not valid:
            raise SessionError("the session record has an invalid value")
        return cls(**{**document, "phase": Phase(document["phase"])})

    def claim(self, instance: str, saved: Mapping[str, int]) -> tuple[Session, Decision]:
        """Take over the desktop session `instance`, and decide once whether to restore into it.

        `saved` is how many windows of each app the snapshot holds.
        """
        if self.instance == instance:
            if self.phase is Phase.RESTORING:
                return replace(self, phase=Phase.INTERRUPTED, expected=saved), Decision.ALREADY_CLAIMED
            return self, Decision.ALREADY_CLAIMED
        unfinished = self.phase in (Phase.RESTORING, Phase.INTERRUPTED)
        failures = self.failures + 1 if unfinished else self.failures
        # Without a restore the snapshot's windows aren't open, and nobody closed them either.
        claimed = Session(instance=instance, enabled=self.enabled, expected=saved)
        if not self.enabled or self.skip_next:
            return claimed, Decision.NOT_WANTED
        if failures >= MAX_FAILURES:
            return claimed, Decision.TOO_MANY_FAILURES
        return replace(claimed, phase=Phase.RESTORING, failures=failures), Decision.RESTORE

    def restored(self, missing: Mapping[str, int]) -> Session:
        """`missing` names the apps that didn't all come back, and how many windows they had."""
        return replace(self, phase=Phase.SETTLED, failures=0, expected=missing)

    def frozen(self, now: float) -> Session:
        """A shutdown begins. A restore that is still running ends here, and isn't a failed one."""
        postponed = self.phase in (Phase.RESTORING, Phase.POSTPONED)
        phase = Phase.POSTPONED if postponed else self.phase
        return replace(self, phase=phase, closing=True, not_before=now + FREEZE_SECONDS)

    def thawed(self, saved: Mapping[str, int]) -> Session:
        """The shutdown didn't happen. Whatever it closed was closed for a reboot that never came."""
        phase = Phase.SETTLED if self.phase is Phase.POSTPONED else self.phase
        return replace(self, phase=phase, closing=False, expected=saved)

    def stayed(self, saved: Mapping[str, int], asked: Collection[str], now: float) -> Session:
        """The user was told that the shutdown stops here. `asked` are the apps that may be quitting."""
        after = self.thawed(saved)
        if self.phase is not Phase.POSTPONED:
            # Nobody has closed any other window yet, so those are still the user's.
            quitting = {app: count for app, count in saved.items() if app in asked}
            after = replace(after, expected={**self.expected, **quitting})
        # What an earlier attempt asked to quit may still be at it.
        until = max(self.quitting_until, now + SLOW_QUIT_SECONDS if asked else 0.0)
        return replace(after, not_before=now, quitting_until=until)

    def seen(self, live: Mapping[str, int], taken_at: float) -> Session:
        """An app with all its windows is the user's again: closing them counts from now on."""
        if taken_at < self.quitting_until:
            return self
        left = {app: count for app, count in self.expected.items() if live.get(app, 0) < count}
        return replace(self, expected=left)

    def may_save(self, instance: str, taken_at: float) -> bool:
        """Whether the desktop of `instance`, as read at `taken_at`, may replace the saved one."""
        mine = self.enabled and self.instance == instance and self.phase is not Phase.RESTORING
        return mine and taken_at >= self.not_before


def check_instance(instance: str) -> None:
    if not INSTANCE.fullmatch(instance):
        raise InstanceError("Hyprland's instance signature has an unexpected form")
