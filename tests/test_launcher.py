"""Putting the app in the desktop's list of applications."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from review_docket import cli, launcher
from review_docket.launcher import LauncherError, carried_path, entry, exec_argument, start_command


@pytest.fixture(autouse=True)
def a_home_of_its_own(tmp_path, monkeypatch):
    """A home folder for each test, so that nothing here can write a Mac's app bundle into yours."""
    monkeypatch.setenv("HOME", str(tmp_path / "own-home"))


@pytest.fixture
def a_config(tmp_path):
    path = tmp_path / "project" / "config.toml"
    path.parent.mkdir()
    path.write_text("")
    return path


@pytest.mark.parametrize("argument, written", [
    ("/usr/bin/uv", "/usr/bin/uv"),
    ("--extra", "--extra"),
    ("PATH=/a/bin:/b/bin", "PATH=/a/bin:/b/bin"),
    ("/home/me/My Projects/docket", '"/home/me/My Projects/docket"'),
    ("100%", "100%%"),
    ("", '""'),
    ('say "hi"', '"say \\\\"hi\\\\""'),              # a quote inside quotes, then every backslash doubled
    ("$HOME/bin", '"\\\\$HOME/bin"'),
    ("back\\slash", '"back\\\\\\\\slash"'),           # one backslash takes four to say
    ("a;b", '"a;b"'),
])
def test_arguments_are_written_as_a_launcher_needs_them(argument, written):
    assert exec_argument(argument) == written


def test_an_argument_with_a_line_break_is_refused():
    with pytest.raises(LauncherError, match="line break"):
        exec_argument("two\nlines")


def test_the_command_goes_through_uv_from_a_checkout_and_straight_to_python_otherwise(tmp_path):
    project = tmp_path / "checkout"
    project.mkdir()
    (project / "pyproject.toml").write_text("")
    config = project / "config.toml"
    assert start_command(config, uv="/opt/uv", project=project) == [
        "/opt/uv", "run", "--project", str(project), "--extra", "desktop", "review-docket", "--config", str(config), "app",
    ]
    # No uv on this machine, or not a checkout: run the Python this was installed into.
    for uv, where in (("", project), ("/opt/uv", tmp_path / "elsewhere")):
        assert start_command(config, uv=uv, project=where) == [
            sys.executable, "-m", "review_docket.cli", "--config", str(config), "app",
        ]


def test_the_entry_carries_the_terminals_path_and_the_window_s_own_name(tmp_path):
    text = entry(["/opt/uv", "run", "review-docket", "app"], path="/home/me/.local/bin:/usr/bin", working_dir=tmp_path)
    lines = text.splitlines()
    assert lines[0] == "[Desktop Entry]"
    assert "Name=Review Docket" in lines and "Terminal=false" in lines and "Type=Application" in lines
    # A desktop starts applications with a shorter PATH than a terminal's; git, gh and claude have to be findable.
    assert "Exec=env PATH=/home/me/.local/bin:/usr/bin /opt/uv run review-docket app" in lines
    assert f"Path={tmp_path}" in lines
    # The window announces itself by this name, which is how the desktop knows the entry is the same application.
    assert "StartupWMClass=review-docket" in lines
    # The icon is a name in the desktop's icon theme, where install puts it; not a file in this checkout.
    assert "Icon=review-docket" in lines


def test_the_path_carried_along_is_the_terminals_own_with_each_folder_once():
    # Installed through `uv run`, the PATH arrives with uv's environment at the front, and a shell's often repeats itself.
    seen = "/proj/.venv/bin:/home/me/.local/bin:/usr/bin:/home/me/.local/bin::/snap/bin:/snap/bin"
    assert carried_path(seen, environment="/proj/.venv") == "/home/me/.local/bin:/usr/bin:/snap/bin"
    assert carried_path(seen, environment="") == "/proj/.venv/bin:/home/me/.local/bin:/usr/bin:/snap/bin"
    # Another project's environment further along is the terminal's own business and stays.
    assert carried_path("/other/.venv/bin:/usr/bin", environment="/proj/.venv") == "/other/.venv/bin:/usr/bin"


def test_a_virtual_environment_activated_in_the_terminal_is_left_out_too():
    # Activated for other work, as tutor's might be; its python and pip are no business of the app's sessions.
    seen = "/home/me/tutor/.venv/bin:/proj/.venv/bin:/home/me/.local/bin:/usr/bin"
    assert carried_path(seen, environment="/proj/.venv", activated="/home/me/tutor/.venv") == "/home/me/.local/bin:/usr/bin"
    # The same folder written with a trailing slash is the same folder.
    assert carried_path("/home/me/tutor/.venv/bin/:/usr/bin", environment="", activated="/home/me/tutor/.venv/") == "/usr/bin"


