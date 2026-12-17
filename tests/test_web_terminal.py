"""The web app's side of a session's terminal: its page, its socket, and the two ways out.

A small shell script stands in for Claude Code. Everything else is real: the
session rules, the terminal it runs on, and the socket that carries it.
"""

import json
import os
import re
import time
from pathlib import Path

import pytest
from starlette.websockets import WebSocketDisconnect

from review_docket.sync import SyncStats
from review_docket.terminal import TerminalManager
from review_docket.web import SyncManager, create_app

from .test_sessions import said
from .test_web_sessions import ADVISORY, FETCH, only_session

# A fixture, which the tests name as an argument rather than use as an import.
from .test_web_sessions import site as plain_site  # noqa: F401

ORIGIN = {"origin": "http://testserver"}
SCRIPT = 'trap "exit 7" HUP; echo "ready at $(stty size)"; while :; do read -r line && echo "got:$line"; done'


class ShellInstead:
    """The session manager, except that a terminal runs a shell script where Claude Code would."""

    def __init__(self, manager, script=SCRIPT):
        self.manager = manager
        self.script = script
        self.commands = []

    def terminal_command(self, session_id):
        command, cwd = self.manager.terminal_command(session_id)      # the real rules still decide
        self.commands.append(command)
        return ["sh", "-c", self.script], cwd

    def note_opened(self, session_id):
        self.manager.note_opened(session_id)

    def note_seen(self, session_id):
        self.manager.note_seen(session_id)


@pytest.fixture
def site(plain_site, tmp_path, holders):  # noqa: F811
    """The site with one finished review of PR2, and terminals that run a shell script."""
    from datetime import datetime, timezone

    from fastapi.testclient import TestClient

    _, world = plain_site
    shell = ShellInstead(world.manager)
    terminals = TerminalManager(shell, holders)
    app = create_app(
        world.config,
        sync_manager=SyncManager(world.config, run=lambda full: SyncStats()),
        session_manager=world.manager,
        terminal_manager=terminals,
        background_sync=False,
        watch_sessions=False,
        allowed_hosts=("testserver",),
        clock=lambda: datetime(2030, 1, 1, 12, 5, tzinfo=timezone.utc),
    )
    client = TestClient(app)
    client.post("/pr/PR2/session", headers=FETCH)
    session = only_session(world)
    world.finish(session.id)
    world.transcripts[session.id] = Path("/somewhere/transcript.jsonl")
    yield client, world, terminals, session
    terminals.close_all()


def socket(client, session_id, **headers):
    return client.websocket_connect(f"/session/{session_id}/terminal/socket", headers={**ORIGIN, **headers})


def read_until(ws, wanted: bytes) -> bytes:
    """Read what the terminal prints until `wanted` has gone by. A word from the server ends the wait."""
    printed = b""
    while wanted not in printed.replace(b"\r\n", b"\n"):
        message = ws.receive()
        assert message.get("bytes") is not None, f"expected output, got {message!r} after {printed!r}"
        printed += message["bytes"]
    return printed.replace(b"\r\n", b"\n")


