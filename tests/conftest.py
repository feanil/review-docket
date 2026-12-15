from dataclasses import dataclass
from pathlib import Path

import pytest


@dataclass(frozen=True)
class XdgDirs:
    config: Path
    data: Path


@pytest.fixture(autouse=True)
def xdg_dirs(tmp_path_factory, monkeypatch) -> XdgDirs:
    """Give every test base directories of its own.

    A configuration that names no data_dir or state_dir puts them under
    $XDG_DATA_HOME, and the configuration file is looked for under
    $XDG_CONFIG_HOME. Without this, a test that leaves them out would write
    into the data folder of whoever runs the tests.
    """
    root = tmp_path_factory.mktemp("xdg")
    dirs = XdgDirs(config=root / "config", data=root / "data")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(dirs.config))
    monkeypatch.setenv("XDG_DATA_HOME", str(dirs.data))
    monkeypatch.delenv("REVIEW_DOCKET_CONFIG", raising=False)
    return dirs


@pytest.fixture
def holders():
    """A folder for the sockets of terminal holders, which outlive whatever started them.

    Short, as a socket's path must be, which a test's own temporary folder is not. Any
    holder still running there afterwards is ended, and the folder removed.
    """
    import shutil
    import tempfile

    from review_docket.terminal import attach

    folder = Path(tempfile.mkdtemp(prefix="rd-", dir="/tmp"))
    yield folder
    for path in folder.glob("*.sock"):
        terminal = attach(path)
        if terminal is not None:
            terminal.end(patience=0.5)
    shutil.rmtree(folder, ignore_errors=True)
