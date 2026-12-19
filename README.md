# omarchy-reopen-windows

Brings back the open windows of an [Omarchy](https://omarchy.org) desktop after a reboot, shutdown, logout or crash:
each app returns to its workspace and its place in the layout, and apps you install later do too. It also covers the
reboot that Omarchy offers after a kernel update.

> **Not usable yet.** The [issues](https://github.com/lipkau/omarchy-reopen-windows/issues) hold the design and the plan.

omarchy-reopen-windows starts apps the way your app menu does. It never replays the command of what was running, never
saves window titles or command lines, and never touches another app's files.

## What it saves

A snapshot is a JSON file in `~/.local/state/omarchy-reopen-windows/`, a folder only you can read. It holds:

- the name and size of each monitor, and which workspace it showed,
- the name, layout and column widths of each workspace,
- for each window: the name of its app's menu entry, its workspace, position and size, whether it was
  floating, pinned or fullscreen, and how recently it had focus,
- for a terminal, also its last directory, and which of the programs you listed ran in it, such as `nvim`.

It never holds window titles, command lines, environments, URLs, terminal contents or process IDs.

omarchy-reopen-windows doesn't encrypt snapshots ([why](docs/decisions/0001-no-snapshot-encryption.md)). Without
full-disk encryption, someone with your disk can read them.

### When it saves

A second after something on the desktop changed, and every 15 seconds. When windows are gone, it waits 10 seconds before
it believes that you closed them, and 60 seconds when none is left. A session that ends closes its windows too, and that
must not become the desktop you get back.

`omarchy-reopen-windows save` saves at once, also with fewer windows. `omarchy-reopen-windows status` shows what is
saved, which of the open windows are, and why the others aren't.

Windows are left out when their program has no entry in the app menu, such as one you start from a terminal, or when it
runs in a sandbox other than Flatpak's.

## What happens when you reboot

> The scripts in [`desktop-checks/`](desktop-checks/) test this section on a real desktop. Nobody has run them yet, so
> it isn't confirmed that Omarchy's menu and updates reach omarchy-reopen-windows, or that Brave keeps all its windows.

When you log out, reboot or shut down from Omarchy's menu, or when an update offers a reboot, omarchy-reopen-windows
first saves the desktop. Then it asks apps that reopen their own windows, such as Brave, to quit as a whole. They get 15
seconds. Then Omarchy closes the rest and goes on.

If the desktop can't be saved, or an app doesn't quit, perhaps because it asks you something, it stops and tells you why.
The notification has a button that goes on anyway. If omarchy-reopen-windows itself is broken, Omarchy reboots as if it
weren't there.

`omarchy reboot`, `omarchy system reboot` and `systemctl reboot` skip all this. You then get back what was last saved
automatically, and an app that reopens its own windows may have forgotten some.

This is an independent project, not part of Omarchy.

## Security

Please report a vulnerability privately, through
[GitHub's private reporting](https://github.com/lipkau/omarchy-reopen-windows/security/advisories/new), not in an issue.

## License

[MIT](LICENSE)