def wait_for(check, seconds=8.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not check():
        time.sleep(0.02)
    return bool(check())


def running(pid: int) -> bool:
    """Say whether the process that stands in for Claude Code is still there."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


# ------------------------------------------------------------------ the page


def test_the_terminal_page_names_the_session_and_starts_nothing(site):
    client, world, terminals, session = site
    page = client.get(f"/session/{session.id}/terminal")
    assert page.status_code == 200
    html = page.text
    assert f'data-session="{session.id}"' in html and 'data-pr="PR2"' in html
    assert "<title>Claude: openedx/openedx-core#2</title>" in html
    # Its bar is one line: the session, in the list of the pull request's sessions, and the ways out.
    assert 'class="term-what"' not in html and "Add a cache" not in html and '<div class="picker" id="picker"' in html
    assert 'class="term term-auto"' in html                                 # as the desktop is, unless the configuration says
    for asset in ("vendor/xterm/xterm.js", "vendor/xterm/addon-fit.js", "vendor/xterm/xterm.css", "terminal.js", "claude-panel.js", "app.css"):
        assert f"/static/{asset}?v=" in html, asset
    assert "data-move" in html and "data-end" in html and "Resume here" in html
    assert "desktop app has this session too" not in html
    # Looking at the page is not opening the session: only its socket starts Claude Code.
    assert terminals.live() == frozenset() and world.manager.store.get(session.id).opened_at is None

    world.known_to_desktop.add(session.id)
    assert "desktop app has this session too" in client.get(f"/session/{session.id}/terminal").text


def test_only_the_terminal_page_may_style_itself_from_script(site):
    client, _, _, session = site
    policy = client.get(f"/session/{session.id}/terminal").headers["content-security-policy"]
    assert "style-src 'self' 'unsafe-inline'" in policy
    assert "script-src 'self';" in policy and "default-src 'self'" in policy and "frame-ancestors 'none'" in policy
    assert "unsafe-inline" not in client.get("/").headers["content-security-policy"]
    assert "unsafe-eval" not in policy


def test_the_terminal_page_masks_a_sensitive_pull_request_like_the_list_does(site):
    client, world, _, _ = site
    client.post("/pr/PR4/session", headers=FETCH)
    secret = next(session for session in world.manager.store.all() if session.pr_id == "PR4")
    masked = client.get(f"/session/{secret.id}/terminal").text
    assert "<title>Claude: Sensitive pull request</title>" in masked
    assert "ghsa" not in masked and "Secret fix" not in masked
    client.post("/sensitive", data={"show": "1"}, headers=FETCH)
    shown = client.get(f"/session/{secret.id}/terminal").text
    assert "<title>Claude: openedx/openedx-core-ghsa-1234-abcd#1</title>" in shown
    assert 'placeholder="Work on openedx-core-ghsa-1234-abcd#1"' in shown          # what a blank session would go by


def test_there_is_no_terminal_page_for_what_is_not_a_session(site):
    client, _, _, _ = site
    assert client.get("/session/0a1b2c3d-1111-2222-3333-444455556666/terminal").status_code == 404
    assert client.get("/session/not-a-session/terminal").status_code == 404


# ---------------------------------------------------------------- the socket


def test_the_socket_starts_the_session_and_carries_the_terminal_both_ways(site):
    client, world, terminals, session = site
    before = client.get("/sessions/status").json()["version"]
    with socket(client, session.id) as ws:
        ws.send_json({"type": "start", "cols": 132, "rows": 43})
        assert ws.receive_json() == {"type": "live", "fresh": True}
        assert b"ready at 43 132\n" in read_until(ws, b"ready at 43 132\n")       # started at the page's own size
        ws.send_bytes(b"hello\n")
        assert b"got:hello\n" in read_until(ws, b"got:hello\n")
        ws.send_json({"type": "resize", "cols": 90, "rows": 20})
        assert wait_for(lambda: terminals.get(session.id).size == (90, 20))
        ws.send_text("not json at all")                                          # ignored, not fatal
        ws.send_json({"type": "something else"})
        ws.send_bytes(b"still here\n")
        assert b"got:still here\n" in read_until(ws, b"got:still here\n")

        # What Claude Code was asked to do: carry this session on, as its first pass was run.
        (command,) = terminals._sessions.commands
        assert command[:3] == ["claude", "--resume", session.id] and "--model" in command
        # Opening it here counts as opening it, and the list says where it is running.
        assert world.manager.store.get(session.id).opened_at is not None
        assert terminals.live() == {session.id}
        assert client.get("/sessions/status").json()["version"] != before
        row = client.get("/").text
        assert f'data-terminal="{session.id}"' in row and "in-terminal" in row
        assert "It is running in a terminal here." not in row                   # the mark says so, and the words need not
        assert '<span class="visually-hidden">, in a terminal here</span></a>' in row     # but a screen reader cannot see it
        menu = client.get("/pr/PR2/claude/picker", params={"session": session.id}).text
        assert "in-terminal" in menu and ">Move to desktop app<" in menu and ">End session<" in menu
        # A mark with a label has the dot beside the label, and the words for a screen reader after it.
        world.manager.store.update(session.id, later_state="working")
        menu = client.get("/pr/PR2/claude/picker", params={"session": session.id}).text
        assert 'in-terminal">Working<span class="visually-hidden">, in a terminal here</span></span>' in menu

        # The page's own button ends it. The page is told, and the session is kept.
        assert client.post(f"/session/{session.id}/terminal/close", headers=FETCH).status_code == 204
        message = ws.receive()
        while message.get("bytes") is not None:
            message = ws.receive()
        assert json.loads(message["text"]) == {"type": "exit", "code": 7}        # hung up, as a closed window would
    assert terminals.live() == frozenset()
    assert world.manager.store.get(session.id) is not None
    board = client.get("/").text
    assert "in-terminal" not in board and ", in a terminal here" not in board
    assert client.post(f"/session/{session.id}/terminal/close", headers=FETCH).status_code == 204     # nothing to end: no error


def test_the_page_says_when_it_has_the_keyboard_and_that_is_what_you_have_looked_at(site):
    client, world, terminals, session = site
    with socket(client, session.id) as ws:
        ws.send_json({"type": "start", "cols": 80, "rows": 24})
        assert ws.receive_json() == {"type": "live", "fresh": True}
        read_until(ws, b"ready at")
        # The terminal opened, on show or not, but nobody has looked: the first pass is still news.
        assert world.manager.store.get(session.id).seen_at is None and world.view(session.id).label == "Review ready"

        ws.send_json({"type": "focus", "focused": True})
        assert wait_for(lambda: terminals.has_keyboard(session.id))
        assert wait_for(lambda: world.manager.store.get(session.id).seen_at == world.now)
        assert world.view(session.id).label == "Idle"
        assert world.manager.has_keyboard(session.id)                # the watcher of transcripts is told the same
        ws.send_json({"type": "focus", "focused": False})            # you click the list
        assert wait_for(lambda: not terminals.has_keyboard(session.id))
        ws.send_json({"type": "focus", "focused": "yes"})            # only a plain true counts
        ws.send_bytes(b"ping\n")
        read_until(ws, b"got:ping")
        assert not terminals.has_keyboard(session.id)
        ws.send_json({"type": "focus", "focused": True})
        assert wait_for(lambda: terminals.has_keyboard(session.id))
    # The page goes away without a word, as when its pane is closed: it does not have the keyboard any more.
    assert wait_for(lambda: not terminals.has_keyboard(session.id))


def test_a_page_that_comes_back_joins_the_same_terminal(site):
    client, _, terminals, session = site
    with socket(client, session.id) as first:
        first.send_json({"type": "start", "cols": 100, "rows": 30})
        assert first.receive_json()["fresh"] is True
        read_until(first, b"ready at")
        first.send_bytes(b"one\n")
        read_until(first, b"got:one\n")
    child = terminals.get(session.id).child
    assert running(child)                                       # the page went; the terminal did not

    with socket(client, session.id) as second:
        second.send_json({"type": "start", "cols": 80, "rows": 24})
        assert second.receive_json() == {"type": "live", "fresh": False}
        assert b"got:one\n" in read_until(second, b"got:one\n")       # sent what it missed
        assert terminals.get(session.id).child == child and terminals.get(session.id).size == (80, 24)
        second.send_bytes(b"two\n")
        assert b"got:two\n" in read_until(second, b"got:two\n")


class GoneOnceLeft:
    """The app, served as uvicorn serves it: once a page has left, sending to it fails with an OSError.

    The test client takes whatever is sent after the page has left without complaint,
    so without this a test cannot see what becomes of a socket whose page went away.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        gone = False

        async def heard():
            nonlocal gone
            message = await receive()
            gone = gone or message["type"] == "websocket.disconnect"
            return message

        async def say(message):
            if gone:
                raise ConnectionResetError("the page has left")
            await send(message)

        await self.app(scope, heard, say)


def test_a_page_that_leaves_ends_its_socket_without_an_error(site):
    """Closing the socket of a page that had already gone raised, and the server logged every one."""
    from fastapi.testclient import TestClient

    client, _, terminals, session = site
    served = TestClient(GoneOnceLeft(client.app))
    with socket(served, session.id) as ws:
        ws.send_json({"type": "start", "cols": 100, "rows": 30})
        ws.receive_json()
        read_until(ws, b"ready at")
    # Leaving raised nothing on the server's side, and the terminal carries on without the page.
    assert terminals.get(session.id) is not None


def test_only_this_apps_own_pages_may_open_the_socket(site):
    client, _, terminals, session = site
    for headers in ({"origin": "https://evil.example"}, {"origin": "http://testserver.evil.example"}, {"origin": "null"}):
        with pytest.raises(WebSocketDisconnect) as refused:
            with socket(client, session.id, **headers):
                pass
        assert refused.value.code == 1008
    with pytest.raises(WebSocketDisconnect):                    # and a client that does not say where it is from
        with client.websocket_connect(f"/session/{session.id}/terminal/socket"):
            pass
    with pytest.raises(WebSocketDisconnect):
        with socket(client, "not-a-session"):
            pass
    assert terminals.live() == frozenset() and terminals._sessions.commands == []


def test_the_socket_says_why_a_session_cannot_be_opened(site):
    client, world, terminals, session = site
    del world.transcripts[session.id]
    with socket(client, session.id) as ws:
        ws.send_json({"type": "start", "cols": 100, "rows": 30})
        said = ws.receive_json()
        assert said["type"] == "error" and "no record of this session" in said["message"]
    with socket(client, "0a1b2c3d-1111-2222-3333-444455556666") as ws:
        ws.send_json({"type": "start", "cols": 100, "rows": 30})
        assert "not in the list" in ws.receive_json()["message"]
    assert terminals.live() == frozenset()


def test_a_terminal_that_ends_by_itself_tells_the_page(site):
    client, _, terminals, session = site
    terminals._sessions.script = "echo goodbye; exit 3"
    with socket(client, session.id) as ws:
        ws.send_json({"type": "start", "cols": 100, "rows": 30})
        assert ws.receive_json()["type"] == "live"
        message = ws.receive()
        printed = b""
        while message.get("bytes") is not None:
            printed += message["bytes"]
            message = ws.receive()
        assert b"goodbye" in printed and json.loads(message["text"]) == {"type": "exit", "code": 3}
    assert wait_for(lambda: terminals.live() == frozenset())


# ------------------------------------------------------ one place at a time


def test_moving_to_the_desktop_app_ends_the_terminal_first(site):
    client, world, terminals, session = site
    with socket(client, session.id) as ws:
        ws.send_json({"type": "start", "cols": 100, "rows": 30})
        ws.receive_json()
        read_until(ws, b"ready at")
        child = terminals.get(session.id).child

        ended_first = []
        hand_over = world.hand_over
        world.manager._hand_over = lambda *args: ended_first.append(not running(child)) or hand_over(*args)
        assert client.post(f"/session/{session.id}/open", headers=FETCH).status_code == 204
        assert ended_first == [True]                            # the terminal had gone before the desktop app was asked
        assert world.handed_over[0][1] == session.id
        message = ws.receive()
        while message.get("bytes") is not None:
            message = ws.receive()
        assert json.loads(message["text"])["type"] == "exit"
    assert terminals.live() == frozenset()


def test_removing_a_session_ends_its_terminal(site):
    client, world, terminals, session = site
    with socket(client, session.id) as ws:
        ws.send_json({"type": "start", "cols": 100, "rows": 30})
        ws.receive_json()
        read_until(ws, b"ready at")
        child = terminals.get(session.id).child
        assert client.post(f"/session/{session.id}/remove", headers=FETCH).status_code == 204
        assert not running(child) and world.manager.store.get(session.id) is None
    assert terminals.live() == frozenset()


def test_removing_a_session_from_one_list_keeps_its_terminal_while_another_has_it(site):
    client, world, terminals, session = site
    world.manager.store.link(session.id, "PR4", "review")
    with socket(client, session.id) as ws:
        ws.send_json({"type": "start", "cols": 100, "rows": 30})
        ws.receive_json()
        read_until(ws, b"ready at")
        child = terminals.get(session.id).child
        assert client.post(f"/session/{session.id}/remove", data={"pr": "PR2"}, headers=FETCH).status_code == 204
        assert running(child) and terminals.live() == frozenset({session.id})
        assert world.manager.store.for_pr("PR2") == [] and [s.id for s in world.manager.store.for_pr("PR4")] == [session.id]
        assert client.post(f"/session/{session.id}/remove", data={"pr": "PR4"}, headers=FETCH).status_code == 204
        assert not running(child) and world.manager.store.get(session.id) is None
    assert terminals.live() == frozenset()


def test_a_terminal_outlives_the_app_and_is_there_when_it_starts_again(site):
    client, _, terminals, session = site
    with client:                                                # starts the app, and stops it on the way out
        with socket(client, session.id) as ws:
            ws.send_json({"type": "start", "cols": 100, "rows": 30})
            ws.receive_json()
            read_until(ws, b"ready at")
            ws.send_bytes(b"before\n")
            read_until(ws, b"got:before\n")
            child = terminals.get(session.id).child
    assert running(child) and terminals.live() == frozenset()  # the app let go of it, and no more

    with client:                                                # started again, it joins the terminal at once
        assert terminals.live() == {session.id}
        assert f'data-terminal="{session.id}"' in client.get("/").text
        with socket(client, session.id) as ws:
            ws.send_json({"type": "start", "cols": 100, "rows": 30})
            assert ws.receive_json() == {"type": "live", "fresh": False}
            assert b"got:before\n" in read_until(ws, b"got:before\n")     # with what it printed before
            ws.send_bytes(b"after\n")
            read_until(ws, b"got:after\n")
            assert terminals.get(session.id).child == child
        assert client.post(f"/session/{session.id}/terminal/close", headers=FETCH).status_code == 204
    assert not running(child)


# ------------------------------------------------- the first pass, as it runs


def first_pass(client, session_id, at=0):
    answer = client.get(f"/session/{session_id}/first-pass?at={at}")
    assert answer.status_code == 200
    return answer.json()


def test_a_review_has_its_claude_tab_from_the_moment_it_starts(plain_site):
    client, world = plain_site
    client.post("/pr/PR2/session", headers=FETCH)
    session = only_session(world)
    # The row's control leads to the review's own page. That is what gives it a Claude tab in the window.
    row = client.get("/").text.split('data-id="PR2"')[1].split("</article>")[0]
    assert f'data-terminal="{session.id}"' in row and "Reviewing" in row and "as Claude works" in row
    assert 'class="term term-auto first-pass"' in client.get(f"/session/{session.id}/terminal").text

    world.finish(session.id)
    row = client.get("/").text.split('data-id="PR2"')[1].split("</article>")[0]
    assert "Opens it in a terminal beside the list." in row
    assert 'class="term term-auto"' in client.get(f"/session/{session.id}/terminal").text


def test_a_review_that_never_began_says_why_in_its_claude_tab(plain_site):
    client, world = plain_site
    world.checkout_error = "`git fetch` failed"
    client.post("/pr/PR2/session", headers=FETCH)
    session = only_session(world)
    row = client.get("/").text.split('data-id="PR2"')[1].split("</article>")[0]
    assert f'data-terminal="{session.id}"' in row and "Failed" in row and "Shows it beside the list." in row
    # Its page is the one that shows a first pass, which goes on to say how it ended: here, why it never began.
    page = client.get(f"/session/{session.id}/terminal").text
    assert 'class="term term-auto first-pass"' in page and "data-stop" in page.split("Stop</button>")[0].split("<button")[-1]
    assert page.split("data-stop")[1].split(">Stop<")[0].endswith(" hidden")      # there is nothing to stop
    told = first_pass(client, session.id)
    assert (told["active"], told["state"], told["openable"], told["error"]) == (False, "failed", False, "`git fetch` failed")


def test_the_page_of_a_running_review_shows_its_first_pass_and_a_way_to_stop_it(plain_site):
    client, world = plain_site
    client.post("/pr/PR2/session", headers=FETCH)
    session = only_session(world)
    html = client.get(f"/session/{session.id}/terminal").text
    assert 'class="term term-auto first-pass"' in html and 'id="pass-log"' in html
    assert re.search(r"<button [^>]*data-stop [^>]*>Stop</button>", html)               # on show
    assert re.search(r"<button [^>]*data-end [^>]* hidden>", html)                      # nothing to end yet
    assert re.search(r"<button [^>]*data-move [^>]* hidden>Move", html)

    world.finish(session.id)
    html = client.get(f"/session/{session.id}/terminal").text
    assert "first-pass" not in html.split("<body")[1].split(">")[0]
    assert re.search(r"<button [^>]*data-stop [^>]* hidden>", html)
    assert re.search(r"<button [^>]*data-end [^>]*>End session</button>", html)


def test_the_first_pass_is_shown_as_it_goes_and_says_when_it_is_over(plain_site):
    client, world = plain_site
    client.post("/pr/PR2/session", headers=FETCH)
    session = only_session(world)
    world.write(session.id, said(input_tokens=10))
    first = first_pass(client, session.id)
    assert first["active"] and first["state"] == "running" and first["status"].startswith("Reviewing")
    assert first["entries"] == [{"kind": "tool", "id": "", "name": "Bash", "detail": "git diff"}]
    assert first["prompt"] == world.launched[0]["prompt"] and not first["more"] and not first["hidden"]

    # Each look goes on from where the last one ended. The prompt comes only with the first.
    again = first_pass(client, session.id, first["at"])
    assert again["entries"] == [] and again["at"] == first["at"] and "prompt" not in again
    world.write(session.id, {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "", "content": "a.py | 2 +-"}]}})
    later = first_pass(client, session.id, first["at"])
    assert later["entries"] == [{"kind": "result", "id": "", "error": False, "lines": ["a.py | 2 +-"], "more": 0}]

    world.finish(session.id)
    over = first_pass(client, session.id, later["at"])
    assert not over["active"] and over["state"] == "finished" and over["openable"] and over["entries"] == []
    assert over["status"] == "Review ready"         # what it cost is in the bar beside it, not said again here
    # A place to go on from that makes no sense is the start.
    assert len(client.get(f"/session/{session.id}/first-pass?at=-4").json()["entries"]) == 2
    assert len(client.get(f"/session/{session.id}/first-pass?at=soon").json()["entries"]) == 2


