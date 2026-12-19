# omarchy-reopen-windows

Brings back the open windows of an [Omarchy](https://omarchy.org) desktop after a reboot, shutdown, logout or crash:
each app returns to its workspace and its place in the layout, and apps you install later do too. It also covers the
reboot that Omarchy offers after a kernel update.

> **New and little tested.** It is written for Omarchy 4.6.1 with Hyprland 0.57.2. The scripts in
> [`desktop-checks/`](desktop-checks/) ask a real desktop the questions that tests can't answer, and nobody has run them
> yet. The sections below say what depends on them.

omarchy-reopen-windows starts apps the way your app menu does. It never replays the command of what was running, never
saves window titles or command lines, and never touches another app's files.

## Install

```sh
git clone https://github.com/lipkau/omarchy-reopen-windows.git
cd omarchy-reopen-windows
./bin/omarchy-reopen-windows install
```

Do this in a terminal on the desktop, then log out and in once. Until then, windows are saved, but Omarchy's menu
doesn't know about omarchy-reopen-windows yet. To update, pull and install again. Your settings and the snapshots stay.

The installer changes only your home folder:

- the program in `~/.local/lib/omarchy-reopen-windows/`, and a link to it in `~/.local/bin/`,
- a user service that saves and restores,
- the settings for single apps, `~/.config/omarchy-reopen-windows/apps.toml`,
- a marked block at the end of `~/.config/hypr/hyprland.lua`, which puts its script in front of Omarchy's own. If you
  reset that file, as `omarchy refresh hyprland` does, install again.

Omarchy starts your browser without a window at login, so that it opens faster. Brave and similar browsers may then not
bring their windows back. The installer asks whether it may turn that off.

`omarchy-reopen-windows uninstall` removes all of it, with the snapshots, and turns that browser start on again if the
installer had turned it off.

## Use

There is nothing to do. It saves while you work, and reopens the windows at the next login.

| Command                                    | What it does                                                      |
| ------------------------------------------ | ----------------------------------------------------------------- |
| `omarchy-reopen-windows status`            | shows what is saved, and which open windows are left out and why  |
| `omarchy-reopen-windows save`              | saves now, also when there are fewer windows                      |
| `omarchy-reopen-windows skip-next`         | starts the next login without these windows, and keeps them saved |
| `omarchy-reopen-windows disable`, `enable` | stops saving and restoring, and starts it again                   |

Omarchy's shell hides commands that start with `omarchy-` from Tab completion, this one too.

### Which apps it works with

Every app in your app menu, including Flatpaks and web apps, as soon as you install it. There is nothing to set up.

What is inside the windows is up to each app. A file manager starts in its usual folder, and Firefox brings its tabs
back only if you turned that on in its settings. Brave, Chrome, Chromium, Edge, VS Code, foot and T3 Code get special
treatment, so that tabs, folders and terminal directories come back too.

Not every window can come back:

- A program without an entry in the app menu, such as one you start from a terminal, is left out. `status` counts these.
- So is an app in a sandbox other than Flatpak's.
- An app that puts all its windows into one process, but opens only one when it starts, may come back with fewer.
- An app that Omarchy or Hyprland starts at login anyway can open twice. Leave it out as below.

To leave an app out, add it to the list at the top of `apps.toml`, with the name that `status` shows:

```toml
leave_out = ["org.example.Player"]
```

An app that needs other arguments can have an entry of its own there. The comments in the file explain
the settings. A change counts at once. With a mistake in the file nothing is saved or started, and
`omarchy-reopen-windows status` says what is wrong.

Programs in a terminal have to be listed under `apps.foot.tuis`. They start again without arguments.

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

## What happens when you reboot

> The scripts in [`desktop-checks/`](desktop-checks/) test this section on a real desktop. Nobody has run them yet, so
> it isn't confirmed that Omarchy's menu and updates reach omarchy-reopen-windows, or that Brave keeps all its windows.

When you log out, reboot or shut down from Omarchy's menu, or when an update offers a reboot, omarchy-reopen-windows
first saves the desktop. Then it asks apps that reopen their own windows, such as Brave, to quit as a whole. They get 15
seconds. Then Omarchy closes the rest and goes on.

If the desktop can't be saved, or an app doesn't quit, perhaps because it asks you something, it stops and tells you
why. The notification has a button that goes on anyway. If omarchy-reopen-windows itself is broken, Omarchy reboots as
if it weren't there.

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
