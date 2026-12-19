# omarchy-reopen-windows

A session manager for Omarchy (Arch Linux, Hyprland) desktops. It saves which apps are open and where, and
reopens them at the next login. It runs unsandboxed as the user, next to their browser profiles, SSH access and agent
logins, so the rules below matter more than any feature.

## Validate

Run `npm run lint` and `make check` before committing; CI runs the same commands. They need Node from `.nvmrc`, and
Python 3.15 with `requirements-dev.txt`; the `Makefile` shows how to set that up. At runtime the code uses the standard
library only.

The tests need no Omarchy desktop: `tests/fakes.py` stands in for the kernel, the compositor and the apps. When a
change depends on how the real ones behave, read Omarchy's and Hyprland's source at the supported version.

Some questions only a real desktop can answer. The scripts in `desktop-checks/` ask them. Each says first what it will
do, uses throwaway profiles, and never ends the session. Until one was run, treat its answer as unknown, and make the
code fail safely.

Decisions and the alternatives to them are in `docs/decisions/`.

## Rules

- Never run anything taken from a window or a process. Launch commands come only from installed menu entries and from
  the user's `apps.toml`. A snapshot may pick one of those apps and fill in typed, validated parameters, never a
  program, a flag, an environment variable or shell text.
- An app that the user installs works without any setup. Never require a list of apps.
- A window's class may only pick among apps that its verified process could start anyway: any menu entry for a process
  without restrictions, its own entries for a Flatpak, and none for any other sandboxed process. Titles count for
  nothing.
- Never write to another app's files, such as a browser profile. Apps restore their own contents.
- Never save window titles, command lines, environments, URLs or terminal contents, and never log them.
- Never replace the last good snapshot with the emptying desktop of a shutdown or with a partial restore.
- Never edit `/usr/share/omarchy`. Everything lives in places the user owns, and uninstalling removes all of it.
- This repository is public. Keep captured window data and personal details out of code, fixtures, commits, issues and
  pull requests. Write synthetic fixtures.
- Don't describe a vulnerability in another project here. Its maintainers hear about it privately first.

Merging and installing on a real desktop need the owner's confirmation.