def test_install_leaves_out_the_environment_it_is_running_in(tmp_path, a_config, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "prefix", "/proj/.venv")
    monkeypatch.setattr(sys, "base_prefix", "/usr")
    env = {"XDG_DATA_HOME": str(tmp_path / "data"), "PATH": "/proj/.venv/bin:/usr/bin:/bin:/usr/bin"}
    assert "Exec=env PATH=/usr/bin:/bin " in launcher.install(a_config, environ=env).read_text()


def test_install_leaves_out_a_virtual_environment_activated_in_the_terminal(tmp_path, a_config, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "prefix", "/proj/.venv")
    monkeypatch.setattr(sys, "base_prefix", "/usr")
    env = {
        "XDG_DATA_HOME": str(tmp_path / "data"),
        "VIRTUAL_ENV": "/home/me/tutor/.venv",
        "PATH": "/proj/.venv/bin:/home/me/tutor/.venv/bin:/usr/bin:/bin",
    }
    assert "Exec=env PATH=/usr/bin:/bin " in launcher.install(a_config, environ=env).read_text()


def installed(data: Path) -> list[str]:
    """What is in a data folder, leaving out the index the desktop's own tool may write beside the launcher."""
    return sorted(str(path.relative_to(data)) for path in data.rglob("*") if path.is_file() and path.name != "mimeinfo.cache")


def test_install_writes_the_launcher_and_the_icon_where_the_desktop_looks_and_remove_takes_them_away(
    tmp_path, a_config, monkeypatch
):
    monkeypatch.setattr(sys, "platform", "linux")
    data = tmp_path / "data"
    env = {"XDG_DATA_HOME": str(data), "PATH": "/usr/bin:/bin"}
    written = launcher.install(a_config, environ=env)
    assert written == data / "applications" / "review-docket.desktop"
    text = written.read_text()
    assert f"--config {a_config}" in text and f"Path={a_config.parent}" in text
    assert "env PATH=/usr/bin:/bin " in text
    # The full drawing for any size, and the simpler one at each small size it was drawn for.
    assert installed(data) == [
        "applications/review-docket.desktop",
        "icons/hicolor/16x16/apps/review-docket.png",
        "icons/hicolor/22x22/apps/review-docket.png",
        "icons/hicolor/24x24/apps/review-docket.png",
        "icons/hicolor/32x32/apps/review-docket.png",
        "icons/hicolor/48x48/apps/review-docket.png",
        "icons/hicolor/scalable/apps/review-docket.svg",
    ]
    for where, source in launcher.theme_icons().items():
        assert (data / "icons" / "hicolor" / where).read_bytes() == source.read_bytes()

    assert launcher.remove(environ=env) == written
    assert installed(data) == []
    assert launcher.remove(environ=env) is None


