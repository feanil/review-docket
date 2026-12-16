"""Your own notes on a pull request: what you write in its Notes tab, kept as a Markdown file.

Each pull request has one file, pr-<number>-my-notes.md, in the folder that Claude's notes and drafts for the
same pull request go in: <notes folder>/<repository name>/. You can open it in your own editor, and a session
started there can read it. The notes folder goes by whether the pull request is sensitive, as Claude's do:
notes_dir for most, and for sensitive ones a folder that never leaves this machine. With no notes_dir set,
every pull request's notes stay in that local folder, and setting it later leaves them there.

The Notes tab saves as you type, and the file can change under it: in your editor, from another machine your
notes folder is shared with, or by Claude. So each save names the version of the file it was written over,
and is refused if the file has changed since. Nothing is written over unseen.

Notes left empty are no file at all.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path

from .config import Config

SUFFIX = "-my-notes.md"
MOST = 1_000_000            # characters: the longest notes a save may hold
_SAFE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
# Read, compare and write as one step, so that two saves of the same notes cannot both pass the check.
_lock = threading.Lock()
# The page that last wrote each file, the version it wrote and the number of its save: see write_notes. Kept
# only while the app runs.
_written: dict[Path, tuple[str, str, int]] = {}


@dataclass(frozen=True)
class Notes:
    text: str
    version: str             # names what the file holds; "" for no file
    path: Path


class NotesChanged(Exception):
    """The file changed after the save's page last read it. `current` is what it holds now."""

    def __init__(self, current: Notes) -> None:
        super().__init__("These notes have changed since they were loaded.")
        self.current = current


def notes_folder(config: Config, *, sensitive: bool) -> Path:
    """The folder that holds pull requests' notes, one folder in it for each repository.

    It is the folder Claude's review notes go in. With no notes_dir set, it is the one that holds sensitive
    pull requests' review notes, which never leaves this machine.
    """
    return config.notes_dir_for(sensitive=sensitive) or config.sessions.sensitive_notes_dir or config.data_dir / "notes"


def notes_path(config: Config, repo: str, number: int, *, sensitive: bool) -> Path:
    """Where a pull request's notes are kept: beside Claude's notes and drafts for it."""
    owner, _, name = repo.partition("/")
    if not (_SAFE_NAME.fullmatch(owner) and _SAFE_NAME.fullmatch(name)) or int(number) < 1:
        raise ValueError(f"Not a pull request reference: {repo}#{number}")
    return notes_folder(config, sensitive=sensitive) / name / f"pr-{int(number)}{SUFFIX}"


def notes_file(config: Config, repo: str, number: int, *, sensitive: bool) -> Path:
    """Where a pull request's notes are, or will be once written, as a review is told: see _settled."""
    with _lock:
        return _settled(config, repo, number, sensitive)


def read_notes(config: Config, repo: str, number: int, *, sensitive: bool) -> Notes:
    """A pull request's notes as the file has them now. No file is empty notes."""
    with _lock:
        return _read(_settled(config, repo, number, sensitive))


def write_notes(
    config: Config, repo: str, number: int, *, sensitive: bool, text: str, base: str, writer: str = "", sequence: int = 0
) -> Notes:
    """Save a pull request's notes over the version named `base`, and say what the file holds now.

    Raises NotesChanged if the file holds something else by now, unless what it holds is what `writer`, the
    page saving, wrote there last: a save sent before that one's answer came back names the version before
    it, and nobody else has changed the file since. A page numbers its saves in `sequence`; one that arrives
    after a later one from the same page is too late, and writes nothing. Empty notes take the file away.
    """
    if len(text) > MOST:
        raise ValueError("These notes are too long to save.")
    with _lock:
        path = _settled(config, repo, number, sensitive)
        current = _read(path)
        last = _written.get(path) if writer else None
        if last is not None and last[0] == writer and sequence <= last[2]:
            return current
        ours = last is not None and last[:2] == (writer, current.version)
        if current.version != base and not ours:
            raise NotesChanged(current)
        if text.strip():
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(f".{path.name}.tmp")
            temporary.write_bytes(text.encode("utf-8"))
            os.replace(temporary, path)
        else:
            path.unlink(missing_ok=True)
        saved = _read(path)
        if writer:
            _written[path] = (writer, saved.version, sequence)
        return saved


def _settled(config: Config, repo: str, number: int, sensitive: bool) -> Path:
    """Where a pull request's notes are, allowing for its sensitivity having changed since they were written.

    A repository can go private or public. The notes of a pull request that has become sensitive move to the
    folder that stays on this machine. Those written while a pull request was sensitive stay there when it stops
    being so: the app never moves them anywhere that is shared. Nothing moves over notes already in place.
    """
    path = notes_path(config, repo, number, sensitive=sensitive)
    other = notes_path(config, repo, number, sensitive=not sensitive)
    if other == path or path.exists() or not other.exists():
        return path
    if not sensitive:
        return other
    path.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(other, path)
    return path


def _read(path: Path) -> Notes:
    try:
        held = path.read_bytes()
    except FileNotFoundError:
        return Notes("", "", path)
    return Notes(held.decode("utf-8", errors="replace"), _version(held), path)


def _version(held: bytes) -> str:
    return hashlib.sha256(held).hexdigest()[:20]
