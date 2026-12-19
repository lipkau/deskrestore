"""The state folder: three generations of the snapshot, and the record of the current session.

Files are only ever replaced whole, through a synced temporary file and a rename. So a reader sees
the old content or the new one, also after a power cut. Generations never share a file, so damage to
one leaves the others alone.
"""

import contextlib
import fcntl
import json
import os
import re
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict
from enum import StrEnum

from omarchy_reopen_windows import snapshot
from omarchy_reopen_windows.session import Session, SessionError
from omarchy_reopen_windows.snapshot import Snapshot, SnapshotError

SESSION_FILE = "session.json"
DAEMON_FILE = "daemon.lock"
TEMPORARY = re.compile(r"\.new-[0-9a-f]{16}")


class StoreError(Exception):
    """The state folder can't be used."""


class Generation(StrEnum):
    """In the order in which a restore tries them."""

    CURRENT = "current"
    PREVIOUS = "previous"
    GOOD = "good"
    """What the last login started from."""

    @property
    def file(self) -> str:
        return f"{self}.json"


class Store:
    """Open folder. Everything that changes it needs `locked()`."""

    def __init__(self, path: str) -> None:
        os.makedirs(path, 0o700, exist_ok=True)
        self._folder = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        if os.fstat(self._folder).st_uid != os.getuid():
            os.close(self._folder)
            raise StoreError(f"{path} belongs to another user")
        # Only the user can get into the folder, so nobody else can have written what is in it.
        os.fchmod(self._folder, 0o700)

    def close(self) -> None:
        os.close(self._folder)

    @contextmanager
    def locked(self, timeout: float = 5.0) -> Iterator[None]:
        """Keep the daemon, the shutdown and the command line from changing the state at once."""
        deadline = time.monotonic() + timeout
        while True:
            try:
                # The folder itself is the lock, so there is no lock file to lose.
                fcntl.flock(self._folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise StoreError("another omarchy-reopen-windows process holds the state") from None
                time.sleep(0.02)
        try:
            self._remove_leftovers()
            yield
        finally:
            fcntl.flock(self._folder, fcntl.LOCK_UN)

    @contextmanager
    def only_daemon(self) -> Iterator[None]:
        """Held for as long as a daemon runs. A second one would save and restore behind its back."""
        with os.fdopen(self._open(DAEMON_FILE, os.O_WRONLY | os.O_CREAT), "wb") as file:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise StoreError("the daemon is running already") from None
            file.truncate()
            file.write(str(os.getpid()).encode())
            file.flush()
            yield

    def daemon(self) -> int | None:
        """The PID of the daemon that runs now."""
        with (
            contextlib.suppress(FileNotFoundError, ValueError),
            os.fdopen(self._open(DAEMON_FILE, os.O_RDONLY), "rb") as file,
        ):
            try:
                fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                return int(file.read(20))
        return None

    def load(self, generation: Generation) -> Snapshot | None:
        """None when there is no such snapshot. Raises SnapshotError when it can't be used."""
        data = self._read(generation.file, snapshot.MAX_BYTES)
        return None if data is None else snapshot.from_json(data)

    def newest(self) -> Snapshot | None:
        """The newest snapshot that can be used."""
        for generation in Generation:
            with contextlib.suppress(SnapshotError, StoreError):
                if (found := self.load(generation)) is not None:
                    return found
        return None

    def written_at(self, generation: Generation) -> float:
        return os.stat(generation.file, dir_fd=self._folder, follow_symlinks=False).st_mtime

    def commit(self, new: Snapshot) -> bool:
        """Make `new` the current snapshot. False when it already is."""
        snapshot.check(new)
        data = new.to_json()
        # Reading it back is the only proof that the next login will accept it.
        snapshot.from_json(data)
        with contextlib.suppress(SnapshotError, StoreError):
            old = self.load(Generation.CURRENT)
            if old == new:
                return False
            # A damaged snapshot never gets here, so it can't push out a previous one that still works.
            self._copy(Generation.CURRENT, Generation.PREVIOUS)
        self._write(Generation.CURRENT.file, data)
        return True

    def has(self, generation: Generation) -> bool:
        """Whether there is such a snapshot, and it can be used."""
        with contextlib.suppress(SnapshotError, StoreError):
            return self.load(generation) is not None
        return False

    def keep_as_good(self) -> None:
        """Protect the newest snapshot."""
        for generation in Generation:
            if self.has(generation):
                return self._copy(generation, Generation.GOOD)
        return None

    def _copy(self, source: Generation, target: Generation) -> None:
        """As it is, because that is what was accepted."""
        data = self._read(source.file, snapshot.MAX_BYTES)
        if data is not None:
            self._write(target.file, data)

    def read_session(self) -> Session | None:
        """None before the first one. Raises SessionError when the record is damaged."""
        try:
            data = self._read(SESSION_FILE, snapshot.MAX_BYTES)
        except StoreError as error:
            raise SessionError(str(error)) from error
        if data is None:
            return None
        try:
            return Session.from_document(json.loads(data))
        except (ValueError, RecursionError) as error:
            raise SessionError("the session record is not JSON") from error

    def write_session(self, session: Session) -> None:
        self._write(SESSION_FILE, json.dumps(asdict(session)).encode() + b"\n")

    def _open(self, name: str, flags: int) -> int:
        return os.open(name, flags | os.O_NOFOLLOW, 0o600, dir_fd=self._folder)

    def _read(self, name: str, most: int) -> bytes | None:
        try:
            with open(name, "rb", opener=self._open) as file:
                return file.read(most + 1)
        except FileNotFoundError:
            return None
        except OSError as error:
            raise StoreError(f"{name} can't be read: {error.strerror}") from error

    def _write(self, name: str, data: bytes) -> None:
        temporary = f".new-{secrets.token_hex(8)}"
        with open(temporary, "xb", opener=self._open) as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, name, src_dir_fd=self._folder, dst_dir_fd=self._folder)
        os.fsync(self._folder)

    def _remove_leftovers(self) -> None:
        """Temporary files of a process that died. Holding the lock means none is in use."""
        for name in os.listdir(self._folder):
            if TEMPORARY.fullmatch(name):
                # Not worth failing for, such as when it turns out to be a folder.
                with contextlib.suppress(OSError):
                    os.unlink(name, dir_fd=self._folder)
