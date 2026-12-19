"""What happens between "reboot" and Omarchy closing the windows.

`leave` decides whether the shutdown goes on. It may say no only after the user was told why and how
to go on anyway. Anything unexpected ends this process with another exit code, and then it goes on.
"""

import contextlib
import os
import subprocess
import sys
import time

from omarchy_reopen_windows import history
from omarchy_reopen_windows.capture import UNREADABLE, Capture, Capturer
from omarchy_reopen_windows.files import UntrustedFileError
from omarchy_reopen_windows.identity import Identifier, UnverifiedError
from omarchy_reopen_windows.proc import ProcessUnreadableError
from omarchy_reopen_windows.registry import Quit, RegistryError
from omarchy_reopen_windows.session import SessionError
from omarchy_reopen_windows.snapshot import SnapshotError
from omarchy_reopen_windows.store import Store, StoreError

# The shim knows this number too. It is none that Python, bash or `timeout` end with by themselves.
CANCELLED = 75
CAPTURE_SECONDS = 5.0
QUIT_SECONDS = 15.0
# The user knows already that something is in the way.
QUIT_SECONDS_NOW = 3.0
SHIM = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "shell/shim/omarchy-system"
)
# What was stopped, and the button that does it anyway.
WORDS = {
    "logout": ("Logout", "Log out anyway"),
    "reboot": ("Reboot", "Reboot anyway"),
    "firmware": ("Reboot", "Reboot anyway"),
    "shutdown": ("Shutdown", "Shut down anyway"),
}
NOT_SAVED = "The open windows couldn't be saved."


class ObstacleError(Exception):
    """Something the user should know before the windows close."""


def leave(store: Store, capturer: Capturer, instance: str, action: str, *, now: bool) -> bool:
    """Save the desktop and let apps quit. False when the user was told that it stops here."""
    asked: set[str] = set()
    try:
        if not history.freeze(store, instance):
            return True
        taken_at = history.since_boot()
        captured = capturer.capture_soon(CAPTURE_SECONDS)
        history.checkpoint(store, instance, captured.snapshot, taken_at)
        quit_apps(capturer.create_identifier(), captured, asked, QUIT_SECONDS_NOW if now else QUIT_SECONDS)
    except UNREADABLE:
        reason = "The open windows couldn't be read."
    except RegistryError, UntrustedFileError:
        reason = "The file apps.toml has a mistake in it."
    except SessionError, SnapshotError, StoreError, OSError:
        reason = NOT_SAVED
    except ObstacleError as error:
        reason = str(error)
    else:
        return True
    if now:
        return goes_on(action, reason, now=True)
    # First, because the button that goes on anyway works as soon as the user is told. The shutdown that it
    # starts must not be called off from here.
    with contextlib.suppress(SessionError, SnapshotError, StoreError, OSError):
        history.stay(store, instance, asked)
    if not goes_on(action, reason, now=False):
        return False
    with contextlib.suppress(SessionError, SnapshotError, StoreError, OSError):
        history.freeze(store, instance)
    return True


def goes_on(action: str, reason: str, *, now: bool) -> bool:
    """Whether the shutdown goes on although something is in the way: it stops only for who knows why."""
    print(f"{action}: {reason}", file=sys.stderr)
    return now or not tell(action, reason)


def quit_apps(identifier: Identifier, captured: Capture, asked: set[str], seconds: float) -> None:
    """Ask apps that reopen their own windows to quit as a whole, while all of these are still open.

    `asked` gets the ID of each app that was asked, also when this raises.
    """
    deadline = time.monotonic() + seconds
    with contextlib.ExitStack() as pins:
        leaving = []
        for pid, started in captured.processes.items():
            # What can't be verified any more is left to Omarchy, which closes its windows.
            with contextlib.suppress(UnverifiedError, ProcessUnreadableError, ProcessLookupError):
                verified = pins.enter_context(identifier.verified(pid))
                # Another process can have the PID by now.
                if verified.process.start_time == started and verified.app.quit is Quit.SIGTERM:
                    # A browser takes its web apps along, and those are apps of their own here.
                    asked.update(
                        window.app
                        for window, client in zip(captured.snapshot.windows, captured.clients, strict=True)
                        if client.pid == pid
                    )
                    verified.pin.terminate()
                    leaving.append(verified)
        waiting = [app for app in leaving if not app.pin.wait(deadline - time.monotonic())]
    if waiting:
        names = " and ".join(sorted({verified.app.id for verified in waiting}))
        raise ObstacleError(f"Still open: {names}. It may be waiting for an answer from you.")


def tell(action: str, reason: str) -> bool:
    """Whether the notification was delivered."""
    what, anyway = WORDS[action]
    command = ["omarchy-notification-send", "-u", "critical", f"{what} stopped", reason]
    # A click anywhere on the notification runs the first one.
    command += ["--action", "Keep working", "true", "--action", anyway, SHIM, action, "--leave-now"]
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, timeout=5, check=False)
    except OSError, subprocess.SubprocessError:
        return False
    return done.returncode == 0
