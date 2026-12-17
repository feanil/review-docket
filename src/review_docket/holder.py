"""A process of its own that holds a Claude session's terminal, so that the session outlives the app.

Claude Code in a terminal needs something to hold the other end of that terminal: to
read what it prints, to type into it, and to keep it open. If the app did that, closing
the app would hang the terminal up and end the session, as closing a terminal window
does. So the app starts this instead, once for each session it opens in a terminal.
It is detached from the app, and does nothing but this:

- It starts the command on a pseudo-terminal of its own, and reads what it prints for as
  long as it runs, whether or not anyone is watching. It keeps the latest of it, so that
  whoever comes to the terminal late can be shown what they missed.
- It listens on a Unix socket. The app connects there, as many times as it is started,
  and is sent what was kept and then everything printed. It sends back what is typed,
  the terminal's size, and the word to end the command.
- When the command exits, so does this, and it removes its socket.

It is the same idea as dtach, or tmux without the screen of its own: what reaches the
app is exactly what the command printed. It uses the standard library alone, and none of
the app's own modules, so that it starts quickly and has nothing to go wrong.

What goes over the socket is frames: a byte that says what the frame is, its length as
four bytes, and then that many bytes. The holder says HELLO first, with what it is
holding, then OUTPUT with what it kept (perhaps nothing), then OUTPUT as the command
prints, and EXIT, with the command's exit status, before it closes. The app sends INPUT,
SIZE and END. HELLO and END must never change, so that any version of the app can tell a
holder from another version and end it; everything else may, with PROTOCOL.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import pty
import re
import selectors
import signal
import socket
import struct
import subprocess
import sys
import termios
import time
from collections import deque
from pathlib import Path

PROTOCOL = 1

HELLO = b"H"        # the holder, first of all: {"protocol", "session", "pid", "child", "size": [cols, rows]}
OUTPUT = b"O"       # the holder: what the command printed
EXIT = b"X"         # the holder: {"code": the command's exit status, negative for a signal, as Popen has it}
INPUT = b"I"        # the app: what was typed
SIZE = b"R"         # the app: columns and rows, two unsigned shorts
END = b"E"          # the app: {"patience": seconds to wait after hanging up before insisting}

HEADER = struct.Struct("!cI")
LARGEST_FRAME = 16 * 1024 * 1024
READ_SIZE = 65_536
KEPT_OUTPUT = 1_000_000         # bytes of output kept by default, for whoever comes late
BEHIND = 32 * 1024 * 1024       # bytes a connection may fall behind before it is dropped: the app reads as it goes
TICK = 0.25                     # seconds between looks at whether the command has exited

# What the new process runs first: it takes the terminal as its own, then becomes the command.
# Owning the terminal is what makes a change of size reach the command, and what ends the
# command when the terminal goes away. It is done by the child itself, in a fresh interpreter,
# so that nothing of ours runs between the fork and the exec.
TAKE_TERMINAL = (
    "import fcntl, os, sys, termios\n"
    "try:\n"
    "    fcntl.ioctl(0, termios.TIOCSCTTY, 0)\n"
    "except OSError:\n"
    "    pass\n"
    "os.execvp(sys.argv[1], sys.argv[1:])\n"
)


def frame(kind: bytes, payload: bytes = b"") -> bytes:
    return HEADER.pack(kind, len(payload)) + payload


class Frames:
    """Cuts a stream of bytes into frames, however it arrives."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[tuple[bytes, bytes]]:
        """Take more of the stream, and return the frames now complete. Raises ValueError on nonsense."""
        self._buffer += data
        frames = []
        while len(self._buffer) >= HEADER.size:
            kind, length = HEADER.unpack_from(self._buffer)
            if length > LARGEST_FRAME:
                raise ValueError(f"a frame of {length} bytes is too large")
            end = HEADER.size + length
            if len(self._buffer) < end:
                break
            frames.append((kind, bytes(self._buffer[HEADER.size:end])))
            del self._buffer[:end]
        return frames


# A private mode set or reset (DECSET, DECRST): bracketed paste, focus reports, being told when the desktop goes from
# light to dark, and the like. Their numbers, then h for set or l for reset.
PRIVATE_MODES = re.compile(rb"\x1b\[\?([0-9;]{1,40})([hl])")


