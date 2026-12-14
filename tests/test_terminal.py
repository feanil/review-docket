"""Terminals for Claude sessions, with a small shell script standing in for Claude Code."""

import os
import select
import signal
import time
from pathlib import Path

import pytest

from review_docket import terminal as terminals
from review_docket.sessions import SessionError
from review_docket.terminal import Terminal, TerminalManager, a_size, spawn

# Says its size, then repeats every line typed at it. Says so when its window changes size,
# and exits with a status of its own when its terminal goes away.
ECHO = (
    'stty size; trap "echo resized; stty size" WINCH; trap "exit 7" HUP; '
    'echo ready; while :; do read -r line && echo "got:$line"; done'
)


def wait_for(check, seconds=8.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return bool(check())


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


def start(tmp_path, script=ECHO, size=(90, 24)):
    process, master = spawn(["sh", "-c", script], cwd=tmp_path, env={"PATH": "/usr/bin:/bin", "TERM": "dumb"}, cols=size[0], rows=size[1])
    return Terminal("a-session", process, master, size)


@pytest.mark.parametrize("asked, given", [
    ((120, 40), (120, 40)),
    ((2, 1), (20, 5)),                      # a page still finding its size
    ((9999, 9999), (500, 200)),
    ((None, "wide"), (100, 30)),            # nonsense: an ordinary size
    ((True, 40.5), (100, 30)),
])
def test_a_size_from_a_page_is_held_to_what_a_terminal_can_be(asked, given):
    assert a_size(*asked) == given


def test_a_terminal_prints_takes_typing_and_follows_its_size(tmp_path):
    terminal = start(tmp_path)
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


def numbered_high(fd: int, at_least: int = 1500) -> int:
    """The same open file under a number select() cannot watch, as a process with many files open would have it."""
    import fcntl
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft < at_least + 100:
        if hard != resource.RLIM_INFINITY and hard < at_least + 100:
            pytest.skip("this system does not allow a process that many open files")
        resource.setrlimit(resource.RLIMIT_NOFILE, (at_least + 100, hard))
    high = fcntl.fcntl(fd, fcntl.F_DUPFD, at_least)
    os.close(fd)
    return high


def test_a_terminal_works_in_a_process_with_more_files_open_than_select_can_watch(tmp_path):
    """The desktop window is such a process: each of its browser views holds dozens of files open.

    Without this the reader stopped at once and silently, and the page waited for ever.
    """
    process, master = spawn(["sh", "-c", ECHO], cwd=tmp_path, env={"PATH": "/usr/bin:/bin", "TERM": "dumb"}, cols=90, rows=24)
    master = numbered_high(master)
    assert master >= 1500
    with pytest.raises(ValueError):
        select.select([master], [], [], 0)                        # the limit this is about
    terminal = Terminal("a-session", process, master, (90, 24))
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


def test_waiting_to_read_says_whether_there_is_anything_whatever_the_files_number():
    from review_docket.claude import readable

    for raise_it in (False, True):
        reading, writing = os.pipe()
        if raise_it:
            reading = numbered_high(reading)
        try:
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


def test_a_page_that_comes_late_is_sent_what_it_missed(tmp_path):
    terminal = start(tmp_path)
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


def test_only_so_much_output_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(terminals, "KEPT_OUTPUT", 2000)
    script = "read -r go; i=0; while [ $i -lt 400 ]; do echo line-$i-xxxxxxxxxxxxxxxxxxxxxxxx; i=$((i+1)); done; echo the-end"
    terminal = start(tmp_path, script=script)
    page = Listener()
    page.watch(terminal)
    terminal.write(b"go\n")                                       # it prints nothing until the page is watching
    assert wait_for(lambda: page.ended)
    assert terminal.exit_code == 0
    backlog, _ = terminal.watch(Listener())
    assert backlog.rstrip().endswith(b"the-end") and b"line-0-" not in backlog
    assert len(backlog) < 2000 + terminals.READ_SIZE              # the latest of it, give or take one read
    assert b"line-0-" in page.heard                               # whoever was watching saw it all


def test_ending_insists_when_asking_is_ignored(tmp_path):
    terminal = start(tmp_path, script='trap "" HUP TERM; echo deaf; while :; do sleep 1; done')
    page = Listener()
    page.watch(terminal)
    assert page.has(b"deaf\n")
    started = time.monotonic()
    terminal.end(patience=0.3)
    assert terminal.exit_code == -signal.SIGKILL and page.ended
    assert time.monotonic() - started < 6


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


def test_a_session_has_one_terminal_however_often_it_is_opened(tmp_path):
    sessions = Sessions(tmp_path)
    manager = TerminalManager(sessions)
    try:
        assert manager.live() == frozenset() and manager.get("s1") is None and manager.revision == 0
        terminal, fresh = manager.open("s1", 100, 30)
        assert fresh and terminal.alive and terminal.size == (100, 30)
        assert manager.live() == {"s1"} and manager.get("s1") is terminal and manager.revision == 1
        assert sessions.opened == ["s1"]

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


def test_the_manager_knows_whether_a_terminal_has_the_keyboard(tmp_path):
    """A turn Claude finishes while you are in its terminal is not news. Being on screen is not being in it."""
    sessions = Sessions(tmp_path)
    manager = TerminalManager(sessions)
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


def test_a_terminal_that_exits_by_itself_is_forgotten(tmp_path):
    manager = TerminalManager(Sessions(tmp_path, script="echo goodbye"))
    terminal, _ = manager.open("s1", 100, 30)
    page = Listener()
    page.watch(terminal)
    assert wait_for(lambda: manager.live() == frozenset())
    assert terminal.exit_code == 0 and manager.get("s1") is None and manager.revision == 2
    backlog, alive = terminal.watch(Listener())
    assert not alive and b"goodbye" in backlog


def test_a_terminal_that_cannot_start_says_why(tmp_path):
    sessions = Sessions(tmp_path)
    manager = TerminalManager(sessions)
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


def test_claude_code_is_started_as_a_terminal_would_start_it(tmp_path, monkeypatch):
    started = {}

    def record(command, *, cwd, env, cols, rows):
        started.update(command=command, cwd=cwd, env=env, size=(cols, rows))
        return spawn(["sh", "-c", "sleep 30"], cwd=cwd, env={"PATH": "/usr/bin:/bin"}, cols=cols, rows=rows)

    monkeypatch.setenv("CLAUDECODE", "1")                    # as when the app itself was started from a Claude session
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-the-parent")
    sessions = Sessions(tmp_path)
    sessions.command = ["claude", "--resume", "s1", "--model", "opus"]
    manager = TerminalManager(sessions, spawn=record, which=lambda name: f"/opt/bin/{name}")
    try:
        manager.open("s1", 132, 43)
    finally:
        manager.close_all()
    assert started["command"] == ["/opt/bin/claude", "--resume", "s1", "--model", "opus"]
    assert started["cwd"] == tmp_path and started["size"] == (132, 43)
    assert started["env"]["TERM"] == "xterm-256color" and started["env"]["COLORTERM"] == "truecolor"
    assert "CLAUDECODE" not in started["env"] and "ANTHROPIC_API_KEY" not in started["env"]
