#!/bin/bash
# Does Hyprland put scrolling columns, widths, stacks and the visible part back when it is asked to?

# shellcheck source-path=SCRIPTDIR
source "${BASH_SOURCE[0]%/*}/common.sh"

say "This checks whether omarchy-reopen-windows can rebuild a scrolling workspace." "" \
  "It will" \
  "  1. switch to a new workspace named reopen-check-<number> that uses the scrolling layout," \
  "  2. open six foot terminals there, and give them four columns of different widths and a stack," \
  "  3. note where they are, mix them up, and put them back with the code that a login uses," \
  "  4. compare, close those terminals, and go back to the workspace you were on." "" \
  "It takes about 20 seconds. Please don't switch windows meanwhile. Your own windows stay as they are."
need_desktop
[[ -x /usr/bin/foot ]] || fail "foot is missing."
wait_for_enter

PYTHONPATH=${BASH_SOURCE[0]%/*}/../src python3 -P - "${BASH_SOURCE[0]%/*}/.." <<'END'
import os
import subprocess
import sys
import time

from omarchy_reopen_windows import registry
from omarchy_reopen_windows.capture import UNREADABLE, Capturer
from omarchy_reopen_windows.hypr import Hyprland
from omarchy_reopen_windows.identity import Identifier
from omarchy_reopen_windows.layout import CLOSE, arrange
from omarchy_reopen_windows.proc import Proc

NAME = f"name:reopen-check-{os.getpid()}"
data = os.path.join(sys.argv[1], "src/omarchy_reopen_windows/data/apps.toml")
hyprland = Hyprland(os.environ["HYPRLAND_INSTANCE_SIGNATURE"])
proc = Proc()
capturer = Capturer(hyprland, lambda: Identifier(registry.load(data, os.path.expanduser("~")), proc), proc)
before = next(monitor for monitor in hyprland.monitors() if monitor.focused).shown[0]
terminals = []


def places():
    seats = hyprland.seats()
    mine = {terminal.pid for terminal in terminals}
    return {
        client.address: (seats.get(client.address), client.x, client.y, client.width, client.height)
        for client in hyprland.clients()
        if client.workspace == NAME and client.pid in mine
    }


def tell(address, message):
    hyprland.focus_window(address)
    hyprland.tell_layout(address, message)
    time.sleep(0.3)


def is_close(a, b):
    return a[0].column == b[0].column and a[0].row == b[0].row and all(
        abs(x - y) <= CLOSE for x, y in zip(a[1:], b[1:], strict=True)
    )


def main():
    hyprland._run(f"_G.reopen_check = hl.workspace_rule({{ workspace = '{NAME}', layout = 'scrolling' }})")
    hyprland.focus_workspace(NAME)
    for count in range(1, 7):
        terminals.append(subprocess.Popen(["/usr/bin/foot", "/usr/bin/sleep", "300"], stderr=subprocess.DEVNULL))
        end = time.monotonic() + 10
        while len(places()) < count:
            if time.monotonic() > end:
                sys.exit("Couldn't check: the terminals didn't open.")
            time.sleep(0.2)
    order = sorted(places(), key=lambda address: places()[address][0].column)
    tell(order[1], "consume")
    tell(order[1], "consume")
    for address, width in ((order[0], 0.4), (order[1], 0.6), (order[4], 0.5), (order[5], 0.3)):
        tell(address, f"colresize {width}")
    hyprland.focus_window(order[2])
    hyprland.resize_by(order[2], 0, 60)
    hyprland.focus_window(order[1])
    time.sleep(1)
    for _ in range(10):
        try:
            captured = capturer.capture()
            break
        except UNREADABLE:
            time.sleep(0.5)
    else:
        sys.exit("Couldn't check: the desktop didn't come to rest.")
    saved = places()
    placed = {
        index: client.address for index, client in enumerate(captured.clients) if client.workspace == NAME
    }
    if len(placed) != 6:
        sys.exit(f"Couldn't check: the terminals weren't recognised. {dict(captured.skipped)}")

    tell(order[3], "promote")
    tell(order[2], "promote")
    hyprland.swap(order[0], order[5])
    hyprland.swap(order[1], order[4])
    for address in order:
        tell(address, "colresize 0.5")
    if all(is_close(saved[address], place) for address, place in places().items()):
        sys.exit("Couldn't check: the terminals couldn't be mixed up.")

    failures = arrange(hyprland, captured.snapshot, placed)
    time.sleep(1)
    now = places()
    wrong = [address for address in order if address not in now or not is_close(saved[address], now[address])]
    for address in wrong:
        print(f"  was {saved[address]}\n  is  {now.get(address)}")
    if wrong or failures:
        print(f"\nRESULT: no. {len(wrong)} of 6 terminals are elsewhere, and {failures} steps failed. Please report this.")
        return 1
    print("\nRESULT: yes. Columns, widths, the stack and the visible part came back.")
    return 0


try:
    code = main()
finally:
    for terminal in terminals:
        terminal.terminate()
    hyprland.focus_workspace(before)
    hyprland._run("if _G.reopen_check then _G.reopen_check:set_enabled(false) _G.reopen_check = nil end")
sys.exit(code)
END
