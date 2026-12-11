"""Putting the app in the desktop's list of applications."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from review_docket import cli, launcher
from review_docket.launcher import LauncherError, carried_path, entry, exec_argument, start_command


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
    icon = next(line for line in lines if line.startswith("Icon="))[5:]
    assert Path(icon).is_file() and icon.endswith("icon.svg")


def test_the_path_carried_along_is_the_terminals_own_with_each_folder_once():
    # Installed through `uv run`, the PATH arrives with uv's environment at the front, and a shell's often repeats itself.
    seen = "/proj/.venv/bin:/home/me/.local/bin:/usr/bin:/home/me/.local/bin::/snap/bin:/snap/bin"
    assert carried_path(seen, environment="/proj/.venv") == "/home/me/.local/bin:/usr/bin:/snap/bin"
    assert carried_path(seen, environment="") == "/proj/.venv/bin:/home/me/.local/bin:/usr/bin:/snap/bin"
    # Another project's environment further along is the terminal's own business and stays.
    assert carried_path("/other/.venv/bin:/usr/bin", environment="/proj/.venv") == "/other/.venv/bin:/usr/bin"


def test_install_leaves_out_the_environment_it_is_running_in(tmp_path, a_config, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "prefix", "/proj/.venv")
    monkeypatch.setattr(sys, "base_prefix", "/usr")
    env = {"XDG_DATA_HOME": str(tmp_path / "data"), "PATH": "/proj/.venv/bin:/usr/bin:/bin:/usr/bin"}
    assert "Exec=env PATH=/usr/bin:/bin " in launcher.install(a_config, environ=env).read_text()


def test_install_writes_one_file_where_the_desktop_looks_and_remove_takes_it_away(tmp_path, a_config, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    env = {"XDG_DATA_HOME": str(tmp_path / "data"), "PATH": "/usr/bin:/bin"}
    written = launcher.install(a_config, environ=env)
    assert written == tmp_path / "data" / "applications" / "review-docket.desktop"
    text = written.read_text()
    assert f"--config {a_config}" in text and f"Path={a_config.parent}" in text
    assert "env PATH=/usr/bin:/bin " in text
    assert sorted(path.name for path in (tmp_path / "data").rglob("*") if path.is_file()) in (
        ["review-docket.desktop"], ["mimeinfo.cache", "review-docket.desktop"],      # the second is the desktop's own index
    )

    assert launcher.remove(environ=env) == written
    assert not written.exists()
    assert launcher.remove(environ=env) is None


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
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(LauncherError, match="On a Mac"):
        launcher.install(a_config, environ={"XDG_DATA_HOME": str(tmp_path / "data")})
    assert not (tmp_path / "data").exists()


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
