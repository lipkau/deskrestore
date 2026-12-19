# 3. Apps come from the app menu

Status: accepted

## Context

An app that the user installs later has to come back like any other, without being listed somewhere first. At the same
time, restoring must not become a way for an app to have something started at every login that it couldn't start itself,
least of all for an app in a sandbox.

## Decision

Every app with a visible entry in the desktop's app menu is saved and reopened, with the command from that entry. The
entry is read again at each login, so an app that was uninstalled is simply gone.

The window's class picks the entry, because that is how apps and their entries are meant to find each other. The class
is the window's own choice, so it only counts among apps that the process behind the window could start anyway:

- A process of the user without restrictions can start every app. It may pick any entry except those of Flatpaks.
- A process in a Flatpak may pick only the entries of that Flatpak. Which one it is comes from the record that Flatpak
  keeps outside the sandbox. The entry starts the app in its sandbox again.
- Any other restricted process is left out.

A snapshot notes that an app was a Flatpak. An app with the same name outside the sandbox is never started for it.

Under XWayland, any app that may use X11 can change the class of another's window. With that it can have another
installed app started, with the command from its menu entry and nothing else. Such an app can already type into those
windows, so leaving XWayland windows out would cost more than it protects.

When the class fits no entry, the program that runs does, if exactly one entry starts it.

`apps.toml` holds the apps that need more than a plain start, such as browsers and terminals, and those to leave out.

## Alternatives

- **Only apps that the user approved in a file.** That is the smallest set, but every newly installed app would silently
  stay away until someone remembers to list it.
- **Start the command line of the running process again.** It works for programs without an entry. But a process can
  rewrite its command line, it can hold passwords and addresses, and it often has arguments that only made sense once.
- **Match by the program file only.** Many apps share one, such as Electron or Python, or start through a script.

## Consequences

- A program without an entry isn't saved.
- The window contents are up to each app.
- An entry doesn't say how many windows one launch opens. So the app is started once, and again only while windows are
  missing and the last start brought one.
