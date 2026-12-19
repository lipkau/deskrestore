"""The apps and how to start them. Everything omarchy-reopen-windows launches or signals comes from here.

Apps with a menu entry are in it by themselves. The user's file is for those that need more than that.
"""

import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from omarchy_reopen_windows.files import open_trusted
from omarchy_reopen_windows.menu import Entry, is_entry_id, shorten

VERSION = 1
APP_ID = re.compile(r"[a-z][a-z0-9-]{0,31}")
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


class RegistryError(Exception):
    """The registry can't be used. Nothing is launched from a registry with a mistake in it."""


class Adapter(StrEnum):
    PLAIN = "plain"
    """One launch for each saved window, or one in all with `single_instance`."""
    TERMINAL = "terminal"
    """One launch for each saved window, in its last directory and with a listed TUI."""
    SESSION = "session"
    """One launch, after which the app reopens its own windows."""
    MENU = "menu"
    """Not for the file: an app from the menu. Nobody said how many windows one launch opens."""


class Quit(StrEnum):
    NONE = "none"
    """Leave the app to Omarchy, which closes its windows one at a time."""
    SIGTERM = "sigterm"
    """Ask the whole app to quit before Omarchy closes any window."""


@dataclass(frozen=True, slots=True)
class Program:
    path: str
    interpreter: str | None = None
    """Set for a script: the kernel then reports the interpreter as the running executable."""


@dataclass(frozen=True, slots=True)
class App:
    id: str
    adapter: Adapter
    executables: tuple[str, ...]
    launch: tuple[str, ...]
    classes: tuple[str, ...] = ()
    """Window classes to save, once the process is verified. Empty means all of its windows."""
    appimage_executable: str | None = None
    """The program an AppImage unpacks and runs. `executables` then names the AppImage itself."""
    single_instance: bool = False
    quit: Quit = Quit.NONE
    shells: tuple[str, ...] = ()
    tuis: Mapping[str, Program] | None = None

    @property
    def name(self) -> str:
        return shorten(self.id)

    @property
    def launches_once(self) -> bool:
        return self.single_instance or self.adapter is Adapter.SESSION


@dataclass(frozen=True, slots=True)
class Registry:
    apps: Mapping[str, App]
    """Those in the user's file."""
    menu: Mapping[str, Entry] = field(default_factory=dict)
    left_out: frozenset[str] = frozenset()
    """The names of apps in either."""

    def find(self, app_id: str) -> App | None:
        entry = self.menu.get(app_id)
        app = create_app(entry) if entry else self.apps.get(app_id)
        return None if app is None or app.name in self.left_out else app


def create_app(entry: Entry) -> App:
    return App(entry.id, Adapter.MENU, (), entry.command)


def is_app_id(text: str) -> bool:
    return APP_ID.fullmatch(text) is not None or is_entry_id(text)


def load(path: str, home: str, menu: Mapping[str, Entry] | None = None) -> Registry:
    with open_trusted(path) as file:
        try:
            document = tomllib.load(file)
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
            raise RegistryError(f"{path}: {error}") from error
    return parse(document, home, menu)


def parse(document: Mapping[str, object], home: str, menu: Mapping[str, Entry] | None = None) -> Registry:
    top = _Table("registry", document)
    version = top.take("version")
    # Python takes true and 1.0 for 1.
    if type(version) is not int or version != VERSION:
        raise RegistryError(f"registry: version must be {VERSION}")
    apps = {app_id: _parse_app(app_id, table, home) for app_id, table in top.tables("apps").items()}
    left_out = frozenset(top.strings("leave_out"))
    top.finish()
    if not apps:
        # More likely a file that was cut short than a wish, and saving with it would forget every app.
        raise RegistryError("registry: it lists no apps")
    _check_distinct(apps)
    return Registry(apps, menu or {}, left_out)


def _check_distinct(apps: Mapping[str, App]) -> None:
    """A process must point to one app, or the order in the file would pick what gets launched."""
    owners: dict[str, str] = {}
    for app in apps.values():
        for path in {os.path.realpath(path) for path in app.executables}:
            if path in owners:
                raise RegistryError(f"registry: {owners[path]} and {app.id} have the same executable")
            owners[path] = app.id