class Modes:
    """The terminal modes a command has set and reset, as its output says: the last word on each.

    A command sets them as it starts, and what is kept of its output for whoever comes late is only the latest
    of it. Once the start has been dropped, the kept output says them again first (see `said`), so that a page
    that comes late is in the modes the command thinks its terminal is in: one that sends a paste as a paste,
    says when it has the keyboard, and tells Claude Code when the desktop goes from light to dark.
    """

    def __init__(self) -> None:
        self._last: dict[int, bytes] = {}
        self._tail = b""            # the end of the last piece, for a sequence cut in two between pieces

    def take(self, data: bytes) -> None:
        """Note what a piece of output sets and resets."""
        seen = self._tail + data
        for match in PRIVATE_MODES.finditer(seen):
            for number in match.group(1).split(b";"):
                if number.isdigit():
                    self._last[int(number)] = match.group(2)
        self._tail = seen[-48:]

    def said(self) -> bytes:
        """The modes as they stand now, said as the command said them."""
        return b"".join(b"\x1b[?%d%s" % (number, how) for number, how in self._last.items())


def set_size(master: int, cols: int, rows: int) -> None:
    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def spawn(command: list[str], *, cwd: Path | str | None, env: dict[str, str] | None, cols: int, rows: int):
    """Start a command on a pseudo-terminal of its own. Returns the process and our end of the terminal."""
    master, slave = pty.openpty()
    try:
        set_size(master, cols, rows)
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


