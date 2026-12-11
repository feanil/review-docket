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
    """Stand in for the Qt window, so that starting it can be tested without Qt."""
    opened = []
    module = types.ModuleType("review_docket.desktop")
    module.run = lambda base, data_dir, keep_open=12, check=None: opened.append((base, data_dir, keep_open, check)) or 0
    monkeypatch.setitem(sys.modules, "review_docket.desktop", module)
    return opened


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

    def serve(config, port, background_sync):
        server = types.SimpleNamespace(should_exit=False, port=port, background_sync=background_sync)
        started.append(server)
        return server

    monkeypatch.setattr(cli, "serve_in_background", serve)
    port = free_port()
    assert cli.run_app(config, port=port, background_sync=False) == 0
    assert fake_window == [(f"http://127.0.0.1:{port}", config.data_dir, 5, None)]
    assert (started[0].port, started[0].background_sync, started[0].should_exit) == (port, False, True)


def test_the_window_joins_a_review_docket_that_is_already_serving(tmp_path, monkeypatch, fake_window, listening, capsys):
    config = parse_config({}, base_dir=tmp_path)
    monkeypatch.setattr(cli, "serve_in_background", lambda *args: pytest.fail("it must not start a second server"))
    port = listening({"generation": 0})
    assert cli.run_app(config, port=port, background_sync=True) == 0
    assert fake_window[0][0] == f"http://127.0.0.1:{port}"
    assert "already serving" in capsys.readouterr().out


def test_the_window_will_not_point_at_someone_elses_server(tmp_path, fake_window, listening, capsys):
    config = parse_config({}, base_dir=tmp_path)
    port = listening({"hello": "world"})
    assert cli.run_app(config, port=port, background_sync=True) == 1
    assert fake_window == []
    assert f"something else is using port {port}" in capsys.readouterr().err


def test_without_the_optional_extra_it_says_how_to_get_it(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "review_docket.desktop", None)        # importing it now fails
    assert cli.run_app(parse_config({}, base_dir=tmp_path), port=free_port(), background_sync=False) == 1
    assert "uv sync --extra desktop" in capsys.readouterr().err


def test_the_app_can_be_served_from_a_thread(tmp_path):
    """The window needs the main thread for itself, so the web app has to run beside it."""
    config = parse_config({}, base_dir=tmp_path)
    port = free_port()
    server = cli.serve_in_background(config, port, background_sync=False)
    try:
        assert cli.who_is_serving(port) == "docket"
    finally:
        server.should_exit = True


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


def to(pr: str) -> str:
    """A pull request's address as a masked row gives it: on this app, so that a test fetches nothing from GitHub."""
    return f"{BASE}/pr/{pr}/github"


