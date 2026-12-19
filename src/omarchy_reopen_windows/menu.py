"""The apps in the desktop's menu. Installing an app adds an entry, so none has to be listed by hand.

https://specifications.freedesktop.org/desktop-entry-spec/latest/
"""

import os
import re
import shlex
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import lru_cache

from omarchy_reopen_windows.files import UntrustedFileError, open_trusted

SUFFIX = ".desktop"
MAX_BYTES = 256 * 1024
# So that a snapshot of a Flatpak never starts an app of the same name outside the sandbox.
FLATPAK = "flatpak:"
# The files to open, of which there are none, and codes that the specification has given up.
NOTHING = frozenset("fFuUdDnNvm")
ESCAPES = {"\\s": " ", "\\n": "\n", "\\t": "\t", "\\r": "\r", "\\\\": "\\"}
# Each browser calls a web app's window after itself, and Omarchy's entries all say "chrome".
WEB_APP = re.compile(r"(?:brave|chromium|helium|msedge|opera|vivaldi)-(?=.+__)")


@dataclass(frozen=True, slots=True)
class Entry:
    id: str
    """The file's name, such as "org.example.Editor.desktop", for a Flatpak with "flatpak:" before it."""
    command: tuple[str, ...]
    window_class: str
    flatpak: str
    """The Flatpak that the entry belongs to, or nothing."""

    @property
    def file(self) -> str:
        return self.id.removeprefix(FLATPAK)


def is_entry_id(text: str) -> bool:
    name = text.removeprefix(FLATPAK)
    return len(SUFFIX) < len(name) <= 255 and name.endswith(SUFFIX) and name.isprintable() and "/" not in name


def find_folders(home: str, environment: Mapping[str, str]) -> list[str]:
    data = environment.get("XDG_DATA_HOME", "")
    own = data if os.path.isabs(data) else os.path.join(home, ".local/share")
    shared = environment.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    folders = [
        own,
        # Flatpak adds these two to XDG_DATA_DIRS, but only for logins after it was installed.
        os.path.join(own, "flatpak/exports/share"),
        "/var/lib/flatpak/exports/share",
        *(folder for folder in shared.split(":") if os.path.isabs(folder)),
    ]
    return [os.path.join(folder, "applications") for folder in dict.fromkeys(folders)]


def load(folders: Iterable[str]) -> dict[str, Entry]:
    """Of several with the same ID the first one counts, also when that hides the app."""
    found: dict[str, Entry | None] = {}
    for folder in folders:
        for entry_id, path in _files(folder):
            if entry_id not in found and is_entry_id(entry_id) and not entry_id.startswith(FLATPAK):
                try:
                    status = os.stat(path)
                except OSError:
                    continue
                found[entry_id] = _read(entry_id, path, (status.st_ino, status.st_size, status.st_mtime_ns))
    return {entry.id: entry for entry in found.values() if entry}


def shorten(app_id: str) -> str:
    """What the user gets to see."""
    return app_id.removeprefix(FLATPAK).removesuffix(SUFFIX)


def find_by_class(entries: Iterable[Entry], window_class: str) -> Entry | None:
    """An app calls its windows after its entry, or the entry says what it calls them."""
    wanted = WEB_APP.sub("chrome-", window_class)
    if not wanted:
        return None
    entries = sorted(entries, key=lambda entry: entry.id)
    for matches in (
        lambda entry: entry.file == wanted + SUFFIX,
        lambda entry: entry.window_class == wanted,
        lambda entry: entry.file.casefold() == (wanted + SUFFIX).casefold(),
        lambda entry: entry.window_class.casefold() == wanted.casefold(),
    ):
        if entry := next(filter(matches, entries), None):
            return entry
    return None


def _files(folder: str) -> Iterator[tuple[str, str]]:
    for path, folders, names in os.walk(folder):
        folders.sort()
        for name in sorted(names):
            if name.endswith(SUFFIX):
                file = os.path.join(path, name)
                yield os.path.relpath(file, folder).replace("/", "-"), file


@lru_cache(maxsize=4096)
def _read(entry_id: str, path: str, _version: tuple[int, int, int]) -> Entry | None:
    """None for an entry that the menu doesn't show, or that can't be trusted."""
    try:
        with open_trusted(path) as file:
            text = file.read(MAX_BYTES).decode(errors="replace")
    except OSError, UntrustedFileError:
        return None
    keys: dict[str, str] = {}
    section = ""
    for line in text.splitlines():
        if line.startswith("["):
            section = line.strip()
        elif section == "[Desktop Entry]" and not line.startswith("#"):
            key, _, value = line.partition("=")
            value = re.sub(r"\\[sntr\\]", lambda match: ESCAPES[match[0]], value.strip())
            keys.setdefault(key.strip(), value)
    if (
        keys.get("Type") != "Application"
        or "true" in (keys.get("Hidden"), keys.get("NoDisplay"))
        # Its window belongs to the terminal.
        or keys.get("Terminal") == "true"
    ):
        return None
    command = _parse_command(keys.get("Exec", ""), keys.get("Name", ""), path, keys.get("Icon", ""))
    if not command:
        return None
    flatpak = keys.get("X-Flatpak", "")
    return Entry(
        FLATPAK + entry_id if flatpak else entry_id, command, keys.get("StartupWMClass", ""), flatpak
    )


def _parse_command(text: str, name: str, path: str, icon: str) -> tuple[str, ...]:
    """Nothing when a launcher couldn't start it either."""
    values = {"%": "%", "c": name, "k": path, **dict.fromkeys(NOTHING, "")}
    command = []
    try:
        for word in shlex.split(text):
            if word == "%i":
                command += ["--icon", icon] if icon else []
            elif not (len(word) == 2 and word[0] == "%" and word[1] in NOTHING):
                command.append(re.sub("%(.?)", lambda match: values[match[1]], word))
    except ValueError, KeyError:
        return ()
    if not command or not command[0] or "=" in command[0]:
        return ()
    # The unit has the desktop's PATH, and this program may not.
    return tuple(command) if os.path.isabs(command[0]) else ("/usr/bin/env", *command)