class Connection:
    """One connection from the app: what it has sent but not finished saying, and what is still to go to it."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.frames = Frames()
        self.outgoing = bytearray()


class Holder:
    """The loop that holds a command's terminal, and serves whoever connects."""

    def __init__(
        self, listener: socket.socket, process, master: int, *, session_id: str, size: tuple[int, int],
        kept_output: int = KEPT_OUTPUT,
    ) -> None:
        self.listener = listener
        self.process = process
        self.master = master
        self.session_id = session_id
        self.size = size
        self.kept_output = kept_output
        self.kept: deque[bytes] = deque()
        self.kept_size = 0
        self.modes = Modes()                   # what the command has set, said again once its start is no longer kept
        self.trimmed = False
        self.connections: dict[int, Connection] = {}
        self.to_command = bytearray()          # typed, and not yet taken by the command
        self.ending: list[tuple[float, int]] = []   # when to send which signal, once asked to end
        self.told_to_stop = False
        self.address = listener.getsockname()
        self.inode = os.stat(self.address).st_ino     # the socket's file, to take away only if it is still ours
        os.set_blocking(master, False)
        listener.setblocking(False)
        # select(), not the system's best: kqueue, the best on macOS, does not watch terminals there.
        # select() cannot watch a file numbered 1024 or more, but this process has only a handful open.
        self.selector = selectors.SelectSelector()
        self.selector.register(listener, selectors.EVENT_READ, self._accept)
        self.selector.register(master, selectors.EVENT_READ, self._from_command)

    # ------------------------------------------------------------------ the loop

    def run(self) -> int:
        """Hold the terminal until the command exits. Returns its exit status."""
        while True:
            heard_from_command = False
            for key, mask in self.selector.select(TICK):
                heard_from_command |= bool(key.data(key.fileobj, mask))
            if self.master < 0:
                break
            if self.told_to_stop:
                self.told_to_stop = False
                self.end(patience=2.0)
            self._insist()
            if not heard_from_command and self.process.poll() is not None:
                # Exited, perhaps leaving something it started holding the terminal open.
                break
        return self._finish()

    def _finish(self) -> int:
        self._drain()
        code = self.process.wait()
        if self.master >= 0:
            self.selector.unregister(self.master)
            os.close(self.master)
            self.master = -1
        self._send_all(frame(EXIT, json.dumps({"code": code}).encode()))
        self._close_listener()
        for connection in list(self.connections.values()):
            # Whatever is still to go goes now, with a little patience, then the connection closes.
            try:
                connection.sock.setblocking(True)
                connection.sock.settimeout(2.0)
                connection.sock.sendall(connection.outgoing)
            except OSError:
                pass
            self._drop(connection)
        return code

    def _drain(self) -> None:
        """Pass on whatever the command printed that has not been read yet."""
        while self.master >= 0:
            try:
                data = os.read(self.master, READ_SIZE)
            except (BlockingIOError, InterruptedError):
                return
            except OSError:
                return
            if not data:
                return
            self._printed(data)

    # ------------------------------------------------------------- the command

    def _from_command(self, _fd, mask) -> bool:
        if mask & selectors.EVENT_WRITE:
            self._type()
        if not mask & selectors.EVENT_READ:
            return False
        try:
            data = os.read(self.master, READ_SIZE)
        except (BlockingIOError, InterruptedError):
            return False
        except OSError:          # the far end has closed, which Linux reports as an error
            data = b""
        if not data:
            self.selector.unregister(self.master)
            os.close(self.master)
            self.master = -1
            return False
        self._printed(data)
        return True

    def _printed(self, data: bytes) -> None:
        self.modes.take(data)
        self.kept.append(data)
        self.kept_size += len(data)
        while self.kept_size > self.kept_output and len(self.kept) > 1:
            self.kept_size -= len(self.kept.popleft())
            self.trimmed = True
        self._send_all(frame(OUTPUT, data))

    def _type(self) -> None:
        """Give the command what was typed, as much as it will take."""
        while self.to_command and self.master >= 0:
            try:
                done = os.write(self.master, self.to_command)
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                self.to_command.clear()
                break
            del self.to_command[:done]
        self._watch_command()

    def _watch_command(self) -> None:
        if self.master >= 0:
            events = selectors.EVENT_READ | (selectors.EVENT_WRITE if self.to_command else 0)
            self.selector.modify(self.master, events, self._from_command)

    def resize(self, cols: int, rows: int) -> None:
        if self.master < 0 or (cols, rows) == self.size:
            return
        self.size = (cols, rows)
        try:
            set_size(self.master, cols, rows)
        except OSError:
            pass

    def end(self, patience: float) -> None:
        """End the command the way closing a terminal window would: hang up, then insist."""
        if self.ending or self.process.poll() is not None:
            return
        now = time.monotonic()
        patience = min(max(patience, 0.0), 60.0)
        self.ending = [(now, signal.SIGHUP), (now + patience, signal.SIGTERM), (now + patience + 2.0, signal.SIGKILL)]
        self._insist()

    def _insist(self) -> None:
        now = time.monotonic()
        while self.ending and self.ending[0][0] <= now:
            _, signum = self.ending.pop(0)
            if self.process.poll() is not None:
                self.ending.clear()
                return
            try:
                os.killpg(self.process.pid, signum)       # it leads a process group of its own
            except (ProcessLookupError, PermissionError):
                self.ending.clear()
                return

    # ---------------------------------------------------------- the connections

    def _accept(self, _sock, _mask) -> bool:
        try:
            sock, _ = self.listener.accept()
        except (BlockingIOError, InterruptedError):
            return False
        except OSError:
            return False
        sock.setblocking(False)
        connection = Connection(sock)
        self.connections[sock.fileno()] = connection
        hello = {
            "protocol": PROTOCOL, "session": self.session_id, "pid": os.getpid(),
            "child": self.process.pid, "size": list(self.size),
        }
        self.selector.register(sock, selectors.EVENT_READ, self._from_app)
        kept = (self.modes.said() if self.trimmed else b"") + b"".join(self.kept)
        self._send(connection, frame(HELLO, json.dumps(hello).encode()) + frame(OUTPUT, kept))
        return False

    def _from_app(self, sock, mask) -> bool:
        connection = self.connections.get(sock.fileno())
        if connection is None:
            return False
        if mask & selectors.EVENT_WRITE:
            self._flush(connection)
            if connection.sock.fileno() < 0:
                return False
        if not mask & selectors.EVENT_READ:
            return False
        try:
            data = sock.recv(READ_SIZE)
        except (BlockingIOError, InterruptedError):
            return False
        except OSError:
            data = b""
        if not data:
            self._drop(connection)
            return False
        try:
            frames = connection.frames.feed(data)
        except ValueError:
            self._drop(connection)
            return False
        for kind, payload in frames:
            self._heard(kind, payload)
        return False

    def _heard(self, kind: bytes, payload: bytes) -> None:
        if kind == INPUT:
            self.to_command += payload
            self._type()
        elif kind == SIZE and len(payload) == 4:
            self.resize(*struct.unpack("!HH", payload))
        elif kind == END:
            try:
                patience = float(json.loads(payload).get("patience", 4.0))
            except (ValueError, TypeError, AttributeError):
                patience = 4.0
            self.end(patience)

    def _send_all(self, data: bytes) -> None:
        for connection in list(self.connections.values()):
            self._send(connection, data)

    def _send(self, connection: Connection, data: bytes) -> None:
        connection.outgoing += data
        if len(connection.outgoing) > BEHIND:
            self._drop(connection)          # it is not reading: it can connect again for what was kept
            return
        self._flush(connection)

    def _flush(self, connection: Connection) -> None:
        sock = connection.sock
        while connection.outgoing:
            try:
                sent = sock.send(connection.outgoing)
            except (BlockingIOError, InterruptedError):
                break
            except OSError:
                self._drop(connection)
                return
            del connection.outgoing[:sent]
        if sock.fileno() >= 0:
            events = selectors.EVENT_READ | (selectors.EVENT_WRITE if connection.outgoing else 0)
            self.selector.modify(sock, events, self._from_app)

    def _drop(self, connection: Connection) -> None:
        fileno = connection.sock.fileno()
        if fileno < 0:
            return
        self.connections.pop(fileno, None)
        try:
            self.selector.unregister(connection.sock)
        except (KeyError, ValueError):
            pass
        connection.sock.close()

    def _close_listener(self) -> None:
        """Stop listening, and take the socket's file away, unless something else has been put there since."""
        try:
            self.selector.unregister(self.listener)
        except (KeyError, ValueError):
            pass
        self.listener.close()
        try:
            if os.stat(self.address).st_ino == self.inode:
                os.unlink(self.address)
        except OSError:
            pass