@needs_qt
def test_the_window_has_the_list_on_the_left_and_github_on_the_right(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        assert window.windowTitle() == "Review Docket"
        assert window.splitter.count() == 2
        assert window.splitter.widget(0) is window.list
        assert window.stack.parentWidget() is window.splitter.widget(1)
        assert window.list.url().toString().rstrip("/") == BASE
        assert window.profile.persistentStoragePath().startswith(str(tmp_path))    # kept with this machine's data
        # Before anything is opened: the welcome page, and nothing to go back to, reload or close.
        assert window.view() is window.welcome and window.current is None and window.panes == {}
        assert window.address.isReadOnly() and window.address.text() == ""
        assert not any(action.isEnabled() for action in (window.back, window.forward, window.reload, window.close_action))
    finally:
        window.release()


@needs_qt
def test_each_pull_request_keeps_a_pane_of_its_own(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.show_pane("PR1", to("PR1"))
        first = window.view()
        assert window.current == "PR1" and first.page().requestedUrl().toString() == to("PR1")
        assert first.page().profile() is window.list.page().profile()               # one sign-in for all of them

        window.show_pane("PR2", to("PR2"))
        second = window.view()
        assert second is not first and window.stack.currentWidget() is second
        assert list(window.panes) == ["PR1", "PR2"]

        # Going back shows the first pane itself, not a fresh load of the same address.
        first.setProperty("left_as", "files changed, with a comment half written")
        window.show_pane("PR1", to("PR1"))
        assert window.view() is first and window.stack.currentWidget() is first
        assert first.property("left_as") == "files changed, with a comment half written"
        assert list(window.panes) == ["PR2", "PR1"]                                 # most recently shown last
        assert window.reload.isEnabled() and window.close_action.isEnabled()
    finally:
        window.release()


@needs_qt
def test_a_pane_is_only_sent_somewhere_new_by_a_link_to_one_particular_comment(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        window.show_pane("PR1", to("PR1"))
        page = window.view().page()
        # The row's own GitHub button names the pull request; the pane stays where it was left.
        window.show_pane("PR1", to("PR1") + "?elsewhere")
        assert page.requestedUrl().toString() == to("PR1")
        # A link to one comment is followed, in that pull request's pane.
        window.show_pane("PR1", to("PR1") + "?comment=9", exact=True)
        assert window.view().page() is page
        assert page.requestedUrl().toString() == to("PR1") + "?comment=9"
    finally:
        window.release()


@needs_qt
def test_only_so_many_panes_are_kept_and_the_longest_unseen_goes_first(qt, tmp_path):
    window = a_window(tmp_path, keep_open=2)
    try:
        for pr in ("PR1", "PR2"):
            window.show_pane(pr, to(pr))
        window.show_pane("PR1", to("PR1"))            # looked at again, so PR2 is now the longest unseen
        window.show_pane("PR3", to("PR3"))
        assert list(window.panes) == ["PR1", "PR3"]
        assert window.stack.count() == 3              # the welcome page and the two panes
        assert window.current == "PR3"
    finally:
        window.release()


@needs_qt
def test_closing_a_pane_falls_back_to_the_one_shown_before_it(qt, tmp_path):
    window = a_window(tmp_path)
    try:
        for pr in ("PR1", "PR2", "PR3"):
            window.show_pane(pr, to(pr))
        window.close_pane()
        assert window.current == "PR2" and list(window.panes) == ["PR1", "PR2"]
        window.close_pane("PR1")                      # one that is not on show: nothing moves
        assert window.current == "PR2" and list(window.panes) == ["PR2"]
        window.close_pane()
        assert window.current is None and window.view() is window.welcome
        assert not window.close_action.isEnabled() and window.address.text() == ""
        window.close_pane()                           # nothing left to close; harmless
    finally:
        window.release()


@needs_qt
def test_the_list_asks_for_a_pull_request_without_leaving_its_page(qt, tmp_path):
    from urllib.parse import urlencode

    from PySide6.QtCore import QUrl
    from PySide6.QtWebEngineCore import QWebEnginePage

    window = a_window(tmp_path)
    try:
        page = window.list.page()
        clicked = QWebEnginePage.NavigationType.NavigationTypeLinkClicked

        def ask(**query) -> bool:
            return page.acceptNavigationRequest(QUrl(f"{BASE}/shell/show?{urlencode(query)}"), clicked, True)

        # The page script "goes" to /shell/show; the window answers and refuses the navigation.
        assert ask(to=to("PR1"), id="PR1", exact="") is False
        assert window.current == "PR1" and window.view().page().requestedUrl().toString() == to("PR1")
        assert ask(to=to("PR2"), id="PR2", exact="") is False
        assert ask(to=to("PR1") + "?comment=1", id="PR1", exact="1") is False
        assert window.current == "PR1" and window.view().page().requestedUrl().toString() == to("PR1") + "?comment=1"
        assert list(window.panes) == ["PR2", "PR1"]

        # It will not be talked into showing anything but GitHub.
        assert ask(to="https://evil.example/phish", id="PR9", exact="") is False
        assert "PR9" not in window.panes

        # Ordinary pages of the app load in the list as usual, and so do things inside its pages.
        assert page.acceptNavigationRequest(QUrl(BASE + "/?q=cache"), clicked, True) is True
        assert page.acceptNavigationRequest(QUrl("https://example.invalid/frame"), clicked, False) is True
        # A plain link elsewhere, or a request for a new window, goes to a pane that belongs to no pull request.
        elsewhere = QUrl("https://example.invalid/somewhere")
        assert page.acceptNavigationRequest(elsewhere, clicked, True) is False
        assert window.current == "(other)" and window.view().page().requestedUrl() == elsewhere
        assert page.createWindow(QWebEnginePage.WebWindowType.WebBrowserTab) is window.panes["(other)"].page()
        # Links in a GitHub pane that ask for a new tab stay in that pane.
        github = window.view().page()
        assert github.createWindow(QWebEnginePage.WebWindowType.WebBrowserTab) is github
    finally:
        window.release()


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
