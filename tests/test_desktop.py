"""The desktop window. The parts that need Qt are skipped where its web view is not installed."""

import http.server
import json
import os
import sys
import threading
import types

import pytest

from review_docket import cli
from review_docket.config import parse_config

# ------------------------------------------------------- starting the window


class Answer(http.server.BaseHTTPRequestHandler):
    body = b"{}"

    def do_GET(self):  # noqa: N802 (http.server's naming)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *args):
        pass


@pytest.fixture
def listening():
    """Start a local server that answers every request with the given JSON, and return its port."""
    servers = []

    def start(answer: dict) -> int:
        handler = type("Handler", (Answer,), {"body": json.dumps(answer).encode()})
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)     # see bar_page
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server.server_address[1]

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def fake_window(monkeypatch):
    """Stand in for the Qt window, so that starting it can be tested without Qt.

    What the window opened on is listed; what it said in a dialog instead is in `.complaints`.
    """
    opened = Opened()
    module = types.ModuleType("review_docket.desktop")
    module.run = lambda base, data_dir, keep_open=20, terminal_theme="dark", check=None: (
        opened.append((base, data_dir, keep_open, check)) or 0
    )
    module.complain = opened.complaints.append
    monkeypatch.setitem(sys.modules, "review_docket.desktop", module)
    return opened


class Opened(list):
    def __init__(self):
        super().__init__()
        self.complaints = []


@pytest.fixture
def standalone():
    """A stand-in for `review-docket serve`: it answers as Review Docket does, and stops when asked to."""
    servers = []

    def start(stop_status: int = 202) -> int:
        class Handler(Answer):
            body = json.dumps({"generation": 0}).encode()

            def do_POST(self):  # noqa: N802
                self.send_response(stop_status)
                self.end_headers()
                if stop_status == 202 and self.path == "/quit":
                    threading.Thread(target=server.shutdown).start()

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=lambda: (server.serve_forever(), server.server_close()), daemon=True).start()
        servers.append(server)
        return server.server_address[1]

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def fake_server(started):
    """Stand in for serving the app from a thread, noting each server it would start."""
    def serve(config, port, background_sync):
        server = types.SimpleNamespace(port=port, background_sync=background_sync, stopped=False)
        server.stop = lambda: setattr(server, "stopped", True)
        started.append(server)
        return server

    return serve


def free_port() -> int:
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_who_is_serving_tells_this_app_from_anything_else(listening):
    assert cli.who_is_serving(free_port()) is None
    assert cli.who_is_serving(listening({"generation": 3, "running": False})) == "docket"
    assert cli.who_is_serving(listening({"hello": "world"})) == "other"


def test_the_window_starts_its_own_server_and_stops_it_afterwards(tmp_path, monkeypatch, fake_window):
    config = parse_config({"desktop": {"keep_open": 5}}, base_dir=tmp_path)
    started = []
    monkeypatch.setattr(cli, "serve_in_background", fake_server(started))
    port = free_port()
    assert cli.run_app(config, port=port, background_sync=False) == 0
    assert fake_window == [(f"http://127.0.0.1:{port}", config.data_dir, 5, None)]
    assert (started[0].port, started[0].background_sync, started[0].stopped) == (port, False, True)


def test_a_review_docket_already_serving_makes_way_for_the_windows_own(tmp_path, monkeypatch, fake_window, standalone, capsys):
    """One left serving would outlive the window, so the window has it stop and serves for itself."""
    config = parse_config({}, base_dir=tmp_path)
    started = []
    monkeypatch.setattr(cli, "serve_in_background", fake_server(started))
    port = standalone()
    assert cli.run_app(config, port=port, background_sync=True) == 0
    assert [server.port for server in started] == [port] and started[0].stopped
    assert fake_window[0][0] == f"http://127.0.0.1:{port}" and fake_window.complaints == []
    assert "has stopped. The window runs its own now." in capsys.readouterr().out


@pytest.mark.parametrize("answer, said", [
    (501, "from before this version"),                # an older Review Docket, with no way to ask
    (409, "window is already open"),                  # another window's server, with its own lock
])
def test_a_review_docket_that_will_not_stop_keeps_the_window_from_opening(tmp_path, monkeypatch, fake_window, standalone, answer, said):
    config = parse_config({}, base_dir=tmp_path)
    monkeypatch.setattr(cli, "serve_in_background", lambda *args: pytest.fail("it must not start a second server"))
    port = standalone(stop_status=answer)
    assert cli.run_app(config, port=port, background_sync=True) == 1
    assert fake_window == [] and len(fake_window.complaints) == 1 and said in fake_window.complaints[0]


def test_a_self_check_uses_the_review_docket_already_serving_and_stops_nothing(tmp_path, monkeypatch, fake_window, listening):
    """A check is a look at the window. It must never stop the app someone is using."""
    config = parse_config({}, base_dir=tmp_path)
    monkeypatch.setattr(cli, "serve_in_background", lambda *args: pytest.fail("it must not start a second server"))
    port = listening({"generation": 0})                # answers no POST: asking it to stop would fail the run
    assert cli.run_app(config, port=port, background_sync=True, check=str(tmp_path / "window.png")) == 0
    assert fake_window[0][0] == f"http://127.0.0.1:{port}"


def test_the_window_will_not_point_at_someone_elses_server(tmp_path, fake_window, listening, capsys):
    config = parse_config({}, base_dir=tmp_path)
    port = listening({"hello": "world"})
    assert cli.run_app(config, port=port, background_sync=True) == 1
    assert fake_window == []
    assert f"Something else is using port {port}" in capsys.readouterr().err
    assert f"Something else is using port {port}" in fake_window.complaints[0]      # said where it can be seen


def test_without_the_optional_extra_it_says_how_to_get_it(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "review_docket.desktop", None)        # importing it now fails
    assert cli.run_app(parse_config({}, base_dir=tmp_path), port=free_port(), background_sync=False) == 1
    assert "uv sync --extra desktop" in capsys.readouterr().err


def test_the_app_can_be_served_from_a_thread_and_stopped_with_the_window(tmp_path):
    """The window needs the main thread for itself, so the web app has to run beside it, and end with it."""
    config = parse_config({}, base_dir=tmp_path)
    port = free_port()
    server = cli.serve_in_background(config, port, background_sync=False)
    try:
        assert cli.who_is_serving(port) == "docket"
        assert cli.ask_to_quit(port, wait=1) is not None            # the window's own server is not asked away
    finally:
        server.stop()
    # Stopping waits for the app to wind down, so nothing of it is left once it returns.
    assert not server.thread.is_alive() and cli.who_is_serving(port) is None


# ------------------------------------------------------------ the window itself

needs_qt = pytest.mark.skipif(
    __import__("importlib").util.find_spec("PySide6") is None
    or __import__("importlib").util.find_spec("PySide6.QtWebEngineWidgets") is None,
    reason="Qt's web view (the desktop extra) is not installed",
)


@pytest.fixture(scope="module")
def qt(tmp_path_factory):
    """One Qt application for these tests, drawing to nothing and keeping its files out of the home directory."""
    scratch = tmp_path_factory.mktemp("qt")
    os.environ.update(
        QT_QPA_PLATFORM="offscreen",
        QTWEBENGINE_CHROMIUM_FLAGS="--disable-gpu",
        QT_QUICK_BACKEND="software",
        XDG_CACHE_HOME=str(scratch / "cache"),
        XDG_DATA_HOME=str(scratch / "data"),
        XDG_CONFIG_HOME=str(scratch / "config"),
    )
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication(["test"])


BASE = "http://127.0.0.1:9"       # nothing listens here; the window's wiring does not depend on a page loading


@needs_qt
def test_same_site_compares_scheme_host_and_port():
    from review_docket.desktop import may_show, same_site

    assert same_site("http://127.0.0.1:8642/pr/1?x=1", "http://127.0.0.1:8642")
    assert not same_site("http://127.0.0.1:8643/", "http://127.0.0.1:8642")
    assert not same_site("https://127.0.0.1:8642/", "http://127.0.0.1:8642")
    assert not same_site("https://github.com/openedx/openedx-core/pull/1", "http://127.0.0.1:8642")
    assert not same_site("http://127.0.0.1.evil.example:8642/", "http://127.0.0.1:8642")

    # What the list may ask a pane to show: GitHub, or this app's own way there for a masked row.
    assert may_show("https://github.com/openedx/openedx-core/pull/1", "http://127.0.0.1:8642")
    assert may_show("http://127.0.0.1:8642/pr/PR1/github", "http://127.0.0.1:8642")
    assert not may_show("https://github.com.evil.example/x", "http://127.0.0.1:8642")
    assert not may_show("http://github.com/openedx/openedx-core/pull/1", "http://127.0.0.1:8642")
    assert not may_show("javascript:alert(1)", "http://127.0.0.1:8642")


def a_window(tmp_path, **options):
    from review_docket.desktop import DocketWindow

    return DocketWindow(BASE, tmp_path, **options)


def github(pr: str) -> str:
    """Where a pull request's GitHub tab starts: this app's own way to it, so that a test fetches nothing from GitHub."""
    return f"{BASE}/pr/{pr}/github"


def details(pr: str) -> str:
    return f"{BASE}/pr/{pr}"


def switched_on(window) -> list[str]:
    """The panels whose switches in the Panels menu are on."""
    return [panel for panel, switch in window.toggles.items() if switch.isChecked()]


def switchable(window) -> list[str]:
    """The panels whose switches can be used: not the last one on, nor any with no pull request on show."""
    return [panel for panel, switch in window.toggles.items() if switch.isEnabled()]


def on_show(window) -> list[str]:
    """The panels the window has on beside the list, by what ADS has open: in front, or behind another as a tab."""
    return [panel for panel, dock in window.docks.items() if not dock.isClosed()]


def in_front(window) -> list[str]:
    """The panels you can see: those on, and in front of any other in their place."""
    return [panel for panel, dock in window.docks.items() if not dock.isClosed() and dock.isVisible()]


def asking(page, qt=None):
    """A page's way of asking the window for something: it "goes" to an address under /shell/, and is refused."""
    from urllib.parse import urlencode

    from PySide6.QtCore import QUrl
    from PySide6.QtWebEngineCore import QWebEnginePage

    def ask(what: str, **query) -> bool:
        address = QUrl(f"{BASE}/shell/{what}?{urlencode(query)}")
        went = page.acceptNavigationRequest(address, QWebEnginePage.NavigationType.NavigationTypeLinkClicked, True)
        if qt is not None:
            qt.processEvents()          # a pane's page is answered once its request has been refused
        return went

    return ask