def _parse_app(app_id: str, table: _Table, home: str) -> App:
    if not APP_ID.fullmatch(app_id):
        raise RegistryError(f"{table.name}: an app ID is lower-case letters, digits and hyphens")
    adapter = table.choice("adapter", Adapter)
    if adapter is Adapter.MENU:
        raise RegistryError(f"{table.name}: apps from the menu don't go into this file")
    launch = table.strings("launch", required=True)
    appimage_executable = table.optional_string("appimage_executable")
    app = App(
        id=app_id,
        adapter=adapter,
        executables=table.paths("executables", home, required=True),
        launch=(_absolute_path(table.name, launch[0], home), *launch[1:]),
        classes=table.strings("classes"),
        appimage_executable=appimage_executable,
        single_instance=table.flag("single_instance"),
        quit=table.choice("quit", Quit, Quit.NONE),
        shells=table.paths("shells", home),
        tuis={name: _parse_tui(name, tui, home) for name, tui in table.tables("tuis").items()},
    )
    table.finish()
    if appimage_executable is not None and not FILE_NAME.fullmatch(appimage_executable):
        raise RegistryError(f"{table.name}: appimage_executable is a file name, not a path")
    if adapter is Adapter.TERMINAL:
        # A terminal dies of SIGTERM together with the shells in it.
        if app.quit is not Quit.NONE or app.single_instance:
            raise RegistryError(f"{table.name}: a terminal takes neither quit nor single_instance")
    elif app.shells or app.tuis:
        raise RegistryError(f"{table.name}: only a terminal has shells and tuis")
    return app


def _parse_tui(name: str, table: _Table, home: str) -> Program:
    if not APP_ID.fullmatch(name):
        raise RegistryError(f"{table.name}: a TUI name is lower-case letters, digits and hyphens")
    path = table.path("executable", home)
    interpreter = table.path("interpreter", home) if table.has("interpreter") else None
    table.finish()
    return Program(path, interpreter)


def _absolute_path(name: str, text: str, home: str) -> str:
    path = os.path.join(home, text[2:]) if text.startswith("~/") else text
    # Checked before it is expanded: joining "~//bin" to the home folder would give "/bin".
    if not os.path.isabs(path) or os.path.normpath(text) != text:
        raise RegistryError(f"{name}: {text!r} is not a plain absolute path")
    return path


class _Table:
    """A TOML table whose keys are taken one by one, so `finish` can name a leftover one.

    A misspelt key is an error: ignoring `single_instnce` would change what gets launched.
    """

    def __init__(self, name: str, values: object) -> None:
        if not isinstance(values, Mapping):
            raise RegistryError(f"{name}: expected a table")
        self.name = name
        self._left = dict(values)

    def has(self, key: str) -> bool:
        return key in self._left

    def take(self, key: str, default: object = None) -> object:
        return self._left.pop(key, default)

    def finish(self) -> None:
        if self._left:
            raise RegistryError(f"{self.name}: unknown setting {min(self._left)!r}")

    def tables(self, key: str) -> dict[str, _Table]:
        values = self.take(key, {})
        if not isinstance(values, Mapping):
            raise RegistryError(f"{self.name}: {key} must be a table")
        return {str(name): _Table(f"{self.name}.{key}.{name}", value) for name, value in values.items()}

    def strings(self, key: str, *, required: bool = False) -> tuple[str, ...]:
        values = self.take(key, [])
        if not isinstance(values, list) or not all(_is_text(value) for value in values):
            raise RegistryError(f"{self.name}: {key} must be a list of non-empty strings")
        if required and not values:
            raise RegistryError(f"{self.name}: {key} is missing")
        return tuple(values)

    def optional_string(self, key: str) -> str | None:
        value = self.take(key)
        if value is not None and not _is_text(value):
            raise RegistryError(f"{self.name}: {key} must be a non-empty string")
        return value if isinstance(value, str) else None

    def path(self, key: str, home: str) -> str:
        value = self.optional_string(key)
        if value is None:
            raise RegistryError(f"{self.name}: {key} is missing")
        return _absolute_path(self.name, value, home)

    def paths(self, key: str, home: str, *, required: bool = False) -> tuple[str, ...]:
        return tuple(_absolute_path(self.name, text, home) for text in self.strings(key, required=required))

    def flag(self, key: str) -> bool:
        value = self.take(key, False)
        if not isinstance(value, bool):
            raise RegistryError(f"{self.name}: {key} must be true or false")
        return value

    def choice[T: StrEnum](self, key: str, choices: type[T], default: T | None = None) -> T:
        value = self.take(key, default)
        if not isinstance(value, str) or value not in choices:
            raise RegistryError(f"{self.name}: {key} must be one of {', '.join(choices)}")
        return choices(value)


def _is_text(value: object) -> bool:
    return isinstance(value, str) and value != "" and "\0" not in value