def test_install_replaces_an_older_icon_and_remove_clears_one_left_without_its_launcher(tmp_path, a_config, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    data = tmp_path / "data"
    env = {"XDG_DATA_HOME": str(data), "PATH": "/usr/bin:/bin"}
    theme = data / "icons" / "hicolor"
    # A size this copy of the app has no drawing for, from an older one; and someone else's icon beside it.
    for old in (theme / "64x64" / "apps" / "review-docket.png", theme / "64x64" / "apps" / "another-app.png"):
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_bytes(b"old")
    launcher.install(a_config, environ=env)
    assert not (theme / "64x64" / "apps" / "review-docket.png").exists()
    assert (theme / "64x64" / "apps" / "another-app.png").read_bytes() == b"old"

    (data / "applications" / "review-docket.desktop").unlink()
    assert launcher.remove(environ=env) is None                # there was no launcher to take away...
    assert installed(data) == ["icons/hicolor/64x64/apps/another-app.png"]    # ...but its icon went all the same


def test_an_icon_cache_that_is_there_is_brought_up_to_date_and_none_is_made(tmp_path, a_config, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    ran = []
    monkeypatch.setattr(launcher, "_run", lambda tool, *arguments: ran.append([tool, *arguments]))
    data = tmp_path / "data"
    env = {"XDG_DATA_HOME": str(data), "PATH": "/usr/bin:/bin"}
    theme = data / "icons" / "hicolor"

    launcher.install(a_config, environ=env)
    assert ran == [["update-desktop-database", str(data / "applications")]]

    ran.clear()
    (theme / "icon-theme.cache").write_bytes(b"")
    launcher.remove(environ=env)
    assert ran == [
        ["update-desktop-database", str(data / "applications")],
        ["gtk-update-icon-cache", "--quiet", "--force", "--ignore-theme-index", str(theme)],
    ]


def test_a_real_icon_cache_learns_of_the_icon(tmp_path, a_config, monkeypatch):
    tool = shutil.which("gtk-update-icon-cache")
    if tool is None:
        pytest.skip("gtk-update-icon-cache is not installed")
    monkeypatch.setattr(sys, "platform", "linux")
    data = tmp_path / "data"
    theme = data / "icons" / "hicolor"
    # A cache made earlier, for another application's icon.
    (theme / "48x48" / "apps").mkdir(parents=True)
    shutil.copyfile(launcher.ICONS / "review-docket-48.png", theme / "48x48" / "apps" / "another-app.png")
    subprocess.run([tool, "--quiet", "--force", "--ignore-theme-index", str(theme)], check=True)
    assert b"review-docket" not in (theme / "icon-theme.cache").read_bytes()

    launcher.install(a_config, environ={"XDG_DATA_HOME": str(data), "PATH": "/usr/bin:/bin"})
    assert b"review-docket" in (theme / "icon-theme.cache").read_bytes()


def test_the_file_passes_the_desktops_own_validator(tmp_path, a_config, monkeypatch):
    validator = shutil.which("desktop-file-validate")
    if validator is None:
        pytest.skip("desktop-file-validate is not installed")
    monkeypatch.setattr(sys, "platform", "linux")
    # A folder with a space and a PATH with a dollar in it: the awkward cases for the Exec line.
    awkward = tmp_path / "my project"
    awkward.mkdir()
    config = awkward / "config.toml"
    config.write_text("")
    written = launcher.install(config, environ={"XDG_DATA_HOME": str(tmp_path / "data"), "PATH": "/usr/bin:/opt/$odd/bin"})
    checked = subprocess.run([validator, str(written)], capture_output=True, text=True)
    assert checked.returncode == 0, checked.stdout + checked.stderr
    assert f'--config "{config}"' in written.read_text()


def test_install_explains_what_it_cannot_do(tmp_path, a_config, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(LauncherError, match="no configuration file"):
        launcher.install(tmp_path / "missing.toml", environ={"XDG_DATA_HOME": str(tmp_path / "data")})
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(LauncherError, match="Linux desktops and Macs"):
        launcher.install(a_config, environ={"XDG_DATA_HOME": str(tmp_path / "data"), "HOME": str(tmp_path / "home")})
    assert not (tmp_path / "data").exists() and not (tmp_path / "home").exists()


def test_the_launcher_command_installs_and_removes(tmp_path, a_config, monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    assert cli.main(["--config", str(a_config), "launcher"]) == 0
    assert (tmp_path / "data" / "applications" / "review-docket.desktop").is_file()
    assert "now in your list of applications" in capsys.readouterr().out

    assert cli.main(["launcher", "--remove"]) == 0
    assert not (tmp_path / "data" / "applications" / "review-docket.desktop").exists()
    assert cli.main(["launcher", "--remove"]) == 0
    assert "was not in the list" in capsys.readouterr().out

    assert cli.main(["--config", str(tmp_path / "nowhere.toml"), "launcher"]) == 1
    assert "no configuration file" in capsys.readouterr().err


# ------------------------------------------------------------------ on a Mac


@pytest.fixture
def on_a_mac(tmp_path, monkeypatch):
    """A Mac, with a home of its own, and the Mac's tool for noticing apps written down instead of run."""
    monkeypatch.setattr(sys, "platform", "darwin")
    ran = []
    monkeypatch.setattr(launcher, "_run", lambda tool, *arguments: ran.append([tool, *arguments]))
    return {"HOME": str(tmp_path / "home"), "PATH": "/usr/bin:/bin"}, ran


def test_the_macs_icon_is_in_the_package():
    assert launcher.MAC_ICON.read_bytes()[:4] == b"icns"


def test_on_a_mac_install_writes_an_app_bundle_and_remove_takes_it_away(tmp_path, a_config, on_a_mac):
    import plistlib

    env, ran = on_a_mac
    bundle = launcher.install(a_config, environ=env)
    assert bundle == tmp_path / "home" / "Applications" / "Review Docket.app"
    info = plistlib.loads((bundle / "Contents" / "Info.plist").read_bytes())
    assert info["CFBundleName"] == "Review Docket" and info["CFBundleIdentifier"] == launcher.BUNDLE_ID
    assert info["CFBundlePackageType"] == "APPL" and info["NSHighResolutionCapable"] is True
    # Apple's chips first: a script left to the Mac runs as Intel's, and Qt's web helper with it (see ARCHITECTURES).
    assert info["LSArchitecturePriority"] == ["arm64", "x86_64"]
    program = bundle / "Contents" / "MacOS" / info["CFBundleExecutable"]
    assert program.stat().st_mode & 0o111                               # it can be run
    script = program.read_text()
    assert script.startswith("#!/bin/sh\n") and f"cd {a_config.parent}" in script and "PATH=/usr/bin:/bin" in script
    assert f"--config {a_config} app" in script and "\nexec " in script
    assert (bundle / "Contents" / "Resources" / f"{info['CFBundleIconFile']}.icns").read_bytes() == launcher.MAC_ICON.read_bytes()
    assert ran == [[launcher.LSREGISTER, "-f", str(bundle)]]          # Spotlight, Launchpad and the Dock hear of it at once

    assert launcher.install(a_config, environ=env) == bundle           # written again over its old self
    assert launcher.remove(environ=env) == bundle
    assert not bundle.exists() and ran[-1] == [launcher.LSREGISTER, "-u", str(bundle)]
    assert launcher.remove(environ=env) is None


def test_on_a_mac_an_app_of_that_name_that_it_did_not_write_is_left_alone(tmp_path, a_config, on_a_mac):
    import plistlib

    env, _ran = on_a_mac
    someone_elses = tmp_path / "home" / "Applications" / "Review Docket.app"
    (someone_elses / "Contents").mkdir(parents=True)
    (someone_elses / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.example.other"}))
    with pytest.raises(LauncherError, match="did not write"):
        launcher.install(a_config, environ=env)
    with pytest.raises(LauncherError, match="not one this wrote"):
        launcher.remove(environ=env)
    assert plistlib.loads((someone_elses / "Contents" / "Info.plist").read_bytes()) == {"CFBundleIdentifier": "com.example.other"}


def test_the_bundles_program_starts_the_command_from_its_folder_with_its_path(tmp_path):
    """Run as a shell runs it, with a folder and a PATH that need quoting."""
    folder = tmp_path / "my project's"
    folder.mkdir()
    path = "/usr/bin:/bin:/opt/$odd dir"
    script = tmp_path / "program"
    script.write_text(launcher.bundle_script(["/bin/sh", "-c", 'echo "$0|$PWD|$PATH"', "it's here"], path=path, working_dir=folder))
    said = subprocess.run(["/bin/sh", str(script)], capture_output=True, text=True, env={}, check=True).stdout.strip()
    assert said == f"it's here|{folder.resolve()}|{path}"


def test_the_launcher_command_on_a_mac(tmp_path, a_config, on_a_mac, monkeypatch, capsys):
    env, _ran = on_a_mac
    monkeypatch.setenv("HOME", env["HOME"])
    assert cli.main(["--config", str(a_config), "launcher"]) == 0
    assert "now in your Applications folder" in capsys.readouterr().out
    assert cli.main(["launcher", "--remove"]) == 0
    assert cli.main(["launcher", "--remove"]) == 0
    assert "was not in your Applications folder" in capsys.readouterr().out


def test_a_review_docket_run_by_uvx_will_not_write_a_launcher_that_uv_would_take_away(tmp_path, a_config, monkeypatch):
    """uvx runs it from uv's cache, which uv clears: the launcher would be left starting nothing."""
    cache = tmp_path / "uv-cache"
    assert launcher.in_uvs_cache(str(cache / "archive-v0" / "abc"), environ={"UV_CACHE_DIR": str(cache)})
    assert not launcher.in_uvs_cache(str(tmp_path / "tools" / "review-docket"), environ={"UV_CACHE_DIR": str(cache)})
    # Asked of uv itself when nothing says where its cache is.
    said = tmp_path / "said-by-uv"
    monkeypatch.setattr(launcher.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=f"{said}\n"))
    assert launcher.in_uvs_cache(str(said / "archive-v0" / "abc"), environ={}, uv="/opt/uv")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(launcher, "start_command", lambda config_path: [sys.executable, "-m", "review_docket.cli", "app"])
    monkeypatch.setattr(launcher, "in_uvs_cache", lambda **_: True)
    with pytest.raises(LauncherError, match="uv's cache"):
        launcher.install(a_config, environ={"XDG_DATA_HOME": str(tmp_path / "data")})
    assert not (tmp_path / "data").exists()
