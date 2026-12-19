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

This is an independent project, not part of Omarchy.

## Security

Please report a vulnerability privately, through
[GitHub's private reporting](https://github.com/lipkau/omarchy-reopen-windows/security/advisories/new), not in an issue.

## License

[MIT](LICENSE)
