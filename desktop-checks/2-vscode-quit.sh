#!/bin/bash
# Which way to end VS Code makes it reopen all windows?
# The answer decides what `quit` has to be for VS Code in the app registry.

# shellcheck source-path=SCRIPTDIR
source "${BASH_SOURCE[0]%/*}/common.sh"
code=/usr/bin/code
executable=/opt/visual-studio-code/code

say "This checks which way to end VS Code makes it reopen all its windows." "" \
  "It will do this twice:" \
  "  1. make an empty VS Code profile in a temporary folder, apart from yours," \
  "  2. open two windows in it, each with an empty test folder," \
  "  3. wait while you type something into a new file, without saving it," \
  "  4. end that VS Code: the first time with SIGTERM to its main process," \
  "     the second time by closing its windows one by one, as Omarchy does," \
  "  5. start it again, and ask you what you see." \
  "Then it deletes the temporary folder." "" \
  "Your own VS Code windows and settings stay as they are. Nothing is logged out or rebooted."
need_desktop
[[ -x $code && -x $executable ]] || fail "VS Code isn't at $executable."
wait_for_enter

work=$(mktemp -d /tmp/omarchy-reopen-windows.XXXXXX) || fail "no temporary folder"
test_code() { main_process "$executable" "$profile" "$@"; }
has_ended() { ! test_code >/dev/null; }
started() { pid=$(test_code); }
stop() {
  test_code SIGTERM >/dev/null
  wait_for 15 has_ended || test_code SIGKILL >/dev/null
}
cleanup() {
  stop
  rm -rf -- "$work"
}
start() {
  "$code" --user-data-dir="$profile" --extensions-dir="$profile/extensions" \
    --disable-workspace-trust --skip-welcome --skip-release-notes "$@" >/dev/null 2>&1 &
}

by_sigterm() { test_code SIGTERM >/dev/null; }
by_window() {
  local address addresses
  # You may have been away for long, so look for the process again, and once more after its windows.
  started || return
  addresses=$(windows_of "$pid")
  [[ $(test_code) == "$pid" ]] || return
  for address in $addresses; do
    hyprctl dispatch "hl.dsp.window.close({ window = \"address:$address\" })" >/dev/null
  done
}

# check <name> <function that ends it>
check() {
  local name=$1 windows
  profile=$work/$name
  mkdir -p "$profile" "$work/$name-one" "$work/$name-two"
  start "$work/$name-one"
  wait_for 30 started || fail "VS Code didn't start."
  wait_for 30 has_windows "$pid" 1 || fail "VS Code opened no window."
  start --new-window "$work/$name-two"
  wait_for 30 has_windows "$pid" 2 || fail "VS Code didn't open a second window."
  say "" "Check by $name: in one of the two new VS Code windows, press Ctrl+N and type a word. Don't save it."
  read -r -p "Press Enter here when it's there. " _
  sleep 3

  "$2" || fail "VS Code ended by itself."
  if ! wait_for 30 has_ended; then
    results+=("$name: VS Code was still running after 30 s.")
    stop
    return
  fi
  start
  wait_for 30 started || fail "VS Code didn't start again."
  wait_for 20 has_windows "$pid" 2 || true
  sleep 3
  windows=$(count_windows "$pid")
  if [[ $windows == 2 ]] && ask "Are both folders open again, and is the word you typed still there?"; then
    results+=("$name: yes, everything came back.")
  else
    results+=("$name: no, $windows of 2 windows came back, or the unsaved text is gone.")
  fi
  stop
}

results=()
profile=$work/none
trap cleanup EXIT
check SIGTERM by_sigterm
check windows by_window
say "" "RESULT:" "${results[@]}" "" \
  "If only SIGTERM brought everything back, set quit = \"sigterm\" for VS Code in the app registry."
