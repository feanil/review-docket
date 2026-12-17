"""Claude sessions in a terminal that a page can draw.

Once a review's first pass has finished, the session can be carried on by hand.
The Claude desktop app is one place to do that; this is the other. Claude Code
runs on a pseudo-terminal, exactly as it would in a terminal window, and a page
beside the list draws what it prints and sends back what is typed.

The terminal belongs to a holder (holder.py): a small process of its own, started
detached for each session, which outlives the app. The app connects to it, and
passes what it prints on to the pages showing it. A page that is reloaded, or a pane
that is closed to make room, comes back to the same terminal and is sent what it
missed, and so does the app itself when it is closed and started again: it finds
the holders still running and joins them. Claude carries on meanwhile, mid-turn or
waiting for you.

The terminal ends when it is told to (the page's own button, or handing the session
to the desktop app), or when Claude Code exits. Closing the app lets go of it and no
more. Logging out or shutting down ends it, as it ends everything else.

A session is open in one place at a time. Handing it to the desktop app ends the
terminal first.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

from . import claude
from .holder import END, EXIT, HELLO, INPUT, OUTPUT, PROTOCOL, SIZE, Frames, Modes, frame
from .sessions import SessionError, SessionManager

KEPT_OUTPUT = 1_000_000      # bytes of output kept, to redraw a page that comes to a terminal late
READ_SIZE = 65_536
SMALLEST = (20, 5)           # columns and rows: a terminal any narrower is a page still finding its size
LARGEST = (500, 200)
DEFAULT = (100, 30)

# A socket's path is limited: 103 bytes on macOS, 107 on Linux. A little is kept back.
SOCKET_ROOM = 100
SOCKET_NAME = 16 + len(".sock")
STARTING = 15.0              # seconds a holder may take to start
REACHING = 5.0               # seconds to wait for a holder to answer


def a_size(cols, rows) -> tuple[int, int]:
    """A terminal size worth setting, from whatever a page sent."""
    def within(value, least: int, most: int, otherwise: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            return otherwise
        return min(max(value, least), most)

    return within(cols, SMALLEST[0], LARGEST[0], DEFAULT[0]), within(rows, SMALLEST[1], LARGEST[1], DEFAULT[1])


# ----------------------------------------------------------------- where holders listen


def holders_dir(data_dir: Path) -> Path:
    """The folder the holders' sockets go in: under data_dir, unless that is too deep for a socket's path.

    Then it is a private folder in the system's temporary one, named for data_dir, so that
    two configurations on one machine still have a folder each.
    """
    preferred = data_dir / "terminals"
    if len(os.fsencode(preferred)) + 1 + SOCKET_NAME <= SOCKET_ROOM:
        return preferred
    named = hashlib.sha256(os.fsencode(data_dir)).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / f"review-docket-{os.getuid()}" / named


def socket_path(folder: Path, session_id: str) -> Path:
    """Where a session's holder listens. Named for the session, but short, and naming nothing."""
    return folder / f"{hashlib.sha256(session_id.encode()).hexdigest()[:16]}.sock"


