"""Notifications, sent the way Omarchy's own scripts do it."""

import subprocess


def send(title: str, text: str, *actions: str, urgency: str = "normal") -> bool:
    """Whether it was delivered."""
    command = ["omarchy-notification-send", "-u", urgency, title, text, *actions]
    try:
        done = subprocess.run(command, stdin=subprocess.DEVNULL, timeout=5, check=False)
    except OSError, subprocess.SubprocessError:
        return False
    return done.returncode == 0
