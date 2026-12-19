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

## What happens when you log in

omarchy-reopen-windows starts the apps from the last snapshot that aren't open yet, moves each window to its workspace
as it opens, and then rebuilds the layout. It does this once per login. Restarting the service or reloading Hyprland
doesn't repeat it.

- A terminal opens in its last directory, or in your home folder when that is gone. A listed program such as `nvim`
  starts in it without any arguments, and the terminal closes with that program.
- An app that reopens its own windows is started once. It doesn't say which window is which. So when its windows were on
  several workspaces, they stay where they open, and a notification says so.
- Any other app is started once. If it then opens fewer windows than it had, it is started again for the next one, until
  all are back or a start brings no new window.
- The scrolling layout gets its columns, widths, stacks and visible part back, and dwindle its order of tiles. That
  works on a workspace that has exactly the tiles it had before. Split sizes in dwindle and window groups don't come
  back.
- If you go to another workspace or window meanwhile, new windows still go to their workspace, but the layout stays as
  it is.

Windows that didn't come back stay in the snapshot, and a notification names their apps. An app is never started a
second time because it is slow. When two logins in a row end before everything is back, the next one starts without
restoring. `omarchy-reopen-windows skip-next` does that on purpose.

> `desktop-checks/4-scrolling-layout.sh` tests the scrolling layout on a real desktop. Nobody has run it yet.

This is an independent project, not part of Omarchy.

## Security

Please report a vulnerability privately, through
[GitHub's private reporting](https://github.com/lipkau/omarchy-reopen-windows/security/advisories/new), not in an issue.

## License

[MIT](LICENSE). The code that rebuilds layouts is adapted from
[omarchy-last-session](https://github.com/asmyshlyaev177/omarchy-last-session), also under the
[MIT License](src/omarchy_reopen_windows/licenses/omarchy-last-session.txt).
