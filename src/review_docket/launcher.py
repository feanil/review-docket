"""Put Review Docket in the desktop's list of applications.

On a Linux desktop (GNOME, KDE and the rest) an application is listed when there
is a small text file describing it in a folder the desktop watches. This module
writes that file. It records how to start the desktop window from where the app
is installed now, so it has to be written again if the project folder moves.

The window gives the desktop the same name as the file ("review-docket"), which
is how a running window is matched to its entry: one icon, not two.

The icon goes in the desktop's icon theme, under that same name. It is an SVG for
any size, and a simpler drawing as a PNG for each small size, which the desktop
uses where the size matches; an entry that named one file could only have the
SVG. The files are copies, so the icon stays put if the project folder moves.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

NAME = "review-docket"
# The app's icon, as the desktop window and the web pages use it too. See icons/build_icons.py.
ICONS = Path(__file__).parent / "static" / "icons"
# Characters that make an argument need quoting on a launcher's Exec line.
RESERVED = set(" \t\n\"'\\><~|&;$*?#()`")


class LauncherError(Exception):
    """The launcher could not be written. The message is for the user."""


def data_home(environ: dict[str, str] | None = None) -> Path:
    """The folder that holds this user's own launchers and icons."""
    env = os.environ if environ is None else environ
    return Path(env.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


def applications_dir(environ: dict[str, str] | None = None) -> Path:
    """Where this user's own launchers live."""
    return data_home(environ) / "applications"


def icon_theme_dir(environ: dict[str, str] | None = None) -> Path:
    """Where this user's own icons live: the theme every other theme falls back to."""
    return data_home(environ) / "icons" / "hicolor"


def small_icons() -> dict[int, Path]:
    """The icon's PNGs, each drawn for one small size, by that size in pixels."""
    found = {}
    for png in ICONS.glob(f"{NAME}-*.png"):
        size = png.stem.rpartition("-")[2]
        if size.isdigit():
            found[int(size)] = png
    return dict(sorted(found.items()))


def theme_icons() -> dict[str, Path]:
    """Where each of the icon's files goes in an icon theme's folder, and the file."""
    placed = {f"scalable/apps/{NAME}.svg": ICONS / f"{NAME}.svg"}
    placed.update({f"{size}x{size}/apps/{NAME}.png": png for size, png in small_icons().items()})
    return placed


def exec_argument(argument: str) -> str:
    """Write one argument the way a launcher's Exec line needs it.

    Three layers apply, innermost first: a percent sign is a field code unless
    doubled; an argument with a reserved character goes in double quotes, with a
    backslash before a quote, backtick, dollar or backslash inside it; and a
    backslash in any launcher value is itself written twice.
    """
    if "\n" in argument or "\r" in argument:
        raise LauncherError("A launcher cannot hold a path or setting with a line break in it.")
    argument = argument.replace("%", "%%")
    if argument and not set(argument) & RESERVED:
        return argument
    quoted = "".join("\\" + char if char in '"`$\\' else char for char in argument)
    return '"' + quoted.replace("\\", "\\\\") + '"'


def start_command(config_path: Path, *, uv: str | None = None, project: Path | None = None) -> list[str]:
    """The command that opens the desktop window, with nothing left to a shell's settings.

    From a checkout, it goes through uv, which also makes sure the desktop extra is
    installed each time. Otherwise it runs this Python directly.
    """
    project = Path(__file__).resolve().parents[2] if project is None else project
    uv = shutil.which("uv") if uv is None else uv
    if uv and (project / "pyproject.toml").is_file():
        return [uv, "run", "--project", str(project), "--extra", "desktop", NAME, "--config", str(config_path), "app"]
    return [sys.executable, "-m", "review_docket.cli", "--config", str(config_path), "app"]


def carried_path(path: str, *, environment: str | None = None, activated: str | None = None) -> str:
    """The PATH to hand the app: the terminal's own, with each folder said once.

    `uv run` puts its environment's folder at the front for whatever it runs, and
    the launcher is usually installed that way. That entry is uv's, not the
    terminal's, and uv adds it again every time the app starts; so it is left out.

    So is the folder of a virtual environment activated in the terminal
    (`activated`, from $VIRTUAL_ENV). It is there for whatever the terminal was
    being used for, not for this app, and left in, its python and pip would come
    first in every Claude session the app starts.
    """
    if environment is None:
        environment = sys.prefix if sys.prefix != sys.base_prefix else ""
    left_out = {os.path.normpath(Path(env) / "bin") for env in (environment, activated) if env}
    kept: list[str] = []
    for folder in path.split(os.pathsep):
        if folder and os.path.normpath(folder) not in left_out and folder not in kept:
            kept.append(folder)
    return os.pathsep.join(kept)


def entry(command: list[str], *, path: str, working_dir: Path) -> str:
    """The launcher file's contents.

    `path` is the PATH the app is started with. A desktop starts applications with
    a shorter one than a terminal has, and this app needs git, gh and claude; so it
    carries along the PATH of the terminal that installed it.
    """
    line = " ".join(exec_argument(part) for part in ["env", f"PATH={path}", *command])
    value = lambda text: str(text).replace("\\", "\\\\")       # noqa: E731 - the escape every string value takes
    return "\n".join(
        [
            "[Desktop Entry]",
            "Type=Application",
            "Name=Review Docket",
            "GenericName=Pull Request Tracker",
            "Comment=Pull requests waiting on you, with GitHub beside the list",
            f"Exec={line}",
            f"Path={value(working_dir)}",
            f"Icon={NAME}",                   # a name in the icon theme, not a file; see install
            "Terminal=false",
            "Categories=Development;",
            "Keywords=GitHub;pull request;review;code review;",
            "StartupNotify=true",
            f"StartupWMClass={NAME}",
            "",
        ]
    )


def install(config_path: Path, *, environ: dict[str, str] | None = None) -> Path:
    """Write the launcher, and return where it was written."""
    if sys.platform != "linux":
        raise LauncherError("The launcher is for Linux desktops. On a Mac, start the window with `review-docket app`.")
    env = os.environ if environ is None else environ
    config_path = config_path.resolve()
    if not config_path.is_file():
        raise LauncherError(f"There is no configuration file at {config_path} for the launcher to use.")
    folder = applications_dir(env)
    target = folder / f"{NAME}.desktop"
    theme = icon_theme_dir(env)
    path = carried_path(env.get("PATH", os.defpath), activated=env.get("VIRTUAL_ENV"))
    text = entry(start_command(config_path), path=path, working_dir=config_path.parent)
    try:
        _remove_icons(theme)                      # a size an older copy had and this one does not
        for where, source in theme_icons().items():
            (theme / where).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, theme / where)
        folder.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        target.chmod(0o644)
    except OSError as error:
        raise LauncherError(f"Could not write {error.filename or target}: {error.strerror or error}") from error
    _refresh(folder, theme)
    return target


