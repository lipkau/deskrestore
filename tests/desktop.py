"""Made-up desktops for tests."""

from omarchy_reopen_windows.snapshot import Monitor, Snapshot, Terminal, Window, Workspace

SCREEN = Monitor("TEST-1", 1920, 1080)


def window(app: str, workspace: str = "1", **changes: object) -> Window:
    values: dict[str, object] = {
        "x": 0,
        "y": 0,
        "width": 800,
        "height": 600,
        "floating": False,
        "pinned": False,
        "fullscreen": 0,
        "focus_rank": 0,
        "column": None,
        "row": None,
        "terminal": None,
    }
    return Window(app=app, workspace=workspace, **{**values, **changes})  # type: ignore[arg-type]


def workspace(name: str = "1", layout: str = "dwindle", **changes: object) -> Workspace:
    values: dict[str, object] = {"monitor": SCREEN.name, "shown": False, "columns": (), "focus": None}
    return Workspace(name=name, layout=layout, **{**values, **changes})  # type: ignore[arg-type]


def desktop(*apps: str) -> Snapshot:
    """One window of each app, all on workspace 1."""
    return Snapshot((SCREEN,), (workspace(),), tuple(window(app) for app in apps))


FULL = Snapshot(
    (SCREEN,),
    (
        workspace("1", "scrolling", shown=True, columns=(0.5, 0.75), focus=2),
        workspace("special:notes"),
    ),
    (
        window("foot", column=0, row=0, terminal=Terminal("/home/user/a 'quoted' folder", "nvim")),
        window("foot", column=0, row=1, y=600, focus_rank=2, terminal=Terminal(None, None)),
        window("brave", column=1, row=0, x=-40, focus_rank=1),
        window("vscode", "special:notes", floating=True, pinned=True, fullscreen=2, focus_rank=3),
    ),
)
