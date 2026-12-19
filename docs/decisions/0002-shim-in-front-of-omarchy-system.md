# 2. A script on PATH stands in front of omarchy-system

Status: accepted

## Context

The desktop has to be saved, and some apps have to quit as a whole, before Omarchy closes the windows. Omarchy has no
hook for that. Its menu and its update prompt both call `omarchy-system` by name, so through `PATH`.

## Decision

A script with the same name, in a folder that comes first on `PATH`, does that work and then runs Omarchy's script by
its absolute path. The user's Hyprland config adds the folder, after Omarchy's own has put its folder first.

Nothing the script does may keep the user from rebooting:

- Whatever fails or takes too long, Omarchy's script runs.
- It stops only for the one exit code that says that a notification with the reason was delivered. The notification has
  a button that goes on anyway.
- The work runs in a systemd unit with a time limit. Without systemd, Omarchy's script runs at once.

## Alternatives

- **Change the menu's rows.** Omarchy supports that, but the reboot after an update doesn't come from the menu, and
  that one closes the most windows.
- **Change Omarchy's script.** The next update would undo it, or fail because of it.
- **A systemd unit that runs at shutdown, or an inhibitor lock.** Both come too late: Omarchy closes the windows before
  it asks systemd for anything.
- **Only autosave.** It covers the snapshot, and stays as the fallback. But an app that reopens its own windows has to
  quit while all of them are open.

## Consequences

`omarchy reboot` and `omarchy system reboot` look in Omarchy's own folders and skip the script. So does anything else
that ends the session, such as `systemctl reboot`. Autosaving covers those: it waits before it believes that windows
are gone.
