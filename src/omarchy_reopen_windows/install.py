"""Puts omarchy-reopen-windows into the user's home folder, and takes all of it out again."""

import contextlib
import ctypes
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from omarchy_reopen_windows import history
from omarchy_reopen_windows.paths import Paths
from omarchy_reopen_windows.session import SessionError
from omarchy_reopen_windows.store import Store

NAME = "omarchy-reopen-windows"
SERVICE = f"{NAME}.service"
PREWARM = "omarchy-browser-prewarm.service"
PREWARM_FILE = f"/usr/lib/systemd/user/{PREWARM}"
PARTS = ("bin", "shell", "src", "LICENSE")
# Only in a copy that the installer made, so that no one's own folder under this name gets replaced.
MARK = "installed-by-itself"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LINE = f'pcall(dofile, os.getenv("HOME") .. "/.local/lib/{NAME}/shell/hyprland.lua")'
# The whole block goes again, so nothing else belongs between its first and its last line.
BLOCK = f"""
-- {NAME}: begin
{LINE}
-- {NAME}: end
"""
# Nothing can follow the one at the end of a Lua file. Only a parser could tell that from the others.
RETURN = re.compile(r"\breturn\b")
SERVICE_MARK = f"# Made by {NAME} install."
# Folders that are only there while something is copied or removed. The file in them tells them from a
# folder of the user's.
TEMPORARY = f".{NAME}-"
TEMPORARY_MARK = "temporary"
RENAME_EXCHANGE = 2
AT_FDCWD = -100


class InstallError(Exception):
    """It isn't complete. Every step can be repeated."""


@dataclass(frozen=True, slots=True)
class Places:
    library: str
    command: str
    hyprland: str
    service: str
    config: str
    state: str
    masked: str
    """Exists when the installer masked Omarchy's browser prewarming, so that only then it's undone."""

    @classmethod
    def of(cls, paths: Paths) -> Places:
        config = os.path.dirname(paths.registry)
        return cls(
            library=os.path.join(paths.home, ".local/lib", NAME),
            command=os.path.join(paths.home, ".local/bin", NAME),
            hyprland=os.path.join(paths.home, ".config/hypr/hyprland.lua"),
            service=os.path.join(os.path.dirname(config), "systemd/user", SERVICE),
            config=config,
            state=paths.state,
            masked=os.path.join(config, "masked-browser-prewarm"),
        )

    @property
    def program(self) -> str:
        return os.path.join(self.library, "bin", NAME)


@contextlib.contextmanager
def _for_the_user_alone() -> Iterator[None]:
    """What gets installed runs at every login, so no one else may be able to change it."""
    before = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(before)


@_for_the_user_alone()
def install(paths: Paths, ask: Callable[[str], bool]) -> None:
    """Also updates an earlier installation. The registry and the snapshots stay as they are."""
    places = Places.of(paths)
    _check(places)
    # The service sees this one. A shell that has been open for longer may still have an earlier one.
    instance = _active_instance()
    if places.library != ROOT:
        _copy_program(places.library)
    for path in (places.command, places.service, paths.registry):
        os.makedirs(os.path.dirname(path), exist_ok=True)
    if not os.path.lexists(places.command):
        os.symlink(places.program, places.command)
    _publish(places.service, _read(os.path.join(places.library, "shell", SERVICE)))
    if not os.path.lexists(paths.registry):
        default = os.path.join(places.library, "src/omarchy_reopen_windows/data/apps.toml")
        _publish(paths.registry, _read(default))
    config = _read(places.hyprland)
    if LINE not in config:
        _publish(places.hyprland, config + BLOCK)
    _offer_to_mask_prewarming(places, ask)
    if instance:
        _join(paths.state, instance)
    _systemctl("daemon-reload")
    _systemctl("enable", SERVICE)
    print(f"Installed. Approved apps are listed in {paths.registry}.")
    if instance:
        _systemctl("restart", SERVICE)
        print(
            "Windows are being saved from now on. Log out and in once, so that Omarchy's menu and updates\n"
            "save them before a reboot too."
        )
    else:
        print("It starts with the next login to the desktop.")


def _check(places: Places) -> None:
    """Before anything is changed."""
    if not os.path.isfile(places.hyprland):
        raise InstallError(f"{places.hyprland} is missing. This needs an Omarchy desktop with a Lua config.")
    config = _read(places.hyprland)
    if LINE not in config and RETURN.search(config):
        raise InstallError(
            f"{places.hyprland} has a return in it. Nothing may follow one at the end of the file.\n"
            f"Add this line yourself, before such a return, and install again:\n{LINE}"
        )
    for path, ours in (
        (places.library, _is_our_library(places)),
        (places.command, _is_our_command(places)),
        (places.service, _is_our_service(places)),
    ):
        if os.path.lexists(path) and not ours:
            raise InstallError(f"{path} exists already and belongs to something else.")


