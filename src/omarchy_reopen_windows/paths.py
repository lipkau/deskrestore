"""Where everything lives. All of it belongs to the user."""

import os
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Paths:
    home: str
    registry: str
    state: str
    runtime: str

    @classmethod
    def from_environment(cls) -> Paths:
        home = os.path.expanduser("~")
        return cls(
            home=home,
            registry=os.path.join(
                _folder("XDG_CONFIG_HOME", home, ".config"), "omarchy-reopen-windows", "apps.toml"
            ),
            state=os.path.join(_folder("XDG_STATE_HOME", home, ".local/state"), "omarchy-reopen-windows"),
            runtime=_folder("XDG_RUNTIME_DIR", "/run/user", str(os.getuid())),
        )


def _folder(variable: str, base: str, default: str) -> str:
    """The XDG specification has a relative path ignored."""
    value = os.environ.get(variable, "")
    return value if os.path.isabs(value) else os.path.join(base, default)