def wait_for(condition, most_ms: int = 5000) -> bool:
    """Let Qt run until `condition` holds, for up to `most_ms`. Says whether it came to hold."""
    from PySide6.QtTest import QTest

    for _ in range(most_ms // 20):
        if condition():
            return True
        QTest.qWait(20)
    return condition()


def has_keyboard(window, widget) -> bool:
    focused = window.focusWidget()
    return focused is not None and (focused is widget or widget.isAncestorOf(focused))


ALL_ZOOMS_AT_REST = {"list": 1.0, "github": 1.0, "claude": 1.0, "details": 1.0}


@needs_qt
def test_the_window_has_the_list_on_the_left_and_a_pull_requests_panels_on_the_right(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        assert window.windowTitle() == "Review Docket"
        assert window.splitter.count() == 2
        assert window.splitter.widget(0) is window.list
        # Beside it, the panels: tabs in a dock manager of their own, so that arranging them never moves the list.
        assert window.dock_manager.parentWidget() is window.splitter.widget(1)
        assert list(window.docks) == ["github", "claude", "details"] and window.slots == window.docks
        assert all(together(window, "github", panel) for panel in ("claude", "details"))     # one place, to begin with
        assert window.list.url().toString().rstrip("/") == BASE
        assert window.profile.persistentStoragePath().startswith(str(tmp_path))    # kept with this machine's data
        # Before anything is opened: the welcome page in the GitHub panel, and no switch to use but the list's.
        assert window.view() is window.welcome and window.current is None and window.row is None and window.panes == {}
        assert window.github_view() is window.welcome and on_show(window) == ["github"] and window.tab() is None
        assert switched_on(window) == [] and switchable(window) == []
        assert window.list_toggle.isChecked() and window.list_toggle.isEnabled()
        assert window.address.isReadOnly() and window.address.text() == ""
        assert not any(action.isEnabled() for action in (window.back, window.forward, window.reload, window.home, window.close_action))
    finally:
        window.release()


@needs_qt
def test_the_keyboard_starts_with_the_list_and_is_not_left_in_a_panel_that_is_put_away(qt, tmp_path):
    """The list's keys work from the start. Qt's own choice was the address in the strip."""
    window = a_window(tmp_path)
    try:
        window.show()
        window.activateWindow()
        qt.processEvents()
        assert has_keyboard(window, window.list)
        # You click in the address to copy it, then turn the GitHub panel off. Hidden while it held
        # the keyboard, the strip would pass it on as the Tab key does, into some page's first box.
        window.show_row("PR1", "details")
        window.show_row("PR1", "github")
        window.address.setFocus()
        assert window.focusWidget() is window.address
        window.toggle("github", False)
        assert on_show(window) == ["details"] and has_keyboard(window, window.view())

        # A terminal you were typing in is ended and its pane goes: the same, for the same reason.
        window.learn("PR1", SESSION)
        window.show_row("PR1", "claude")
        assert has_keyboard(window, window.panes[CLAUDE])
        window.close_pane(CLAUDE)
        assert on_show(window) == ["details"] and has_keyboard(window, window.view())
        # And a pull request closed with Ctrl+W from inside one of its panels.
        window.show_row("PR2")
        window.view().setFocus()
        window.close_row()
        assert window.row == "PR1" and has_keyboard(window, window.view())
        # Closed from the list, the keyboard stays with the list.
        window.list.setFocus()
        window.close_row()
        assert window.current is None and has_keyboard(window, window.list)
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_pull_request_opens_on_github_and_other_panels_join_it_as_tabs(qt, tmp_path):
    from review_docket.desktop import AppPage, GitHubPage

    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        first = window.view()
        assert (window.row, window.tab(), window.current) == ("PR1", "github", "github:PR1")
        assert isinstance(first.page(), GitHubPage) and first.page().requestedUrl().toString() == github("PR1")
        assert first.page().profile() is window.list.page().profile()               # one sign-in for all of them
        # GitHub alone. The last panel cannot go; the others can come, Claude with no review included.
        assert on_show(window) == switched_on(window) == ["github"] and switchable(window) == ["claude", "details"]
        assert window.reload.isEnabled() and window.close_action.isEnabled()

        # Its details are this app's own page about it, in a pane of its own. Nothing was loaded for it until now.
        assert list(window.panes) == ["github:PR1"]
        window.show_row("PR1", "details")
        page = window.view().page()
        assert (window.row, window.tab(), window.side()) == ("PR1", "details", "details")
        assert isinstance(page, AppPage) and page.requestedUrl().toString() == details("PR1")
        assert [script.name() for script in page.scripts().toList()] == ["review-docket-desktop"]
        # A tab beside GitHub's, in front of it, not in its place: GitHub's is the very pane that was there, with its strip.
        assert on_show(window) == switched_on(window) == ["github", "details"] and switchable(window) == ["github", "claude", "details"]
        assert together(window, "github", "details")
        assert window.github_view() is first and window.reload.isEnabled()
        assert list(window.panes) == ["github:PR1", "details:PR1"]                  # most recently in front last

        # GitHub to the front again: the very pane that was left, not a fresh load of the same address.
        first.setProperty("left_as", "files changed, with a comment half written")
        window.show_row("PR1", "github")
        assert window.view() is first and first.property("left_as") == "files changed, with a comment half written"
        assert on_show(window) == ["github", "details"] and window.docks["github"].isCurrentTab()
        assert not window.docks["details"].isCurrentTab()
        assert list(window.panes) == ["details:PR1", "github:PR1"]
    finally:
        window.release()


@needs_qt
def test_a_panel_turned_off_keeps_its_page_and_the_last_one_stays(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.show_row("PR1", "details")
        detail = window.view()
        window.toggle("details", False)
        assert on_show(window) == switched_on(window) == ["github"] and window.tab() == "github"
        assert "details:PR1" in window.panes                                          # put away, not closed
        window.toggle("details", True)
        assert window.view() is detail and window.tab() == "details"

        # Turned off from the front, the next one on show comes forward. The last one on stays on.
        window.toggle("github", False)
        assert on_show(window) == ["details"] and switchable(window) == ["github", "claude"]
        window.toggle("details", False)
        assert on_show(window) == switched_on(window) == ["details"]
        # Claude can be turned on with no review: see the tests of its panel below.
        window.toggle("claude", True)
        assert on_show(window) == ["claude", "details"] and window.tab() == "claude"
    finally:
        window.release()


@needs_qt
def test_with_the_github_panel_off_its_strip_has_nothing_to_act_on(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.show_row("PR2")                       # a GitHub pane, left in the GitHub panel's stack
        window.show_row("PR1", "details")
        window.toggle("github", False)
        assert window.github_view() is None and window.docks["github"].isClosed()
        assert not any(action.isEnabled() for action in (window.back, window.forward, window.reload, window.home, window.outside))
        assert window.close_action.isEnabled() and window.address.text() == ""
        window.go_home()
        window._browse("reload")                     # asked anyway, nothing happens to a page you cannot see
    finally:
        window.release()


@needs_qt
def test_each_pull_request_comes_back_with_its_own_panels_and_the_one_you_were_in_at_the_front(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.show_row("PR1", "details")
        window.show_row("PR2")                       # never opened before: GitHub alone
        assert on_show(window) == ["github"]
        left = window.view()

        window.show_row("PR1")                       # no panel named, as when its title is chosen in the list
        assert on_show(window) == ["github", "details"] and window.tab() == "details"
        window.show_row("PR2")
        assert on_show(window) == ["github"] and window.view() is left

        # A switch used with the pointer is what the pull request is then left with.
        window.toggle("details", True)
        assert on_show(window) == ["github", "details"] and window.tab() == "details"
        window.show_row("PR2", "github")             # then back to GitHub, in front
        window.show_row("PR1")
        window.show_row("PR2")
        assert on_show(window) == ["github", "details"] and window.tab() == "github"
    finally:
        window.release()


def place(window, panel: str):
    """Where a panel's place is beside the list, in the dock manager's own terms."""
    from PySide6.QtCore import QRect

    area = window.docks[panel].dockAreaWidget()
    return QRect(area.mapTo(window.dock_manager, area.rect().topLeft()), area.size())


def together(window, a: str, b: str) -> bool:
    """Whether two panels are tabs of one place."""
    return window.docks[a].dockAreaWidget() is window.docks[b].dockAreaWidget()


def beside(window, a: str, b: str) -> bool:
    """Whether panel `b` has a place to the right of panel `a`'s, the two side by side."""
    first, second = place(window, a), place(window, b)
    return not together(window, a, b) and second.left() >= first.right() and second.top() == first.top()


def under(window, a: str, b: str) -> bool:
    """Whether panel `b` has a place below panel `a`'s, one over the other."""
    first, second = place(window, a), place(window, b)
    return not together(window, a, b) and second.top() >= first.bottom() and second.left() == first.left()


def a_shown_window(qt, tmp_path):
    window = a_window(tmp_path)
    window.resize(1600, 900)
    window.splitter.setSizes([400, 1200])
    window.show()
    qt.processEvents()
    return window


def drop(window, panel: str, where, onto: str | None = None, *, outside=None) -> None:
    """Drag a panel by its tab with the mouse, as you would, and let go on one of the targets ADS shows.

    `where` is the side of `onto`'s place to drop it on, or the middle to make it one of that
    place's tabs. With `outside`, a point in the window's own terms, it is let go there instead.
    ADS reads the pointer where it is, so the pointer is moved as well as told about.
    """
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QCursor, QMouseEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    tab = window.docks[panel].tabWidget()

    def send(kind, at, button, buttons) -> None:
        QCursor.setPos(at)
        event = QMouseEvent(kind, QPointF(tab.mapFromGlobal(at)), QPointF(at), button, buttons, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(tab, event)
        QTest.qWait(15)

    left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
    start = tab.mapToGlobal(tab.rect().center())
    send(QEvent.Type.MouseButtonPress, start, left, left)
    target_area = window.docks[onto or panel].dockAreaWidget()
    middle = target_area.mapToGlobal(target_area.rect().center())
    for step in range(1, 7):
        send(QEvent.Type.MouseMove, start + (middle - start) * step / 6, none, left)
    if outside is not None:
        goal = window.mapToGlobal(outside)
    else:
        targets = [
            label for label in QApplication.allWidgets()
            if label.objectName() == "DockWidgetAreaLabel" and label.isVisible() and int(label.property("dockWidgetArea")) == int(where.value)
        ]
        assert targets, f"ADS shows no {where} target to drop {panel} on"
        nearest = min(targets, key=lambda label: (label.mapToGlobal(label.rect().center()) - middle).manhattanLength())
        goal = nearest.mapToGlobal(nearest.rect().center())
    send(QEvent.Type.MouseMove, goal, none, left)
    send(QEvent.Type.MouseMove, goal + QPoint(0, 1), none, left)
    send(QEvent.Type.MouseButtonRelease, goal + QPoint(0, 1), left, none)
    QTest.qWait(100)


@needs_qt
def test_each_pull_request_keeps_its_own_arrangement_of_the_panels(qt, tmp_path):
    import PySide6QtAds as ads

    window = a_shown_window(qt, tmp_path)
    try:
        window.show_row("PR1", "details")
        qt.processEvents()
        assert together(window, "github", "details") and in_front(window) == ["details"]     # tabs, to begin with

        # Put below GitHub, as a drag would.
        window.dock_manager.addDockWidget(ads.DockWidgetArea.BottomDockWidgetArea, window.docks["details"], window.docks["github"].dockAreaWidget())
        qt.processEvents()
        assert under(window, "github", "details") and in_front(window) == ["github", "details"]
        assert window.layout_of("PR1").arrangement                              # noted as it moved

        window.show_row("PR2", "details")                                      # another pull request: its own
        qt.processEvents()
        assert together(window, "github", "details")
        window.show_row("PR1")
        qt.processEvents()
        assert under(window, "github", "details") and in_front(window) == ["github", "details"]

        # A panel turned on comes where it last was: as one of GitHub's tabs, never having been anywhere else.
        window.learn("PR1", SESSION)
        window.show_row("PR1", "claude")
        qt.processEvents()
        assert on_show(window) == ["github", "claude", "details"] and together(window, "github", "claude")
        assert in_front(window) == ["claude", "details"]
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_panel_turned_on_where_it_had_a_place_of_its_own_gets_a_fair_share_of_the_room(qt, tmp_path):
    """ADS gives a place it shows again the size it had, which for one put back by an arrangement can be a sliver."""
    import PySide6QtAds as ads

    window = a_shown_window(qt, tmp_path)
    try:
        window.learn("PR1", SESSION)
        window.show_row("PR1", "details")
        window.show_row("PR1", "claude")
        window.dock_manager.addDockWidget(ads.DockWidgetArea.RightDockWidgetArea, window.docks["claude"], window.docks["github"].dockAreaWidget())
        qt.processEvents()
        assert beside(window, "github", "claude")
        # Each step a moment after the last, as with a person at the controls: the window has redrawn
        # in between, and so what it writes down of an arrangement is what was on the screen.
        window.toggle("claude", False)                   # its place is emptied, and kept for it
        qt.processEvents()
        window.show_row("PR2")
        qt.processEvents()
        window.show_row("PR1")                           # the arrangement it was left with, put back
        qt.processEvents()
        window.toggle("claude", True)
        qt.processEvents()
        assert beside(window, "github", "claude")
        assert place(window, "claude").width() >= window.dock_manager.width() // 3
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_panel_is_never_floated_out_of_the_window(qt, tmp_path):
    from PySide6.QtTest import QTest

    from review_docket.desktop import MOVABLE

    floatable = __import__("PySide6QtAds").CDockWidget.DockWidgetFeature.DockWidgetFloatable
    window = a_shown_window(qt, tmp_path)
    try:
        window.learn("PR1", SESSION)
        window.show_row("PR1", "claude")
        for dock in window.docks.values():
            assert not dock.features() & floatable and dock.features() & MOVABLE    # moved, but offered no way out
        # Let go outside the window, a panel stays where it was.
        drop(window, "claude", None, outside=window.rect().bottomRight() * 2)
        assert not window.docks["claude"].isFloating() and not window.dock_manager.floatingWidgets()
        assert together(window, "github", "claude") and on_show(window) == ["github", "claude"]
        # And one that gets out anyway is put back once it is let go of, still on.
        window.dock_manager.addDockWidgetFloating(window.docks["claude"])
        assert window.docks["claude"].isFloating()
        QTest.qWait(400)
        assert not window.docks["claude"].isFloating() and not window.dock_manager.floatingWidgets()
        assert on_show(window) == ["github", "claude"] and together(window, "github", "claude")
    finally:
        window.close()
        window.release()


@needs_qt
def test_on_wayland_a_drag_stops_at_the_edge_of_the_window(qt, tmp_path):
    """On Wayland ADS turns a drag that leaves the window into a window of the panel's own. The pointer's moves past the edge are kept from it."""
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication

    window = a_shown_window(qt, tmp_path)
    try:
        window.show_row("PR1", "details")
        tab, guard = window.docks["details"].tabWidget(), window.keep_inside

        def kept_from(watched, at: QPoint, buttons=Qt.MouseButton.LeftButton) -> bool:
            """Whether a move of the pointer to `at` is kept from what is being dragged.

            Through Qt, as the pointer's own move would come: a move kept back is still accepted
            when it returns, and one passed on is ignored by the tab or strip it reaches.
            """
            here = window.mapToGlobal(at)
            event = QMouseEvent(
                QEvent.Type.MouseMove, QPointF(watched.mapFromGlobal(here)), QPointF(here), Qt.MouseButton.NoButton, buttons,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(watched, event)
            return event.isAccepted()

        past_the_edge, inside = QPoint(window.width() + 40, 300), QPoint(window.width() - 40, 300)
        guard.active = True
        assert kept_from(tab, past_the_edge)                                   # past the edge, the button held
        assert not kept_from(tab, inside)
        # Only passing over the edge, no button held. Qt delivers such a move only to what follows the
        # mouse, which a tab does not, so the guard itself is asked.
        here = window.mapToGlobal(past_the_edge)
        passing = QMouseEvent(
            QEvent.Type.MouseMove, QPointF(tab.mapFromGlobal(here)), QPointF(here), Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        assert not guard.eventFilter(tab, passing)
        guard.active = False                                                   # elsewhere ADS keeps the panel in itself
        assert not kept_from(tab, past_the_edge)
        # Every tab, and the strip of every place, is watched: a place made by a drop as well.
        guard.active = True
        drop(window, "details", __import__("PySide6QtAds").DockWidgetArea.RightDockWidgetArea, onto="github")
        assert beside(window, "github", "details")
        for dock in window.docks.values():
            assert kept_from(dock.tabWidget(), past_the_edge) and kept_from(dock.dockAreaWidget().titleBar(), past_the_edge)
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_panel_dragged_by_its_tab_goes_beside_below_or_in_with_another_and_stays_in_the_window(qt, tmp_path):
    import PySide6QtAds as ads

    window = a_shown_window(qt, tmp_path)
    try:
        window.learn("PR1", SESSION)
        window.show_row("PR1", "details")
        window.show_row("PR1", "claude")
        qt.processEvents()
        assert together(window, "github", "claude") and together(window, "github", "details")

        drop(window, "claude", ads.DockWidgetArea.RightDockWidgetArea, onto="github")
        assert beside(window, "github", "claude") and "claude" in in_front(window) and window.tab() == "claude"
        drop(window, "details", ads.DockWidgetArea.BottomDockWidgetArea, onto="github")
        assert under(window, "github", "details") and beside(window, "github", "claude")
        assert in_front(window) == ["github", "claude", "details"]
        assert window.layout_of("PR1").arrangement                              # noted, for this pull request
        drop(window, "details", ads.DockWidgetArea.CenterDockWidgetArea, onto="claude")
        assert together(window, "claude", "details") and window.tab() == "details"     # in front of its new place
        assert not any(dock.isFloating() for dock in window.docks.values()) and on_show(window) == ["github", "claude", "details"]
    finally:
        window.close()
        window.release()


@needs_qt
def test_each_panel_has_a_tab_with_its_name_readable_whatever_the_theme(qt, tmp_path, monkeypatch):
    from PySide6.QtGui import QColor, QPalette

    from review_docket.desktop import OWN_STYLE

    window = a_shown_window(qt, tmp_path)
    try:
        window.show_row("PR1", "details")
        for panel, name in (("github", "GitHub"), ("claude", "Claude"), ("details", "Details")):
            assert window.docks[panel].tabWidget().text() == name
        # A size up from ADS's own: taller, the names larger and heavier, and the one in front underlined.
        sheet = window.dock_manager.styleSheet()
        assert 'activeTab="true"] {' in sheet and "border-bottom-color: palette(highlight)" in sheet
        for panel, name in (("github", "GitHub"), ("details", "Details")):
            tab = window.docks[panel].tabWidget()
            label = next(child for child in tab.children() if type(child).__name__ == "CElidingLabel")
            assert tab.height() >= 30 and label.font().pointSizeF() > qt.font().pointSizeF() and label.font().weight() >= 600
            # The whole name shows: its words fit the room it is given, which a padding on it would take some of.
            assert label.text() == name and label.fontMetrics().horizontalAdvance(name) <= label.contentsRect().width()
        # ADS dims the names on tabs behind others to the theme's "light", all but the background in a dark
        # theme. They are the words' own colour, a little faded, and laid over ADS's again when it reloads.
        for around, words in (("#202020", "#e0e0e0"), ("#f0f0f0", "#101010")):
            palette = QPalette()
            palette.setColor(QPalette.ColorRole.Window, QColor(around))
            palette.setColor(QPalette.ColorRole.WindowText, QColor(words))
            monkeypatch.setattr("review_docket.desktop.QApplication.palette", lambda palette=palette: palette)
            window.dock_manager.setStyleSheet("/* ADS's own, loaded anew */")
            window._tint_all()
            qt.processEvents()
            sheet = window.dock_manager.styleSheet()
            colour = QColor(words)
            assert sheet.startswith("/* ADS's own") and sheet.count(OWN_STYLE) == 1
            assert f"rgba({colour.red()}, {colour.green()}, {colour.blue()}, 0.68)" in sheet
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_tabs_close_button_and_middle_click_turn_it_off_and_the_last_one_has_neither(qt, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QCursor
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QAbstractButton

    from review_docket.desktop import CLOSABLE

    def close_button(panel: str):
        return window.docks[panel].tabWidget().findChild(QAbstractButton, "tabCloseButton")

    def middle_click(panel: str) -> None:
        """ADS closes a tab only if the pointer is still on it when the button comes up, so it is put there."""
        tab = window.docks[panel].tabWidget()
        QCursor.setPos(tab.mapToGlobal(tab.rect().center()))
        QTest.mouseClick(tab, Qt.MouseButton.MiddleButton)
        qt.processEvents()

    window = a_shown_window(qt, tmp_path)
    try:
        window.show_row("PR1")
        assert not window.docks["github"].features() & CLOSABLE and close_button("github").isHidden()   # the last one on
        window.show_row("PR1", "details")
        assert all(window.docks[panel].features() & CLOSABLE for panel in ("github", "details"))
        assert not close_button("github").isHidden() and not close_button("details").isHidden()

        close_button("details").click()                                       # its close button, as its switch
        qt.processEvents()
        assert on_show(window) == switched_on(window) == ["github"] and window.layout_of("PR1").panels == ("github",)
        assert "details:PR1" in window.panes and close_button("github").isHidden()
        middle_click("github")
        assert on_show(window) == ["github"]                                   # the last one on stays
        window.show_row("PR2")
        window.show_row("PR1")
        assert on_show(window) == ["github"]                                   # and it stays off

        window.show_row("PR1", "details")
        middle_click("github")                                                 # as in a browser
        assert on_show(window) == ["details"] and window.tab() == "details"
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_tab_brought_to_the_front_is_the_pane_in_front_and_takes_the_keyboard_from_the_one_it_covers(qt, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    window = a_shown_window(qt, tmp_path)
    try:
        window.activateWindow()
        window.show_row("PR1", "details")
        window.show_row("PR1", "github")
        github_pane, details_pane = window.panes["github:PR1"], window.panes["details:PR1"]
        github_pane.setFocus()
        assert has_keyboard(window, github_pane)

        QTest.mouseClick(window.docks["details"].tabWidget(), Qt.MouseButton.LeftButton)
        qt.processEvents()
        assert in_front(window) == ["details"] and window.tab() == "details" and window.view() is details_pane
        assert has_keyboard(window, details_pane)                              # not some page's first box
        assert list(window.panes)[-1] == "details:PR1"                         # the one you were last in, to come back to

        # The keyboard in the list stays there: choosing a tab with the pointer is not asking to type in it.
        window.list.setFocus()
        QTest.mouseClick(window.docks["github"].tabWidget(), Qt.MouseButton.LeftButton)
        assert window.tab() == "github" and has_keyboard(window, window.list)
        window.show_row("PR2")
        window.show_row("PR1")
        assert window.tab() == "github" and in_front(window) == ["github"]
    finally:
        window.close()
        window.release()


@needs_qt
def test_layouts_are_remembered_from_one_run_to_the_next(qt, tmp_path):
    import PySide6QtAds as ads

    from review_docket.desktop import Layout

    first = a_shown_window(qt, tmp_path)
    first.show_row("PR1", "details")
    first.dock_manager.addDockWidget(ads.DockWidgetArea.BottomDockWidgetArea, first.docks["details"], first.docks["github"].dockAreaWidget())
    qt.processEvents()
    first.show_row("PR2")
    first.show_row("PR3", "details")
    first.toggle("details", False)                   # back to GitHub alone, never arranged: nothing to remember
    first._save_state(layout=False)                  # as it would be a moment later
    # Written down as it happens, so that it survives the window being killed.
    kept = json.loads((tmp_path / "desktop" / "window.json").read_text())
    assert list(kept["layouts"]) == ["PR1"] and kept["layouts"]["PR1"]["panels"] == ["github", "details"]
    assert kept["layouts"]["PR1"]["docking"] == first.layout_of("PR1").arrangement != ""
    first.release()

    again = a_shown_window(qt, tmp_path)
    try:
        assert list(again.layouts) == ["PR1"] and again.layouts["PR1"].panels == ("github", "details")
        again.show_row("PR1")
        qt.processEvents()
        assert on_show(again) == ["github", "details"] and under(again, "github", "details")
        assert again.panes["details:PR1"].page().requestedUrl().toString() == details("PR1")
        again.show_row("PR2")
        assert on_show(again) == ["github"]
    finally:
        again.close()
        again.release()

    # A damaged note of them is ignored, not fatal, and a panel that does not exist is left out. Widths
    # written down before the docks, and Qt's own docks' arrangement after, mean nothing to ADS; the
    # panels they went with still count.
    (tmp_path / "desktop" / "window.json").write_text(json.dumps({"layouts": {
        "PR1": {"panels": ["wiki"]}, "PR2": 7, "PR3": {"panels": ["details", "wiki"], "docking": 5},
        "PR4": {"panels": ["github"]}, "PR5": {"panels": "details"},
        "PR6": {"panels": ["github", "details"], "widths": {"github": 700, "details": 300}},
        "PR7": {"panels": ["github", "details"], "docking": "not base64 at all!"},
        "PR8": {"panels": ["github", "details"], "docking": "AAAA"},
        "PR9": {"panels": ["github", "details"], "arrangement": "AAAA/wAAAAD9AAAAAQ=="},
    }}))
    fresh = a_shown_window(qt, tmp_path)
    try:
        assert fresh.layouts == {
            "PR3": Layout(("details",)), "PR6": Layout(("github", "details")), "PR7": Layout(("github", "details")),
            "PR8": Layout(("github", "details"), "AAAA"), "PR9": Layout(("github", "details")),
        }
        fresh.show_row("PR8")                        # something ADS cannot make sense of: tabs of one place, as at first
        qt.processEvents()
        assert on_show(fresh) == ["github", "details"] and together(fresh, "github", "details")
    finally:
        fresh.close()
        fresh.release()
    (tmp_path / "desktop" / "window.json").write_text('{"layouts": ["PR1"]}')
    fresh = a_window(tmp_path)
    assert fresh.layouts == {}
    fresh.release()


@needs_qt
def test_the_tab_each_pull_request_was_left_on_before_the_panels_still_counts(qt, tmp_path):
    """Before the panels there were tabs. Details was History for a day, and Claude was Review."""
    from review_docket.desktop import Layout

    (tmp_path / "desktop").mkdir()
    (tmp_path / "desktop" / "window.json").write_text(
        '{"zoom": {"list": 1.25, "github": 1.1, "claude": 1.0, "history": 1.5},'
        ' "tabs": {"PR1": "history", "PR2": "review", "PR3": "details", "PR4": "github", "PR5": "wiki", "PR6": 7}}'
    )
    window = a_window(tmp_path)
    try:
        assert window.zoom == {"list": 1.25, "github": 1.1, "claude": 1.0, "details": 1.5}
        assert window.layouts == {"PR1": Layout(("details",)), "PR2": Layout(("claude",)), "PR3": Layout(("details",))}
        window.show_row("PR1")
        assert on_show(window) == ["details"] and window.view().zoomFactor() == pytest.approx(1.5)
        # Written down again, it is as layouts, and the tabs are gone.
        window.show_row("PR4", "details")
        kept = json.loads((tmp_path / "desktop" / "window.json").read_text())
        assert "tabs" not in kept and set(kept["layouts"]) == {"PR1", "PR2", "PR3", "PR4"}
        assert kept["layouts"]["PR4"]["panels"] == ["github", "details"]
        assert "history" not in kept["zoom"] and kept["zoom"]["details"] == 1.5
    finally:
        window.release()


@needs_qt
def test_only_so_many_layouts_are_remembered(qt, tmp_path, monkeypatch):
    from review_docket import desktop

    monkeypatch.setattr(desktop, "KEPT_LAYOUTS", 2)
    window = a_window(tmp_path, keep_open=1)
    try:
        for pr in ("PR1", "PR2", "PR3"):
            window.show_row(pr, "details")
        assert list(window.layouts) == ["PR2", "PR3"]            # the longest unseen is let go
    finally:
        window.release()


@needs_qt
def test_a_github_pane_is_only_sent_somewhere_new_by_a_link_to_one_particular_comment(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        page = window.view().page()
        # Asked for again, with or without an address, the pane stays where it was left.
        window.show_row("PR1", "github", address=github("PR1") + "?elsewhere")
        assert page.requestedUrl().toString() == github("PR1")
        # A link to one comment is followed, in that pull request's GitHub pane.
        window.show_row("PR1", "github", address=github("PR1") + "?comment=9", exact=True)
        assert window.view().page() is page
        assert page.requestedUrl().toString() == github("PR1") + "?comment=9"
        # From the details alone, such a link turns GitHub on and brings it forward, starting at the comment.
        window.show_row("PR2", "details")
        window.toggle("github", False)
        window.show_row("PR2", "github", address=github("PR2") + "?comment=3", exact=True)
        assert on_show(window) == ["github", "details"] and window.tab() == "github"
        assert window.view().page().requestedUrl().toString() == github("PR2") + "?comment=3"
    finally:
        window.release()


@needs_qt
def test_home_takes_the_github_pane_back_to_its_own_pull_request(qt, tmp_path):
    from PySide6.QtCore import QUrl

    window = a_window(tmp_path)
    try:
        assert not window.home.isEnabled()                       # nothing is open: nowhere is home
        window.show_row("PR1")
        window.show_row("PR2")
        assert window.home.isEnabled() and window.home.shortcut().toString() == "Alt+Home"
        assert not window.home.icon().pixmap(32, 32).isNull()    # a house of our own: the style's "home" is a folder
        # You follow links away from the pull request: to a commit, another pull request, a user's page.
        page = window.view().page()
        window.view().setUrl(QUrl(github("PR2") + "?somewhere=else"))
        assert page.requestedUrl().toString() == github("PR2") + "?somewhere=else"
        window.home.trigger()
        assert page.requestedUrl().toString() == github("PR2")   # its own pull request, not the last one opened
        window.show_row("PR1", "github", address=github("PR1") + "?comment=4", exact=True)
        window.home.trigger()
        assert window.view().page().requestedUrl().toString() == github("PR1")

        # With the details in front, Home is still the GitHub panel's, beside them.
        window.show_row("PR1", "details")
        assert window.home.isEnabled()
        window.panes["github:PR1"].setUrl(QUrl(github("PR1") + "?away"))
        window.go_home()
        assert window.panes["github:PR1"].page().requestedUrl().toString() == github("PR1")
        assert window.view().page().requestedUrl().toString() == details("PR1")
        # A page that is no pull request's has no home to go to.
        window.show_other("https://example.invalid/docs")
        assert not window.home.isEnabled() and window.reload.isEnabled()
        window.go_home()
        assert window.view().page().requestedUrl().toString() == "https://example.invalid/docs"
    finally:
        window.release()


@needs_qt
def test_only_so_many_pull_requests_keep_their_panes_and_the_longest_unseen_goes_first(qt, tmp_path):
    window = a_window(tmp_path, keep_open=2)
    try:
        window.show_row("PR1", "details")           # two panes, but one pull request
        window.show_row("PR2")
        assert list(window.panes) == ["github:PR1", "details:PR1", "github:PR2"]
        window.show_row("PR1")                      # looked at again, so PR2 is now the longest unseen
        window.show_row("PR3")
        assert list(window.panes) == ["github:PR1", "details:PR1", "github:PR3"]
        assert window.stacks["github"].count() == 3 and window.stacks["details"].count() == 1   # and the welcome page
        assert window.row == "PR3"
        # A pull request's panes go together: none of the first is left behind.
        window.show_row("PR4")
        assert list(window.panes) == ["github:PR3", "github:PR4"]
        # What it was left with is not forgotten with its panes.
        window.show_row("PR1")
        assert on_show(window) == ["github", "details"]
    finally:
        window.release()


@needs_qt
def test_twenty_pull_requests_keep_their_panes_unless_the_configuration_says_otherwise(qt, tmp_path):
    from review_docket.desktop import KEEP_OPEN

    assert KEEP_OPEN == 20 and parse_config({}, base_dir=tmp_path).desktop.keep_open == 20


@needs_qt
def test_closing_a_pull_request_closes_its_panes_and_falls_back_to_the_one_shown_before(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        window.show_row("PR2", "details")
        window.show_row("PR3")
        window.close_row()
        assert window.row == "PR2" and on_show(window) == ["github", "details"] and window.tab() == "details"
        assert list(window.panes) == ["github:PR1", "github:PR2", "details:PR2"]
        window.close_row()                            # both of its panes go
        assert (window.row, window.tab()) == ("PR1", "github") and list(window.panes) == ["github:PR1"]
        assert switched_on(window) == ["github"]
        window.close_row()
        assert window.current is None and window.row is None and window.view() is window.welcome
        assert switched_on(window) == [] and switchable(window) == [] and on_show(window) == ["github"]
        assert not window.close_action.isEnabled() and window.address.text() == ""
        window.close_row()                            # nothing left to close; harmless
    finally:
        window.release()


@needs_qt
def test_the_list_asks_for_a_pull_request_without_leaving_its_page(qt, tmp_path):
    from PySide6.QtCore import QUrl
    from PySide6.QtWebEngineCore import QWebEnginePage

    window = a_window(tmp_path)
    try:
        page = window.list.page()
        clicked = QWebEnginePage.NavigationType.NavigationTypeLinkClicked
        ask = asking(page)

        # The page script "goes" to /shell/row; the window answers and refuses the navigation.
        assert ask("row", id="PR1", tab="", session="") is False
        assert (window.row, window.tab()) == ("PR1", "github")
        assert window.view().page().requestedUrl().toString() == github("PR1")
        assert ask("row", id="PR1", tab="details", session="") is False
        assert ask("row", id="PR2", tab="", session="") is False
        assert ask("row", id="PR1", tab="", session="") is False                    # its title again: as it was left
        assert on_show(window) == ["github", "details"] and window.tab() == "details"
        assert ask("row", id="PR1", tab="github", github=github("PR1") + "?comment=1", exact="1") is False
        assert window.tab() == "github"
        assert window.view().page().requestedUrl().toString() == github("PR1") + "?comment=1"
        assert list(window.panes) == ["github:PR2", "details:PR1", "github:PR1"]

        # It will not be talked into showing anything but GitHub: the pull request's own page is shown instead.
        assert ask("row", id="PR9", tab="github", github="https://evil.example/phish", exact="1") is False
        assert window.view().page().requestedUrl().toString() == github("PR9")
        # Asked for nothing in particular, or for a panel there is no such thing as, it does nothing rash.
        assert ask("row") is False and ask("tabs") is False and ask("nonsense", id="PR1") is False
        assert ask("row", id="PR1", tab="wiki") is False
        assert window.row == "PR1" and on_show(window) == ["github", "details"]

        # Ordinary pages of the app load in the list as usual, and so do things inside its pages.
        assert page.acceptNavigationRequest(QUrl(BASE + "/?q=cache"), clicked, True) is True
        assert page.acceptNavigationRequest(QUrl("https://example.invalid/frame"), clicked, False) is True
        # A plain link elsewhere, or a request for a new window, goes to a pane that belongs to no pull request.
        elsewhere = QUrl("https://example.invalid/somewhere")
        assert page.acceptNavigationRequest(elsewhere, clicked, True) is False
        assert window.current == "(other)" and window.row is None and window.view().page().requestedUrl() == elsewhere
        assert on_show(window) == ["github"] and switched_on(window) == [] and not window.bar.isHidden()
        assert page.createWindow(QWebEnginePage.WebWindowType.WebBrowserTab) is window.panes["(other)"].page()
        # Links in a GitHub pane that ask for a new browser tab stay in it.
        gh = window.panes["github:PR1"].page()
        assert gh.createWindow(QWebEnginePage.WebWindowType.WebBrowserTab) is gh
        # Ctrl+W on the odd page closes it alone, and the pull request shown before it comes back.
        window.close_row()
        assert window.row == "PR1" and on_show(window) == ["github", "details"] and "(other)" not in window.panes
    finally:
        window.release()


@needs_qt
def test_the_list_is_told_what_is_on_show_and_what_is_kept_behind_it(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        said = []
        window.list.page().runJavaScript = lambda script, *more: said.append(script)

        def last() -> dict:
            script = said[-1]
            assert script.startswith("window.reviewDocketPanes && window.reviewDocketPanes(")
            return json.loads(script.split("window.reviewDocketPanes(", 1)[1][:-1])

        window.show_row("PR1")
        assert last() == {"row": "PR1", "tab": "github", "panels": ["github"], "rows": ["PR1"], "terminals": [], "review": None}
        window.learn("PR2", SESSION)
        window.show_row("PR2", "claude")
        assert last() == {
            "row": "PR2", "tab": "claude", "panels": ["github", "claude"], "rows": ["PR1", "PR2"],
            "terminals": [SESSION], "review": SESSION,
        }
        window.show_row("PR2", "details")
        assert last()["tab"] == "details" and last()["panels"] == ["github", "claude", "details"]
        window.toggle("claude", False)
        assert last()["panels"] == ["github", "details"] and last()["terminals"] == [SESSION]     # put away, still running
        window.show_other("https://example.invalid/docs")
        assert (last()["row"], last()["tab"], last()["panels"], last()["rows"]) == (None, None, [], ["PR1", "PR2"])
        window.close_row()
        window.close_row()
        window.close_row()
        assert last() == {"row": None, "tab": None, "panels": [], "rows": [], "terminals": [], "review": None}
    finally:
        window.release()


@needs_qt
def test_the_page_is_marked_as_inside_the_window_before_anything_is_drawn():
    """What the window does not want shown, such as the row's link to GitHub, must never flash up."""
    from review_docket.desktop import IN_DESKTOP

    assert "window.reviewDocketDesktop = true;" in IN_DESKTOP
    assert 'document.documentElement.classList.add("in-desktop")' in IN_DESKTOP
    assert "new MutationObserver(" in IN_DESKTOP and ".observe(document, { childList: true })" in IN_DESKTOP


@needs_qt
def test_the_window_layout_is_remembered_between_runs(qt, tmp_path):
    first = a_window(tmp_path)
    first.resize(700, 500)                      # within the small screen that Qt pretends to have here
    first.splitter.setSizes([250, 450])
    first.show()
    qt.processEvents()
    kept_sizes = first.splitter.sizes()
    first.close()
    first.release()
    kept = json.loads((tmp_path / "desktop" / "window.json").read_text())
    assert kept["splitter"] == kept_sizes and kept["geometry"] and kept["list"] is True

    again = a_window(tmp_path)
    try:
        again.show()
        qt.processEvents()
        assert again.splitter.sizes() == kept_sizes
        assert (again.width(), again.height()) == (700, 500)
    finally:
        again.close()
        again.release()

    # A damaged file is ignored, not fatal.
    (tmp_path / "desktop" / "window.json").write_text("{not json")
    fresh = a_window(tmp_path)
    assert fresh.splitter.count() == 2
    fresh.release()


@needs_qt
def test_the_list_can_be_put_away_and_brought_back_and_the_window_remembers_which(qt, tmp_path):
    first = a_window(tmp_path)
    first.resize(700, 500)
    first.splitter.setSizes([250, 450])
    first.show()
    qt.processEvents()
    kept_sizes = first.splitter.sizes()
    first.show_row("PR1")
    first.list.setFocus()
    first.list_toggle.click()                   # the switch, as with the pointer
    qt.processEvents()
    assert first.list.isHidden() and not first.list_toggle.isChecked()
    assert has_keyboard(first, first.view())    # not left in what was put away
    assert json.loads((tmp_path / "desktop" / "window.json").read_text())["list"] is False
    first.close()                               # the divider's place is the one from before the list went
    first.release()
    assert json.loads((tmp_path / "desktop" / "window.json").read_text())["splitter"] == kept_sizes

    again = a_window(tmp_path)
    try:
        again.show()
        qt.processEvents()
        assert again.list.isHidden() and not again.list_toggle.isChecked()
        again.toggle_list(True)
        qt.processEvents()
        assert not again.list.isHidden() and again.list_toggle.isChecked() and again.splitter.sizes() == kept_sizes
    finally:
        again.close()
        again.release()


@needs_qt
def test_the_lists_button_is_a_sidebar_toggle_that_says_what_it_will_do_and_f9_works_it(qt, tmp_path):
    window = a_shown_window(qt, tmp_path)
    try:
        button = window.list_toggle
        assert button.text() == "" and not button.icon().pixmap(18, 18).isNull()        # a picture, not a word
        assert button.isCheckable() and button.isChecked() and button.accessibleName() == "List"
        assert button not in window.toggles.values()                                    # not one of the panels' switches
        assert button.toolTip() == "Hide the list (F9)"
        assert window.list_key.key().toString() == "F9"
        window.list_key.activated.emit()                                               # the key, pressed
        qt.processEvents()
        assert window.list.isHidden() and not button.isChecked() and button.toolTip() == "Show the list (F9)"
        window.list_key.activated.emit()
        qt.processEvents()
        assert not window.list.isHidden() and button.isChecked() and button.toolTip() == "Hide the list (F9)"
    finally:
        window.close()
        window.release()


@needs_qt
def test_the_strips_keys_are_not_taken_from_a_terminal_or_the_details(qt, tmp_path):
    """In a terminal every key is Claude Code's. The details have nothing to go back to; Ctrl+W still closes."""
    window = a_window(tmp_path)
    try:
        window.show()
        window.activateWindow()
        window.learn("PR1", SESSION)
        window.show_row("PR1", "details")
        window.show_row("PR1", "claude")            # all three tabs of one place, the keyboard in the terminal
        qt.processEvents()
        assert has_keyboard(window, window.panes[CLAUDE])
        keys = (window.back, window.forward, window.reload, window.home, window.close_action)
        assert all(action.shortcut().isEmpty() for action in keys)
        assert all(action.isEnabled() for action in (window.reload, window.home, window.close_action))   # the buttons still work

        window.show_row("PR1", "details")            # in front of the terminal, which lets the keyboard go to it
        qt.processEvents()
        assert has_keyboard(window, window.panes["details:PR1"])
        assert [action.shortcut().toString() for action in keys] == ["", "", "", "", "Ctrl+W"]
        window.list.setFocus()
        qt.processEvents()
        assert [action.shortcut().toString() for action in keys] == ["Alt+Left", "Alt+Right", "F5", "Alt+Home", "Ctrl+W"]
    finally:
        window.close()
        window.release()


# -------------------------------------------------------------------- zoom


@needs_qt
def test_each_side_is_zoomed_on_its_own_and_in_the_steps_a_browser_uses(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        assert window.zoom == ALL_ZOOMS_AT_REST
        window.step_zoom(1, "list")
        window.step_zoom(1, "list")
        assert window.zoom == {**ALL_ZOOMS_AT_REST, "list": 1.25}          # two sizes up, as from 100% to 125%
        assert window.list.zoomFactor() == pytest.approx(1.25)
        assert window.welcome.zoomFactor() == pytest.approx(1.0)           # the other side is left alone

        window.step_zoom(-1, "list")
        assert window.zoom["list"] == 1.1
        window.step_zoom(0, "list")
        assert window.zoom["list"] == 1.0 and window.list.zoomFactor() == pytest.approx(1.0)

        # It stops at the ends of the scale.
        for _ in range(30):
            window.step_zoom(1, "list")
        assert window.zoom["list"] == 5.0
        for _ in range(30):
            window.step_zoom(-1, "list")
        assert window.zoom["list"] == 0.25
    finally:
        window.release()


@needs_qt
def test_every_github_pane_shares_one_zoom_including_ones_opened_later(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        first = window.view()
        window.step_zoom(1, "github")
        window.step_zoom(1, "github")
        assert first.zoomFactor() == pytest.approx(1.25)
        assert window.welcome.zoomFactor() == pytest.approx(1.25)
        assert window.list.zoomFactor() == pytest.approx(1.0)

        window.show_row("PR2")                                              # a pane that did not exist when you zoomed
        assert window.view().zoomFactor() == pytest.approx(1.25)
        window.show_row("PR2", "details")                                   # another kind of page: its own zoom
        assert window.view().zoomFactor() == pytest.approx(1.0)
        window.show_row("PR2", "github")

        # Zooming with Ctrl and the wheel is noticed too, and the hidden panes follow.
        window.view().setZoomFactor(1.35)
        qt.processEvents()
        window._noticed_zoom(window.view(), "github", 1.35)
        assert window.zoom["github"] == 1.35 and first.zoomFactor() == pytest.approx(1.35)
    finally:
        window.release()


@needs_qt
def test_zoom_is_remembered_from_one_run_to_the_next(qt, tmp_path):
    first = a_window(tmp_path)
    first.resize(700, 500)
    first.splitter.setSizes([250, 450])
    first.show()
    qt.processEvents()
    first.close()                                   # the window's size is written down as it closes
    first.release()
    layout = json.loads((tmp_path / "desktop" / "window.json").read_text())
    assert layout["zoom"] == ALL_ZOOMS_AT_REST

    second = a_window(tmp_path)
    second.step_zoom(1, "list")
    second.step_zoom(1, "list")
    second.step_zoom(1, "github")
    # Written down at once, not at closing time, and without disturbing the layout saved before.
    kept = json.loads((tmp_path / "desktop" / "window.json").read_text())
    assert kept["zoom"] == {**ALL_ZOOMS_AT_REST, "list": 1.25, "github": 1.1}
    assert (kept["geometry"], kept["splitter"]) == (layout["geometry"], layout["splitter"])
    second.release()                                # as if it had been killed: no closing, no farewell

    third = a_window(tmp_path)
    try:
        assert third.zoom == {**ALL_ZOOMS_AT_REST, "list": 1.25, "github": 1.1}
        assert third.list.zoomFactor() == pytest.approx(1.25)
        third.show_row("PR1")
        assert third.view().zoomFactor() == pytest.approx(1.1)
    finally:
        third.release()


@needs_qt
def test_details_have_a_zoom_of_their_own_that_starts_at_the_lists(qt, tmp_path):
    """Both are this app's own pages. Whoever reads the list two sizes up wants the details so too."""
    (tmp_path / "desktop").mkdir()
    (tmp_path / "desktop" / "window.json").write_text('{"zoom": {"list": 1.25, "github": 1.1, "claude": 1.0}}')
    window = a_window(tmp_path)                     # as saved before the details had a zoom to save
    assert window.zoom == {"list": 1.25, "github": 1.1, "claude": 1.0, "details": 1.25}
    window.show_row("PR1", "details")
    assert window.view().zoomFactor() == pytest.approx(1.25)
    assert window.zoom_side() == "details"          # with nothing clicked yet, the zoom keys act on the panel in front
    window.step_zoom(1)
    assert window.zoom["details"] == 1.5 and window.zoom["list"] == 1.25
    assert window.list.zoomFactor() == pytest.approx(1.25)
    window.release()

    again = a_window(tmp_path)                      # once it has been chosen, it is its own
    try:
        assert again.zoom["details"] == 1.5
    finally:
        again.release()


@needs_qt
def test_the_zoom_keys_act_on_the_panel_you_are_in(qt, tmp_path):
    import PySide6QtAds as ads

    window = a_window(tmp_path)
    try:
        window.show()
        window.activateWindow()
        window.show_row("PR1", "details")
        window.dock_manager.addDockWidget(ads.DockWidgetArea.RightDockWidgetArea, window.docks["details"], window.docks["github"].dockAreaWidget())
        window.panes["github:PR1"].setFocus()       # clicked in GitHub, beside the details in front
        qt.processEvents()
        assert window.zoom_side() == "github"
        window.list.setFocus()
        qt.processEvents()
        assert window.zoom_side() == "list"
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_zoom_the_window_set_itself_or_a_page_still_loading_is_not_taken_for_a_choice(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.step_zoom(1, "github")
        window._zooming = True
        window._noticed_zoom(window.welcome, "github", 3.0)
        window._zooming = False
        assert window.zoom["github"] == 1.1
        # A view that comes up at another size as its page loads is put back afterwards.
        window._zooming = True                      # stands in for "this change was not yours"
        window.welcome.setZoomFactor(1.0)
        qt.processEvents()
        window._zooming = False
        assert window.zoom["github"] == 1.1
        window._apply_zoom(window.welcome, "github")
        assert window.welcome.zoomFactor() == pytest.approx(1.1)
    finally:
        window.release()


@needs_qt
@pytest.mark.parametrize("kept", ['{"zoom": {"list": 99, "github": "big"}}', '{"zoom": 3}', '{"zoom": {"list": true}}', "[1, 2]", "{not json"])
def test_a_damaged_zoom_setting_falls_back_to_the_pages_own_size(qt, tmp_path, kept):
    (tmp_path / "desktop").mkdir()
    (tmp_path / "desktop" / "window.json").write_text(kept)
    window = a_window(tmp_path)
    try:
        assert window.zoom == ALL_ZOOMS_AT_REST
    finally:
        window.release()


@needs_qt
def test_a_self_check_leaves_no_zoom_layouts_or_window_size_behind(qt, tmp_path):
    window = a_window(tmp_path)
    window.remember = False
    window.step_zoom(1, "list")
    window.show_row("PR1", "details")
    window.toggle_list(False)
    window.show()
    qt.processEvents()
    window.close()
    window.release()
    assert not (tmp_path / "desktop" / "window.json").exists()


@needs_qt
def test_the_zoom_keys_act_on_the_github_side_unless_the_list_has_the_focus(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        assert window.zoom_side() == "github"
        window.step_zoom(1)
        assert window.zoom == {**ALL_ZOOMS_AT_REST, "github": 1.1}
    finally:
        window.release()


# --------------------------------------------------- one window, and its look


def test_only_one_window_may_hold_the_browser_profile(tmp_path, fake_window, monkeypatch, capsys):
    config = parse_config({}, base_dir=tmp_path)
    first = cli.hold_window_lock(config)
    assert first not in (None, False)
    assert cli.hold_window_lock(config) is False

    # A second launch says so and leaves the first alone.
    monkeypatch.setattr(cli, "serve_in_background", lambda *args: pytest.fail("it must not start anything"))
    assert cli.run_app(config, port=free_port(), background_sync=False) == 1
    assert fake_window == [] and "already open" in capsys.readouterr().err

    first.close()                                   # the first window has gone
    again = cli.hold_window_lock(config)
    assert again not in (None, False)
    again.close()


@needs_qt
def test_an_empty_view_is_the_colour_its_page_will_be_not_white(qt, tmp_path, monkeypatch):
    from review_docket import desktop

    monkeypatch.setattr(desktop, "_is_dark", lambda: True)
    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        assert window.view().page().backgroundColor().name() == "#0d1117"      # GitHub's dark background
        assert window.welcome.page().backgroundColor().name() == "#0d1117"
        assert window.list.page().backgroundColor().name() == "#1a1f26"        # this app's own dark background
        window.show_row("PR1", "details")
        assert window.view().page().backgroundColor().name() == "#1a1f26"      # the details are this app's page too

        # The desktop goes light while the window is open: every view follows, old and new.
        monkeypatch.setattr(desktop, "_is_dark", lambda: False)
        window._tint_all()
        assert window.view().page().backgroundColor().name() == "#eef1f5"
        assert window.panes["github:PR1"].page().backgroundColor().name() == "#ffffff"
        assert window.list.page().backgroundColor().name() == "#eef1f5"
        window.show_row("PR2")
        assert window.view().page().backgroundColor().name() == "#ffffff"
    finally:
        window.release()


@needs_qt
def test_the_loading_line_follows_the_github_panel(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        assert window.progress.value() == 0 and not window.progress.isTextVisible()
        window.show_row("PR1")
        first = window.view()
        window._loading(first, 40)
        assert window.progress.value() == 40

        window.show_row("PR2")
        second = window.view()
        window._loading(second, 100)                # this one has finished
        assert window.progress.value() == 0         # a full line is no line: it rests empty
        window._loading(first, 75)                  # the hidden one loads on, unseen
        assert window.progress.value() == 0
        window.show_row("PR2", "details")
        window._loading(window.view(), 50)          # the details are not the GitHub panel's
        assert window.progress.value() == 0

        window.show_row("PR1")                      # back to it: the line shows where it has got to
        assert window.progress.value() == 75
        window.close_row()
        window.close_row()
        assert window.current is None and window.progress.value() == 0
    finally:
        window.release()


@needs_qt
def test_the_window_icon_has_a_drawing_of_its_own_for_each_small_size(qt):
    from PySide6.QtGui import QIcon, QImage

    from review_docket.desktop import app_icon
    from review_docket.launcher import ICONS, small_icons

    def pixels(image: QImage) -> bytes:
        converted = image.convertToFormat(QImage.Format.Format_RGBA8888)    # kept, so its memory lasts while it is read
        return bytes(converted.constBits())

    def differ(a: QImage, b: QImage) -> int:
        assert a.size() == b.size()
        return max(abs(x - y) for x, y in zip(pixels(a), pixels(b)))

    icon, svg = app_icon(), QIcon(str(ICONS / "review-docket.svg"))
    assert sorted(small_icons()) == [16, 22, 24, 32, 48]
    for size, png in small_icons().items():
        drawn = icon.pixmap(size, size).toImage()
        assert differ(drawn, QImage(str(png))) <= 1, size                # the small drawing, give or take rounding
        assert differ(drawn, svg.pixmap(size, size).toImage()) > 1, size  # not the full one shrunk
    # Larger than that, the full drawing at the size asked for.
    assert not icon.pixmap(256, 256).isNull()
    assert differ(icon.pixmap(256, 256).toImage(), svg.pixmap(256, 256).toImage()) <= 1


# ---------------------------------------------- a Claude review's terminal

SESSION = "0a1b2c3d-1111-2222-3333-444455556666"
NEWER = "9f8e7d6c-aaaa-bbbb-cccc-ddddeeeeffff"
TERMINAL = f"{BASE}/session/{SESSION}/terminal"
CLAUDE = f"claude:{SESSION}"


@needs_qt
def test_a_claude_panel_with_no_review_offers_to_start_one_and_gives_way_to_the_review(qt, tmp_path):
    from review_docket.desktop import START, AppPage

    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        assert "claude" in switchable(window)
        # Asked for with no review, it shows this app's page that offers to start one or connect a session.
        window.show_row("PR1", "claude")
        offer = window.view()
        assert on_show(window) == ["github", "claude"] and window.tab() == "claude" and window.current == f"{START}PR1"
        assert isinstance(offer.page(), AppPage) and offer.page().requestedUrl().toString() == f"{BASE}/pr/PR1/claude"
        assert window.side() == "details" and window.stacks["claude"].currentWidget() is offer    # an app page, in Claude's place
        assert window.layout_of("PR1").panels == ("github", "claude")

        # The list sees the row gain a review, and says so. The terminal takes the offer's place.
        window.learn("PR1", SESSION)
        assert window.current == CLAUDE and f"{START}PR1" not in window.panes and window.view() is not offer
        assert window.view().page().requestedUrl().toString() == f"{BASE}/session/{SESSION}/terminal"
        window.learn("PR1", SESSION)                 # said again: nothing changes
        window.learn("PR2", "not-a-session")         # nonsense is no review
        assert "PR2" not in window.review
        # Another pull request's reviews are its own.
        window.show_row("PR2", "claude")
        assert window.current == f"{START}PR2"
    finally:
        window.release()


@needs_qt
def test_a_review_started_or_a_session_connected_in_the_claude_panel_is_shown_there(qt, tmp_path):
    from review_docket.desktop import START

    window = a_window(tmp_path)
    try:
        window.show()
        window.activateWindow()
        window.show_row("PR1", "details")
        window.show_row("PR1", "claude")
        offer = window.view()
        offer.setFocus()
        qt.processEvents()
        told = []
        window.list.page().runJavaScript = lambda script, *rest: told.append(script)
        # The page started a review, or connected a session, and asks for it to be shown in its place.
        assert not asking(offer.page(), qt)("row", id="PR1", tab="claude", session=SESSION)
        assert window.current == CLAUDE and window.review["PR1"] == SESSION and f"{START}PR1" not in window.panes
        assert has_keyboard(window, window.view())                          # the keyboard went with it
        assert any("reviewDocketChanged" in script for script in told)       # and the list hears of it
        assert on_show(window) == ["github", "claude", "details"]
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_claude_panel_is_a_terminal_beside_github(qt, tmp_path):
    from review_docket.desktop import AppPage, GitHubPage

    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        window.learn("PR1", SESSION)
        gh = window.view()

        window.show_row("PR1", "claude")
        view = window.view()
        assert (window.row, window.tab(), window.current, window.side()) == ("PR1", "claude", CLAUDE, "claude")
        assert isinstance(view.page(), AppPage) and view.page().requestedUrl().toString() == TERMINAL
        # Beside GitHub, which keeps its pane and its strip.
        assert on_show(window) == switched_on(window) == ["github", "claude"]
        assert isinstance(window.github_view().page(), GitHubPage) and window.github_view() is gh
        assert not window.bar.isHidden() and window.close_action.isEnabled()
        # The page is told it is in this window, and may copy and paste.
        assert [script.name() for script in view.page().scripts().toList()] == ["review-docket-desktop"]
        settings = view.page().settings()
        assert settings.testAttribute(settings.WebAttribute.JavascriptCanAccessClipboard)
        assert settings.testAttribute(settings.WebAttribute.JavascriptCanPaste)
        # The details may write to the clipboard, but have no business reading it.
        window.show_row("PR1", "details")
        settings = window.view().page().settings()
        assert not settings.testAttribute(settings.WebAttribute.JavascriptCanPaste)

        # Turned off and on again: the very same terminal, not a new one.
        window.toggle("claude", False)
        assert on_show(window) == ["github", "details"] and CLAUDE in window.panes
        window.toggle("claude", True)
        assert window.view() is view
        # Left with its review on show, a pull request comes back with it on show, in front.
        window.show_row("PR2")
        window.show_row("PR1")
        assert on_show(window) == ["github", "claude", "details"] and window.tab() == "claude" and window.view() is view
    finally:
        window.release()


@needs_qt
def test_a_review_whose_terminal_is_open_is_left_where_it_is_whatever_the_row_now_shows(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.learn("PR1", SESSION)
        window.show_row("PR1", "claude")
        mine = window.view()
        # A second review is started and takes the first one's place on the row. While its first pass
        # runs the row has no review to open at all; then it has the newer one.
        window.learn("PR1", "")
        window.learn("PR1", NEWER)
        assert window.review["PR1"] == SESSION and window.view() is mine and "claude" in switched_on(window)

        # The details list both. Asked for by name, the newer one is what the Claude panel shows.
        ask = asking(window.list.page())
        ask("row", id="PR1", tab="claude", session=NEWER)
        assert window.review["PR1"] == NEWER and window.current == f"claude:{NEWER}" and window.view() is not mine
        assert CLAUDE in window.panes                 # the older one's terminal is still there to go back to
        ask("row", id="PR1", tab="claude", session=SESSION)
        assert window.view() is mine

        # Once its terminal is closed, the row's own review is the one to show again.
        window.close_pane(CLAUDE)
        window.learn("PR1", NEWER)
        assert window.review["PR1"] == NEWER
    finally:
        window.release()


@needs_qt
def test_a_pull_request_left_with_a_review_it_no_longer_has_comes_back_offering_to_start_one(qt, tmp_path):
    from review_docket.desktop import START

    first = a_window(tmp_path)
    first.learn("PR1", SESSION)
    first.show_row("PR1", "claude")
    first.toggle("github", False)
    assert json.loads((tmp_path / "desktop" / "window.json").read_text())["layouts"]["PR1"]["panels"] == ["claude"]
    first.release()

    again = a_window(tmp_path)
    try:
        # The list says which review the row has as it asks for the row. This time, none.
        ask = asking(again.list.page())
        ask("row", id="PR1", tab="", session="")
        assert (again.row, again.tab(), again.current) == ("PR1", "claude", f"{START}PR1") and on_show(again) == ["claude"]
        again.close_row()
        # And had the review still been there, the row would have come back with it.
        ask("row", id="PR1", tab="", session=SESSION)
        assert (again.row, again.tab(), again.current) == ("PR1", "claude", CLAUDE) and on_show(again) == ["claude"]
    finally:
        again.release()


@needs_qt
def test_the_strip_says_where_the_pull_request_stands_as_the_server_says_it(qt, tmp_path, listening):
    from review_docket.desktop import START, DocketWindow

    standing = {
        "tracked": True, "lane": "your_turn", "lane_title": "Your turn",
        "reason": "You started a review 4 days ago and have not submitted it.",
        "times": "4d | 3d", "said": "Waiting on you for 4 days, last updated 3 days ago", "review": "",
    }
    port = listening(standing)
    window = DocketWindow(f"http://127.0.0.1:{port}", tmp_path)

    def on_screen(label) -> str:
        """What a label shows, cut short or not."""
        return super(type(label), label).text()

    try:
        window.resize(1600, 900)
        window.show()
        assert window.reason.text() == window.times.text() == ""                   # nothing on show
        window.show_row("PR1", "claude")
        assert wait_for(lambda: window.reason.text() == standing["reason"])
        # Why it is where it is, in bold, then for how long in words. Not its lane, nor the lane's marker.
        assert window.reason.font().bold() and not window.times.font().bold()
        assert window.times.text() == "Waiting on you for 4 days, last updated 3 days ago"
        assert wait_for(lambda: on_screen(window.times) == window.times.text())        # once the strip is laid out: whole
        strip = window.reason.parentWidget()
        assert not any("Your turn" in label.text() for label in strip.findChildren(type(window.reason).__mro__[1]))
        assert window.current == f"{START}PR1"                    # the server knows no review either

        # Squeezed, the reason is cut short first, and is whole for the pointer; the times stay whole.
        window.splitter.setSizes([1600 - 700, 700])
        qt.processEvents()
        assert on_screen(window.reason).endswith("…") and window.reason.toolTip() == standing["reason"]
        assert on_screen(window.times) == standing["said"] and window.times.toolTip() == ""
        # Squeezed further, the times are cut short too, rather than pushing the menu out of sight.
        window.splitter.setSizes([1600 - 300, 300])
        qt.processEvents()
        assert on_screen(window.times).endswith("…") and window.times.toolTip() == standing["said"]
        assert window.panels_button.geometry().right() <= window.panels_button.parentWidget().width()

        # Going to another pull request clears the strip until the server answers for it, and nothing at all
        # with nothing on show. Damaged or missing words say nothing rather than something wrong.
        window.close_row()
        assert window.reason.text() == window.times.text() == "" and window.status is None
        window._show_status({"reason": ["x"], "said": 7})
        assert window.reason.text() == window.times.text() == ""
    finally:
        window.close()
        window.release()


@needs_qt
def test_the_server_saying_a_pull_request_has_a_review_brings_its_terminal_even_with_the_list_put_away(qt, tmp_path, listening):
    from review_docket.desktop import DocketWindow

    port = listening({"tracked": True, "lane": "their_turn", "lane_title": "Their turn", "reason": "Waiting on the author.",
                      "times": "2h", "said": "Waiting on someone else for 2 hours", "review": SESSION})
    window = DocketWindow(f"http://127.0.0.1:{port}", tmp_path)
    try:
        window.toggle_list(False)
        window.show_row("PR1", "claude")
        assert wait_for(lambda: window.current == CLAUDE)
        assert window.reason.text() == "Waiting on the author." and window.review["PR1"] == SESSION
    finally:
        window.release()


@needs_qt
def test_the_panels_menu_turns_panels_on_and_off_and_the_list_button_stays_beside_it(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        # No row of switches: a menu under a picture, between the list's own button and the words of the strip.
        strip = window.panels_button.parentWidget().layout()
        order = [strip.itemAt(index).widget() for index in range(strip.count()) if strip.itemAt(index).widget()]
        at = order.index
        assert at(window.list_toggle) + 1 == at(window.panels_button) < at(window.reason) < at(window.times)
        assert window.panels_button.text() == "" and not window.panels_button.icon().isNull()
        assert window.panels_button.accessibleName() == "Panels" and "Panels" in window.panels_button.toolTip()
        assert window.panels_button.menu() is window.panels_menu
        assert [action.text() for action in window.panels_menu.actions()] == ["GitHub", "Claude", "Details"]
        assert list(window.toggles.values()) == window.panels_menu.actions()
        assert not window.panels_button.isEnabled()                          # nothing on show to switch
        assert window.list_toggle.parentWidget() is window.panels_button.parentWidget()
        window.show_row("PR1")
        assert window.panels_button.isEnabled()
        window.toggles["details"].trigger()                                  # chosen from the menu
        assert on_show(window) == switched_on(window) == ["github", "details"] and window.tab() == "details"
        window.toggles["github"].trigger()
        assert on_show(window) == ["details"] and not window.toggles["details"].isEnabled()
    finally:
        window.release()


@needs_qt
def test_a_page_beside_the_list_stays_put_and_asks_the_window_for_what_it_wants(qt, tmp_path):
    from PySide6.QtCore import QUrl
    from PySide6.QtWebEngineCore import QWebEnginePage

    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        window.learn("PR1", SESSION)
        window.show_row("PR1", "claude")
        page = window.view().page()
        clicked = QWebEnginePage.NavigationType.NavigationTypeLinkClicked
        ask = asking(page, qt)

        assert page.acceptNavigationRequest(QUrl(TERMINAL), clicked, True) is True                 # a reload
        assert page.acceptNavigationRequest(QUrl(BASE + "/"), clicked, True) is False              # it is not a browser
        assert page.acceptNavigationRequest(QUrl(TERMINAL + "/socket"), clicked, True) is False
        # A link Claude printed goes to the pane for odds and ends, and the terminal is left as it was.
        assert page.acceptNavigationRequest(QUrl("https://example.invalid/docs"), clicked, True) is False
        assert window.current == "(other)" and CLAUDE in window.panes

        # The page's own link to the pull request: its GitHub panel is brought forward, as the list would.
        assert ask("row", id="PR1", tab="github") is False
        assert (window.row, window.tab()) == ("PR1", "github") and on_show(window) == ["github", "claude"]

        # Its session has been ended: the terminal goes, once the page's request has been answered, and
        # its panel with it. The pull request stays on show, and the review is still there to be resumed.
        assert page.acceptNavigationRequest(QUrl(BASE + "/shell/close"), clicked, True) is False
        assert CLAUDE in window.panes
        qt.processEvents()
        assert CLAUDE not in window.panes and window.row == "PR1" and on_show(window) == ["github"]
        assert "claude" in switchable(window) and not window.bar.isHidden()

        # The details are held to their own page the same way, and their links ask the window.
        window.show_row("PR1", "details")
        page = window.view().page()
        ask = asking(page, qt)
        assert page.acceptNavigationRequest(QUrl(details("PR1")), clicked, True) is True
        assert page.acceptNavigationRequest(QUrl(details("PR2")), clicked, True) is False
        assert ask("row", id="PR2", tab="details") is False                                       # the next in its stack
        assert (window.row, window.tab()) == ("PR2", "details")
        window.show_row("PR1", "details")
        assert ask("row", id="PR1", tab="claude", session=SESSION) is False                       # "Open in terminal"
        assert (window.row, window.tab()) == ("PR1", "claude") and on_show(window) == ["github", "claude", "details"]
    finally:
        window.release()


@needs_qt
def test_an_ended_terminal_turns_its_panel_off_and_leaves_github_or_the_details(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.learn("PR1", SESSION)
        window.show_row("PR1", "claude")
        window.toggle("github", False)                # the terminal alone: nothing else of it on show
        window.close_pane(CLAUDE)
        assert window.row == "PR1" and on_show(window) == ["github"]   # its GitHub pane was open: that
        # It is what the pull request is now left with, so going back to it does not start the terminal again.
        window.show_row("PR2")
        window.show_row("PR1")
        assert on_show(window) == ["github"] and CLAUDE not in window.panes

        # With no GitHub pane to fall back on, the details.
        window.learn("PR3", NEWER)
        window.show_row("PR3", "claude")
        window.toggle("github", False)
        window.close_row()
        window.show_row("PR3")
        assert on_show(window) == ["claude"]
        window.close_pane(f"claude:{NEWER}")
        assert window.row == "PR3" and on_show(window) == ["details"]

        # A terminal that is not on show closes without anything on show moving.
        window.show_row("PR1", "claude")
        window.show_row("PR2")
        window.close_pane(CLAUDE)
        assert (window.row, window.tab()) == ("PR2", "github") and CLAUDE not in window.panes
        assert "claude" not in window.layout_of("PR1").panels
        window.close_pane("no-such-pane")            # harmless
    finally:
        window.release()


@needs_qt
def test_a_change_made_on_one_page_is_passed_on_to_the_others(qt, tmp_path):
    """The list and a pull request's details are separate pages here. A pin on one must show on the other."""
    window = a_window(tmp_path)
    try:
        window.show_row("PR1", "details")
        window.show_row("PR2", "details")
        window.show_row("PR2", "github")
        heard = []
        for name, page in (("list", window.list.page()), ("PR1", window.panes["details:PR1"].page()),
                           ("PR2", window.panes["details:PR2"].page()), ("github", window.view().page())):
            page.runJavaScript = lambda script, *more, name=name: heard.append((name, script))

        asking(window.panes["details:PR1"].page(), qt)("changed")
        told = "window.reviewDocketChanged && window.reviewDocketChanged()"
        assert sorted(heard) == [("PR2", told), ("list", told)]                    # everyone but the one that said it
        heard.clear()
        asking(window.list.page())("changed")
        assert sorted(heard) == [("PR1", told), ("PR2", told)]                     # GitHub's pages are told nothing
    finally:
        window.release()


@needs_qt
def test_terminals_have_a_zoom_of_their_own(qt, tmp_path):
    window = a_window(tmp_path)
    window.show_row("PR1")
    window.learn("PR1", SESSION)
    window.show_row("PR1", "claude")
    terminal = window.view()
    assert window.zoom_side() == "claude"           # with nothing clicked yet, the zoom keys act on the panel in front
    window.step_zoom(1)
    window.step_zoom(1)
    assert window.zoom == {**ALL_ZOOMS_AT_REST, "claude": 1.25}
    assert terminal.zoomFactor() == pytest.approx(1.25)
    assert window.panes["github:PR1"].zoomFactor() == pytest.approx(1.0)
    window.release()

    again = a_window(tmp_path)                      # remembered, like the others
    try:
        assert again.zoom["claude"] == 1.25
        again.learn("PR1", SESSION)
        again.show_row("PR1", "claude")
        assert again.view().zoomFactor() == pytest.approx(1.25)
    finally:
        again.release()


@needs_qt
def test_an_empty_terminal_is_the_terminals_colour_whatever_the_desktop(qt, tmp_path, monkeypatch):
    from review_docket import desktop

    for theme, colour in (("dark", "#12161c"), ("light", "#fbfcfd"), ("mauve", "#12161c")):
        for desktop_is_dark in (True, False):
            monkeypatch.setattr(desktop, "_is_dark", lambda desktop_is_dark=desktop_is_dark: desktop_is_dark)
            window = a_window(tmp_path, terminal_theme=theme)
            try:
                window.learn("PR1", SESSION)
                window.show_row("PR1", "claude")
                assert window.view().page().backgroundColor().name() == colour
                window._tint_all()
                assert window.view().page().backgroundColor().name() == colour
            finally:
                window.release()


# A list page with nothing but a top bar: 50 of its pixels tall, the page's colours, and two halves that
# sit side by side in a list 800 wide or more and wrap onto a second line in a narrower one.
BAR_PAGE = b"""<!doctype html><html><body style="margin:0; background:#1a1f26; color:#e7ecf2">
<header class="bar" style="display:flex; flex-wrap:wrap; border-bottom:1px solid #353f4c; box-sizing:border-box">
<span style="display:inline-block; width:400px; height:49px"></span><span style="display:inline-block; width:400px; height:49px"></span>
</header></body></html>"""


@pytest.fixture
def bar_page():
    """A local server whose every page is BAR_PAGE. Returns its address."""
    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 (http.server's naming)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(BAR_PAGE)

        def log_message(self, *args):
            pass

    # A thread for each connection: the browser may open one ahead of time and say nothing on it, which would
    # hold up a server that answers one at a time, and its shutting down with it.
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@needs_qt
def test_the_strip_is_as_tall_as_the_lists_top_bar_and_the_colour_of_its_page(qt, tmp_path, bar_page):
    from review_docket.desktop import STRIP_LEAST, DocketWindow

    window = DocketWindow(bar_page, tmp_path)
    try:
        window.resize(1600, 900)
        window.splitter.setSizes([900, 700])
        window.show()
        loads = []
        window.list.loadFinished.connect(loads.append)
        assert wait_for(lambda: window.strip.height() == 50), (window.strip.height(), window._list_bar, window.list.url().toString())
        assert True in loads                          # the page loaded in full before it said anything of its bar
        assert window.strip.minimumHeight() == window.strip.maximumHeight() == 50          # held there
        sheet = window.strip.styleSheet()
        assert "background: #1a1f26" in sheet and "border-bottom: 1px solid #353f4c" in sheet
        assert window.reason.styleSheet() == "color: #e7ecf2;" and "rgba(231, 236, 242, 0.7)" in window.times.styleSheet()
        assert all(button.iconSize().height() < 50 for button in (window.list_toggle, window.panels_button))

        # The list's words made bigger or smaller: its bar is too, and the strip follows.
        window._set_zoom("list", 1.5)
        assert wait_for(lambda: window.strip.height() == 75)
        window._set_zoom("list", 0.25)
        assert wait_for(lambda: window.strip.height() == STRIP_LEAST)              # but never too short for its buttons
        assert all(button.iconSize().height() <= STRIP_LEAST for button in (window.list_toggle, window.panels_button))
        window._set_zoom("list", 1.0)
        assert wait_for(lambda: window.strip.height() == 50)

        # The list made too narrow for its bar on one line: the bar wraps onto two, and the strip follows.
        window.splitter.setSizes([600, 1000])
        assert wait_for(lambda: window.strip.height() == 99)
    finally:
        window.close()
        window.release()


@needs_qt
def test_what_the_list_says_of_its_bar_is_checked_before_the_strip_takes_it(qt, tmp_path):
    from review_docket.desktop import _css_colour

    assert _css_colour("rgb(26, 31, 38)").name() == "#1a1f26" and _css_colour(" rgba(238, 241, 245, 0.5) ").name() == "#eef1f5"
    assert _css_colour("rgba(0, 0, 0, 0)") is None                       # nothing to see
    assert _css_colour("red") is None and _css_colour(7) is None and _css_colour("rgb(1, 2)") is None

    window = a_window(tmp_path)
    try:
        before = window.strip.height(), window.strip.styleSheet()
        for said in ("", "nonsense", "[1]", '{"height": "50", "background": "rgb(1, 2, 3)"}', '{"height": 50}',
                     '{"height": true, "background": "rgb(1, 2, 3)"}', '{"height": -4, "background": "rgb(1, 2, 3)"}', None, 7):
            window._list_bar_said(said)
            assert (window.strip.height(), window.strip.styleSheet()) == before and window._list_bar is None
        # A line under the bar that cannot be seen is drawn in the background's colour.
        window._list_bar_said('{"height": 40, "background": "rgb(1, 2, 3)", "rule": "rgba(0, 0, 0, 0)"}')
        assert window._list_bar["rule"].name() == "#010203" and window.strip.maximumHeight() == 40
    finally:
        window.release()
