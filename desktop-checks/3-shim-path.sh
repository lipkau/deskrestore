#!/bin/bash
# Does `omarchy-system` mean the shim, in every place that Omarchy calls it from?

# shellcheck source-path=SCRIPTDIR
source "${BASH_SOURCE[0]%/*}/common.sh"
shim=$HOME/.local/lib/omarchy-reopen-windows/shell/shim/omarchy-system

say "This checks whether Omarchy finds omarchy-reopen-windows when it reboots or logs out." "" \
  "Run it after the installation and one new login. It looks up the command omarchy-system in" \
  "  - a login shell that Hyprland starts, as Omarchy's menu does," \
  "  - a floating terminal, opened like the one updates run in," \
  "  - an interactive shell," \
  "and prints where it was found. It never runs the command and changes nothing." \
  "The floating terminal says when it is done. Then press a key in it."
need_desktop
need omarchy-launch-floating-terminal-with-presentation
[[ -x $shim ]] || fail "omarchy-reopen-windows isn't installed."
wait_for_enter

wrong=0
report() {
  if [[ $2 == "$shim" ]]; then
    say "ok     $1"
  else
    say "WRONG  $1: ${2:-not found}"
    wrong=1
  fi
}
find_it='type -P omarchy-system'

work=$(mktemp -d /tmp/omarchy-reopen-windows.XXXXXX) || fail "no temporary folder"
trap 'rm -rf -- "$work"' EXIT
# Omarchy's shell, which holds the menu, has its environment from Hyprland. So have Hyprland start these.
hyprctl eval "hl.exec_cmd([[/usr/bin/bash -lc '$find_it >$work/menu']])" >/dev/null
hyprctl eval "hl.exec_cmd([[omarchy-launch-floating-terminal-with-presentation '$find_it >$work/update']])" >/dev/null
wait_for 10 test -s "$work/menu"
report "menu" "$(cat "$work/menu" 2>/dev/null)"
wait_for 30 test -s "$work/update"
report "update terminal" "$(cat "$work/update" 2>/dev/null)"
report "interactive shell" "$(bash -ic "$find_it" 2>/dev/null | tail -n 1)"

if ((wrong)); then
  say "" "RESULT: no. Where it says WRONG, a reboot skips omarchy-reopen-windows, and only the last autosave counts."
  exit 1
fi
say "" "RESULT: yes, everywhere, if you have logged in again since the installation." \
  "\`omarchy reboot\` and \`omarchy system reboot\` don't look at PATH and always skip it."