def test_a_first_pass_that_was_stopped_or_never_began_says_so(plain_site):
    client, world = plain_site
    client.post("/pr/PR2/session", headers=FETCH)
    session = only_session(world)
    client.post(f"/session/{session.id}/stop", headers=FETCH)
    assert first_pass(client, session.id)["status"] == "Stopping"
    world.runs[session.id].code = -15
    world.manager.tick()
    stopped = first_pass(client, session.id)
    assert (stopped["active"], stopped["state"], stopped["openable"]) == (False, "stopped", True)

    client.post(f"/session/{session.id}/remove", headers=FETCH)
    world.checkout_error = "`git fetch` failed: no such repository"
    client.post("/pr/PR2/session", headers=FETCH)
    failed = first_pass(client, only_session(world).id)
    assert (failed["state"], failed["openable"]) == ("failed", False) and "no such repository" in failed["error"]


def test_a_sensitive_first_pass_shows_nothing_while_masked(plain_site):
    client, world = plain_site
    world.checkout_error = f"`git fetch` failed: could not read {ADVISORY}"
    client.post("/pr/PR4/session", headers=FETCH)
    failed = only_session(world)
    world.checkout_error = None
    client.post(f"/session/{failed.id}/remove", headers=FETCH)
    client.post("/pr/PR4/session", headers=FETCH)
    secret = only_session(world)
    world.write(secret.id, {"type": "assistant", "message": {"id": "m", "model": "claude-opus-5-5", "stop_reason": "tool_use",
                "content": [{"type": "tool_use", "name": "Read", "input": {"file_path": f"/code/{ADVISORY}/parser.py"}}]}})

    masked = first_pass(client, secret.id)
    assert masked["hidden"] and masked["entries"] == [] and masked["at"] == 0 and "prompt" not in masked
    assert "ghsa" not in json.dumps(masked)

    client.post("/sensitive", content="show=1", headers=FETCH)
    shown = first_pass(client, secret.id)
    assert not shown["hidden"] and shown["entries"][0]["detail"] == f"/code/{ADVISORY}/parser.py" and "prompt" in shown


def test_a_failure_that_names_a_sensitive_pull_request_is_masked_too(plain_site):
    client, world = plain_site
    world.checkout_error = f"`git fetch` failed: could not read {ADVISORY}"
    client.post("/pr/PR4/session", headers=FETCH)
    failed = first_pass(client, only_session(world).id)
    assert failed["error"] == "The reason is hidden while masked." and "ghsa" not in json.dumps(failed)


def test_there_is_no_first_pass_for_what_is_not_a_session(plain_site):
    client, _ = plain_site
    assert client.get("/session/0a1b2c3d-1111-2222-3333-444455556666/first-pass").status_code == 404
    assert client.get("/session/not-a-session/first-pass").status_code == 404