def uninstall(paths: Paths) -> None:
    """Stops at the first step that fails. The command goes near the end, so that it can be repeated."""
    places = Places.of(paths)
    if _is_our_service(places):
        _systemctl("disable", "--now", SERVICE)
        os.unlink(places.service)
        _systemctl("daemon-reload")
    if os.path.lexists(places.masked):
        _systemctl("unmask", PREWARM)
        os.unlink(places.masked)
    if os.path.isfile(places.hyprland):
        config = _read(places.hyprland)
        if BLOCK in config:
            _publish(places.hyprland, config.replace(BLOCK, ""))
    for folder in (places.config, places.state):
        with contextlib.suppress(FileNotFoundError):
            shutil.rmtree(folder)
    parent = os.path.dirname(places.library)
    if _is_our_library(places):
        # Out of the way in one step, so that there is never half a program.
        os.rename(places.library, os.path.join(_make_temporary(parent), "old"))
    if _is_our_command(places):
        os.unlink(places.command)
    _remove_temporary(parent)


def _make_temporary(parent: str) -> str:
    folder = tempfile.mkdtemp(prefix=TEMPORARY, dir=parent)
    with open(os.path.join(folder, TEMPORARY_MARK), "w", encoding="utf-8"):
        pass
    return folder


def _remove_temporary(parent: str) -> None:
    """Also those of an earlier attempt that was cut short."""
    if os.path.isdir(parent):
        for name in os.listdir(parent):
            folder = os.path.join(parent, name)
            if name.startswith(TEMPORARY) and os.path.lexists(os.path.join(folder, TEMPORARY_MARK)):
                # The mark goes last, so that the next attempt still knows the folder.
                for part in ("new", "old"):
                    with contextlib.suppress(FileNotFoundError):
                        shutil.rmtree(os.path.join(folder, part))
                shutil.rmtree(folder)


def _is_our_library(places: Places) -> bool:
    return not os.path.islink(places.library) and os.path.lexists(os.path.join(places.library, MARK))


def _is_our_command(places: Places) -> bool:
    return os.path.islink(places.command) and os.readlink(places.command) == places.program


def _is_our_service(places: Places) -> bool:
    if os.path.islink(places.service) or not os.path.isfile(places.service):
        return False
    return _read(places.service).startswith(SERVICE_MARK)


def _copy_program(library: str) -> None:
    """Complete or not at all: a login or a reboot can come at any moment."""
    parent = os.path.dirname(library)
    os.makedirs(parent, exist_ok=True)
    _remove_temporary(parent)
    work = _make_temporary(parent)
    try:
        new = os.path.join(work, "new")
        os.mkdir(new)
        for part in PARTS:
            source, target = os.path.join(ROOT, part), os.path.join(new, part)
            if os.path.isdir(source):
                shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy2(source, target)
        with open(os.path.join(new, MARK), "w", encoding="utf-8"):
            pass
        os.sync()
        if os.path.lexists(library):
            # The old one is then in the temporary folder, and goes with it.
            _exchange(new, library)
        else:
            os.rename(new, library)
    finally:
        _remove_temporary(parent)


def _exchange(one: str, other: str) -> None:
    """Swap two folders in one step, which Python has no function for."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(AT_FDCWD, os.fsencode(one), AT_FDCWD, os.fsencode(other), RENAME_EXCHANGE):
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number), other)


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as file:
        return file.read()


def _publish(path: str, text: str) -> None:
    """Write the file as a whole, behind the link that a dotfile manager may have put there."""
    path = os.path.realpath(path)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", errors="surrogateescape", newline="", dir=os.path.dirname(path), delete=False
    ) as new:
        try:
            new.write(text)
            new.flush()
            if os.path.exists(path):
                shutil.copymode(path, new.name)
            os.fsync(new.fileno())
            os.replace(new.name, path)
        except BaseException:
            os.unlink(new.name)
            raise


def _offer_to_mask_prewarming(places: Places, ask: Callable[[str], bool]) -> None:
    if not os.path.exists(PREWARM_FILE) or _is_masked():
        return
    print(
        "\nOmarchy starts your browser without a window at login, so that it opens faster. Brave may then\n"
        "not bring its windows back, because it only does that when it starts."
    )
    if ask("Turn this off? Uninstalling turns it on again."):
        # The running browser stays: it may have windows by now.
        # Noted first: it would stay off for good when this is cut short in between.
        with open(places.masked, "w", encoding="utf-8"):
            pass
        _systemctl("mask", PREWARM)
    else:
        print(f"Brave's windows may not come back. To change that: systemctl --user mask {PREWARM}")


def _is_masked() -> bool:
    # Its exit code is part of the answer.
    command = ["systemctl", "--user", "is-enabled", PREWARM]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    return done.stdout.strip().startswith("masked")


def _active_instance() -> str | None:
    """The Hyprland session that the user's service manager belongs to."""
    for line in _systemctl("show-environment").splitlines():
        name, _, value = line.partition("=")
        if name == "HYPRLAND_INSTANCE_SIGNATURE" and value:
            return value
    return None


def _join(state: str, instance: str) -> None:
    """Have the service save this session, and not restore into it: its windows are open."""
    with contextlib.closing(Store(state)) as store:
        with contextlib.suppress(SessionError):
            session = store.read_session()
            if session and session.instance == instance:
                return
            history.set_skip_next(store, True)
        history.claim(store, instance)


def _systemctl(*arguments: str) -> str:
    command = ["systemctl", "--user", *arguments]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    if done.returncode:
        raise InstallError(f"systemctl --user {' '.join(arguments)} failed: {done.stderr.strip()}")
    return done.stdout
