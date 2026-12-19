# shellcheck shell=bash
# Shared by the checks in this folder. Each one answers a question that only a real Omarchy desktop can.

set -uo pipefail

say() { printf '%s\n' "$@"; }
fail() { say "" "Couldn't check: $*" >&2; exit 2; }

need() {
  local program
  for program in "$@"; do
    command -v "$program" >/dev/null || fail "$program is missing."
  done
}

need_desktop() {
  need hyprctl jq python3
  hyprctl version >/dev/null 2>&1 || fail "run this in a terminal on the desktop, not over SSH."
}

wait_for_enter() {
  local answer
  say ""
  read -r -p "Press Enter to start, or Ctrl+C to leave everything as it is. " answer || exit 1
  say "${answer:+}"
}

# ask <question>: succeeds for yes.
ask() {
  local answer
  while read -r -p "$1 [y/n] " answer; do
    case $answer in
      [yY]*) return 0 ;;
      [nN]*) return 1 ;;
    esac
  done
  return 1
}

# windows_of <pid>: the addresses of its windows. Under XWayland, the PID would prove nothing.
windows_of() {
  hyprctl clients -j | jq -r --argjson pid "$1" \
    '.[] | select(.mapped and (.xwayland | not) and .pid == $pid) | .address'
}
count_windows() { windows_of "$1" | wc -l; }

# wait_for <seconds> <command...>: until the command succeeds.
wait_for() {
  local end=$((SECONDS + $1))
  shift
  until "$@"; do
    ((SECONDS < end)) || return 1
    sleep 0.2
  done
}

has_windows() { [[ $(count_windows "$1") -ge $2 ]]; }

# main_process <executable> <profile folder> [signal]: prints the PID of that program's process that
# runs this profile, and signals it if asked to. Programs of this kind start helpers with the same
# arguments and a --type of their own.
#
# Python, because only a pidfd makes sure that the process that was checked is the one that gets the
# signal. A PID can belong to another process by then.
main_process() {
  python3 -I - "$@" <<'END'
import contextlib, os, signal, sys

program, profile, *name = sys.argv[1:]
for pid in filter(str.isdecimal, os.listdir("/proc")):
    with contextlib.suppress(OSError):
        if os.readlink(f"/proc/{pid}/exe") != program:
            continue
        process = os.pidfd_open(int(pid))
        with open(f"/proc/{pid}/cmdline", "rb") as file:
            arguments = os.fsdecode(file.read()).split("\0")
        same = os.readlink(f"/proc/{pid}/exe") == program
        helper = any(argument.startswith("--type=") for argument in arguments)
        if same and not helper and f"--user-data-dir={profile}" in arguments:
            if name:
                signal.pidfd_send_signal(process, signal.Signals[name[0]])
            print(pid)
            sys.exit(0)
sys.exit(1)
END
}
