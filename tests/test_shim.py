import os
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ACTIONS = ("logout", "reboot", "firmware", "shutdown")


class Shim(unittest.TestCase):
    """The real shim, with made-up programs in the places that it calls."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = os.path.realpath(folder.name)
        with open(os.path.join(ROOT, "shell/shim/omarchy-system")) as file:
            script = file.read()
        # Longer than any fake program takes, but not worth waiting for.
        for before, after in (
            ("/usr/share/omarchy/bin/", f"{self.folder}/omarchy/"),
            ("/usr/bin/omarchy-system", f"{self.folder}/usr/omarchy-system"),
            ("--kill-after=2s 40s", "--kill-after=0.2s 1s"),
        ):
            self.assertIn(before, script)
            script = script.replace(before, after)
        self.shim = self.program("installed/shell/shim/omarchy-system", script)
        self.program("omarchy/omarchy-system", self.record("omarchy"))
        # It stands for systemd: it skips the options and runs the rest.
        self.program(
            "bin/systemd-run", self.record("systemd") + 'while [[ $1 == --* ]]; do shift; done\n"$@"\n'
        )
        self.program("bin/systemctl", "#!/bin/bash\necho inactive\n")
        self.program("bin/busctl", "#!/bin/bash\necho 's \"yes\"'\n")
        self.leave_ends_with("exit 0")

    def program(self, name: str, text: str) -> str:
        path = os.path.join(self.folder, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as file:
            file.write(text)
        os.chmod(path, 0o755)
        return path

    def record(self, name: str) -> str:
        return f'#!/bin/bash\n{{ printf %s "{name}"; printf " <%s>" "$@"; echo; }} >>{self.folder}/log\n'

    def leave_ends_with(self, command: str) -> None:
        self.program("installed/bin/omarchy-reopen-windows", self.record("ours") + command + "\n")

    def run_shim(self, *arguments: str, hyprland: str = "abc") -> list[str]:
        """What it ran, in order, leaving out systemd."""
        self.done = subprocess.run(
            ["bash", "-c", 'omarchy-system "$@"', "bash", *arguments],
            env={
                "PATH": f"{os.path.dirname(self.shim)}:{self.folder}/bin:/usr/bin:/bin",
                "HYPRLAND_INSTANCE_SIGNATURE": hyprland,
            },
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        log = os.path.join(self.folder, "log")
        if not os.path.exists(log):
            return []
        with open(log) as file:
            lines = file.read().splitlines()
        os.unlink(log)
        self.units = [line for line in lines if line.startswith("systemd")]
        return [line for line in lines if not line.startswith("systemd")]

    def test_saves_first_and_then_runs_omarchys_script(self) -> None:
        for action in ACTIONS:
            with self.subTest(action):
                self.assertEqual(self.run_shim(action), [f"ours <leave> <{action}>", f"omarchy <{action}>"])
                self.assertEqual(len(self.units), 1)

    def test_passes_everything_else_on_unchanged(self) -> None:
        for arguments in (
            (),
            ("--help",),
            ("reboot", "--execute"),
            ("shutdown", "--inhibited"),
            ("suspend",),
            ("reboot", "now", "a b"),
            ("$(reboot)", "*"),
        ):
            with self.subTest(arguments):
                expected = "omarchy" + "".join(f" <{argument}>" for argument in arguments or ("",))
                self.assertEqual(self.run_shim(*arguments), [expected])
                self.assertEqual(self.units, [])

    def test_goes_on_whatever_goes_wrong(self) -> None:
        for ending in ("exit 1", "exit 2", "exit 126", "kill -SEGV $$", "sleep 20", "trap '' TERM; sleep 20"):
            with self.subTest(ending):
                self.leave_ends_with(ending)
                self.assertEqual(self.run_shim("reboot")[-1], "omarchy <reboot>")
        os.unlink(os.path.join(self.folder, "installed/bin/omarchy-reopen-windows"))
        self.assertEqual(self.run_shim("reboot"), ["omarchy <reboot>"])

    def test_stops_only_when_the_user_was_told(self) -> None:
        self.leave_ends_with("exit 75")
        self.assertEqual(self.run_shim("reboot"), ["ours <leave> <reboot>"])
        self.assertEqual(self.done.returncode, 0)
        self.assertEqual(
            self.run_shim("reboot", "--leave-now"), ["ours <leave> <reboot> <--now>", "omarchy <reboot>"]
        )

    def test_quits_no_app_for_a_firmware_reboot_that_cannot_happen(self) -> None:
        self.program("bin/busctl", "#!/bin/bash\necho 's \"na\"'\n")
        self.assertEqual(self.run_shim("firmware"), ["omarchy <firmware>"])
        self.assertEqual(self.run_shim("reboot"), ["ours <leave> <reboot>", "omarchy <reboot>"])

    def test_works_without_systemd(self) -> None:
        self.program("bin/systemd-run", "#!/bin/bash\nexit 1\n")
        self.assertEqual(self.run_shim("reboot"), ["omarchy <reboot>"])
        self.program("bin/systemctl", "#!/bin/bash\nexit 1\n")
        self.assertEqual(self.run_shim("reboot"), ["omarchy <reboot>"])

    def test_a_second_press_waits_for_the_first(self) -> None:
        self.program("bin/systemd-run", "#!/bin/bash\nexit 1\n")
        self.program("bin/systemctl", "#!/bin/bash\necho active\n")
        self.assertEqual(self.run_shim("reboot"), [])
        self.assertEqual(self.done.returncode, 0)

    def test_leaves_a_login_without_hyprland_alone(self) -> None:
        self.assertEqual(self.run_shim("reboot", hyprland=""), ["omarchy <reboot>"])

    def test_nothing_it_runs_finds_the_shim_again(self) -> None:
        self.program(
            "omarchy/omarchy-system", f'#!/bin/bash\necho "$(type -P omarchy-system)" >>{self.folder}/log\n'
        )
        self.program("bin/omarchy-system", "#!/bin/bash\n")
        self.assertEqual(self.run_shim("suspend"), [f"{self.folder}/bin/omarchy-system"])

    def test_takes_omarchys_script_from_its_second_place_or_says_so(self) -> None:
        os.unlink(os.path.join(self.folder, "omarchy/omarchy-system"))
        self.program("usr/omarchy-system", self.record("second"))
        self.assertEqual(self.run_shim("suspend"), ["second <suspend>"])
        # A link to the shim itself would go round in circles.
        os.unlink(os.path.join(self.folder, "usr/omarchy-system"))
        os.symlink(self.shim, os.path.join(self.folder, "usr/omarchy-system"))
        self.assertEqual(self.run_shim("suspend"), [])
        self.assertEqual(self.done.returncode, 127)
        self.assertIn("missing", self.done.stderr)