def _private(folder: Path) -> None:
    """Make the folder if need be, and see that it is this user's alone. A socket there takes typing into Claude."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = Path(tempfile.gettempdir())
    # In the temporary folder, anyone could have made either folder first.
    for each in (folder, folder.parent) if folder.parent.parent == temporary else (folder,):
        info = os.lstat(each)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise SessionError(f"{each} is not a folder of yours, so terminals cannot be kept there.")
        if info.st_mode & 0o077:
            os.chmod(each, 0o700)


# --------------------------------------------------------------- starting and joining


def start_holder(
    command: list[str], *, cwd: Path, env: dict[str, str], cols: int, rows: int, path: Path, session_id: str,
) -> None:
    """Start a holder that runs a command on a terminal of its own, and return once it is listening at `path`.

    Raises OSError if it could not be started, and SessionError if it started and said it could not go on.
    """
    holder = subprocess.Popen(
        [
            sys.executable, "-I", "-m", "review_docket.holder", "--socket", str(path), "--session", session_id,
            "--cols", str(cols), "--rows", str(rows), "--keep", str(KEPT_OUTPUT), "--", *command,
        ],
        cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        start_new_session=True, close_fds=True,
    )
    said = b""
    deadline = time.monotonic() + STARTING
    try:
        reading = holder.stdout.fileno()
        while b"\n" not in said and time.monotonic() < deadline:
            if claude.readable(reading, 0.25):
                more = os.read(reading, 4096)
                if not more:
                    break
                said += more
    finally:
        holder.stdout.close()
        try:
            holder.wait(timeout=STARTING)      # the first of it leaves at once, leaving the holder to the system
        except subprocess.TimeoutExpired:
            holder.kill()
            holder.wait()
    lines = said.decode(errors="replace").strip().splitlines()
    if lines and lines[-1].startswith("ready "):
        return
    why = lines[-1].removeprefix("error ") if lines else "it said nothing"
    raise SessionError(f"Could not start a terminal for Claude Code: {why}")


def attach(path: Path, session_id: str | None = None, on_exit=None) -> Terminal | None:
    """Join the holder listening at `path`. Returns None if none is there, and takes away a socket left by one gone.

    With `session_id`, a holder for any other session is left alone, and None returned. One
    from a version of the app that speaks differently is ended, since it cannot be joined.
    """
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(REACHING)
    try:
        sock.connect(str(path))
    except (FileNotFoundError, ConnectionRefusedError):
        sock.close()
        _forget(path)
        return None
    except OSError:
        sock.close()
        return None
    try:
        hello, backlog, frames, early = _greeting(sock)
    except (OSError, ValueError):
        sock.close()
        return None
    if session_id is not None and hello.get("session") != session_id:
        sock.close()
        return None
    if hello.get("protocol") != PROTOCOL:
        try:
            sock.sendall(frame(END, json.dumps({"patience": 2.0}).encode()))
        except OSError:
            pass
        sock.close()
        return None
    sock.settimeout(None)
    return Terminal(hello, sock, backlog, frames, early, on_exit)


def _greeting(sock: socket.socket) -> tuple[dict, bytes, Frames, list[tuple[bytes, bytes]]]:
    """Read what a holder says first: who it is, and what it kept.

    Returns those, the reader for what follows, and anything it said in the same breath.
    """
    frames = Frames()
    heard: list[tuple[bytes, bytes]] = []
    while len(heard) < 2:
        data = sock.recv(READ_SIZE)
        if not data:
            raise ValueError("the holder went before it said who it is")
        heard += frames.feed(data)
    (first, about), (second, backlog) = heard[:2]
    if first != HELLO or second != OUTPUT:
        raise ValueError("the holder did not say who it is")
    hello = json.loads(about)
    if not isinstance(hello, dict):
        raise ValueError("the holder did not say who it is")
    return hello, backlog, frames, heard[2:]


def _forget(path: Path) -> None:
    """Take away a socket nobody listens at: its holder was ended by something other than its command exiting."""
    try:
        if stat.S_ISSOCK(os.lstat(path).st_mode):
            os.unlink(path)
    except OSError:
        pass


class Terminal:
    """A session's terminal, as the app sees it: a holder's connection, what it has printed, and who is watching it."""

    def __init__(
        self, hello: dict, sock: socket.socket, backlog: bytes, frames: Frames, early=(), on_exit=None,
    ) -> None:
        self.session_id = str(hello.get("session"))
        self.pid = int(hello.get("pid") or 0)          # the holder
        self.child = int(hello.get("child") or 0)      # Claude Code, leading a process group of its own
        self.exit_code: int | None = None
        size = hello.get("size")
        self.size = a_size(*size) if isinstance(size, list) and len(size) == 2 else DEFAULT
        self._sock = sock
        self._frames = frames
        self._early = list(early)
        self._state = threading.Lock()        # what was printed, and who is watching
        self._hands = threading.Lock()        # sending to the holder
        self._kept: deque[bytes] = deque([backlog]) if backlog else deque()
        self._kept_size = len(backlog)
        # The modes the command has set, said again first once the start of what is kept is gone: see holder.Modes.
        # What a holder kept may have lost its start already, and says them again itself.
        self._modes = Modes()
        self._modes.take(backlog)
        self._trimmed = False
        self._watchers: list = []
        self._on_exit = on_exit
        self._ended = False
        self._done = threading.Event()
        threading.Thread(target=self._read, daemon=True, name="review-docket-terminal").start()

    @property
    def alive(self) -> bool:
        return not self._ended

    def _read(self) -> None:
        """Pass on what the command prints until it exits, or until the app lets go of it."""
        try:
            for kind, payload in self._early:
                self._heard(kind, payload)
            while True:
                data = self._sock.recv(READ_SIZE)
                if not data:
                    break
                for kind, payload in self._frames.feed(data):
                    self._heard(kind, payload)
        except (OSError, ValueError):
            pass
        with self._hands:
            self._sock.close()
        with self._state:
            self._ended = True
            watchers = list(self._watchers)
        for tell in watchers:
            tell(None)
        self._done.set()
        if self._on_exit:
            self._on_exit(self)

    def _heard(self, kind: bytes, payload: bytes) -> None:
        if kind == OUTPUT:
            self._printed(payload)
        elif kind == EXIT:
            try:
                code = json.loads(payload).get("code")
            except (ValueError, AttributeError):
                code = None
            self.exit_code = code if isinstance(code, int) else -1

    def _printed(self, data: bytes) -> None:
        with self._state:
            self._modes.take(data)
            self._kept.append(data)
            self._kept_size += len(data)
            while self._kept_size > KEPT_OUTPUT and len(self._kept) > 1:
                self._kept_size -= len(self._kept.popleft())
                self._trimmed = True
            watchers = list(self._watchers)
        for tell in watchers:
            tell(data)

    def watch(self, tell) -> tuple[bytes, bool]:
        """Start hearing what is printed. Returns everything kept from before, and whether it is still running.

        `tell` is called from another thread with each piece of output, and with None
        once the command has exited. Nothing is told twice or missed in between. If the
        command has exited already, `tell` is never called.
        """
        with self._state:
            if not self._ended:
                self._watchers.append(tell)
            kept = (self._modes.said() if self._trimmed else b"") + b"".join(self._kept)
            return kept, not self._ended

    def unwatch(self, tell) -> None:
        with self._state:
            if tell in self._watchers:
                self._watchers.remove(tell)

    def _send(self, data: bytes) -> None:
        with self._hands:
            if self._ended:
                return
            try:
                self._sock.sendall(data)
            except OSError:
                pass

    def write(self, data: bytes) -> None:
        """Type into it. Waits if the holder is slow to read, so call it off the event loop."""
        if data:
            self._send(frame(INPUT, data))

    def resize(self, cols: int, rows: int) -> None:
        size = a_size(cols, rows)
        if self._ended or size == self.size:
            return
        self.size = size
        self._send(frame(SIZE, struct.pack("!HH", *size)))

    def end(self, patience: float = 4.0) -> None:
        """End the command the way closing a terminal window would: hang up, then insist. Waits until it has gone.

        The holder does the insisting, so that it is done even if the app goes meanwhile.
        """
        self._send(frame(END, json.dumps({"patience": patience}).encode()))
        if self._done.wait(patience + 7.0):
            return
        # The holder has stopped answering. Do what it would have done, and let go of it.
        for pid, kill in ((self.child, os.killpg), (self.pid, os.kill)):
            if pid > 0:
                try:
                    kill(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
        self.let_go()

    def let_go(self) -> None:
        """Stop listening to it, and leave it running: what the app does when it closes."""
        with self._hands:
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self._done.wait(3.0)


class TerminalManager:
    """The terminals that are open: at most one for a session."""

    def __init__(self, sessions: SessionManager, holders: Path, *, spawn=start_holder, which=shutil.which) -> None:
        self._sessions = sessions
        self._holders = holders
        self._spawn = spawn
        self._which = which
        self._lock = threading.Lock()
        self._open: dict[str, Terminal] = {}
        self._typing: dict[str, set] = {}      # the pages whose terminal for a session has the keyboard right now
        self.revision = 0            # goes up whenever a terminal opens or closes, so pages know to redraw

    def adopt(self) -> frozenset[str]:
        """Join the terminals left running when the app last closed. Returns their sessions."""
        found = set()
        try:
            sockets = sorted(self._holders.glob("*.sock"))
        except OSError:
            sockets = []
        with self._lock:
            for path in sockets:
                terminal = attach(path, on_exit=self._gone)
                if terminal is None:
                    continue
                if socket_path(self._holders, terminal.session_id) != path or terminal.session_id in self._open:
                    terminal.let_go()           # not one of ours to keep
                    continue
                self._open[terminal.session_id] = terminal
                found.add(terminal.session_id)
            if found:
                self.revision += 1
        return frozenset(found)

    def _find(self, session_id: str) -> Terminal | None:
        """The session's terminal, joining its holder if it has one this app has not joined yet. Hold the lock."""
        terminal = self._open.get(session_id)
        if terminal is not None and terminal.alive:
            return terminal
        terminal = attach(socket_path(self._holders, session_id), session_id, self._gone)
        if terminal is not None:
            self._open[session_id] = terminal
            self.revision += 1
        return terminal

    def open(self, session_id: str, cols: int, rows: int) -> tuple[Terminal, bool]:
        """The session's terminal, started if there is none. Also says whether it was started just now."""
        size = a_size(cols, rows)
        with self._lock:
            terminal = self._find(session_id)
            if terminal is not None:
                return terminal, False
            command, cwd = self._sessions.terminal_command(session_id)
            program = self._which(command[0])
            if program is None:
                raise SessionError(
                    f"Could not run {command[0]!r}. Install Claude Code, or set `claude` under [sessions]."
                )
            env = {**claude.child_env(), "TERM": "xterm-256color", "COLORTERM": "truecolor"}
            path = socket_path(self._holders, session_id)
            try:
                _private(self._holders)
                _forget(path)
                self._spawn(
                    [program, *command[1:]], cwd=cwd, env=env, cols=size[0], rows=size[1], path=path, session_id=session_id,
                )
            except OSError as error:
                raise SessionError(f"Could not start a terminal for Claude Code: {error}") from error
            terminal = attach(path, session_id, self._gone)
            if terminal is None:
                raise SessionError("A terminal for Claude Code was started, but could not be reached.")
            self._open[session_id] = terminal
            self.revision += 1
        self._sessions.note_opened(session_id)
        return terminal, True

    def get(self, session_id: str) -> Terminal | None:
        with self._lock:
            terminal = self._open.get(session_id)
        return terminal if terminal is not None and terminal.alive else None

    def live(self) -> frozenset[str]:
        """The sessions that have a terminal running."""
        with self._lock:
            return frozenset(session_id for session_id, terminal in self._open.items() if terminal.alive)

    def focus(self, session_id: str, page, focused: bool) -> None:
        """Note that a page showing a session's terminal has taken the keyboard, or let go of it.

        Either way you have seen what Claude has said in it so far: you are in it, or you were
        until this moment. Being on show is not enough: a terminal can be on screen beside what
        you are reading, or in a window behind another, with nobody looking at it. `page` is
        anything that stands for the one page.
        """
        with self._lock:
            pages = self._typing.setdefault(session_id, set())
            had = page in pages
            if focused:
                pages.add(page)
            else:
                pages.discard(page)
            if not pages:
                del self._typing[session_id]
        if focused or had:
            self._sessions.note_seen(session_id)

    def has_keyboard(self, session_id: str) -> bool:
        """Say whether any page's terminal for this session has the keyboard at the moment."""
        with self._lock:
            return bool(self._typing.get(session_id))

    def close(self, session_id: str) -> bool:
        """End a session's terminal and wait for it to go. Returns whether there was one."""
        with self._lock:
            terminal = self._find(session_id)
        if terminal is None:
            return False
        terminal.end()
        return True

    def close_all(self) -> None:
        """End every terminal."""
        with self._lock:
            terminals = list(self._open.values())
        for terminal in terminals:
            terminal.end(patience=2.0)

    def let_go(self) -> None:
        """Let go of every terminal and leave it running, for the app to join again when it next starts."""
        with self._lock:
            terminals = list(self._open.values())
        for terminal in terminals:
            terminal.let_go()

    def _gone(self, terminal: Terminal) -> None:
        with self._lock:
            if self._open.get(terminal.session_id) is terminal:
                del self._open[terminal.session_id]
            self.revision += 1
