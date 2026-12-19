"""Starts apps, each in a systemd unit of its own."""

import os
import secrets
import subprocess

from omarchy_reopen_windows.proc import UNIT_VARIABLE
from omarchy_reopen_windows.registry import Adapter, App
from omarchy_reopen_windows.snapshot import Window

TIMEOUT = 15.0
# Omarchy's Hyprland config sets this, and its autostart passes all of that on to systemd.
LATE_VARIABLE = b"OZONE_PLATFORM="


def launch(app: App, window: Window) -> str | None:
    """Returns the unit, which tells later whose window arrived. None when the app didn't start."""
    unit = f"omarchy-reopen-windows-{secrets.token_hex(8)}.service"
    command = [
        "systemd-run",
        "--user",
        "--collect",
        "--quiet",
        "--expand-environment=no",
        f"--unit={unit}",
        # Where Omarchy puts every app it starts.
        "--slice=app-graphical.slice",
        # systemd would log the command line otherwise. That can name a folder, or a site for a web app.
        "--description=An app that omarchy-reopen-windows reopened",
        "--property=Type=exec",
        # A launcher may hand over to another process and end.
        "--property=ExitType=cgroup",
        "--property=OOMPolicy=continue",
        "--property=StandardOutput=null",
        "--property=StandardError=null",
        # Whatever the user starts in a terminal would have it too.
        *([] if app.adapter is Adapter.TERMINAL else [f"--setenv={UNIT_VARIABLE}={unit}"]),
        "--",
        *create_command(app, window),
    ]
    try:
        subprocess.run(
            command, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=TIMEOUT, check=True
        )
    except OSError, subprocess.SubprocessError:
        return None
    return unit


def has_environment() -> bool:
    """Whether systemd has the environment that apps get. Without it, some would start under XWayland."""
    command = ["systemctl", "--user", "show-environment"]
    try:
        done = subprocess.run(command, capture_output=True, timeout=TIMEOUT, check=True)
    except OSError, subprocess.SubprocessError:
        return False
    return any(line.startswith(LATE_VARIABLE) for line in done.stdout.splitlines())


def create_command(app: App, window: Window) -> list[str]:
    """The registered command. A snapshot adds only a folder that exists, or a program from the registry."""
    command = list(app.launch)
    if app.adapter is Adapter.TERMINAL and window.terminal:
        directory, tui = window.terminal.directory, window.terminal.tui
        if directory and os.path.isdir(directory):
            command.append(f"--working-directory={directory}")
        if tui and app.tuis and tui in app.tuis:
            command.append(app.tuis[tui].path)
    return command