def remove(*, environ: dict[str, str] | None = None) -> Path | None:
    """Take the launcher away again. Returns where it was, or None if there was none."""
    folder = applications_dir(environ)
    target = folder / f"{NAME}.desktop"
    theme = icon_theme_dir(environ)
    found = target.is_file()
    try:
        icons = _remove_icons(theme)
        if found:
            target.unlink()
    except OSError as error:
        raise LauncherError(f"Could not remove {error.filename or target}: {error.strerror or error}") from error
    if found or icons:
        _refresh(folder, theme)
    return target if found else None


def _remove_icons(theme: Path) -> int:
    """Take this app's icon out of an icon theme's folder, at every size. Returns how many files went."""
    gone = 0
    for icon in theme.glob(f"*/apps/{NAME}.*"):
        icon.unlink()
        gone += 1
    return gone


def _refresh(folder: Path, theme: Path) -> None:
    """Nudge the desktop to reread its launchers and icons. It usually notices unaided; this is belt and braces.

    An icon theme's folder may hold a cache of what is in it, and a desktop can
    trust that over the folder; so a cache that is there is brought up to date.
    Without one the desktop reads the folder itself, and none is made.
    """
    _run("update-desktop-database", str(folder))
    if (theme / "icon-theme.cache").is_file():
        _run("gtk-update-icon-cache", "--quiet", "--force", "--ignore-theme-index", str(theme))


def _run(tool: str, *arguments: str) -> None:
    """Run one of the desktop's own tools if it is installed, and carry on whatever it says."""
    found = shutil.which(tool)
    if found:
        try:
            subprocess.run([found, *arguments], capture_output=True, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError):
            pass