def listen(path: Path) -> socket.socket:
    """Listen at a socket's path, which only this user may reach."""
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old_mask = os.umask(0o177)
    try:
        listener.bind(str(path))
    except OSError:
        listener.close()
        raise
    finally:
        os.umask(old_mask)
    listener.listen(8)
    return listener


def _say(message: str) -> None:
    """Tell the app that started this how the start went: one line, on what it reads from."""
    sys.stdout.write(message.replace("\n", " ") + "\n")
    sys.stdout.flush()


def _let_go_of_the_app() -> None:
    """Stop using what the app gave this process to report on, so that nothing of the app's stays open here."""
    nothing = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(nothing, fd)
    if nothing > 2:
        os.close(nothing)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m review_docket.holder", description=__doc__.splitlines()[0])
    parser.add_argument("--socket", required=True, type=Path)
    parser.add_argument("--session", required=True)
    parser.add_argument("--cols", type=int, default=100)
    parser.add_argument("--rows", type=int, default=30)
    parser.add_argument("--keep", type=int, default=KEPT_OUTPUT)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        _say("error No command to hold.")
        return 2

    try:
        listener = listen(args.socket)
    except OSError as error:
        _say(f"error Could not listen at {args.socket}: {error}")
        return 1

    # Belong to nobody: the app reaps the process it started at once, and this one, its
    # child, is left to the system. Nothing the app does to itself, or to the processes
    # it started, reaches here.
    if os.fork():
        os._exit(0)

    try:
        process, master = spawn(command, cwd=None, env=None, cols=args.cols, rows=args.rows)
    except OSError as error:
        listener.close()
        try:
            os.unlink(args.socket)
        except OSError:
            pass
        _say(f"error Could not start {command[0]}: {error}")
        return 1

    holder = Holder(listener, process, master, session_id=args.session, size=(args.cols, args.rows), kept_output=args.keep)

    def stop(_signum, _frame) -> None:
        # Asked to stop, as at the end of a desktop session: end the command as its terminal
        # window closing would, and go once it has.
        holder.told_to_stop = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    _say(f"ready {os.getpid()}")
    _let_go_of_the_app()
    holder.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
