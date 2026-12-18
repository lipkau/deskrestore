# omarchy-reopen-windows

A session manager for Omarchy (Arch Linux, Hyprland) desktops. It saves which approved apps are open and where, and
reopens them at the next login. It runs unsandboxed as the user, next to their browser profiles, SSH access and agent
logins, so the rules below matter more than any feature.

## Validate

Run `npm run lint` before committing; CI runs the same command.

## Rules

- Never run anything taken from a window or a process. Launch commands come only from the app registry. A snapshot may
  pick a registered app and fill in typed, validated parameters, never a program, a flag, an environment variable or
  shell text.
- Identify an app by its verified process, never by a window's class or title: any app, sandboxed ones included, can
  choose those.
- Never write to another app's files, such as a browser profile. Apps restore their own contents.
- Never save window titles, command lines, environments, URLs or terminal contents, and never log them.
- Never replace the last good snapshot with the emptying desktop of a shutdown or with a partial restore.
- Never edit `/usr/share/omarchy`. Everything lives in places the user owns, and uninstalling removes all of it.
- This repository is public. Keep captured window data and personal details out of code, fixtures, commits, issues and
  pull requests. Write synthetic fixtures.
- Don't describe a vulnerability in another project here. Its maintainers hear about it privately first.

Merging and installing on a real desktop need the owner's confirmation.
