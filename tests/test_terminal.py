"""Terminals for Claude sessions, with a small shell script standing in for Claude Code.

Each terminal is held by a real holder process (holder.py), which outlives whatever started it.
"""

import os
import select
import signal
import stat
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from review_docket import terminal as terminals
from review_docket.holder import PROTOCOL, Modes
from review_docket.sessions import SessionError
from review_docket.terminal import (
    TerminalManager,
    a_size,
    attach,
    holders_dir,
    socket_path,
    start_holder,
)

# Says its size, then repeats every line typed at it. Says so when its window changes size,
# and exits with a status of its own when its terminal goes away.
ECHO = (
    'stty size; trap "echo resized; stty size" WINCH; trap "exit 7" HUP; '
    'echo ready; while :; do read -r line && echo "got:$line"; done'
)
PLAIN = {"PATH": "/usr/bin:/bin", "TERM": "dumb"}


def wait_for(check, seconds=8.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return bool(check())


def running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class Listener:
    """Collects what a terminal prints, as a page's socket would."""

    def __init__(self):
        self.missed = b""
        self.told = []
        self.ended = False

    def __call__(self, data):
        if data is None:
            self.ended = True
        else:
            self.told.append(data)

    def watch(self, terminal):
        """Start watching, as a page's socket does: what was printed before comes first. Says whether it still runs.

        The terminal reads from the moment it starts, so a command quick to speak may have
        said its first words already. Those come back from watch() and are not told again.
        """
        self.missed, alive = terminal.watch(self)
        if not alive:
            self.ended = True            # it had exited already, and nothing will be told
        return alive

    @property
    def heard(self):
        return self.missed + b"".join(self.told)

    def has(self, text):
        return wait_for(lambda: text in self.heard.replace(b"\r\n", b"\n"))


def start(holders, cwd, script=ECHO, size=(90, 24), session_id="a-session"):
    path = socket_path(holders, session_id)
    start_holder(["sh", "-c", script], cwd=cwd, env=PLAIN, cols=size[0], rows=size[1], path=path, session_id=session_id)
    terminal = attach(path, session_id)
    assert terminal is not None
    return terminal


@pytest.mark.parametrize("asked, given", [
    ((120, 40), (120, 40)),
    ((2, 1), (20, 5)),                      # a page still finding its size
    ((9999, 9999), (500, 200)),
    ((None, "wide"), (100, 30)),            # nonsense: an ordinary size
    ((True, 40.5), (100, 30)),
])
def test_a_size_from_a_page_is_held_to_what_a_terminal_can_be(asked, given):
    assert a_size(*asked) == given


def test_a_terminal_prints_takes_typing_and_follows_its_size(holders, tmp_path):
    terminal = start(holders, tmp_path)
    page = Listener()
    alive = page.watch(terminal)
    try:
        assert alive and page.has(b"24 90\nready\n")              # it started at the size it was given
        terminal.write(b"hello\n")
        assert page.has(b"got:hello\n")
        # The process owns its terminal, so the kernel itself tells it when the size changes.
        terminal.resize(120, 40)
        assert page.has(b"resized\n40 120\n") and terminal.size == (120, 40)
        terminal.resize(120, 40)                                  # no change: nothing is said
        terminal.write(b"again\n")
        assert page.has(b"got:again\n") and page.heard.count(b"resized") == 1
    finally:
        terminal.end()
    assert terminal.exit_code == 7 and not terminal.alive         # hung up, as a closed terminal window would
    assert page.ended
    assert not socket_path(holders, "a-session").exists()        # and the holder took its socket with it
    assert not running(terminal.child)


def crowd_the_files(at_least: int = 1500) -> list[int]:
    """Open files until the next one opened is numbered at least so high, as in a process with many open.

    select() cannot watch a file numbered 1024 or above. Returns the files, to close afterwards.
    """
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft < at_least + 100:
        if hard != resource.RLIM_INFINITY and hard < at_least + 100:
            pytest.skip("this system does not allow a process that many open files")
        resource.setrlimit(resource.RLIMIT_NOFILE, (at_least + 100, hard))
    opened = []
    while not opened or opened[-1] < at_least:
        opened.append(os.open(os.devnull, os.O_RDONLY))
    return opened


def test_a_terminal_works_in_a_process_with_more_files_open_than_select_can_watch(holders, tmp_path):
    """The desktop window is such a process: each of its browser views holds dozens of files open.

    Without this the reader stopped at once and silently, and the page waited for ever.
    """
    crowded = crowd_the_files()
    try:
        reading, writing = os.pipe()
        os.close(writing)
        assert reading >= 1500
        with pytest.raises(ValueError):
            select.select([reading], [], [], 0)                   # the limit this is about
        os.close(reading)
        terminal = start(holders, tmp_path)                        # its pipe and socket are numbered as high
        page = Listener()
        page.watch(terminal)
        try:
            assert page.has(b"24 90\nready\n")
            terminal.write(b"hello\n")
            assert page.has(b"got:hello\n")
            terminal.resize(100, 30)
            assert page.has(b"resized\n30 100\n")
        finally:
            terminal.end()
        assert not terminal.alive and page.ended
    finally:
        for fd in crowded:
            os.close(fd)


def test_waiting_to_read_says_whether_there_is_anything_whatever_the_files_number():
    from review_docket.claude import readable

    for raise_it in (False, True):
        crowded = crowd_the_files() if raise_it else []
        reading, writing = os.pipe()
        try:
            assert reading >= 1500 or not raise_it
            assert readable(reading, 0.01) is False
            os.write(writing, b"x")
            assert readable(reading, 1.0) is True
            os.read(reading, 1)
            os.close(writing)
            writing = -1
            assert readable(reading, 1.0) is True                 # the far end has gone: the read will find that out
            assert os.read(reading, 1) == b""
        finally:
            os.close(reading)
            if writing >= 0:
                os.close(writing)
            for fd in crowded:
                os.close(fd)


def test_a_page_that_comes_late_is_sent_what_it_missed(holders, tmp_path):
    terminal = start(holders, tmp_path)
    first = Listener()
    first.watch(terminal)
    try:
        assert first.has(b"ready\n")
        terminal.write(b"one\n")
        assert first.has(b"got:one\n")

        second = Listener()
        backlog, alive = terminal.watch(second)
        assert alive and b"ready" in backlog and b"got:one" in backlog
        terminal.write(b"two\n")
        assert first.has(b"got:two\n") and second.has(b"got:two\n")
        assert b"got:one" not in second.heard                     # told once: in the backlog, not again after it

        terminal.unwatch(first)
        terminal.write(b"three\n")
        assert second.has(b"got:three\n") and b"got:three" not in first.heard
    finally:
        terminal.end()
    backlog, alive = terminal.watch(Listener())
    assert not alive and b"got:three" in backlog                  # what it printed can still be read once it is over
    terminal.write(b"too late\n")                                 # and typing at it is simply lost
    terminal.resize(80, 24)


def test_only_so_much_output_is_kept(holders, tmp_path, monkeypatch):
    monkeypatch.setattr(terminals, "KEPT_OUTPUT", 2000)
    script = "read -r go; i=0; while [ $i -lt 400 ]; do echo line-$i-xxxxxxxxxxxxxxxxxxxxxxxx; i=$((i+1)); done; echo the-end"
    terminal = start(holders, tmp_path, script=script)
    page = Listener()
    page.watch(terminal)
    terminal.write(b"go\n")                                       # it prints nothing until the page is watching
    assert wait_for(lambda: page.ended)
    assert terminal.exit_code == 0
    backlog, _ = terminal.watch(Listener())
    assert backlog.rstrip().endswith(b"the-end") and b"line-0-" not in backlog
    assert len(backlog) < 2000 + terminals.READ_SIZE              # the latest of it, give or take one read
    assert b"line-0-" in page.heard                               # whoever was watching saw it all


def test_the_modes_a_command_sets_are_said_again_as_they_stand_however_its_output_comes():
    """Bracketed paste, focus reports, being told of light and dark: the last word on each, in the order first set."""
    stream = b"hi\x1b[?2004h\x1b[?1004;2031hmore\x1b[?1004l\x1b[?25l text \x1b[?25h\x1b[2J"
    for at in range(len(stream) + 1):                             # cut in two anywhere, even inside a sequence
        modes = Modes()
        modes.take(stream[:at])
        modes.take(stream[at:])
        assert modes.said() == b"\x1b[?2004h\x1b[?1004l\x1b[?2031h\x1b[?25h", at
    assert Modes().said() == b""


def test_a_page_that_comes_late_is_told_the_modes_whose_setting_is_no_longer_kept(holders, tmp_path, monkeypatch):
    """Claude Code sets its modes as it starts. Once that much output has gone by, what is kept no longer has them,
    and a page that came then would paste without bracketing, and never tell Claude Code the desktop went dark."""
    monkeypatch.setattr(terminals, "KEPT_OUTPUT", 2000)          # the holder's as well: the app starts it so
    script = (
        r"printf '\033[?2004h\033[?2031h\033[?1004h'; i=0; while [ $i -lt 400 ]; do echo line-$i-xxxxxxxxxxxxxxxxxxxxxxxx; "
        r"i=$((i+1)); done; printf '\033[?1004l'; echo the-end; read -r wait"
    )
    terminal = start(holders, tmp_path, script=script)
    page = Listener()
    page.watch(terminal)
    assert page.has(b"the-end")
    told = b"\x1b[?2004h\x1b[?2031h\x1b[?1004l"
    late, alive = terminal.watch(Listener())                     # what the app kept
    assert alive and late.startswith(told) and b"line-0-" not in late and late.rstrip().endswith(b"the-end")
    again = attach(socket_path(holders, "a-session"), "a-session")   # and what the holder kept, as after a restart
    assert again is not None
    late, _ = again.watch(Listener())
    assert late.startswith(told) and b"line-0-" not in late
    # Nothing is said again while the start is still there to be sent.
    short = start(holders, tmp_path, script=r"printf '\033[?2004h'; echo short; read -r wait", session_id="short")
    assert wait_for(lambda: b"short" in short.watch(Listener())[0])
    kept, _ = short.watch(Listener())
    assert kept.startswith(b"\x1b[?2004h") and kept.count(b"\x1b[?2004h") == 1
    for each in (terminal, again, short):
        each.end(patience=0.3)


def test_ending_insists_when_asking_is_ignored(holders, tmp_path):
    terminal = start(holders, tmp_path, script='trap "" HUP TERM; echo deaf; while :; do sleep 1; done')
    page = Listener()
    page.watch(terminal)
    assert page.has(b"deaf\n")
    started = time.monotonic()
    terminal.end(patience=0.3)
    assert terminal.exit_code == -signal.SIGKILL and page.ended
    assert time.monotonic() - started < 6


# ------------------------------------------------------------- the holder


def test_holders_listen_in_a_private_folder_with_room_for_a_sockets_path(tmp_path):
    short = Path("/home/someone/.local/share/review-docket/local")
    assert holders_dir(short) == short / "terminals"
    deep = tmp_path / ("very-deep-folder-" * 8)
    elsewhere = holders_dir(deep)
    assert elsewhere.parent.name == f"review-docket-{os.getuid()}" and elsewhere != holders_dir(deep / "another")
    path = socket_path(elsewhere, "0a1b2c3d-1111-2222-3333-444455556666")
    assert len(os.fsencode(path)) <= terminals.SOCKET_ROOM
    assert "0a1b2c3d" not in path.name and path == socket_path(elsewhere, "0a1b2c3d-1111-2222-3333-444455556666")

    open_to_all = tmp_path / "open"
    open_to_all.mkdir(mode=0o755)
    os.chmod(open_to_all, 0o755)
    terminals._private(open_to_all)
    assert stat.S_IMODE(os.stat(open_to_all).st_mode) == 0o700
    pointer = tmp_path / "pointer"
    pointer.symlink_to(open_to_all)
    with pytest.raises(SessionError, match="not a folder of yours"):
        terminals._private(pointer)


def test_a_terminal_outlives_the_app_that_opened_it(holders, tmp_path):
    """The app goes, without a word, as when it is closed or killed. The terminal does not."""
    app = textwrap.dedent(f"""
        import os, sys, time
        from pathlib import Path
        from review_docket.terminal import TerminalManager

        class Sessions:
            def terminal_command(self, session_id):
                return ["sh", "-c", {ECHO!r}], Path({str(tmp_path)!r})
            def note_opened(self, session_id):
                pass

        manager = TerminalManager(Sessions(), Path({str(holders)!r}))
        terminal, fresh = manager.open("s1", 90, 24)
        terminal.write(b"before\\n")
        deadline = time.monotonic() + 8
        while b"got:before" not in terminal.watch(lambda data: None)[0] and time.monotonic() < deadline:
            time.sleep(0.02)
        print(terminal.pid, terminal.child, flush=True)
        os._exit(0)
    """)
    said = subprocess.run([sys.executable, "-c", app], capture_output=True, text=True, timeout=30)
    assert said.returncode == 0, said.stderr
    holder, child = (int(word) for word in said.stdout.split())
    assert running(holder) and running(child)

    manager = TerminalManager(None, holders)
    assert manager.adopt() == {"s1"} and manager.live() == {"s1"} and manager.revision == 1
    terminal = manager.get("s1")
    assert terminal.pid == holder and terminal.child == child and terminal.size == (90, 24)
    page = Listener()
    assert page.watch(terminal) and b"got:before" in page.missed        # what it printed before is still there
    terminal.write(b"after\n")
    assert page.has(b"got:after\n")
    assert manager.close("s1") and terminal.exit_code == 7
    assert manager.live() == frozenset() and not socket_path(holders, "s1").exists()


def test_what_is_printed_while_the_app_is_away_is_kept(holders, tmp_path):
    sessions = Sessions(tmp_path, script='echo ready; while :; do read -r line && sleep 0.3 && echo "got:$line"; done')
    manager = TerminalManager(sessions, holders)
    terminal, fresh = manager.open("s1", 90, 24)
    assert fresh
    page = Listener()
    page.watch(terminal)
    assert page.has(b"ready\n")
    terminal.write(b"away\n")
    manager.let_go()                                              # the app closes before the answer comes
    assert page.ended and terminal.exit_code is None and manager.live() == frozenset()
    assert running(terminal.child)
    time.sleep(0.6)

    again = TerminalManager(sessions, holders)
    joined, fresh = again.open("s1", 100, 30)                     # a page opens it: the app joins the holder
    assert not fresh and sessions.asked == ["s1"] and sessions.opened == ["s1"]     # nothing new was started
    backlog, alive = joined.watch(Listener())
    assert alive and b"got:away" in backlog
    again.close_all()
    assert joined.exit_code == -signal.SIGHUP                    # hung up: this one does not trap it


def test_a_holder_that_was_killed_leaves_nothing_behind(holders, tmp_path):
    sessions = Sessions(tmp_path)
    manager = TerminalManager(sessions, holders)
    terminal, _ = manager.open("s1", 90, 24)
    page = Listener()
    page.watch(terminal)
    assert page.has(b"ready\n")
    os.kill(terminal.pid, signal.SIGKILL)
    assert wait_for(lambda: page.ended) and manager.live() == frozenset() and terminal.exit_code is None
    assert wait_for(lambda: not running(terminal.child))          # its terminal went with it, and hung Claude up
    assert socket_path(holders, "s1").exists()                    # it had no chance to take its socket away

    later = TerminalManager(sessions, holders)
    assert later.adopt() == frozenset() and not socket_path(holders, "s1").exists()
    fresh_one, fresh = later.open("s1", 90, 24)
    assert fresh and fresh_one.alive
    later.close_all()


def test_a_holder_from_a_version_that_speaks_differently_is_ended(holders, tmp_path, monkeypatch):
    terminal = start(holders, tmp_path, session_id="s1")
    terminal.let_go()
    monkeypatch.setattr(terminals, "PROTOCOL", PROTOCOL + 1)
    manager = TerminalManager(Sessions(tmp_path), holders)
    assert manager.adopt() == frozenset()
    assert wait_for(lambda: not socket_path(holders, "s1").exists()) and wait_for(lambda: not running(terminal.child))


def test_a_holder_says_why_it_cannot_start(holders, tmp_path):
    path = socket_path(holders, "s1")
    path.write_text("in the way")
    with pytest.raises(SessionError, match="Could not listen"):
        start_holder(["sh", "-c", "sleep 30"], cwd=tmp_path, env=PLAIN, cols=80, rows=24, path=path, session_id="s1")
    assert path.read_text() == "in the way"                      # what was there is left alone


# ------------------------------------------------------------- the manager


class Sessions:
    """What the terminals need of the session manager: a command to run, and somewhere to note the opening."""

    def __init__(self, tmp_path, script=ECHO):
        self.cwd = tmp_path
        self.command = ["sh", "-c", script]
        self.refuse = None
        self.asked = []
        self.opened = []
        self.seen = []

    def terminal_command(self, session_id):
        self.asked.append(session_id)
        if self.refuse:
            raise SessionError(self.refuse)
        return list(self.command), self.cwd

    def note_opened(self, session_id):
        self.opened.append(session_id)

    def note_seen(self, session_id):
        self.seen.append(session_id)


def test_a_session_has_one_terminal_however_often_it_is_opened(holders, tmp_path):
    sessions = Sessions(tmp_path)
    manager = TerminalManager(sessions, holders)
    try:
        assert manager.live() == frozenset() and manager.get("s1") is None and manager.revision == 0
        terminal, fresh = manager.open("s1", 100, 30)
        assert fresh and terminal.alive and terminal.size == (100, 30)
        assert manager.live() == {"s1"} and manager.get("s1") is terminal and manager.revision == 1
        assert sessions.opened == ["s1"]
        assert stat.S_IMODE(os.stat(holders).st_mode) == 0o700           # only you can reach its socket
        assert stat.S_IMODE(os.stat(socket_path(holders, "s1")).st_mode) == 0o600

        again, fresh = manager.open("s1", 80, 24)
        assert again is terminal and not fresh and sessions.asked == ["s1"]      # joined, not started over
        other, _ = manager.open("s2", 100, 30)
        assert other is not terminal and manager.live() == {"s1", "s2"}

        assert manager.close("s1") is True
        assert not terminal.alive and manager.live() == {"s2"} and manager.revision == 3
        assert manager.close("s1") is False                                       # nothing left to end
        fresh_one, fresh = manager.open("s1", 100, 30)                            # and it can be opened again
        assert fresh and fresh_one is not terminal
    finally:
        manager.close_all()
    assert manager.live() == frozenset()


def test_the_manager_knows_whether_a_terminal_has_the_keyboard(holders, tmp_path):
    """A turn Claude finishes while you are in its terminal is not news. Being on screen is not being in it."""
    sessions = Sessions(tmp_path)
    manager = TerminalManager(sessions, holders)
    one_page, another = object(), object()
    assert not manager.has_keyboard("s1")
    manager.focus("s1", one_page, False)             # a page that never had the keyboard lets go of it: nothing to note
    assert sessions.seen == [] and not manager.has_keyboard("s1")

    manager.focus("s1", one_page, True)              # it takes the keyboard: you have seen what is there
    assert manager.has_keyboard("s1") and sessions.seen == ["s1"] and not manager.has_keyboard("s2")
    manager.focus("s1", another, True)               # the same terminal in a second window
    manager.focus("s1", one_page, False)
    assert manager.has_keyboard("s1")                # still in the other
    manager.focus("s1", another, False)
    # You go elsewhere. You had seen everything up to this moment, and that is noted as you leave.
    assert not manager.has_keyboard("s1") and sessions.seen == ["s1", "s1", "s1", "s1"]
    manager.focus("s1", another, False)              # said twice: nothing more
    assert sessions.seen == ["s1", "s1", "s1", "s1"]


def test_a_terminal_that_exits_by_itself_is_forgotten(holders, tmp_path):
    manager = TerminalManager(Sessions(tmp_path, script="echo goodbye"), holders)
    terminal, _ = manager.open("s1", 100, 30)
    page = Listener()
    page.watch(terminal)
    assert wait_for(lambda: manager.live() == frozenset())
    assert terminal.exit_code == 0 and manager.get("s1") is None and manager.revision == 2
    backlog, alive = terminal.watch(Listener())
    assert not alive and b"goodbye" in backlog


def test_a_terminal_that_cannot_start_says_why(holders, tmp_path):
    sessions = Sessions(tmp_path)
    manager = TerminalManager(sessions, holders)
    sessions.refuse = "The first pass is still running here."
    with pytest.raises(SessionError, match="still running"):
        manager.open("s1", 100, 30)

    sessions.refuse = None
    sessions.command = ["no-such-claude-anywhere", "--resume", "s1"]
    with pytest.raises(SessionError, match="Could not run 'no-such-claude-anywhere'"):
        manager.open("s1", 100, 30)

    sessions.command = ["sh", "-c", "echo hi"]
    sessions.cwd = Path(tmp_path / "gone")
    with pytest.raises(SessionError, match="Could not start a terminal"):
        manager.open("s1", 100, 30)
    assert manager.live() == frozenset() and manager.revision == 0 and sessions.opened == []


def test_claude_code_is_started_as_a_terminal_would_start_it(holders, tmp_path, monkeypatch):
    started = {}

    def record(command, *, cwd, env, cols, rows, path, session_id):
        started.update(command=command, cwd=cwd, env=env, size=(cols, rows), path=path, session_id=session_id)
        start_holder(["sh", "-c", "sleep 30"], cwd=cwd, env=PLAIN, cols=cols, rows=rows, path=path, session_id=session_id)

    monkeypatch.setenv("CLAUDECODE", "1")                    # as when the app itself was started from a Claude session
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-the-parent")
    sessions = Sessions(tmp_path)
    sessions.command = ["claude", "--resume", "s1", "--model", "opus"]
    manager = TerminalManager(sessions, holders, spawn=record, which=lambda name: f"/opt/bin/{name}")
    try:
        manager.open("s1", 132, 43)
    finally:
        manager.close_all()
    assert started["command"] == ["/opt/bin/claude", "--resume", "s1", "--model", "opus"]
    assert started["cwd"] == tmp_path and started["size"] == (132, 43)
    assert started["path"] == socket_path(holders, "s1") and started["session_id"] == "s1"
    assert started["env"]["TERM"] == "xterm-256color" and started["env"]["COLORTERM"] == "truecolor"
    assert "CLAUDECODE" not in started["env"] and "ANTHROPIC_API_KEY" not in started["env"]
