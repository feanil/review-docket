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
        server = http.server.HTTPServer(("127.0.0.1", 0), handler)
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
    module.run = lambda base, data_dir, keep_open=12, terminal_theme="dark", check=None: (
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


def labels(window) -> list[str]:
    """The tabs the window is showing, as written on them."""
    return [window.tabbar.tabText(index) for index in range(window.tabbar.count())]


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


ALL_ZOOMS_AT_REST = {"list": 1.0, "github": 1.0, "claude": 1.0, "details": 1.0}


@needs_qt
def test_the_window_has_the_list_on_the_left_and_a_pull_requests_tabs_on_the_right(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        assert window.windowTitle() == "Review Docket"
        assert window.splitter.count() == 2
        assert window.splitter.widget(0) is window.list
        assert window.stack.parentWidget() is window.splitter.widget(1)
        assert window.tabbar.parentWidget() is window.splitter.widget(1)
        assert window.list.url().toString().rstrip("/") == BASE
        assert window.profile.persistentStoragePath().startswith(str(tmp_path))    # kept with this machine's data
        # Before anything is opened: the welcome page, no tabs, and nothing to go back to, reload or close.
        assert window.view() is window.welcome and window.current is None and window.row is None and window.panes == {}
        assert labels(window) == [] and window.tabbar.isHidden() and window.tab() is None
        assert window.address.isReadOnly() and window.address.text() == ""
        assert not any(action.isEnabled() for action in (window.back, window.forward, window.reload, window.home, window.close_action))
    finally:
        window.release()


@needs_qt
def test_the_keyboard_starts_with_the_list_and_is_not_left_in_a_strip_that_is_put_away(qt, tmp_path):
    """The list's keys work from the start. Qt's own choice was the address in the strip."""
    window = a_window(tmp_path)
    try:
        window.show()
        window.activateWindow()
        qt.processEvents()
        assert window.focusWidget() in (window.list, window.list.focusProxy())
        # You click in the address to copy it, then go to a tab that has no strip. Hidden while it held
        # the keyboard, the strip would pass it on as the Tab key does, into some page's first box.
        window.show_row("PR1")
        window.address.setFocus()
        assert window.focusWidget() is window.address
        window.show_row("PR1", "details")
        assert window.bar.isHidden()
        assert window.focusWidget() in (window.view(), window.view().focusProxy())

        # A terminal you were typing in is ended and its pane goes: the same, for the same reason.
        window.learn("PR1", SESSION)
        window.show_row("PR1", "claude")
        assert window.focusWidget() in (window.view(), window.view().focusProxy())
        window.close_pane(CLAUDE)
        assert window.tab() == "github" and window.focusWidget() in (window.view(), window.view().focusProxy())
        # And a pull request closed with Ctrl+W from inside one of its tabs.
        window.show_row("PR2")
        window.view().setFocus()
        window.close_row()
        assert window.row == "PR1" and window.focusWidget() in (window.view(), window.view().focusProxy())
        # Closed from the list, the keyboard stays with the list.
        window.list.setFocus()
        window.close_row()
        assert window.current is None and window.focusWidget() in (window.list, window.list.focusProxy())
    finally:
        window.close()
        window.release()


@needs_qt
def test_a_pull_request_opens_on_github_with_a_details_tab_beside_it(qt, tmp_path):
    from review_docket.desktop import AppPage, GitHubPage

    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        first = window.view()
        assert (window.row, window.tab(), window.current) == ("PR1", "github", "github:PR1")
        assert isinstance(first.page(), GitHubPage) and first.page().requestedUrl().toString() == github("PR1")
        assert first.page().profile() is window.list.page().profile()               # one sign-in for all of them
        # No Claude tab: this pull request has no review.
        assert labels(window) == ["GitHub", "Details"] and not window.tabbar.isHidden()
        assert window.tabbar.currentIndex() == 0
        assert not window.bar.isHidden() and window.reload.isEnabled() and window.close_action.isEnabled()

        # Its details are this app's own page about it, in a pane of its own. Nothing was loaded for it until now.
        assert list(window.panes) == ["github:PR1"]
        window.show_row("PR1", "details")
        page = window.view().page()
        assert (window.row, window.tab(), window.side()) == ("PR1", "details", "details")
        assert isinstance(page, AppPage) and page.requestedUrl().toString() == details("PR1")
        assert [script.name() for script in page.scripts().toList()] == ["review-docket-desktop"]
        assert window.tabbar.currentIndex() == 1
        # The details are not a place to browse: the strip is put away. Ctrl+W still closes the pull request.
        assert window.bar.isHidden() and not window.reload.isEnabled() and window.close_action.isEnabled()

        # Back to GitHub: the very pane that was left, not a fresh load of the same address.
        first.setProperty("left_as", "files changed, with a comment half written")
        window.show_row("PR1", "github")
        assert window.view() is first and first.property("left_as") == "files changed, with a comment half written"
        assert list(window.panes) == ["details:PR1", "github:PR1"]                  # most recently shown last
    finally:
        window.release()


@needs_qt
def test_each_pull_request_comes_back_on_the_tab_it_was_left_on(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        window.show_row("PR1", "details")
        window.show_row("PR2")                       # never opened before: it starts on GitHub
        assert (window.row, window.tab()) == ("PR2", "github")
        left = window.view()

        window.show_row("PR1")                       # no tab named, as when its title is chosen in the list
        assert (window.row, window.tab()) == ("PR1", "details")
        window.show_row("PR2")
        assert (window.row, window.tab()) == ("PR2", "github") and window.view() is left

        # Choosing a tab with the pointer shows it, and is what the pull request is then left on.
        window.tabbar.setCurrentIndex(labels(window).index("Details"))
        assert (window.row, window.tab()) == ("PR2", "details")
        window.show_row("PR1", "github")
        window.show_row("PR2")
        assert (window.row, window.tab()) == ("PR2", "details")
        window.show_row("PR1")
        assert (window.row, window.tab()) == ("PR1", "github")
    finally:
        window.release()


@needs_qt
def test_the_last_tabs_are_remembered_from_one_run_to_the_next(qt, tmp_path):
    first = a_window(tmp_path)
    first.show_row("PR1", "details")
    first.show_row("PR2")
    first.show_row("PR3", "details")
    first.show_row("PR3", "github")                 # back on the first tab: nothing to remember
    # Written down as it happens, so that it survives the window being killed.
    assert json.loads((tmp_path / "desktop" / "window.json").read_text())["tabs"] == {"PR1": "details"}
    first.release()

    again = a_window(tmp_path)
    try:
        assert again.last_tab == {"PR1": "details"}
        again.show_row("PR1")
        assert again.tab() == "details" and again.view().page().requestedUrl().toString() == details("PR1")
        again.show_row("PR2")
        assert again.tab() == "github"
    finally:
        again.release()

    # A damaged note of them is ignored, not fatal, and a tab that no longer exists is forgotten.
    (tmp_path / "desktop" / "window.json").write_text('{"tabs": {"PR1": "wiki", "PR2": 7, "PR3": "details", "PR4": "github"}}')
    fresh = a_window(tmp_path)
    assert fresh.last_tab == {"PR3": "details"}
    fresh.release()
    (tmp_path / "desktop" / "window.json").write_text('{"tabs": ["PR1"]}')
    fresh = a_window(tmp_path)
    assert fresh.last_tab == {}
    fresh.release()


@needs_qt
def test_what_was_written_down_under_a_tabs_first_name_still_counts(qt, tmp_path):
    """Details was History for a day, and Claude was Review."""
    (tmp_path / "desktop").mkdir()
    (tmp_path / "desktop" / "window.json").write_text(
        '{"zoom": {"list": 1.25, "github": 1.1, "claude": 1.0, "history": 1.5}, "tabs": {"PR1": "history", "PR2": "review"}}'
    )
    window = a_window(tmp_path)
    try:
        assert window.zoom == {"list": 1.25, "github": 1.1, "claude": 1.0, "details": 1.5}
        assert window.last_tab == {"PR1": "details", "PR2": "claude"}
        window.show_row("PR1")
        assert window.tab() == "details" and window.view().zoomFactor() == pytest.approx(1.5)
        # Written down again, it is under the name the tab has now.
        window.show_row("PR3", "details")
        kept = json.loads((tmp_path / "desktop" / "window.json").read_text())
        assert kept["tabs"] == {"PR1": "details", "PR2": "claude", "PR3": "details"}
        assert "history" not in kept["zoom"] and kept["zoom"]["details"] == 1.5
    finally:
        window.release()


@needs_qt
def test_only_so_many_last_tabs_are_remembered(qt, tmp_path, monkeypatch):
    from review_docket import desktop

    monkeypatch.setattr(desktop, "KEPT_TABS", 2)
    window = a_window(tmp_path, keep_open=1)
    try:
        for pr in ("PR1", "PR2", "PR3"):
            window.show_row(pr, "details")
        assert window.last_tab == {"PR2": "details", "PR3": "details"}            # the longest unseen is let go
    finally:
        window.release()


@needs_qt
def test_a_github_tab_is_only_sent_somewhere_new_by_a_link_to_one_particular_comment(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        page = window.view().page()
        # Asked for again, with or without an address, the tab stays where it was left.
        window.show_row("PR1", "github", address=github("PR1") + "?elsewhere")
        assert page.requestedUrl().toString() == github("PR1")
        # A link to one comment is followed, in that pull request's GitHub tab.
        window.show_row("PR1", "github", address=github("PR1") + "?comment=9", exact=True)
        assert window.view().page() is page
        assert page.requestedUrl().toString() == github("PR1") + "?comment=9"
        # From the details, such a link brings GitHub forward, and a tab not opened yet starts at the comment.
        window.show_row("PR2", "details")
        window.show_row("PR2", "github", address=github("PR2") + "?comment=3", exact=True)
        assert (window.row, window.tab()) == ("PR2", "github")
        assert window.view().page().requestedUrl().toString() == github("PR2") + "?comment=3"
    finally:
        window.release()


@needs_qt
def test_home_takes_a_github_tab_back_to_its_own_pull_request(qt, tmp_path):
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

        # The other tabs have no strip, and so no Home; a page that is no pull request's has no home to go to.
        window.show_row("PR1", "details")
        assert not window.home.isEnabled()
        window.go_home()                                         # asked anyway, it leaves the details where they are
        assert window.view().page().requestedUrl().toString() == details("PR1")
        window.show_other("https://example.invalid/docs")
        assert not window.home.isEnabled() and window.reload.isEnabled()
        window.go_home()
        assert window.view().page().requestedUrl().toString() == "https://example.invalid/docs"
    finally:
        window.release()


@needs_qt
def test_only_so_many_pull_requests_keep_their_tabs_and_the_longest_unseen_goes_first(qt, tmp_path):
    window = a_window(tmp_path, keep_open=2)
    try:
        window.show_row("PR1")
        window.show_row("PR1", "details")           # two tabs, but one pull request
        window.show_row("PR2")
        assert list(window.panes) == ["github:PR1", "details:PR1", "github:PR2"]
        window.show_row("PR1")                      # looked at again, so PR2 is now the longest unseen
        assert window.tab() == "details"
        window.show_row("PR3")
        assert list(window.panes) == ["github:PR1", "details:PR1", "github:PR3"]
        assert window.stack.count() == 4            # the welcome page and the three panes
        assert window.row == "PR3"
        # A pull request's tabs go together: none of the first is left behind.
        window.show_row("PR4")
        assert list(window.panes) == ["github:PR3", "github:PR4"]
        # What it was left on is not forgotten with its panes.
        window.show_row("PR1")
        assert window.tab() == "details"
    finally:
        window.release()


@needs_qt
def test_closing_a_pull_request_closes_its_tabs_and_falls_back_to_the_one_shown_before(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        window.show_row("PR2")
        window.show_row("PR2", "details")
        window.show_row("PR3")
        window.close_row()
        assert (window.row, window.tab()) == ("PR2", "details")                     # as it was left
        assert list(window.panes) == ["github:PR1", "github:PR2", "details:PR2"]
        window.close_row()                            # both of its tabs go
        assert (window.row, window.tab()) == ("PR1", "github") and list(window.panes) == ["github:PR1"]
        assert labels(window) == ["GitHub", "Details"]
        window.close_row()
        assert window.current is None and window.row is None and window.view() is window.welcome
        assert labels(window) == [] and window.tabbar.isHidden()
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
        assert ask("row", id="PR1", tab="", session="") is False                    # its title again: where it was left
        assert (window.row, window.tab()) == ("PR1", "details")
        assert ask("row", id="PR1", tab="github", github=github("PR1") + "?comment=1", exact="1") is False
        assert (window.row, window.tab()) == ("PR1", "github")
        assert window.view().page().requestedUrl().toString() == github("PR1") + "?comment=1"
        assert list(window.panes) == ["github:PR2", "details:PR1", "github:PR1"]

        # It will not be talked into showing anything but GitHub: the pull request's own page is shown instead.
        assert ask("row", id="PR9", tab="github", github="https://evil.example/phish", exact="1") is False
        assert window.view().page().requestedUrl().toString() == github("PR9")
        # Asked for nothing in particular, or for a tab there is no such thing as, it does nothing rash.
        assert ask("row") is False and ask("tabs") is False and ask("nonsense", id="PR1") is False
        assert ask("row", id="PR1", tab="wiki") is False
        assert (window.row, window.tab()) == ("PR1", "github")

        # Ordinary pages of the app load in the list as usual, and so do things inside its pages.
        assert page.acceptNavigationRequest(QUrl(BASE + "/?q=cache"), clicked, True) is True
        assert page.acceptNavigationRequest(QUrl("https://example.invalid/frame"), clicked, False) is True
        # A plain link elsewhere, or a request for a new window, goes to a pane that belongs to no pull request.
        elsewhere = QUrl("https://example.invalid/somewhere")
        assert page.acceptNavigationRequest(elsewhere, clicked, True) is False
        assert window.current == "(other)" and window.row is None and window.view().page().requestedUrl() == elsewhere
        assert labels(window) == [] and not window.bar.isHidden()                   # no tabs, but a strip to browse with
        assert page.createWindow(QWebEnginePage.WebWindowType.WebBrowserTab) is window.panes["(other)"].page()
        # Links in a GitHub tab that ask for a new browser tab stay in it.
        gh = window.view().page()
        assert gh.createWindow(QWebEnginePage.WebWindowType.WebBrowserTab) is gh
        # Ctrl+W on the odd page closes it alone, and the pull request shown before it comes back.
        window.close_row()
        assert (window.row, window.tab()) == ("PR1", "github") and "(other)" not in window.panes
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
        assert last() == {"row": "PR1", "tab": "github", "rows": ["PR1"], "terminals": [], "review": None}
        window.learn("PR2", SESSION)
        window.show_row("PR2", "claude")
        assert last() == {"row": "PR2", "tab": "claude", "rows": ["PR1", "PR2"], "terminals": [SESSION], "review": SESSION}
        window.show_row("PR2", "details")
        assert last()["tab"] == "details" and last()["terminals"] == [SESSION]
        window.show_other("https://example.invalid/docs")
        assert (last()["row"], last()["tab"], last()["rows"]) == (None, None, ["PR1", "PR2"])
        window.close_row()
        window.close_row()
        window.close_row()
        assert last() == {"row": None, "tab": None, "rows": [], "terminals": [], "review": None}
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
def test_the_layout_is_remembered_between_runs(qt, tmp_path):
    first = a_window(tmp_path)
    first.resize(700, 500)                      # within the small screen that Qt pretends to have here
    first.splitter.setSizes([250, 450])
    first.show()
    qt.processEvents()
    kept_sizes = first.splitter.sizes()
    first.close()
    first.release()
    kept = json.loads((tmp_path / "desktop" / "window.json").read_text())
    assert kept["splitter"] == kept_sizes and kept["geometry"]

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
def test_every_github_tab_shares_one_zoom_including_ones_opened_later(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        first = window.view()
        window.step_zoom(1, "github")
        window.step_zoom(1, "github")
        assert first.zoomFactor() == pytest.approx(1.25)
        assert window.welcome.zoomFactor() == pytest.approx(1.25)
        assert window.list.zoomFactor() == pytest.approx(1.0)

        window.show_row("PR2")                                              # a tab that did not exist when you zoomed
        assert window.view().zoomFactor() == pytest.approx(1.25)
        window.show_row("PR2", "details")                                   # another kind of page: its own zoom
        assert window.view().zoomFactor() == pytest.approx(1.0)
        window.show_row("PR2", "github")

        # Zooming with Ctrl and the wheel is noticed too, and the hidden tabs follow.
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
    first.close()                                   # the layout is written down as the window closes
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
    assert window.zoom_side() == "details"          # the zoom keys act on what is beside the list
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
def test_a_self_check_leaves_no_zoom_tabs_or_layout_behind(qt, tmp_path):
    window = a_window(tmp_path)
    window.remember = False
    window.step_zoom(1, "list")
    window.show_row("PR1", "details")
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
def test_the_loading_line_follows_the_pane_on_show(qt, tmp_path):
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
def test_a_claude_tab_appears_once_a_pull_request_has_a_review(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        assert labels(window) == ["GitHub", "Details"]
        # Asked for a review it does not have, it shows what it does have.
        window.show_row("PR1", "claude")
        assert window.tab() == "github"

        # The list sees the row gain a review, and says so. The tab appears; what is on show stays put.
        window.learn("PR1", SESSION)
        assert labels(window) == ["GitHub", "Claude", "Details"]
        assert window.tab() == "github" and window.tabbar.currentIndex() == 0 and list(window.panes) == ["github:PR1"]
        window.learn("PR1", SESSION)                 # said again: nothing changes
        window.learn("PR2", "not-a-session")         # nonsense is no review
        assert "PR2" not in window.review

        # The review is taken off the list before its tab was ever opened: the tab goes.
        window.learn("PR1", "")
        assert labels(window) == ["GitHub", "Details"] and "PR1" not in window.review
        # Another pull request's reviews are its own.
        window.learn("PR2", SESSION)
        assert labels(window) == ["GitHub", "Details"]
        window.show_row("PR2")
        assert labels(window) == ["GitHub", "Claude", "Details"]
    finally:
        window.release()


@needs_qt
def test_a_claude_tab_is_a_terminal_with_no_browser_strip(qt, tmp_path):
    from review_docket.desktop import AppPage, GitHubPage

    window = a_window(tmp_path)
    try:
        window.show_row("PR1")
        window.learn("PR1", SESSION)
        assert window.side() == "github" and not window.bar.isHidden() and window.close_action.isEnabled()

        window.show_row("PR1", "claude")
        view = window.view()
        assert (window.row, window.tab(), window.current, window.side()) == ("PR1", "claude", CLAUDE, "claude")
        assert isinstance(view.page(), AppPage)
        assert view.page().requestedUrl().toString() == TERMINAL
        assert window.tabbar.currentIndex() == 1
        # The terminal's page has its own bar. The strip is put away, and its keys with it, so that
        # Ctrl+W, F5 and the Alt arrows are typed into Claude Code and do nothing to the pane.
        assert window.bar.isHidden()
        for action in (window.back, window.forward, window.reload, window.home, window.close_action, window.outside):
            assert not action.isEnabled()
        # The page is told it is in this window, and may copy and paste.
        assert [script.name() for script in view.page().scripts().toList()] == ["review-docket-desktop"]
        settings = view.page().settings()
        assert settings.testAttribute(settings.WebAttribute.JavascriptCanAccessClipboard)
        assert settings.testAttribute(settings.WebAttribute.JavascriptCanPaste)
        # The details may write to the clipboard, but have no business reading it.
        window.show_row("PR1", "details")
        settings = window.view().page().settings()
        assert not settings.testAttribute(settings.WebAttribute.JavascriptCanPaste)

        # Back to GitHub: the strip returns. And back again: the very same terminal, not a new one.
        window.show_row("PR1", "github")
        assert isinstance(window.view().page(), GitHubPage)
        assert not window.bar.isHidden() and window.close_action.isEnabled()
        window.show_row("PR1")                       # GitHub is what it was left on
        assert window.tab() == "github"
        window.tabbar.setCurrentIndex(1)             # the Claude tab, chosen with the pointer
        assert window.view() is view and list(window.panes) == ["details:PR1", "github:PR1", CLAUDE]
        # Left on its review, a pull request comes back on its review.
        window.show_row("PR2")
        window.show_row("PR1")
        assert window.tab() == "claude" and window.view() is view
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
        assert window.review["PR1"] == SESSION and window.view() is mine and labels(window) == ["GitHub", "Claude", "Details"]

        # The details list both. Asked for by name, the newer one is what the Claude tab shows.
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
def test_a_pull_request_left_on_a_review_it_no_longer_has_comes_back_on_github(qt, tmp_path):
    first = a_window(tmp_path)
    first.learn("PR1", SESSION)
    first.show_row("PR1", "claude")
    assert json.loads((tmp_path / "desktop" / "window.json").read_text())["tabs"] == {"PR1": "claude"}
    first.release()

    again = a_window(tmp_path)
    try:
        # The list says which review the row has as it asks for the row. This time, none.
        ask = asking(again.list.page())
        ask("row", id="PR1", tab="", session="")
        assert (again.row, again.tab()) == ("PR1", "github") and labels(again) == ["GitHub", "Details"]
        again.close_row()
        # And had the review still been there, the row would have come back on it.
        again.last_tab["PR1"] = "claude"
        ask("row", id="PR1", tab="", session=SESSION)
        assert (again.row, again.tab()) == ("PR1", "claude")
    finally:
        again.release()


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

        # The page's own link to the pull request: its GitHub tab is shown, as the list would show it.
        assert ask("row", id="PR1", tab="github") is False
        assert (window.row, window.tab()) == ("PR1", "github")

        # Its session has been ended: the terminal goes, once the page's request has been answered,
        # and the pull request stays on show. The review is still there to be resumed.
        window.show_row("PR1", "claude")
        assert page.acceptNavigationRequest(QUrl(BASE + "/shell/close"), clicked, True) is False
        assert CLAUDE in window.panes
        qt.processEvents()
        assert CLAUDE not in window.panes and (window.row, window.tab()) == ("PR1", "github")
        assert not window.bar.isHidden() and labels(window) == ["GitHub", "Claude", "Details"]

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
        assert (window.row, window.tab()) == ("PR1", "claude")
    finally:
        window.release()


@needs_qt
def test_an_ended_terminal_gives_way_to_github_if_that_is_open_and_to_the_details_if_not(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.learn("PR1", SESSION)
        window.show_row("PR1", "claude")             # straight to its review: nothing else of it is open
        window.close_pane(CLAUDE)
        assert (window.row, window.tab()) == ("PR1", "details") and list(window.panes) == ["details:PR1"]
        # It is what the pull request is now left on, so going back to it does not start the terminal again.
        window.show_row("PR2")
        window.show_row("PR1")
        assert window.tab() == "details"
        # A terminal that is not on show closes without anything moving.
        window.show_row("PR1", "claude")
        window.show_row("PR2")
        window.close_pane(CLAUDE)
        assert (window.row, window.tab()) == ("PR2", "github") and CLAUDE not in window.panes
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
    assert window.zoom_side() == "claude"           # the zoom keys act on what is beside the list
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
