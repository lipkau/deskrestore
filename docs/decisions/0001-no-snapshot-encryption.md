# 1. Snapshots are not encrypted

Status: accepted

## Context

A snapshot lists which apps were open, on which workspaces and monitors, and where. For a terminal it also
holds the last directory and the name of a listed TUI. Directory names can say something about the user's work.

## Decision

omarchy-reopen-windows writes snapshots as plain JSON in a folder only the user can read (folder 0700, files 0600). It
keeps what a snapshot holds small instead: no titles, command lines, environments, URLs, terminal contents, process
IDs or window addresses.

## Alternatives

- **Encrypt with a key from the keyring.** Any program that runs as the user can read the snapshot folder, and the same
  program can ask the unlocked keyring for the key. This adds a way for a restore to fail, and protects only a disk
  that is read while the computer is off.
- **Encrypt with a key derived from a password.** A restore runs at login without a prompt, so it has no password to
  ask for.
- **Leave the directory out.** A terminal would then always open in the home folder, which loses most of the use of
  restoring it.

## Consequences

Full-disk encryption is what protects a snapshot on a stolen disk. Omarchy sets it up by default, but not everyone has
it, so the README says what a snapshot contains.
