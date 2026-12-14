"""Claude sessions in a terminal that a page can draw.

Once a review's first pass has finished, the session can be carried on by hand.
The Claude desktop app is one place to do that; this is the other. Claude Code
runs here on a pseudo-terminal, exactly as it would in a terminal window, and a
page beside the list draws what it prints and sends back what is typed.

The process belongs to the server, not to the page. A page that is reloaded, or a
pane that is closed to make room, comes back to the same process and is sent what
it missed. The process ends when it is told to (the page's own button, or handing
the session to the desktop app), when Claude Code exits, or when the app does:
the terminal is the process's own, so losing it hangs the process up, as closing
a terminal window would.

A session is open in one place at a time. Handing it to the desktop app ends the
terminal first.
"""

from __future__ import annotations

import fcntl
import os
import pty
import shutil
import signal
import struct
import subprocess
import sys
import termios
import threading
from collections import deque
from pathlib import Path

from . import claude
from .sessions import SessionError, SessionManager

KEPT_OUTPUT = 1_000_000      # bytes of output kept, to redraw a page that comes to a terminal late
READ_SIZE = 65_536
SMALLEST = (20, 5)           # columns and rows: a terminal any narrower is a page still finding its size
LARGEST = (500, 200)
DEFAULT = (100, 30)

# What the new process runs first: it takes the terminal as its own, then becomes the command.
# Owning the terminal is what makes a change of size reach the command, and what ends the
# command when the terminal goes away. It is done by the child itself, in a fresh interpreter,
# so that nothing of ours runs between the fork and the exec in a process that has threads.
TAKE_TERMINAL = (
    "import fcntl, os, sys, termios\n"
    "try:\n"
    "    fcntl.ioctl(0, termios.TIOCSCTTY, 0)\n"
    "except OSError:\n"
    "    pass\n"
    "os.execvp(sys.argv[1], sys.argv[1:])\n"
)


def a_size(cols, rows) -> tuple[int, int]:
    """A terminal size worth setting, from whatever a page sent."""
    def within(value, least: int, most: int, otherwise: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            return otherwise
        return min(max(value, least), most)

    return within(cols, SMALLEST[0], LARGEST[0], DEFAULT[0]), within(rows, SMALLEST[1], LARGEST[1], DEFAULT[1])


def _set_size(master: int, cols: int, rows: int) -> None:
    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def spawn(command: list[str], *, cwd: Path, env: dict[str, str], cols: int, rows: int):
    """Start a command on a pseudo-terminal of its own. Returns the process and our end of the terminal."""
    master, slave = pty.openpty()
    try:
        _set_size(master, cols, rows)
        process = subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", TAKE_TERMINAL, *command],
            cwd=cwd, stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True, close_fds=True,
        )
    except OSError:
        os.close(master)
        raise
    finally:
        os.close(slave)
    return process, master


