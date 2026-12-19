#!/bin/bash
# Does Brave reopen all windows and tabs after its main process was sent SIGTERM?
# The answer decides whether `quit = "sigterm"` is right for Brave in the app registry.

# shellcheck source-path=SCRIPTDIR
source "${BASH_SOURCE[0]%/*}/common.sh"
brave=/usr/bin/brave
executable=/opt/brave-bin/brave

say "This checks whether Brave keeps its windows when it is asked to quit with SIGTERM." "" \
  "It will" \
  "  1. make an empty Brave profile in a temporary folder, apart from yours," \
  "  2. open two Brave windows in it, with two local test pages in one and one in the other," \
  "  3. send SIGTERM to that Brave and wait until it has ended," \
  "  4. start it again with --restore-last-session, and ask you what you see," \
  "  5. quit it and delete the temporary folder." "" \
  "Your own Brave windows and profile stay as they are. Nothing is logged out or rebooted."
need_desktop
[[ -x $brave && -x $executable ]] || fail "Brave isn't at $executable."
wait_for_enter

work=$(mktemp -d /tmp/omarchy-reopen-windows.XXXXXX) || fail "no temporary folder"
profile=$work/profile
test_brave() { main_process "$executable" "$profile" "$@"; }
has_ended() { ! test_brave >/dev/null; }
started() { pid=$(test_brave); }
cleanup() {
  test_brave SIGTERM >/dev/null
  wait_for 15 has_ended || test_brave SIGKILL >/dev/null
  rm -rf -- "$work"
}
trap cleanup EXIT
for page in one two three; do
  say "<!doctype html><title>Test page $page</title><h1>Test page $page</h1>" >"$work/$page.html"
done
start() {
  "$brave" --user-data-dir="$profile" --no-first-run --no-default-browser-check "$@" >/dev/null 2>&1 &
}

start "file://$work/one.html" "file://$work/two.html"
wait_for 20 started || fail "Brave didn't start."
wait_for 20 has_windows "$pid" 1 || fail "Brave opened no window."
start --new-window "file://$work/three.html"
wait_for 20 has_windows "$pid" 2 || fail "Brave didn't open a second window."
# Brave writes its session a moment after a page has loaded.
sleep 5

began=$SECONDS
test_brave SIGTERM >/dev/null || fail "Brave ended by itself."
if ! wait_for 30 has_ended; then
  say "" "RESULT: Brave was still running 30 seconds after SIGTERM."
  exit 1
fi
took=$((SECONDS - began))

start --restore-last-session
wait_for 20 started || fail "Brave didn't start again."
wait_for 20 has_windows "$pid" 2 || true
sleep 3
windows=$(count_windows "$pid")
say "" "Brave ended after about $took s. After the restart it has $windows of 2 windows."
if [[ $windows == 2 ]] && ask "Is there a window with the tabs one and two, and another with three?"; then
  say "" "RESULT: yes. Brave keeps all windows and tabs after SIGTERM."
else
  say "" "RESULT: no. Set quit = \"none\" for Brave in the app registry, and please report this."
  exit 1
fi