class Terminal:
    """One command on a pseudo-terminal, what it has printed, and whoever is watching it."""

    def __init__(self, session_id: str, process, master: int, size: tuple[int, int], on_exit=None) -> None:
        self.session_id = session_id
        self.process = process
        self.exit_code: int | None = None
        self.size = size
        self._master = master
        self._state = threading.Lock()        # what was printed, and who is watching
        self._hands = threading.Lock()        # our end of the terminal: writing to it, sizing it, closing it
        self._kept: deque[bytes] = deque()
        self._kept_size = 0
        self._watchers: list = []
        self._on_exit = on_exit
        self._done = threading.Event()
        threading.Thread(target=self._read, daemon=True, name="review-docket-terminal").start()

    @property
    def alive(self) -> bool:
        return self.exit_code is None

    def _read(self) -> None:
        """Pass on what the command prints until it exits."""
        master = self._master
        while True:
            try:
                data = os.read(master, READ_SIZE) if claude.readable(master, 0.25) else None
            except OSError:          # the far end has closed, which Linux reports as an error
                data = b""
            if data:
                self._printed(data)
            elif data == b"" or self.process.poll() is not None:
                # Gone, or exited leaving something it started holding the terminal open.
                break
        code = self.process.wait()
        with self._hands:
            try:
                os.close(master)
            except OSError:
                pass
            self._master = -1
        with self._state:
            self.exit_code = code
            watchers = list(self._watchers)
        for tell in watchers:
            tell(None)
        self._done.set()
        if self._on_exit:
            self._on_exit(self)

    def _printed(self, data: bytes) -> None:
        with self._state:
            self._kept.append(data)
            self._kept_size += len(data)
            while self._kept_size > KEPT_OUTPUT and len(self._kept) > 1:
                self._kept_size -= len(self._kept.popleft())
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
            if self.exit_code is None:
                self._watchers.append(tell)
            return b"".join(self._kept), self.exit_code is None

    def unwatch(self, tell) -> None:
        with self._state:
            if tell in self._watchers:
                self._watchers.remove(tell)

    def write(self, data: bytes) -> None:
        """Type into it. Waits if the command is slow to read, so call it off the event loop."""
        with self._hands:
            rest = memoryview(data)
            while rest and self._master >= 0:
                try:
                    rest = rest[os.write(self._master, rest):]
                except OSError:
                    return

    def resize(self, cols: int, rows: int) -> None:
        size = a_size(cols, rows)
        with self._hands:
            if self._master < 0 or size == self.size:
                return
            self.size = size
            try:
                _set_size(self._master, *size)
            except OSError:
                pass

    def end(self, patience: float = 4.0) -> None:
        """End the command the way closing a terminal window would: hang up, then insist."""
        for signum, wait in ((signal.SIGHUP, patience), (signal.SIGTERM, 2.0), (signal.SIGKILL, 2.0)):
            if self.process.poll() is not None:
                break
            try:
                os.killpg(self.process.pid, signum)      # it leads a process group of its own
            except (ProcessLookupError, PermissionError):
                break
            try:
                self.process.wait(timeout=wait)
                break
            except subprocess.TimeoutExpired:
                continue
        self._done.wait(3.0)


class TerminalManager:
    """The terminals that are open: at most one for a session."""

    def __init__(self, sessions: SessionManager, *, spawn=spawn, which=shutil.which) -> None:
        self._sessions = sessions
        self._spawn = spawn
        self._which = which
        self._lock = threading.Lock()
        self._open: dict[str, Terminal] = {}
        self._typing: dict[str, set] = {}      # the pages whose terminal for a session has the keyboard right now
        self.revision = 0            # goes up whenever a terminal opens or closes, so pages know to redraw

    def open(self, session_id: str, cols: int, rows: int) -> tuple[Terminal, bool]:
        """The session's terminal, started if there is none. Also says whether it was started just now."""
        size = a_size(cols, rows)
        with self._lock:
            terminal = self._open.get(session_id)
            if terminal is not None and terminal.alive:
                return terminal, False
            command, cwd = self._sessions.terminal_command(session_id)
            program = self._which(command[0])
            if program is None:
                raise SessionError(
                    f"Could not run {command[0]!r}. Install Claude Code, or set `claude` under [sessions]."
                )
            env = {**claude.child_env(), "TERM": "xterm-256color", "COLORTERM": "truecolor"}
            try:
                process, master = self._spawn([program, *command[1:]], cwd=cwd, env=env, cols=size[0], rows=size[1])
            except OSError as error:
                raise SessionError(f"Could not start a terminal for Claude Code: {error}") from error
            terminal = Terminal(session_id, process, master, size, self._gone)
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
        terminal = self.get(session_id)
        if terminal is None:
            return False
        terminal.end()
        return True

    def close_all(self) -> None:
        with self._lock:
            terminals = list(self._open.values())
        for terminal in terminals:
            terminal.end(patience=2.0)

    def _gone(self, terminal: Terminal) -> None:
        with self._lock:
            if self._open.get(terminal.session_id) is terminal:
                del self._open[terminal.session_id]
            self.revision += 1
